"""
mParticle audience size lister.

Authenticates against the mParticle Platform API (OAuth 2.0 client_credentials),
fetches all audiences for a given account, optionally filters to one workspace,
and prints a table of audience id / name / workspace / size / status. Can also
write a CSV.

Usage:
    # All audiences in the account from MPARTICLE_ACCOUNT_ID (.env or env vars)
    python mparticle_audiences.py

    # Specific account + workspace, with CSV export
    python mparticle_audiences.py --account-id <ACCOUNT_ID> --workspace-id <WORKSPACE_ID> --csv out.csv

    # List workspaces only (skip audience fetch)
    python mparticle_audiences.py --list-workspaces

Credentials are read from MPARTICLE_CLIENT_ID / MPARTICLE_CLIENT_SECRET
(env vars or .env file). Never commit your secret.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

# ----- config ---------------------------------------------------------------

# US1 defaults. Other pods are resolved via resolve_pod_urls().
DEFAULT_TOKEN_URL = "https://sso.auth.mparticle.com/oauth/token"
DEFAULT_API_BASE = "https://api.mparticle.com"
# mParticle's Auth0 tenant is global across all pods, and the only audience
# it accepts for Platform API tokens is the un-prefixed one — even when the
# resulting token is used against api.us2/eu1/au1.mparticle.com. Confirmed
# empirically (audience=https://api.us2.mparticle.com returns 403
# "Service not enabled within domain").
TOKEN_AUDIENCE = "https://api.mparticle.com"

# Supported pods. The token URL is the same across pods (Auth0 is global) but
# is kept per-pod so we can override it cleanly if mParticle ever splits it.
PODS = {
    "us1": {
        "api_base": "https://api.mparticle.com",
        "token_url": "https://sso.auth.mparticle.com/oauth/token",
    },
    "us2": {
        "api_base": "https://api.us2.mparticle.com",
        "token_url": "https://sso.auth.mparticle.com/oauth/token",
    },
    "eu1": {
        "api_base": "https://api.eu1.mparticle.com",
        "token_url": "https://sso.auth.mparticle.com/oauth/token",
    },
    "au1": {
        "api_base": "https://api.au1.mparticle.com",
        "token_url": "https://sso.auth.mparticle.com/oauth/token",
    },
}

logger = logging.getLogger("mparticle")


def resolve_pod_urls(
    pod: str | None,
    api_base_override: str | None = None,
    token_url_override: str | None = None,
) -> tuple[str, str]:
    """
    Resolve (api_base, token_url) from a pod name and optional overrides.

    Precedence:
      1. Explicit overrides (api_base_override / token_url_override)
      2. Named pod (us1|us2|eu1|au1)
      3. us1 defaults

    The api_base does NOT include the /v1 suffix — that's added per-request.
    """
    key = (pod or "us1").strip().lower()
    if key not in PODS:
        raise ValueError(
            f"Unknown mParticle pod {pod!r}. Expected one of: {', '.join(PODS)}."
        )
    base = api_base_override.rstrip("/") if api_base_override else PODS[key]["api_base"]
    token = token_url_override or PODS[key]["token_url"]
    return base, token


# ----- env loading ----------------------------------------------------------


def load_dotenv(path: Path) -> None:
    """Lightweight .env loader — no external dep required."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), val)


# ----- API client -----------------------------------------------------------


@dataclass
class Token:
    value: str
    expires_at: float  # epoch seconds


class MParticleClient:
    """Thin wrapper around the mParticle Platform API with token caching + retries."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        api_base: str = DEFAULT_API_BASE,
        token_url: str = DEFAULT_TOKEN_URL,
        timeout: float = 20.0,
    ):
        if not client_id or not client_secret:
            raise ValueError(
                "Missing credentials. Set MPARTICLE_CLIENT_ID and "
                "MPARTICLE_CLIENT_SECRET (env vars or .env file)."
            )
        self._client_id = client_id
        self._client_secret = client_secret
        # The audience claim in the OAuth token must match the API host the
        # token will be used against. Strip the trailing /v1 if a caller
        # accidentally passed it.
        self._api_base = api_base.rstrip("/").removesuffix("/v1")
        self._token_url = token_url
        self._timeout = timeout
        self._token: Token | None = None
        self._session = requests.Session()

    # -- auth --

    def _fetch_token(self) -> Token:
        body = {
            "client_id": self._client_id,
            "client_secret": self._client_secret,
            "audience": TOKEN_AUDIENCE,
            "grant_type": "client_credentials",
        }
        t0 = time.perf_counter()
        resp = self._session.post(
            self._token_url,
            json=body,
            headers={"content-type": "application/json"},
            timeout=self._timeout,
        )
        latency_ms = (time.perf_counter() - t0) * 1000
        logger.info("POST %s -> %s (%.0fms)", self._token_url, resp.status_code, latency_ms)
        if resp.status_code != 200:
            raise RuntimeError(
                f"Auth failed: HTTP {resp.status_code} — {resp.text[:300]}"
            )
        data = resp.json()
        # Refresh 60s before expiry to be safe.
        expires_at = time.time() + max(60, int(data.get("expires_in", 3600)) - 60)
        return Token(value=data["access_token"], expires_at=expires_at)

    def _get_token(self, force: bool = False) -> str:
        if force or self._token is None or time.time() >= self._token.expires_at:
            self._token = self._fetch_token()
        return self._token.value

    # -- generic GET with retry --

    def _get(self, path: str, params: dict[str, Any]) -> Any:
        url = f"{self._api_base}/v1{path}"
        attempt = 0
        max_attempts = 3
        backoff = 1.0
        last_err: str = ""
        reauthed = False

        while attempt < max_attempts:
            attempt += 1
            token = self._get_token()
            headers = {"Authorization": f"Bearer {token}"}
            t0 = time.perf_counter()
            try:
                resp = self._session.get(
                    url, headers=headers, params=params, timeout=self._timeout
                )
            except requests.RequestException as e:
                last_err = f"network error: {e}"
                logger.warning("GET %s attempt %d failed: %s", url, attempt, last_err)
                time.sleep(backoff)
                backoff *= 2
                continue
            latency_ms = (time.perf_counter() - t0) * 1000
            logger.info(
                "GET %s params=%s -> %s (%.0fms)",
                url,
                params,
                resp.status_code,
                latency_ms,
            )

            if resp.status_code == 200:
                if not resp.content:
                    return None
                try:
                    return resp.json()
                except json.JSONDecodeError:
                    raise RuntimeError(
                        f"Unexpected non-JSON response from {url}: {resp.text[:300]}"
                    )

            if resp.status_code == 401 and not reauthed:
                logger.info("401 received — refreshing token and retrying once.")
                self._get_token(force=True)
                reauthed = True
                continue

            if 500 <= resp.status_code < 600 or resp.status_code == 504:
                last_err = f"HTTP {resp.status_code}: {resp.text[:300]}"
                logger.warning(
                    "Server error on %s (attempt %d/%d): %s",
                    url,
                    attempt,
                    max_attempts,
                    last_err,
                )
                time.sleep(backoff)
                backoff *= 2
                continue

            # Non-retryable 4xx — surface common causes inline so users
            # don't have to dig through docs to interpret the failure.
            if resp.status_code in (403, 404):
                body = resp.text[:300]
                raise RuntimeError(
                    f"HTTP {resp.status_code} from {url}.\n"
                    f"Likely causes:\n"
                    f"  1. MPARTICLE_POD doesn't match your account's region "
                    f"(currently calling {self._api_base}). Check the URL of "
                    f"the mParticle UI when you're logged in.\n"
                    f"  2. MPARTICLE_ACCOUNT_ID is wrong (it must be the "
                    f"Account ID, not a Workspace or Org ID).\n"
                    f"  3. Your Platform API credential is missing the "
                    f"'Platform' scope — edit it in the mParticle UI "
                    f"(Setup \u2192 API Credentials) and tick 'Platform' "
                    f"under Selected APIs.\n"
                    f"Raw response: {body}"
                )
            raise RuntimeError(
                f"GET {url} failed: HTTP {resp.status_code} — {resp.text[:500]}"
            )

        raise RuntimeError(f"GET {url} failed after {max_attempts} attempts: {last_err}")

    # -- domain methods --

    def list_workspaces(self, account_id: int) -> list[dict[str, Any]]:
        """Return all workspaces in the given account."""
        body = self._get("/workspace", {"accountId": account_id})
        return _unwrap_data(body)

    def list_audiences(
        self, account_id: int, workspace_id: int | None = None
    ) -> list[dict[str, Any]]:
        """
        Return all audiences in the given account. If workspace_id is provided,
        filter client-side using each audience's `workspaces[]` metadata, which
        is more reliable than the /workspace/{id}/audiences endpoint (which
        only returns audiences whose membership is exclusively that single
        workspace per mParticle's docs).
        """
        body = self._get("/audiences", {"accountId": account_id})
        audiences = _unwrap_data(body)
        if workspace_id is not None:
            audiences = [
                a
                for a in audiences
                if any(
                    (w.get("id") == workspace_id) for w in (a.get("workspaces") or [])
                )
            ]
        return audiences


def _unwrap_data(body: Any) -> list[dict[str, Any]]:
    """
    mParticle's Platform API usually wraps list responses as
    {"data": [...], "data_type": "...", "errors": null}, but the public docs
    show some endpoints returning a bare array. Handle both.
    """
    if body is None:
        return []
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        if body.get("errors"):
            raise RuntimeError(f"API returned errors: {body['errors']}")
        data = body.get("data")
        if data is None:
            return []
        if isinstance(data, list):
            return data
    raise RuntimeError(f"Unexpected response shape: {type(body).__name__}")


# ----- presentation ---------------------------------------------------------


def render_audience_table(audiences: list[dict[str, Any]]) -> str:
    if not audiences:
        return "(no audiences found)"

    rows = []
    for a in audiences:
        workspaces = a.get("workspaces") or []
        ws_names = ", ".join(
            f"{w.get('name', '?')} ({w.get('id', '?')})" for w in workspaces
        ) or "—"
        size = a.get("size")
        size_str = f"{size:,}" if isinstance(size, int) else (str(size) if size is not None else "n/a")
        rows.append(
            {
                "ID": str(a.get("id", "")),
                "Name": str(a.get("name", "")),
                "Workspace(s)": ws_names,
                "Size": size_str,
                "Status": str(a.get("status", "")),
                "Last Modified": str(a.get("last_modified_on") or a.get("created_on") or ""),
            }
        )

    cols = ["ID", "Name", "Workspace(s)", "Size", "Status", "Last Modified"]
    widths = {c: max(len(c), max(len(r[c]) for r in rows)) for c in cols}

    def line(cells: list[str]) -> str:
        return "  ".join(c.ljust(widths[col]) for c, col in zip(cells, cols))

    out = [line(cols), line(["-" * widths[c] for c in cols])]
    for r in rows:
        out.append(line([r[c] for c in cols]))
    total = sum(a.get("size") for a in audiences if isinstance(a.get("size"), int))
    out.append("")
    out.append(f"Total audiences: {len(audiences)}    Total size (sum): {total:,}")
    return "\n".join(out)


def render_workspace_table(workspaces: list[dict[str, Any]]) -> str:
    if not workspaces:
        return "(no workspaces found)"
    rows = [
        {"ID": str(w.get("id", "")), "Name": str(w.get("name", "")), "Created": str(w.get("created_on", ""))}
        for w in workspaces
    ]
    cols = ["ID", "Name", "Created"]
    widths = {c: max(len(c), max(len(r[c]) for r in rows)) for c in cols}
    out = ["  ".join(c.ljust(widths[c]) for c in cols)]
    out.append("  ".join("-" * widths[c] for c in cols))
    for r in rows:
        out.append("  ".join(r[c].ljust(widths[c]) for c in cols))
    return "\n".join(out)


def write_csv(path: Path, audiences: list[dict[str, Any]]) -> None:
    fieldnames = [
        "id",
        "name",
        "external_name",
        "size",
        "status",
        "is_calculated",
        "workspace_ids",
        "workspace_names",
        "connected_outputs",
        "created_on",
        "last_modified_on",
    ]
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for a in audiences:
            workspaces = a.get("workspaces") or []
            outputs = a.get("connected_outputs") or []
            w.writerow(
                {
                    "id": a.get("id"),
                    "name": a.get("name"),
                    "external_name": a.get("external_name"),
                    "size": a.get("size"),
                    "status": a.get("status"),
                    "is_calculated": a.get("is_calculated"),
                    "workspace_ids": ";".join(str(x.get("id", "")) for x in workspaces),
                    "workspace_names": ";".join(str(x.get("name", "")) for x in workspaces),
                    "connected_outputs": ";".join(
                        str(x.get("provider_name", "")) for x in outputs
                    ),
                    "created_on": a.get("created_on"),
                    "last_modified_on": a.get("last_modified_on"),
                }
            )


# ----- CLI ------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="List mParticle audiences and their sizes."
    )
    parser.add_argument(
        "--account-id",
        type=int,
        default=(
            int(os.environ["MPARTICLE_ACCOUNT_ID"])
            if os.environ.get("MPARTICLE_ACCOUNT_ID")
            else None
        ),
        help="mParticle Account ID (required; or set MPARTICLE_ACCOUNT_ID in .env).",
    )
    parser.add_argument(
        "--workspace-id",
        type=int,
        default=(
            int(os.environ["MPARTICLE_WORKSPACE_ID"])
            if os.environ.get("MPARTICLE_WORKSPACE_ID")
            else None
        ),
        help="Optional Workspace ID to filter to (default: env MPARTICLE_WORKSPACE_ID).",
    )
    parser.add_argument(
        "--pod",
        default=os.environ.get("MPARTICLE_POD", "us1"),
        choices=sorted(PODS.keys()),
        help="mParticle pod / region (default: env MPARTICLE_POD or us1).",
    )
    parser.add_argument(
        "--api-base",
        default=os.environ.get("MPARTICLE_API_BASE"),
        help="Override the API base URL (default: env MPARTICLE_API_BASE; otherwise derived from --pod).",
    )
    parser.add_argument(
        "--token-url",
        default=os.environ.get("MPARTICLE_TOKEN_URL"),
        help="Override the OAuth token URL (default: env MPARTICLE_TOKEN_URL; otherwise derived from --pod).",
    )
    parser.add_argument(
        "--list-workspaces",
        action="store_true",
        help="Print the list of workspaces in the account and exit.",
    )
    parser.add_argument(
        "--csv",
        type=Path,
        default=None,
        help="Optional path to write audiences as CSV.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the raw audiences JSON instead of a table.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose logging.")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    # Load .env from script dir if present, then re-check defaults that read env.
    load_dotenv(Path(__file__).resolve().parent / ".env")
    if args.account_id is None and os.environ.get("MPARTICLE_ACCOUNT_ID"):
        args.account_id = int(os.environ["MPARTICLE_ACCOUNT_ID"])
    if args.account_id is None:
        print(
            "ERROR: Account ID is required. Pass --account-id or set "
            "MPARTICLE_ACCOUNT_ID in your .env file.",
            file=sys.stderr,
        )
        return 2

    client_id = os.environ.get("MPARTICLE_CLIENT_ID", "")
    client_secret = os.environ.get("MPARTICLE_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        print(
            "ERROR: MPARTICLE_CLIENT_ID and MPARTICLE_CLIENT_SECRET must be set "
            "(in .env or as environment variables).",
            file=sys.stderr,
        )
        return 2

    try:
        api_base, token_url = resolve_pod_urls(args.pod, args.api_base, args.token_url)
        client = MParticleClient(
            client_id,
            client_secret,
            api_base=api_base,
            token_url=token_url,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    try:
        if args.list_workspaces:
            workspaces = client.list_workspaces(args.account_id)
            print(f"\nWorkspaces in account {args.account_id}:\n")
            print(render_workspace_table(workspaces))
            return 0

        audiences = client.list_audiences(args.account_id, args.workspace_id)

        if args.json:
            print(json.dumps(audiences, indent=2))
        else:
            scope = (
                f"account {args.account_id}, workspace {args.workspace_id}"
                if args.workspace_id is not None
                else f"account {args.account_id} (all workspaces)"
            )
            print(f"\nAudiences for {scope}:\n")
            print(render_audience_table(audiences))

        if args.csv:
            write_csv(args.csv, audiences)
            print(f"\nWrote {len(audiences)} rows to {args.csv}")

        return 0
    except RuntimeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

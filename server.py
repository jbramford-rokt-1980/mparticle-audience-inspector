"""
Local web UI for the mParticle Audience Inspector.

Reuses MParticleClient from mparticle_audiences.py for auth + API calls.
Credentials are loaded from .env / environment at startup and never sent
to the browser. Binds to 127.0.0.1 only — this is a personal/dev tool.

Usage:
    pip install -r requirements.txt
    cp .env.example .env   # then paste credentials
    python server.py
    # open http://127.0.0.1:8765
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request, send_from_directory

from mparticle_audiences import MParticleClient, load_dotenv, resolve_pod_urls

HOST = "127.0.0.1"
PORT = int(os.environ.get("MPARTICLE_UI_PORT", 8765))
WORKSPACES_TTL_SEC = 300
AUDIENCES_TTL_SEC = 60

HERE = Path(__file__).resolve().parent
TEMPLATES_DIR = HERE / "templates"

logger = logging.getLogger("mparticle-ui")


def _opt_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        print(f"ERROR: {name}={raw!r} is not a valid integer.", file=sys.stderr)
        sys.exit(2)


def create_app() -> Flask:
    load_dotenv(HERE / ".env")

    client_id = os.environ.get("MPARTICLE_CLIENT_ID", "")
    client_secret = os.environ.get("MPARTICLE_CLIENT_SECRET", "")
    account_id = _opt_int("MPARTICLE_ACCOUNT_ID")
    org_id = _opt_int("MPARTICLE_ORG_ID")
    default_workspace_id = _opt_int("MPARTICLE_WORKSPACE_ID")
    pod = os.environ.get("MPARTICLE_POD", "us1").strip().lower() or "us1"
    api_base_override = os.environ.get("MPARTICLE_API_BASE", "").strip() or None
    token_url_override = os.environ.get("MPARTICLE_TOKEN_URL", "").strip() or None

    if not client_id or not client_secret:
        print(
            "ERROR: Set MPARTICLE_CLIENT_ID and MPARTICLE_CLIENT_SECRET in "
            ".env (or env vars) before starting the server.",
            file=sys.stderr,
        )
        sys.exit(2)

    if account_id is None:
        print(
            "ERROR: Set MPARTICLE_ACCOUNT_ID in .env (or env vars). "
            "Find it in the mParticle UI under Setup \u2192 Account Settings.",
            file=sys.stderr,
        )
        sys.exit(2)

    try:
        api_base, token_url = resolve_pod_urls(pod, api_base_override, token_url_override)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)

    client = MParticleClient(
        client_id,
        client_secret,
        api_base=api_base,
        token_url=token_url,
    )
    cache: dict[str, tuple[float, Any]] = {}

    def cached(key: str, ttl: int, loader):
        now = time.time()
        entry = cache.get(key)
        if entry and now - entry[0] < ttl:
            return entry[1]
        value = loader()
        cache[key] = (now, value)
        return value

    app = Flask(__name__, static_folder=None)

    @app.get("/")
    def index():
        return send_from_directory(TEMPLATES_DIR, "index.html")

    @app.get("/api/workspaces")
    def api_workspaces():
        try:
            workspaces = cached(
                f"ws:{account_id}",
                WORKSPACES_TTL_SEC,
                lambda: client.list_workspaces(account_id),
            )
            slim = [
                {
                    "id": w.get("id"),
                    "name": w.get("name"),
                    "created_on": w.get("created_on"),
                }
                for w in workspaces
            ]
            slim.sort(key=lambda w: (w["name"] or "").lower())
            return jsonify({"account_id": account_id, "workspaces": slim})
        except RuntimeError as e:
            logger.exception("workspaces failed")
            return jsonify({"error": str(e)}), 502

    @app.get("/api/audiences")
    def api_audiences():
        ws_param = request.args.get("workspace_id")
        workspace_id: int | None
        try:
            workspace_id = int(ws_param) if ws_param else None
        except ValueError:
            return jsonify({"error": "workspace_id must be an integer"}), 400

        try:
            # Always fetch account-wide and filter — single network call covers
            # both the "all workspaces" view and any single-workspace view.
            all_audiences = cached(
                f"aud:{account_id}",
                AUDIENCES_TTL_SEC,
                lambda: client.list_audiences(account_id),
            )
            if workspace_id is not None:
                filtered = [
                    a
                    for a in all_audiences
                    if any(
                        w.get("id") == workspace_id
                        for w in (a.get("workspaces") or [])
                    )
                ]
            else:
                filtered = all_audiences

            slim = []
            for a in filtered:
                outputs = [
                    o.get("provider_name")
                    for o in (a.get("connected_outputs") or [])
                    if o.get("provider_name")
                ]
                ws_meta = [
                    {"id": w.get("id"), "name": w.get("name")}
                    for w in (a.get("workspaces") or [])
                ]
                slim.append(
                    {
                        "id": a.get("id"),
                        "name": a.get("name"),
                        "external_name": a.get("external_name"),
                        "size": a.get("size"),
                        "status": a.get("status"),
                        "is_calculated": a.get("is_calculated"),
                        "last_modified_on": a.get("last_modified_on")
                        or a.get("created_on"),
                        "connected_outputs": outputs,
                        "workspaces": ws_meta,
                    }
                )
            return jsonify(
                {
                    "account_id": account_id,
                    "workspace_id": workspace_id,
                    "audiences": slim,
                }
            )
        except RuntimeError as e:
            logger.exception("audiences failed")
            return jsonify({"error": str(e)}), 502

    @app.get("/api/config")
    def api_config():
        return jsonify(
            {
                "account_id": account_id,
                "org_id": org_id,
                "default_workspace_id": default_workspace_id,
                "pod": pod,
                "api_base": api_base,
            }
        )

    @app.get("/api/health")
    def health():
        return jsonify({"ok": True, "account_id": account_id, "pod": pod})

    return app


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    app = create_app()
    # Re-read so we can print the resolved pod / account in the banner.
    pod = os.environ.get("MPARTICLE_POD", "us1").strip().lower() or "us1"
    account_id = os.environ.get("MPARTICLE_ACCOUNT_ID", "?")
    print(
        f"\nmParticle Audience Inspector — UI running at http://{HOST}:{PORT}"
        f"  (pod={pod}, account={account_id})\n"
    )
    # Use Flask's built-in server. This is a local dev tool, not production.
    app.run(host=HOST, port=PORT, debug=False, use_reloader=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

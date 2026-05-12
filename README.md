# mParticle Audience Inspector

A small, self-contained tool for inspecting the **active Real-time Audiences**
in your mParticle account, along with their current sizes, statuses, and
connected outputs.

Comes with two interfaces sharing the same code:

- A **web UI** at `http://127.0.0.1:8765` — searchable, filterable, with
  per-workspace views and the ability to pin any audience by ID.
- A **CLI** for terminal output, CSV export, and scripting.

It talks to the mParticle Platform API and runs **entirely on your machine**.
Credentials never leave your laptop and the server only binds to the loopback
interface (`127.0.0.1`).

---

## Prerequisites

- **Python 3.10 or newer** (`python3 --version` to check)
- An **mParticle Platform API credential** with the **Platform** scope
- Your **Account ID** from the mParticle UI

If you don't have a Platform API credential yet, see
[Getting credentials](#getting-credentials) below.

---

## Quickstart

```bash
# 1. Get the code (clone or unzip the archive you were sent)
cd mparticle-audience-inspector

# 2. Create an isolated Python environment and install dependencies
python3 -m venv .venv
source .venv/bin/activate           # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 3. Configure credentials
cp .env.example .env                # Windows: copy .env.example .env
#   then open .env in your editor and set ALL of these:
#     MPARTICLE_CLIENT_ID       (from mParticle UI: Setup → API Credentials)
#     MPARTICLE_CLIENT_SECRET   (same place)
#     MPARTICLE_ACCOUNT_ID      (mParticle UI: Setup → Account Settings)
#     MPARTICLE_POD             (us1 / us2 / eu1 / au1 — see below)

# 4. Start the web UI
python server.py
# → mParticle Audience Inspector — UI running at http://127.0.0.1:8765
```

Open the URL in your browser. That's it.

---

## Getting credentials

Inside the mParticle UI:

1. Go to **Setup → API Credentials → Add Credential**.
2. **Type:** Platform.
3. **Selected APIs:** make sure **Platform** is ticked.
4. Save, then copy the **Client ID** and **Client Secret** into `.env`.

To find your **Account ID**:

- **Setup → Account Settings → Account ID** (sometimes labelled `Account ID`
  in the URL of the UI).
- ⚠ This is **not** the same as a Workspace ID or Org ID. Using the wrong one
  will produce a `404` from the API.

To find your **Pod / region**:

- Look at the URL you use to log into mParticle:
  - `app.mparticle.com`      → `us1` (the default; you can omit `MPARTICLE_POD`)
  - `app.us2.mparticle.com`  → `us2`
  - `app.eu1.mparticle.com`  → `eu1`
  - `app.au1.mparticle.com`  → `au1`

---

## Web UI

Run `python server.py` and open `http://127.0.0.1:8765`.

You'll see:

- **Workspace filter** — narrow the table to a single workspace, or view all.
- **Search** — incremental filter by audience name, ID, or connected output.
- **Add by ID** — paste an audience ID to pin it to the view (useful for
  inspecting nested audiences that the parent-of view hides).
- **Sortable columns** — ID, Name, Size, Status, Connected outputs, Last
  modified.
- **Refresh** — force a fresh fetch (audiences are cached server-side for 60s,
  workspaces for 5min, to avoid hammering the API).

The bottom of the page has two reference panels covering **what the API does
and doesn't return** and the **security/deployment model** — read them once
before sharing results with stakeholders.

To change the port: `MPARTICLE_UI_PORT=9000 python server.py`.

---

## CLI

For terminal output or CSV export:

```bash
# All audiences in the configured account (uses MPARTICLE_ACCOUNT_ID from .env)
python mparticle_audiences.py

# Pass an account ID explicitly
python mparticle_audiences.py --account-id <ACCOUNT_ID>

# Filter to a single workspace
python mparticle_audiences.py --workspace-id <WORKSPACE_ID>

# Export to CSV
python mparticle_audiences.py --csv audiences.csv

# Just list the workspaces in the account
python mparticle_audiences.py --list-workspaces

# Raw JSON (useful for piping into jq)
python mparticle_audiences.py --json

# Override the pod from the command line
python mparticle_audiences.py --pod eu1

# Verbose request logging
python mparticle_audiences.py -v
```

Run `python mparticle_audiences.py --help` for the full list of flags.

---

## What the API does (and doesn't) return

This tool surfaces exactly what the mParticle Platform API returns from
`GET /v1/audiences`. The API is intentionally limited to:

- **Active Real-time Audiences** — audiences with `status: active`.

It does **not** expose:

- **Composable Audiences** (warehouse-native)
- **Predictive Audiences** built in the Predictions UI
- **A/B test variations** nested under a parent audience
- **Draft, paused, or inactive** audiences of any type
- **Parent groupings** in audience trees — the API returns leaf children only,
  even when the mParticle UI shows them indented under a parent

A few additional quirks you may notice:

- **Negative sizes** (e.g. `-5`, `-3`) can appear for audiences that are
  branches of a split — typically A/B test arms or "Remaining users" buckets.
  The mParticle web UI clamps these to `0`; this tool deliberately shows the
  raw API value so you can audit it.
- **Sizes can be `null` / "n/a"** for newly-created audiences that haven't
  been calculated yet.

See the [Audiences API reference](https://docs.mparticle.com/developers/apis/platform/audiences/)
for the upstream documentation.

---

## Configuration reference

All values are read from `.env` (or the process environment).

| Variable | Required? | Description |
|---|---|---|
| `MPARTICLE_CLIENT_ID`        | ✅ | Platform API Client ID |
| `MPARTICLE_CLIENT_SECRET`    | ✅ | Platform API Client Secret |
| `MPARTICLE_ACCOUNT_ID`       | ✅ | Account ID from the mParticle UI |
| `MPARTICLE_POD`              | ✅ | One of `us1`, `us2`, `eu1`, `au1` — **must match your account's region** |
| `MPARTICLE_ORG_ID`           |    | Display-only, shown in the UI header |
| `MPARTICLE_WORKSPACE_ID`     |    | Workspace to preselect in the dropdown |
| `MPARTICLE_API_BASE`         |    | Override the API base URL (advanced) |
| `MPARTICLE_TOKEN_URL`        |    | Override the OAuth token URL (advanced) |
| `MPARTICLE_UI_PORT`          |    | Web UI port (default `8765`) |

> `MPARTICLE_POD` has a placeholder default of `us1` in `.env.example` so the
> file is syntactically valid out of the box — but you **must** change it if
> your account is on `us2`, `eu1`, or `au1`, otherwise every API call will
> 404. Check the URL of the mParticle UI when you're logged in.

---

## Troubleshooting

### `Set MPARTICLE_CLIENT_ID and MPARTICLE_CLIENT_SECRET …`
You haven't created `.env` yet, or it's missing one of the credentials.
Run `cp .env.example .env` and fill in the values.

### `Set MPARTICLE_ACCOUNT_ID in .env …`
The Account ID isn't set. Find it under **Setup → Account Settings** in the
mParticle UI and paste it into `.env`.

### `HTTP 401 — invalid_client` (or similar)
Your Client ID / Client Secret are wrong, or were rotated. Re-copy them from
the mParticle UI.

### `HTTP 403 — Service not enabled within domain`
The Client Credential doesn't have the **Platform** API ticked. Edit it in
the mParticle UI and re-tick **Platform** under **Selected APIs**.

### `HTTP 404` from `/v1/workspace` or `/v1/audiences`
Almost always means **`MPARTICLE_POD` doesn't match your account's region**.
Check the URL of the mParticle UI when you're logged in
(`app.us2.mparticle.com` → `us2`, etc.) and update `.env`. The other
possibility is a wrong `MPARTICLE_ACCOUNT_ID` — note that this is the
Account ID, not a Workspace ID or Org ID.

### Only a handful of audiences show up, but the mParticle UI shows many more
Expected — see [What the API does (and doesn't) return](#what-the-api-does-and-doesnt-return).
Composable Audiences, Predictive Audiences, A/B test variations, and draft
audiences are intentionally excluded by the API. Inactive audiences are also
excluded. Use the **Add by ID** field in the web UI to pin a specific
audience if you want to inspect it.

### `Address already in use`
Port 8765 is already taken by another process. Either stop the other
process, or run with a different port: `MPARTICLE_UI_PORT=9000 python server.py`.

### The page is empty / nothing loads
Open the browser dev console for errors, and check the terminal where
`server.py` is running — upstream API errors are printed there with full
context.

---

## Security model

This tool is designed to be safe to run on a customer laptop:

- **Credentials are read from `.env` on the server only.** They are never
  embedded in any HTML, JSON, or static asset served to the browser.
- **The server binds to `127.0.0.1` (loopback).** It is not reachable from
  any other machine on the network — running it on a coffee-shop Wi-Fi is
  safe.
- **OAuth tokens are cached in memory** and refreshed ~60 seconds before
  expiry. They are not persisted to disk.
- **Server-side caching:** audiences (60 s) and workspaces (5 min) to avoid
  redundant API calls. The Refresh button forces a fresh fetch.
- **`.env` is `.gitignore`'d** — if you publish the project to a git host,
  your credentials will not be included.

If you want to be extra-cautious before sharing this tool with a customer,
delete the bundled `.env` file from your archive and confirm `.env.example`
contains only placeholder values.

---

## File layout

```
mparticle-audience-inspector/
├── README.md                 # this file
├── LICENSE                   # Apache License 2.0
├── .env.example              # template for your credentials
├── .gitignore                # excludes .env, .venv/, __pycache__/, *.csv
├── requirements.txt          # Python dependencies (Flask, requests)
├── mparticle_audiences.py    # core client + CLI entry point
├── server.py                 # Flask web server for the UI
└── templates/
    └── index.html            # single-file UI (HTML + CSS + JS)
```

No build step, no node_modules, no Docker — just Python and a single
self-contained HTML file.

---

## License

Licensed under the [Apache License, Version 2.0](LICENSE). You're free to use,
modify, and redistribute this tool subject to the terms of that license. Your
use of the underlying mParticle Platform API is governed by your separate
agreement with mParticle.

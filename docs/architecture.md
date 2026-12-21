# Architecture

The companion is one Python package with three parts, plus a small React frontend for the
server's OAuth consent and account dashboard:

```
terminal, coding agent ──▶ hexa CLI ─────────┐
                                             ├──▶ library ──▶ OpenHEXA API
AI client (MCP) ─────────▶ Companion server ─┤
  └─ sandboxed hexa ─────▶   /graphql/ proxy ┘
```

| Part | Code | Role |
| --- | --- | --- |
| Library | `src/openhexa/companion/` | Workspace operations over the OpenHEXA GraphQL API |
| CLI | `src/openhexa/companion/cli/` | The `hexa` command, including local pipeline runs |
| Server | `src/openhexa/companion/server/` | OAuth, policy enforcement, MCP tools, guardrailed GraphQL proxy and `/api/*` |
| Frontend | `frontend/` | Vite + React + TypeScript + Tailwind + shadcn/ui app for `/connect` and `/account` |

The CLI and the MCP server both call the library. The server's dependencies are in
the `server` extra, so installing the CLI doesn't pull them in.

## Principles

- **No changes to OpenHEXA.** Everything goes through the public API, with workspace
  tokens, so the companion can do what a token allows and nothing more.
- **One workspace at a time.** A library client, a `hexa` project and a CLI proxy session
  each work with one workspace. The server holds one encrypted token per workspace.
- **No hosted compute or dataset proxying.** The server never processes data or proxies
  dataset/file bytes: downloads and uploads go directly between the user's sandbox and
  OpenHEXA's storage via signed URLs.

## Library

`Client` (`client.py`) is the entry point, with an attribute per area: `datasets`,
`files`, `database`, `saved_queries`, `connections`, `pipelines`, `runs` and `webapps`.
It takes credentials explicitly, never reads configuration, and shares HTTP/GraphQL
transport, pagination, file transfers and exceptions in `transport.py`.

## CLI

Flat modules in `src/openhexa/companion/cli/`, with shared config, output formatting,
parameter parsing and error handling in `cli/common.py`. Configuration is read from the
environment and `.env`.

`hexa local run` starts the pipeline image with a small stand-in for the OpenHEXA API,
which serves the local copies and forwards everything else to the workspace. The
pipeline runs unchanged, with the image's own SDK. The host-side commands live in
`cli/local.py`, and the container entrypoint + stand-in server live in `cli/runtime.py`.
`cli/runtime.py` is intentionally standalone (stdlib + `graphql-core`) so it can be
mounted directly into pipeline containers without installing `openhexa.companion`.

## Server

An ASGI application built on the official MCP Python SDK and Starlette. `server/app.py`
wires the server from flat modules:

- **`server/config.py`**: runtime `Config` and ordered access `Level`s
  (`read_only < builder < full`).
- **`server/store.py`**: SQLite schema (`PRAGMA user_version` migrations) and store for
  OAuth clients/codes/tokens, workspace grants and short-lived CLI sessions. OpenHEXA
  tokens are Fernet-encrypted; all issued tokens are stored only as SHA-256 hashes.
- **`server/oauth.py`**: OAuth authorization server for AI clients.
- **`server/tools/`**: strictly read-only `/mcp` tools (`workspace.py`, `data.py`,
  `pipelines.py`), plus `openhexa_create_cli_session` (`read_only`) and
  `openhexa_request_cli_write_session` (`builder` or `full`, write-annotated for harness
  approval).
- **`server/proxy.py`** and **`server/proxy_ownership.py`**: `POST /graphql/` proxy for
  short-lived CLI sessions. Parses every request with `graphql-core`, enforces
  structural invariants (blocking graph escapes and secrets, rejecting aliases on
  scrubbed fields), checks declarative `QUERY_RULES` and `MUTATION_RULES` against the
  effective `Level`, verifies workspace ownership on ID-based lookups/mutations,
  unconditionally wipes `config` and `configuration` from responses, and enforces
  body-size and upload-concurrency guardrails.
- **`server/api.py`**: JSON endpoints (`/api/connect`, `/api/account/*`) and static SPA
  serving for `frontend/dist`.

## Skills

`skills/` holds the `openhexa-cli` and `openhexa-mcp` agent skills. They are
attached to each GitHub release.

## Stack

Python 3.13+, uv, click, httpx2, pydantic, the MCP Python SDK with Starlette and uvicorn,
graphql-core, SQLite and cryptography; Vite, React, TypeScript, Tailwind CSS and
shadcn/ui for `frontend/`. Tests use pytest; linting and type checks use ruff and pyrefly.

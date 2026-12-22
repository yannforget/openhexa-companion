# MCP

The Companion server exposes a remote MCP endpoint for AI chat clients such as Claude.
To add it to a client, see the
[README](../README.md#in-claude-and-chat-clients-mcp-server).

## Access and CLI sessions

Direct MCP tools are read-only. Connected clients receive their own OAuth credentials,
never your OpenHEXA tokens, and SQL queries are read-only and recorded in OpenHEXA's
audit log under your name.

When an AI client also has a shell sandbox, it can mint a short-lived `hexa` CLI session
that talks to OpenHEXA through Companion's GraphQL proxy:

- `openhexa_create_cli_session` mints a read-only session.
- `openhexa_request_cli_write_session` prompts you for approval in the client UI and
  mints a `write` session (requires the workspace to be set to `Write` on the server's
  account page).

See [Access and permissions](access.md) for what each permission level allows, how to
manage workspaces and revoke sessions on the account page, and trust considerations.

## Analysing dataset files

The server gives the client temporary links to the files of a dataset version, valid for
10 minutes to 1 hour depending on the storage. The client reads the files from its code
sandbox (either whole or only the parts it needs, such as columns of a Parquet file) and
analyses them there. The files don't go through the server, except the README of a
version, which the server returns with the dataset.

The sandbox must be allowed to reach OpenHEXA's storage, as described below.

## Network access for cloud sandboxes

MCP tools work as soon as the client is connected. Code running in the client's cloud
sandbox, including `hexa`, follows the sandbox's own network rules, and gets an HTTP 403
from its proxy for hosts that aren't allowed. Add these hosts to the allowed websites in
the client's settings. On Team and Enterprise plans, an organization admin does this.

| Host | Needed for |
| --- | --- |
| Your Companion server, such as `openhexa-companion.fly.dev` | `hexa` CLI sessions |
| `storage.googleapis.com` for hosted OpenHEXA | Reading and uploading dataset and workspace files |

For other OpenHEXA instances, ask the administrator where files are stored.

Polars reads remote Parquet files in place without any extension. DuckDB needs its
`httpfs` extension (`extensions.duckdb.org`), which works locally but fails behind
HTTPS-only cloud sandbox proxies because DuckDB downloads extensions over plain HTTP —
in those sandboxes, use Polars or download the file first.

## Limits

- File analysis needs storage that the client's sandbox can reach. It doesn't work with
  instances that keep files on their own disk or in private storage.
- Each workspace needs its own token.
- One server serves one OpenHEXA instance.
- Direct MCP tools are read-only; writes, publishing, and pipeline runs go through
  `hexa` (locally or via an approved `openhexa_request_cli_write_session`).
- It replaces OpenHEXA's built-in MCP server; don't enable both in the same client.

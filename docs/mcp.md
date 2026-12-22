# MCP

The Companion server exposes a remote MCP endpoint for AI chat clients such as Claude.
To add it to a client, see the
[README](../README.md#in-claude-and-chat-clients-mcp-server).

## Access and CLI sessions

MCP tools are always read-only. Connected clients receive their own OAuth credentials,
never your OpenHEXA tokens, and SQL queries are read-only and recorded in OpenHEXA's
audit log under your name.

If an AI client also has a shell sandbox, it can run `hexa` commands there. It first asks
Companion for a temporary session, valid for 2 hours:

- `openhexa_create_cli_session` creates a read-only session.
- `openhexa_request_cli_write_session` creates a session that can also make changes. The
  workspace must be set to Write on the account page, and AI clients normally ask for your
  approval first.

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
the client's settings. On Team and Enterprise plans, an organization admin usually does
this.

| Host | Needed for |
| --- | --- |
| Your Companion server, such as `openhexa-companion.fly.dev` | `hexa` CLI sessions |
| `storage.googleapis.com` for hosted OpenHEXA | Reading and uploading dataset and workspace files |

For other OpenHEXA instances, ask the administrator where files are stored.

The account page lists these hosts under **Connect an AI client**, with the connector URL
and the skill:

![The setup instructions on the account page, with the connector URL, the hosts to allow and the skill download](images/setup-instructions.png)

Polars reads remote Parquet files in place without any extension. DuckDB needs its
`httpfs` extension (`extensions.duckdb.org`), which works locally but fails behind
HTTPS-only cloud sandbox proxies because DuckDB downloads extensions over plain HTTP —
in those sandboxes, use Polars or download the file first.

## Limits

- File analysis needs storage that the client's sandbox can reach. It doesn't work with
  instances that keep files on their own disk or in private storage.
- Each workspace needs its own token.
- One server serves one OpenHEXA instance.
- MCP tools can't make changes. Publishing, editing and running pipelines go through
  `hexa`, on your computer or in the client's sandbox.
- It replaces OpenHEXA's built-in MCP server; don't enable both in the same client.

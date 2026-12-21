# MCP

The companion's remote MCP server lets AI chat clients such as Claude work with your
OpenHEXA workspaces. To add it to a client, see the [README](../README.md#the-mcp-server).

## Access

Direct MCP tools are **strictly read-only**. When you connect a client, the server opens a
page where you enter a token and choose a permission level for each workspace—governing
what `hexa` CLI sessions the client may request:

- **Read-only**: read datasets, files, database tables and SQL, saved queries, pipelines
  and webapps. No changes to the workspace.
- **Builder** *(default)*: Read-only plus CLI sessions that edit documentation and saved
  queries, publish datasets, upload private workspace files and publish private webapps.
  Deletes, public exposure, pipeline runs/deploys and secret reads stay off.
- **Full**: Builder plus CLI sessions that run and deploy pipelines, delete items and
  publish public webapps or files. Raw database passwords, connection secrets and pipeline
  parameter values remain hidden.

The client gets its own OAuth credentials, never your OpenHEXA tokens. On `/account`, you
can change presets, disconnect a client, forget a workspace token, or revoke active CLI
sessions immediately. Changes to presets take effect on the next request, including for
active CLI sessions. Forgetting a token doesn't revoke it in OpenHEXA: if it may have
leaked, revoke it there too.

## CLI sessions for sandboxed agents

When an AI client has a shell sandbox, it can call `openhexa_create_cli_session` (read-only)
or `openhexa_request_cli_write_session` (prompts for approval, capped by the workspace's
preset) to mint a short-lived token pointing `hexa` at the companion's guardrailed
`/graphql/` proxy. Dataset and file bytes still transfer directly between the sandbox and
OpenHEXA's storage.

The server's operator can access the tokens it stores. Use a server run by someone you
trust, or run your own.

A client that isn't used for 30 days must connect again.

Tools that change a workspace are marked as such, so clients can ask you before using
them. SQL queries are read-only and recorded in OpenHEXA's audit log under your name.

## Analysing dataset files

The server gives the client temporary links to the files of a dataset version, valid
for 10 minutes to 1 hour depending on the storage. The client reads the files from its
code sandbox, either whole or only the parts it needs, such as columns of a Parquet
file, and analyses them there. The files don't go through the server, except the
README of a version, which the server returns with the dataset.

The sandbox must be allowed to reach OpenHEXA's storage. For hosted OpenHEXA, add
`storage.googleapis.com` to the allowed websites of Claude's code sandbox, in its
settings. On Team and Enterprise plans, an organization admin does this. For other
instances, ask the administrator where dataset files are stored.

To query Parquet files in place with DuckDB, the sandbox also needs DuckDB's `httpfs`
extension, which DuckDB downloads from `extensions.duckdb.org` the first time it is used:
allow that host too. Polars reads the files without any extension.

## Limits

- File analysis needs storage that the client's sandbox can reach. It doesn't work with
  instances that keep files on their own disk or in private storage.
- Each workspace needs its own token.
- One server serves one OpenHEXA instance.
- Direct MCP tools are strictly read-only; all writes, publishing and pipeline runs go
  through `hexa` (with a local `.env` or an approved `openhexa_request_cli_write_session`).
- It replaces OpenHEXA's built-in MCP server; don't enable both in the same client.

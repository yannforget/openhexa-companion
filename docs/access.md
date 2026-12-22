# Access and permissions

An OpenHEXA Companion server stores your workspace tokens encrypted and lets you connect
both AI chat clients (via OAuth) and local `hexa` sessions (via `hexa auth login`)
without keeping raw OpenHEXA tokens in `.env` files or giving them to agents.

## Ways to authenticate `hexa`

- **Sign in through Companion (recommended):** run `hexa auth login https://openhexa-companion.fly.dev`
  (add `--no-browser` over SSH or on headless machines). Put only `OPENHEXA_WORKSPACE=<slug>`
  in `.env`. `hexa` and `Client.from_env()` automatically mint and refresh short-lived
  proxy sessions scoped to that workspace.
- **Direct workspace token:** set `OPENHEXA_URL`, `OPENHEXA_WORKSPACE`, and
  `OPENHEXA_TOKEN` in `.env` or environment variables. Useful for CI (see
  [Deploying from CI](ci.md)) or standalone local use without a Companion server.

## Permission levels

When you sign in on the Companion server, you choose a permission level for each
workspace. Direct MCP tools are always read-only; the workspace level controls what
`hexa` CLI sessions (local or in an agent sandbox) are allowed to do through the
Companion server's GraphQL proxy:

- **Read-only** *(default)*: read datasets, files, database tables and read-only SQL,
  saved queries, pipelines, runs, and webapps. No changes to the workspace.
- **Write:** everything in Read-only, plus editing workspace docs and saved queries,
  publishing datasets, uploading files, publishing webapps, running and deploying
  pipelines, and deleting items.

Raw database passwords, webhook URLs, connection secrets, and pipeline parameter values
stay hidden through the proxy at every level. `hexa` can read the secrets of a connection
only after you approve the request in your browser, once per request.

## Managing workspaces, devices, and sessions

Visit your Companion server's account page (for example
`https://openhexa-companion.fly.dev/account`) to:

- add or remove workspaces and replace rejected tokens;
- choose which workspaces each connected client can access, and raise or lower its
  permission level (changes take effect on the next request, including for active CLI
  sessions);
- revoke a signed-in device, disconnect an AI client, or revoke active CLI sessions
  immediately.

Connected clients that aren't used for 30 days must sign in again.

Removing a workspace deletes its token from the Companion server, but does not revoke it
in OpenHEXA. If a token may have leaked, revoke it in OpenHEXA as well.

## Trust and data handling

- **Direct storage transfers:** dataset and workspace file bytes travel directly between
  your machine or sandbox and OpenHEXA's storage via signed URLs, never through the
  Companion server.
- **Operator trust:** the Companion server encrypts stored workspace tokens with its
  server secret key, so its operator can access them. Use a server run by someone you
  trust, or [host your own](deployment.md).

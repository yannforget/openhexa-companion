# Access and permissions

An OpenHEXA Companion server stores your workspace tokens encrypted and lets you connect
both AI chat clients (via OAuth) and local `hexa` sessions (via `hexa auth login`)
without keeping raw OpenHEXA tokens in `.env` files or giving them to agents.

## Ways to authenticate `hexa`

- **Sign in through Companion (recommended):** run `hexa auth login https://openhexa-companion.fly.dev`
  (add `--no-browser` over SSH or on headless machines). Put only `OPENHEXA_WORKSPACE=<slug>`
  in `.env`. `hexa` and `Client.from_env()` then create and refresh temporary sessions
  for that workspace.
- **Direct workspace token:** set `OPENHEXA_URL`, `OPENHEXA_WORKSPACE`, and
  `OPENHEXA_TOKEN` in `.env` or environment variables. Useful for CI (see
  [Deploying from CI](ci.md)) or standalone local use without a Companion server.

## Permission levels

When you connect an AI client or sign in with `hexa`, you choose a permission level for
each workspace. MCP tools are always read-only. The level controls what `hexa` commands
can do, on your computer or in a client's sandbox:

- **Read-only** *(default)*: read datasets, files, database tables, saved queries,
  pipelines, runs and webapps, and run read-only SQL.
- **Write:** read access, plus publishing datasets and webapps, uploading files, deploying
  and running pipelines, saving new queries, editing workspace docs, and deleting
  datasets, files, webapps and pipelines.

You can change the level at any time on the account page:

![The permission menu of a workspace on the account page, with No access, Read-only and Write](images/choose-permission.png)

### Secrets

Database passwords, webhook URLs, connection secrets and pipeline parameter values stay
hidden at both levels. `hexa` can read the secrets of a connection only after you approve
the request in your browser. Each approval is for one request.

![The approval page, showing which client is asking for the secrets of which connection](images/approve-secrets.png)

## Managing workspaces, devices, and sessions

Visit your Companion server's account page (for example
`https://openhexa-companion.fly.dev/account`) to:

- add or remove workspaces and replace rejected tokens;
- choose which workspaces each connected client can access, and raise or lower its
  permission level (changes take effect on the next request, including for active CLI
  sessions);
- disconnect an AI client or a signed-in device, or revoke active CLI sessions.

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

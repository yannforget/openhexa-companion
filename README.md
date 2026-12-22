# OpenHEXA Companion

A Python client library, CLI (`hexa`), and remote MCP server with a GraphQL proxy for
[OpenHEXA](https://www.openhexa.org) workspaces.

Built on OpenHEXA's public GraphQL API with standard workspace tokens, it lets AI chat
clients, coding agents, developers, and Python programs inspect datasets and databases,
run pipelines locally in containers, diagnose failed runs, and publish datasets,
pipelines, or static webapps.

## Contents

- [What's included](#whats-included)
- [In Claude and chat clients (MCP server)](#in-claude-and-chat-clients-mcp-server)
  - [Setup](#setup)
- [In a terminal or coding agent (the `hexa` CLI)](#in-a-terminal-or-coding-agent-the-hexa-cli)
  - [Installation](#installation)
  - [Configuration](#configuration)
  - [What `hexa` can do](#what-hexa-can-do)
  - [Using `hexa` with coding agents](#using-hexa-with-coding-agents)
- [In Python](#in-python)
- [Development](#development)

## What's included

- **[Companion server (remote MCP + auth proxy)](#in-claude-and-chat-clients-mcp-server):**
  an OAuth server for AI chat clients (such as Claude) and browser-based
  `hexa auth login` (so workspace tokens don't have to live in `.env`). Direct MCP tools
  are read-only (dataset exploration via signed URLs, read-only SQL, run diagnosis).
  Sandboxed agents and local `hexa` sessions mint short-lived, permission-scoped proxy
  sessions managed on the server's account page.
- **[`hexa` CLI](#in-a-terminal-or-coding-agent-the-hexa-cli):** a CLI built for both
  people and agents, as well as CI. Covers searching and downloading data, querying the
  database, publishing datasets, files, and static webapps, diagnosing runs, and testing
  pipelines locally in Docker or Podman.
- **[`openhexa.companion` Python library](#in-python):** the typed Python client
  underneath both the CLI and the server, usable directly in any Python code (scripts,
  libraries, services, or pipelines).
- **Agent skill (`openhexa-companion`):** a downloadable skill that gives AI clients
  and coding agents context on OpenHEXA's data model, local testing, and workspace
  workflows across both MCP and `hexa`.

> **Getting a workspace token:** Both the Companion server and direct `hexa` setups use
> a workspace token. In OpenHEXA, open your account page and copy the token of the
> workspace under **Access tokens**.

---

## In Claude and chat clients (MCP server)

The MCP server is built for chat clients with a code sandbox, such as Claude. Instead of
sending dataset rows through the chat, it gives the client temporary links to dataset
files so it can analyse full CSV or Parquet files in Python alongside database queries.

What you can ask your AI client to do:

- explore a workspace, read dataset descriptions, changelogs and small workspace docs,
  and analyse complete dataset files in its code sandbox;
- inspect database schemas, run read-only SQL queries, and read saved Data Studio
  queries;
- diagnose failing pipelines from run statuses, logs and the pipeline code that ran;
- mint short-lived, scoped `hexa` CLI sessions when the client has a shell sandbox.

Direct MCP tools are read-only. Writes, publishing, and pipeline runs go through the
[`hexa` CLI](#in-a-terminal-or-coding-agent-the-hexa-cli), either locally or through an
approved CLI write session.

### Setup

1. Add `https://openhexa-companion.fly.dev/mcp` as a remote MCP server in your AI client.
   *(If you use OpenHEXA's built-in MCP server, disable it in that client so the two sets
   of tools don't overlap.)*
2. Connect, and enter the workspace slug and token for each workspace the client may
   access. You can add or remove workspaces later on the
   [account page](https://openhexa-companion.fly.dev/account).
3. If the client runs code in a cloud sandbox, allow the sandbox to reach the Companion
   server (`openhexa-companion.fly.dev`) and your OpenHEXA storage host
   (`storage.googleapis.com` for hosted OpenHEXA). See
   [Network access for cloud sandboxes](docs/mcp.md#network-access-for-cloud-sandboxes).
4. Download
   [`openhexa-companion.zip`](https://github.com/yannforget/openhexa-companion/releases/latest/download/openhexa-companion.zip)
   and upload it as a skill in your client. The skill teaches the client how OpenHEXA
   workspaces work and how to investigate data and runs.

See [MCP](docs/mcp.md) for chat client details, [Access and permissions](docs/access.md)
for workspace permission levels and the account page, the
[MCP tool reference](docs/mcp-tools.md) for the full list of tools, and
[Deploying the Companion server](docs/deployment.md) to host your own instance.

---

## In a terminal or coding agent (the `hexa` CLI)

`hexa` covers day-to-day work from a shell, whether you run it yourself or through a
coding agent such as Claude Code or Codex. `hexa local run` runs a pipeline on your
machine in the same container image as OpenHEXA, against real or downloaded workspace
data, with remote writes blocked by default.

https://github.com/user-attachments/assets/93ffd0a2-ebd8-4da5-a32f-9e7b2a267e93

### Installation

Install `hexa` with [uv](https://docs.astral.sh/uv/) (which fetches Python 3.13+
automatically if needed):

```bash
uv tool install git+https://github.com/yannforget/openhexa-companion
```

Running pipelines locally (`hexa local run`) also requires Docker or Podman.

### Configuration

**Option 1: Sign in through OpenHEXA Companion (recommended, no tokens in `.env`)**

```bash
hexa auth login https://openhexa-companion.fly.dev
```

Then put only the workspace slug in `.env` (no `OPENHEXA_TOKEN` needed):

```bash
OPENHEXA_WORKSPACE=my-workspace
```

`hexa` and `Client.from_env()` automatically mint and refresh short-lived proxy
sessions. You can change workspace permission levels or revoke a device anytime on the
Companion server's account page (see [Access and permissions](docs/access.md)). Over SSH
or on headless machines, `hexa auth login --no-browser` prints a URL and accepts a
one-time code from your browser.

**Option 2: Direct OpenHEXA workspace token in `.env`**

```bash
OPENHEXA_URL=https://app.openhexa.org
OPENHEXA_WORKSPACE=my-workspace
OPENHEXA_TOKEN=...
```

Check the connection:

```bash
hexa workspace show
```

### What `hexa` can do

Commands follow `hexa <noun> <verb>` across `workspace`, `search`, `datasets`, `files`,
`database`, `queries`, `connections`, `pipelines`, `runs`, `local`, `webapps`, and
`auth`. Every command prints concise tables or summaries to stdout (and progress notes
to stderr), accepts `--json` for structured output, and returns distinct exit codes. See
the [CLI reference](docs/cli.md), or run `hexa <command> --help`.

**Search across a workspace and inspect datasets:**

```console
$ hexa search malaria
TYPE      REFERENCE          UPDATED           NAME
dataset   malaria-cases      2026-03-14 09:12  Malaria cases by district
pipeline  import-malaria     2026-03-12 18:40  Import malaria indicators
query     monthly-malaria    2026-02-28 11:05  Monthly malaria summary
table     cases_district                       cases_district

$ hexa datasets show malaria-cases
Malaria cases by district (health-demo/malaria-cases)
Latest version: v4

VERSION  CREATED           MESSAGE
v4       2026-03-14 09:12  Add Q1 2026 district totals
v3       2026-01-08 14:22  Backfill 2025 reporting corrections

Weekly confirmed malaria cases aggregated by health district.

$ hexa datasets read malaria-cases README.md --version v4
$ hexa datasets download malaria-cases --version v4 -o data/
$ hexa files download reports/2026/summary.csv
```

**Query the workspace database** (`database query` runs read-only SQL over the API with
no database password; `database exec` sets `PG*` variables for `psql` or other Postgres
tools):

```console
$ hexa database query "select district, sum(cases) as total from cases_district group by 1 order by 2 desc limit 3"
DISTRICT  TOTAL
Kaya      41820
Bobo      38410
Ouaga     29105

$ hexa database tables
$ hexa queries show monthly-malaria
$ hexa database exec -- psql -c "\d cases_district"
```

**Test a pipeline locally in its container image, then deploy and run it** (see
[Local pipeline runs](docs/local-runs.md)):

```console
$ hexa local pull datasets/malaria-cases
$ hexa local run pipelines/import_malaria -p country=BFA
Image: docker.io/blsq/openhexa-blsq-environment:latest
Local: files, dataset malaria-cases (v4)
Remote writes: refused (--allow-remote-writes to allow)
...
Run succeeded in 21 s.
  Messages: 3 info, 1 warning
  Outputs: reports/summary.csv
  New local versions: malaria-cases v5 (2 files)

$ hexa pipelines publish import-malaria pipelines/import_malaria -m "Handle missing districts"
$ hexa pipelines run import-malaria -p country=BFA --wait
```

**Investigate a failing run and fetch the exact code that ran:**

```console
$ hexa runs list import-malaria -n 3
RUN       STATUS   STARTED           DURATION  VERSION  TRIGGER
a94c1f02  failed   2026-03-15 06:00  42 s      v7       scheduled
7b12e409  success  2026-03-14 06:00  38 s      v6       scheduled
3d80aa11  success  2026-03-13 06:00  39 s      v6       manual

$ hexa runs show a94c1f02
Run a94c1f02 of import-malaria, version v7
Status: failed, started 2026-03-15 06:00, 42 s
Started by: ci-bot (scheduled)
Parameters:
  country="BFA"
Messages:
  ERROR    Column 'district_code' missing in input dataset malaria-cases v4

$ hexa runs logs a94c1f02
$ hexa pipelines download import-malaria --version v7
```

**Publish dataset versions and static webapps** (or automate deploys from GitHub
Actions; see [Deploying from CI](docs/ci.md)):

```bash
hexa datasets publish malaria-cases data/ --version v5 -m "Add Q2 estimates"
hexa webapps publish district-dashboard dist/
```

**Machine-readable output for scripts and agents** (pass `--json` to any command, or set
`HEXA_JSON=1`):

```console
$ hexa datasets show malaria-cases --json
{
  "slug": "malaria-cases",
  "name": "Malaria cases by district",
  "latest_version": "v4",
  ...
}
```

### Using `hexa` with coding agents

Coding agents can use `hexa` directly. Installing the
[`openhexa-companion` skill](skills/openhexa-companion/) gives the agent context on
OpenHEXA's data model, local testing with `hexa local run`, and workspace workflows.

Download
[`openhexa-companion.zip`](https://github.com/yannforget/openhexa-companion/releases/latest/download/openhexa-companion.zip)
and extract it into your agent's skills directory (for example
`~/.claude/skills/openhexa-companion` for Claude Code, or
`.agents/skills/openhexa-companion` in a project).

---

## In Python

`openhexa.companion` is the Python library underneath both the CLI and the MCP server.
Use it directly from any Python code (scripts, libraries, services, or pipelines):

```bash
uv add git+https://github.com/yannforget/openhexa-companion
```

```python
from openhexa.companion import Client

# Reuses OPENHEXA_TOKEN from env/.env, or your local `hexa auth login`:
with Client.from_env() as client:
    version = client.datasets.get_version("population", "v4")
    file = client.datasets.get_file(version, "districts.csv")
    with client.datasets.read(file) as stream:
        data = stream.read()
```

You can also pass credentials explicitly with `Client(url, workspace, token)`.

The client covers datasets, workspace files, the database, saved queries, connections,
pipelines, runs, and webapps. For writing pipeline definitions themselves, use the
[OpenHEXA SDK](https://github.com/BLSQ/openhexa-sdk-python).

---

## Documentation

- [Access and permissions](docs/access.md): Companion sign-in, permission levels, and the account page
- [MCP](docs/mcp.md): chat client setup, sandbox domains, and file analysis
- [Local pipeline runs](docs/local-runs.md): running pipelines locally in containers
- [Deploying from CI](docs/ci.md): GitHub Actions workflows for pipelines and webapps
- [Deploying the Companion server](docs/deployment.md): self-hosting and Fly.io
- [CLI reference](docs/cli.md) and [MCP tool reference](docs/mcp-tools.md)

## Development

```bash
uv sync
uv run pytest -q
uv run ruff format . && uv run ruff check . && uv run pyrefly check
```

Tests run offline by default. `-m workspace` runs tests against the workspace in `.env`,
and `-m container` runs local-pipeline container tests with Docker or Podman.

See [PRODUCT.md](PRODUCT.md) for supported workflows and scope, and
[DESIGN.md](DESIGN.md) for how the codebase is organised.

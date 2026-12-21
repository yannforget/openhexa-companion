# OpenHEXA Companion

Tools for working with [OpenHEXA](https://www.openhexa.org) workspaces alongside AI:
explore and analyse data, query the database, write and test pipelines locally,
investigate runs, and publish datasets, pipelines or webapps.

OpenHEXA Companion is developed separately from `openhexa-app` so it can move fast
without adding complexity to OpenHEXA itself. It uses the public GraphQL API with
standard workspace tokens, needs no changes to OpenHEXA, and is limited to what your
token allows.

## Contents

- [Choosing a setup](#choosing-a-setup)
- [In Claude and chat clients (MCP server)](#in-claude-and-chat-clients-mcp-server)
  - [Setup](#setup)
- [In a terminal or coding agent (the `hexa` CLI)](#in-a-terminal-or-coding-agent-the-hexa-cli)
  - [Installation](#installation)
  - [Configuration](#configuration)
  - [Common workflows](#common-workflows)
  - [Using `hexa` with coding agents](#using-hexa-with-coding-agents)
- [In Python scripts (the library)](#in-python-scripts-the-library)
- [Development](#development)

## Choosing a setup

| How you work | What to use | Best for |
| --- | --- | --- |
| **AI chat client** (Claude on the web or desktop) | [Remote MCP server](#in-claude-and-chat-clients-mcp-server) + `openhexa-mcp` skill | Exploring datasets, querying tables, building charts and reports, diagnosing failed runs, with nothing to install locally |
| **Terminal or coding agent** (Claude Code, Codex, shell) | [`hexa` CLI](#in-a-terminal-or-coding-agent-the-hexa-cli) + `openhexa-cli` skill | Finding and publishing data, testing pipelines locally against workspace data, deploying pipelines and webapps |
| **Python scripts** (outside pipelines) | [`openhexa.companion` library](#in-python-scripts-the-library) | Automating workspace tasks from external scripts or notebooks |

Pipelines themselves still use the [OpenHEXA SDK](https://github.com/BLSQ/openhexa-sdk-python)
(`openhexa.sdk`).

> **Getting a workspace token:** Both the MCP server and `hexa` use a workspace token.
> In OpenHEXA, open your workspace, go to **Pipelines → Create**, and copy the token
> shown in the CLI tab.

---

## In Claude and chat clients (MCP server)

The MCP server is built for chat clients with a code sandbox, such as Claude. Instead of
sending dataset rows through the chat, it gives the client temporary links to dataset
files so it can analyse full CSV or Parquet files in Python and cross-check them against
database tables.

What you can ask your AI client to do:

- explore a workspace, read dataset descriptions, changelogs and small workspace docs,
  and analyse complete dataset files in its code sandbox;
- inspect database schemas, run read-only SQL queries, and read saved Data Studio
  queries;
- diagnose failing pipelines from run statuses, logs and the pipeline code that ran;
- mint short-lived, guardrailed `hexa` CLI sessions when the client has a shell sandbox.

Direct MCP tools are strictly read-only. All writes, publishing and pipeline runs go
through the [`hexa` CLI](#in-a-terminal-or-coding-agent-the-hexa-cli) (locally or via
an approved CLI write session).

### Setup

1. Add `https://openhexa-companion.fly.dev/mcp` as a remote MCP server in your AI client.
   *(If you use OpenHEXA's built-in MCP server, disable it in that client so the two sets
   of tools don't overlap.)*
2. Connect, and enter the workspace slug and token for each workspace the client may
   access. You can add or remove workspaces later on the
   [account page](https://openhexa-companion.fly.dev/account).
3. Allow the client's code sandbox to reach your OpenHEXA storage host
   (`storage.googleapis.com` for hosted OpenHEXA, plus `extensions.duckdb.org` if using
   DuckDB on Parquet; see [Analysing dataset files](docs/mcp.md#analysing-dataset-files)).
4. Download `openhexa-mcp.zip` from the
   [latest release](https://github.com/yannforget/openhexa-companion/releases/latest) and
   upload it as a skill in your client. The skill teaches the client how OpenHEXA
   workspaces work and how to investigate data and runs.

See [MCP](docs/mcp.md) for how access and permissions work, the
[MCP tool reference](docs/mcp-tools.md) for the full list of tools, and
[Deploying the MCP server](docs/deployment.md) to host your own instance.

<details>
<summary>How the MCP tools are designed for models</summary>

- Results are typed and include the identifiers needed for follow-up calls.
- Tools are marked as read-only, creating or destructive, so clients ask before making
  changes.
- Responses are bounded. When a list or query result is truncated, it says so and
  explains how to fetch the rest.
- Large files stay out of the conversation and go straight from storage to the client's
  code sandbox.
- Workflows and judgement live in the `openhexa-mcp` skill rather than in tool
  descriptions.

</details>

---

## In a terminal or coding agent (the `hexa` CLI)

`hexa` covers day-to-day work from a shell, whether you run it yourself or through a
coding agent such as Claude Code or Codex. `hexa local run` runs an SDK pipeline on your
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

**Option 1 — Sign in through OpenHEXA Companion (recommended, no tokens in `.env`):**

```bash
hexa auth login https://openhexa-companion.fly.dev
```

Then put only the workspace slug in `.env` (no `OPENHEXA_TOKEN` needed):

```bash
OPENHEXA_WORKSPACE=my-workspace
```

`hexa` and `Client.from_env()` automatically mint and refresh short-lived, guardrailed
proxy sessions. You can adjust workspace permission levels or revoke a device anytime on
the Companion `/account` page. Over SSH or headless machines, `hexa auth login --no-browser`
prints a URL and accepts a one-time code from your browser.

**Option 2 — Direct OpenHEXA workspace token in `.env`:**

```bash
OPENHEXA_URL=https://app.openhexa.org
OPENHEXA_WORKSPACE=my-workspace
OPENHEXA_TOKEN=...
```

Check the connection:

```bash
hexa workspace show
```

### Common workflows

Commands follow the `hexa <noun> <verb>` pattern across `workspace`, `search`,
`datasets`, `files`, `database`, `queries`, `connections`, `pipelines`, `runs`, `local`
and `webapps`. See the [CLI reference](docs/cli.md), or run `hexa <command> --help`.

**Find, inspect and download data:**

```bash
hexa search malaria
hexa datasets show population
hexa datasets read population README.md --version v4
hexa datasets download population --version v4 -o data/
hexa files download reports/2025/summary.csv
```

**Query the workspace database** (`database exec` sets `PG*` variables so you don't have
to copy passwords):

```bash
hexa database tables
hexa queries show monthly-cases
hexa database exec -- psql -c "select district, sum(cases) from cases group by 1"
```

**Publish a dataset version:**

```bash
hexa datasets publish population data/ --version 2026-q1 -m "Add Q1 estimates"
```

**Develop, test locally and deploy a pipeline** (see [Local pipeline runs](docs/local-runs.md)):

```bash
hexa local pull datasets/population
hexa local run pipelines/import_data -p country=BFA
hexa pipelines publish import-data pipelines/import_data -m "Handle missing districts"
hexa pipelines run import-data -p country=BFA --wait
```

**Investigate a run:**

```bash
hexa runs list import-data
hexa runs logs <run-id> -f
hexa pipelines download import-data --version v7
```

**Publish a static webapp:**

```bash
hexa webapps publish district-dashboard dist/
```

To deploy pipelines and webapps from GitHub Actions, see [Deploying from CI](docs/ci.md).

### Using `hexa` with coding agents

Coding agents can use `hexa` directly. Pairing it with the
[`openhexa-cli` skill](skills/openhexa-cli/) teaches the agent OpenHEXA's data model,
local testing with `hexa local run`, and when to ask before writing to a workspace.

Download `openhexa-cli.zip` from the
[latest release](https://github.com/yannforget/openhexa-companion/releases/latest) and
extract it into your agent's skills directory (for example `~/.claude/skills/openhexa-cli`
for Claude Code, or `.agents/skills/openhexa-cli` in a project).

<details>
<summary>How <code>hexa</code> is designed for unattended and agent use</summary>

- Consistent `hexa <noun> <verb>` layout and option names across commands.
- Self-contained `--help` on every command, and clear error messages that suggest
  existing slugs or paths when something isn't found.
- `--json` prints JSON on `stdout` and JSON errors on `stderr`.
- Distinct exit codes for not found, permission denied and failed runs.
- Safe defaults without a terminal: deletes need `--yes`, files are never overwritten
  without `--force`, remote writes are blocked in `local run` unless
  `--allow-remote-writes` is passed, and secrets stay hidden unless requested.

</details>

---

## In Python scripts (the library)

`openhexa.companion` is the Python library underneath both the CLI and the MCP server.
Use it when you want to script workspace operations from outside a pipeline:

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
pipelines, runs and webapps. Inside pipelines running on OpenHEXA, use the
[OpenHEXA SDK](https://github.com/BLSQ/openhexa-sdk-python) instead.

---

## Development

```bash
uv sync
uv run pytest -q
uv run ruff format . && uv run ruff check . && uv run pyrefly check
```

Tests run offline by default. `-m workspace` runs tests against the workspace in `.env`,
and `-m container` runs local-pipeline container tests with Docker or Podman.

See [Architecture](docs/architecture.md) for how the codebase is organised.

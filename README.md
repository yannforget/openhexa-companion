# OpenHEXA Companion

Tools for working with [OpenHEXA](https://www.openhexa.org) workspaces alongside AI:
explore and analyse data, query the database, write and test pipelines locally,
investigate runs, and publish datasets, pipelines or webapps.

OpenHEXA Companion is developed independently from `openhexa-app` so it can iterate
quickly on AI-assisted workflows without adding scope to the core platform. Everything goes
through OpenHEXA's public GraphQL API using standard workspace tokens — it requires no
changes to OpenHEXA and respects the exact permissions of your token.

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
| **AI chat client** (Claude on the web or desktop) | [Remote MCP server](#in-claude-and-chat-clients-mcp-server) + `openhexa-mcp` skill | Exploring datasets in full, querying tables, building charts and reports, diagnosing failed runs — with nothing to install locally |
| **Terminal or coding agent** (Claude Code, Codex, Cursor, shell) | [`hexa` CLI](#in-a-terminal-or-coding-agent-the-hexa-cli) + `openhexa-cli` skill | Full workspace work: finding and publishing data, testing pipelines locally against real workspace data, deploying pipelines and webapps |
| **Python scripts** (outside pipelines) | [`openhexa.companion` library](#in-python-scripts-the-library) | Automating workspace tasks from external scripts or notebooks |

Pipelines themselves still use the [OpenHEXA SDK](https://github.com/BLSQ/openhexa-sdk-python)
(`openhexa.sdk`). OpenHEXA Companion works alongside it from outside the pipeline.

> **Getting a workspace token:** Both the MCP server and the `hexa` CLI authenticate with a
> workspace token. In OpenHEXA, open your workspace, go to **Pipelines → Create**, and copy
> the token shown in the CLI tab.

---

## In Claude and chat clients (MCP server)

The companion MCP server is built for chat clients that include a code-execution sandbox,
such as Claude. Instead of streaming or truncating dataset rows through the conversation,
it gives the client temporary links to dataset files so the AI can analyse complete CSV or
Parquet files directly in Python, cross-check them against database tables, and follow
workspace documentation.

What you can ask your AI client to do:

- explore a workspace, read dataset descriptions and changelogs, and analyse complete
  dataset files in its code sandbox (aggregations, joins, quality checks, charts);
- inspect database schemas, run read-only SQL queries, and read or save Data Studio
  queries;
- diagnose failing pipelines by reading run statuses, logs and the exact pipeline version
  that ran, or trigger a run;
- draft or update a workspace homepage or dataset description (always with confirmation).

It intentionally does not upload files, publish dataset versions or deploy pipeline code —
use the [`hexa` CLI](#in-a-terminal-or-coding-agent-the-hexa-cli) for that.

### Setup

1. Add `https://openhexa-companion.fly.dev/mcp` as a remote MCP server in your AI client.
   *(If you already use OpenHEXA's built-in MCP server, disable it in that client so their
   overlapping tools don't confuse the model.)*
2. Connect, and enter the workspace slug and token for each workspace the client may
   access. You can add or remove workspaces later on the
   [account page](https://openhexa-companion.fly.dev/account).
3. Allow the client's code sandbox to reach your OpenHEXA storage host —
   `storage.googleapis.com` for hosted OpenHEXA (plus `extensions.duckdb.org` if using
   DuckDB on Parquet files; see [Analysing dataset files](docs/mcp.md#analysing-dataset-files)).
4. Download `openhexa-mcp.zip` from the
   [latest release](https://github.com/yannforget/openhexa-companion/releases/latest) and
   upload it as a skill in your client. The skill teaches the model how OpenHEXA workspaces
   are structured and how to investigate data and runs reliably.

See [MCP](docs/mcp.md) for how access and permissions work, the
[MCP tool reference](docs/mcp-tools.md) for the full list of tools, and
[Deploying the MCP server](docs/deployment.md) to host your own instance.

<details>
<summary>How the MCP tools are designed for models</summary>

- Results are typed and include the exact identifiers needed for follow-up calls.
- Tools are annotated as read-only, creating or destructive, so clients prompt you before
  making changes.
- Responses are bounded; when a list or query result is truncated, the response states it
  explicitly and explains how to fetch the rest.
- Large files stay out of the context window and flow directly from storage to the
  client's code sandbox.
- Domain judgement and multi-step workflows live in the `openhexa-mcp` skill rather than
  bloating tool descriptions.

</details>

---

## In a terminal or coding agent (the `hexa` CLI)

`hexa` covers day-to-day engineering and data science work from a shell — whether typed by
you or driven by a coding agent such as Claude Code or Codex. In particular, `hexa local run`
executes an SDK pipeline on your machine inside the same container image as OpenHEXA,
against real or locally pulled workspace datasets and connections, while refusing writes to
the remote workspace by default.

https://github.com/user-attachments/assets/93ffd0a2-ebd8-4da5-a32f-9e7b2a267e93

<details>
<summary>Screenshots from this session (pipeline run &amp; deployed webapp)</summary>
<br>
<p>
  <img src="docs/images/hexa-cli-pipeline.png" width="49%" alt="Running, verifying, and scheduling a pipeline with hexa" />
  <img src="docs/images/hexa-cli-webapp.png" width="49%" alt="Interactive static webapp deployed to OpenHEXA" />
</p>
</details>

### Installation

Install `hexa` with [uv](https://docs.astral.sh/uv/) (`uv` automatically fetches an
isolated Python 3.15 runtime if you don't have one installed):

```bash
uv tool install git+https://github.com/yannforget/openhexa-companion
```

Running pipelines locally (`hexa local run`) also requires Docker or Podman.

### Configuration

Create a `.env` file in your project directory:

```bash
OPENHEXA_URL=https://app.openhexa.org
OPENHEXA_WORKSPACE=my-workspace
OPENHEXA_TOKEN=...
```

Verify the connection:

```bash
hexa workspace show
```

### Common workflows

Commands follow a consistent `hexa <noun> <verb>` layout across `workspace`, `search`,
`datasets`, `files`, `database`, `queries`, `connections`, `pipelines`, `runs`, `local` and
`webapps`. See the [CLI reference](docs/cli.md), or run `hexa <command> --help`.

**Find, inspect and download data:**

```bash
hexa search malaria
hexa datasets show population
hexa datasets read population README.md --version v4
hexa datasets download population --version v4 -o data/
hexa files download reports/2025/summary.csv
```

**Query the workspace database** (`database exec` sets `PG*` variables for any command so
you never have to copy passwords):

```bash
hexa database tables
hexa queries sql monthly-cases > monthly_cases.sql
hexa database exec -- psql -c "select district, sum(cases) from cases group by 1"
```

**Publish a dataset version:**

```bash
hexa datasets publish population data/ --name 2026-q1 -m "Add Q1 estimates"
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
hexa pipelines source import-data --version v7
```

**Publish a static webapp:**

```bash
hexa webapps publish district-dashboard dist/
```

To automate pipeline and webapp deployments from GitHub Actions, see
[Deploying from CI](docs/ci.md).

### Using `hexa` with coding agents

Coding agents can run `hexa` directly, and pairing it with the
[`openhexa-cli` skill](skills/openhexa-cli/) teaches the agent OpenHEXA's data model, safe
local testing with `hexa local run`, and confirmation rules before remote writes.

Download `openhexa-cli.zip` from the
[latest release](https://github.com/yannforget/openhexa-companion/releases/latest) and
extract it into your agent's skills directory (for example `~/.claude/skills/openhexa-cli`
for Claude Code, or `.agents/skills/openhexa-cli` in a project).

<details>
<summary>How <code>hexa</code> is designed for unattended and agent use</summary>

- Predictable `hexa <noun> <verb>` structure with uniform option names across commands.
- Self-contained `--help` on every command, and actionable error messages that suggest
  existing slugs or paths when something isn't found.
- `--json` outputs structured JSON on `stdout` and structured errors on `stderr`.
- Distinct exit codes for not found, permission denied and failed runs.
- Safe defaults without a terminal: destructive commands require `--yes`, files are never
  overwritten without `--force`, remote writes are blocked in `local run` unless
  `--allow-remote-writes` is passed, and secrets stay hidden unless requested.

</details>

---

## In Python scripts (the library)

`openhexa.companion` is the Python library underneath both the CLI and the MCP server. Add
it to a project when you want to script workspace operations from outside a pipeline:

```bash
uv add git+https://github.com/yannforget/openhexa-companion
```

```python
from openhexa.companion import Client

with Client("https://app.openhexa.org", "my-workspace", token) as client:
    version = client.datasets.version("population", "v4")
    file = client.datasets.file(version, "districts.csv")
    with client.datasets.read(file) as stream:
        data = stream.read()
```

The client covers datasets, workspace files, the database, saved queries, connections,
pipelines, runs and webapps. Inside pipeline code running on OpenHEXA, continue to use the
[OpenHEXA SDK](https://github.com/BLSQ/openhexa-sdk-python).

---

## Development

```bash
uv sync
uv run pytest -q
uv run ruff format . && uv run ruff check . && uv run pyrefly check
```

Tests run offline by default. `-m workspace` runs tests against the workspace configured in
`.env`, and `-m container` runs local-pipeline container tests with Docker or Podman.

See [Architecture](docs/architecture.md) for how the codebase is organised.

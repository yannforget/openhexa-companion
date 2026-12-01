# OpenHEXA Companion

An experiment towards an agentic data science environment built on
[OpenHEXA](https://www.openhexa.org). It provides tools for AI agents, and the people
working with them, to do real work in OpenHEXA workspaces: explore and analyse data, write
and test pipelines, investigate runs and publish results.

The project is independent from `openhexa-app`. It only uses the GraphQL API with
workspace tokens, so it can try out new tools without changing OpenHEXA, and it can do
what a token allows, nothing more.

It has three parts:

- **The `hexa` CLI**, for any environment with a shell: your machine, or the sandbox of a
  coding agent such as Claude Code or Codex. It covers data, the workspace database,
  pipelines, runs and webapps, and can run a pipeline locally against the workspace's
  real datasets and connections. This is the main tool for doing actual work on a
  workspace.
- **An MCP server**, for AI chat clients without a shell, such as Claude on the web. It
  is mostly read-only and focuses on exploring data and diagnosing problems. Instead of
  returning large results through the chat, it gives the client links to complete
  dataset files, which the client analyses in its built-in code sandbox. It also runs
  read-only SQL queries. It's an alternative to OpenHEXA's built-in MCP server, designed
  around current MCP practices.
- **The `openhexa.companion` Python library**, which both are built on. Use it in your
  own scripts that work with a workspace from outside a pipeline.

Use `hexa` when a shell is available, and the MCP server in a chat client.

## The `hexa` CLI

`hexa` is designed for agents as much as for people:

- Commands follow the same `hexa <noun> <verb>` pattern, and an option means the same
  thing everywhere, so commands are easy to guess.
- `--help` is complete enough to use a command without other documentation.
- Errors say what went wrong and what is available, such as the existing folders when a
  path is wrong.
- With `--json`, results are printed as JSON on stdout and errors as JSON on stderr.
- Exit codes distinguish not found, permission denied and a failed run.
- Commands are safe to run unattended: deletes need `--yes` without a terminal, nothing
  is overwritten without `--force`, and secrets stay hidden unless asked for.

### Installation

`hexa` requires Python 3.15 or later. Install it with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install git+https://github.com/yannforget/openhexa-companion
```

Running pipelines locally also needs Docker or Podman.

### Configuration

`hexa` works with the workspace set in a `.env` file in the current directory:

```bash
OPENHEXA_URL=https://app.openhexa.org
OPENHEXA_WORKSPACE=my-workspace
OPENHEXA_TOKEN=...
```

To get a workspace token, go to **Pipelines → Create** in OpenHEXA. The token is shown
in the dialog to create a pipeline from the CLI. Check the setup with:

```bash
hexa workspace show
```

### Usage

Commands are grouped by what they work on: `workspace`, `search`, `datasets`, `files`,
`database`, `queries`, `connections`, `pipelines`, `runs`, `local` and `webapps`. Every
command accepts `--json` for scripts and agents. See the [CLI reference](docs/cli.md),
or run `hexa <command> --help`.

Find and download data:

```bash
hexa search malaria
hexa datasets show population
hexa datasets read population districts.csv --version v4 | head
hexa datasets download population --version v4 -o data/
hexa files download reports/2025/summary.csv
```

Query the workspace database. `database exec` runs a command with the `PG*` variables
set, so you don't have to copy a password:

```bash
hexa database tables
hexa queries sql monthly-cases > monthly_cases.sql
hexa database exec -- psql -c "select district, sum(cases) from cases group by 1"
```

Publish a dataset version:

```bash
hexa datasets publish population data/ --name 2026-q1 -m "Add Q1 estimates"
```

Write, test and deploy a pipeline. `local run` runs the pipeline on your machine, in the
same image as on OpenHEXA, with the workspace's datasets and connections or with local
copies of them. It can't change the workspace unless you pass `--allow-remote-writes`.
See [Local pipeline runs](docs/local-runs.md).

```bash
hexa local run pipelines/import_data -p country=BFA
hexa pipelines publish import-data pipelines/import_data -m "Handle missing districts"
hexa pipelines run import-data -p country=BFA --wait
```

Investigate a run:

```bash
hexa runs list import-data
hexa runs logs <run-id> -f
hexa pipelines source import-data --version v7
```

Publish a webapp:

```bash
hexa webapps publish district-dashboard dist/
```

To deploy pipelines or webapps from GitHub Actions, see [Deploying from CI](docs/ci.md).

Pipelines still use the [OpenHEXA SDK](https://github.com/BLSQ/openhexa-sdk-python):
`hexa` works alongside it.

### Coding agents

Coding agents can use `hexa` as is. The [`openhexa-cli` skill](skills/openhexa-cli/)
helps them use it well, from finding data to writing and deploying pipelines. For
Claude Code:

```bash
cp -r skills/openhexa-cli ~/.claude/skills/
```

## The MCP server

The tools are written for models that only see their names and descriptions:

- Results are typed, and include the identifiers that the next call needs.
- Tools are marked as read-only, creating or destructive, so clients can ask you before
  a change.
- Results are bounded. When a list or query result is cut, it says so and how to get
  the rest.
- Large data stays out of the conversation: the client downloads dataset files from
  storage into its sandbox.
- Workflows and judgement, such as how to investigate a failed run, are in the
  `openhexa-mcp` skill, which the client loads only when needed, rather than in the
  tool descriptions.

### Setup

1. Add `https://openhexa-companion.fly.dev/mcp` as a remote MCP server in your AI client.
2. Connect, and enter a slug and token for each workspace the client may use.
3. To analyse dataset files, allow the client's code sandbox to reach
   `storage.googleapis.com`, or the storage host of your OpenHEXA instance.

The [account page](https://openhexa-companion.fly.dev/account) shows these steps and
lets you manage your connected clients and workspaces.

Also install the [`openhexa-mcp` skill](skills/openhexa-mcp/) in the client. It helps
the client analyse data and investigate runs. Download it from the
[latest release](https://github.com/yannforget/openhexa-companion/releases/latest).

### Tools

The server gives AI clients tools to:

- list and search workspaces, and read or edit their homepage;
- browse datasets and analyse complete files in the client's code sandbox;
- list tables, run read-only SQL queries, and read and save Data Studio queries;
- read pipelines, their code, runs and logs, and start or stop runs;
- read webapps.

It can't publish datasets, upload files or deploy pipelines: use `hexa` for that. See
the [MCP tool reference](docs/mcp-tools.md) for every tool.

See [MCP](docs/mcp.md) for how access works and the server's limits, and
[Deploying the MCP server](docs/deployment.md) to run your own.

## The Python library

The library is installed with the CLI. To use it in a project:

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

The client also covers files, the database, saved queries, connections, pipelines, runs
and webapps. For code running inside pipelines, use the
[OpenHEXA SDK](https://github.com/BLSQ/openhexa-sdk-python) instead.

## Development

```bash
uv sync
uv run pytest -q
uv run ruff format . && uv run ruff check . && uv run pyrefly check
```

Tests run offline by default. `-m workspace` runs the tests that use the workspace in
`.env`, and `-m container` those that run pipelines with Docker or Podman.

See [Architecture](docs/architecture.md) for how the project is organised.

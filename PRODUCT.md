# Product

OpenHEXA Companion lets people and agents work in [OpenHEXA](https://www.openhexa.org)
workspaces from AI chat clients, coding agents, a terminal, or Python. The Companion
server runs independently from OpenHEXA and talks to it only through the public GraphQL
API with standard workspace tokens.

## Users

1. **Analysts, PMs, domain experts, and partners** (such as ministries of health and
   NGOs):
   - In an AI chat client (Claude web, desktop, or mobile), they can explore workspace
     data, query the database, and look into pipeline runs with nothing to install
     locally.
   - In a GUI agent with a shell sandbox (such as Claude Code, Codex, or Antigravity),
     they can also run the `hexa` CLI inside that sandbox to publish derived datasets,
     upload files, and build and publish webapps, without managing `.env` files, pasting
     raw workspace tokens, or setting up Docker and Git.
2. **Data scientists and engineers** working in a terminal or a coding agent (such as
   Claude Code, Codex, or Pi). They use the `hexa` CLI to explore workspaces, develop
   and test pipelines locally against workspace data, fix failing runs, and deploy
   pipelines and webapps.
3. **Python users** calling OpenHEXA from scripts, libraries, services, or pipelines
   with `openhexa.companion`.

## Workflows

### Answering questions from workspace data

Start from the workspace homepage and search across datasets, files, database tables,
and saved queries to find the right source. Read dataset descriptions, READMEs,
changelogs, and metadata to understand versions and caveats before computing anything,
then run SQL queries or analyse full CSV and Parquet files locally or in a code sandbox.
Useful SQL queries can be saved back to the workspace's Data Studio for others to reuse.

### Preparing and publishing data

Pull or query source data from the workspace, transform or aggregate it, and publish a
new dataset version with documentation and a changelog, or upload outputs to workspace
files.

### Building and iterating on webapps

Inspect the workspace datasets or tables the app depends on, build a static webapp
locally against workspace data, preview and iterate on it, and publish updated versions
to OpenHEXA (manually or from CI).

### Developing, fixing, and deploying pipelines

When building a pipeline or fixing a failing run, inspect run statuses, logs,
parameters, outputs, and the exact pipeline version that ran. Pull the workspace data
the pipeline reads, test changes locally in the OpenHEXA container image with remote
writes blocked, then publish (manually or from CI) and run the new version on OpenHEXA.

### Documenting a workspace

Keep the workspace homepage, dataset descriptions and attributes, and workspace docs up
to date as data and pipelines evolve, so colleagues and future agent sessions know what
exists and how to use it.

## Out of scope

Companion stays focused on the workflows above rather than trying to cover everything
OpenHEXA does:

- **Admin and UI workflows.** Companion does not replace the OpenHEXA web UI or
  `openhexa.sdk` for defining pipelines. Routine administrative tasks that are already
  straightforward in OpenHEXA (such as member management or workspace settings) belong
  in the web UI.
- **Hosted compute and data proxying.** The Companion server does not run user code,
  analyse datasets, or stream dataset or file bytes through the server. Files transfer
  directly between OpenHEXA's storage and the user's machine or sandbox.
- **Writes through direct MCP tools.** Direct MCP tools are read-only so chat clients
  without a shell sandbox stay simple and safe. Writing data, building webapps, and
  deploying happen through the `hexa` CLI, either locally or through a scoped session in
  an agent's shell sandbox.
- **Hosted pipeline runs for chat users.** Testing pipelines locally requires Docker or
  Podman and the multi-gigabyte OpenHEXA container image, so pipeline development and
  local execution remain a local developer workflow rather than something hosted on the
  Companion server.

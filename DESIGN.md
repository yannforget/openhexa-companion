# Design

OpenHEXA Companion is one Python package with three parts (library, CLI, and server),
plus a small React frontend for OAuth sign-in and account management:

```mermaid
flowchart LR
    subgraph clients["Clients"]
        chat["AI chat client"]
        cli["hexa CLI & library"]
    end

    subgraph server["Companion server"]
        mcp["MCP server"]
        proxy["GraphQL proxy"]
    end

    subgraph openhexa["OpenHEXA"]
        api["GraphQL API"]
    end

    chat --> mcp
    cli --> proxy
    mcp --> api
    proxy --> api
```

| Part | Code | Role |
| --- | --- | --- |
| Library | `src/openhexa/companion/` | Workspace operations over the OpenHEXA GraphQL API |
| CLI | `src/openhexa/companion/cli/` | The `hexa` command, including local pipeline runs |
| Server | `src/openhexa/companion/server/` | OAuth, permission checks, read-only MCP tools, GraphQL proxy, and `/api/*` |
| Frontend | `frontend/` | Small React UI for `/connect` and `/account` |
| Skills | `skills/` | `openhexa-cli` and `openhexa-mcp` agent skills, attached to GitHub releases |

Everything lives in one repository because the parts evolve together and share safety
nets (for example, proxy tests verify that every GraphQL operation used by the library
has a matching policy rule). Both the CLI and the server call the library, while server
dependencies sit behind the optional `server` extra so installing `hexa` or the library
stays lightweight.

## Working within OpenHEXA's public API

Companion talks only to OpenHEXA's public GraphQL API using standard workspace tokens.
This keeps Companion independent from OpenHEXA deployments and means it works against
any instance without backend changes. The trade-off is that Companion can only do what
a workspace token allows, and sometimes has to work around API quirks rather than
changing the API itself.

Because OpenHEXA separates GraphQL metadata from cloud storage via signed URLs, dataset
and file bytes transfer directly between the user's machine or sandbox and OpenHEXA's
storage. Keeping file data off the Companion server keeps hosting simple and avoids
moving sensitive datasets through an extra intermediary. The transport uses separate
HTTP clients for GraphQL and storage so tokens are never sent to storage hosts.

## Why MCP is read-only and writes go through `hexa`

We tried to balance two different environments:

- Chat clients without a shell sandbox (such as mobile apps or locked-down web clients)
  still need zero-install access to explore datasets, run SQL, and inspect runs. That
  is why Companion keeps a set of direct MCP tools instead of making MCP purely an auth
  broker.
- At the same time, mirroring uploads, webapp builds, and pipeline deploys as MCP tools
  duplicates the CLI, bloats tool schemas, and still hits hard limits (MCP alone cannot
  run Vite, browser checks, or Docker).

Splitting the responsibilities solves both: direct MCP tools stay read-only, and all
writes, builds, and deploys go through `hexa`. When an AI client has a shell sandbox,
MCP mints a short-lived, workspace-pinned session token so `hexa` can run against the
Companion server's GraphQL proxy, with write escalations prompting the user for
approval in the client UI.

The same OAuth sign-in and proxy also back `hexa auth login` locally, keeping raw
OpenHEXA workspace tokens out of `.env` files and away from agents. Direct
`OPENHEXA_TOKEN` credentials still work when needed, such as in CI or standalone setups
without a Companion server.

## Permissions and the GraphQL proxy

Raw OpenHEXA workspace tokens grant wide access: an editor token can delete datasets,
deploy production pipelines, make webapps public, and read database or connection
secrets, across every workspace the user has access to. A core goal of Companion is to
avoid giving agents direct access to raw workspace tokens, whether in chat or through
project `.env` files.

The Companion server narrows that surface in two ways:

- **Three ordered levels (`read_only < builder < full`).** We chose three nested levels
  over fine-grained per-action checkboxes so permissions stay easy to understand on the
  account page. Routine publishing (dataset versions, private files, private webapps,
  workspace docs, saved queries) lives in `builder`, while destructive actions,
  pipeline runs and deploys, and anything that exposes data publicly require `full`.
  Every proxied request is capped at the lower of the session level and the current
  workspace level, so lowering a level or revoking a device or session takes effect
  immediately.
- **GraphQL inspection rather than blocking all mutations.** In OpenHEXA's schema, some
  mutations are read-only (such as requesting a download URL), while some queries
  expose secrets (database passwords, webhook URLs, connection secrets, pipeline
  parameter values) or allow traversing into other workspaces through organization or
  member links. Because of that, the proxy parses every request, allows only known
  operations pinned to the session's workspace, blocks cross-workspace and secret
  fields, scrubs secret values from responses (and rejects aliases that could bypass
  scrubbing), and blocks webapp publishes that leak session tokens.

The server keeps one encrypted OpenHEXA token per workspace (never reusing a token
across workspaces), stores only hashes of issued tokens, and caps request size and
concurrent large uploads to protect a single-instance deployment.

One part of the proxy is intentionally temporary: today, OpenHEXA workspace tokens
authenticate as the full user across workspaces, so the proxy runs extra ownership
checks on ID-based operations to prevent cross-workspace access. Once OpenHEXA enforces
workspace-token scoping upstream (`HEXA-1775`), that layer should be removed rather
than built upon.

## Local pipeline runs

Testing a pipeline locally should work without modifying pipeline code and without
risking accidental writes to a live workspace. It also needs to cover three ways people
test pipelines:

- against remote workspace resources (live reads from OpenHEXA);
- against local copies or mocks stored in `.hexa/workspace/`;
- against a mix of both (for example, a local dataset or test connection alongside
  remote workspace resources).

`hexa local run` handles all three by running the unmodified pipeline inside the
workspace's container image with a small standalone stand-in API mounted into the
container (requiring no extra dependencies in the image). The stand-in serves local
copies when present, forwards other reads to OpenHEXA, and refuses remote writes unless
explicitly allowed.

## Keeping the codebase simple and human-readable

Code is cheap to generate and expensive to audit, especially in a project that handles
tokens and access control. We want the codebase to stay human-readable and easy to
follow from top to bottom. That is why we favour a single SQLite-backed server
instance, flat modules, minimal dependencies, thin CLI commands over the library, and a
small frontend limited to `/connect` and `/account`, rather than premature abstractions
or heavier infrastructure.

## Stack

- **Core & CLI:** Python 3.13+, `uv`, `click`, `httpx2`, `pydantic`
- **Server:** MCP Python SDK, Starlette, `uvicorn`, `graphql-core`, SQLite, `cryptography`
- **Frontend:** Vite, React, TypeScript, Tailwind CSS, shadcn/ui
- **Tooling:** `pytest`, `ruff`, `pyrefly`

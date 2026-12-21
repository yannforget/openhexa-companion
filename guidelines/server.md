# Server guidelines

These rules apply to `src/openhexa/companion/server/` and `frontend/`.

## MCP tools

Direct MCP tools are read-only, plus the CLI session tools. Keep them predictable for
models that see only a list of names and descriptions.

- Guidance has three places, each with its own job:
  - Tool descriptions and responses state facts: what the tool does, what its
    arguments mean, what it returns, and its limits. They may name the tool that
    provides an input or comes next, but don't prescribe user behaviour or multi-tool
    workflows.
  - Server instructions are a short orientation: what OpenHEXA is, where to start,
    using CLI sessions for writes, and where to get the skill.
  - The `openhexa-mcp` skill holds workflows and judgement.
- Naming and shape:
  - Tools are `openhexa_<verb>_<noun>` (read verbs such as `list`, `get`, `read`,
    `search`, `query`, plus `create`/`request` for CLI sessions).
  - The title and first sentence of a description make sense on their own and name
    OpenHEXA.
  - An identifier in a response has the name of the argument it feeds (such as
    `dataset`, `pipeline`, or `run`) so it can be passed back as is; a field or
    argument name means the same thing everywhere.
- Responses and errors:
  - Return structured, bounded results containing what the next call or answer needs.
    When a result is cut, say so in `note` and explain how to fetch the rest.
  - Errors explain what went wrong and, when helpful, the valid options or how to fix it.
  - Never return secrets: mask secret parameters and never include OpenHEXA tokens.
- Annotations match what the tool does: read-only for direct tools and read-only CLI
  sessions; write-annotated for `openhexa_request_cli_write_session` so clients prompt
  the user for approval.
- Keep tools thin: workspace logic belongs in the library. Don't add MCP write tools or
  chase `hexa` CLI parity; writes go through `hexa` over the proxy.

## Proxy, auth, and store

- Keep the access model and security invariants in [DESIGN.md](../DESIGN.md).
- Keep permissions to the three ordered levels (`read_only < builder < full`), enforced
  as `min(session.level, grant.level)`.
- Every GraphQL operation used by the library must have a matching proxy rule (verified
  by `tests/test_proxy.py`). Update the proxy allowlist and tests whenever adding or
  changing a library GraphQL query or mutation.
- Treat `server/proxy_ownership.py` as a temporary workaround for `HEXA-1775`: keep it
  isolated and don't couple unrelated features to it.

## Frontend

- `frontend/` exists only for OAuth consent (`/connect`) and workspace/session
  management (`/account`). Keep copy aligned with the three permission levels and the
  read-only MCP / proxied CLI model, and avoid adding heavy client state or
  dependencies.

# Skill guidelines

These guidelines apply to the `openhexa-companion` skill in `skills/openhexa-companion/`.
The `hexa` CLI and the MCP server document individual commands and tools through help
text, tool descriptions, and error messages; user documentation covers installation and
setup. The skill fills the remaining gap: it gives an agent the OpenHEXA mental model,
non-obvious traps, and cross-tool workflows across both MCP and `hexa`.

- Write in a natural, technical style that explains *why* so models can make judgment
  calls rather than blindly following a list of rules. Less is more: frontier models
  fill in routine gaps themselves.
- Only write what the tools cannot say; do not repeat help text, tool descriptions, or
  error messages.
- Keep a line only if it prevents a real mistake or a wasted step. When a tool causes
  the mistake, fix the tool instead of adding text.
- Name commands and tools exactly as they are.
- Keep `SKILL.md` short and put specialized guides (pipelines, webapps) in `references/`,
  saying clearly when to read each reference.
- Write the `description` so the skill loads whenever a task involves OpenHEXA (through
  MCP tools, `hexa`, or `openhexa.sdk`).
- Keep the skill client-agnostic: no client-specific features, secrets, instance URLs,
  or workspace names.

# Python guidelines

## Dependencies and checks

- Manage dependencies with `uv add` / `uv add --dev` (never `pip` or manual
  edits to `pyproject.toml`). Keep runtime dependencies minimal; adding one
  requires user approval.
- For Python changes (skip on docs-only or discussion-only tasks), run:
  ```bash
  uv run pytest -q
  uv run ruff format .
  uv run ruff check .
  uv run pyrefly check
  ```
- Do not edit `[tool.ruff]` or use `--unsafe-fixes`. `pyrefly check` must
  report zero errors. Always name specific rules on `# noqa` or
  `# pyrefly: ignore`.

## Readability and simplicity

Aim for code that is easy to understand by reading a module from top to bottom.
Apply these guidelines with judgment rather than as strict rules: the goal is
lower overall complexity, not optimizing for line count or argument count.

- Put public classes and functions before private helpers, and prefer
  straightforward step-by-step control flow over dense one-liners or deep
  nesting.
- Don't split sequential logic into many small, single-use private functions
  just to keep functions short. A longer function that reads top to bottom is
  often easier to follow than jumping across several helpers.
- Only introduce an abstraction when it lowers complexity and makes the code
  easier to read.
- Explicit function signatures with many clear parameters are fine when an
  operation needs them. Don't add config objects or instance state just to
  reduce argument counts, and prefer two separate functions over a mode flag
  that switches between different behaviours.
- If a design or API choice forces awkward boilerplate or workarounds, that's
  a bad sign that you should flag.

## Error handling and I/O

- Let exceptions propagate; catch narrow exception types only when handling
  them, and never return fallback values (`None`, `[]`, `{}`, `False`) to hide
  a failure.
- Always pass an explicit timeout to HTTP calls and `check=True` to
  `subprocess.run`.

## Docstrings and comments

- Use Google-style docstrings without repeating type annotations. A single line
  is enough for simple functions; take more space on modules, classes, and
  non-obvious functions to explain how they work, key invariants, parameters,
  or raised exceptions.
- Use comments to explain *why* (for example OpenHEXA quirks, invariants, or why
  an alternative wasn't used), to document non-obvious module constants, or to
  briefly mark steps in a longer function. Don't restate what the code does,
  and avoid section banners.

## Tests

Tests are code we have to maintain: write few, high-value ones.

- Cover the main path and the failures that matter; don't test trivial code,
  third-party libraries, or every edge-case permutation.
- Test behaviour through public interfaces rather than internal details so
  tests survive refactors.
- Prefer `@pytest.mark.workspace` tests against the demo workspace in `.env`
  (creating and cleaning up their own fixtures) over mocked API responses.
- Use unit tests for non-trivial pure logic (e.g. search ranking, GraphQL
  inspection) and mocks only for transport faults that are hard to trigger live.
- Assert specific exceptions with `pytest.raises(SpecificError, match=...)`,
  and never weaken or skip tests to make a run pass.

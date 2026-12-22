# Writing, testing, and deploying pipelines

Read this before writing, changing, locally running, or deploying an OpenHEXA pipeline.
Full SDK reference: <https://docs.openhexa.com/writing-pipelines/>.

## Pipeline structure

A pipeline is a directory with `pipeline.py` at its root:

```python
from openhexa.sdk import Dataset, DHIS2Connection, current_run, parameter, pipeline, workspace


@pipeline(name="Extract registry", timeout=3600)
@parameter("source", name="Source", type=DHIS2Connection)
@parameter("output", name="Output dataset", type=Dataset, default="registry")
@parameter("years", name="Years", type=int, multiple=True, required=False)
def extract_registry(source, output, years):
    path = fetch(source, years)
    publish(path, output)


@extract_registry.task
def fetch(source, years) -> str:
    ...
    return str(path)


@extract_registry.task
def publish(path: str, output: Dataset) -> None: ...


if __name__ == "__main__":
    extract_registry()
```

OpenHEXA parses the decorators statically without executing the file, so keep decorator
arguments literal (no variables, computed expressions, or aliased imports) and put
`@pipeline` above `@parameter`. Parameter codes must be `snake_case` matching the
function arguments; `choices=[...]` must also be literal. Import sibling modules as
plain modules (`from helpers import x`), since the pipeline directory is on `sys.path`
and relative imports fail.

## Task execution model

The pipeline function builds a task graph rather than running code directly: calling a
task returns a placeholder, and tasks later run in separate processes once their inputs
are ready.

- Pass placeholders directly as task arguments to declare dependencies. Placeholders
  nested inside lists or dicts are not resolved, and you cannot index or branch on a
  placeholder (branching on parameter values is fine).
- Task arguments and return values must be picklable, so create HTTP clients and
  database connections inside the task that uses them.
- Tasks sharing a file path on disk do not automatically depend on each other unless
  one passes the path to the other.
- Logging an error with `current_run.log_error` does not fail the run; raise an
  exception when a run should fail.

## Parameters and workspace resources

- Parameter types: `str`, `int`, `float`, `bool`, `Dataset` (slug -> `Dataset`), `File`
  (workspace file path -> object with `.path`), `Secret` (masked string; never give it
  a default), and connection types (`DHIS2Connection`, `IASOConnection`,
  `PostgreSQLConnection`, `S3Connection`, `GCSConnection`, `CustomConnection`). With
  `required=False`, omitted values are `None` (or `[]` when `multiple=True`).
- **Workspace files:** `Path(workspace.files_path) / "subdir/file.csv"`. Put outputs in
  a dedicated folder rather than the workspace root, and use `workspace.tmp_path` for
  heavy intermediate files.
- **Datasets:** `workspace.get_dataset("slug")` gives `.latest_version` (`None` if none
  exists) and `.versions`; a version exposes `.files`, `.get_file(path)`, and `.read()`.
  When publishing from code (`version = dataset.create_version("v5")`, then
  `version.add_file(local_path, filename=...)`), the new version starts empty and a
  mid-upload failure leaves it incomplete.
- **Connections and database:** access connections via parameters or
  `workspace.get_connection("slug")` (never log them). `workspace.database_url` gives
  the PostgreSQL URL on hosted runs, and is not available in local runs.
- **Outputs:** `current_run.add_file_output(path)` and `add_database_output(table)`
  only register outputs that already exist; they do not write data.

Use `openhexa.sdk` for datasets, files, and connections instead of calling the GraphQL
API directly.

## Local testing with `hexa local`

`hexa local run` executes the unmodified pipeline inside OpenHEXA's container image.
Both remote and local testing modes are available (or a mix of both), and the choice
should be explicit rather than assumed:

- **Workspace files** are always local: `.hexa/workspace/files/` is mounted at
  `workspace.files_path`, and remote workspace files are never fetched automatically.
  Use `hexa local pull files/PATH` (or `hexa local pull files`) to copy them, or place
  local test files there.
- **Datasets and connections** can be read from the live workspace or from local copies
  and mocks in `.hexa/workspace/` (created with `hexa local pull datasets/<slug>[@<ver>]`
  or `connections/<slug>`, or edited by hand). Pass `--ignore-local datasets`,
  `--ignore-local connections`, or `--ignore-local all` to read from the live workspace
  even when local copies exist.
- **Writes:** new versions of a locally copied dataset are written under
  `.hexa/workspace/datasets/`. Changes to the remote workspace are refused unless
  `--allow-remote-writes` is passed, which needs user approval.
- Local runs are not a network sandbox: connections still reach real external systems
  such as DHIS2. When signed in through `hexa auth login`, remote connection secrets
  are omitted by the proxy, so pull connections locally if the pipeline needs secrets
  (this prompts for one-time browser approval, or pass `--scaffold` for placeholders).
- Do not branch on `HEXA_SERVER_URL` or environment details to behave differently
  locally vs. hosted: code that works locally will write to the real workspace once
  deployed.
- The first run pulls a multi-GB container image, so allow time. If startup fails
  before the pipeline begins, run `hexa local run --dry-run` to check the setup;
  installing or configuring Docker/Podman is up to the user.

## Packaging and deploying

Check whether the repository already deploys this pipeline through CI (for example a
workflow in `.github/workflows/` running `hexa pipelines publish`). When CI handles
deployment, commit or open a PR rather than publishing from a local working tree (which
would leave OpenHEXA out of sync with `main` and without commit links), unless the user
asks for a manual publish. Otherwise, publish directly with `hexa pipelines create`
(first time) or `hexa pipelines publish` (new version, which immediately becomes the
version runs use).

Both commands upload the entire pipeline directory except hidden files, `__pycache__`,
and `workspace/`, so keep data and secrets out of the directory. A `requirements.txt`
in the pipeline directory is installed before each run on top of the image's packages;
load bundled files relative to `__file__`.

If setting up a CI workflow, create the pipeline once by hand first so CI targets a
fixed code with `hexa pipelines publish` (`publish` fails on missing pipelines rather
than creating duplicates).

Confirm the version and parameters with the user before running
`hexa pipelines run --version ... --wait`, since hosted runs can be slow and modify
workspace data.

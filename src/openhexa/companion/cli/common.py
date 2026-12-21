"""Shared CLI infrastructure: config, error exit codes, output formatting, options and file I/O."""

import dataclasses
import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

import click

from openhexa.companion import (
    AuthenticationError,
    Client,
    NotFoundError,
    OpenHexaError,
    PermissionDeniedError,
)
from openhexa.companion.transport import walk_files

# Environment variables holding credentials, in the environment or a `.env` file.
KEYS = ("OPENHEXA_URL", "OPENHEXA_WORKSPACE", "OPENHEXA_TOKEN")
# Environment variable that turns on `--json` for every command.
JSON_ENVVAR = "HEXA_JSON"
# Keys in `click.Context.meta` tracking `--json` and raw CLI args for error formatting.
JSON_META_KEY = "hexa.json"
_ARGS_META_KEY = "hexa.args"
# Local copy of parts of the workspace, used by `hexa local run`.
LOCAL_WORKSPACE = Path(".hexa") / "workspace"

ERROR_EXIT_CODE = 1
USAGE_EXIT_CODE = 2
NOT_FOUND_EXIT_CODE = 3
PERMISSION_DENIED_EXIT_CODE = 4
# Exit code of commands that follow a remote run when it does not succeed.
RUN_FAILED_EXIT_CODE = 5

# Exit code of each library error, checked in order; other errors exit with 1.
LIBRARY_EXIT_CODES: tuple[tuple[type[OpenHexaError], int], ...] = (
    (NotFoundError, NOT_FOUND_EXIT_CODE),
    (PermissionDeniedError, PERMISSION_DENIED_EXIT_CODE),
    (AuthenticationError, PERMISSION_DENIED_EXIT_CODE),
)


@dataclass(frozen=True)
class Config:
    url: str
    workspace: str
    token: str = field(repr=False)


def load_config(env_file: Path) -> Config:
    """Read credentials from environment variables, falling back to `env_file`.

    Raises:
        click.ClickException: A required credential is missing.
    """
    values = _read_env_file(env_file) if env_file.is_file() else {}
    values |= {key: os.environ[key] for key in KEYS if os.environ.get(key)}
    missing = [key for key in KEYS if not values.get(key)]
    if missing:
        raise click.ClickException(
            f"Missing {', '.join(missing)}. Set them as environment variables or in "
            f"{env_file}, for example:\n\n"
            "  OPENHEXA_URL=https://app.openhexa.org\n"
            "  OPENHEXA_WORKSPACE=my-workspace\n"
            "  OPENHEXA_TOKEN=<token from the workspace settings>"
        )
    return Config(values["OPENHEXA_URL"], values["OPENHEXA_WORKSPACE"], values["OPENHEXA_TOKEN"])


class LazyClient:
    """Creates the library `Client` on first use so `--help` works without credentials."""

    def __init__(self, env_file: Path) -> None:
        self.env_file = env_file
        self._client: Client | None = None

    def config(self) -> Config:
        return load_config(self.env_file)

    def get(self) -> Client:
        if self._client is None:
            config = self.config()
            self._client = Client(config.url, config.workspace, config.token)
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()


pass_client = click.make_pass_decorator(LazyClient)


class Group(click.Group):
    """Root Click group mapping errors to exit codes and formatting them as JSON when asked."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        ctx.meta[_ARGS_META_KEY] = list(args)
        return super().parse_args(ctx, args)

    def invoke(self, ctx: click.Context) -> object:
        try:
            return super().invoke(ctx)
        except OpenHexaError as err:
            code = next(
                (code for kind, code in LIBRARY_EXIT_CODES if isinstance(err, kind)),
                ERROR_EXIT_CODE,
            )
            message = str(err)
            if isinstance(err, AuthenticationError):
                message += f". {_token_help(ctx)}"
            _fail(ctx, type(err).__name__, message, code, err)
        except click.UsageError as err:
            if not _json_requested(ctx):
                raise
            _fail(ctx, "UsageError", err.format_message(), USAGE_EXIT_CODE, err)
        except click.ClickException as err:
            _fail(ctx, "Error", err.format_message(), err.exit_code, err)


# Shared Click options.


def _record_json(ctx: click.Context, _param: click.Parameter, value: bool) -> bool:
    ctx.meta[JSON_META_KEY] = value
    return value


json_option = click.option(
    "--json",
    "as_json",
    is_flag=True,
    envvar=JSON_ENVVAR,
    callback=_record_json,
    help=f"Print the result as JSON, for scripts and agents. {JSON_ENVVAR}=1 turns it on.",
)

yes_option = click.option("-y", "--yes", is_flag=True, help="Do not ask for confirmation.")
force_option = click.option("--force", is_flag=True, help="Replace local files that already exist.")


def limit_option(what: str, default: int | None = None) -> Any:
    """Add `-n/--limit`, the maximum number of `what` to list."""
    return click.option(
        "-n",
        "--limit",
        type=click.IntRange(min=1),
        default=default,
        show_default=default is not None,
        help=f"Maximum number of {what} to show."
        + ("" if default is not None else " Defaults to all."),
    )


def parameter_options[F: Callable[..., Any]](command: F) -> F:
    """Add `--param` and `--params-file` to a command."""
    command = click.option(
        "--params-file",
        type=click.Path(exists=True, dir_okay=False, path_type=Path),
        help="JSON file with parameter values by code; --param values take precedence.",
    )(command)
    return click.option(
        "-p",
        "--param",
        "params",
        multiple=True,
        metavar="CODE=VALUE",
        help="Value of a parameter. VALUE is read as JSON if it can be (42, true, "
        '["a","b"]), as a string otherwise. Repeat for each parameter.',
    )(command)


def read_parameters(params: tuple[str, ...], params_file: Path | None) -> dict[str, Any]:
    """Merge `--params-file` and `--param` values, the latter taking precedence."""
    parameters: dict[str, Any] = {}
    if params_file is not None:
        try:
            loaded = json.loads(params_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as err:
            raise click.BadParameter(f"{params_file} is not valid JSON: {err}") from err
        if not isinstance(loaded, dict):
            raise click.BadParameter(f"{params_file} must hold a JSON object")
        parameters.update(loaded)
    for param in params:
        code, separator, raw = param.partition("=")
        if not separator or not code:
            raise click.BadParameter(f"Expected CODE=VALUE, got '{param}'")
        try:
            parameters[code] = json.loads(raw)
        except json.JSONDecodeError:
            parameters[code] = raw
    return parameters


def confirm(action: str, *, yes: bool) -> None:
    """Ask to confirm an irreversible `action`, requiring `--yes` when non-interactive."""
    if yes:
        return
    if not sys.stdin.isatty():
        raise click.ClickException(f"{action}? This cannot be undone. Add --yes to confirm.")
    click.confirm(f"{action}? This cannot be undone.", abort=True, err=True)


# Output formatting helpers.


def fetch_limit(limit: int | None) -> int | None:
    """Number of items to fetch so `cut` can tell whether more exist."""
    return None if limit is None else limit + 1


def cut[T](items: Sequence[T], limit: int | None, *, empty: str, complete: bool = False) -> list[T]:
    """Return the first `limit` items, printing a stderr note if empty or truncated."""
    if not items:
        note(empty)
    elif limit is not None and len(items) > limit:
        if complete:
            note(f"Showing {limit} of {len(items)}; use -n to show more")
        else:
            note(f"Showing the first {limit}; use -n to show more")
    return list(items[:limit])


def note(message: str) -> None:
    """Print a note about the result on stderr."""
    click.echo(message, err=True)


def print_json(value: Any) -> None:
    """Print dataclasses, lists of them and plain values as indented JSON."""
    click.echo(json.dumps(value, default=_to_json, indent=2, ensure_ascii=False))


def emit(
    value: Any,
    *,
    as_json: bool,
    rows: Sequence[Sequence[Any]] | None = None,
    headers: Sequence[str] | None = None,
) -> bool:
    """Print `value` as JSON when `as_json` is set, or as a table when `rows`/`headers` are given.

    Returns `True` when output has already been printed so callers can return early.
    """
    if as_json:
        print_json(value)
        return True
    if rows is not None and headers is not None:
        print_table(rows, headers)
        return True
    return False


def print_bytes(chunks: Iterable[bytes]) -> None:
    """Write `chunks` to stdout as is, stopping quietly if the reader closes the pipe."""
    try:
        for chunk in chunks:
            click.echo(chunk, nl=False)
    except BrokenPipeError:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)


def nest(item: Any, **fields: Any) -> dict[str, Any]:
    """Turn dataclass `item` into a dict for JSON, with related data as extra `fields`."""
    return {**_to_json(item), **fields}


def print_table(rows: Sequence[Sequence[Any]], headers: Sequence[str]) -> None:
    """Print rows as aligned columns, or nothing if there are no rows."""
    if not rows:
        return
    cells = [[header.upper() for header in headers]] + [
        ["" if cell is None else str(cell) for cell in row] for row in rows
    ]
    widths = [max(len(row[i]) for row in cells) for i in range(len(headers))]
    for row in cells:
        click.echo(
            "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        )


def format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "kB", "MB", "GB"):
        if value < 1000:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} TB"


def format_time(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M")


# Local file transfer & `.hexa/workspace/` helpers.


def local_workspace(kind: str) -> Path:
    """Create `.hexa/workspace/<kind>` and write `.hexa/workspace/.gitignore` if absent."""
    folder = LOCAL_WORKSPACE / kind
    folder.mkdir(parents=True, exist_ok=True)
    ignore = LOCAL_WORKSPACE / ".gitignore"
    if not ignore.exists():
        ignore.write_text(
            "# Local copy of the workspace, for `hexa local run`.\n*\n", encoding="utf-8"
        )
    return folder


def version_order(name: str) -> list[Any]:
    """Natural sort key for local dataset versions so `v2` comes before `v10`."""
    return [(0, int(p)) if p.isdigit() else (1, p.lower()) for p in re.split(r"(\d+)", name)]


def local_versions(dataset: Path) -> list[str]:
    """The versions in the local copy of a dataset, the latest last."""
    return sorted((p.name for p in dataset.iterdir() if p.is_dir()), key=version_order)


def local_path(output: Path, path: str) -> Path:
    """Place remote `path` under `output`, refusing paths that would escape it."""
    remote = PurePosixPath(path)
    if not remote.parts or remote.is_absolute() or ".." in remote.parts:
        raise click.ClickException(f"Refusing to save '{path}' outside {output}")
    return output.joinpath(*remote.parts)


def check_targets(targets: Iterable[Path], *, force: bool) -> None:
    """Refuse to overwrite existing files unless `force` is set."""
    existing = [str(target) for target in targets if target.exists()]
    if existing and not force:
        raise click.ClickException(
            f"Not downloading: {', '.join(existing)} already exist. Use --force to replace."
        )


def save_stream(chunks: Iterable[bytes], target: Path) -> None:
    """Write `chunks` atomically through a `.part` file so failures leave no partial file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}.part")
    try:
        with partial.open("wb") as out:
            for chunk in chunks:
                out.write(chunk)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def upload_pairs(sources: Iterable[Path]) -> list[tuple[Path, str]]:
    """List `(local file, remote path)` pairs, refusing duplicate remote paths."""
    uploads: dict[str, Path] = {}
    for source in sources:
        if source.is_dir():
            pairs = [(p, p.relative_to(source).as_posix()) for p in walk_files(source)]
        else:
            pairs = [(source, source.name)]
        for local, path in pairs:
            if path in uploads:
                raise click.ClickException(
                    f"Both {uploads[path]} and {local} would be uploaded as '{path}'"
                )
            uploads[path] = local
    if not uploads:
        raise click.ClickException("No files to upload")
    return [(local, path) for path, local in uploads.items()]


def _read_env_file(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.strip().removeprefix("export ").partition("=")
        key = key.strip()
        if separator and key in KEYS:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[key] = value
    return values


def _fail(ctx: click.Context, kind: str, message: str, code: int, err: Exception) -> NoReturn:
    if _json_requested(ctx):
        click.echo(
            json.dumps({"error": {"type": kind, "message": message}}, ensure_ascii=False), err=True
        )
    else:
        click.echo(f"Error: {message}", err=True)
    raise click.exceptions.Exit(code) from err


def _token_help(ctx: click.Context) -> str:
    lazy = ctx.find_object(LazyClient)
    if lazy is None:
        return "Set a valid OPENHEXA_TOKEN"
    return (
        f"Get a new token on your OpenHEXA account page ({lazy.get().url}/user/account, "
        f"under Access tokens) and set OPENHEXA_TOKEN in {lazy.env_file} or in the "
        "environment, which takes precedence"
    )


def _json_requested(ctx: click.Context) -> bool:
    if JSON_META_KEY in ctx.meta:
        return bool(ctx.meta[JSON_META_KEY])
    args: Sequence[str] = ctx.meta.get(_ARGS_META_KEY, ())
    if "--" in args:
        args = args[: list(args).index("--")]
    if "--json" in args:
        return True
    try:
        return click.BOOL.convert(os.environ.get(JSON_ENVVAR, ""), None, None)
    except click.BadParameter:
        return False


def _to_json(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Cannot convert {type(value).__name__} to JSON")

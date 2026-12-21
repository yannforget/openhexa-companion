"""`hexa local` commands: manage `.hexa/workspace/` copies and run pipelines in containers.

`hexa local pull/status/clean` manage local copies under `.hexa/workspace/`:

  .hexa/workspace/
    ├── files/                      ──▶ mounted at /home/jovyan/workspace (read/write)
    ├── datasets/<slug>/<version>/  ──▶ mounted at /hexa/workspace/datasets (read/write)
    └── connections/<slug>.json     ──▶ mounted at /hexa/workspace/connections (read-only)

`hexa local run` stages the pipeline code and `runtime.py` in a temporary run folder,
starts the workspace's container image running `runtime.py`, and prints the run summary
it writes on exit. See `cli/runtime.py` for what happens inside the container.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import click

from openhexa.companion import Client, NotFoundError, OpenHexaError, Workspace
from openhexa.companion.auth import (
    ResolvedCredentials,
    is_headless,
    mint_session,
    pull_connection_secrets,
    revoke_session,
)
from openhexa.companion.cli.common import (
    LazyClient,
    check_targets,
    confirm,
    force_option,
    format_size,
    json_option,
    local_path,
    note,
    parameter_options,
    pass_client,
    print_json,
    read_parameters,
    save_stream,
    yes_option,
)
from openhexa.companion.cli.workspace import connection_json
from openhexa.companion.pipelines import source_files

LOCAL_WORKSPACE = Path(".hexa") / "workspace"
KINDS = ("files", "datasets", "connections")
DEFAULT_IMAGE = "blsq/openhexa-blsq-environment:latest"
RUNTIME = Path(__file__).parent / "runtime.py"
ENGINES = ("docker", "podman")
# Oldest Podman with `--userns=keep-id:uid=...,gid=...`.
MIN_PODMAN = (4, 3)
ENGINE_TIMEOUT = 60
INTERRUPT_GRACE = 10
INTERRUPTED_EXIT_CODE = 130


@click.group()
def local() -> None:
    """Run pipelines locally and manage the local copy of the workspace.

    Local copies live in .hexa/workspace/ (excluded from Git). `hexa local run` reads
    them instead of the workspace, and refuses changes to the workspace unless
    --allow-remote-writes is given.
    """


@local.command()
@click.argument("items", nargs=-1, required=True)
@click.option(
    "--scaffold",
    is_flag=True,
    help="For connections, save non-secret fields with empty secret placeholders instead of "
    "pulling secret values.",
)
@force_option
@json_option
@pass_client
def pull(
    client: LazyClient,
    items: tuple[str, ...],
    scaffold: bool,
    force: bool,
    as_json: bool,
) -> None:
    """Copy workspace files, dataset versions and connections into .hexa/workspace/.

    Each ITEM names what to copy: files/PATH (or files), datasets/DATASET (or
    datasets/DATASET@VERSION), or connections/SLUG (with secrets; prompts for one-time
    browser approval when signed in via Companion, or use --scaffold for local placeholders).
    """
    parsed = []
    for item in items:
        kind, name = _parse_item(item)
        if kind != "files" and not name:
            raise click.UsageError(f"Name the {kind[:-1]} to pull, such as {kind}/SLUG")
        parsed.append((item, kind, name))

    library = client.get()
    copies: list[_Copy] = []
    for item, kind, name in parsed:
        if kind == "files":
            copies.append(_resolve_files(library, item, name))
        elif kind == "datasets":
            copies.append(_resolve_dataset(library, item, name))
        else:
            copies.append(
                _resolve_connection(
                    library, client._config, item, name, scaffold=scaffold, force=force
                )
            )

    # Deduplicate overlapping targets and check for overwrites before writing anything.
    seen: set[Path] = set()
    for copy in copies:
        copy.downloads = [d for d in copy.downloads if d.target not in seen]
        seen.update(d.target for d in copy.downloads)
    check_targets((d.target for copy in copies for d in copy.downloads), force=force)

    for copy in copies:
        _ensure_local_dir(copy.kind)
        if copy.folder:
            copy.local_path.mkdir(parents=True, exist_ok=True)
        for download in copy.downloads:
            save_stream(download.content(), download.target, private=copy.kind == "connections")
            note(f"{download.target} ({format_size(download.size)})")
    count = sum(len(copy.downloads) for copy in copies)
    note(f"Pulled {len(copies)} item(s), {count} file(s), to {LOCAL_WORKSPACE}")
    if as_json:
        print_json([copy.to_json() for copy in copies])


@local.command()
@json_option
def status(as_json: bool) -> None:
    """Show what the local copy in .hexa/workspace/ holds."""
    files = sorted(_files_in(LOCAL_WORKSPACE / "files"))
    datasets: list[dict[str, Any]] = []
    datasets_dir = LOCAL_WORKSPACE / "datasets"
    if datasets_dir.is_dir():
        for dataset in sorted(p for p in datasets_dir.iterdir() if p.is_dir()):
            versions = _local_versions(dataset)
            datasets.append(
                {
                    "dataset": dataset.name,
                    "versions": versions,
                    "used": versions[-1] if versions else None,
                }
            )
    connections_dir = LOCAL_WORKSPACE / "connections"
    connections = (
        sorted(p.stem for p in connections_dir.glob("*.json")) if connections_dir.is_dir() else []
    )
    if not (files or datasets or connections):
        note(f"Nothing in {LOCAL_WORKSPACE}: use `hexa local pull` to copy workspace items")
    if as_json:
        print_json(
            {
                "files": [
                    {"path": p.relative_to(LOCAL_WORKSPACE / "files").as_posix(), "size": size}
                    for p, size in files
                ],
                "datasets": datasets,
                "connections": connections,
            }
        )
        return
    if files:
        size = format_size(sum(size for _, size in files))
        click.echo(f"files: {len(files)} file(s), {size}")
    for item in datasets:
        used = f", local run reads {item['used']}" if item["used"] else ", no version"
        click.echo(f"datasets/{item['dataset']}: {', '.join(item['versions']) or '-'}{used}")
    for slug in connections:
        click.echo(f"connections/{slug}")


@local.command()
@click.argument("item", required=False)
@yes_option
@json_option
def clean(item: str | None, yes: bool, as_json: bool) -> None:
    """Delete the local copy of ITEM, or the whole local copy by default."""
    if item:
        kind, name = _parse_item(item)
        if not name:
            target = LOCAL_WORKSPACE / kind
        elif kind == "datasets":
            target = local_path(LOCAL_WORKSPACE / kind, name.replace("@", "/", 1))
        elif kind == "connections":
            target = local_path(LOCAL_WORKSPACE / kind, f"{name.removesuffix('.json')}.json")
        else:
            target = local_path(LOCAL_WORKSPACE / kind, name)
    else:
        target = LOCAL_WORKSPACE
    if not target.exists():
        raise NotFoundError(f"Nothing to delete: {target} does not exist")
    count = len(_files_in(target)) if target.is_dir() else 1
    confirm(f"Delete the local copy {target} ({count} file(s))", yes=yes)
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    parent = target.parent
    if parent.parent == LOCAL_WORKSPACE / "datasets" and not any(parent.iterdir()):
        # A dataset folder without versions would hide the workspace's dataset.
        parent.rmdir()
    note(f"Deleted {target} ({count} file(s))")
    if as_json:
        print_json({"item": item or "", "local_path": str(target), "files": count})


@local.command("run")
@click.argument(
    "source",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=".",
)
@parameter_options
@click.option("--image", help="Image to run the pipeline in, instead of the workspace's.")
@click.option(
    "--engine",
    "engine_choice",
    metavar="COMMAND",
    help='Container engine command, such as docker, podman or "distrobox-host-exec '
    'podman". Defaults to HEXA_CONTAINER_ENGINE, then the first of docker and podman '
    "that answers.",
)
@click.option(
    "--ignore-local",
    type=click.Choice(["datasets", "connections", "all"]),
    multiple=True,
    help="Read datasets, connections, or all from the workspace even when a local copy exists. "
    "Repeat for several.",
)
@click.option(
    "--allow-remote-writes",
    is_flag=True,
    help="Let the pipeline change the workspace, such as creating dataset versions.",
)
@click.option(
    "--dry-run", is_flag=True, help="Run the checks and print the engine command, then stop."
)
@json_option
@pass_client
def run(
    client: LazyClient,
    *,
    source: Path,
    params: tuple[str, ...],
    params_file: Path | None,
    image: str | None,
    engine_choice: str | None,
    ignore_local: tuple[str, ...],
    allow_remote_writes: bool,
    dry_run: bool,
    as_json: bool,
) -> None:
    """Run the pipeline in SOURCE locally, without deploying it.

    SOURCE is a directory with pipeline.py, the current directory by default. Reads
    local copies from .hexa/workspace/ and everything else from the workspace; remote
    writes are blocked unless --allow-remote-writes is given.
    """
    # Check inputs, container engine, and image availability.
    parameters = read_parameters(params, params_file)
    files = source_files(source)
    config = client.config()
    workspace = client.get().get_workspace()
    engine = _find_engine(engine_choice or os.environ.get("HEXA_CONTAINER_ENGINE"))
    chosen, reason = _choose_image(image, workspace)
    note(f"Image: {chosen} ({reason})")

    try:
        subprocess.run(
            [*engine.command, "image", "inspect", chosen],
            capture_output=True,
            text=True,
            check=True,
            timeout=ENGINE_TIMEOUT,
        )
        present = True
    except subprocess.CalledProcessError:
        present = False

    # Resolve which local dataset/connection copies to mount.
    ignored = set(ignore_local)
    datasets_path = LOCAL_WORKSPACE / "datasets"
    datasets = (
        None if {"datasets", "all"} & ignored or not datasets_path.is_dir() else datasets_path
    )
    connections_path = LOCAL_WORKSPACE / "connections"
    connections = (
        None
        if {"connections", "all"} & ignored or not connections_path.is_dir()
        else connections_path
    )
    if connections:
        _check_connections(connections)

    local_parts = ["files"]
    if datasets:
        for folder in sorted(p for p in datasets.iterdir() if p.is_dir()):
            versions = _local_versions(folder)
            local_parts.append(
                f"dataset {folder.name} ({versions[-1] if versions else 'no version'})"
            )
    if connections:
        local_parts += [f"connection {p.stem}" for p in sorted(connections.glob("*.json"))]
    note(f"Local: {', '.join(local_parts)}")
    note(
        "Remote writes: allowed"
        if allow_remote_writes
        else "Remote writes: refused (--allow-remote-writes to allow)"
    )

    # Build the container command and mounts; stop here on --dry-run.
    cache_base = (
        Path.home() / "Library" / "Caches"
        if sys.platform == "darwin"
        else Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    )
    run_id = uuid.uuid4().hex[:12]
    run_dir = cache_base / "openhexa-companion" / "runs" / run_id
    mounts: list[tuple[Path, str, bool]] = [
        (run_dir / "pipeline", "/home/jovyan/pipeline", False),
        (LOCAL_WORKSPACE.absolute() / "files", "/home/jovyan/workspace", True),
        (run_dir / "runtime", "/hexa/runtime", False),
        (run_dir / "run", "/hexa/run", True),
    ]
    if datasets:
        mounts.append((datasets.absolute(), "/hexa/workspace/datasets", True))
    if connections:
        mounts.append((connections.absolute(), "/hexa/workspace/connections", False))
    name = f"hexa-run-{run_id}"
    command = _container_command(engine, chosen, name, mounts)
    if dry_run:
        if not present:
            engine_label = "Podman" if engine.podman else "Docker"
            note(f"The image is not in the {engine_label} cache: a run would pull it.")
        click.echo(shlex.join(command))
        return

    # Mint a dedicated per-run proxy session before staging files, so permission errors
    # (such as `--allow-remote-writes` on a `read_only` grant) fail fast without leaving `run_dir`.
    run_session = None
    run_token = config.token
    if config.is_companion_login:
        run_level = "builder" if allow_remote_writes else "read_only"
        run_session = mint_session(config.url, config.workspace, level=run_level, cache=False)
        run_token = run_session.token
        note(f"Proxy session: {run_session.level} (server-enforced)")

    # Pull the image if needed and stage pipeline files + runtime.py in run_dir.
    if not present:
        note(f"Pulling {chosen}: several GB, once. Later runs reuse it.")
        try:
            # No timeout: pulling a multi-GB image over a slow link can take minutes.
            subprocess.run(
                [*engine.command, "pull", "--platform", "linux/amd64", chosen], check=True
            )
        except subprocess.CalledProcessError as err:
            if run_session is not None:
                try:
                    revoke_session(config.url, run_session.session_id)
                except OpenHexaError:
                    pass
            raise click.ClickException(
                f"Cannot pull {chosen} (exit code {err.returncode}). Check the image name and "
                "your connection, or pass a local image with --image."
            ) from err

    _ensure_local_dir("files")
    for path in files:
        target = run_dir / "pipeline" / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    (run_dir / "runtime").mkdir()
    shutil.copy2(RUNTIME, run_dir / "runtime" / "runtime.py")
    (run_dir / "run").mkdir()

    # Run the container and read the summary it wrote on exit.
    settings = {
        "openhexa_url": config.url,
        "token": run_token,
        "workspace": config.workspace,
        "run_id": f"local-{run_id}",
        "pipeline_code": source.absolute().name,
        "parameters": parameters,
        "allow_remote_writes": allow_remote_writes,
    }
    started = time.monotonic()
    try:
        code, interrupted = _run_container(engine, command, name, settings, quiet_stdout=as_json)
        summary_path = run_dir / "run" / "summary.json"
        if summary_path.is_file():
            run_summary = json.loads(summary_path.read_text(encoding="utf-8"))
            run_summary.pop("exit_code", None)
            run_summary.pop("duration_seconds", None)
            run_summary = {"complete": True, **run_summary}
        else:
            run_summary = {"complete": False}
    finally:
        shutil.rmtree(run_dir)
        if run_session is not None:
            # Best-effort cleanup; the 2h session TTL is the fallback if Companion is unreachable.
            try:
                revoke_session(config.url, run_session.session_id)
            except OpenHexaError:
                pass

    exit_code = INTERRUPTED_EXIT_CODE if interrupted else code
    summary = {
        "exit_code": exit_code,
        "status": "interrupted" if interrupted else "success" if code == 0 else "failed",
        "duration_seconds": round(time.monotonic() - started),
        "image": chosen,
        **run_summary,
    }
    if as_json:
        print_json(summary)
    else:
        _print_summary(summary, datasets)
    if exit_code:
        raise click.exceptions.Exit(exit_code)


@dataclass(frozen=True)
class _Download:
    """A file to write in the local copy, with a function returning its content."""

    target: Path
    size: int
    content: Callable[[], Iterable[bytes]]


@dataclass
class _Copy:
    """The local copy of an item that `pull` writes, and its JSON."""

    item: str
    kind: str
    local_path: Path
    downloads: list[_Download]
    details: dict[str, Any] = field(default_factory=dict)
    folder: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "item": self.item,
            "local_path": str(self.local_path),
            **self.details,
            "files": [{"local_path": str(d.target), "size": d.size} for d in self.downloads],
        }


@dataclass(frozen=True)
class _Engine:
    """A container engine command, such as `docker` or `distrobox-host-exec podman`."""

    command: list[str]
    podman: bool
    selinux: bool


def _find_engine(choice: str | None) -> _Engine:
    """Find Docker or rootless Podman (>= 4.3) and whether SELinux mount labels are needed."""
    candidates = [shlex.split(choice)] if choice else [[name] for name in ENGINES]
    version = ""
    command: list[str] = []
    for candidate in candidates:
        try:
            result = subprocess.run(
                [*candidate, "version"],
                capture_output=True,
                text=True,
                check=True,
                timeout=ENGINE_TIMEOUT,
            )
        except (FileNotFoundError, subprocess.CalledProcessError):
            continue
        command = candidate
        version = result.stdout
        break
    else:
        tried = choice or " and ".join(ENGINES)
        hint = (
            ' Inside a Distrobox or toolbox container, use --engine "distrobox-host-exec '
            'podman" or set HEXA_CONTAINER_ENGINE.'
            if Path("/run/.containerenv").exists() or Path("/.dockerenv").exists()
            else ""
        )
        raise click.ClickException(
            f"No container engine answers: tried {tried}. Install Docker or Podman, and "
            f"check that `{tried.split(' and ')[0]} version` works.{hint}"
        )

    if "podman" not in version.lower():
        try:
            info = subprocess.run(
                [*command, "info", "--format", "{{json .SecurityOptions}}"],
                capture_output=True,
                text=True,
                check=True,
                timeout=ENGINE_TIMEOUT,
            )
            options = info.stdout
        except subprocess.CalledProcessError:
            # Some Docker setups (e.g. Docker Desktop) don't expose SecurityOptions; no SELinux.
            options = ""
        return _Engine(command, podman=False, selinux="selinux" in options)

    found = re.search(r"Version:\s*(\d+)\.(\d+)", version)
    if found and (int(found[1]), int(found[2])) < MIN_PODMAN:
        raise click.ClickException(
            f"Podman {found[1]}.{found[2]} is too old: local runs need Podman "
            f"{'.'.join(map(str, MIN_PODMAN))} or later."
        )
    info = subprocess.run(
        [
            *command,
            "info",
            "--format",
            "{{.Host.Security.Rootless}} {{.Host.Security.SELinuxEnabled}}",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=ENGINE_TIMEOUT,
    )
    rootless, _, selinux = info.stdout.strip().partition(" ")
    if rootless != "true":
        raise click.ClickException(
            "Podman runs as root: local runs need rootless Podman, so that the files "
            "the pipeline writes belong to you. Run hexa as your own user."
        )
    return _Engine(command, podman=True, selinux=selinux == "true")


def _choose_image(option: str | None, workspace: Workspace) -> tuple[str, str]:
    """Return the fully qualified image to run and why it was chosen."""
    if option:
        image, reason = option, "--image"
    elif workspace.docker_image:
        image, reason = workspace.docker_image, "the workspace's image"
    else:
        image = DEFAULT_IMAGE
        reason = (
            "default: the workspace sets none, and hosted runs use the instance's default, "
            "which may differ"
        )
    # Prefix Docker Hub when no registry is given, since Podman may not guess it.
    if not re.fullmatch(r"(sha256:)?[0-9a-f]{12,64}", image):
        first, _, rest = image.partition("/")
        if not (rest and ("." in first or ":" in first or first == "localhost")):
            image = f"docker.io/{image}" if rest else f"docker.io/library/{image}"
    return image, reason


def _check_connections(folder: Path) -> None:
    """Refuse connection files the SDK could not use, such as ones without secrets."""
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as err:
            raise click.ClickException(
                f"{path} is not valid JSON: expected the file saved by `hexa local pull "
                f"connections/{path.stem}`."
            ) from err
        fields = data.get("fields") if isinstance(data, dict) else None
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("type"), str)
            or not isinstance(fields, dict)
        ):
            raise click.ClickException(
                f"{path} is not a connection: expected the JSON saved by `hexa local pull "
                f"connections/{path.stem}`, with `type` and `fields`."
            )
        missing = sorted(code for code, value in fields.items() if value is None)
        if missing:
            raise click.ClickException(
                f"{path} has no value for {', '.join(missing)}. Save it again with `hexa "
                f"local pull connections/{path.stem} --force`, with a token that may read "
                "its secrets."
            )


def _container_command(
    engine: _Engine, image: str, name: str, mounts: list[tuple[Path, str, bool]]
) -> list[str]:
    """Build the engine command starting the run; the token is never part of it."""
    command = [
        *engine.command,
        "run",
        "--rm",
        "--interactive",
        "--name",
        name,
        "--platform",
        "linux/amd64",
        "--pull=never",
        "--sig-proxy=false",
        "--entrypoint",
        "python",
    ]
    if engine.podman:
        command.append("--userns=keep-id:uid=1000,gid=100")
    elif sys.platform == "linux":
        command += ["--user", f"{os.getuid()}:{os.getgid()}", "--group-add", "users"]
    for host, container, writable in mounts:
        options = ["rw" if writable else "ro"] + (["z"] if engine.selinux else [])
        command += ["--volume", f"{host}:{container}:{','.join(options)}"]
    return [*command, image, "/hexa/runtime/runtime.py"]


def _run_container(
    engine: _Engine,
    command: list[str],
    name: str,
    settings: dict[str, Any],
    *,
    quiet_stdout: bool,
) -> tuple[int, bool]:
    """Run the container, passing `settings` on stdin, and return `(exit_code, interrupted)`."""
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    if process.stdin is None:
        raise RuntimeError("The engine was started without stdin")
    try:
        process.stdin.write(json.dumps(settings) + "\n")
        process.stdin.close()
    except BrokenPipeError:
        # Container exited before reading stdin; let the reader flush its error output.
        pass

    def forward_output() -> None:
        for line in process.stdout or ():
            click.echo(line, nl=False, err=quiet_stdout)

    reader = threading.Thread(target=forward_output, daemon=True)
    reader.start()

    def wait_and_join(timeout: float | None = None) -> int:
        code = process.wait(timeout=timeout)
        reader.join()
        return code

    try:
        return wait_and_join(), False
    except KeyboardInterrupt:
        note("Interrupting the run...")
        try:
            subprocess.run(
                [*engine.command, "kill", "--signal=INT", name],
                capture_output=True,
                check=True,
                timeout=ENGINE_TIMEOUT,
            )
        except subprocess.CalledProcessError:
            # The container may already have exited before the signal arrived.
            pass
        try:
            return wait_and_join(timeout=INTERRUPT_GRACE), True
        except subprocess.TimeoutExpired:
            note("The pipeline did not stop: stopping its container.")
            try:
                subprocess.run(
                    [*engine.command, "stop", "-t", "5", name],
                    capture_output=True,
                    check=True,
                    timeout=ENGINE_TIMEOUT,
                )
            except subprocess.CalledProcessError:
                # The container may already have exited before `stop` ran.
                pass
            return wait_and_join(), True


def _print_summary(summary: dict[str, Any], datasets: Path | None) -> None:
    status, duration = summary["status"], summary["duration_seconds"]
    if status == "success":
        note(f"Run succeeded in {duration} s.")
    elif status == "interrupted":
        note(f"Run interrupted after {duration} s.")
    else:
        note(f"Run failed (exit code {summary['exit_code']}) in {duration} s.")
    if not summary["complete"]:
        note("  The container ended before the pipeline: see the output above.")
        return
    counts = Counter(m["priority"].lower() for m in summary["messages"])
    if counts:
        note("  Messages: " + ", ".join(f"{n} {level}" for level, n in counts.items()))
    if summary["outputs"]:
        note("  Outputs: " + ", ".join(o["name"] for o in summary["outputs"]))
    if summary["new_versions"]:
        items = []
        for item in summary["new_versions"]:
            folder = (datasets or Path()) / item["dataset"] / item["version"]
            count = sum(1 for p in folder.rglob("*") if p.is_file())
            items.append(f"{item['dataset']} {item['version']} ({count} files)")
        note("  New local versions: " + ", ".join(items))
    if summary["refused"]:
        note("  Refused remote writes: " + ", ".join(summary["refused"]))


def _ensure_local_dir(kind: str) -> Path:
    """Create `.hexa/workspace/<kind>` and write `.hexa/workspace/.gitignore` if absent."""
    folder = LOCAL_WORKSPACE / kind
    folder.mkdir(parents=True, exist_ok=True)
    ignore = LOCAL_WORKSPACE / ".gitignore"
    if not ignore.exists():
        ignore.write_text(
            "# Local copy of the workspace, for `hexa local run`.\n*\n", encoding="utf-8"
        )
    return folder


def _local_versions(dataset: Path) -> list[str]:
    """The versions in the local copy of a dataset, natural-sorted with the latest last."""
    return sorted(
        (p.name for p in dataset.iterdir() if p.is_dir()),
        key=lambda name: [
            (0, int(p)) if p.isdigit() else (1, p.lower()) for p in re.split(r"(\d+)", name)
        ],
    )


def _parse_item(item: str) -> tuple[str, str]:
    kind, _, name = item.strip("/").partition("/")
    if kind not in KINDS:
        raise click.UsageError(
            f"Invalid item '{item}': expected a path starting with {', '.join(KINDS)}, "
            "such as datasets/population"
        )
    return kind, name


def _resolve_files(library: Client, item: str, path: str) -> _Copy:
    root = LOCAL_WORKSPACE / "files"
    found = library.files.get(path) if path else None
    if found is None or found.is_directory:
        listed = library.files.list(found.path if found else "", recursive=True)
    else:
        listed = [found]
    downloads = [
        _Download(local_path(root, f.path), f.size, _stream_reader(library.files.read, f.path))
        for f in listed
    ]
    target = local_path(root, found.path) if found else root
    return _Copy(item, "files", target, downloads, folder=found is None or found.is_directory)


def _resolve_dataset(library: Client, item: str, name: str) -> _Copy:
    dataset, at, version_name = name.partition("@")
    if at and not version_name:
        raise click.UsageError(f"Invalid item '{item}': give a version after @")
    version = library.datasets.get_version(dataset, version_name or None)
    if version.workspace != library.workspace:
        reference = f"{version.workspace}/{version.dataset}"
        try:
            resolved = library.datasets.get(version.dataset)
        except NotFoundError:
            resolved = None
        if resolved is None or resolved.workspace != version.workspace:
            raise click.ClickException(
                f"In workspace {library.workspace}, the slug {version.dataset} does not name "
                f"the shared dataset {reference}, so `hexa local run` could not use a local "
                f"copy of it. Use `hexa datasets download {reference}` to save it elsewhere."
            )
    if "/" in version.name or version.name in (".", ".."):
        raise click.ClickException(
            f"Version '{version.name}' cannot be a folder name, so it cannot be copied"
        )
    folder = local_path(LOCAL_WORKSPACE / "datasets", f"{version.dataset}/{version.name}")
    downloads = [
        _Download(local_path(folder, f.path), f.size, _stream_reader(library.datasets.read, f))
        for f in library.datasets.list_files(version)
    ]
    return _Copy(
        item,
        "datasets",
        folder,
        downloads,
        {"dataset": version.dataset, "version": version.name},
        folder=True,
    )


def _resolve_connection(
    library: Client,
    config: ResolvedCredentials | None,
    item: str,
    slug: str,
    *,
    scaffold: bool,
    force: bool,
) -> _Copy:
    connection = library.connections.get(slug)
    target = local_path(LOCAL_WORKSPACE / "connections", f"{connection.slug}.json")
    if scaffold:
        payload = connection_json(connection, show_secrets=False)
        payload["fields"] = {k: "" if v is None else v for k, v in payload["fields"].items()}
        missing = sorted(f.code for f in connection.fields if f.secret)
        if missing:
            note(
                f"Scaffolded connections/{connection.slug} with empty placeholders for "
                f"{', '.join(missing)}"
            )
    else:
        payload = connection_json(connection, show_secrets=True)
        missing = [code for code, value in payload["fields"].items() if value is None]
        if missing:
            if config is not None and config.is_companion_login:
                # Refuse overwriting an existing file before opening a browser approval tab.
                check_targets([target], force=force)
                headless = is_headless()

                def show_url(approve_url: str) -> None:
                    if headless:
                        note(
                            f"Approve reading secrets for '{slug}' in any browser:\n  {approve_url}"
                        )
                    else:
                        note(f"Opening browser to approve reading secrets for '{slug}'…")
                        note(f"If the browser does not open, visit:\n  {approve_url}")

                payload = pull_connection_secrets(
                    config.url, config.workspace, slug, no_browser=headless, on_url=show_url
                )
                missing = [code for code, value in payload["fields"].items() if value is None]
            if missing:
                raise click.ClickException(
                    f"The token cannot read {', '.join(missing)} of connection {slug}: only "
                    "workspace editors and admins can read secret values (or pass --scaffold "
                    "to fill them in locally)."
                )
    content = json.dumps(payload, indent=2) + "\n"
    download = _Download(target, len(content.encode()), lambda: [content.encode()])
    return _Copy(
        item,
        "connections",
        target,
        [download],
        {"connection": connection.slug, "type": connection.type},
    )


def _stream_reader[T](
    opener: Callable[[T], AbstractContextManager[Iterable[bytes]]], arg: T
) -> Callable[[], Iterable[bytes]]:
    def read() -> Iterable[bytes]:
        with opener(arg) as stream:
            yield from stream

    return read


def _files_in(folder: Path) -> list[tuple[Path, int]]:
    if not folder.is_dir():
        return []
    return [(p, p.stat().st_size) for p in folder.rglob("*") if p.is_file()]

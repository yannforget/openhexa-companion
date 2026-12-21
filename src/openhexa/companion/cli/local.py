"""`hexa local` commands: manage `.hexa/workspace/` copies and run pipelines locally in containers."""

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
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

import click

from openhexa.companion import Client, DatasetFile, DatasetVersion, NotFoundError, Workspace
from openhexa.companion.cli.common import (
    LOCAL_WORKSPACE,
    LazyClient,
    check_targets,
    confirm,
    force_option,
    format_size,
    json_option,
    local_path,
    local_versions,
    local_workspace,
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

# Kinds of items stored under `.hexa/workspace/`.
KINDS = ("files", "datasets", "connections")
# Default pipeline image when the workspace sets none.
DEFAULT_IMAGE = "blsq/openhexa-blsq-environment:latest"
# Standalone runtime script copied into pipeline containers.
RUNTIME = Path(__file__).parent / "runtime.py"
# Container engines tried in order when none is explicitly configured.
ENGINES = ("docker", "podman")
# Oldest Podman with `--userns=keep-id:uid=...,gid=...`.
MIN_PODMAN = (4, 3)
# Seconds to wait for an engine command that does not run a container.
ENGINE_TIMEOUT = 60
# Seconds a pipeline has to exit after Ctrl-C before its container is stopped.
INTERRUPT_GRACE = 10
INTERRUPTED_EXIT_CODE = 130


@dataclass(frozen=True)
class Download:
    """A file to write in the local copy, with a function returning its content."""

    target: Path
    size: int
    content: Callable[[], Iterable[bytes]]


@dataclass
class Copy:
    """The local copy of an item that `pull` writes, and its JSON."""

    item: str
    local_path: Path
    downloads: list[Download]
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
class Engine:
    """A container engine command, such as `docker` or `distrobox-host-exec podman`."""

    command: list[str]
    podman: bool
    selinux: bool


@dataclass(frozen=True)
class Mount:
    host: Path
    container: str
    writable: bool


@click.group()
def local() -> None:
    """Run pipelines locally and manage the local copy of the workspace.

    Local copies live in .hexa/workspace/ (excluded from Git). `hexa local run` reads
    them instead of the workspace, and refuses changes to the workspace unless
    --allow-remote-writes is given.
    """


@local.command()
@click.argument("items", nargs=-1, required=True)
@force_option
@json_option
@pass_client
def pull(client: LazyClient, items: tuple[str, ...], force: bool, as_json: bool) -> None:
    """Copy workspace files, dataset versions and connections into .hexa/workspace/.

    Each ITEM names what to copy: files/PATH (or files), datasets/DATASET (or
    datasets/DATASET@VERSION), or connections/SLUG (with secrets).
    """
    for item in items:
        kind, name = _split(item)
        if kind != "files" and not name:
            raise click.UsageError(f"Name the {kind[:-1]} to pull, such as {kind}/SLUG")
    library = client.get()
    copies = [_resolve(library, item) for item in items]
    _drop_repeated_downloads(copies)
    check_targets((d.target for copy in copies for d in copy.downloads), force=force)
    for copy in copies:
        local_workspace(_split(copy.item)[0])
        if copy.folder:
            copy.local_path.mkdir(parents=True, exist_ok=True)
        for download in copy.downloads:
            save_stream(download.content(), download.target)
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
    folder = LOCAL_WORKSPACE / "datasets"
    for dataset in sorted(p for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else ():
        versions = local_versions(dataset)
        datasets.append(
            {
                "dataset": dataset.name,
                "versions": versions,
                "used": versions[-1] if versions else None,
            }
        )
    folder = LOCAL_WORKSPACE / "connections"
    connections = sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []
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
    target = _local_item(item) if item else LOCAL_WORKSPACE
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
    "--ignore-local-datasets",
    is_flag=True,
    help="Read every dataset from the workspace, even those with a local copy.",
)
@click.option(
    "--ignore-local-connections",
    is_flag=True,
    help="Read every connection from the workspace, even those with a local file.",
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
    ignore_local_datasets: bool,
    ignore_local_connections: bool,
    allow_remote_writes: bool,
    dry_run: bool,
    as_json: bool,
) -> None:
    """Run the pipeline in SOURCE locally, without deploying it.

    SOURCE is a directory with pipeline.py, the current directory by default. Reads
    local copies from .hexa/workspace/ and everything else from the workspace; remote
    writes are blocked unless --allow-remote-writes is given.
    """
    parameters = read_parameters(params, params_file)
    files = source_files(source)
    config = client.config()
    workspace = client.get().get_workspace()
    engine = find_engine(engine_choice or os.environ.get("HEXA_CONTAINER_ENGINE"))
    chosen, reason = choose_image(image, workspace)
    note(f"Image: {chosen} ({reason})")
    present = has_image(engine, chosen)
    datasets = None if ignore_local_datasets else _existing(LOCAL_WORKSPACE / "datasets")
    connections = None if ignore_local_connections else _existing(LOCAL_WORKSPACE / "connections")
    if connections:
        check_connections(connections)
    note(f"Local: {describe_local(datasets, connections)}")
    note(
        "Remote writes: allowed"
        if allow_remote_writes
        else "Remote writes: refused (--allow-remote-writes to allow)"
    )

    run_id = uuid.uuid4().hex[:12]
    run_dir = cache_dir() / "runs" / run_id
    mounts = [
        Mount(run_dir / "pipeline", "/home/jovyan/pipeline", writable=False),
        Mount(LOCAL_WORKSPACE.absolute() / "files", "/home/jovyan/workspace", writable=True),
        Mount(run_dir / "runtime", "/hexa/runtime", writable=False),
        Mount(run_dir / "run", "/hexa/run", writable=True),
    ]
    if datasets:
        mounts.append(Mount(datasets.absolute(), "/hexa/workspace/datasets", writable=True))
    if connections:
        mounts.append(Mount(connections.absolute(), "/hexa/workspace/connections", writable=False))
    name = f"hexa-run-{run_id}"
    command = container_command(engine, chosen, name, mounts)
    if dry_run:
        if not present:
            note(f"The image is not in the {engine_name(engine)} cache: a run would pull it.")
        click.echo(shlex.join(command))
        return

    if not present:
        pull_image(engine, chosen)
    local_workspace("files")
    stage(source, files, run_dir)
    settings = {
        "openhexa_url": config.url,
        "token": config.token,
        "workspace": config.workspace,
        "run_id": f"local-{run_id}",
        "pipeline_code": source.absolute().name,
        "parameters": parameters,
        "allow_remote_writes": allow_remote_writes,
    }
    started = time.monotonic()
    try:
        code, interrupted = run_container(engine, command, name, settings, quiet_stdout=as_json)
        summary = read_summary(run_dir / "run" / "summary.json")
    finally:
        shutil.rmtree(run_dir)
    exit_code = INTERRUPTED_EXIT_CODE if interrupted else code
    summary = {
        "exit_code": exit_code,
        "status": "interrupted" if interrupted else "success" if code == 0 else "failed",
        "duration_seconds": round(time.monotonic() - started),
        "image": chosen,
        **summary,
    }
    if as_json:
        click.echo(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print_summary(summary, datasets)
    if exit_code:
        raise click.exceptions.Exit(exit_code)


# Container engine and staging helpers.


def find_engine(choice: str | None) -> Engine:
    """Find Docker or rootless Podman (>= 4.3) and whether SELinux mount labels are needed."""
    candidates = [shlex.split(choice)] if choice else [[name] for name in ENGINES]
    for command in candidates:
        version = _answer([*command, "version"])
        if version is not None:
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
        options = _answer([*command, "info", "--format", "{{json .SecurityOptions}}"]) or ""
        return Engine(command, podman=False, selinux="selinux" in options)
    found = re.search(r"Version:\s*(\d+)\.(\d+)", version)
    if found and (int(found[1]), int(found[2])) < MIN_PODMAN:
        raise click.ClickException(
            f"Podman {found[1]}.{found[2]} is too old: local runs need Podman "
            f"{'.'.join(map(str, MIN_PODMAN))} or later."
        )
    info = _answer(
        [
            *command,
            "info",
            "--format",
            "{{.Host.Security.Rootless}} {{.Host.Security.SELinuxEnabled}}",
        ]
    )
    rootless, _, selinux = (info or "").strip().partition(" ")
    if rootless != "true":
        raise click.ClickException(
            "Podman runs as root: local runs need rootless Podman, so that the files "
            "the pipeline writes belong to you. Run hexa as your own user."
        )
    return Engine(command, podman=True, selinux=selinux == "true")


def engine_name(engine: Engine) -> str:
    return "Podman" if engine.podman else "Docker"


def choose_image(option: str | None, workspace: Workspace) -> tuple[str, str]:
    """Return the image to run, fully qualified, and why it was chosen."""
    if option:
        return qualified(option), "--image"
    if workspace.docker_image:
        return qualified(workspace.docker_image), "the workspace's image"
    reason = (
        "default: the workspace sets none, and hosted runs use the instance's default, "
        "which may differ"
    )
    return qualified(DEFAULT_IMAGE), reason


def qualified(image: str) -> str:
    """Prefix Docker Hub to an image without registry, since Podman may not guess it."""
    if re.fullmatch(r"(sha256:)?[0-9a-f]{12,64}", image):
        return image
    first, _, rest = image.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        return image
    return f"docker.io/{image}" if rest else f"docker.io/library/{image}"


def has_image(engine: Engine, image: str) -> bool:
    return _answer([*engine.command, "image", "inspect", image]) is not None


def pull_image(engine: Engine, image: str) -> None:
    note(f"Pulling {image}: several GB, once. Later runs reuse it.")
    try:
        subprocess.run([*engine.command, "pull", "--platform", "linux/amd64", image], check=True)
    except subprocess.CalledProcessError as err:
        raise click.ClickException(
            f"Cannot pull {image} (exit code {err.returncode}). Check the image name and "
            "your connection, or pass a local image with --image."
        ) from err


def cache_dir() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "openhexa-companion"


def describe_local(datasets: Path | None, connections: Path | None) -> str:
    parts = ["files"]
    for folder in sorted(p for p in datasets.iterdir() if p.is_dir()) if datasets else ():
        versions = local_versions(folder)
        parts.append(f"dataset {folder.name} ({versions[-1] if versions else 'no version'})")
    if connections:
        parts += [f"connection {p.stem}" for p in sorted(connections.glob("*.json"))]
    return ", ".join(parts)


def check_connections(folder: Path) -> None:
    """Refuse connection files the SDK could not use, such as ones without secrets."""
    for path in sorted(folder.glob("*.json")):
        fields = _connection_fields(path)
        if fields is None:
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


def container_command(engine: Engine, image: str, name: str, mounts: list[Mount]) -> list[str]:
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
    for mount in mounts:
        options = ["rw" if mount.writable else "ro"] + (["z"] if engine.selinux else [])
        command += ["--volume", f"{mount.host}:{mount.container}:{','.join(options)}"]
    return [*command, image, "/hexa/runtime/runtime.py"]


def stage(source: Path, files: list[Path], run_dir: Path) -> None:
    """Copy pipeline source files and the standalone `runtime.py` script into `run_dir`."""
    for path in files:
        target = run_dir / "pipeline" / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    (run_dir / "runtime").mkdir()
    shutil.copy2(RUNTIME, run_dir / "runtime" / "runtime.py")
    (run_dir / "run").mkdir()


def run_container(
    engine: Engine,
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
    stdin = process.stdin
    if stdin is None:
        raise RuntimeError("The engine was started without stdin")
    try:
        stdin.write(json.dumps(settings) + "\n")
        stdin.close()
    except BrokenPipeError:
        pass
    reader = threading.Thread(target=_copy, args=(process.stdout, quiet_stdout), daemon=True)
    reader.start()
    try:
        return _wait(process, reader), False
    except KeyboardInterrupt:
        note("Interrupting the run...")
        subprocess.run(
            [*engine.command, "kill", "--signal=INT", name],
            capture_output=True,
            check=False,
            timeout=ENGINE_TIMEOUT,
        )
        try:
            return _wait(process, reader, timeout=INTERRUPT_GRACE), True
        except subprocess.TimeoutExpired:
            note("The pipeline did not stop: stopping its container.")
            subprocess.run(
                [*engine.command, "stop", "-t", "5", name],
                capture_output=True,
                check=False,
                timeout=ENGINE_TIMEOUT,
            )
            return _wait(process, reader), True


def read_summary(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"complete": False}
    summary = json.loads(path.read_text(encoding="utf-8"))
    summary.pop("exit_code", None)
    summary.pop("duration_seconds", None)
    return {"complete": True, **summary}


def print_summary(summary: dict[str, Any], datasets: Path | None) -> None:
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


# Private helpers for `pull` / `clean` / `run`.


def _split(item: str) -> tuple[str, str]:
    kind, _, name = item.strip("/").partition("/")
    if kind not in KINDS:
        raise click.UsageError(
            f"Invalid item '{item}': expected a path starting with {', '.join(KINDS)}, "
            "such as datasets/population"
        )
    return kind, name


def _drop_repeated_downloads(copies: list[Copy]) -> None:
    seen: set[Path] = set()
    for copy in copies:
        downloads = [d for d in copy.downloads if d.target not in seen]
        seen.update(d.target for d in downloads)
        copy.downloads = downloads


def _resolve(library: Client, item: str) -> Copy:
    kind, name = _split(item)
    if kind == "files":
        return _resolve_files(library, item, name)
    if kind == "datasets":
        return _resolve_dataset(library, item, name)
    return _resolve_connection(library, item, name)


def _resolve_files(library: Client, item: str, path: str) -> Copy:
    root = LOCAL_WORKSPACE / "files"
    found = library.files.get(path) if path else None
    if found is None or found.is_directory:
        listed = library.files.list(found.path if found else "", recursive=True)
    else:
        listed = [found]
    downloads = [
        Download(local_path(root, f.path), f.size, _file_reader(library, f.path)) for f in listed
    ]
    target = local_path(root, found.path) if found else root
    return Copy(item, target, downloads, folder=found is None or found.is_directory)


def _file_reader(library: Client, path: str) -> Callable[[], Iterable[bytes]]:
    def read() -> Iterable[bytes]:
        with library.files.read(path) as stream:
            yield from stream

    return read


def _resolve_dataset(library: Client, item: str, name: str) -> Copy:
    dataset, at, version_name = name.partition("@")
    if at and not version_name:
        raise click.UsageError(f"Invalid item '{item}': give a version after @")
    version = library.datasets.version(dataset, version_name or None)
    _check_slug(library, version)
    if "/" in version.name or version.name in (".", ".."):
        raise click.ClickException(
            f"Version '{version.name}' cannot be a folder name, so it cannot be copied"
        )
    folder = local_path(LOCAL_WORKSPACE / "datasets", f"{version.dataset}/{version.name}")
    downloads = [
        Download(local_path(folder, f.path), f.size, _dataset_file_reader(library, f))
        for f in library.datasets.files(version)
    ]
    return Copy(
        item, folder, downloads, {"dataset": version.dataset, "version": version.name}, folder=True
    )


def _dataset_file_reader(library: Client, file: DatasetFile) -> Callable[[], Iterable[bytes]]:
    def read() -> Iterable[bytes]:
        with library.datasets.read(file) as stream:
            yield from stream

    return read


def _check_slug(library: Client, version: DatasetVersion) -> None:
    if version.workspace == library.workspace:
        return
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


def _resolve_connection(library: Client, item: str, slug: str) -> Copy:
    connection = library.connections.get(slug)
    missing = [
        code for code, value in connection.values(include_secrets=True).items() if value is None
    ]
    if missing:
        raise click.ClickException(
            f"The token cannot read {', '.join(missing)} of connection {slug}: only "
            "workspace editors and admins can read secret values."
        )
    content = json.dumps(connection_json(connection, show_secrets=True), indent=2) + "\n"
    target = local_path(LOCAL_WORKSPACE / "connections", f"{connection.slug}.json")
    download = Download(target, len(content.encode()), lambda: [content.encode()])
    return Copy(item, target, [download], {"connection": connection.slug, "type": connection.type})


def _files_in(folder: Path) -> list[tuple[Path, int]]:
    if not folder.is_dir():
        return []
    return [(p, p.stat().st_size) for p in folder.rglob("*") if p.is_file()]


def _local_item(item: str) -> Path:
    kind, name = _split(item)
    if not name:
        return LOCAL_WORKSPACE / kind
    if kind == "datasets":
        return local_path(LOCAL_WORKSPACE / kind, name.replace("@", "/", 1))
    if kind == "connections":
        return local_path(LOCAL_WORKSPACE / kind, f"{name.removesuffix('.json')}.json")
    return local_path(LOCAL_WORKSPACE / kind, name)


def _existing(folder: Path) -> Path | None:
    return folder if folder.is_dir() else None


def _answer(command: list[str]) -> str | None:
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, check=True, timeout=ENGINE_TIMEOUT
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    return result.stdout


def _connection_fields(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        return None
    fields = data.get("fields")
    return fields if isinstance(fields, dict) else None


def _copy(source: IO[str] | None, to_stderr: bool) -> None:
    for line in source or ():
        click.echo(line, nl=False, err=to_stderr)


def _wait(
    process: subprocess.Popen[str], reader: threading.Thread, timeout: float | None = None
) -> int:
    code = process.wait(timeout=timeout)
    reader.join()
    return code

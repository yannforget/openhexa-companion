"""`hexa datasets` commands."""

import json
from pathlib import Path
from typing import Any

import click

from openhexa.companion import Client, DatasetVersion
from openhexa.companion.cli.common import (
    LazyClient,
    check_targets,
    confirm,
    cut,
    fetch_limit,
    force_option,
    format_size,
    format_time,
    json_option,
    limit_option,
    local_path,
    nest,
    note,
    pass_client,
    print_bytes,
    print_json,
    print_table,
    save_stream,
    upload_pairs,
    yes_option,
)

dataset_argument = click.argument("dataset")
SHOWN_VERSIONS = 5
version_option = click.option(
    "--version", "version_name", help="Version name. Defaults to the latest version."
)
description_option = click.option(
    "-d", "--description", help="Description of the dataset, in Markdown."
)
message_option = click.option("-m", "--message", help="What changed in this version.")


@click.group()
def datasets() -> None:
    """Read and publish datasets.

    DATASET is a dataset slug, or WORKSPACE/SLUG for a dataset shared from another
    workspace.
    """


@datasets.command("list")
@limit_option("datasets")
@json_option
@pass_client
def list_datasets(client: LazyClient, limit: int | None, as_json: bool) -> None:
    """List the datasets of the workspace, including those shared with it."""
    workspace = client.get().workspace
    items = cut(
        client.get().datasets.list(limit=fetch_limit(limit)),
        limit,
        empty=f"No datasets in workspace {workspace}",
    )
    if as_json:
        print_json(items)
        return
    print_table(
        [
            (d.slug if d.workspace == workspace else d.reference, d.latest_version, d.name)
            for d in items
        ],
        ("dataset", "latest version", "name"),
    )


@datasets.command()
@dataset_argument
@json_option
@pass_client
def show(client: LazyClient, dataset: str, as_json: bool) -> None:
    """Show a dataset, its newest versions and its description.

    With --json, prints the dataset with its newest `versions`.
    """
    library = client.get()
    item = library.datasets.get(dataset)
    versions = library.datasets.list_versions(dataset, limit=SHOWN_VERSIONS + 1)
    if len(versions) > SHOWN_VERSIONS:
        note(
            f"Showing the {SHOWN_VERSIONS} newest versions; list them all with "
            f"`hexa datasets versions {dataset}`"
        )
    versions = versions[:SHOWN_VERSIONS]
    if as_json:
        print_json(nest(item, versions=versions))
        return
    click.echo(f"{item.name} ({item.reference})")
    click.echo(f"Latest version: {item.latest_version or 'none'}")
    if versions:
        click.echo()
        _print_versions(versions)
    if item.attributes:
        click.echo("Attributes:")
        for key, value in item.attributes.items():
            click.echo(f"  {key}={json.dumps(value, ensure_ascii=False)}")
    if item.description:
        click.echo()
        click.echo(item.description)


@datasets.command()
@dataset_argument
@version_option
@limit_option("files")
@json_option
@pass_client
def files(
    client: LazyClient, dataset: str, version_name: str | None, limit: int | None, as_json: bool
) -> None:
    """List the files of a dataset version.

    Each file names its version, also printed on stderr.
    """
    library = client.get()
    version = library.datasets.get_version(dataset, version_name)
    note(f"Version {version.name}")
    items = cut(
        library.datasets.list_files(version, limit=fetch_limit(limit)),
        limit,
        empty=f"Version {version.name} of dataset {dataset} has no files",
    )
    if as_json:
        print_json(items)
        return
    print_table(
        [(f.path, format_size(f.size), f.content_type) for f in items],
        ("path", "size", "content type"),
    )


@datasets.command()
@dataset_argument
@click.argument("paths", nargs=-1)
@version_option
@click.option(
    "-o",
    "--output",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path(),
    help="Directory to save the files in, keeping their paths within the version. "
    "Defaults to the current directory.",
)
@force_option
@json_option
@pass_client
def download(
    client: LazyClient,
    *,
    dataset: str,
    paths: tuple[str, ...],
    version_name: str | None,
    output: Path,
    force: bool,
    as_json: bool,
) -> None:
    """Download files of a dataset version: those at PATHS, or all of them.

    Files keep their paths within the version. To copy a version for `hexa local run`,
    use `hexa local pull datasets/DATASET[@VERSION]`. Existing local files are left
    untouched unless --force is given; the command stops before downloading anything if
    one exists. With --json, prints the files written, with their `local_path`.
    """
    library = client.get()
    version = library.datasets.get_version(dataset, version_name)
    if paths:
        selected = [library.datasets.get_file(version, path) for path in paths]
    else:
        selected = library.datasets.list_files(version)
    targets = [(file, local_path(output, file.path)) for file in selected]
    check_targets((target for _, target in targets), force=force)
    for file, target in targets:
        with library.datasets.read(file) as stream:
            save_stream(stream, target)
        note(f"{target} ({format_size(file.size)})")
    note(f"Downloaded {len(targets)} file(s) of version {version.name} to {output}")
    if as_json:
        print_json([nest(file, local_path=str(target)) for file, target in targets])


@datasets.command()
@dataset_argument
@click.argument("paths", nargs=-1)
@version_option
@limit_option("URLs")
@json_option
@pass_client
def urls(
    client: LazyClient,
    *,
    dataset: str,
    paths: tuple[str, ...],
    version_name: str | None,
    limit: int | None,
    as_json: bool,
) -> None:
    """Get signed URLs serving the files of a dataset version: those at PATHS, or all of them.

    Anyone with a URL can read the file without authentication until it expires, after
    10 minutes to 1 hour; run the command again for new ones. The URLs support HTTP range
    requests, so DuckDB or Polars can read Parquet files in place. Treat them as secrets:
    don't save them in files or code.

    Prints one file per line, its path and URL separated by a tab, and the version on
    stderr. With --json, prints the dataset, version and `urls` by path.
    """
    library = client.get()
    version = library.datasets.get_version(dataset, version_name)
    note(f"Version {version.name}")
    if paths:
        found = library.datasets.get_file_urls(version, paths)
    else:
        found = library.datasets.get_file_urls(version, limit=fetch_limit(limit))
    items = cut(
        list(found.items()),
        limit,
        empty=f"Version {version.name} of dataset {dataset} has no files",
        complete=bool(paths),
    )
    if as_json:
        print_json(
            {
                "dataset": dataset,
                "version": version.name,
                "version_id": version.id,
                "urls": dict(items),
            }
        )
        return
    for path, url in items:
        click.echo(f"{path}\t{url}")


@datasets.command()
@dataset_argument
@click.argument("path")
@version_option
@json_option
@pass_client
def read(
    client: LazyClient, dataset: str, path: str, version_name: str | None, as_json: bool
) -> None:
    """Print the file at PATH of a dataset version to stdout, as is, without saving it.

    PATH is the path of the file within the version, as `hexa datasets files` lists it.
    Pipe it into `head` to look at the start of a large file. With --json, only errors
    are printed as JSON: the content is printed as is, since it may not be text. Use
    `hexa datasets download` to save files.
    """
    del as_json  # The content is never JSON; the root command prints errors as JSON.
    library = client.get()
    file = library.datasets.get_file(library.datasets.get_version(dataset, version_name), path)
    with library.datasets.read(file) as stream:
        print_bytes(stream)


@datasets.command()
@click.argument("name")
@click.argument("sources", nargs=-1, type=click.Path(exists=True, path_type=Path))
@click.option(
    "--version",
    "version_name",
    help="Name of the first version, when SOURCES are given. Defaults to v1.",
)
@description_option
@message_option
@json_option
@pass_client
def create(
    client: LazyClient,
    *,
    name: str,
    sources: tuple[Path, ...],
    version_name: str | None,
    description: str | None,
    message: str | None,
    as_json: bool,
) -> None:
    """Create a dataset named NAME and print its slug.

    With SOURCES, publishes them as its first version, as `hexa datasets publish` does;
    without them, the dataset is empty. With --json, prints the dataset, with the first
    version and its `files` as `version` when SOURCES are given.
    """
    if not sources and (version_name is not None or message is not None):
        raise click.UsageError("--version and --message apply to the first version: give SOURCES")
    uploads = upload_pairs(sources) if sources else []
    library = client.get()
    item = library.datasets.create(name, description or "")
    version = None
    if uploads:
        version = _publish(library, item.slug, uploads, version_name or "v1", message)
        item = library.datasets.get(item.slug)
    if as_json:
        print_json(item if version is None else nest(item, version=version))
        return
    click.echo(item.slug)


@datasets.command()
@dataset_argument
@click.argument("sources", nargs=-1, required=True, type=click.Path(exists=True, path_type=Path))
@click.option("--version", "version_name", required=True, help="Name of the new version.")
@message_option
@json_option
@pass_client
def publish(
    client: LazyClient,
    *,
    dataset: str,
    sources: tuple[Path, ...],
    version_name: str,
    message: str | None,
    as_json: bool,
) -> None:
    """Publish SOURCES as a new version of a dataset, which becomes its latest version.

    Files are added at the root of the version. The files in a directory keep their
    path relative to it; hidden files and directories, such as `.env`, are skipped.
    With --json, prints the version with its `files`.
    """
    uploads = upload_pairs(sources)
    version = _publish(client.get(), dataset, uploads, version_name, message)
    if as_json:
        print_json(version)
        return
    click.echo(version["name"])


@datasets.command()
@dataset_argument
@click.option("--name", help="New name of the dataset. Its slug does not change.")
@description_option
@click.option(
    "--set-attr",
    "set_attrs",
    multiple=True,
    metavar="KEY=VALUE",
    help="Set a custom attribute. VALUE is read as JSON if it can be (2025, true, "
    '["COD","SEN"]), as text otherwise. Repeat for several.',
)
@click.option(
    "--delete-attr",
    "delete_attrs",
    multiple=True,
    metavar="KEY",
    help="Remove a custom attribute. Repeat for several.",
)
@json_option
@pass_client
def update(
    client: LazyClient,
    *,
    dataset: str,
    name: str | None,
    description: str | None,
    set_attrs: tuple[str, ...],
    delete_attrs: tuple[str, ...],
    as_json: bool,
) -> None:
    """Change the name, description or custom attributes of a dataset.

    With --json, prints the dataset.
    """
    if name is None and description is None and not set_attrs and not delete_attrs:
        raise click.UsageError("Give --name, --description, --set-attr or --delete-attr")
    parsed_attrs: list[tuple[str, Any]] = []
    for entry in set_attrs:
        key, sep, raw = entry.partition("=")
        if not sep or not key:
            raise click.BadParameter(f"Expected KEY=VALUE, got '{entry}'", param_hint="--set-attr")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        parsed_attrs.append((key, value))
    library = client.get()
    item = None
    if name is not None or description is not None:
        item = library.datasets.update(dataset, name=name, description=description)
    for key, value in parsed_attrs:
        item = library.datasets.set_attribute(dataset, key, value)
    for key in delete_attrs:
        item = library.datasets.delete_attribute(dataset, key)
    assert item is not None
    note(f"Updated dataset {item.reference}")
    if as_json:
        print_json(item)


@datasets.command()
@dataset_argument
@click.option(
    "--version",
    "version_name",
    help="Delete only this version and its files instead of the whole dataset.",
)
@yes_option
@json_option
@pass_client
def delete(
    client: LazyClient, dataset: str, version_name: str | None, yes: bool, as_json: bool
) -> None:
    """Delete a dataset, or a single version with --version.

    Deleting the latest version makes the previous one the latest. With --json, prints
    the deleted dataset or version.
    """
    library = client.get()
    if version_name is not None:
        version = library.datasets.get_version(dataset, version_name)
        count = len(library.datasets.list_files(version))
        confirm(
            f"Delete version '{version.name}' of dataset '{dataset}' and its {count} file(s)",
            yes=yes,
        )
        library.datasets.delete_version(version)
        note(f"Deleted version {version.name} of dataset {dataset}")
        if as_json:
            print_json(version)
        return
    item = library.datasets.get(dataset)
    count = len(library.datasets.list_versions(dataset))
    confirm(f"Delete dataset '{item.reference}' and its {count} version(s)", yes=yes)
    library.datasets.delete(dataset)
    note(f"Deleted dataset {item.reference}")
    if as_json:
        print_json(item)


@datasets.command("versions")
@dataset_argument
@limit_option("versions", default=20)
@json_option
@pass_client
def list_versions(client: LazyClient, dataset: str, limit: int, as_json: bool) -> None:
    """List the versions of a dataset, newest first."""
    items = cut(
        client.get().datasets.list_versions(dataset, limit=fetch_limit(limit)),
        limit,
        empty=f"Dataset {dataset} has no version yet",
    )
    if as_json:
        print_json(items)
        return
    _print_versions(items)


def _publish(
    library: Client,
    dataset: str,
    uploads: list[tuple[Path, str]],
    version_name: str,
    message: str | None,
) -> dict[str, Any]:
    """Create a version of `dataset` with the files of `uploads`, reporting progress.

    Returns:
        The version as JSON, with its `files`.
    """
    version = library.datasets.create_version(dataset, version_name, message)
    uploaded = []
    for local, path in uploads:
        uploaded.append(library.datasets.upload(version, local, path))
        note(f"{path} ({format_size(local.stat().st_size)})")
    note(f"Published version {version.name} of {dataset} with {len(uploaded)} file(s)")
    return nest(version, files=uploaded)


def _print_versions(items: list[DatasetVersion]) -> None:
    print_table(
        [(v.name, format_time(v.created_at), v.changelog or "") for v in items],
        ("version", "created", "message"),
    )

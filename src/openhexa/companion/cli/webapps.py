"""`hexa webapps` commands."""

from pathlib import Path

import click

from openhexa.companion.cli.common import (
    LazyClient,
    check_targets,
    confirm,
    cut,
    emit,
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
    print_json,
    print_table,
    save_stream,
    yes_option,
)
from openhexa.companion.webapps import Publication

# Operations a webapp may perform for the person viewing it.
SCOPES = (
    "USER_READ",
    "DATASETS_READ",
    "DATASETS_WRITE",
    "FILES_READ",
    "FILES_WRITE",
    "DATABASE_READ",
    "PIPELINES_READ",
    "PIPELINES_RUN",
)

source_argument = click.argument(
    "source_dir",
    metavar="[SOURCE]",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=".",
)


@click.group()
def webapps() -> None:
    """Read and publish webapps.

    WEBAPP is the slug of a webapp, as shown by `hexa webapps list`.
    """


@webapps.command("list")
@limit_option("webapps")
@json_option
@pass_client
def list_webapps(client: LazyClient, limit: int | None, as_json: bool) -> None:
    """List the webapps of the workspace."""
    library = client.get()
    items = cut(
        library.webapps.list(limit=fetch_limit(limit)),
        limit,
        empty=f"No webapps in workspace {library.workspace}",
    )
    emit(
        items,
        as_json=as_json,
        rows=[(w.slug, w.type, "yes" if w.public else "no", w.url) for w in items],
        headers=("webapp", "type", "public", "url"),
    )


@webapps.command()
@click.argument("webapp")
@json_option
@pass_client
def show(client: LazyClient, webapp: str, as_json: bool) -> None:
    """Show a webapp, the files of the version it serves and its latest versions.

    With --json, prints the webapp with its `files` and latest `versions`.
    """
    library = client.get()
    item = library.webapps.get(webapp)
    files = library.webapps.files(webapp) if item.type == "STATIC" else []
    versions = library.webapps.versions(webapp, limit=5) if item.type == "STATIC" else []
    if emit(nest(item, files=files, versions=versions), as_json=as_json):
        return
    click.echo(f"{item.name} ({item.slug}, {item.type})")
    click.echo(f"URL: {item.url}")
    click.echo(f"Public: {'yes' if item.public else 'no'}")
    if item.version:
        latest = " (the latest)" if versions and versions[0].id == item.version else ""
        click.echo(f"Serving version: {item.version}{latest}")
    if item.scopes:
        click.echo(f"Scopes: {', '.join(item.scopes)}")
    if item.description:
        click.echo(item.description)
    if files:
        click.echo()
        print_table([(f.path, format_size(f.size)) for f in files], ("file", "size"))
    if versions:
        click.echo()
        print_table(
            [(v.id[:10], format_time(v.created_at), v.author, v.message) for v in versions],
            ("version", "published", "author", "message"),
        )


@webapps.command()
@click.argument("webapp")
@click.option(
    "--version",
    help="ID of a version, as shown by `hexa webapps versions list`. Defaults to the one "
    "the webapp serves.",
)
@click.option(
    "-o",
    "--output",
    type=click.Path(file_okay=False, path_type=Path),
    help="Directory to save the files in. Defaults to WEBAPP.",
)
@force_option
@json_option
@pass_client
def download(
    client: LazyClient,
    *,
    webapp: str,
    version: str | None,
    output: Path | None,
    force: bool,
    as_json: bool,
) -> None:
    """Download the files of a static webapp, as it serves them by default.

    With --json, prints every file with its `local_path`, and `skipped` true for files
    of 10 MB or more that the API cannot return.
    """
    target_dir = output or Path(webapp)
    files = client.get().webapps.files(webapp, version=version, content=True)
    targets = {f.path: local_path(target_dir, f.path) for f in files if f.content is not None}
    skipped = [f for f in files if f.content is None]
    check_targets(targets.values(), force=force)
    for file in files:
        if file.path in targets:
            save_stream([file.content or b""], targets[file.path])
    note(f"Downloaded {len(targets)} file(s) to {target_dir}")
    if as_json:
        print_json(
            [
                {
                    "path": file.path,
                    "size": file.size,
                    "local_path": str(targets[file.path]) if file.path in targets else None,
                    "skipped": file.path not in targets,
                }
                for file in files
            ]
        )
    if skipped:
        for file in skipped:
            note(f"Skipped {file.path} ({format_size(file.size)})")
        raise click.ClickException(
            f"Could not download {len(skipped)} file(s) of 10 MB or more, which the API does "
            f"not return: {', '.join(f.path for f in skipped)}. The webapp still serves them."
        )


@webapps.command()
@click.argument("name")
@source_argument
@click.option("-d", "--description", help="What the webapp shows.")
@click.option("--public", is_flag=True, help="Let anyone open it without signing in.")
@click.option(
    "--scope",
    "scopes",
    multiple=True,
    type=click.Choice(SCOPES, case_sensitive=False),
    help="An OpenHEXA operation the webapp may perform for the person viewing it. Repeat "
    "for each scope.",
)
@json_option
@pass_client
def create(
    client: LazyClient,
    *,
    name: str,
    source_dir: Path,
    description: str | None,
    public: bool,
    scopes: tuple[str, ...],
    as_json: bool,
) -> None:
    """Create a static webapp named NAME from the site in SOURCE and print its slug."""
    result = client.get().webapps.create(
        name,
        source_dir,
        description=description,
        public=public,
        scopes=[scope.upper() for scope in scopes],
    )
    _report(result, as_json=as_json)


@webapps.command()
@click.argument("webapp")
@source_argument
@click.option("-m", "--message", help="What changed in this version.")
@json_option
@pass_client
def publish(
    client: LazyClient,
    *,
    webapp: str,
    source_dir: Path,
    message: str | None,
    as_json: bool,
) -> None:
    """Publish the site in SOURCE as a new version of WEBAPP and serve it.

    SOURCE is a directory with index.html at its root, the current directory by default.
    Hidden files/directories, node_modules and __pycache__ are not sent.
    """
    result = client.get().webapps.publish(webapp, source_dir, message=message)
    _report(result, as_json=as_json)


@webapps.command()
@click.argument("webapp")
@yes_option
@json_option
@pass_client
def delete(client: LazyClient, webapp: str, yes: bool, as_json: bool) -> None:
    """Delete a webapp. With --json, prints the webapp."""
    library = client.get()
    item = library.webapps.get(webapp)
    confirm(f"Delete webapp '{item.slug}' served at {item.url}", yes=yes)
    library.webapps.delete(webapp)
    note(f"Deleted webapp {item.slug}")
    if as_json:
        print_json(item)


@webapps.group()
def versions() -> None:
    """List the versions of a static webapp."""


@versions.command("list")
@click.argument("webapp")
@limit_option("versions", default=20)
@json_option
@pass_client
def list_versions(client: LazyClient, webapp: str, limit: int, as_json: bool) -> None:
    """List the versions of a static webapp, newest first."""
    items = cut(
        client.get().webapps.versions(webapp, limit=fetch_limit(limit)),
        limit,
        empty=f"Webapp {webapp} has no versions",
    )
    emit(
        items,
        as_json=as_json,
        rows=[(v.id, format_time(v.created_at), v.author, v.message) for v in items],
        headers=("version", "published", "author", "message"),
    )


def _report(result: Publication, *, as_json: bool) -> None:
    if emit(nest(result.webapp, uploaded=result.uploaded, deleted=result.deleted), as_json=as_json):
        return
    note(
        f"Published {len(result.uploaded)} file(s), removed {len(result.deleted)}: "
        f"{result.webapp.url}"
    )
    click.echo(result.webapp.slug)

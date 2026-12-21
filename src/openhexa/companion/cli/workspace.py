"""`hexa workspace`, `hexa search` and `hexa connections` commands."""

from typing import Any, TextIO

import click

from openhexa.companion import Connection
from openhexa.companion import search as search_items
from openhexa.companion.cli.common import (
    LazyClient,
    cut,
    format_time,
    json_option,
    limit_option,
    nest,
    note,
    pass_client,
    print_json,
    print_table,
)
from openhexa.companion.search import ITEM_TYPES

# Shown instead of secret values that are not requested.
HIDDEN = "********"


@click.group()
def workspace() -> None:
    """Read and edit the workspace configured in .env."""


@workspace.command()
@json_option
@pass_client
def show(client: LazyClient, as_json: bool) -> None:
    """Show the workspace and check the configuration.

    With --json, prints the workspace with `url` and `user`.
    """
    library = client.get()
    info = library.get_workspace()
    user = library.get_user()
    if as_json:
        print_json(nest(info, url=library.url, user=user))
        return
    click.echo(f"{info.name} ({info.slug})")
    click.echo(f"OpenHEXA: {library.url}")
    click.echo(f"User: {user.email}")
    click.echo(f"Docker image: {info.docker_image or 'default'}")
    click.echo(f"Public files: {info.public_files_url or 'disabled'}")
    if info.configuration:
        click.echo("Configuration:")
        for key, value in info.configuration.items():
            click.echo(f"  {key}={value}")
    if info.description:
        click.echo()
        click.echo(info.description)


@workspace.command()
@json_option
@pass_client
def homepage(client: LazyClient, as_json: bool) -> None:
    """Print the workspace homepage, in Markdown.

    Change it with `hexa workspace update --homepage`. With --json, prints the
    workspace, whose `description` is the homepage.
    """
    info = client.get().get_workspace()
    if as_json:
        print_json(info)
        return
    click.echo(info.description, nl=False)


@workspace.command()
@click.option(
    "--homepage",
    "source",
    required=True,
    type=click.File("r", encoding="utf-8"),
    help="Replace the homepage with the Markdown in this file, or - for stdin.",
)
@json_option
@pass_client
def update(client: LazyClient, source: TextIO, as_json: bool) -> None:
    """Change the workspace homepage.

    With --json, prints the workspace.
    """
    library = client.get()
    info = library.update_homepage(source.read())
    note(f"Updated the homepage of workspace {library.workspace}")
    if as_json:
        print_json(info)


@click.command()
@click.argument("query", nargs=-1)
@click.option(
    "-t",
    "--type",
    "types",
    type=click.Choice(ITEM_TYPES),
    multiple=True,
    help="Only search this type. Repeat for several.",
)
@limit_option("matches", default=20)
@json_option
@pass_client
def search(
    client: LazyClient, query: tuple[str, ...], types: tuple[str, ...], limit: int, as_json: bool
) -> None:
    """Find datasets, pipelines, webapps, saved queries and tables matching any word of QUERY.

    Searches names, slugs, descriptions and pipeline tags, ignoring case and accents.
    Give alternatives at once, such as `malaria paludisme`. Without QUERY, lists the
    most recently updated items. With --json, prints matching items with `extract`.
    """
    catalog = client.get().get_catalog(types or None)
    result = search_items(catalog.items, " ".join(query), types or None, limit)
    for kind, error in catalog.errors.items():
        note(f"Could not search {kind}s: {error}")
    total = sum(result.matches.values())
    if total > len(result.hits):
        counts = ", ".join(f"{count} {kind}s" for kind, count in result.matches.items() if count)
        note(f"Showing {len(result.hits)} of {total} matches ({counts}); use -n to show more")
    elif not total:
        note(f"No match among {result.searched} items")
    if as_json:
        print_json([nest(hit.item, extract=hit.extract) for hit in result.hits])
        return
    print_table(
        [
            (
                hit.item.type,
                hit.item.reference,
                format_time(hit.item.updated_at) if hit.item.updated_at else "",
                hit.item.name,
            )
            for hit in result.hits
        ],
        ("type", "reference", "updated", "name"),
    )


@click.group()
def connections() -> None:
    """Read the connections of the workspace."""


@connections.command("list")
@limit_option("connections")
@json_option
@pass_client
def list_connections(client: LazyClient, limit: int | None, as_json: bool) -> None:
    """List the connections of the workspace, with secret values hidden."""
    library = client.get()
    items = cut(
        library.connections.list(),
        limit,
        empty=f"No connections in workspace {library.workspace}",
        complete=True,
    )
    if as_json:
        print_json([connection_json(c, show_secrets=False) for c in items])
        return
    print_table([(c.slug, c.type, c.name) for c in items], ("connection", "type", "name"))


@connections.command("show")
@click.argument("slug")
@click.option(
    "--show-secrets",
    is_flag=True,
    help="Print secret values. Only use on your own machine, never in shared logs.",
)
@json_option
@pass_client
def show_connection(client: LazyClient, slug: str, show_secrets: bool, as_json: bool) -> None:
    """Show the fields of a connection, with secret values hidden by default."""
    connection = client.get().connections.get(slug)
    values = connection.values(include_secrets=show_secrets)
    if as_json:
        print_json(connection_json(connection, show_secrets=show_secrets))
        return
    click.echo(f"{connection.name} ({connection.slug}, {connection.type})")
    if connection.description:
        click.echo(connection.description)
    for item in connection.fields:
        value = values[item.code]
        if value is None:
            value = "(not readable with this token)" if show_secrets else HIDDEN
        click.echo(f"  {item.code}={value}")


def connection_json(connection: Connection, *, show_secrets: bool) -> dict[str, Any]:
    """Serialize a connection to JSON; `hexa local pull` saves this as the local copy."""
    return {
        "slug": connection.slug,
        "name": connection.name,
        "type": connection.type,
        "description": connection.description,
        "fields": connection.values(include_secrets=show_secrets),
    }

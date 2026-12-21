"""`hexa database` and `hexa queries` commands."""

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import TextIO

import click

from openhexa.companion.cli.common import (
    LazyClient,
    cut,
    fetch_limit,
    format_time,
    json_option,
    limit_option,
    note,
    pass_client,
    print_json,
    print_table,
)


@click.group()
def database() -> None:
    """Inspect and query the workspace PostgreSQL database.

    Use `hexa database query` for read-only SQL over the OpenHEXA API (no database
    credentials needed), or `hexa database exec` to run a local client such as psql.
    """


@database.command()
@limit_option("tables")
@json_option
@pass_client
def tables(client: LazyClient, limit: int | None, as_json: bool) -> None:
    """List the tables of the workspace database."""
    items = cut(
        client.get().database.list_tables(limit=fetch_limit(limit)),
        limit,
        empty="The workspace database has no tables",
    )
    if as_json:
        print_json(items)
        return
    print_table([(t.name, t.rows) for t in items], ("table", "rows"))


@database.command()
@click.argument("table")
@json_option
@pass_client
def show(client: LazyClient, table: str, as_json: bool) -> None:
    """Show a database table, its row count and its columns."""
    item = client.get().database.get_table(table)
    if as_json:
        print_json(item)
        return
    rows = "unknown rows" if item.rows is None else f"{item.rows} rows"
    click.echo(f"{item.name} ({rows})")
    if item.columns:
        click.echo()
        print_table([(c.name, c.type) for c in item.columns], ("column", "type"))


@database.command()
@click.argument("sql", required=False)
@click.option(
    "-f",
    "--file",
    "sql_file",
    type=click.Path(exists=True, dir_okay=False, allow_dash=True, path_type=Path),
    help="Read the SQL statement from a file, or `-` for standard input.",
)
@limit_option("rows", default=50)
@json_option
@pass_client
def query(
    client: LazyClient,
    sql: str | None,
    sql_file: Path | None,
    limit: int,
    as_json: bool,
) -> None:
    """Run a read-only SQL query on the workspace database through the OpenHEXA API.

    Runs a single statement with a read-only role and a 10-second timeout; no database
    password or direct PostgreSQL connection is needed. Pass SQL as an argument, or
    read it with --file (use `-` for stdin).
    """
    if sql is not None and sql_file is not None:
        raise click.UsageError("Give either a SQL argument or --file, not both")
    if sql_file is not None:
        statement = (
            sys.stdin.read() if str(sql_file) == "-" else sql_file.read_text(encoding="utf-8")
        )
    elif sql is not None:
        statement = sql
    else:
        raise click.UsageError("Give a SQL statement or pass --file")
    if not statement.strip():
        raise click.UsageError("SQL statement is empty")
    result = client.get().database.query(statement, max_rows=limit)
    if as_json:
        print_json(result)
        return
    if not result.rows:
        note("Query returned no rows")
        return
    print_table(result.rows, result.columns)
    if result.truncated:
        note(f"Showing the first {len(result.rows)} rows; use -n to show more")


# Options after the first word of COMMAND, such as `psql --help`, belong to COMMAND.
@database.command(
    "exec", context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False}
)
@click.argument("command", nargs=-1, required=True, type=click.UNPROCESSED)
@click.option("--write", is_flag=True, help="Connect as the user that may also write.")
@json_option
@pass_client
def exec_command(client: LazyClient, command: tuple[str, ...], write: bool, as_json: bool) -> None:
    """Run COMMAND connected to the workspace database, and exit with its exit code.

    COMMAND gets PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD and DATABASE_URL, so the
    password never has to be printed. Put `--` before COMMAND, for example
    `hexa database exec -- psql -c "select count(*) from cases"`.
    """
    del as_json  # COMMAND prints its own output; the root command prints errors as JSON.
    item = client.get().database.get_credentials(read_only=not write)
    env = os.environ | {
        "PGHOST": item.host,
        "PGPORT": str(item.port),
        "PGDATABASE": item.database,
        "PGUSER": item.username,
        "PGPASSWORD": item.password,
        "DATABASE_URL": item.url,
    }
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        process = subprocess.Popen(command, env=env)
    except FileNotFoundError:
        raise click.ClickException(f"Command not found: {command[0]}") from None
    except PermissionError:
        raise click.ClickException(f"Command is not executable: {command[0]}") from None
    else:
        code = process.wait()
    finally:
        signal.signal(signal.SIGINT, previous)
    raise click.exceptions.Exit(128 - code if code < 0 else code)


@click.group()
def queries() -> None:
    """Read and save the SQL queries of the workspace's Data Studio.

    Only the queries shared with the workspace and your own private ones are visible.
    Run a query with `hexa database exec -- psql -c "$(hexa queries sql SLUG)"`.
    """


@queries.command("list")
@limit_option("queries")
@json_option
@pass_client
def list_queries(client: LazyClient, limit: int | None, as_json: bool) -> None:
    """List the saved queries, most recently updated first."""
    library = client.get()
    items = cut(
        library.saved_queries.list(limit=fetch_limit(limit)),
        limit,
        empty=f"No saved queries in workspace {library.workspace}",
    )
    if as_json:
        print_json(items)
        return
    print_table(
        [
            (q.slug, "shared" if q.shared else "private", format_time(q.updated_at), q.name)
            for q in items
        ],
        ("query", "visibility", "updated", "name"),
    )


@queries.command("show")
@click.argument("slug")
@json_option
@pass_client
def show_query(client: LazyClient, slug: str, as_json: bool) -> None:
    """Show a saved query: its details, then its SQL."""
    item = client.get().saved_queries.get(slug)
    if as_json:
        print_json(item)
        return
    visibility = "shared with the workspace" if item.shared else "private"
    click.echo(f"{item.name} ({item.slug}, {visibility})")
    click.echo(f"By {item.author or 'a deleted user'}, updated {format_time(item.updated_at)}")
    if item.description:
        click.echo(item.description)
    click.echo()
    click.echo(item.sql.rstrip("\n"))


@queries.command()
@click.argument("slug")
@json_option
@pass_client
def sql(client: LazyClient, slug: str, as_json: bool) -> None:
    """Print only the SQL of a saved query, to pipe or save it."""
    item = client.get().saved_queries.get(slug)
    if as_json:
        print_json(item)
        return
    click.echo(item.sql, nl=False)


@queries.command()
@click.argument("name")
@click.argument("source", metavar="FILE", type=click.File("r", encoding="utf-8"))
@click.option("-d", "--description", help="What the query is for.")
@click.option("--shared", is_flag=True, help="Let every workspace member see the query.")
@json_option
@pass_client
def create(
    client: LazyClient,
    *,
    name: str,
    source: TextIO,
    description: str | None,
    shared: bool,
    as_json: bool,
) -> None:
    """Save the SQL in FILE, or - for stdin, as a query named NAME."""
    item = client.get().saved_queries.create(
        name, source.read(), description=description, shared=shared
    )
    if as_json:
        print_json(item)
        return
    note(f"Saved query {item.name}")
    click.echo(item.slug)

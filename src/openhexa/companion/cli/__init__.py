"""The `hexa` command-line interface."""

from pathlib import Path

import click

from openhexa.companion.cli.auth import auth
from openhexa.companion.cli.common import Group, LazyClient
from openhexa.companion.cli.database import database, queries
from openhexa.companion.cli.datasets import datasets
from openhexa.companion.cli.files import files
from openhexa.companion.cli.local import local
from openhexa.companion.cli.pipelines import pipelines, runs
from openhexa.companion.cli.webapps import webapps
from openhexa.companion.cli.workspace import connections, search, workspace


@click.group(cls=Group)
@click.version_option(package_name="openhexa-companion")
@click.option(
    "--env-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=".env",
    show_default=True,
    help="File with OPENHEXA_URL, OPENHEXA_WORKSPACE and OPENHEXA_TOKEN. Environment "
    "variables take precedence.",
)
@click.pass_context
def main(ctx: click.Context, env_file: Path) -> None:
    """Work with an OpenHEXA workspace.

    Every command accepts --json, which HEXA_JSON=1 turns on; errors are then printed
    as {"error": {"type", "message"}} on stderr. Exit codes: 1 for an error, 2 for
    misuse, 3 for not found, 4 for permission denied or a rejected token, 5 for a run
    that did not succeed.
    """
    ctx.obj = LazyClient(env_file)
    ctx.call_on_close(ctx.obj.close)


for _cmd in (
    auth,
    connections,
    database,
    datasets,
    files,
    local,
    pipelines,
    queries,
    runs,
    search,
    webapps,
    workspace,
):
    main.add_command(_cmd)

"""`hexa pipelines` and `hexa runs` commands."""

import io
import json
import time
import zipfile
from pathlib import Path
from typing import get_args

import click

from openhexa.companion import APIError, Client, NotFoundError, PipelineVersion, Run, RunOutput
from openhexa.companion.cli.common import (
    RUN_FAILED_EXIT_CODE,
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
    parameter_options,
    pass_client,
    print_json,
    print_table,
    read_parameters,
    save_stream,
    yes_option,
)
from openhexa.companion.runs import RunStatus

# Seconds between two checks of a run that is followed.
POLL_INTERVAL = 5

version_option = click.option(
    "--version",
    "version_name",
    help="Version name or number, such as v3. Defaults to the latest version.",
)

source_argument = click.argument(
    "source_dir",
    metavar="[SOURCE]",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=".",
)


@click.group()
def pipelines() -> None:
    """Read, publish and run pipelines on OpenHEXA.

    PIPELINE is the code of a pipeline, as shown by `hexa pipelines list`.
    """


@pipelines.command("list")
@click.option(
    "--last-run-status",
    type=click.Choice(get_args(RunStatus)),
    help="Only list pipelines whose latest run has this status, such as failed.",
)
@limit_option("pipelines")
@json_option
@pass_client
def list_pipelines(
    client: LazyClient, last_run_status: str | None, limit: int | None, as_json: bool
) -> None:
    """List the pipelines of the workspace."""
    library = client.get()
    items = cut(
        library.pipelines.list(last_run_status=last_run_status, limit=fetch_limit(limit)),
        limit,
        empty=f"No pipelines in workspace {library.workspace}"
        + (f" whose last run is {last_run_status}" if last_run_status else ""),
    )
    emit(
        items,
        as_json=as_json,
        rows=[(p.code, p.current_version or "", p.schedule or "", p.name) for p in items],
        headers=("pipeline", "version", "schedule", "name"),
    )


@pipelines.command()
@click.argument("pipeline")
@version_option
@json_option
@pass_client
def show(client: LazyClient, pipeline: str, version_name: str | None, as_json: bool) -> None:
    """Show a pipeline and a version with its parameters."""
    library = client.get()
    item = library.pipelines.get(pipeline)
    version = library.pipelines.version(pipeline, version_name)
    if emit(nest(item, version=version), as_json=as_json):
        return
    click.echo(f"{item.name} ({item.code})")
    if item.schedule:
        click.echo(f"Schedule: {item.schedule}")
    click.echo(f"Version: {version.label}, deployed {format_time(version.created_at)}")
    if version.external_link:
        click.echo(f"Link: {version.external_link}")
    if version.timeout:
        click.echo(f"Timeout: {version.timeout} s")
    if item.description:
        click.echo()
        click.echo(item.description)
    if version.parameters:
        click.echo()
        print_table(
            [
                (
                    p.code,
                    p.type + ("[]" if p.multiple else ""),
                    "yes" if p.required else "no",
                    version.config.get(p.code, p.default),
                    p.help or "",
                )
                for p in version.parameters
            ],
            ("parameter", "type", "required", "default", "help"),
        )


@pipelines.command()
@click.argument("pipeline")
@version_option
@parameter_options
@click.option("--wait", is_flag=True, help="Wait for the run to end, printing its logs.")
@json_option
@pass_client
def run(
    client: LazyClient,
    *,
    pipeline: str,
    version_name: str | None,
    params: tuple[str, ...],
    params_file: Path | None,
    wait: bool,
    as_json: bool,
) -> None:
    """Start a run of PIPELINE on OpenHEXA and print its ID.

    To run code from a local folder on this machine, use `hexa local run`. With --wait,
    exits with code 5 if the run does not succeed.
    """
    parameters = read_parameters(params, params_file)
    library = client.get()
    try:
        version = library.pipelines.version(pipeline, version_name)
    except NotFoundError as err:
        if Path(pipeline).is_dir():
            raise click.UsageError(
                f"{err}. {pipeline} is a local folder: `hexa pipelines run` runs a pipeline "
                "published on OpenHEXA; use `hexa local run` to run local code."
            ) from err
        raise
    started = library.runs.start(version, parameters)
    note(f"Started run {started.id} of {pipeline} version {version.label}")
    result = follow_run(library, started.id, print_logs=not as_json) if wait else started
    if not emit(result, as_json=as_json):
        click.echo(result.id)
    if wait:
        exit_on_failure(result)


@pipelines.command()
@click.argument("pipeline")
@version_option
@click.option(
    "-o",
    "--output",
    type=click.Path(file_okay=False, path_type=Path),
    help="Directory to save the source in. Defaults to PIPELINE.",
)
@force_option
@json_option
@pass_client
def source(
    client: LazyClient,
    *,
    pipeline: str,
    version_name: str | None,
    output: Path | None,
    force: bool,
    as_json: bool,
) -> None:
    """Download the source code of a pipeline version."""
    library = client.get()
    version = library.pipelines.version(pipeline, version_name)
    target_dir = output or Path(pipeline)
    with zipfile.ZipFile(io.BytesIO(library.pipelines.source(version))) as archive:
        members = [member for member in archive.infolist() if not member.is_dir()]
        targets = [(member, local_path(target_dir, member.filename)) for member in members]
        check_targets((target for _, target in targets), force=force)
        for member, target in targets:
            save_stream([archive.read(member)], target)
    note(f"Saved version {version.label} of {pipeline} to {target_dir}")
    if as_json:
        print_json([str(target) for _, target in targets])


@pipelines.command()
@click.argument("name")
@source_argument
@click.option("-d", "--description", help="What the pipeline does.")
@click.option("--name", "version_name", help="Name of the first version. Defaults to v1.")
@click.option("-m", "--message", help="Description of the first version.")
@click.option(
    "--link",
    "external_link",
    metavar="URL",
    help="URL with more about the version, such as its commit.",
)
@json_option
@pass_client
def create(
    client: LazyClient,
    *,
    name: str,
    source_dir: Path,
    description: str | None,
    version_name: str | None,
    message: str | None,
    external_link: str | None,
    as_json: bool,
) -> None:
    """Create a pipeline named NAME from the code in SOURCE and print its code."""
    version = client.get().pipelines.create(
        name,
        source_dir,
        description=description,
        version_name=version_name,
        version_description=message,
        external_link=external_link,
    )
    _report(version, "Created pipeline", as_json=as_json)


@pipelines.command()
@click.argument("pipeline")
@source_argument
@click.option("--name", "version_name", help="Name of the new version. Defaults to its number.")
@click.option("-m", "--message", help="What changed in this version.")
@click.option(
    "--link",
    "external_link",
    metavar="URL",
    help="URL with more about the version, such as its commit.",
)
@json_option
@pass_client
def publish(
    client: LazyClient,
    *,
    pipeline: str,
    source_dir: Path,
    version_name: str | None,
    message: str | None,
    external_link: str | None,
    as_json: bool,
) -> None:
    """Deploy the code in SOURCE as a new version of PIPELINE."""
    version = client.get().pipelines.deploy(
        pipeline,
        source_dir,
        version_name=version_name,
        description=message,
        external_link=external_link,
    )
    _report(version, "Published", as_json=as_json)


@pipelines.command()
@click.argument("pipeline")
@click.option("--name", help="Rename the pipeline. Its code does not change.")
@click.option("-d", "--description", help="What the pipeline does.")
@click.option(
    "--schedule",
    metavar="CRON",
    help="Run the pipeline on this cron schedule, such as '0 6 * * 1' for Mondays at 6:00.",
)
@click.option("--no-schedule", is_flag=True, help="Stop running the pipeline on a schedule.")
@click.option(
    "--version",
    "version_name",
    help="Version whose default values --param sets, by name or number such as v3. "
    "Defaults to the latest version.",
)
@parameter_options
@json_option
@pass_client
def update(
    client: LazyClient,
    *,
    pipeline: str,
    name: str | None,
    description: str | None,
    schedule: str | None,
    no_schedule: bool,
    version_name: str | None,
    params: tuple[str, ...],
    params_file: Path | None,
    as_json: bool,
) -> None:
    """Change the name, description, schedule or default parameter values of PIPELINE."""
    if schedule is not None and no_schedule:
        raise click.UsageError("Give either --schedule or --no-schedule, not both")
    parameters = read_parameters(params, params_file)
    if version_name is not None and not parameters:
        raise click.UsageError("--version selects the version whose values --param sets")
    changes_pipeline = any(v is not None for v in (name, description, schedule)) or no_schedule
    if not parameters and not changes_pipeline:
        raise click.UsageError(
            "Give at least one of --name, --description, --schedule, --no-schedule, --param "
            "or --params-file"
        )
    library = client.get()
    version = library.pipelines.version(pipeline, version_name)
    if parameters:
        version = library.pipelines.set_defaults(version, parameters)
        values = ", ".join(f"{code}={json.dumps(value)}" for code, value in parameters.items())
        note(f"Set default values of {pipeline} version {version.label}: {values}")
    if changes_pipeline:
        try:
            item = library.pipelines.update(
                pipeline,
                name=name,
                description=description,
                schedule=schedule,
                unschedule=no_schedule,
            )
        except APIError as err:
            if "MISSING_VERSION_CONFIG" not in err.codes:
                raise
            raise APIError(
                f"{err}. Give them values with --param CODE=VALUE in this command, or check "
                f"them with `hexa pipelines show {pipeline}`",
                err.codes,
            ) from err
        note(f"Updated pipeline {item.code}")
    else:
        item = library.pipelines.get(pipeline)
    if as_json:
        print_json(nest(item, version=version))


@pipelines.command()
@click.argument("pipeline")
@yes_option
@json_option
@pass_client
def delete(client: LazyClient, pipeline: str, yes: bool, as_json: bool) -> None:
    """Delete a pipeline with its versions and runs. With --json, prints the pipeline."""
    library = client.get()
    item = library.pipelines.get(pipeline)
    count = len(library.pipelines.versions(pipeline))
    confirm(f"Delete pipeline '{item.code}' and its {count} version(s) and runs", yes=yes)
    library.pipelines.delete(pipeline)
    note(f"Deleted pipeline {item.code}")
    if as_json:
        print_json(item)


@pipelines.group()
def versions() -> None:
    """List and delete the versions of a pipeline."""


@versions.command("list")
@click.argument("pipeline")
@limit_option("versions", default=20)
@json_option
@pass_client
def list_versions(client: LazyClient, pipeline: str, limit: int, as_json: bool) -> None:
    """List the versions of a pipeline, newest first."""
    items = cut(
        client.get().pipelines.versions(pipeline, limit=fetch_limit(limit)),
        limit,
        empty=f"Pipeline {pipeline} has no version yet",
    )
    emit(
        items,
        as_json=as_json,
        rows=[(v.label, format_time(v.created_at), v.description or "") for v in items],
        headers=("version", "deployed", "message"),
    )


@versions.command("delete")
@click.argument("pipeline")
@click.argument("version_name", metavar="VERSION")
@yes_option
@json_option
@pass_client
def delete_version(
    client: LazyClient, pipeline: str, version_name: str, yes: bool, as_json: bool
) -> None:
    """Delete a version of a pipeline with its runs."""
    library = client.get()
    version = library.pipelines.version(pipeline, version_name)
    confirm(f"Delete version '{version.label}' of pipeline '{pipeline}' and its runs", yes=yes)
    library.pipelines.delete_version(version)
    note(f"Deleted version {version.label} of pipeline {pipeline}")
    if as_json:
        print_json(version)


# `hexa runs` commands.


@click.group()
def runs() -> None:
    """Inspect and stop pipeline runs on OpenHEXA.

    Start a run with `hexa pipelines run`. RUN_ID is the ID of a run, as shown by
    `hexa runs list PIPELINE`.
    """


@runs.command("list")
@click.argument("pipeline")
@limit_option("runs", default=20)
@json_option
@pass_client
def list_runs(client: LazyClient, pipeline: str, limit: int, as_json: bool) -> None:
    """List the runs of a pipeline, newest first."""
    items = cut(
        client.get().runs.list(pipeline, limit=fetch_limit(limit)),
        limit,
        empty=f"Pipeline {pipeline} has no runs",
    )
    emit(
        items,
        as_json=as_json,
        rows=[
            (
                r.id,
                r.status,
                format_time(r.started_at) if r.started_at else "",
                f"{r.duration} s",
                r.version or "",
                r.trigger or "",
            )
            for r in items
        ],
        headers=("run", "status", "started", "duration", "version", "trigger"),
    )


@runs.command("show")
@click.argument("run_id")
@json_option
@pass_client
def show_run(client: LazyClient, run_id: str, as_json: bool) -> None:
    """Show a run: status, parameters, messages and outputs."""
    run_item = client.get().runs.get(run_id)
    if emit(run_item, as_json=as_json):
        return
    click.echo(f"Run {run_item.id} of {run_item.pipeline}, version {run_item.version or 'unknown'}")
    started = format_time(run_item.started_at) if run_item.started_at else "not started"
    click.echo(f"Status: {run_item.status}, started {started}, {run_item.duration} s")
    if run_item.user:
        click.echo(f"Started by: {run_item.user} ({run_item.trigger})")
    if run_item.stopped_by:
        click.echo(f"Stopped by: {run_item.stopped_by}")
    if run_item.timeout and run_item.status in ("failed", "stopped"):
        click.echo(f"Timeout: {run_item.timeout} s")
    if run_item.parameters:
        click.echo("Parameters:")
        for code, value in run_item.parameters.items():
            click.echo(f"  {code}={json.dumps(value, ensure_ascii=False)}")
    if run_item.messages:
        click.echo("Messages:")
        for message in run_item.messages:
            click.echo(f"  {message.priority:<8} {message.message}")
    _print_outputs(run_item.outputs)
    for item in run_item.dataset_versions:
        click.echo(f"Published dataset {item.workspace}/{item.dataset} version {item.version}")


@runs.command()
@click.argument("run_id")
@click.option("-f", "--follow", is_flag=True, help="Keep printing new logs until the run ends.")
@json_option
@pass_client
def logs(client: LazyClient, run_id: str, follow: bool, as_json: bool) -> None:
    """Print the logs of a run. With --follow, exits with code 5 if it does not succeed."""
    library = client.get()
    run_item = (
        follow_run(library, run_id, print_logs=not as_json) if follow else library.runs.get(run_id)
    )
    if as_json:
        print_json(run_item)
    elif not follow:
        click.echo(run_item.logs, nl=False)
    if follow:
        exit_on_failure(run_item)


@runs.command()
@click.argument("run_id")
@json_option
@pass_client
def stop(client: LazyClient, run_id: str, as_json: bool) -> None:
    """Stop a run. With --json, prints the run, which is terminating."""
    run_item = client.get().runs.stop(run_id)
    note(f"Stopping run {run_id}")
    if as_json:
        print_json(run_item)


def follow_run(library: Client, run_id: str, *, print_logs: bool) -> Run:
    """Poll a run until it ends, printing new logs to stderr, and return it."""
    printed = 0
    status = None
    while True:
        run_item = library.runs.get(run_id)
        if print_logs:
            # Logs only grow; print what was added since the last check.
            click.echo(run_item.logs[printed:], nl=False, err=True)
            printed = len(run_item.logs)
        if run_item.status != status:
            note(f"[{run_item.status}]")
            status = run_item.status
        if run_item.finished:
            return run_item
        time.sleep(POLL_INTERVAL)


def exit_on_failure(run_item: Run) -> None:
    """Exit with code 5 if the run did not succeed."""
    if run_item.status != "success":
        raise click.exceptions.Exit(RUN_FAILED_EXIT_CODE)


def _report(version: PipelineVersion, action: str, *, as_json: bool) -> None:
    if emit(version, as_json=as_json):
        return
    note(f"{action} version {version.label} of {version.pipeline}")
    click.echo(version.pipeline)


def _print_outputs(outputs: list[RunOutput]) -> None:
    files = [output for output in outputs if output.type == "file"]
    tables = [output for output in outputs if output.type == "table"]
    others = [output for output in outputs if output.type not in ("file", "table")]
    if files:
        click.echo("Files:")
        for output in files:
            size = f"  ({format_size(output.size)})" if output.size is not None else ""
            click.echo(f"  {output.name}{size}")
    if tables:
        click.echo("Tables:")
        for output in tables:
            click.echo(f"  {output.name}")
    if others:
        click.echo("Other outputs:")
        for output in others:
            location = f": {output.uri}" if output.uri else ""
            click.echo(f"  {output.name or '(unnamed)'} ({output.type}){location}")

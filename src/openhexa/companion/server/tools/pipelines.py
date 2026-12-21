"""Read-only MCP tools for pipelines, runs, run logs, source code and webapps."""

from datetime import datetime
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from openhexa.companion import (
    Client,
    Pipeline,
    PipelineVersion,
    Run,
    SourceFile,
    Webapp,
    WebappFile,
    WebappVersion,
)
from openhexa.companion.runs import RunStatus
from openhexa.companion.server.tools import (
    DEFAULT_LIST_LIMIT,
    READ_ONLY,
    Access,
    ListLimitArg,
    PipelineArg,
    RunArg,
    WorkspaceArg,
    is_uuid,
    join_notes,
    truncation_note,
)
from openhexa.companion.transport import format_options

# Pipeline & run limits.
DEFAULT_VERSION_LIMIT = 10
DEFAULT_RUN_LIMIT = 20
DEFAULT_MESSAGE_LIMIT = 100
DEFAULT_LOG_LENGTH = 20_000
MAX_SOURCE_LENGTH = 50_000
# Replaces values of secret parameters, which OpenHEXA returns in clear.
SECRET_MASK = "<secret>"
SECRET_TYPE = "secret"
# Webapp limits.
DEFAULT_WEBAPP_FILE_LIMIT = 200
STATIC_TYPE = "STATIC"

PipelineVersionArg = Annotated[
    str | None,
    Field(description="Version label, name or ID, such as 'v3'. Defaults to the latest version."),
]


class PipelineSummary(BaseModel):
    pipeline: str = Field(description="Code identifying the pipeline in other tools.")
    name: str = Field(description="Display name.")
    description: str = Field(description="What the pipeline does.")
    type: str = Field(description="'zipFile' or 'notebook'.")
    schedule: str | None = Field(description="Cron expression of the schedule.")
    latest_version: str | None = Field(description="Label of the latest version.")


class PipelineList(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    pipelines: list[PipelineSummary] = Field(description="Pipelines, by name.")
    total_pipelines: int = Field(description="Number of pipelines matching the filter.")
    note: str | None = Field(description="Explains how to get more results, if truncated.")


class ParameterInfo(BaseModel):
    code: str = Field(description="Key of the parameter when starting a run.")
    name: str = Field(description="Display name.")
    type: str = Field(description="Type, such as 'str', 'int', 'dataset' or 'secret'.")
    required: bool = Field(description="Whether a run needs a value.")
    multiple: bool = Field(description="Whether the parameter takes a list of values.")
    default: Any = Field(description="Default value.")
    choices: list[Any] | None = Field(description="Allowed values.")
    help: str | None = Field(description="Explanation of the parameter.")


class VersionSummary(BaseModel):
    version: str = Field(description="Label of the version, such as 'v3'.")
    version_id: str = Field(description="OpenHEXA ID of the version.")
    description: str | None = Field(description="What changed in this version.")
    created_at: datetime = Field(description="When the version was deployed.")


class VersionDetails(VersionSummary):
    timeout: int | None = Field(description="Seconds after which runs are stopped.")
    parameters: list[ParameterInfo] = Field(description="Parameters of the version.")
    configured_values: dict[str, Any] = Field(description="Values configured in OpenHEXA.")


class PipelineDetails(PipelineSummary):
    workspace: str = Field(description="Slug of the workspace.")
    selected_version: VersionDetails | None = Field(description="The requested version.")
    versions: list[VersionSummary] = Field(description="Versions, newest first.")
    total_versions: int = Field(description="Number of versions of the pipeline.")
    note: str | None = Field(description="Explains how to get more results, if truncated.")


class RunSummary(BaseModel):
    run: str = Field(description="ID identifying the run in other tools.")
    status: str = Field(description="Status of the run.")
    started_at: datetime | None = Field(description="When the run started.")
    duration: int = Field(description="Seconds the run took so far.")
    trigger: str | None = Field(description="'manual', 'scheduled' or 'webhook'.")
    progress: int = Field(description="Progress from 0 to 100.")
    version: str | None = Field(description="Label of the version that ran.")
    version_id: str | None = Field(description="OpenHEXA ID of the version that ran.")
    user: str | None = Field(description="Who started the run.")


class RunList(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    pipeline: str = Field(description="Code of the pipeline.")
    runs: list[RunSummary] = Field(description="Runs, newest first.")
    note: str | None = Field(description="Explains how to get more results, if truncated.")


class RunMessageInfo(BaseModel):
    priority: str = Field(description="'DEBUG', 'INFO', 'WARNING', 'ERROR' or 'CRITICAL'.")
    message: str = Field(description="The message.")
    timestamp: datetime | None = Field(description="When it was logged.")


class RunOutputInfo(BaseModel):
    type: str = Field(description="'file', 'table' or a type given by the pipeline.")
    name: str = Field(description="Path of the file, name of the table, or a given name.")
    size: int | None = Field(description="Size of a file in bytes.")


class PublishedVersion(BaseModel):
    dataset: str = Field(description="Identifies the dataset in other tools.")
    owner_workspace: str = Field(description="Slug of the workspace that owns the dataset.")
    version: str = Field(description="Name of the version.")
    version_id: str = Field(description="OpenHEXA ID of the version.")


class RunInfo(RunSummary):
    workspace: str = Field(description="Slug of the workspace.")
    pipeline: str = Field(description="Code of the pipeline.")
    finished: bool = Field(description="Whether the status will no longer change.")
    parameters: dict[str, Any] = Field(description="Parameter values of the run.")
    messages: list[RunMessageInfo] = Field(description="Messages logged, oldest first.")
    outputs: list[RunOutputInfo] = Field(description="Outputs declared by the run.")
    published_dataset_versions: list[PublishedVersion] = Field(
        description="Dataset versions the run published."
    )
    log_length: int = Field(description="Number of characters of logs.")
    timeout: int | None = Field(description="Seconds the run may last.")
    stopped_by: str | None = Field(description="Who stopped the run.")
    note: str | None = Field(description="Explains how to get more results, if truncated.")


class SourceFileInfo(BaseModel):
    path: str = Field(description="Path of the file, such as 'pipeline.py'.")
    size: int = Field(description="Size in bytes.")
    content: str | None = Field(description="Content of the file, if returned.")


class PipelineSource(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    pipeline: str = Field(description="Code of the pipeline.")
    version: str = Field(description="Label of the version, such as 'v3'.")
    version_id: str = Field(description="OpenHEXA ID of the version.")
    files: list[SourceFileInfo] = Field(description="Files of the version.")
    note: str | None = Field(description="Explains how to read content not returned, if any.")


class RunLogs(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    run: str = Field(description="ID of the run.")
    status: str = Field(description="Status of the run.")
    logs: str = Field(description="The requested part of the logs.")
    offset: int = Field(description="Position of the first returned character.")
    total_length: int = Field(description="Number of characters of the whole logs.")
    note: str | None = Field(description="Explains how to read the parts not returned, if any.")


class WebappSummary(BaseModel):
    webapp: str = Field(description="Slug identifying the webapp in other tools.")
    name: str = Field(description="Display name.")
    type: str = Field(description="'STATIC', 'IFRAME' or 'SUPERSET'.")
    url: str = Field(description="Where the webapp is served.")
    public: bool = Field(description="Whether anyone can open it without signing in.")


class WebappList(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    webapps: list[WebappSummary] = Field(description="Webapps of the workspace.")
    total_webapps: int = Field(description="Number of webapps of the workspace.")
    note: str | None = Field(description="Explains how to get more results, if truncated.")


class WebappFileInfo(BaseModel):
    path: str = Field(description="Path from the root of the site, such as 'assets/app.js'.")
    size: int = Field(description="Size in bytes.")


class WebappVersionInfo(BaseModel):
    version_id: str = Field(description="OpenHEXA ID of the version.")
    message: str = Field(description="Description of the change.")
    created_at: datetime = Field(description="When the version was published.")
    author: str = Field(description="Who published it.")


class WebappDetails(WebappSummary):
    workspace: str = Field(description="Slug of the workspace.")
    description: str = Field(description="What the webapp shows. Empty if undocumented.")
    scopes: list[str] = Field(description="OpenHEXA operations allowed to the webapp.")
    published_version_id: str | None = Field(description="ID of the version served.")
    files: list[WebappFileInfo] = Field(description="Files of the version served.")
    total_files: int = Field(description="Number of files of the version served.")
    versions: list[WebappVersionInfo] = Field(description="Versions, newest first.")
    note: str | None = Field(description="Explains how to get more results, if truncated.")


def register(server: MCPServer, access: Access) -> None:
    # Pipelines & runs.

    @server.tool(
        name="openhexa_list_pipelines",
        title="List OpenHEXA pipelines",
        annotations=READ_ONLY,
    )
    async def list_pipelines(
        workspace: WorkspaceArg,
        last_run_status: Annotated[
            RunStatus | None,
            Field(
                description="Only list pipelines whose latest run has this status, such as "
                "'failed' for the pipelines whose latest run failed."
            ),
        ] = None,
        limit: ListLimitArg = DEFAULT_LIST_LIMIT,
    ) -> PipelineList:
        """List the pipelines of an OpenHEXA workspace, with their description and schedule.

        type is 'zipFile' for pipelines deployed from code and 'notebook' for those
        running a notebook of the workspace. schedule is a cron expression, or null if
        unscheduled. latest_version is the label of the latest version, such as 'v3' or
        'fix [v3]', or null if none was deployed.
        """
        items = await access.run(
            workspace, lambda client: client.pipelines.list(last_run_status=last_run_status)
        )
        return PipelineList(
            workspace=workspace,
            pipelines=[PipelineSummary(**_pipeline_fields(p)) for p in items[:limit]],
            total_pipelines=len(items),
            note=truncation_note(len(items), limit, "pipelines"),
        )

    @server.tool(
        name="openhexa_get_pipeline",
        title="Get an OpenHEXA pipeline",
        annotations=READ_ONLY,
    )
    async def get_pipeline(
        workspace: WorkspaceArg,
        pipeline: PipelineArg,
        version: PipelineVersionArg = None,
        version_limit: Annotated[
            int, Field(ge=1, description="Maximum number of versions to list, newest first.")
        ] = DEFAULT_VERSION_LIMIT,
    ) -> PipelineDetails:
        """Read an OpenHEXA pipeline: a version with its parameters, and its versions.

        selected_version is the requested version, the latest by default, or null if
        none was deployed. It lists the parameters, whose code is the key that
        `hexa pipelines run` takes, and configured_values, the values configured in
        OpenHEXA that runs use when they give none, before the parameter's default.
        timeout is in seconds, null for OpenHEXA's default. Values of secret parameters
        are masked as '<secret>'. A version's code and parameters do not change once
        deployed; versions are listed newest first.
        """

        def read(
            client: Client,
        ) -> tuple[Pipeline, list[PipelineVersion], PipelineVersion | None]:
            found = client.pipelines.get(pipeline)
            versions = client.pipelines.list_versions(pipeline)
            if version is None:
                return found, versions, versions[0] if versions else None
            return found, versions, _find_version(client, pipeline, version, versions)

        found, versions, selected = await access.run(workspace, read)
        selected_details = None
        if selected is not None:
            secrets = _secret_codes(selected)
            selected_details = VersionDetails(
                **_version_fields(selected),
                timeout=selected.timeout,
                parameters=[
                    ParameterInfo(
                        code=p.code,
                        name=p.name,
                        type=p.type,
                        required=p.required,
                        multiple=p.multiple,
                        default=SECRET_MASK if p.code in secrets and p.default else p.default,
                        choices=p.choices,
                        help=p.help,
                    )
                    for p in selected.parameters
                ],
                configured_values=_mask(selected.config, secrets),
            )
        return PipelineDetails(
            **_pipeline_fields(found),
            workspace=workspace,
            selected_version=selected_details,
            versions=[VersionSummary(**_version_fields(v)) for v in versions[:version_limit]],
            total_versions=len(versions),
            note=truncation_note(len(versions), version_limit, "versions", "version_limit"),
        )

    @server.tool(
        name="openhexa_list_pipeline_runs",
        title="List runs of an OpenHEXA pipeline",
        annotations=READ_ONLY,
    )
    async def list_pipeline_runs(
        workspace: WorkspaceArg,
        pipeline: PipelineArg,
        limit: Annotated[
            int, Field(ge=1, description="Maximum number of runs to return, newest first.")
        ] = DEFAULT_RUN_LIMIT,
    ) -> RunList:
        """List the runs of an OpenHEXA pipeline, newest first, with their status.

        Statuses are 'queued', 'running', 'terminating', 'success', 'failed', 'stopped' and
        'skipped'. duration is in seconds, so far for a run in progress;
        progress is reported by the pipeline, from 0 to 100. version and version_id
        identify the version that ran.
        """
        items = await access.run(workspace, lambda client: client.runs.list(pipeline, limit=limit))
        note = None
        if len(items) == limit:
            note = (
                f"Showing the latest {limit} runs; there may be older ones. Call again with "
                "a higher limit to see them."
            )
        return RunList(
            workspace=workspace,
            pipeline=pipeline,
            runs=[RunSummary(**_run_fields(r)) for r in items],
            note=note,
        )

    @server.tool(
        name="openhexa_get_pipeline_run",
        title="Get an OpenHEXA pipeline run",
        annotations=READ_ONLY,
    )
    async def get_pipeline_run(
        workspace: WorkspaceArg,
        run: RunArg,
        message_limit: Annotated[
            int, Field(ge=1, description="Maximum number of messages to return, the latest ones.")
        ] = DEFAULT_MESSAGE_LIMIT,
    ) -> RunInfo:
        """Read an OpenHEXA pipeline run: status, parameters, messages and outputs.

        Statuses are 'queued', 'running', 'terminating', 'success', 'failed', 'stopped' and
        'skipped'. finished is true once the status can no longer change.
        Messages are those the pipeline logged with current_run.log_*, oldest first.
        Outputs are files ('file', by workspace path) and database tables ('table') the
        run declared. Values of secret parameters are masked as '<secret>'. timeout is
        the number of seconds the run may last before OpenHEXA stops it and marks it
        failed; duration is in seconds.

        Includes the version that ran and the dataset versions the run published, with
        dataset identifiers as openhexa_get_dataset takes them. It does not include
        the logs: log_length is their size in characters, and
        openhexa_get_pipeline_run_logs returns them. openhexa_get_pipeline_source
        returns the code that ran when given its version_id.
        """

        def read(client: Client) -> tuple[Run, set[str]]:
            found = client.runs.get(run)
            if found.version_id is None:
                return found, set()
            run_version = client.pipelines.get_version(found.pipeline, version_id=found.version_id)
            return found, _secret_codes(run_version)

        found, secrets = await access.run(workspace, read)
        messages = found.messages[-message_limit:]
        note = None
        if len(found.messages) > message_limit:
            note = (
                f"Showing the last {message_limit} of {len(found.messages)} messages. "
                "Call again with a higher message_limit to see earlier ones."
            )
        return RunInfo(
            **_run_fields(found),
            workspace=workspace,
            pipeline=found.pipeline,
            finished=found.finished,
            parameters=_mask(found.parameters, secrets),
            messages=[
                RunMessageInfo(priority=m.priority, message=m.message, timestamp=m.timestamp)
                for m in messages
            ],
            outputs=[RunOutputInfo(type=o.type, name=o.name, size=o.size) for o in found.outputs],
            published_dataset_versions=[
                PublishedVersion(
                    dataset=d.dataset if d.workspace == workspace else f"{d.workspace}/{d.dataset}",
                    owner_workspace=d.workspace,
                    version=d.version,
                    version_id=d.version_id,
                )
                for d in found.dataset_versions
            ],
            log_length=len(found.logs),
            timeout=found.timeout,
            stopped_by=found.stopped_by,
            note=note,
        )

    @server.tool(
        name="openhexa_get_pipeline_run_logs",
        title="Get the logs of an OpenHEXA pipeline run",
        annotations=READ_ONLY,
    )
    async def get_pipeline_run_logs(
        workspace: WorkspaceArg,
        run: RunArg,
        offset: Annotated[
            int | None,
            Field(
                ge=0,
                description="Position of the first character to return. Defaults to "
                "returning the end of the logs.",
            ),
        ] = None,
        length: Annotated[
            int, Field(ge=1, description="Maximum number of characters to return.")
        ] = DEFAULT_LOG_LENGTH,
    ) -> RunLogs:
        """Read the logs of an OpenHEXA pipeline run: the output of the pipeline process.

        Returns the end of the logs by default, where errors usually are; earlier parts
        are read with an offset. Logs grow while the run is in progress. Tracebacks
        refer to the code of the version that ran, which openhexa_get_pipeline_source
        returns.
        """
        found = await access.run(workspace, lambda client: client.runs.get(run))
        logs = found.logs
        total = len(logs)
        start = max(0, total - length) if offset is None else min(offset, total)
        end = min(start + length, total)
        note_parts = []
        if start > 0:
            note_parts.append(
                f"Characters before {start} are not shown: call again with "
                f"offset={max(0, start - length)} to read the previous part."
            )
        if end < total:
            note_parts.append(f"Characters from {end} are not shown: call again with offset={end}.")
        return RunLogs(
            workspace=workspace,
            run=found.id,
            status=found.status,
            logs=logs[start:end],
            offset=start,
            total_length=total,
            note=" ".join(note_parts) or None,
        )

    @server.tool(
        name="openhexa_get_pipeline_source",
        title="Get the source code of an OpenHEXA pipeline",
        annotations=READ_ONLY,
    )
    async def get_pipeline_source(
        workspace: WorkspaceArg,
        pipeline: PipelineArg,
        version: PipelineVersionArg = None,
        path: Annotated[
            str | None,
            Field(
                description="Path of one file to read. Defaults to every file, with their "
                "content if the source is small enough."
            ),
        ] = None,
    ) -> PipelineSource:
        """Read the source code of an OpenHEXA pipeline version, such as the one a run ran.

        Content is returned as is, so line numbers match those of tracebacks in run logs.
        content is null for files that are not text, and for every file when the
        source is too long to return at once.
        """

        def read(client: Client) -> tuple[PipelineVersion, list[SourceFile]]:
            selected = (
                client.pipelines.get_version(pipeline)
                if version is None
                else _find_version(
                    client, pipeline, version, client.pipelines.list_versions(pipeline)
                )
            )
            return selected, client.pipelines.list_files(selected)

        selected, files = await access.run(workspace, read)
        note = None
        if path is not None:
            paths = [f.path for f in files]
            files = [f for f in files if f.path == path]
            if not files:
                raise ToolError(f"The source has no file '{path}'. Files: {format_options(paths)}")
        length = sum(len(f.text) for f in files if f.text is not None)
        if length > MAX_SOURCE_LENGTH and path is None:
            files = [f.model_copy(update={"text": None}) for f in files]
            note = (
                f"The source has {length} characters of text, too many to return at once. "
                "Call again with path to read a file."
            )
        elif length > MAX_SOURCE_LENGTH:
            files = [
                f.model_copy(update={"text": (f.text or "")[:MAX_SOURCE_LENGTH]}) for f in files
            ]
            note = f"The file is cut after {MAX_SOURCE_LENGTH} of its {length} characters."
        return PipelineSource(
            workspace=workspace,
            pipeline=pipeline,
            version=selected.label,
            version_id=selected.id,
            files=[SourceFileInfo(path=f.path, size=f.size, content=f.text) for f in files],
            note=note,
        )

    # Webapps.

    @server.tool(
        name="openhexa_list_webapps",
        title="List OpenHEXA webapps",
        annotations=READ_ONLY,
    )
    async def list_webapps(
        workspace: WorkspaceArg, limit: ListLimitArg = DEFAULT_LIST_LIMIT
    ) -> WebappList:
        """List the webapps of an OpenHEXA workspace, with their type and URL.

        Types are 'STATIC' for sites published from files, 'IFRAME' for an embedded URL
        and 'SUPERSET' for a dashboard. public is true when anyone can open the webapp
        without signing in.
        """
        items = await access.run(workspace, lambda client: client.webapps.list())
        return WebappList(
            workspace=workspace,
            webapps=[WebappSummary(**_webapp_fields(w)) for w in items[:limit]],
            total_webapps=len(items),
            note=truncation_note(len(items), limit, "webapps"),
        )

    @server.tool(
        name="openhexa_get_webapp",
        title="Get an OpenHEXA webapp",
        annotations=READ_ONLY,
    )
    async def get_webapp(
        workspace: WorkspaceArg,
        webapp: Annotated[
            str,
            Field(
                description="Slug of the webapp, as given by openhexa_list_webapps or "
                "openhexa_search."
            ),
        ],
        file_limit: Annotated[
            int, Field(ge=1, description="Maximum number of files to return.")
        ] = DEFAULT_WEBAPP_FILE_LIMIT,
        version_limit: Annotated[
            int, Field(ge=1, description="Maximum number of versions to return, newest first.")
        ] = DEFAULT_VERSION_LIMIT,
    ) -> WebappDetails:
        """Read an OpenHEXA webapp: its description and, for static webapps, files and versions.

        scopes are the OpenHEXA operations the webapp may perform for the person viewing
        it, such as 'DATASETS_READ'. A static webapp serves the version
        published_version_id, which may be earlier than the latest one; files are that
        version's, with sizes in bytes, and versions are listed newest first. Other
        webapps have no files or versions.
        """

        def read(client: Client) -> tuple[Webapp, list[WebappFile], list[WebappVersion]]:
            found = client.webapps.get(webapp)
            if found.type != STATIC_TYPE:
                return found, [], []
            files = client.webapps.list_files(webapp)
            # One more than needed, to tell whether there are older versions.
            versions = client.webapps.list_versions(webapp, limit=version_limit + 1)
            return found, files, versions

        found, files, versions = await access.run(workspace, read)
        version_note = (
            f"Showing the latest {version_limit} versions; there are older ones. Call "
            "again with a higher version_limit to see them."
            if len(versions) > version_limit
            else None
        )
        return WebappDetails(
            **_webapp_fields(found),
            workspace=workspace,
            description=found.description,
            scopes=found.scopes,
            published_version_id=found.version,
            files=[WebappFileInfo(path=f.path, size=f.size) for f in files[:file_limit]],
            total_files=len(files),
            versions=[
                WebappVersionInfo(
                    version_id=v.id, message=v.message, created_at=v.created_at, author=v.author
                )
                for v in versions[:version_limit]
            ],
            note=join_notes(
                truncation_note(len(files), file_limit, "files", "file_limit"),
                version_note,
            ),
        )


def _find_version(
    client: Client, pipeline: str, version: str, versions: list[PipelineVersion]
) -> PipelineVersion:
    for item in versions:
        if item.label == version:
            return item
    if is_uuid(version):
        return client.pipelines.get_version(pipeline, version_id=version)
    return client.pipelines.get_version(pipeline, version)


def _pipeline_fields(pipeline: Pipeline) -> dict[str, Any]:
    return {
        "pipeline": pipeline.code,
        "name": pipeline.name,
        "description": pipeline.description,
        "type": pipeline.type,
        "schedule": pipeline.schedule,
        "latest_version": pipeline.current_version,
    }


def _version_fields(version: PipelineVersion) -> dict[str, Any]:
    return {
        "version": version.label,
        "version_id": version.id,
        "description": version.description,
        "created_at": version.created_at,
    }


def _secret_codes(version: PipelineVersion) -> set[str]:
    return {p.code for p in version.parameters if p.type == SECRET_TYPE}


def _mask(values: dict[str, Any], secrets: set[str]) -> dict[str, Any]:
    return {
        code: SECRET_MASK if code in secrets and value else value for code, value in values.items()
    }


def _run_fields(run: Run) -> dict[str, Any]:
    return {
        "run": run.id,
        "status": run.status,
        "started_at": run.started_at,
        "duration": run.duration,
        "trigger": run.trigger,
        "progress": run.progress,
        "version": run.version,
        "version_id": run.version_id,
        "user": run.user,
    }


def _webapp_fields(webapp: Webapp) -> dict[str, Any]:
    return {
        "webapp": webapp.slug,
        "name": webapp.name,
        "type": webapp.type,
        "url": webapp.url,
        "public": webapp.public,
    }

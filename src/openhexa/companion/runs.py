"""Runs of the pipelines of a workspace."""

import builtins
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from openhexa.companion.pipelines import (
    Pipelines,
    PipelineVersion,
    find_pipeline,
    version_label,
)
from openhexa.companion.transport import (
    InvalidInputError,
    NotFoundError,
    Transport,
    check_uuid,
    format_options,
)

# Statuses of a run.
RunStatus = Literal["queued", "running", "terminating", "success", "failed", "stopped", "skipped"]
# Statuses after which a run no longer changes.
FINISHED_STATUSES = frozenset({"success", "failed", "stopped", "skipped"})

RUN_FIELDS = """
  id
  status
  executionDate
  duration
  triggerMode
  progress
  config
  timeout
  user { displayName }
  stoppedBy { displayName }
  version { id name versionNumber }
  pipeline { code workspace { slug } }
"""

RUN_DETAILS_FIELDS = """
  logs
  messages { message priority timestamp }
  outputs {
    __typename
    ... on BucketObject { key size }
    ... on DatabaseTable { tableName: name }
    ... on GenericOutput { genericName: name genericType: type uri }
  }
  datasetVersions { id name dataset { slug workspace { slug } } }
"""

LIST_QUERY = f"""
query PipelineRuns($workspace: String!, $code: String!, $page: Int!, $perPage: Int!) {{
  pipelineByCode(workspaceSlug: $workspace, code: $code) {{
    runs(page: $page, perPage: $perPage, orderBy: EXECUTION_DATE_DESC) {{
      totalPages
      items {{ {RUN_FIELDS} }}
    }}
  }}
}}
"""

GET_QUERY = f"""
query PipelineRun($id: UUID!) {{
  pipelineRun(id: $id) {{
    {RUN_FIELDS}
    {RUN_DETAILS_FIELDS}
  }}
}}
"""

# Explanations of the error codes returned when starting or stopping a run.
RUN_ERRORS = {
    "INVALID_CONFIG": "a parameter value does not match the type of its parameter",
    "PERMISSION_DENIED": "the token may not run this pipeline",
    "PIPELINE_ALREADY_COMPLETED": "the run has already finished",
    "PIPELINE_ALREADY_STOPPED": "the run is already stopped or stopping",
    "PIPELINE_NOT_FOUND": "the pipeline or run does not exist",
    "PIPELINE_RUNS_LIMIT_REACHED": "the organization has reached its limit of runs",
    "PIPELINE_VERSION_NOT_FOUND": "the version does not exist",
}


@dataclass(frozen=True)
class RunMessage:
    """A message logged by a pipeline with `current_run.log_*`."""

    priority: str
    message: str
    timestamp: datetime | None


@dataclass(frozen=True)
class RunOutput:
    """Something a run produced and declared as an output."""

    type: str
    name: str
    uri: str | None = None
    size: int | None = None


@dataclass(frozen=True)
class RunDatasetVersion:
    """A dataset version a run published."""

    dataset: str
    workspace: str
    version: str
    version_id: str


@dataclass(frozen=True)
class Run:
    """A run of a pipeline, including logs, messages and outputs when fetched with `get`."""

    id: str
    pipeline: str
    status: str
    started_at: datetime | None
    duration: int
    trigger: str | None
    progress: int
    parameters: dict[str, Any]
    version: str | None
    version_id: str | None
    user: str | None
    timeout: int | None
    stopped_by: str | None
    logs: str = ""
    messages: list[RunMessage] = field(default_factory=list)
    outputs: list[RunOutput] = field(default_factory=list)
    dataset_versions: list[RunDatasetVersion] = field(default_factory=list)

    @property
    def finished(self) -> bool:
        """Whether the run has finished, so its status will no longer change."""
        return self.status in FINISHED_STATUSES


class Runs:
    """Starts, stops and inspects the runs of the pipelines of a workspace."""

    def __init__(self, transport: Transport, workspace: str, pipelines: Pipelines) -> None:
        self._transport = transport
        self._workspace = workspace
        self._pipelines = pipelines

    def list(self, pipeline: str, *, limit: int | None = 20) -> builtins.list[Run]:
        """List the runs of a pipeline, newest first (without logs/messages/outputs).

        Raises:
            NotFoundError: The workspace has no such pipeline.
        """

        def fetch_page(page: int, per_page: int) -> dict[str, Any]:
            data = find_pipeline(
                self._transport,
                self._workspace,
                LIST_QUERY,
                pipeline,
                page=page,
                perPage=per_page,
            )
            return data["runs"]

        return [_run(item) for item in self._transport.paginate(fetch_page, limit)]

    def get(self, run_id: str) -> Run:
        """Get a run with its status, logs, messages, outputs and published dataset versions.

        Raises:
            InvalidInputError: `run_id` is not a UUID.
            NotFoundError: The workspace has no such run.
        """
        check_uuid(run_id, "run ID")
        data = self._transport.query(GET_QUERY, {"id": run_id})["pipelineRun"]
        if data is None or data["pipeline"]["workspace"]["slug"] != self._workspace:
            raise NotFoundError(f"Run '{run_id}' not found in workspace '{self._workspace}'")
        return _run(data)

    def start(
        self,
        version: PipelineVersion,
        parameters: dict[str, Any] | None = None,
        *,
        send_notifications: bool = False,
    ) -> Run:
        """Start a run of a pipeline version.

        Raises:
            InvalidInputError: `parameters` includes codes the version does not declare.
            NotFoundError: The workspace has no such pipeline.
            PermissionDeniedError: The token may not run the pipeline.
            APIError: OpenHEXA refused to start the run.
        """
        parameters = parameters or {}
        declared = {parameter.code for parameter in version.parameters}
        unknown = sorted(parameters.keys() - declared)
        if unknown:
            raise InvalidInputError(
                f"Version '{version.label}' of pipeline '{version.pipeline}' has no parameter "
                f"{format_options(unknown)}. Parameters: {format_options(sorted(declared))}"
            )
        pipeline_id = self._pipelines.get(version.pipeline).id
        result = self._transport.mutate(
            "runPipeline",
            {
                "id": pipeline_id,
                "versionId": version.id,
                "config": parameters,
                "sendMailNotifications": send_notifications,
            },
            f"run {{ {RUN_FIELDS} }}",
            action=f"start a run of pipeline '{version.pipeline}' version '{version.label}' "
            f"in workspace '{self._workspace}'",
            reasons=RUN_ERRORS,
        )
        return _run(result["run"])

    def stop(self, run_id: str) -> Run:
        """Ask OpenHEXA to stop a run and return its updated state.

        Raises:
            InvalidInputError: `run_id` is not a UUID.
            NotFoundError: The workspace has no such run.
            PermissionDeniedError: The token may not stop the run.
            APIError: The run has already finished or is stopping.
        """
        self.get(run_id)
        self._transport.mutate(
            "stopPipeline",
            {"runId": run_id},
            action=f"stop run '{run_id}' in workspace '{self._workspace}'",
            reasons=RUN_ERRORS,
        )
        return self.get(run_id)


def _run(data: dict[str, Any]) -> Run:
    version = data["version"]
    started_at = data["executionDate"]
    return Run(
        id=data["id"],
        pipeline=data["pipeline"]["code"],
        status=data["status"],
        started_at=datetime.fromisoformat(started_at) if started_at else None,
        duration=data["duration"] or 0,
        trigger=data["triggerMode"],
        progress=data["progress"],
        parameters=data["config"] or {},
        version=version_label(version["name"], version["versionNumber"]) if version else None,
        version_id=version["id"] if version else None,
        user=data["user"]["displayName"] if data["user"] else None,
        timeout=data["timeout"],
        stopped_by=data["stoppedBy"]["displayName"] if data["stoppedBy"] else None,
        logs=data.get("logs") or "",
        messages=[_message(item) for item in data.get("messages") or ()],
        outputs=[_output(item) for item in data.get("outputs") or ()],
        dataset_versions=[
            RunDatasetVersion(
                dataset=item["dataset"]["slug"],
                workspace=item["dataset"]["workspace"]["slug"],
                version=item["name"],
                version_id=item["id"],
            )
            for item in data.get("datasetVersions") or ()
        ],
    )


def _message(data: dict[str, Any]) -> RunMessage:
    timestamp = data["timestamp"]
    return RunMessage(
        priority=data["priority"],
        message=data["message"],
        timestamp=datetime.fromisoformat(timestamp) if timestamp else None,
    )


def _output(data: dict[str, Any]) -> RunOutput:
    match data["__typename"]:
        case "BucketObject":
            return RunOutput(type="file", name=data["key"], size=data["size"])
        case "DatabaseTable":
            return RunOutput(type="table", name=data["tableName"])
        case _:
            return RunOutput(
                type=data["genericType"], name=data["genericName"] or "", uri=data["uri"]
            )

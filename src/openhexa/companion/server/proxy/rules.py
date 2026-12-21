"""Declarative GraphQL allowlist mapping root fields to capabilities and ownership checks.

This file is the single audit table for everything the GraphQL proxy permits. Every
query and mutation in `openhexa.companion` must appear in `QUERY_RULES`, `MUTATION_RULES`
or `BLOCKED_LIBRARY_FIELDS` (verified automatically by `tests/test_proxy.py`).
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from graphql import OperationType

from openhexa.companion.server.policy import Capability
from openhexa.companion.server.proxy.inspector import (
    ParsedRequest,
    ProxyRejectedError,
    SelectedField,
)

# Webapp viewer scopes that allow modifying the workspace; gated behind `FULL` (pipeline/delete)
# rather than `WEBAPP_PUBLISH` alone.
_WEBAPP_WRITE_SCOPES = frozenset({"DATASETS_WRITE", "FILES_WRITE", "PIPELINES_RUN"})


@dataclass(frozen=True)
class OwnershipCheck:
    """An upstream workspace-ownership check required before executing a GraphQL field."""

    kind: str
    identifier: str
    owner_workspace: str | None = None


@dataclass(frozen=True)
class PolicyEvaluation:
    """Policy requirements computed for one parsed GraphQL request."""

    required: frozenset[Capability]
    ownership_checks: tuple[OwnershipCheck, ...]
    large_payload: bool


@dataclass(frozen=True)
class FieldRule:
    """Declarative policy rule for one root GraphQL query or mutation field."""

    capability: Capability
    # Dotted argument path matching the session workspace slug (e.g. `input.workspaceSlug`).
    workspace_arg: str | None = None
    # `(resource_kind, arg_path)` checked via `OwnershipVerifier` when no workspace arg exists.
    ownership: tuple[str, str] | None = None
    # Extra field-specific check returning additional required capabilities and ownership checks.
    check: Callable[[SelectedField, str], tuple[set[Capability], list[OwnershipCheck]]] | None = (
        None
    )
    # Whether this mutation carries inline base64/file bundles and shares the upload semaphore.
    large_payload: bool = False


def evaluate_request(parsed: ParsedRequest, session_workspace: str) -> PolicyEvaluation:
    """Evaluate every root field in `parsed` against the declarative allowlist.

    Raises:
        ProxyRejectedError: An operation/field is not allowlisted or targets another workspace.
    """
    table = QUERY_RULES if parsed.operation == OperationType.QUERY else MUTATION_RULES
    required: set[Capability] = set()
    checks: list[OwnershipCheck] = []
    large_payload = False

    for field in parsed.fields:
        rule = table.get(field.name)
        if rule is None:
            op = parsed.operation.value
            raise ProxyRejectedError(f"GraphQL {op} '{field.name}' is not allowed by the proxy")
        required.add(rule.capability)
        large_payload = large_payload or rule.large_payload
        if rule.workspace_arg is not None:
            _require_workspace_match(field, rule.workspace_arg, session_workspace)
        if rule.ownership is not None:
            kind, arg_path = rule.ownership
            identifier = _require_string_arg(field, arg_path)
            checks.append(OwnershipCheck(kind=kind, identifier=identifier))
        if rule.check is not None:
            extra_caps, extra_checks = rule.check(field, session_workspace)
            required.update(extra_caps)
            checks.extend(extra_checks)

    return PolicyEvaluation(
        required=frozenset(required),
        ownership_checks=tuple(checks),
        large_payload=large_payload,
    )


def _check_dataset_link(
    field: SelectedField, session_workspace: str
) -> tuple[set[Capability], list[OwnershipCheck]]:
    owner = _require_string_arg(field, "workspaceSlug")
    slug = _require_string_arg(field, "datasetSlug")
    if owner == session_workspace:
        return set(), []
    return set(), [OwnershipCheck(kind="shared_dataset", identifier=slug, owner_workspace=owner)]


def _check_update_workspace(
    field: SelectedField, _session_workspace: str
) -> tuple[set[Capability], list[OwnershipCheck]]:
    raw_input = field.arguments.get("input")
    if isinstance(raw_input, dict) and (set(raw_input) - {"slug", "name", "description"}):
        return {Capability.PIPELINE_DEPLOY}, []
    return set(), []


def _check_update_dataset(
    field: SelectedField, _session_workspace: str
) -> tuple[set[Capability], list[OwnershipCheck]]:
    raw_input = field.arguments.get("input")
    if isinstance(raw_input, dict) and any(
        raw_input.get(key) is not None
        for key in ("visibility", "publicSlug", "sharedWithOrganization")
    ):
        return {Capability.PUBLIC_PUBLISH}, []
    return set(), []


def _check_object_upload(
    field: SelectedField, _session_workspace: str
) -> tuple[set[Capability], list[OwnershipCheck]]:
    key = _require_string_arg(field, "input.objectKey")
    normalized = key.lstrip("/")
    if normalized == "public" or normalized.startswith("public/"):
        return {Capability.PUBLIC_PUBLISH}, []
    return set(), []


def _check_webapp_write(
    field: SelectedField, _session_workspace: str
) -> tuple[set[Capability], list[OwnershipCheck]]:
    raw_input = field.arguments.get("input")
    if not isinstance(raw_input, dict):
        return set(), []
    # Guard against accidentally bundling a live CLI session token into a published webapp.
    files = raw_input.get("files") or (raw_input.get("source") or {}).get("static") or []
    if isinstance(files, list):
        for item in files:
            content = item.get("content") if isinstance(item, dict) else None
            if isinstance(content, str) and "hcs_" in content:
                raise ProxyRejectedError(
                    "Refused to publish webapp: a file appears to contain a CLI session token "
                    "('hcs_'). Remove the token before publishing."
                )
    extra: set[Capability] = set()
    if raw_input.get("isPublic"):
        extra.add(Capability.PUBLIC_PUBLISH)
    scopes = raw_input.get("allowedOperations") or []
    if isinstance(scopes, list) and _WEBAPP_WRITE_SCOPES.intersection(scopes):
        extra.add(Capability.PUBLIC_PUBLISH)
    return extra, []


def _require_workspace_match(field: SelectedField, path: str, expected: str) -> None:
    actual = _require_string_arg(field, path)
    if actual != expected:
        raise ProxyRejectedError(
            f"This session is pinned to workspace '{expected}' and cannot access '{actual}'"
        )


def _require_string_arg(field: SelectedField, path: str) -> str:
    value = _nested_arg(field.arguments, path)
    if not isinstance(value, str) or not value:
        raise ProxyRejectedError(
            f"Field '{field.name}' must provide a non-empty string for '{path}'",
            code="BAD_REQUEST",
            status=400,
        )
    return value


def _nested_arg(arguments: dict[str, Any], path: str) -> Any:
    current: Any = arguments
    for key in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


# Library root fields intentionally blocked by the proxy (connections carry external secrets).
BLOCKED_LIBRARY_FIELDS: frozenset[str] = frozenset({"connectionBySlug"})

# Allowlisted root Query fields.
QUERY_RULES: dict[str, FieldRule] = {
    "me": FieldRule(Capability.READ),
    "workspace": FieldRule(Capability.READ, workspace_arg="slug"),
    "datasetLinkBySlug": FieldRule(Capability.READ, check=_check_dataset_link),
    "pipelines": FieldRule(Capability.READ, workspace_arg="workspaceSlug"),
    "pipelineByCode": FieldRule(Capability.READ, workspace_arg="workspaceSlug"),
    "pipelineVersion": FieldRule(Capability.READ, ownership=("pipeline_version", "id")),
    "pipelineRun": FieldRule(Capability.READ, ownership=("pipeline_run", "id")),
    "savedQueryBySlug": FieldRule(Capability.READ, ownership=("saved_query_slug", "slug")),
    "webapps": FieldRule(Capability.READ, workspace_arg="workspaceSlug"),
    "webapp": FieldRule(Capability.READ, workspace_arg="workspaceSlug"),
}

# Allowlisted root Mutation fields.
MUTATION_RULES: dict[str, FieldRule] = {
    # Read-only mutation
    "prepareObjectDownload": FieldRule(Capability.READ, workspace_arg="input.workspaceSlug"),
    # Documentation & metadata writes
    "updateWorkspace": FieldRule(
        Capability.DOCS_WRITE, workspace_arg="input.slug", check=_check_update_workspace
    ),
    "updateDataset": FieldRule(
        Capability.DOCS_WRITE,
        ownership=("dataset", "input.datasetId"),
        check=_check_update_dataset,
    ),
    "updateDatasetVersion": FieldRule(
        Capability.DOCS_WRITE, ownership=("dataset_version", "input.versionId")
    ),
    "setMetadataAttribute": FieldRule(
        Capability.DOCS_WRITE, ownership=("metadata_target", "input.targetId")
    ),
    "deleteMetadataAttribute": FieldRule(
        Capability.DOCS_WRITE, ownership=("metadata_target", "input.targetId")
    ),
    "createSavedQuery": FieldRule(Capability.DOCS_WRITE, workspace_arg="input.workspaceSlug"),
    "updateSavedQuery": FieldRule(Capability.DOCS_WRITE, ownership=("saved_query", "input.id")),
    # Additive data & file publishing
    "createDataset": FieldRule(Capability.DATA_PUBLISH, workspace_arg="input.workspaceSlug"),
    "createDatasetVersion": FieldRule(
        Capability.DATA_PUBLISH, ownership=("dataset", "input.datasetId")
    ),
    "generateDatasetUploadUrl": FieldRule(
        Capability.DATA_PUBLISH, ownership=("dataset_version", "input.versionId")
    ),
    "createDatasetVersionFile": FieldRule(
        Capability.DATA_PUBLISH, ownership=("dataset_version", "input.versionId")
    ),
    "prepareObjectUpload": FieldRule(
        Capability.DATA_PUBLISH,
        workspace_arg="input.workspaceSlug",
        check=_check_object_upload,
    ),
    # Webapp publishing
    "createWebapp": FieldRule(
        Capability.WEBAPP_PUBLISH,
        workspace_arg="input.workspaceSlug",
        check=_check_webapp_write,
        large_payload=True,
    ),
    "updateWebapp": FieldRule(
        Capability.WEBAPP_PUBLISH,
        ownership=("webapp", "input.id"),
        check=_check_webapp_write,
        large_payload=True,
    ),
    # Pipeline execution
    "runPipeline": FieldRule(Capability.PIPELINE_RUN, ownership=("pipeline", "input.id")),
    "stopPipeline": FieldRule(Capability.PIPELINE_RUN, ownership=("pipeline_run", "input.runId")),
    # Pipeline deployment & configuration
    "createPipeline": FieldRule(
        Capability.PIPELINE_DEPLOY, workspace_arg="input.workspaceSlug", large_payload=True
    ),
    "uploadPipeline": FieldRule(
        Capability.PIPELINE_DEPLOY, workspace_arg="input.workspaceSlug", large_payload=True
    ),
    "updatePipeline": FieldRule(Capability.PIPELINE_DEPLOY, ownership=("pipeline", "input.id")),
    "updatePipelineVersion": FieldRule(
        Capability.PIPELINE_DEPLOY, ownership=("pipeline_version", "input.id")
    ),
    # Deletes
    "deleteDataset": FieldRule(Capability.DELETE, ownership=("dataset", "input.id")),
    "deleteDatasetVersion": FieldRule(
        Capability.DELETE, ownership=("dataset_version", "input.versionId")
    ),
    "deleteBucketObject": FieldRule(Capability.DELETE, workspace_arg="input.workspaceSlug"),
    "deleteSavedQuery": FieldRule(Capability.DELETE, ownership=("saved_query", "input.id")),
    "deleteWebapp": FieldRule(Capability.DELETE, ownership=("webapp", "input.id")),
    "deletePipeline": FieldRule(Capability.DELETE, ownership=("pipeline", "input.id")),
    "deletePipelineVersion": FieldRule(
        Capability.DELETE, ownership=("pipeline_version", "input.id")
    ),
}

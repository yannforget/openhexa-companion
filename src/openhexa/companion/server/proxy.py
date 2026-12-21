"""Guardrailed GraphQL proxy for short-lived, workspace-pinned `hexa` CLI sessions.

hexa CLI (hcs_* token)
    │  POST /graphql/
    ▼
GraphQLProxy
    ├── authenticate session token & cap level at current workspace preset
    ├── parse GraphQL AST & enforce structural invariants (no secrets / graph escape)
    ├── check operation against QUERY_RULES / MUTATION_RULES + ownership checks
    └── forward to OpenHEXA with encrypted workspace token, then scrub `config` fields
"""

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import anyio
import anyio.to_thread
import httpx2
from graphql import (
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLError,
    InlineFragmentNode,
    OperationDefinitionNode,
    OperationType,
    SelectionSetNode,
    parse,
    value_from_ast_untyped,
)
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from openhexa.companion.server.config import Config, Level
from openhexa.companion.server.proxy_ownership import OwnershipCheck, OwnershipVerifier
from openhexa.companion.server.store import CliSessionAuth, Store

logger = logging.getLogger(__name__)

MAX_PROXY_BODY_BYTES = 25 * 1024 * 1024
MAX_LARGE_UPLOADS = 2
UPSTREAM_TIMEOUT = 120.0

# Fields never reachable through the proxy: graph-escape edges to other workspaces, and
# secret-bearing fields (DB passwords, webhook trigger tokens). Connection secret values are
# scrubbed per field in `_scrub_node` rather than blocking connection metadata completely.
FORBIDDEN_FIELDS = frozenset(
    {
        "organization",
        "organizationMembership",
        "links",
        "members",
        "invitations",
        "assistantConversations",
        "credentials",
        "readOnlyCredentials",
        "webhookUrl",
    }
)

# Fields allowed so `hexa` queries keep working, but always wiped to `None` in proxied
# responses; aliasing them is rejected so key-name wiping cannot be bypassed.
SCRUBBED_FIELDS = frozenset({"config", "configuration"})

# Webapp viewer scopes that allow modifying the workspace; gated behind `Level.FULL`.
_WEBAPP_WRITE_SCOPES = frozenset({"DATASETS_WRITE", "FILES_WRITE", "PIPELINES_RUN"})


class ProxyRejectedError(Exception):
    """A GraphQL request rejected by the proxy, with an HTTP status and GraphQL error code."""

    def __init__(self, message: str, *, code: str = "FORBIDDEN", status: int = 403) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


class UpstreamError(Exception):
    """OpenHEXA could not be reached or returned an unreadable response."""


@dataclass(frozen=True)
class SelectedField:
    """One root field in a GraphQL operation, with its resolved arguments."""

    name: str
    alias: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class FieldRule:
    """Declarative policy rule for one root GraphQL query or mutation field."""

    level: Level
    # Dotted argument path that must match the session workspace slug (e.g. `input.workspaceSlug`).
    workspace_arg: str | None = None
    # `(resource_kind, arg_path)` verified via `OwnershipVerifier` when no workspace arg exists.
    ownership: tuple[str, str] | None = None
    # Whether this mutation carries inline base64/file bundles and shares the upload semaphore.
    large_payload: bool = False


# Single audit table for every GraphQL query and mutation the proxy allows. Verified against
# every library operation by `tests/test_proxy.py`. Field-specific checks (such as public
# exposure or shared-dataset lookup) are dispatched by field name in `_evaluate_rules`.
QUERY_RULES: dict[str, FieldRule] = {
    "me": FieldRule(Level.READ_ONLY),
    "workspace": FieldRule(Level.READ_ONLY, workspace_arg="slug"),
    "connectionBySlug": FieldRule(Level.READ_ONLY, workspace_arg="workspaceSlug"),
    "dataset": FieldRule(Level.READ_ONLY, ownership=("dataset_readable", "id")),
    "datasetVersion": FieldRule(Level.READ_ONLY, ownership=("dataset_version_readable", "id")),
    "datasetLinkBySlug": FieldRule(Level.READ_ONLY),
    "pipelines": FieldRule(Level.READ_ONLY, workspace_arg="workspaceSlug"),
    "pipelineByCode": FieldRule(Level.READ_ONLY, workspace_arg="workspaceSlug"),
    "pipelineVersion": FieldRule(Level.READ_ONLY, ownership=("pipeline_version", "id")),
    "pipelineRun": FieldRule(Level.READ_ONLY, ownership=("pipeline_run", "id")),
    "savedQueryBySlug": FieldRule(Level.READ_ONLY, ownership=("saved_query_slug", "slug")),
    "webapps": FieldRule(Level.READ_ONLY, workspace_arg="workspaceSlug"),
    "webapp": FieldRule(Level.READ_ONLY, workspace_arg="workspaceSlug"),
}

MUTATION_RULES: dict[str, FieldRule] = {
    # Read-only mutations
    "prepareObjectDownload": FieldRule(Level.READ_ONLY, workspace_arg="input.workspaceSlug"),
    "prepareVersionFileDownload": FieldRule(
        Level.READ_ONLY, ownership=("dataset_file_readable", "input.fileId")
    ),
    # Builder: documentation, saved queries, datasets, private files & private webapps
    "updateWorkspace": FieldRule(Level.BUILDER, workspace_arg="input.slug"),
    "updateDataset": FieldRule(Level.BUILDER, ownership=("dataset", "input.datasetId")),
    "setMetadataAttribute": FieldRule(
        Level.BUILDER, ownership=("metadata_target", "input.targetId")
    ),
    "deleteMetadataAttribute": FieldRule(
        Level.BUILDER, ownership=("metadata_target", "input.targetId")
    ),
    "createSavedQuery": FieldRule(Level.BUILDER, workspace_arg="input.workspaceSlug"),
    "createDataset": FieldRule(Level.BUILDER, workspace_arg="input.workspaceSlug"),
    "createDatasetVersion": FieldRule(Level.BUILDER, ownership=("dataset", "input.datasetId")),
    "generateDatasetUploadUrl": FieldRule(
        Level.BUILDER, ownership=("dataset_version", "input.versionId")
    ),
    "createDatasetVersionFile": FieldRule(
        Level.BUILDER, ownership=("dataset_version", "input.versionId")
    ),
    "prepareObjectUpload": FieldRule(Level.BUILDER, workspace_arg="input.workspaceSlug"),
    "createWebapp": FieldRule(
        Level.BUILDER, workspace_arg="input.workspaceSlug", large_payload=True
    ),
    "updateWebapp": FieldRule(Level.BUILDER, ownership=("webapp", "input.id"), large_payload=True),
    # Full: pipeline runs/deploys, deletes and public exposure
    "runPipeline": FieldRule(Level.FULL, ownership=("pipeline", "input.id")),
    "stopPipeline": FieldRule(Level.FULL, ownership=("pipeline_run", "input.runId")),
    "createPipeline": FieldRule(
        Level.FULL, workspace_arg="input.workspaceSlug", large_payload=True
    ),
    "uploadPipeline": FieldRule(
        Level.FULL, workspace_arg="input.workspaceSlug", large_payload=True
    ),
    "updatePipeline": FieldRule(Level.FULL, ownership=("pipeline", "input.id")),
    "updatePipelineVersion": FieldRule(Level.FULL, ownership=("pipeline_version", "input.id")),
    "deleteDataset": FieldRule(Level.FULL, ownership=("dataset", "input.id")),
    "deleteDatasetVersion": FieldRule(Level.FULL, ownership=("dataset_version", "input.versionId")),
    "deleteBucketObject": FieldRule(Level.FULL, workspace_arg="input.workspaceSlug"),
    "deleteWebapp": FieldRule(Level.FULL, ownership=("webapp", "input.id")),
    "deletePipeline": FieldRule(Level.FULL, ownership=("pipeline", "input.id")),
    "deletePipelineVersion": FieldRule(Level.FULL, ownership=("pipeline_version", "input.id")),
}


class GraphQLProxy:
    """Serves `POST /graphql/` with session auth, AST allowlisting and ownership checks."""

    def __init__(
        self,
        config: Config,
        store: Store,
        http_transport: httpx2.BaseTransport | None,
        *,
        max_body_bytes: int = MAX_PROXY_BODY_BYTES,
        max_large_uploads: int = MAX_LARGE_UPLOADS,
    ) -> None:
        self._config = config
        self._store = store
        self._http_transport = http_transport
        self._graphql_url = f"{config.openhexa_url}/graphql/"
        self._ownership = OwnershipVerifier(self._upstream_query)
        self._max_body_bytes = max_body_bytes
        self._upload_semaphore = anyio.Semaphore(max_large_uploads)

    def routes(self) -> list[Route]:
        return [
            Route("/graphql/", self.handle, methods=["POST"]),
            Route("/graphql", self.handle, methods=["POST"]),
        ]

    async def handle(self, request: Request) -> Response:
        """Authenticate, inspect, verify ownership, forward and scrub one GraphQL request."""
        auth = await self._authenticate(request)
        if auth is None:
            return _graphql_error(
                "Invalid, expired or revoked CLI session token. Mint a new session via MCP.",
                code="UNAUTHENTICATED",
                status=401,
            )

        try:
            raw = await self._read_bounded_body(request)
        except _BodyTooLargeError:
            return JSONResponse(
                {"error": "REQUEST_TOO_LARGE"},
                status_code=413,
                headers={"Cache-Control": "no-store"},
            )

        try:
            payload = json.loads(raw)
        except ValueError:
            return _graphql_error(
                "Request body must be a JSON object", code="BAD_REQUEST", status=400
            )
        if not isinstance(payload, dict):
            return _graphql_error(
                "Request body must be a JSON object", code="BAD_REQUEST", status=400
            )

        try:
            fields, large_payload = await self._authorize(auth, payload)
        except ProxyRejectedError as err:
            logger.info(
                "proxy deny session=%s workspace=%s code=%s reason=%s",
                auth.session_id,
                auth.workspace,
                err.code,
                err.message,
            )
            return _graphql_error(err.message, code=err.code, status=err.status)
        except UpstreamError as err:
            return _graphql_error(str(err), code="UPSTREAM_ERROR", status=502)

        logger.info(
            "proxy allow session=%s workspace=%s fields=%s",
            auth.session_id,
            auth.workspace,
            ",".join(fields),
        )
        try:
            if large_payload:
                async with self._upload_semaphore:
                    status, result = await self._forward(auth, payload)
            else:
                status, result = await self._forward(auth, payload)
        except UpstreamError as err:
            return _graphql_error(str(err), code="UPSTREAM_ERROR", status=502)

        if isinstance(result, bytes):
            return Response(
                result,
                status_code=status,
                media_type="application/json",
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(
            _scrub_response(result), status_code=status, headers={"Cache-Control": "no-store"}
        )

    async def _authorize(
        self, auth: CliSessionAuth, payload: dict[str, Any]
    ) -> tuple[list[str], bool]:
        operation, fields = parse_request(payload)
        required_level, checks, large_payload = _evaluate_rules(operation, fields, auth.workspace)
        if auth.level < required_level:
            raise ProxyRejectedError(
                f"CLI session for workspace '{auth.workspace}' has level '{auth.level.value}' "
                f"and needs '{required_level.value}'. Request a write session via MCP or raise "
                f"the workspace preset at {self._config.public_url}/account"
            )
        for check in checks:
            if not await self._ownership.verify(auth, check):
                raise ProxyRejectedError(
                    f"Resource '{check.identifier}' ({check.kind}) does not belong to workspace "
                    f"'{auth.workspace}' or does not exist"
                )
        return [f.name for f in fields], large_payload

    async def _authenticate(self, request: Request) -> CliSessionAuth | None:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        return await anyio.to_thread.run_sync(self._store.authenticate_cli_session, token.strip())

    async def _read_bounded_body(self, request: Request) -> bytes:
        length_header = request.headers.get("content-length")
        if length_header and length_header.isdigit() and int(length_header) > self._max_body_bytes:
            raise _BodyTooLargeError
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > self._max_body_bytes:
                raise _BodyTooLargeError
            chunks.append(chunk)
        return b"".join(chunks)

    async def _forward(
        self, auth: CliSessionAuth, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any] | bytes]:
        transport: httpx2.AsyncBaseTransport | None = None
        if isinstance(self._http_transport, httpx2.AsyncBaseTransport):
            transport = self._http_transport
        elif self._http_transport is not None:
            transport = _SyncTransportAdapter(self._http_transport)
        try:
            async with httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {auth.openhexa_token}"},
                timeout=UPSTREAM_TIMEOUT,
                transport=transport,
            ) as client:
                response = await client.post(self._graphql_url, json=payload)
        except httpx2.TransportError as err:
            raise UpstreamError(f"Could not reach OpenHEXA: {err}") from err

        if response.status_code == 401:
            await self._sync_token_rejected(auth, True)
            return 401, response.content
        try:
            body = response.json()
        except ValueError:
            return response.status_code, response.content

        errors = body.get("errors") or []
        unauthenticated = any(
            (err.get("extensions") or {}).get("code") == "UNAUTHENTICATED"
            for err in errors
            if isinstance(err, dict)
        )
        if unauthenticated:
            await self._sync_token_rejected(auth, True)
        elif response.status_code == 200 and auth.token_rejected:
            await self._sync_token_rejected(auth, False)
        return response.status_code, body

    async def _upstream_query(
        self, auth: CliSessionAuth, query: str, variables: dict[str, Any]
    ) -> dict[str, Any]:
        status, body = await self._forward(auth, {"query": query, "variables": variables})
        if isinstance(body, bytes):
            try:
                body = json.loads(body)
            except ValueError as err:
                raise UpstreamError(f"OpenHEXA returned HTTP {status} during lookup") from err
        if status != 200 or body.get("errors") or not isinstance(body.get("data"), dict):
            raise UpstreamError(f"OpenHEXA returned HTTP {status} during ownership lookup")
        return body["data"]

    async def _sync_token_rejected(self, auth: CliSessionAuth, rejected: bool) -> None:
        if auth.token_rejected == rejected:
            return
        await anyio.to_thread.run_sync(
            self._store.set_token_rejected, auth.grant_id, auth.workspace, rejected
        )


def parse_request(body: Mapping[str, Any]) -> tuple[OperationType, list[SelectedField]]:
    """Parse a GraphQL JSON payload and enforce structural safety invariants.

    Raises:
        ProxyRejectedError: The request is malformed or violates a structural invariant.
    """
    query = body.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ProxyRejectedError(
            "GraphQL request must include a non-empty query", code="BAD_REQUEST", status=400
        )
    raw_vars = body.get("variables")
    if raw_vars is None:
        variables: dict[str, Any] = {}
    elif isinstance(raw_vars, dict):
        variables = raw_vars
    else:
        raise ProxyRejectedError(
            "GraphQL variables must be a JSON object", code="BAD_REQUEST", status=400
        )
    try:
        document = parse(query)
    except GraphQLError as err:
        raise ProxyRejectedError(
            f"Invalid GraphQL query: {err.message}", code="BAD_REQUEST", status=400
        ) from None

    operation = _select_operation(document.definitions, body.get("operationName"))
    if operation.operation not in {OperationType.QUERY, OperationType.MUTATION}:
        raise ProxyRejectedError("GraphQL subscriptions are not supported by the proxy")

    fragments = {
        defn.name.value: defn
        for defn in document.definitions
        if isinstance(defn, FragmentDefinitionNode)
    }
    fields: list[SelectedField] = []
    for selection in operation.selection_set.selections:
        if not isinstance(selection, FieldNode):
            raise ProxyRejectedError("Fragments at the root of an operation are not allowed")
        name = selection.name.value
        if name.startswith("__"):
            raise ProxyRejectedError(f"GraphQL introspection field '{name}' is not allowed")
        _check_nested_selections(
            selection.selection_set,
            fragments,
            seen=frozenset(),
            slug_only=False,
            in_connection=name == "connectionBySlug",
        )
        args = {
            arg.name.value: value_from_ast_untyped(arg.value, variables)
            for arg in selection.arguments
        }
        fields.append(
            SelectedField(
                name=name,
                alias=selection.alias.value if selection.alias else name,
                arguments=args,
            )
        )
    return operation.operation, fields


def _select_operation(
    definitions: tuple[Any, ...], operation_name: object
) -> OperationDefinitionNode:
    operations = [d for d in definitions if isinstance(d, OperationDefinitionNode)]
    if not operations:
        raise ProxyRejectedError(
            "GraphQL document contains no operation", code="BAD_REQUEST", status=400
        )
    if len(operations) == 1:
        op = operations[0]
        if operation_name and (op.name is None or op.name.value != operation_name):
            raise ProxyRejectedError(
                f"Unknown operation '{operation_name}'", code="BAD_REQUEST", status=400
            )
        return op
    if not isinstance(operation_name, str) or not operation_name:
        raise ProxyRejectedError(
            "GraphQL document has several operations; specify operationName",
            code="BAD_REQUEST",
            status=400,
        )
    for op in operations:
        if op.name is not None and op.name.value == operation_name:
            return op
    raise ProxyRejectedError(
        f"Unknown operation '{operation_name}'", code="BAD_REQUEST", status=400
    )


def _check_nested_selections(
    selection_set: SelectionSetNode | None,
    fragments: dict[str, FragmentDefinitionNode],
    *,
    seen: frozenset[str],
    slug_only: bool,
    in_connection: bool = False,
) -> None:
    if selection_set is None:
        return
    for selection in selection_set.selections:
        if isinstance(selection, FieldNode):
            name = selection.name.value
            if name.startswith("__") and name != "__typename":
                raise ProxyRejectedError(f"GraphQL introspection field '{name}' is not allowed")
            if slug_only and name not in {"slug", "__typename"}:
                raise ProxyRejectedError(
                    f"Nested workspace selection may only read 'slug', not '{name}'"
                )
            if name in FORBIDDEN_FIELDS:
                raise ProxyRejectedError(f"GraphQL field '{name}' is not allowed by the proxy")
            if name in SCRUBBED_FIELDS and selection.alias is not None:
                raise ProxyRejectedError(f"Aliasing field '{name}' is not allowed by the proxy")
            if in_connection and name == "fields":
                if selection.alias is not None:
                    raise ProxyRejectedError(
                        "Aliasing connection 'fields' is not allowed by the proxy"
                    )
                _check_connection_fields(selection.selection_set, fragments, seen=seen)
            _check_nested_selections(
                selection.selection_set,
                fragments,
                seen=seen,
                slug_only=slug_only or name == "workspace",
                in_connection=in_connection or name == "connections",
            )
        elif isinstance(selection, InlineFragmentNode):
            _check_nested_selections(
                selection.selection_set,
                fragments,
                seen=seen,
                slug_only=slug_only,
                in_connection=in_connection,
            )
        elif isinstance(selection, FragmentSpreadNode):
            frag_name = selection.name.value
            if frag_name in seen:
                raise ProxyRejectedError(
                    f"Cyclic fragment '{frag_name}'", code="BAD_REQUEST", status=400
                )
            fragment = fragments.get(frag_name)
            if fragment is None:
                raise ProxyRejectedError(
                    f"Unknown fragment '{frag_name}'", code="BAD_REQUEST", status=400
                )
            _check_nested_selections(
                fragment.selection_set,
                fragments,
                seen=seen | {frag_name},
                slug_only=slug_only,
                in_connection=in_connection,
            )


def _check_connection_fields(
    selection_set: SelectionSetNode | None,
    fragments: dict[str, FragmentDefinitionNode],
    *,
    seen: frozenset[str],
) -> None:
    """Ensure connection `fields` never bypass secret scrubbing via aliases or missing `secret`."""
    selected: set[str] = set()

    def collect(nodes: SelectionSetNode | None, visited: frozenset[str]) -> None:
        if nodes is None:
            return
        for node in nodes.selections:
            if isinstance(node, FieldNode):
                name = node.name.value
                if name in {"secret", "value"} and node.alias is not None:
                    raise ProxyRejectedError(
                        f"Aliasing connection field '{name}' is not allowed by the proxy"
                    )
                selected.add(name)
            elif isinstance(node, InlineFragmentNode):
                collect(node.selection_set, visited)
            elif isinstance(node, FragmentSpreadNode):
                frag_name = node.name.value
                if frag_name in visited:
                    raise ProxyRejectedError(
                        f"Cyclic fragment '{frag_name}'", code="BAD_REQUEST", status=400
                    )
                fragment = fragments.get(frag_name)
                if fragment is None:
                    raise ProxyRejectedError(
                        f"Unknown fragment '{frag_name}'", code="BAD_REQUEST", status=400
                    )
                collect(fragment.selection_set, visited | {frag_name})

    collect(selection_set, seen)
    if "value" in selected and "secret" not in selected:
        raise ProxyRejectedError(
            "Connection field 'value' requires selecting 'secret' alongside it"
        )


def _evaluate_rules(
    operation: OperationType, fields: list[SelectedField], session_workspace: str
) -> tuple[Level, list[OwnershipCheck], bool]:
    table = QUERY_RULES if operation == OperationType.QUERY else MUTATION_RULES
    required = Level.READ_ONLY
    checks: list[OwnershipCheck] = []
    large_payload = False
    for field in fields:
        rule = table.get(field.name)
        if rule is None:
            raise ProxyRejectedError(
                f"GraphQL {operation.value} '{field.name}' is not allowed by the proxy"
            )
        required = max(required, rule.level)
        large_payload = large_payload or rule.large_payload
        if rule.workspace_arg is not None:
            actual = _require_string_arg(field, rule.workspace_arg)
            if actual != session_workspace:
                raise ProxyRejectedError(
                    f"This session is pinned to workspace '{session_workspace}' and cannot "
                    f"access '{actual}'"
                )
        if rule.ownership is not None:
            kind, arg_path = rule.ownership
            checks.append(
                OwnershipCheck(kind=kind, identifier=_require_string_arg(field, arg_path))
            )
        extra_check = _FIELD_CHECKS.get(field.name)
        if extra_check is not None:
            extra_level, extra_checks = extra_check(field, session_workspace)
            required = max(required, extra_level)
            checks.extend(extra_checks)
    return required, checks, large_payload


class _BodyTooLargeError(Exception):
    """Raised internally when a proxy request body exceeds `MAX_PROXY_BODY_BYTES`."""


def _check_dataset_link(
    field: SelectedField, session_workspace: str
) -> tuple[Level, list[OwnershipCheck]]:
    owner = _require_string_arg(field, "workspaceSlug")
    slug = _require_string_arg(field, "datasetSlug")
    if owner == session_workspace:
        return Level.READ_ONLY, []
    return Level.READ_ONLY, [
        OwnershipCheck(kind="shared_dataset", identifier=slug, owner_workspace=owner)
    ]


def _check_update_workspace(
    field: SelectedField, _session_workspace: str
) -> tuple[Level, list[OwnershipCheck]]:
    raw_input = field.arguments.get("input")
    if isinstance(raw_input, dict) and (set(raw_input) - {"slug", "name", "description"}):
        return Level.FULL, []
    return Level.BUILDER, []


def _check_update_dataset(
    field: SelectedField, _session_workspace: str
) -> tuple[Level, list[OwnershipCheck]]:
    raw_input = field.arguments.get("input")
    if isinstance(raw_input, dict) and any(
        raw_input.get(key) is not None
        for key in ("visibility", "publicSlug", "sharedWithOrganization")
    ):
        return Level.FULL, []
    return Level.BUILDER, []


def _check_object_upload(
    field: SelectedField, _session_workspace: str
) -> tuple[Level, list[OwnershipCheck]]:
    key = _require_string_arg(field, "input.objectKey").lstrip("/")
    if key == "public" or key.startswith("public/"):
        return Level.FULL, []
    return Level.BUILDER, []


def _check_webapp_write(
    field: SelectedField, _session_workspace: str
) -> tuple[Level, list[OwnershipCheck]]:
    raw_input = field.arguments.get("input")
    if not isinstance(raw_input, dict):
        return Level.BUILDER, []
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
    scopes = raw_input.get("allowedOperations") or []
    if raw_input.get("isPublic") or (
        isinstance(scopes, list) and _WEBAPP_WRITE_SCOPES.intersection(scopes)
    ):
        return Level.FULL, []
    return Level.BUILDER, []


_FIELD_CHECKS: dict[str, Callable[[SelectedField, str], tuple[Level, list[OwnershipCheck]]]] = {
    "datasetLinkBySlug": _check_dataset_link,
    "updateWorkspace": _check_update_workspace,
    "updateDataset": _check_update_dataset,
    "prepareObjectUpload": _check_object_upload,
    "createWebapp": _check_webapp_write,
    "updateWebapp": _check_webapp_write,
}


def _require_string_arg(field: SelectedField, path: str) -> str:
    current: Any = field.arguments
    for key in path.split("."):
        if not isinstance(current, dict):
            current = None
            break
        current = current.get(key)
    if not isinstance(current, str) or not current:
        raise ProxyRejectedError(
            f"Field '{field.name}' must provide a non-empty string for '{path}'",
            code="BAD_REQUEST",
            status=400,
        )
    return current


def _scrub_response(body: dict[str, Any]) -> dict[str, Any]:
    data = body.get("data")
    if isinstance(data, dict):
        _scrub_node(data)
    return body


def _scrub_node(node: Any) -> None:
    if isinstance(node, list):
        for item in node:
            _scrub_node(item)
    elif isinstance(node, dict):
        for key, value in list(node.items()):
            if key in SCRUBBED_FIELDS:
                node[key] = None
            elif key == "fields" and isinstance(value, list):
                for item in value:
                    if (
                        isinstance(item, dict)
                        and "value" in item
                        and item.get("secret") is not False
                    ):
                        item["value"] = None
                    _scrub_node(item)
            else:
                _scrub_node(value)


def _graphql_error(message: str, *, code: str, status: int) -> JSONResponse:
    return JSONResponse(
        {"errors": [{"message": message, "extensions": {"code": code}}]},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


class _SyncTransportAdapter(httpx2.AsyncBaseTransport):
    """Lets tests pass one sync `httpx2.BaseTransport` to both library clients and the proxy."""

    def __init__(self, transport: httpx2.BaseTransport) -> None:
        self._transport = transport

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        return await anyio.to_thread.run_sync(self._transport.handle_request, request)

"""Workspace-ownership verification for ID-based GraphQL calls and response scrubbing."""

import time
from typing import Any

from openhexa.companion.server.proxy.inspector import SCRUBBED_FIELDS, ProxyRejectedError
from openhexa.companion.server.proxy.rules import OwnershipCheck
from openhexa.companion.server.proxy.upstream import UpstreamClient
from openhexa.companion.server.store import CliSessionAuth

# Seconds a verified `(workspace, kind, identifier)` ownership check stays cached.
OWNERSHIP_CACHE_TTL = 60.0
# Maximum cached ownership entries to keep memory bounded on small VMs.
OWNERSHIP_CACHE_MAX = 2048


class OwnershipVerifier:
    """Checks that ID/slug-addressed OpenHEXA objects belong to the session's workspace."""

    def __init__(self, upstream: UpstreamClient) -> None:
        self._upstream = upstream
        self._cache: dict[tuple[str, str, str], float] = {}

    async def verify(self, auth: CliSessionAuth, check: OwnershipCheck) -> None:
        """Confirm `check` belongs to `auth.workspace`, or raise `ProxyRejectedError`."""
        cache_key = (
            auth.workspace,
            check.kind,
            f"{check.owner_workspace or ''}:{check.identifier}",
        )
        now = time.monotonic()
        if self._cache.get(cache_key, 0.0) > now:
            return
        allowed = await self._lookup(auth, check)
        if not allowed:
            raise ProxyRejectedError(
                f"Resource '{check.identifier}' ({check.kind}) does not belong to workspace "
                f"'{auth.workspace}' or does not exist"
            )
        if len(self._cache) >= OWNERSHIP_CACHE_MAX:
            self._cache = {k: exp for k, exp in self._cache.items() if exp > now}
            if len(self._cache) >= OWNERSHIP_CACHE_MAX:
                self._cache.clear()
        self._cache[cache_key] = now + OWNERSHIP_CACHE_TTL

    async def _lookup(self, auth: CliSessionAuth, check: OwnershipCheck) -> bool:
        match check.kind:
            case "dataset":
                data = await self._upstream.query(auth, _DATASET_OWNER, {"id": check.identifier})
                return _slug(data, "dataset", "workspace", "slug") == auth.workspace
            case "dataset_version":
                data = await self._upstream.query(
                    auth, _DATASET_VERSION_OWNER, {"id": check.identifier}
                )
                return (
                    _slug(data, "datasetVersion", "dataset", "workspace", "slug") == auth.workspace
                )
            case "pipeline":
                data = await self._upstream.query(auth, _PIPELINE_OWNER, {"id": check.identifier})
                return _slug(data, "pipeline", "workspace", "slug") == auth.workspace
            case "pipeline_version":
                data = await self._upstream.query(
                    auth, _PIPELINE_VERSION_OWNER, {"id": check.identifier}
                )
                return (
                    _slug(data, "pipelineVersion", "pipeline", "workspace", "slug")
                    == auth.workspace
                )
            case "pipeline_run":
                data = await self._upstream.query(
                    auth, _PIPELINE_RUN_OWNER, {"id": check.identifier}
                )
                return _slug(data, "pipelineRun", "pipeline", "workspace", "slug") == auth.workspace
            case "saved_query":
                data = await self._upstream.query(
                    auth,
                    _SAVED_QUERY_OWNER,
                    {"id": check.identifier, "workspace": auth.workspace},
                )
                return _slug(data, "savedQuery", "workspace", "slug") == auth.workspace
            case "saved_query_slug":
                data = await self._upstream.query(
                    auth, _SAVED_QUERY_SLUG_OWNER, {"slug": check.identifier}
                )
                return _slug(data, "savedQueryBySlug", "workspace", "slug") == auth.workspace
            case "webapp":
                return await self._webapp_in_workspace(auth, check.identifier)
            case "metadata_target":
                return await self._metadata_target_in_workspace(auth, check.identifier)
            case "shared_dataset":
                return await self._dataset_shared_with_workspace(
                    auth, check.owner_workspace or "", check.identifier
                )
            case _:
                return False

    async def _webapp_in_workspace(self, auth: CliSessionAuth, webapp_id: str) -> bool:
        page = 1
        while True:
            data = await self._upstream.query(
                auth, _WEBAPPS_PAGE, {"workspace": auth.workspace, "page": page}
            )
            page_data = data.get("webapps") or {}
            items = page_data.get("items") or []
            if any(item.get("id") == webapp_id for item in items if isinstance(item, dict)):
                return True
            if page >= int(page_data.get("totalPages") or 1):
                return False
            page += 1

    async def _metadata_target_in_workspace(self, auth: CliSessionAuth, target_id: str) -> bool:
        data = await self._upstream.query(
            auth, _WORKSPACE_DATASET_TARGETS, {"workspace": auth.workspace}
        )
        items = _nested(data, "workspace", "datasets", "items") or []
        return any(
            isinstance(item, dict)
            and isinstance(ds := item.get("dataset"), dict)
            and ds.get("targetId") == target_id
            and _slug(ds, "workspace", "slug") == auth.workspace
            for item in items
        )

    async def _dataset_shared_with_workspace(
        self, auth: CliSessionAuth, owner: str, slug: str
    ) -> bool:
        data = await self._upstream.query(
            auth, _SHARED_DATASET_CHECK, {"workspace": auth.workspace, "slug": slug}
        )
        items = _nested(data, "workspace", "datasets", "items") or []
        return any(
            isinstance(item, dict)
            and isinstance(ds := item.get("dataset"), dict)
            and ds.get("slug") == slug
            and _slug(ds, "workspace", "slug") == owner
            for item in items
        )


def scrub_response(body: dict[str, Any]) -> dict[str, Any]:
    """Always wipe `SCRUBBED_FIELDS` (`config`, `configuration`) from proxied GraphQL data.

    `inspector.py` rejects aliases on `SCRUBBED_FIELDS`, so matching by key name is exact.
    """
    data = body.get("data")
    if isinstance(data, dict):
        _scrub_node(data)
    return body


def _scrub_node(node: Any) -> None:
    if isinstance(node, list):
        for item in node:
            _scrub_node(item)
        return
    if not isinstance(node, dict):
        return
    for key, value in list(node.items()):
        if key in SCRUBBED_FIELDS:
            node[key] = None
        else:
            _scrub_node(value)


def _nested(data: Any, *keys: str) -> Any:
    current = data
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _slug(data: Any, *keys: str) -> str | None:
    value = _nested(data, *keys)
    return value if isinstance(value, str) else None


_DATASET_OWNER = "query ProxyDatasetOwner($id: ID!) { dataset(id: $id) { workspace { slug } } }"
_DATASET_VERSION_OWNER = (
    "query ProxyVersionOwner($id: ID!) "
    "{ datasetVersion(id: $id) { dataset { workspace { slug } } } }"
)
_PIPELINE_OWNER = (
    "query ProxyPipelineOwner($id: UUID!) { pipeline(id: $id) { workspace { slug } } }"
)
_PIPELINE_VERSION_OWNER = (
    "query ProxyPipelineVersionOwner($id: UUID!) "
    "{ pipelineVersion(id: $id) { pipeline { workspace { slug } } } }"
)
_PIPELINE_RUN_OWNER = (
    "query ProxyRunOwner($id: UUID!) { pipelineRun(id: $id) { pipeline { workspace { slug } } } }"
)
_SAVED_QUERY_OWNER = (
    "query ProxySavedQueryOwner($id: ID!, $workspace: String!) "
    "{ savedQuery(id: $id, workspaceSlug: $workspace) { workspace { slug } } }"
)
_SAVED_QUERY_SLUG_OWNER = (
    "query ProxySavedQuerySlugOwner($slug: String!) "
    "{ savedQueryBySlug(slug: $slug) { workspace { slug } } }"
)
_WEBAPPS_PAGE = (
    "query ProxyWebapps($workspace: String!, $page: Int!) "
    "{ webapps(workspaceSlug: $workspace, page: $page, perPage: 100) { totalPages items { id } } }"
)
_WORKSPACE_DATASET_TARGETS = (
    "query ProxyTargets($workspace: String!) "
    "{ workspace(slug: $workspace) { datasets(perPage: 10000) "
    "{ items { dataset { targetId workspace { slug } } } } } }"
)
_SHARED_DATASET_CHECK = (
    "query ProxySharedDataset($workspace: String!, $slug: String!) "
    "{ workspace(slug: $workspace) { datasets(query: $slug, perPage: 10000) "
    "{ items { dataset { slug workspace { slug } } } } } }"
)

"""Temporary workspace-ownership checks for ID-addressed GraphQL operations.

Exists only because OpenHEXA workspace tokens currently authenticate as the full user
across workspaces. Once HEXA-1775 lands strict workspace-token scoping in `openhexa-app`,
this entire module can be deleted.
"""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from openhexa.companion.server.store import CliSessionAuth

# Seconds a verified `(workspace, kind, identifier)` ownership check stays cached.
OWNERSHIP_CACHE_TTL = 60.0
# Maximum cached ownership entries to keep memory bounded on small VMs.
OWNERSHIP_CACHE_MAX = 2048

UpstreamQuery = Callable[[CliSessionAuth, str, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class OwnershipCheck:
    """An upstream workspace-ownership check required before executing a GraphQL field."""

    kind: str
    identifier: str
    owner_workspace: str | None = None


class OwnershipVerifier:
    """Checks that ID/slug-addressed OpenHEXA objects belong to the session's workspace."""

    def __init__(self, query: UpstreamQuery) -> None:
        self._query = query
        self._cache: dict[tuple[str, str, str], float] = {}

    async def verify(self, auth: CliSessionAuth, check: OwnershipCheck) -> bool:
        """Return `True` if `check` belongs to `auth.workspace`, caching positive lookups."""
        cache_key = (
            auth.workspace,
            check.kind,
            f"{check.owner_workspace or ''}:{check.identifier}",
        )
        now = time.monotonic()
        if self._cache.get(cache_key, 0.0) > now:
            return True
        if not await self._lookup(auth, check):
            return False
        if len(self._cache) >= OWNERSHIP_CACHE_MAX:
            self._cache = {k: exp for k, exp in self._cache.items() if exp > now}
            if len(self._cache) >= OWNERSHIP_CACHE_MAX:
                self._cache.clear()
        self._cache[cache_key] = now + OWNERSHIP_CACHE_TTL
        return True

    async def _lookup(self, auth: CliSessionAuth, check: OwnershipCheck) -> bool:
        match check.kind:
            case "dataset":
                data = await self._query(auth, _DATASET_OWNER, {"id": check.identifier})
                return _slug(data, "dataset", "workspace", "slug") == auth.workspace
            case "dataset_version":
                data = await self._query(auth, _DATASET_VERSION_OWNER, {"id": check.identifier})
                return (
                    _slug(data, "datasetVersion", "dataset", "workspace", "slug") == auth.workspace
                )
            case "pipeline":
                data = await self._query(auth, _PIPELINE_OWNER, {"id": check.identifier})
                return _slug(data, "pipeline", "workspace", "slug") == auth.workspace
            case "pipeline_version":
                data = await self._query(auth, _PIPELINE_VERSION_OWNER, {"id": check.identifier})
                return (
                    _slug(data, "pipelineVersion", "pipeline", "workspace", "slug")
                    == auth.workspace
                )
            case "pipeline_run":
                data = await self._query(auth, _PIPELINE_RUN_OWNER, {"id": check.identifier})
                return _slug(data, "pipelineRun", "pipeline", "workspace", "slug") == auth.workspace
            case "saved_query":
                data = await self._query(
                    auth, _SAVED_QUERY_OWNER, {"id": check.identifier, "workspace": auth.workspace}
                )
                return _slug(data, "savedQuery", "workspace", "slug") == auth.workspace
            case "saved_query_slug":
                data = await self._query(auth, _SAVED_QUERY_SLUG_OWNER, {"slug": check.identifier})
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
            data = await self._query(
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
        data = await self._query(auth, _WORKSPACE_DATASET_TARGETS, {"workspace": auth.workspace})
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
        data = await self._query(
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

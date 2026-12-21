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
        single = _SINGLE_LOOKUPS.get(check.kind)
        if single is not None:
            query, var_name, slug_path = single
            data = await self._query(auth, query, {var_name: check.identifier})
            return _slug(data, *slug_path) == auth.workspace
        match check.kind:
            case "webapp":
                return await self._webapp_in_workspace(auth, check.identifier)
            case "metadata_target":
                return await self._metadata_target_in_workspace(auth, check.identifier)
            case "shared_dataset":
                return await self._dataset_shared_with_workspace(
                    auth, check.owner_workspace or "", check.identifier
                )
            case "dataset_readable":
                data = await self._query(auth, _DATASET_READABLE, {"id": check.identifier})
                return await self._dataset_readable(
                    auth,
                    _slug(data, "dataset", "workspace", "slug"),
                    _slug(data, "dataset", "slug"),
                )
            case "dataset_version_readable":
                data = await self._query(auth, _DATASET_VERSION_READABLE, {"id": check.identifier})
                return await self._dataset_readable(
                    auth,
                    _slug(data, "datasetVersion", "dataset", "workspace", "slug"),
                    _slug(data, "datasetVersion", "dataset", "slug"),
                )
            case "dataset_file_readable":
                return await self._dataset_file_readable(auth, check.identifier)
            case _:
                raise ValueError(f"Unknown ownership check kind: {check.kind}")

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

    async def _dataset_readable(
        self, auth: CliSessionAuth, owner: str | None, slug: str | None
    ) -> bool:
        if not owner:
            return False
        if owner == auth.workspace:
            return True
        if not slug:
            return False
        return await self._dataset_shared_with_workspace(auth, owner, slug)

    async def _dataset_file_readable(self, auth: CliSessionAuth, file_id: str) -> bool:
        # `DatasetVersionFile` has no `datasetVersion` edge in GraphQL, but its server-computed
        # `uri` has the form `<dataset_id>/<version_id>/<relative_path>`. Verify both the file ID
        # under that version and that its dataset is owned by or shared with `auth.workspace`.
        data = await self._query(auth, _DATASET_FILE_URI, {"id": file_id})
        uri = _slug(data, "datasetVersionFile", "uri")
        if not uri:
            return False
        parts = uri.split("/", 2)
        if len(parts) != 3 or not parts[1] or not parts[2]:
            return False
        _dataset_id, version_id, name = parts
        ver = await self._query(auth, _DATASET_FILE_OWNER, {"id": version_id, "name": name})
        if _slug(ver, "datasetVersion", "fileByName", "id") != file_id:
            return False
        return await self._dataset_readable(
            auth,
            _slug(ver, "datasetVersion", "dataset", "workspace", "slug"),
            _slug(ver, "datasetVersion", "dataset", "slug"),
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


# Single-query ownership lookups: `(query, variable_name, slug_path_in_data)`.
_SINGLE_LOOKUPS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "dataset": (
        "query ProxyDatasetOwner($id: ID!) { dataset(id: $id) { workspace { slug } } }",
        "id",
        ("dataset", "workspace", "slug"),
    ),
    "dataset_version": (
        (
            "query ProxyVersionOwner($id: ID!) "
            "{ datasetVersion(id: $id) { dataset { workspace { slug } } } }"
        ),
        "id",
        ("datasetVersion", "dataset", "workspace", "slug"),
    ),
    "pipeline": (
        "query ProxyPipelineOwner($id: UUID!) { pipeline(id: $id) { workspace { slug } } }",
        "id",
        ("pipeline", "workspace", "slug"),
    ),
    "pipeline_version": (
        (
            "query ProxyPipelineVersionOwner($id: UUID!) "
            "{ pipelineVersion(id: $id) { pipeline { workspace { slug } } } }"
        ),
        "id",
        ("pipelineVersion", "pipeline", "workspace", "slug"),
    ),
    "pipeline_run": (
        "query ProxyRunOwner($id: UUID!) { pipelineRun(id: $id) { pipeline { workspace { slug } } } }",
        "id",
        ("pipelineRun", "pipeline", "workspace", "slug"),
    ),
    "saved_query_slug": (
        (
            "query ProxySavedQuerySlugOwner($slug: String!) "
            "{ savedQueryBySlug(slug: $slug) { workspace { slug } } }"
        ),
        "slug",
        ("savedQueryBySlug", "workspace", "slug"),
    ),
}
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
_DATASET_READABLE = (
    "query ProxyDatasetReadable($id: ID!) { dataset(id: $id) { slug workspace { slug } } }"
)
_DATASET_VERSION_READABLE = (
    "query ProxyVersionReadable($id: ID!) "
    "{ datasetVersion(id: $id) { dataset { slug workspace { slug } } } }"
)
_DATASET_FILE_URI = "query ProxyFileUri($id: ID!) { datasetVersionFile(id: $id) { uri } }"
_DATASET_FILE_OWNER = (
    "query ProxyFileVersionOwner($id: ID!, $name: String!) "
    "{ datasetVersion(id: $id) { dataset { slug workspace { slug } } "
    "fileByName(name: $name) { id } } }"
)

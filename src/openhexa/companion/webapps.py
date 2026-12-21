"""Webapps of a workspace: listing, reading, and publishing static sites."""

import base64
import builtins
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import AliasPath, Field, model_validator

from openhexa.companion.transport import (
    ApiModel,
    InvalidInputError,
    NotFoundError,
    Transport,
    format_options,
    walk_files,
)

WEBAPP_FIELDS = """
  id
  slug
  name
  description
  type
  url
  isPublic
  allowedOperations
  source { __typename ... on GitSource { publishedVersion } }
"""

LIST_QUERY = f"""
query Webapps($workspace: String!, $page: Int!, $perPage: Int!) {{
  webapps(workspaceSlug: $workspace, page: $page, perPage: $perPage) {{
    totalPages
    items {{ {WEBAPP_FIELDS} }}
  }}
}}
"""

GET_QUERY = f"""
query Webapp($workspace: String!, $slug: String!) {{
  webapp(workspaceSlug: $workspace, slug: $slug) {{ {WEBAPP_FIELDS} }}
}}
"""

FILES_QUERY = """
query WebappFiles($workspace: String!, $slug: String!, $ref: String, $content: Boolean!) {
  webapp(workspaceSlug: $workspace, slug: $slug) {
    files(ref: $ref, includeBinaryContent: $content) {
      path
      type
      size
      encoding
      content @include(if: $content)
    }
  }
}
"""

VERSIONS_QUERY = """
query WebappVersions($workspace: String!, $slug: String!, $page: Int!, $perPage: Int!) {
  webapp(workspaceSlug: $workspace, slug: $slug) {
    versions(page: $page, perPage: $perPage) {
      items { id message date authorName }
    }
  }
}
"""

# Explanations of the error codes returned by webapp mutations.
WEBAPP_ERRORS = {
    "ALREADY_EXISTS": "a webapp with this name already exists in the workspace",
    "PERMISSION_DENIED": "the token may not manage webapps in this workspace; only "
    "workspace editors and admins can",
    "SAVE_FAILED": "OpenHEXA could not store the files",
    "TYPE_MISMATCH": "only static webapps hold files",
    "VERSION_NOT_FOUND": "the version does not exist",
    "WEBAPPS_NOT_CONFIGURED": "webapps are not enabled on this OpenHEXA instance",
    "WEBAPP_NOT_FOUND": "the webapp does not exist",
    "REQUEST_TOO_LARGE": "the files are larger than this OpenHEXA instance accepts; load "
    "large data from a dataset instead",
}
# Versions requested per page: OpenHEXA reads them from Forgejo, which silently caps
# larger pages (at 50 by default), so a short page reliably means the last one.
VERSIONS_PAGE_SIZE = 20
# Directories never part of a static site, even if not hidden.
EXCLUDED_DIRECTORIES = frozenset({"node_modules", "__pycache__"})


class Webapp(ApiModel):
    """A webapp of the workspace."""

    slug: str
    name: str
    description: str = ""
    type: str
    url: str
    public: bool = Field(validation_alias="isPublic")
    scopes: list[str] = Field(default_factory=list, validation_alias="allowedOperations")
    version: str | None = Field(
        default=None, validation_alias=AliasPath("source", "publishedVersion")
    )
    id: str


class WebappFile(ApiModel):
    """A file of a static webapp."""

    path: str
    size: int = 0
    content: bytes | None = None

    @model_validator(mode="before")
    @classmethod
    def _decode_content(cls, data: Any) -> Any:
        if not isinstance(data, dict) or "encoding" not in data:
            return data
        raw = data.get("content")
        if isinstance(raw, str):
            decoded = base64.b64decode(raw) if data["encoding"] == "BASE64" else raw.encode("utf-8")
            return {**data, "content": decoded}
        return data


class WebappVersion(ApiModel):
    """A published version of a static webapp: one change to its files."""

    id: str
    message: str
    created_at: datetime = Field(validation_alias="date")
    author: str = Field(validation_alias="authorName")


class Publication(ApiModel):
    """The result of publishing a static webapp."""

    webapp: Webapp
    uploaded: list[str]
    deleted: list[str]


class Webapps:
    """Reads, creates, publishes and deletes the webapps of a workspace."""

    def __init__(self, transport: Transport, workspace: str) -> None:
        self._transport = transport
        self._workspace = workspace

    def list(self, *, limit: int | None = None) -> builtins.list[Webapp]:
        """List the webapps of the workspace."""

        def fetch_page(page: int, per_page: int) -> dict[str, Any]:
            variables = {"workspace": self._workspace, "page": page, "perPage": per_page}
            return self._transport.query(LIST_QUERY, variables)["webapps"]

        return [Webapp.model_validate(item) for item in self._transport.paginate(fetch_page, limit)]

    def get(self, slug: str) -> Webapp:
        """Get the webapp `slug`.

        Raises:
            NotFoundError: The workspace has no webapp `slug`.
        """
        return Webapp.model_validate(self._find(GET_QUERY, slug))

    def list_files(
        self, slug: str, *, version: str | None = None, content: bool = False
    ) -> builtins.list[WebappFile]:
        """List the files of a static webapp (optionally with bytes).

        Raises:
            NotFoundError: The workspace has no webapp `slug`.
        """
        # Resolve publishedVersion so readers see the live site rather than an unpublished commit.
        return self._files(slug, version or self.get(slug).version, content=content)

    def list_versions(self, slug: str, *, limit: int | None = 20) -> builtins.list[WebappVersion]:
        """List the versions of a static webapp, newest first.

        Raises:
            NotFoundError: The workspace has no webapp `slug`.
        """
        items: list[dict[str, Any]] = []
        page = 1
        while limit is None or len(items) < limit:
            data = self._find(VERSIONS_QUERY, slug, page=page, perPage=VERSIONS_PAGE_SIZE)
            batch = data["versions"]["items"] if data["versions"] else []
            items.extend(batch)
            if len(batch) < VERSIONS_PAGE_SIZE:
                break
            page += 1
        return [WebappVersion.model_validate(item) for item in items[:limit]]

    def create(
        self,
        name: str,
        source: Path,
        *,
        description: str | None = None,
        public: bool = False,
        scopes: builtins.list[str] | None = None,
    ) -> Publication:
        """Create a static webapp from the files in `source`.

        Raises:
            InvalidInputError: `source` has no `index.html`.
            NotFoundError: The workspace does not exist or the token cannot access it.
            PermissionDeniedError: The token may not create webapps.
            APIError: OpenHEXA rejected the webapp.
        """
        files = package_site(source)
        result = self._transport.mutate(
            "createWebapp",
            {
                "workspaceSlug": self._workspace,
                "name": name,
                # OpenHEXA fails, reporting ALREADY_EXISTS, on a null description.
                "description": description or "",
                "isPublic": public,
                "allowedOperations": scopes or [],
                "source": {"static": files},
            },
            f"webapp {{ {WEBAPP_FIELDS} }}",
            action=f"create webapp '{name}' in workspace '{self._workspace}'",
            reasons=WEBAPP_ERRORS,
        )
        return Publication(
            webapp=Webapp.model_validate(result["webapp"]),
            uploaded=[file["path"] for file in files],
            deleted=[],
        )

    def publish(self, slug: str, source: Path, *, message: str | None = None) -> Publication:
        """Publish the files in `source` as the new content of a static webapp.

        Raises:
            InvalidInputError: `source` has no `index.html`.
            NotFoundError: The workspace has no webapp `slug`.
            PermissionDeniedError: The token may not update the webapp.
            APIError: OpenHEXA rejected the files.
        """
        files = package_site(source)
        webapp = self.get(slug)
        sent = {file["path"] for file in files}
        # Diff against ref=None (latest git commit) so deletions match what updateWebapp commits on.
        latest = self._files(slug, None, content=False)
        deleted = sorted(file.path for file in latest if file.path not in sent)
        result = self._transport.mutate(
            "updateWebapp",
            {
                "id": webapp.id,
                "files": files,
                "filesToDelete": deleted,
                "commitMessage": message,
            },
            f"webapp {{ {WEBAPP_FIELDS} }}",
            action=f"publish webapp '{slug}' in workspace '{self._workspace}'",
            reasons=WEBAPP_ERRORS,
        )
        return Publication(
            webapp=Webapp.model_validate(result["webapp"]),
            uploaded=[file["path"] for file in files],
            deleted=deleted,
        )

    def delete(self, slug: str) -> None:
        """Delete a webapp.

        Raises:
            NotFoundError: The workspace has no webapp `slug`.
            PermissionDeniedError: The token may not delete the webapp.
        """
        webapp_id = self.get(slug).id
        self._transport.mutate(
            "deleteWebapp",
            {"id": webapp_id},
            action=f"delete webapp '{slug}' in workspace '{self._workspace}'",
            reasons=WEBAPP_ERRORS,
        )

    def _files(self, slug: str, ref: str | None, *, content: bool) -> builtins.list[WebappFile]:
        data = self._find(FILES_QUERY, slug, ref=ref, content=content)["files"] or []
        return [WebappFile.model_validate(item) for item in data if item["type"] == "file"]

    def _find(self, query: str, slug: str, **variables: Any) -> dict[str, Any]:
        data = self._transport.query(
            query, {"workspace": self._workspace, "slug": slug, **variables}
        )["webapp"]
        if data is None:
            slugs = (webapp.slug for webapp in self.list())
            raise NotFoundError(
                f"Webapp '{slug}' not found in workspace '{self._workspace}'. "
                f"Webapps: {format_options(slugs)}"
            )
        return data


def package_site(source: Path) -> list[dict[str, str]]:
    """Read the files of the site in `source` for a publication request.

    Raises:
        InvalidInputError: `source` has no `index.html`.
    """
    if not (source / "index.html").is_file():
        raise InvalidInputError(f"No index.html at the root of {source}")
    files = []
    for path in walk_files(source, exclude=EXCLUDED_DIRECTORIES):
        relative = path.relative_to(source).as_posix()
        raw = path.read_bytes()
        try:
            item = {"path": relative, "content": raw.decode("utf-8"), "encoding": "TEXT"}
        except UnicodeDecodeError:
            item = {
                "path": relative,
                "content": base64.b64encode(raw).decode("ascii"),
                "encoding": "BASE64",
            }
        files.append(item)
    return files

"""Read-only MCP tools for workspaces, search and size-capped workspace files."""

from datetime import datetime
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from openhexa.companion import (
    Catalog,
    Client,
    ItemType,
    SearchResult,
    Workspace,
    WorkspaceFile,
    search,
)
from openhexa.companion.server.tools import (
    READ_ONLY,
    Access,
    WorkspaceArg,
    join_notes,
    truncation_note,
)

# Search hits returned when no limit is given, and the hard upper bound.
DEFAULT_SEARCH_LIMIT = 20
MAX_SEARCH_LIMIT = 100
# Workspace files returned when no limit is given.
DEFAULT_FILE_LIMIT = 200
# Maximum bytes read from a single workspace text file.
MAX_FILE_BYTES = 50_000


class WorkspaceSummary(BaseModel):
    workspace: str = Field(description="Slug identifying the workspace in other tools.")
    name: str = Field(description="Display name of the workspace.")
    token_rejected: bool = Field(description="OpenHEXA rejected the stored token on its last use.")
    level: str = Field(
        description="Permission preset configured on the account page: 'read_only', 'builder' "
        "or 'full'. Direct MCP tools are always read-only; this governs CLI write sessions."
    )


class WorkspaceList(BaseModel):
    workspaces: list[WorkspaceSummary] = Field(description="Workspaces this MCP server can access.")


class WorkspaceDetails(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    name: str = Field(description="Display name of the workspace.")
    homepage: str = Field(description="The workspace homepage in Markdown.")
    docker_image: str | None = Field(description="Image running pipelines and notebooks.")


class Hit(BaseModel):
    type: ItemType = Field(description="'dataset', 'pipeline', 'webapp', 'query' or 'table'.")
    reference: str = Field(description="Identifies the item in the tool for its type.")
    name: str = Field(description="Display name.")
    owner_workspace: str | None = Field(description="Owner of a shared dataset.")
    extract: str | None = Field(description="Matching part of the description.")
    updated_at: datetime | None = Field(description="When the item last changed.")


class SearchResults(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    hits: list[Hit] = Field(description="Matching items, best first.")
    matches: dict[ItemType, int] = Field(description="Matching items by type, all hits included.")
    searched: int = Field(description="Number of items searched.")
    note: str | None = Field(description="Types not searched, or hits cut off.")


class WorkspaceFileEntry(BaseModel):
    path: str = Field(description="Path from the root of workspace files (ends with '/' if dir).")
    type: str = Field(description="'file' or 'directory'.")
    size: int = Field(description="Size in bytes; 0 for directories.")
    updated_at: datetime | None = Field(description="When the file was last written, if known.")


class WorkspaceFileList(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    directory: str = Field(description="Listed directory path, empty for the root.")
    files: list[WorkspaceFileEntry] = Field(description="Files and directories inside `directory`.")
    total_files: int = Field(description="Number of entries in `directory`.")
    note: str | None = Field(description="Explains how to get more results, if truncated.")


class WorkspaceFileContent(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    path: str = Field(description="Path of the file in the workspace files.")
    size: int = Field(description="Full size of the file in bytes.")
    content: str = Field(description="UTF-8 text content of the file (possibly truncated).")
    truncated: bool = Field(description="Whether the file was cut after max_bytes.")
    note: str | None = Field(description="Explains how to read the rest if truncated.")


def register(server: MCPServer, access: Access) -> None:
    @server.tool(
        name="openhexa_list_workspaces",
        title="List OpenHEXA workspaces",
        annotations=READ_ONLY,
    )
    async def list_workspaces() -> WorkspaceList:
        """List the OpenHEXA workspaces this MCP server can access, by slug and name.

        The user chooses these workspaces when connecting, and changes them on the
        MCP server's account page. token_rejected is true when OpenHEXA rejected the
        workspace's stored token on its last use: tools for that workspace fail until the
        user replaces the token on the account page.
        """
        return WorkspaceList(
            workspaces=[
                WorkspaceSummary(
                    workspace=ws.slug,
                    name=ws.name,
                    token_rejected=ws.token_rejected,
                    level=ws.level.value,
                )
                for ws in await access.workspaces()
            ]
        )

    @server.tool(
        name="openhexa_get_workspace",
        title="Get an OpenHEXA workspace",
        annotations=READ_ONLY,
    )
    async def get_workspace(workspace: WorkspaceArg) -> WorkspaceDetails:
        """Read an OpenHEXA workspace: its name, Docker image and homepage.

        The homepage is Markdown written by workspace members, often describing the
        workspace's purpose, data sources and conventions; it is empty if they wrote
        none. Text files referenced in the homepage (such as docs/index.md) can be read
        with openhexa_read_file, or with `hexa files` in a shell sandbox. docker_image
        is null when pipelines and notebooks use the default image.
        """
        info: Workspace = await access.run(workspace, lambda client: client.get_workspace())
        return WorkspaceDetails(
            workspace=info.slug,
            name=info.name,
            homepage=info.description,
            docker_image=info.docker_image,
        )

    @server.tool(
        name="openhexa_search",
        title="Search an OpenHEXA workspace",
        annotations=READ_ONLY,
    )
    async def search_workspace(
        workspace: WorkspaceArg,
        query: Annotated[
            str,
            Field(
                description="Words to look for. An item matches if any word does, so one "
                "query can hold alternatives such as synonyms, abbreviations and "
                "translations: 'malaria paludisme palu'. Empty lists the most recently "
                "updated items."
            ),
        ] = "",
        types: Annotated[
            list[ItemType] | None,
            Field(description="Restricts the search to these types. Defaults to every type."),
        ] = None,
        limit: Annotated[
            int, Field(ge=1, le=MAX_SEARCH_LIMIT, description="Maximum number of hits.")
        ] = DEFAULT_SEARCH_LIMIT,
    ) -> SearchResults:
        """Find datasets, pipelines, webapps, saved queries and tables in an OpenHEXA workspace.

        Searches the names, slugs, descriptions and pipeline tags of the workspace's
        items, including datasets shared with it; tables are searched by name only.
        Words match the start of words, ignoring case and accents, but not misspellings.
        Hits are best first. A hit's reference is the dataset, pipeline, webapp, query
        or table argument of openhexa_get_dataset, openhexa_get_pipeline,
        openhexa_get_webapp, openhexa_get_saved_query or openhexa_get_database_table,
        depending on its type. owner_workspace is set for datasets shared from another
        workspace. extract is the part of the description around the matched words,
        which are between **. matches counts matching items by type, including those
        not returned.
        """

        def run(client: Client) -> tuple[Catalog, SearchResult]:
            catalog = client.get_catalog(types)
            return catalog, search(catalog.items, query, types, limit)

        catalog, result = await access.run(workspace, run)
        total = sum(result.matches.values())
        cut_note = None
        if total > len(result.hits):
            counts = ", ".join(
                f"{count} {kind}s" for kind, count in result.matches.items() if count
            )
            cut_note = (
                f"Showing {len(result.hits)} of {total} matches ({counts}). A narrower query, "
                "types or a higher limit returns more."
            )
        return SearchResults(
            workspace=workspace,
            hits=[
                Hit(
                    type=hit.item.type,
                    reference=hit.item.reference,
                    name=hit.item.name,
                    owner_workspace=hit.item.workspace if hit.item.shared else None,
                    extract=hit.extract,
                    updated_at=hit.item.updated_at,
                )
                for hit in result.hits
            ],
            matches=result.matches,
            searched=result.searched,
            note=join_notes(
                *(f"Could not search {kind}s: {error}." for kind, error in catalog.errors.items()),
                cut_note,
            ),
        )

    @server.tool(
        name="openhexa_list_files",
        title="List files of an OpenHEXA workspace",
        annotations=READ_ONLY,
    )
    async def list_files(
        workspace: WorkspaceArg,
        directory: Annotated[
            str,
            Field(description="Directory path to list, such as 'docs'. Root directory if empty."),
        ] = "",
        limit: Annotated[
            int, Field(ge=1, description="Maximum number of entries to return.")
        ] = DEFAULT_FILE_LIMIT,
    ) -> WorkspaceFileList:
        """List files and directories in an OpenHEXA workspace's file storage.

        Lists one directory level at a time (not recursive); directory paths end with
        '/'. Use openhexa_read_file to read small text files such as docs/index.md, or
        `hexa files` in a shell sandbox for bulk downloads or binary files.
        """
        items: list[WorkspaceFile] = await access.run(
            workspace, lambda client: client.files.list(directory)
        )
        return WorkspaceFileList(
            workspace=workspace,
            directory=directory.strip("/"),
            files=[
                WorkspaceFileEntry(
                    path=item.path, type=item.type, size=item.size, updated_at=item.updated_at
                )
                for item in items[:limit]
            ],
            total_files=len(items),
            note=truncation_note(len(items), limit, "entries"),
        )

    @server.tool(
        name="openhexa_read_file",
        title="Read a small text file from an OpenHEXA workspace",
        annotations=READ_ONLY,
    )
    async def read_file(
        workspace: WorkspaceArg,
        path: Annotated[
            str,
            Field(
                min_length=1,
                description="Path of the file in workspace storage, such as 'docs/index.md'.",
            ),
        ],
        max_bytes: Annotated[
            int,
            Field(
                ge=1,
                le=MAX_FILE_BYTES,
                description="Maximum number of bytes to read from the start of the file.",
            ),
        ] = MAX_FILE_BYTES,
    ) -> WorkspaceFileContent:
        """Read a small UTF-8 text file from an OpenHEXA workspace's file storage.

        Intended for workspace documentation, scripts, configs and small text files up
        to 50 KB. Refuses binary files; use `hexa files download` in a shell sandbox to
        inspect large or binary files.
        """

        def read(client: Client) -> tuple[WorkspaceFile, bytes]:
            item = client.files.get(path)
            if item.is_directory:
                raise ToolError(
                    f"'{path}' is a directory. Call openhexa_list_files with "
                    f"directory='{item.path.rstrip('/')}' to list its contents."
                )
            if item.size == 0:
                return item, b""
            with client.files.read(item.path, length=min(item.size, max_bytes)) as stream:
                return item, stream.read()

        item, raw = await access.run(workspace, read)
        truncated = item.size > max_bytes
        text = _decode_text(raw, path=item.path, truncated=truncated)
        note = None
        if truncated:
            note = (
                f"Showing the first {max_bytes} of {item.size} bytes. Use `hexa files download` "
                "in a shell sandbox to read the full file."
            )
        return WorkspaceFileContent(
            workspace=workspace,
            path=item.path,
            size=item.size,
            content=text,
            truncated=truncated,
            note=note,
        )


def _decode_text(raw: bytes, *, path: str, truncated: bool) -> str:
    if b"\x00" in raw:
        raise ToolError(
            f"'{path}' appears to be a binary file, not UTF-8 text. Use `hexa files download` "
            "in a shell sandbox to inspect binary files."
        )
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as err:
        # When truncated at `max_bytes`, the cut can split a multi-byte UTF-8 character at the end.
        if truncated and err.start >= len(raw) - 3:
            return raw[: err.start].decode("utf-8")
        raise ToolError(
            f"'{path}' is not valid UTF-8 text. Use `hexa files download` in a shell sandbox "
            "to inspect binary or non-UTF-8 files."
        ) from None

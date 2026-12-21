"""Read-only MCP tools for datasets, signed file URLs, database SQL and saved queries."""

import json
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import urlsplit

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field, JsonValue

from openhexa.companion import (
    Client,
    Dataset,
    DatasetVersion,
    NotFoundError,
    SavedQuerySummary,
)
from openhexa.companion.server.tools import (
    DEFAULT_LIST_LIMIT,
    READ_ONLY,
    Access,
    DatasetArg,
    ListLimitArg,
    VersionArg,
    WorkspaceArg,
    is_uuid,
    join_notes,
    truncation_note,
)

# Dataset limits.
DEFAULT_VERSION_LIMIT = 10
DEFAULT_FILE_LIMIT = 200
DEFAULT_URL_LIMIT = 50
README_PATH = "README.md"
README_MAX_BYTES = 20_000

# SQL query result limits.
DEFAULT_MAX_ROWS = 100
MAX_ROWS_LIMIT = 1_000
MAX_CELL_LENGTH = 500
MAX_RESULT_LENGTH = 50_000
CUT_MARKER = "…[cut]"

TableArg = Annotated[
    str,
    Field(
        description="Name of the table, as given by openhexa_list_database_tables or "
        "openhexa_search."
    ),
]


class DatasetSummary(BaseModel):
    dataset: str = Field(description="Identifies the dataset in other tools.")
    name: str = Field(description="Display name.")
    owner_workspace: str = Field(description="Slug of the workspace that owns the dataset.")
    latest_version: str | None = Field(description="Name of the latest version.")


class DatasetList(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    datasets: list[DatasetSummary] = Field(
        description="Datasets of the workspace, including those shared with it."
    )
    total_datasets: int = Field(description="Number of datasets of the workspace.")
    note: str | None = Field(description="Explains how to get more results, if truncated.")


class DatasetDetails(DatasetSummary):
    workspace: str = Field(description="Slug of the workspace the dataset was read through.")
    description: str = Field(description="Documentation of the dataset in Markdown.")
    attributes: dict[str, Any] = Field(description="Custom metadata by key.")


class VersionSummary(BaseModel):
    version: str = Field(description="Name of the version, unique within the dataset.")
    version_id: str = Field(description="OpenHEXA ID of the version.")
    changelog: str | None = Field(description="What changed in this version.")
    created_at: datetime = Field(description="When the version was created.")


class DatasetWithVersions(DatasetDetails):
    versions: list[VersionSummary] = Field(description="Versions, newest first.")
    total_versions: int = Field(description="Number of versions of the dataset.")
    readme: str | None = Field(
        description="Text of README.md in the version, or null if it has none. Usually "
        "documents the files, columns and caveats."
    )
    note: str | None = Field(
        description="Explains how to get more results or the rest of the readme, if truncated."
    )


class FileSummary(BaseModel):
    path: str = Field(description="Path of the file within the version.")
    size: int = Field(description="Size in bytes.")
    content_type: str = Field(description="Media type declared when the file was uploaded.")


class FileList(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    dataset: str = Field(description="The dataset.")
    version: str = Field(description="Name of the version.")
    version_id: str = Field(description="OpenHEXA ID of the version.")
    files: list[FileSummary] = Field(description="Files of the version, by path.")
    total_files: int = Field(description="Number of files in the version.")
    note: str | None = Field(description="Explains how to get more results, if truncated.")


class FileUrls(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    dataset: str = Field(description="The dataset.")
    version: str = Field(description="Name of the version.")
    version_id: str = Field(description="OpenHEXA ID of the version.")
    urls: dict[str, str] = Field(description="Signed storage URL of each file, by path.")
    host: str = Field(description="Host of the URLs, to allow in a sandbox.")
    total_files: int = Field(description="Number of files in the version, or of paths asked for.")
    note: str | None = Field(description="Explains how to get more results, if truncated.")


class TableSummary(BaseModel):
    table: str = Field(description="Name of the table, which identifies it in other tools.")
    rows: int | None = Field(description="Number of rows, if known.")


class TableList(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    tables: list[TableSummary] = Field(description="Tables of the workspace database, by name.")
    total_tables: int = Field(description="Number of tables in the database.")
    note: str | None = Field(description="Explains how to get more results, if truncated.")


class ColumnDetails(BaseModel):
    name: str = Field(description="Name of the column.")
    type: str = Field(description="PostgreSQL data type.")


class TableDetails(TableSummary):
    workspace: str = Field(description="Slug of the workspace.")
    columns: list[ColumnDetails] = Field(description="Columns of the table, in order.")


class QueryRows(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    columns: list[str] = Field(description="Names of the columns.")
    rows: list[list[JsonValue]] = Field(description="Rows, as values in column order.")
    row_count: int = Field(description="Number of rows returned.")
    truncated: bool = Field(description="Whether rows or values are missing.")
    note: str | None = Field(description="Explains what is missing, if truncated.")


class SavedQueryItem(BaseModel):
    query: str = Field(description="Slug identifying the saved query in other tools.")
    name: str = Field(description="Display name.")
    description: str = Field(description="What the query is for. Empty if undocumented.")
    shared: bool = Field(description="Whether every workspace member can see the query.")
    author: str | None = Field(description="Who created the query.")
    updated_at: datetime = Field(description="When the query was last changed.")


class SavedQueryList(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    queries: list[SavedQueryItem] = Field(description="Saved queries, most recently updated first.")


class SavedQueryDetails(SavedQueryItem):
    workspace: str = Field(description="Slug of the workspace.")
    sql: str = Field(description="The SQL of the query.")


def register(server: MCPServer, access: Access) -> None:
    # Datasets.

    @server.tool(
        name="openhexa_list_datasets",
        title="List OpenHEXA datasets",
        annotations=READ_ONLY,
    )
    async def list_datasets(
        workspace: WorkspaceArg, limit: ListLimitArg = DEFAULT_LIST_LIMIT
    ) -> DatasetList:
        """List the datasets of an OpenHEXA workspace, including those shared with it.

        A dataset is a set of files published in versions. Each dataset's identifier is
        its slug, or 'workspace/slug' for a dataset shared from another workspace.
        latest_version is the name of the latest version, or null if it has none yet.
        """
        items = await access.run(workspace, lambda client: client.datasets.list())
        return DatasetList(
            workspace=workspace,
            datasets=[DatasetSummary(**_dataset_fields(workspace, d)) for d in items[:limit]],
            total_datasets=len(items),
            note=truncation_note(len(items), limit, "datasets"),
        )

    @server.tool(
        name="openhexa_get_dataset",
        title="Get an OpenHEXA dataset",
        annotations=READ_ONLY,
    )
    async def get_dataset(
        workspace: WorkspaceArg,
        dataset: DatasetArg,
        version: VersionArg = None,
        version_limit: Annotated[
            int, Field(ge=1, description="Maximum number of versions to list, newest first.")
        ] = DEFAULT_VERSION_LIMIT,
    ) -> DatasetWithVersions:
        """Read an OpenHEXA dataset: its description, attributes, versions and README.

        The description is Markdown documenting the data, such as its sources, columns
        and caveats; it is empty if there is none. Versions are listed newest first; a
        version's files do not change once a newer version exists. The readme is the
        text of the README.md file at the root of the given version, cut after 20 KB.
        """

        def read(client: Client) -> tuple[Dataset, list[DatasetVersion], str | None, str | None]:
            item = client.datasets.get(dataset)
            versions = client.datasets.list_versions(dataset)
            if version is not None:
                selected = _find_version(client, dataset, version)
            elif versions:
                selected = versions[0]
            else:
                return item, versions, None, None
            try:
                readme_file = client.datasets.get_file(selected, README_PATH)
            except NotFoundError:
                return item, versions, None, None
            if readme_file.size == 0:
                return item, versions, None, None
            with client.datasets.read(
                readme_file, length=min(readme_file.size, README_MAX_BYTES)
            ) as stream:
                text = stream.read().decode("utf-8", errors="replace")
            if readme_file.size <= README_MAX_BYTES:
                return item, versions, text, None
            cut = (
                f"The readme is cut after {README_MAX_BYTES} bytes. Read the whole of it through "
                f"openhexa_get_dataset_file_urls with paths=['{README_PATH}'] and the same version."
            )
            return item, versions, text, cut

        item, versions, readme, readme_note = await access.run(workspace, read)
        return DatasetWithVersions(
            **_dataset_fields(workspace, item),
            workspace=workspace,
            description=item.description,
            attributes=item.attributes,
            versions=[
                VersionSummary(
                    version=v.name, version_id=v.id, changelog=v.changelog, created_at=v.created_at
                )
                for v in versions[:version_limit]
            ],
            total_versions=len(versions),
            readme=readme,
            note=join_notes(
                truncation_note(len(versions), version_limit, "versions", "version_limit"),
                readme_note,
            ),
        )

    @server.tool(
        name="openhexa_list_dataset_files",
        title="List files of an OpenHEXA dataset version",
        annotations=READ_ONLY,
    )
    async def list_dataset_files(
        workspace: WorkspaceArg,
        dataset: DatasetArg,
        version: VersionArg = None,
        limit: Annotated[
            int, Field(ge=1, description="Maximum number of files to return.")
        ] = DEFAULT_FILE_LIMIT,
    ) -> FileList:
        """List the files of a version of an OpenHEXA dataset, with their size in bytes and type.

        The response names the version listed, the latest by default, and its ID.
        """

        def files(client: Client) -> tuple[DatasetVersion, list[FileSummary]]:
            found = _find_version(client, dataset, version)
            return found, [
                FileSummary(path=f.path, size=f.size, content_type=f.content_type)
                for f in client.datasets.list_files(found)
            ]

        found, items = await access.run(workspace, files)
        return FileList(
            workspace=workspace,
            dataset=dataset,
            version=found.name,
            version_id=found.id,
            files=items[:limit],
            total_files=len(items),
            note=truncation_note(len(items), limit, "files"),
        )

    @server.tool(
        name="openhexa_get_dataset_file_urls",
        title="Get URLs for the files of an OpenHEXA dataset version",
        annotations=READ_ONLY,
    )
    async def get_dataset_file_urls(
        workspace: WorkspaceArg,
        dataset: DatasetArg,
        version: VersionArg = None,
        paths: Annotated[
            list[str] | None,
            Field(
                min_length=1,
                description="Paths of the files, as listed by openhexa_list_dataset_files. "
                "All files if omitted.",
            ),
        ] = None,
        limit: Annotated[
            int, Field(ge=1, description="Maximum number of URLs to return.")
        ] = DEFAULT_URL_LIMIT,
    ) -> FileUrls:
        """Get temporary URLs serving the files of a version of an OpenHEXA dataset.

        The version is the latest by default. The response maps each file path to a
        signed URL, not to the content. The URLs point to the storage of OpenHEXA, need no
        authentication and support HTTP range requests, so Parquet files can be read in
        place. They expire 10 minutes to 1 hour after they are issued, depending on the
        storage; storage then answers HTTP 400 or 403, and this tool issues new ones.
        """

        def file_urls(client: Client) -> tuple[DatasetVersion, dict[str, str], int]:
            found = _find_version(client, dataset, version)
            if paths is not None:
                urls = client.datasets.get_file_urls(found, paths, limit=limit)
                return found, urls, len(set(paths))
            urls = client.datasets.get_file_urls(found, limit=limit + 1)
            total = len(urls) if len(urls) <= limit else client.datasets.count_files(found)
            return found, dict(list(urls.items())[:limit]), total

        found, urls, total = await access.run(workspace, file_urls)
        return FileUrls(
            workspace=workspace,
            dataset=dataset,
            version=found.name,
            version_id=found.id,
            urls=urls,
            host=next((urlsplit(url).hostname or "" for url in urls.values()), ""),
            total_files=total,
            note=truncation_note(total, limit, "files"),
        )

    # Database & saved queries.

    @server.tool(
        name="openhexa_list_database_tables",
        title="List tables of an OpenHEXA workspace database",
        annotations=READ_ONLY,
    )
    async def list_database_tables(
        workspace: WorkspaceArg, limit: ListLimitArg = DEFAULT_LIST_LIMIT
    ) -> TableList:
        """List the tables of an OpenHEXA workspace's PostgreSQL database, with row counts."""
        items = await access.run(workspace, lambda client: client.database.list_tables())
        return TableList(
            workspace=workspace,
            tables=[TableSummary(table=t.name, rows=t.rows) for t in items[:limit]],
            total_tables=len(items),
            note=truncation_note(len(items), limit, "tables"),
        )

    @server.tool(
        name="openhexa_get_database_table",
        title="Get a table of an OpenHEXA workspace database",
        annotations=READ_ONLY,
    )
    async def get_database_table(workspace: WorkspaceArg, table: TableArg) -> TableDetails:
        """Read the columns, PostgreSQL types and row count of an OpenHEXA database table."""
        item = await access.run(workspace, lambda client: client.database.get_table(table))
        return TableDetails(
            workspace=workspace,
            table=item.name,
            rows=item.rows,
            columns=[ColumnDetails(name=c.name, type=c.type) for c in item.columns or []],
        )

    @server.tool(
        name="openhexa_query_database",
        title="Query an OpenHEXA workspace database with SQL",
        annotations=READ_ONLY,
    )
    async def query_database(
        workspace: WorkspaceArg,
        sql: Annotated[
            str, Field(min_length=1, description="A single read-only PostgreSQL statement.")
        ],
        max_rows: Annotated[
            int,
            Field(ge=1, le=MAX_ROWS_LIMIT, description="Maximum number of rows to return."),
        ] = DEFAULT_MAX_ROWS,
    ) -> QueryRows:
        """Run a read-only SQL query on an OpenHEXA workspace's PostgreSQL database.

        Runs one statement with a read-only role and cancels it after 10 seconds. Returns
        at most max_rows rows and about 50,000 characters; text values longer than 500
        characters are cut. Rows are lists of values in column order; timestamps are ISO
        strings and numerics are strings, to keep their precision. truncated is true when
        rows or values are missing, and note says which. OpenHEXA records every query in
        its audit log under the user's name.
        """
        result = await access.run(
            workspace, lambda client: client.database.query(sql, max_rows=max_rows)
        )
        cut_values = False
        rows: list[list[Any]] = []
        length = 0
        for row in result.rows:
            fitted: list[Any] = []
            for value in row:
                if isinstance(value, str) and len(value) > MAX_CELL_LENGTH:
                    fitted.append(value[:MAX_CELL_LENGTH] + CUT_MARKER)
                    cut_values = True
                else:
                    fitted.append(value)
            length += len(json.dumps(fitted, ensure_ascii=False))
            if length > MAX_RESULT_LENGTH:
                break
            rows.append(fitted)
        dropped = len(rows) < len(result.rows)
        notes = []
        if dropped:
            notes.append(
                f"Showing {len(rows)} of the {len(result.rows)} rows returned: the result was too "
                "large. Selecting fewer columns or rows, or aggregating, returns the rest."
            )
        if result.truncated:
            notes.append(
                "The query has more rows than returned, so this result is incomplete. Aggregating "
                "in SQL or a higher max_rows returns more."
            )
        if cut_values:
            notes.append(
                f"Text values longer than {MAX_CELL_LENGTH} characters were cut and end with "
                f"'{CUT_MARKER}'. Selecting a substring reads the rest."
            )
        return QueryRows(
            workspace=workspace,
            columns=result.columns,
            rows=rows,
            row_count=len(rows),
            truncated=dropped or result.truncated or cut_values,
            note=join_notes(*notes),
        )

    @server.tool(
        name="openhexa_list_saved_queries",
        title="List saved queries of an OpenHEXA workspace",
        annotations=READ_ONLY,
    )
    async def list_saved_queries(
        workspace: WorkspaceArg,
        search: Annotated[
            str | None,
            Field(description="Only list queries whose name or description contains this text."),
        ] = None,
    ) -> SavedQueryList:
        """List the SQL queries saved in an OpenHEXA workspace's Data Studio, without their SQL.

        Lists the queries shared with the workspace and the user's own private ones,
        most recently updated first. shared is false for a query only its author sees.
        """
        items = await access.run(workspace, lambda client: client.saved_queries.list(search))
        return SavedQueryList(
            workspace=workspace,
            queries=[SavedQueryItem(**_saved_query_fields(q)) for q in items],
        )

    @server.tool(
        name="openhexa_get_saved_query",
        title="Get a saved query of an OpenHEXA workspace",
        annotations=READ_ONLY,
    )
    async def get_saved_query(
        workspace: WorkspaceArg,
        query: Annotated[
            str,
            Field(
                description="Slug of the query, as given by openhexa_list_saved_queries or "
                "openhexa_search."
            ),
        ],
    ) -> SavedQueryDetails:
        """Read a saved query of an OpenHEXA workspace, with its SQL.

        openhexa_query_database runs the SQL.
        """
        item = await access.run(workspace, lambda client: client.saved_queries.get(query))
        return SavedQueryDetails(**_saved_query_fields(item), workspace=workspace, sql=item.sql)


def _find_version(client: Client, dataset: str, version: str | None) -> DatasetVersion:
    if version is None:
        return client.datasets.get_version(dataset)
    if is_uuid(version):
        return client.datasets.get_version(dataset, version_id=version)
    return client.datasets.get_version(dataset, version)


def _dataset_fields(workspace: str, dataset: Dataset) -> dict[str, Any]:
    return {
        "dataset": dataset.slug if dataset.workspace == workspace else dataset.reference,
        "name": dataset.name,
        "owner_workspace": dataset.workspace,
        "latest_version": dataset.latest_version,
    }


def _saved_query_fields(query: SavedQuerySummary) -> dict[str, Any]:
    return {
        "query": query.slug,
        "name": query.name,
        "description": query.description,
        "shared": query.shared,
        "author": query.author,
        "updated_at": query.updated_at,
    }

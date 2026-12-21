"""Workspace files (the file storage attached to a workspace)."""

import builtins
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import Field, field_validator

from openhexa.companion.transport import (
    PAGE_SIZE,
    ApiModel,
    ByteStream,
    NotFoundError,
    Transport,
    format_options,
    guess_content_type,
    validate_range,
    workspace_not_found,
)

OBJECT_FIELDS = """
  key
  type
  size
  updatedAt
"""

LIST_QUERY = f"""
query WorkspaceFiles($workspace: String!, $prefix: String, $page: Int!, $perPage: Int!) {{
  workspace(slug: $workspace) {{
    bucket {{
      objects(prefix: $prefix, page: $page, perPage: $perPage) {{
        hasNextPage
        items {{ {OBJECT_FIELDS} }}
      }}
    }}
  }}
}}
"""

GET_QUERY = f"""
query WorkspaceFile($workspace: String!, $key: String!) {{
  workspace(slug: $workspace) {{
    bucket {{
      object(key: $key) {{ {OBJECT_FIELDS} }}
    }}
  }}
}}
"""

# Explanations of the error codes returned by bucket mutations.
FILE_ERRORS = {
    "INVALID_PATH": "the path is not a valid workspace file path",
    "NOT_FOUND": "the file does not exist",
    "PERMISSION_DENIED": "the token may not access or modify workspace files",
    "WORKSPACE_NOT_FOUND": "the workspace does not exist or the token cannot access it",
}


class WorkspaceFile(ApiModel):
    """A file or directory in the workspace file storage.

    Attributes:
        path: Path from the root of the workspace files. Directory paths end with `/`.
        type: `file` or `directory`.
        size: Size in bytes; 0 for directories.
        updated_at: When the file was last written, if known.
    """

    path: str = Field(validation_alias="key")
    type: str
    size: int = 0
    updated_at: datetime | None = None

    @field_validator("type", mode="before")
    @classmethod
    def _lowercase_type(cls, value: Any) -> Any:
        return value.lower() if isinstance(value, str) else value

    @field_validator("updated_at", mode="before")
    @classmethod
    def _empty_to_none(cls, value: Any) -> Any:
        return value or None

    @property
    def is_directory(self) -> bool:
        return self.type == "directory"


class Files:
    """Reads and writes files in the workspace file storage.

    Paths are relative to the root of the workspace files, such as `data/cases.csv`.
    """

    def __init__(self, transport: Transport, workspace: str) -> None:
        self._transport = transport
        self._workspace = workspace

    def list(self, directory: str = "", *, recursive: bool = False) -> builtins.list[WorkspaceFile]:
        """List the files and directories in `directory`, or the root by default.

        Hidden files, whose name starts with a dot, are not listed.

        Args:
            directory: Path of the directory.
            recursive: List the files of subdirectories too, instead of the
                subdirectories themselves.

        Raises:
            NotFoundError: `directory` does not exist.
        """
        prefix = _directory_prefix(directory)
        items = list(self._list(prefix))
        if prefix and not items and self._get(prefix) is None:
            raise NotFoundError(
                f"Directory '{directory}' not found in the files of workspace "
                f"'{self._workspace}'{self._siblings(directory)}"
            )
        if not recursive:
            return items
        found = [item for item in items if not item.is_directory]
        pending = [item.path for item in items if item.is_directory]
        while pending:
            for item in self._list(pending.pop()):
                if item.is_directory:
                    pending.append(item.path)
                else:
                    found.append(item)
        return sorted(found, key=lambda item: item.path)

    def get(self, path: str) -> WorkspaceFile:
        """Get the file or directory at `path`.

        Raises:
            NotFoundError: Nothing exists at `path`.
        """
        item = self._get(path) or self._get_directory(path)
        if item is None:
            raise NotFoundError(
                f"'{path}' not found in the files of workspace '{self._workspace}'"
                f"{self._siblings(path)}"
            )
        return item

    @contextmanager
    def read(
        self, path: str, *, offset: int = 0, length: int | None = None
    ) -> Generator[ByteStream]:
        """Stream the bytes of the file at `path`, or `length` bytes from `offset`.

        Raises:
            InvalidInputError: `offset` is negative or `length` is below 1.
            NotFoundError: There is no file at `path`.
            PermissionDeniedError: The token may not download workspace files.
        """
        what = f"'{path}' of the files of workspace '{self._workspace}'"
        validate_range(offset, length, what=what)
        result = self._transport.mutate(
            "prepareObjectDownload",
            {"workspaceSlug": self._workspace, "objectKey": path, "forceAttachment": False},
            "downloadUrl",
            action=f"read '{path}' from the files of workspace '{self._workspace}'",
            reasons=FILE_ERRORS,
        )
        with self._transport.download(
            result["downloadUrl"], what=what, offset=offset, length=length
        ) as stream:
            yield stream

    def upload(
        self, source: Path | bytes, path: str, content_type: str | None = None
    ) -> WorkspaceFile:
        """Write a file at `path`, replacing any file already there.

        Args:
            source: A local file, or the content of the file.
            path: Path of the file in the workspace files.
            content_type: Media type of the file. Guessed from `path` by default.

        Raises:
            PermissionDeniedError: The token may not write workspace files.
            APIError: The upload failed or `path` is invalid (code `INVALID_PATH`).
        """
        content_type = content_type or guess_content_type(path)
        what = f"'{path}' to the files of workspace '{self._workspace}'"
        result = self._transport.mutate(
            "prepareObjectUpload",
            {"workspaceSlug": self._workspace, "objectKey": path, "contentType": content_type},
            "uploadUrl headers",
            action=f"upload {what}",
            reasons=FILE_ERRORS,
        )
        self._transport.upload(
            result["uploadUrl"],
            source,
            what=what,
            headers=result["headers"] or {"Content-Type": content_type},
        )
        return self.get(path)

    def delete(self, path: str) -> None:
        """Delete the file at `path`, or the directory at `path` with everything in it.

        Raises:
            NotFoundError: Nothing exists at `path`.
            PermissionDeniedError: The token may not delete workspace files.
        """
        item = self.get(path)
        self._transport.mutate(
            "deleteBucketObject",
            {"workspaceSlug": self._workspace, "objectKey": item.path},
            action=f"delete '{item.path}' from the files of workspace '{self._workspace}'",
            reasons=FILE_ERRORS,
        )

    def _list(self, prefix: str) -> Iterator[WorkspaceFile]:
        """Yield the entries directly under `prefix` across all pages."""
        page = 1
        while True:
            variables = {
                "workspace": self._workspace,
                "prefix": prefix or None,
                "page": page,
                "perPage": PAGE_SIZE,
            }
            objects = self._bucket(LIST_QUERY, variables)["objects"]
            for item in objects["items"]:
                yield WorkspaceFile.model_validate(item)
            if not objects["hasNextPage"]:
                return
            page += 1

    def _get_directory(self, path: str) -> WorkspaceFile | None:
        """Find a directory at `path`, even if it has no marker object of its own.

        Storage creates directories implicitly when a file is written under them, without
        an object of their own.
        """
        prefix = _directory_prefix(path)
        if not prefix:
            return None
        found = self._get(prefix)
        if found is None and next(self._list(prefix), None) is not None:
            found = WorkspaceFile(path=prefix, type="directory", size=0, updated_at=None)
        return found

    def _get(self, key: str) -> WorkspaceFile | None:
        data = self._bucket(GET_QUERY, {"workspace": self._workspace, "key": key})["object"]
        return WorkspaceFile.model_validate(data) if data else None

    def _bucket(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        data = self._transport.query(query, variables)["workspace"]
        if data is None:
            raise workspace_not_found(self._transport, self._workspace)
        return data["bucket"]

    def _siblings(self, path: str) -> str:
        """List what the parent of `path` contains, to help find a mistyped path."""
        parent = str(PurePosixPath(path.rstrip("/")).parent)
        prefix = _directory_prefix("" if parent == "." else parent)
        names = [item.path.removeprefix(prefix) for item in self._list(prefix)]
        if prefix and not names:
            return f": directory '{parent}' does not exist either"
        return f". '{prefix or '/'}' contains: {format_options(names)}"


def _directory_prefix(path: str) -> str:
    path = path.strip("/")
    return f"{path}/" if path else ""

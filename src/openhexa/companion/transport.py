"""Exceptions, HTTP transport, base API model and helpers shared across the library.

`Transport` keeps two separate HTTP clients so workspace tokens never leak to storage:

  Library call
      ├── GraphQL query/mutation ──▶ OpenHEXA `/graphql/` (with Bearer token)
      └── file upload/download   ──▶ signed storage URL   (no token, no redirects)

`ApiModel` is the frozen Pydantic base shared by all library models: it accepts
camelCase GraphQL responses or snake_case Python kwargs, and turns GraphQL `null`
into each field's default when one is declared.
"""

import mimetypes
import uuid
from collections.abc import Callable, Collection, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx2
from pydantic import AliasGenerator, BaseModel, ConfigDict, model_validator
from pydantic.alias_generators import to_camel

CHUNK_SIZE = 1024 * 1024
PAGE_SIZE = 100
# Error code of a request larger than the OpenHEXA instance accepts (HTTP 413).
REQUEST_TOO_LARGE = "REQUEST_TOO_LARGE"
MAX_OPTIONS = 20
# Content types missing from Python's built-in `mimetypes` table.
EXTRA_CONTENT_TYPES = {
    ".geojson": "application/geo+json",
    ".gpkg": "application/geopackage+sqlite3",
    ".parquet": "application/vnd.apache.parquet",
    ".zst": "application/zstd",
}
# Content types of compressed files, by the encoding `mimetypes` reports for them.
COMPRESSED_CONTENT_TYPES = {
    "bzip2": "application/x-bzip2",
    "compress": "application/x-compress",
    "gzip": "application/gzip",
    "xz": "application/x-xz",
}
# Built-in MIME table ignoring system files so every machine guesses the same type.
MIME_TYPES = mimetypes.MimeTypes()
for _suffix, _content_type in EXTRA_CONTENT_TYPES.items():
    MIME_TYPES.add_type(_content_type, _suffix)


class OpenHexaError(Exception):
    """Base class for errors raised when working with OpenHEXA.

    Attributes:
        codes: Error codes returned by an OpenHEXA mutation, if any.
    """

    def __init__(self, message: str, codes: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.codes = tuple(codes)


class InvalidInputError(OpenHexaError, ValueError):
    """An argument is invalid, so no request was sent or the operation cannot proceed."""


class AuthenticationError(OpenHexaError):
    """OpenHEXA rejected the token."""


class NotFoundError(OpenHexaError):
    """A resource does not exist, or the token cannot see it."""


class PermissionDeniedError(OpenHexaError):
    """The token may see a resource but not perform the operation."""


class APIError(OpenHexaError):
    """OpenHEXA or its storage failed or answered unexpectedly."""


class ApiModel(BaseModel):
    """Frozen Pydantic model for OpenHEXA GraphQL responses.

    Validates from camelCase GraphQL keys or Python snake_case names, serializes
    with snake_case names, and maps GraphQL `null` to the field's default when
    a field declares one.
    """

    model_config = ConfigDict(
        frozen=True,
        alias_generator=AliasGenerator(validation_alias=to_camel),
        populate_by_name=True,
    )

    @model_validator(mode="before")
    @classmethod
    def _null_to_default(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        defaults = {
            key
            for name, info in cls.model_fields.items()
            if not info.is_required()
            for key in (name, to_camel(name), info.validation_alias)
            if isinstance(key, str)
        }
        return {k: v for k, v in data.items() if v is not None or k not in defaults}


class ByteStream:
    """The bytes of a file being downloaded, exactly as stored."""

    def __init__(self, response: httpx2.Response) -> None:
        self._response = response

    def __iter__(self) -> Iterator[bytes]:
        return self._response.iter_raw(CHUNK_SIZE)

    def read(self) -> bytes:
        """Read the remaining bytes at once."""
        return b"".join(self)


class Transport:
    """Sends GraphQL requests to one OpenHEXA instance and transfers files to its storage.

    Storage requests use a separate HTTP client so that the token never reaches signed
    URLs. Neither client follows redirects, which could forward the token elsewhere.
    The storage client asks for uncompressed responses: downloads are streamed raw, and
    OpenHEXA's own file view (filesystem storage) would otherwise gzip them.
    """

    def __init__(
        self,
        url: str,
        token: str,
        *,
        timeout: float = 60,
        http_transport: httpx2.BaseTransport | None = None,
        refresh_token: Callable[[], str] | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.host = httpx2.URL(self.url).host or self.url
        self._token = token
        self._refresh_token = refresh_token
        self._api = httpx2.Client(
            base_url=f"{self.url}/",
            timeout=timeout,
            transport=http_transport,
        )
        self._storage = httpx2.Client(
            headers={"Accept-Encoding": "identity"}, timeout=timeout, transport=http_transport
        )

    def close(self) -> None:
        self._api.close()
        self._storage.close()

    def query(self, query: str, variables: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Send a GraphQL request and return its `data`.

        When a `refresh_token` callback is configured and the server rejects the current
        token with HTTP 401 or `UNAUTHENTICATED`, refreshes the token once and retries.

        Raises:
            AuthenticationError: OpenHEXA rejected the token.
            PermissionDeniedError: OpenHEXA or the proxy denied the operation.
            APIError: The request failed, or OpenHEXA returned GraphQL errors.
        """
        try:
            return self._query_once(query, variables)
        except AuthenticationError:
            if self._refresh_token is None:
                raise
            self._token = self._refresh_token()
            return self._query_once(query, variables)

    def _query_once(self, query: str, variables: Mapping[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = self._api.post(
                "graphql/",
                headers={"Authorization": f"Bearer {self._token}"},
                json={"query": query, "variables": dict(variables or {})},
            )
        except httpx2.TransportError as err:
            raise APIError(f"Could not reach OpenHEXA at {self.host}: {err}") from err
        if response.status_code == 401:
            raise self._authentication_error()
        if response.status_code == 413:
            raise APIError(
                f"OpenHEXA at {self.host} rejected a request larger than it accepts",
                [REQUEST_TOO_LARGE],
            )
        try:
            body = response.json()
        except ValueError:
            if response.status_code == 403:
                raise self._authentication_error() from None
            raise APIError(
                f"OpenHEXA at {self.host} returned HTTP {response.status_code} "
                "without a GraphQL response"
            ) from None
        errors = body.get("errors") or []
        codes = [
            code
            for error in errors
            if isinstance(code := (error.get("extensions") or {}).get("code"), str)
        ]
        if "UNAUTHENTICATED" in codes:
            raise self._authentication_error()
        if response.status_code == 403 or any(
            code in {"FORBIDDEN", "PERMISSION_DENIED"} for code in codes
        ):
            # OpenHEXA returns 403 without GraphQL errors for invalid/expired tokens,
            # while permission denials (or proxy policy blocks) include GraphQL errors.
            if not errors:
                raise self._authentication_error()
            messages = "; ".join(error.get("message", "permission denied") for error in errors)
            raise PermissionDeniedError(messages, codes or ["FORBIDDEN"])
        if errors:
            messages = "; ".join(error.get("message", "unknown error") for error in errors)
            raise APIError(f"OpenHEXA at {self.host} rejected a request: {messages}", codes)
        if response.status_code != 200 or body.get("data") is None:
            raise APIError(f"OpenHEXA at {self.host} returned HTTP {response.status_code}")
        return body["data"]

    def mutate(
        self,
        field: str,
        input_data: Mapping[str, Any],
        selection: str = "",
        *,
        action: str,
        reasons: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Build and send an OpenHEXA mutation `field(input: $input)` and return its payload.

        Every OpenHEXA mutation takes `<PascalField>Input!` and returns `success`, `errors`,
        and optional extra fields given in `selection`. A 413 response is reported as
        `REQUEST_TOO_LARGE` so `reasons` can explain it.

        Raises:
            NotFoundError: An error code ends with `NOT_FOUND`.
            PermissionDeniedError: The error codes include `PERMISSION_DENIED`.
            APIError: Any other error code.
        """
        pascal = field[0].upper() + field[1:]
        extra = f"\n    {selection.strip()}" if selection.strip() else ""
        query = (
            f"mutation {pascal}($input: {pascal}Input!) {{\n"
            f"  {field}(input: $input) {{\n"
            f"    success\n"
            f"    errors{extra}\n"
            f"  }}\n"
            f"}}"
        )
        result: dict[str, Any]
        try:
            result = self.query(query, {"input": dict(input_data)})[field]
        except APIError as err:
            if err.codes != (REQUEST_TOO_LARGE,):
                raise
            result = {"success": False, "errors": [REQUEST_TOO_LARGE]}
        if result["success"]:
            return result
        codes: list[str] = result.get("errors") or []
        explanations = [(reasons or {}).get(code, code) for code in codes]
        message = f"Could not {action}: {'; '.join(explanations) or 'no reason given'}"
        if result.get("details"):
            message += f" ({result['details']})"
        if "PERMISSION_DENIED" in codes:
            raise PermissionDeniedError(message, codes)
        if any(code.endswith("NOT_FOUND") for code in codes):
            raise NotFoundError(message, codes)
        raise APIError(message, codes)

    @staticmethod
    def paginate(
        fetch_page: Callable[[int, int], Mapping[str, Any]], limit: int | None = None
    ) -> Iterator[dict[str, Any]]:
        """Yield the items of every page, or the first `limit` items."""
        per_page = PAGE_SIZE if limit is None else min(PAGE_SIZE, limit)
        remaining = limit
        page = 1
        while remaining is None or remaining > 0:
            result = fetch_page(page, per_page)
            items = result["items"] if remaining is None else result["items"][:remaining]
            yield from items
            if remaining is not None:
                remaining -= len(items)
            if page >= result["totalPages"]:
                return
            page += 1

    @contextmanager
    def download(
        self, url: str, *, what: str, offset: int = 0, length: int | None = None
    ) -> Generator[ByteStream]:
        """Stream a signed storage URL, or the byte range starting at `offset`.

        Errors never include the URL, which grants access to the file.

        Raises:
            InvalidInputError: `offset` is negative or `length` is not positive.
            APIError: Storage failed or did not honour the byte range.
        """
        validate_range(offset, length, what=what)
        headers = {}
        if offset or length is not None:
            end = "" if length is None else offset + length - 1
            headers["Range"] = f"bytes={offset}-{end}"
        try:
            with self._storage.stream("GET", url, headers=headers) as response:
                if response.status_code not in {200, 206}:
                    raise APIError(f"Storage returned HTTP {response.status_code} for {what}")
                if headers and response.status_code != 206:
                    raise APIError(f"Storage does not support reading part of {what}")
                yield ByteStream(response)
        except httpx2.TransportError as err:
            # Chaining would carry the request, and therefore the signed URL.
            raise APIError(f"Could not read {what} from storage: {type(err).__name__}") from None

    def upload(
        self, url: str, source: Path | bytes, *, what: str, headers: Mapping[str, str]
    ) -> None:
        """Upload `source` to a signed storage URL with a PUT request.

        Raises:
            APIError: Storage failed or rejected the upload.
        """
        try:
            if isinstance(source, Path):
                with source.open("rb") as content:
                    response = self._storage.put(url, content=content, headers=headers)
            else:
                response = self._storage.put(url, content=source, headers=headers)
        except httpx2.TransportError as err:
            # Chaining would carry the request, and therefore the signed URL.
            raise APIError(f"Could not upload {what} to storage: {type(err).__name__}") from None
        if response.is_error:
            raise APIError(f"Storage returned HTTP {response.status_code} for {what}")

    def _authentication_error(self) -> AuthenticationError:
        return AuthenticationError(
            f"OpenHEXA at {self.host} rejected the token: it may be invalid, expired or revoked"
        )


def workspace_not_found(transport: Transport, slug: str) -> NotFoundError:
    return NotFoundError(
        f"Workspace '{slug}' not found on {transport.host}: it does not exist or the "
        "token does not give access to it"
    )


def check_uuid(value: str, what: str) -> None:
    """Raise `InvalidInputError` unless `value` is a UUID, which OpenHEXA requires for IDs."""
    try:
        uuid.UUID(value)
    except ValueError:
        raise InvalidInputError(f"Invalid {what} '{value}': expected a UUID") from None


def format_options(items: Iterable[str]) -> str:
    """Quote and join valid options for an error message, truncating long lists."""
    names = list(items)
    if not names:
        return "none"
    shown = ", ".join(f"'{name}'" for name in names[:MAX_OPTIONS])
    if len(names) > MAX_OPTIONS:
        shown += f" and {len(names) - MAX_OPTIONS} more"
    return shown


def guess_content_type(path: str) -> str:
    """Guess the media type of a file from the extension of its `path`.

    Compressed files, such as `cases.csv.gz`, get the type of their compression, since
    their content is not readable as the inner type.
    """
    content_type, encoding = MIME_TYPES.guess_file_type(path)
    if encoding is not None:
        return COMPRESSED_CONTENT_TYPES.get(encoding, "application/octet-stream")
    return content_type or "application/octet-stream"


def validate_range(offset: int, length: int | None, *, what: str) -> None:
    """Validate byte-range bounds before sending any request."""
    if offset < 0 or (length is not None and length < 1):
        raise InvalidInputError(
            f"Invalid byte range for {what}: offset must be at least 0 and length at least 1"
        )


def walk_files(
    root: Path,
    *,
    exclude: Collection[str] = (),
    exclude_top: Collection[str] = (),
) -> list[Path]:
    """List sorted non-hidden files under `root`.

    Skips any path segment in `exclude` and any top-level directory in `exclude_top`.
    """
    excluded = set(exclude)
    excluded_top = set(exclude_top)
    result: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        parts = path.relative_to(root).parts
        if len(parts) > 1 and parts[0] in excluded_top:
            continue
        if any(part.startswith(".") or part in excluded for part in parts):
            continue
        result.append(path)
    return result

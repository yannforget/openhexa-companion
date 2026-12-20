"""Guardrailed GraphQL proxy for short-lived, workspace-pinned CLI sessions.

Requests arrive at `POST /graphql/` with a Companion CLI session bearer token, pass
through AST allowlist and workspace-ownership checks, and are forwarded to OpenHEXA
with the user's encrypted workspace token.
"""

import json
import logging
from typing import Any

import anyio
import anyio.to_thread
import httpx2
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from openhexa.companion.server.config import Config
from openhexa.companion.server.policy import missing_capabilities
from openhexa.companion.server.proxy.inspector import ProxyRejectedError, parse_request
from openhexa.companion.server.proxy.ownership import OwnershipVerifier, scrub_response
from openhexa.companion.server.proxy.rules import PolicyEvaluation, evaluate_request
from openhexa.companion.server.proxy.upstream import UpstreamClient, UpstreamError
from openhexa.companion.server.store import CliSessionAuth, Store

logger = logging.getLogger(__name__)

# Maximum proxied GraphQL request body size (25 MB), protecting small server VMs.
MAX_PROXY_BODY_BYTES = 25 * 1024 * 1024
# Maximum concurrent large inline uploads (webapps / pipelines).
MAX_LARGE_UPLOADS = 2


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
        self._upstream = UpstreamClient(config, store, http_transport)
        self._ownership = OwnershipVerifier(self._upstream)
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

        raw = await self._read_bounded_body(request)
        if raw is None:
            return JSONResponse(
                {"error": "REQUEST_TOO_LARGE"},
                status_code=413,
                headers={"Cache-Control": "no-store"},
            )

        payload = _decode_json(raw)
        if payload is None:
            return _graphql_error(
                "Request body must be a JSON object", code="BAD_REQUEST", status=400
            )

        try:
            fields, evaluation = await self._authorize(auth, payload)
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
            status, result = await self._forward(auth, payload, large=evaluation.large_payload)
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
            scrub_response(result), status_code=status, headers={"Cache-Control": "no-store"}
        )

    async def _authorize(
        self, auth: CliSessionAuth, payload: dict[str, Any]
    ) -> tuple[list[str], PolicyEvaluation]:
        parsed = parse_request(payload)
        evaluation = evaluate_request(parsed, auth.workspace)
        missing = missing_capabilities(auth.capabilities, evaluation.required)
        if missing:
            names = ", ".join(cap.value for cap in missing)
            raise ProxyRejectedError(
                f"CLI session for workspace '{auth.workspace}' does not allow {names}. "
                "Request a write session via MCP or raise the workspace preset at "
                f"{self._config.public_url}/account"
            )
        for check in evaluation.ownership_checks:
            await self._ownership.verify(auth, check)
        return [f.name for f in parsed.fields], evaluation

    async def _authenticate(self, request: Request) -> CliSessionAuth | None:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        return await anyio.to_thread.run_sync(self._store.cli_sessions.authenticate, token.strip())

    async def _read_bounded_body(self, request: Request) -> bytes | None:
        length_header = request.headers.get("content-length")
        if length_header and length_header.isdigit() and int(length_header) > self._max_body_bytes:
            return None
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > self._max_body_bytes:
                return None
            chunks.append(chunk)
        return b"".join(chunks)

    async def _forward(
        self, auth: CliSessionAuth, payload: dict[str, Any], *, large: bool
    ) -> tuple[int, dict[str, Any] | bytes]:
        if large:
            async with self._upload_semaphore:
                return await self._upstream.forward(auth, payload)
        return await self._upstream.forward(auth, payload)


def _decode_json(raw: bytes) -> dict[str, Any] | None:
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _graphql_error(message: str, *, code: str, status: int) -> JSONResponse:
    return JSONResponse(
        {"errors": [{"message": message, "extensions": {"code": code}}]},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


__all__ = ["MAX_LARGE_UPLOADS", "MAX_PROXY_BODY_BYTES", "GraphQLProxy"]

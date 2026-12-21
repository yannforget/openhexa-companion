"""Async HTTP forwarding to OpenHEXA for the GraphQL proxy, with token-rejection tracking."""

import json
from typing import Any

import anyio.to_thread
import httpx2

from openhexa.companion.server.config import Config
from openhexa.companion.server.store import CliSessionAuth, Store

# Seconds to wait for OpenHEXA to answer a proxied GraphQL request.
UPSTREAM_TIMEOUT = 120.0


class UpstreamError(Exception):
    """OpenHEXA could not be reached or returned an unreadable response."""


class UpstreamClient:
    """Sends GraphQL requests to the configured OpenHEXA instance on behalf of a CLI session."""

    def __init__(
        self, config: Config, store: Store, http_transport: httpx2.BaseTransport | None
    ) -> None:
        self._config = config
        self._store = store
        self._http_transport = http_transport
        self._graphql_url = f"{config.openhexa_url}/graphql/"

    async def forward(
        self, auth: CliSessionAuth, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any] | bytes]:
        """Forward a GraphQL JSON payload to OpenHEXA and track token rejection."""
        try:
            async with self._client(auth.openhexa_token) as client:
                response = await client.post(self._graphql_url, json=payload)
        except httpx2.TransportError as err:
            raise UpstreamError(f"Could not reach OpenHEXA: {err}") from err

        if response.status_code == 401:
            await self._record_rejected(auth, True)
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
            await self._record_rejected(auth, True)
        elif response.status_code == 200 and auth.token_rejected:
            await self._record_rejected(auth, False)
        return response.status_code, body

    async def query(
        self, auth: CliSessionAuth, query: str, variables: dict[str, Any]
    ) -> dict[str, Any]:
        """Run a small internal GraphQL lookup against OpenHEXA (used for ownership checks)."""
        status, body = await self.forward(auth, {"query": query, "variables": variables})
        if isinstance(body, bytes):
            try:
                body = json.loads(body)
            except ValueError as err:
                raise UpstreamError(f"OpenHEXA returned HTTP {status} during lookup") from err
        if status != 200 or body.get("errors") or not isinstance(body.get("data"), dict):
            return {}
        return body["data"]

    def _client(self, token: str) -> httpx2.AsyncClient:
        # `http_transport` in tests may be a sync `MockTransport`; run through an async
        # wrapper only when needed.
        transport: httpx2.AsyncBaseTransport | None = None
        if isinstance(self._http_transport, httpx2.AsyncBaseTransport):
            transport = self._http_transport
        elif self._http_transport is not None:
            transport = _SyncTransportAdapter(self._http_transport)
        return httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=UPSTREAM_TIMEOUT,
            transport=transport,
        )

    async def _record_rejected(self, auth: CliSessionAuth, rejected: bool) -> None:
        if auth.token_rejected == rejected:
            return
        await anyio.to_thread.run_sync(
            self._store.grants.set_token_rejected, auth.grant_id, auth.workspace, rejected
        )


class _SyncTransportAdapter(httpx2.AsyncBaseTransport):
    """Lets tests pass one sync `httpx2.BaseTransport` to both library clients and the proxy."""

    def __init__(self, transport: httpx2.BaseTransport) -> None:
        self._transport = transport

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        return await anyio.to_thread.run_sync(self._transport.handle_request, request)

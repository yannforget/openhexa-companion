"""The MCP service through its HTTP interface: OAuth, the connect page and tools."""

import base64
import hashlib
import io
import json
import re
import secrets
import zipfile
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from mcp import Client as MCPClient
from mcp.client.streamable_http import streamable_http_client
from mcp_types import CallToolResult, TextContent

from openhexa.companion import Client
from openhexa.companion.server.app import build_app
from openhexa.companion.server.config import Config
from openhexa.companion.server.store import Store

PUBLIC_URL = "https://companion.test"
# Small dataset of the demo workspace, read by the end-to-end test.
DEMO_DATASET = "demo-monthly-sales-parquet"
REDIRECT_URI = "https://client.test/callback"
# Tokens the fake OpenHEXA accepts: the user they belong to and the workspaces they open.
FAKE_TOKENS = {
    "alice-cases": ("alice", {"cases"}),
    "alice-stock": ("alice", {"stock"}),
    "bob-stock": ("bob", {"stock"}),
}


# Files of the latest version, v1, of dataset `stats` of `cases` in the fake OpenHEXA. Its
# README is too long to return whole. The older version, v0, has only `stats.csv`.
README = "# District statistics\n\n" + "Cases by district. " * 1500
VERSION_FILES = {"README.md": README.encode(), "stats.csv": b"district,cases\nd0,0\n"}
VERSION_ID = "6f1d2c1e-8c4b-4f6e-9a57-0d1f3b0b6a11"
OLD_VERSION_ID = "2b9e4a70-5d1c-4c3e-8f6a-7e0d9c8b1a22"
STORAGE_HOST = "storage.test"
# The only run of the fake OpenHEXA, of pipeline `etl` in `cases`, with a secret parameter.
RUN_ID = "0b3c0a52-3f4e-4d8c-9a0e-5c1b7e2d9f10"
PIPELINE_VERSION_ID = "9a7e6b2c-1d3f-4e5a-8b9c-0d1e2f3a4b5c"
RUN_LOGS = "".join(f"line {i}\n" for i in range(1000))
# Source of that version: too long to return at once, because of `data.txt`.
PIPELINE_SOURCE = {
    "pipeline.py": "from openhexa.sdk import pipeline\n\n\n@pipeline('etl')\ndef etl(): ...\n",
    "data.txt": "".join(f"row {i:05}\n" for i in range(6000)),
    "logo.png": b"\x89PNG\r\n\x1a\n\xff",
}


def _source_archive() -> str:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in PIPELINE_SOURCE.items():
            archive.writestr(path, content)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def fake_openhexa(revoked: set[str]) -> httpx2.MockTransport:
    """An OpenHEXA instance that knows the users and workspaces of `FAKE_TOKENS`."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == STORAGE_HOST:
            return _storage(request)
        token = request.headers["Authorization"].removeprefix("Bearer ")
        if token not in FAKE_TOKENS or token in revoked:
            return httpx2.Response(401)
        user, workspaces = FAKE_TOKENS[token]
        body = json.loads(request.content)
        if "me {" in body["query"]:
            return _data({"me": {"user": {"id": user, "email": f"{user}@example.org"}}})
        if "query Catalog" in body["query"]:
            return _catalog(body, workspaces)
        if "datasetLinkBySlug" in body["query"]:
            return _data({"datasetLinkBySlug": _dataset(body["variables"], workspaces)})
        if "pipelineRun(" in body["query"] or "pipelineVersion(" in body["query"]:
            return _data(_pipeline_object(body, workspaces))
        if "pipelineByCode(" in body["query"]:
            return _data(_pipeline_by_code(body, workspaces))
        if "executeSQL(" in body["query"]:
            return _data(_sql(body))
        if "WorkspaceFiles(" in body["query"] or "WorkspaceFile(" in body["query"]:
            return _data(_workspace_files(body, workspaces))
        if "connectionBySlug(" in body["query"]:
            slug = body["variables"]["slug"]
            conn = (
                {
                    "slug": "dhis2",
                    "name": "DHIS2",
                    "type": "DHIS2",
                    "description": "",
                    "fields": [
                        {"code": "url", "secret": False, "value": "https://dhis2.test"},
                        {"code": "password", "secret": True, "value": "top-secret"},
                    ],
                }
                if "cases" in workspaces and slug == "dhis2"
                else None
            )
            return _data({"connectionBySlug": conn})
        if "prepareObjectDownload(" in body["query"]:
            key = body["variables"]["input"]["objectKey"]
            return _data(
                {
                    "prepareObjectDownload": {
                        "success": True,
                        "errors": [],
                        "downloadUrl": f"https://{STORAGE_HOST}/ws/{key}",
                    }
                }
            )
        slug = body["variables"]["workspace"]
        return _data({"workspace": _workspace(slug, f"# {slug}") if slug in workspaces else None})

    return httpx2.MockTransport(handle)


def _workspace(slug: str, homepage: str) -> dict[str, Any]:
    return {
        "slug": slug,
        "name": slug.title(),
        "description": homepage,
        "configuration": {"SECRET": "hidden"},
        "dockerImage": None,
    }


def _catalog(body: Mapping[str, Any], workspaces: set[str]) -> httpx2.Response:
    """List dataset `stats` and pipeline `etl` of `cases`; its database is unavailable."""
    if "database" in body["query"]:
        return httpx2.Response(200, json={"errors": [{"message": "database unavailable"}]})
    if "cases" not in workspaces:
        return _data({"workspace": None, "pipelines": {"items": []}, "webapps": {"items": []}})
    dataset = {
        "id": "dataset-id",
        "slug": "stats",
        "name": "District statistics",
        "description": "Monthly malaria cases by district.",
        "updatedAt": "2026-11-01T10:00:00+00:00",
        "workspace": {"slug": "cases"},
    }
    pipeline = {
        "id": "pipeline-id",
        "code": "etl",
        "name": "ETL",
        "description": "Loads cases from DHIS2.",
        "tags": [{"name": "malaria"}],
        "updatedAt": None,
    }
    return _data(
        {
            "workspace": {"slug": "cases", "datasets": {"items": [{"dataset": dataset}]}},
            "pipelines": {"items": [pipeline]},
            "webapps": {"items": []},
        }
    )


def _dataset(variables: Mapping[str, Any], workspaces: set[str]) -> dict[str, Any] | None:
    """The `stats` dataset with every field the library's dataset queries select."""
    if "cases" not in workspaces or (variables["owner"], variables["slug"]) != ("cases", "stats"):
        return None
    versions = [
        _dataset_version(VERSION_ID, "v1", list(VERSION_FILES), variables),
        _dataset_version(OLD_VERSION_ID, "v0", ["stats.csv"], variables),
    ]
    return {
        "dataset": {
            "id": "dataset-id",
            "slug": "stats",
            "workspace": {"slug": "cases"},
            "targetId": "dataset-id",
            "name": "District statistics",
            "description": None,
            "attributes": [],
            "latestVersion": versions[0],
            "version": next((v for v in versions if v["id"] == variables.get("version")), None),
            "versions": {"totalPages": 1, "items": versions},
        }
    }


def _dataset_version(
    version_id: str, name: str, paths: list[str], variables: Mapping[str, Any]
) -> dict[str, Any]:
    """A version of `stats` holding `paths`, read from `VERSION_FILES`."""

    def file(path: str) -> dict[str, Any]:
        return {
            "id": f"{name}-{path}",
            "uri": f"dataset-id/{version_id}/{path}",
            "size": len(VERSION_FILES[path]),
            "contentType": "text/plain",
            "downloadUrl": f"https://{STORAGE_HOST}/{name}/{path}?signature=s",
        }

    page, per_page = variables.get("page", 1), variables.get("perPage", len(paths))
    return {
        "id": version_id,
        "name": name,
        "changelog": None,
        "createdAt": "2026-11-01T10:00:00+00:00",
        "fileByName": file(variables["path"]) if variables.get("path") in paths else None,
        "files": {
            "totalItems": len(paths),
            "totalPages": -(-len(paths) // per_page),
            "items": [file(p) for p in paths[(page - 1) * per_page : page * per_page]],
        },
    }


WORKSPACE_FILES = {
    "docs/index.md": b"# Workspace docs\n\nNotes.\n",
    "docs/big.txt": b"a" * 60_000,
    "docs/bin.dat": b"\x00\x01\x02\xff",
}


def _storage(request: httpx2.Request) -> httpx2.Response:
    """Serve a file from `VERSION_FILES` or `WORKSPACE_FILES`, honoring byte ranges."""
    path = request.url.path.lstrip("/")
    if path.startswith("ws/"):
        content = WORKSPACE_FILES[path.removeprefix("ws/")]
    else:
        content = VERSION_FILES[path.rsplit("/", 1)[-1]]
    if "Range" not in request.headers:
        return httpx2.Response(200, content=iter([content]))
    start, _, end = request.headers["Range"].removeprefix("bytes=").partition("-")
    return httpx2.Response(206, content=iter([content[int(start) : int(end) + 1 if end else None]]))


def _pipeline_object(body: Mapping[str, Any], workspaces: set[str]) -> dict[str, Any]:
    """Answer the library's run and pipeline version queries with the run `RUN_ID`."""
    pipeline = {"code": "etl", "workspace": {"slug": "cases"}}
    if "pipelineVersion(" in body["query"]:
        found = "cases" in workspaces and body["variables"]["id"] == PIPELINE_VERSION_ID
        return {"pipelineVersion": _pipeline_version() if found else None}
    if "cases" not in workspaces or body["variables"]["id"] != RUN_ID:
        return {"pipelineRun": None}
    return {
        "pipelineRun": {
            **_run("failed", {"year": 2025, "api_key": "run-secret"}),
            "logs": RUN_LOGS,
            "messages": [],
            "outputs": [],
            "datasetVersions": [
                {"id": VERSION_ID, "name": "v1", "dataset": pipeline | {"slug": "stats"}}
            ],
        }
    }


def _pipeline_by_code(body: Mapping[str, Any], workspaces: set[str]) -> dict[str, Any]:
    """Answer `pipelineByCode` for pipeline `etl` in `cases`."""
    if "cases" not in workspaces or body["variables"]["code"] != "etl":
        return {"pipelineByCode": None}
    return {
        "pipelineByCode": {
            "id": "pipeline-id",
            "code": "etl",
            "name": "ETL",
            "description": "",
            "type": "zipFile",
            "schedule": None,
            "currentVersion": _pipeline_version(),
            "versions": {"totalPages": 1, "items": [_pipeline_version()]},
        }
    }


def _pipeline_version() -> dict[str, Any]:
    """The only version of pipeline `etl`, with a secret parameter `api_key`."""
    return {
        "id": PIPELINE_VERSION_ID,
        "name": None,
        "versionNumber": 1,
        "description": None,
        "createdAt": "2026-11-01T10:00:00+00:00",
        "timeout": None,
        "config": {"api_key": "configured-secret"},
        "zipfile": _source_archive(),
        "parameters": [
            {
                "code": code,
                "name": code,
                "type": kind,
                "required": True,
                "multiple": False,
                "default": None,
                "choices": None,
                "help": None,
            }
            for code, kind in (("year", "int"), ("api_key", "secret"))
        ],
        "pipeline": {"code": "etl", "workspace": {"slug": "cases"}},
    }


def _run(status: str, config: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": RUN_ID,
        "status": status,
        "executionDate": "2026-11-02T10:00:00+00:00",
        "duration": 12,
        "triggerMode": "manual",
        "progress": 100,
        "config": config,
        "user": None,
        "timeout": 3600,
        "stoppedBy": None,
        "version": {"id": PIPELINE_VERSION_ID, "name": None, "versionNumber": 1},
        "pipeline": {"code": "etl", "workspace": {"slug": "cases"}},
    }


def _workspace_files(body: Mapping[str, Any], workspaces: set[str]) -> dict[str, Any]:
    if "cases" not in workspaces:
        return {"workspace": None}
    variables = body["variables"]
    if "WorkspaceFiles(" in body["query"]:
        prefix = variables.get("prefix") or ""
        items = [
            {
                "key": key,
                "type": "file",
                "size": len(content),
                "updatedAt": "2026-11-01T10:00:00+00:00",
            }
            for key, content in WORKSPACE_FILES.items()
            if key.startswith(prefix)
        ]
        return {"workspace": {"bucket": {"objects": {"hasNextPage": False, "items": items}}}}
    key = variables["key"]
    if key in WORKSPACE_FILES:
        obj: dict[str, Any] | None = {
            "key": key,
            "type": "file",
            "size": len(WORKSPACE_FILES[key]),
            "updatedAt": "2026-11-01T10:00:00+00:00",
        }
    elif key == "docs/":
        obj = {"key": "docs/", "type": "directory", "size": 0, "updatedAt": None}
    else:
        obj = None
    return {"workspace": {"bucket": {"object": obj}}}


def _sql(body: Mapping[str, Any]) -> dict[str, Any]:
    """Answer a query with `maxRows` rows of 200 characters, the first one of 600."""
    rows = [
        {"n": i, "label": "x" * (600 if i == 0 else 200)}
        for i in range(body["variables"]["maxRows"])
    ]
    result = {
        "success": True,
        "errors": [],
        "errorMessage": None,
        "columns": ["n", "label"],
        "rows": rows,
        "truncated": True,
        "durationMs": 3,
    }
    return {"workspace": {"database": {"executeSQL": result}}}


def _data(data: Mapping[str, Any]) -> httpx2.Response:
    return httpx2.Response(200, json={"data": data})


@dataclass
class Service:
    """A running companion and an HTTP client for it."""

    http: httpx2.AsyncClient
    app: Any
    revoked: set[str]


@asynccontextmanager
async def running_service(
    openhexa_url: str = "https://openhexa.test",
    transport: httpx2.BaseTransport | None = None,
    *,
    dist_dir: Path | None = None,
) -> AsyncGenerator[Service]:
    revoked: set[str] = set()
    config = Config(
        public_url=PUBLIC_URL,
        openhexa_url=openhexa_url,
        secret_key="s" * 32,
        database=":memory:",
    )
    store = Store(config.database, config.fernet_key())
    app = build_app(config, store, transport or fake_openhexa(revoked), dist_dir=dist_dir)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app), base_url=PUBLIC_URL, timeout=10
            ) as http,
        ):
            yield Service(http, app, revoked)
    finally:
        store.close()


@dataclass
class Registration:
    client_id: str
    client_secret: str


async def register(http: httpx2.AsyncClient) -> Registration:
    response = await http.post(
        "/register", json={"redirect_uris": [REDIRECT_URI], "client_name": "Test Client"}
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return Registration(body["client_id"], body["client_secret"])


async def authorize(http: httpx2.AsyncClient, client: Registration) -> tuple[str, str]:
    """Start authorization and return the connect page URL and the PKCE verifier."""
    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    response = await http.get(
        "/authorize",
        params={
            "client_id": client.client_id,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "code_challenge": challenge.decode().rstrip("="),
            "code_challenge_method": "S256",
            "state": "xyz",
            "resource": f"{PUBLIC_URL}/mcp",
        },
    )
    assert response.status_code == 302, response.text
    return response.headers["location"], verifier


async def submit_connect(
    http: httpx2.AsyncClient,
    connect_url: str,
    workspaces: list[tuple[str, str]],
    *,
    preset: str = "write",
) -> httpx2.Response:
    """Fetch pending connect info and submit `(slug, token)` rows to `/api/connect`."""
    request_id = parse_qs(urlsplit(connect_url).query)["request"][0]
    info = await http.get("/api/connect", params={"request": request_id})
    assert info.status_code == 200, info.text
    return await http.post(
        "/api/connect",
        headers={"Origin": PUBLIC_URL},
        json={
            "request": request_id,
            "action": "connect",
            "workspaces": [
                {"slug": slug, "token": token, "preset": preset} for slug, token in workspaces
            ],
        },
    )


async def exchange(
    http: httpx2.AsyncClient, client: Registration, code: str, verifier: str
) -> httpx2.Response:
    return await http.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
            "client_id": client.client_id,
            "client_secret": client.client_secret,
        },
    )


async def connect(
    http: httpx2.AsyncClient,
    workspaces: list[tuple[str, str]],
    *,
    preset: str = "write",
) -> tuple[Registration, dict[str, Any]]:
    """Run the whole authorization flow and return the client and its tokens."""
    client = await register(http)
    connect_url, verifier = await authorize(http, client)
    response = await submit_connect(http, connect_url, workspaces, preset=preset)
    assert response.status_code == 200, response.text
    query = parse_qs(urlsplit(response.json()["redirect_url"]).query)
    metadata = (await http.get("/.well-known/oauth-authorization-server")).json()
    assert query["iss"] == [metadata["issuer"]]
    assert query["state"] == ["xyz"]
    code = query["code"][0]
    tokens = await exchange(http, client, code, verifier)
    assert tokens.status_code == 200, tokens.text
    return client, tokens.json()


@asynccontextmanager
async def mcp_session(service: Service, access_token: str) -> AsyncGenerator[MCPClient]:
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(service.app),
        headers={"Authorization": f"Bearer {access_token}"},
    )
    async with (
        http,
        MCPClient(streamable_http_client(f"{PUBLIC_URL}/mcp", http_client=http)) as mcp,
    ):
        yield mcp


async def mcp_status(service: Service, access_token: str) -> int:
    """Status of an MCP request made with `access_token`."""
    response = await service.http.post(
        "/mcp",
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    return response.status_code


def text(result: CallToolResult) -> str:
    return "\n".join(block.text for block in result.content if isinstance(block, TextContent))


@pytest.mark.anyio
async def test_connect_and_call_tools():
    async with running_service() as service:
        client, tokens = await connect(
            service.http, [("cases", "alice-cases"), ("stock", "alice-stock")]
        )

        async with mcp_session(service, tokens["access_token"]) as mcp:
            names = [tool.name for tool in (await mcp.list_tools()).tools]
            instructions = mcp.instructions
            listed = await mcp.call_tool("openhexa_list_workspaces", {})
            workspace = await mcp.call_tool("openhexa_get_workspace", {"workspace": "stock"})

        assert names[:2] == ["openhexa_list_workspaces", "openhexa_get_workspace"]
        assert instructions is not None
        assert "OpenHEXA Companion" in instructions.splitlines()[0]
        assert "releases/latest" in instructions
        assert [ws["workspace"] for ws in listed.structured_content["workspaces"]] == [
            "cases",
            "stock",
        ]
        assert workspace.structured_content["homepage"] == "# stock"
        assert "SECRET" not in json.dumps(workspace.structured_content)

        refreshed = await service.http.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "client_id": client.client_id,
                "client_secret": client.client_secret,
            },
        )
        assert refreshed.status_code == 200, refreshed.text
        assert await mcp_status(service, tokens["access_token"]) == 401
        assert await mcp_status(service, refreshed.json()["access_token"]) == 200

        await service.http.post(
            "/revoke",
            data={
                "token": refreshed.json()["refresh_token"],
                "client_id": client.client_id,
                "client_secret": client.client_secret,
            },
        )
        assert await mcp_status(service, refreshed.json()["access_token"]) == 401


@pytest.mark.anyio
async def test_reused_code_revokes_the_grant():
    async with running_service() as service:
        client = await register(service.http)
        connect_url, verifier = await authorize(service.http, client)
        response = await submit_connect(service.http, connect_url, [("cases", "alice-cases")])
        code = parse_qs(urlsplit(response.json()["redirect_url"]).query)["code"][0]

        first = await exchange(service.http, client, code, verifier)
        second = await exchange(service.http, client, code, verifier)

        assert first.status_code == 200
        assert second.json()["error"] == "invalid_grant"
        assert await mcp_status(service, first.json()["access_token"]) == 401


@pytest.mark.anyio
async def test_wrong_pkce_verifier_is_rejected():
    async with running_service() as service:
        client = await register(service.http)
        connect_url, _verifier = await authorize(service.http, client)
        response = await submit_connect(service.http, connect_url, [("cases", "alice-cases")])
        code = parse_qs(urlsplit(response.json()["redirect_url"]).query)["code"][0]

        result = await exchange(service.http, client, code, secrets.token_urlsafe(32))

        assert result.json()["error"] == "invalid_grant"


@pytest.mark.anyio
async def test_connect_api_rejects_bad_submissions():
    async with running_service() as service:
        client = await register(service.http)
        connect_url, _verifier = await authorize(service.http, client)
        request_id = parse_qs(urlsplit(connect_url).query)["request"][0]

        unknown = await service.http.get("/api/connect", params={"request": "unknown"})
        cross_origin = await service.http.post(
            "/api/connect",
            headers={"Origin": "https://evil.test"},
            json={"request": request_id, "action": "connect", "workspaces": []},
        )
        mixed = await submit_connect(
            service.http, connect_url, [("cases", "alice-cases"), ("stock", "bob-stock")]
        )
        wrong = await submit_connect(service.http, connect_url, [("stock", "alice-cases")])
        spa = await service.http.get("/connect?request=unknown")

        assert unknown.status_code == 404
        assert cross_origin.status_code == 403
        assert mixed.status_code == 400
        assert "belongs to a different OpenHEXA user" in mixed.json()["error"]
        assert wrong.status_code == 400
        assert "Workspace 'stock' was not found" in wrong.json()["error"]
        assert "alice-cases" not in mixed.text + wrong.text
        assert spa.headers["X-Frame-Options"] == "DENY"
        assert "script-src 'self';" in spa.headers["Content-Security-Policy"]


@pytest.mark.anyio
async def test_spa_serves_built_frontend_assets(tmp_path: Path):
    # Mirror every public asset from `frontend/public/` plus a hashed Vite bundle so
    # the test catches unrouted static files without requiring `npm run build` in CI.
    public_dir = Path(__file__).resolve().parents[1] / "frontend" / "public"
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    public_files = sorted(p for p in public_dir.iterdir() if p.is_file())
    for src in public_files:
        (dist / src.name).write_bytes(src.read_bytes())
    (dist / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (dist / "assets" / "app.css").write_text("body {}", encoding="utf-8")
    links = "\n".join(f'<link href="/{p.name}" />' for p in public_files)
    (dist / "index.html").write_text(
        f"<!doctype html><html><head>{links}"
        '<script type="module" src="/assets/app.js"></script>'
        '<link rel="stylesheet" href="/assets/app.css" />'
        "</head><body></body></html>",
        encoding="utf-8",
    )

    async with running_service(dist_dir=dist) as service:
        page = await service.http.get("/account")
        assert page.status_code == 200, page.text
        assets = re.findall(r'(?:href|src)="(/[^"?]+)"', page.text)
        responses = [await service.http.get(path) for path in assets]
        unknown = [
            await service.http.get("/unknown", headers={"Accept": accept})
            for accept in ("text/html", "application/json")
        ]

    assert sorted(assets) == sorted(
        [*(f"/{p.name}" for p in public_files), "/assets/app.js", "/assets/app.css"]
    )
    assert all(response.status_code == 200 for response in responses)
    # Browsers get the web UI at unknown addresses, which shows its own message.
    assert [response.status_code for response in unknown] == [404, 404]
    assert [response.text == page.text for response in unknown] == [True, False]

    async with running_service(dist_dir=tmp_path / "missing") as service:
        missing = await service.http.get("/account")
        assert missing.status_code == 503


@pytest.mark.anyio
async def test_tool_errors_explain_what_to_do():
    async with running_service() as service:
        _client, tokens = await connect(service.http, [("cases", "alice-cases")])
        service.revoked.add("alice-cases")

        async with mcp_session(service, tokens["access_token"]) as mcp:
            unknown = await mcp.call_tool("openhexa_get_workspace", {"workspace": "stock"})
            rejected = await mcp.call_tool("openhexa_get_workspace", {"workspace": "cases"})
            listed = await mcp.call_tool("openhexa_list_workspaces", {})

        assert unknown.is_error
        assert "Connected workspaces: 'cases'" in text(unknown)
        assert rejected.is_error
        assert f"{PUBLIC_URL}/account" in text(rejected)
        assert listed.structured_content["workspaces"][0]["token_rejected"] is True


@pytest.mark.anyio
async def test_file_urls_point_to_storage():
    async with running_service() as service:
        _client, tokens = await connect(service.http, [("cases", "alice-cases")])
        async with mcp_session(service, tokens["access_token"]) as mcp:
            args = {"workspace": "cases", "dataset": "stats"}
            every = await mcp.call_tool("openhexa_get_dataset_file_urls", args)
            some = await mcp.call_tool(
                "openhexa_get_dataset_file_urls",
                {**args, "version": "v0", "paths": ["stats.csv"]},
            )
            cut = await mcp.call_tool("openhexa_get_dataset_file_urls", {**args, "limit": 1})

    info = every.structured_content
    assert list(info["urls"]) == ["README.md", "stats.csv"]
    assert info["urls"]["stats.csv"].startswith(f"https://{STORAGE_HOST}/v1/")
    assert (info["host"], info["version_id"], info["total_files"]) == (STORAGE_HOST, VERSION_ID, 2)
    assert info["note"] is None
    assert some.structured_content["version_id"] == OLD_VERSION_ID
    assert list(some.structured_content["urls"]) == ["stats.csv"]
    assert list(cut.structured_content["urls"]) == ["README.md"]
    assert cut.structured_content["total_files"] == 2
    assert "Showing 1 of 2 files" in cut.structured_content["note"]
    assert "alice-cases" not in text(every)


@pytest.mark.anyio
async def test_dataset_comes_with_the_readme_of_a_version():
    async with running_service() as service:
        _client, tokens = await connect(service.http, [("cases", "alice-cases")])
        async with mcp_session(service, tokens["access_token"]) as mcp:
            args = {"workspace": "cases", "dataset": "stats"}
            latest = await mcp.call_tool("openhexa_get_dataset", args)
            older = await mcp.call_tool("openhexa_get_dataset", {**args, "version": OLD_VERSION_ID})
            unknown = await mcp.call_tool("openhexa_get_dataset", {**args, "version": "v9"})

    assert not latest.is_error, text(latest)
    readme = latest.structured_content["readme"]
    assert readme.startswith("# District statistics")
    assert len(readme) == 20_000
    assert "openhexa_get_dataset_file_urls" in latest.structured_content["note"]
    assert older.structured_content["readme"] is None
    assert older.structured_content["note"] is None
    assert unknown.is_error
    assert "'v1', 'v0'" in text(unknown)


@pytest.mark.anyio
async def test_runs_hide_secrets_and_page_logs():
    async with running_service() as service:
        _client, tokens = await connect(service.http, [("cases", "alice-cases")])
        async with mcp_session(service, tokens["access_token"]) as mcp:
            run = await mcp.call_tool(
                "openhexa_get_pipeline_run", {"workspace": "cases", "run": RUN_ID}
            )
            tail = await mcp.call_tool(
                "openhexa_get_pipeline_run_logs",
                {"workspace": "cases", "run": RUN_ID, "length": 100},
            )
            start = tail.structured_content["offset"] - 100
            earlier = await mcp.call_tool(
                "openhexa_get_pipeline_run_logs",
                {"workspace": "cases", "run": RUN_ID, "offset": start, "length": 100},
            )

        info = run.structured_content
        assert info["timeout"] == 3600
        assert info["parameters"] == {"year": 2025, "api_key": "<secret>"}
        assert "run-secret" not in text(run)
        assert info["published_dataset_versions"][0]["version_id"] == VERSION_ID
        assert tail.structured_content["logs"] == RUN_LOGS[-100:]
        assert f"offset={start}" in tail.structured_content["note"]
        assert earlier.structured_content["logs"] == RUN_LOGS[start : start + 100]


@pytest.mark.anyio
async def test_pipeline_source_is_read_by_file():
    args = {"workspace": "cases", "pipeline": "etl", "version": PIPELINE_VERSION_ID}
    async with running_service() as service:
        _client, tokens = await connect(service.http, [("cases", "alice-cases")])
        async with mcp_session(service, tokens["access_token"]) as mcp:
            listed = await mcp.call_tool("openhexa_get_pipeline_source", args)
            code = await mcp.call_tool(
                "openhexa_get_pipeline_source", {**args, "path": "pipeline.py"}
            )
            missing = await mcp.call_tool(
                "openhexa_get_pipeline_source", {**args, "path": "main.py"}
            )

    assert listed.structured_content["version"] == "v1"
    assert [f["content"] for f in listed.structured_content["files"]] == [None, None, None]
    assert "path" in listed.structured_content["note"]
    [source] = code.structured_content["files"]
    assert source["content"] == PIPELINE_SOURCE["pipeline.py"]
    assert missing.is_error
    assert "'pipeline.py'" in text(missing)


@pytest.mark.anyio
async def test_account_api_exposes_config_and_redirects_root():
    async with running_service() as service:
        home = await service.http.get("/")
        account = await service.http.get("/api/account")

    assert home.status_code == 307
    assert home.headers["Location"] == f"{PUBLIC_URL}/account"
    assert account.status_code == 200
    body = account.json()
    assert body["config"]["mcp_url"] == f"{PUBLIC_URL}/mcp"
    assert body["session"] is None
    assert [p["id"] for p in body["presets"]] == ["read_only", "write"]
    assert body["default_preset"] == "read_only"


@pytest.mark.anyio
async def test_cli_session_tools_and_account_revocation():
    async with running_service() as service:
        _client, tokens = await connect(service.http, [("cases", "alice-cases")])
        http = service.http
        origin = {"Origin": PUBLIC_URL}

        async with mcp_session(service, tokens["access_token"]) as mcp:
            read_sess = await mcp.call_tool("openhexa_create_cli_session", {"workspace": "cases"})
            write_sess = await mcp.call_tool(
                "openhexa_request_cli_write_session",
                {
                    "workspace": "cases",
                    "reason": "Publish dataset",
                },
            )

        assert not read_sess.is_error, text(read_sess)
        assert read_sess.structured_content["level"] == "read_only"
        assert not write_sess.is_error, text(write_sess)
        assert write_sess.structured_content["level"] == "write"

        cli_token = read_sess.structured_content["token"]
        cli_session_id = read_sess.structured_content["session_id"]
        proxied = await http.post(
            "/graphql/",
            headers={"Authorization": f"Bearer {cli_token}"},
            json={
                "query": "query ($workspace: String!) { workspace(slug: $workspace) { slug } }",
                "variables": {"workspace": "cases"},
            },
        )
        assert proxied.status_code == 200
        assert proxied.json()["data"]["workspace"]["slug"] == "cases"

        signed_in = await http.post(
            "/api/account/workspaces",
            headers=origin,
            json={"slug": "cases", "token": "alice-cases"},
        )
        assert len(signed_in.json()["cli_sessions"]) == 2
        revoked = await http.delete(f"/api/account/cli-sessions/{cli_session_id}", headers=origin)
        assert revoked.status_code == 200
        assert len(revoked.json()["cli_sessions"]) == 1
        after_revoke = await http.post(
            "/graphql/",
            headers={"Authorization": f"Bearer {cli_token}"},
            json={"query": 'query { workspace(slug: "cases") { slug } }'},
        )
        assert after_revoke.status_code == 401


@pytest.mark.anyio
async def test_account_api_manages_presets_and_isolation():
    async with running_service() as service:
        _client, tokens = await connect(service.http, [("cases", "alice-cases")])
        _other, other_tokens = await connect(service.http, [("cases", "alice-cases")])
        http = service.http
        origin = {"Origin": PUBLIC_URL}

        # Completing /connect already signed the browser in as Alice.
        assert (await http.get("/api/account")).json()["session"] == {
            "user_email": "alice@example.org"
        }
        http.cookies.clear()

        cross_origin = await http.post(
            "/api/account/logout", headers={"Origin": "https://evil.test"}
        )
        signed_out = await http.delete("/api/account/workspaces/cases", headers=origin)
        assert cross_origin.status_code == 403
        assert signed_out.status_code == 401

        signed_in = await http.post(
            "/api/account/workspaces",
            headers=origin,
            json={"slug": "stock", "token": "alice-stock"},
        )
        state = signed_in.json()
        assert state["session"] == {"user_email": "alice@example.org"}
        newest, oldest = [g["id"] for g in state["grants"]]
        assert state["grants"][0]["workspaces"] == {"cases": "write"}

        # Give the oldest client `stock` (read_only) instead of `cases`.
        updated = await http.put(
            f"/api/account/grants/{oldest}/workspaces",
            headers=origin,
            json={"workspaces": {"cases": None, "stock": "read_only"}},
        )
        assert updated.status_code == 200
        async with mcp_session(service, tokens["access_token"]) as mcp:
            listed = await mcp.call_tool("openhexa_list_workspaces", {})
            denied = await mcp.call_tool(
                "openhexa_request_cli_write_session",
                {"workspace": "stock", "reason": "Edit docs"},
            )
        assert [ws["workspace"] for ws in listed.structured_content["workspaces"]] == ["stock"]
        assert listed.structured_content["workspaces"][0]["level"] == "read_only"
        assert denied.is_error
        assert "read_only" in text(denied)

        # Forget `stock` and disconnect `newest`
        await http.delete("/api/account/workspaces/stock", headers=origin)
        await http.delete(f"/api/account/grants/{newest}", headers=origin)
        async with mcp_session(service, tokens["access_token"]) as mcp:
            forgotten = await mcp.call_tool("openhexa_list_workspaces", {})
        assert forgotten.structured_content["workspaces"] == []
        assert await mcp_status(service, other_tokens["access_token"]) == 401

        # Bob's token is refused while Alice is signed in, without being saved.
        refused = await http.post(
            "/api/account/workspaces",
            headers=origin,
            json={"slug": "stock", "token": "bob-stock"},
        )
        assert refused.status_code == 400
        assert "different OpenHEXA user" in refused.json()["error"]
        assert (await http.get("/api/account")).json()["session"] == {
            "user_email": "alice@example.org"
        }
        await http.post("/api/account/logout", headers=origin)

        # It then signs the browser in as Bob, who cannot see or touch Alice's grants.
        bob = await http.post(
            "/api/account/workspaces",
            headers=origin,
            json={"slug": "stock", "token": "bob-stock"},
        )
        assert bob.json()["session"] == {"user_email": "bob@example.org"}
        assert bob.json()["workspaces"] == [
            {"slug": "stock", "name": "Stock", "token_rejected": False}
        ]
        assert bob.json()["grants"] == []
        assert "alice-stock" not in bob.text
        await http.delete(f"/api/account/grants/{oldest}", headers=origin)
        assert await mcp_status(service, tokens["access_token"]) == 200

        out = await http.post("/api/account/logout", headers=origin)
        assert out.json()["session"] is None


@pytest.mark.anyio
async def test_workspace_file_tools():
    async with running_service() as service:
        _client, tokens = await connect(service.http, [("cases", "alice-cases")])
        async with mcp_session(service, tokens["access_token"]) as mcp:
            listed = await mcp.call_tool(
                "openhexa_list_files", {"workspace": "cases", "directory": "docs"}
            )
            doc = await mcp.call_tool(
                "openhexa_read_file", {"workspace": "cases", "path": "docs/index.md"}
            )
            big = await mcp.call_tool(
                "openhexa_read_file", {"workspace": "cases", "path": "docs/big.txt"}
            )
            binary = await mcp.call_tool(
                "openhexa_read_file", {"workspace": "cases", "path": "docs/bin.dat"}
            )
            folder = await mcp.call_tool(
                "openhexa_read_file", {"workspace": "cases", "path": "docs"}
            )

        assert not listed.is_error, text(listed)
        assert {f["path"] for f in listed.structured_content["files"]} == set(WORKSPACE_FILES)
        assert doc.structured_content["content"] == "# Workspace docs\n\nNotes.\n"
        assert not doc.structured_content["truncated"]
        assert big.structured_content["truncated"]
        assert len(big.structured_content["content"]) == 50_000
        assert "50000 of 60000" in big.structured_content["note"]
        assert binary.is_error
        assert "binary" in text(binary)
        assert folder.is_error
        assert "directory" in text(folder)


@pytest.mark.anyio
async def test_sql_tools():
    async with running_service() as service:
        _client, tokens = await connect(service.http, [("cases", "alice-cases")])
        async with mcp_session(service, tokens["access_token"]) as mcp:
            few = await mcp.call_tool(
                "openhexa_query_database", {"workspace": "cases", "sql": "select", "max_rows": 2}
            )
            many = await mcp.call_tool(
                "openhexa_query_database",
                {"workspace": "cases", "sql": "select", "max_rows": 1000},
            )

        assert few.structured_content["rows"][0][1].endswith("…[cut]")
        assert len(few.structured_content["rows"][0][1]) < 600
        assert "this result is incomplete" in few.structured_content["note"]
        assert many.structured_content["truncated"]
        assert 0 < many.structured_content["row_count"] < 1000
        assert "the result was too large" in many.structured_content["note"]


@pytest.mark.anyio
async def test_search_finds_items_for_the_read_tools():
    async with running_service() as service:
        _client, tokens = await connect(service.http, [("cases", "alice-cases")])
        async with mcp_session(service, tokens["access_token"]) as mcp:
            found = await mcp.call_tool(
                "openhexa_search", {"workspace": "cases", "query": "malaria district", "limit": 1}
            )
            hits = found.structured_content["hits"]
            dataset = await mcp.call_tool(
                "openhexa_get_dataset", {"workspace": "cases", "dataset": hits[0]["reference"]}
            )
            pipeline = await mcp.call_tool(
                "openhexa_get_pipeline", {"workspace": "cases", "pipeline": "etl"}
            )

        assert not found.is_error, text(found)
        assert hits[0]["type"] == "dataset"
        assert hits[0]["extract"] == "Monthly malaria cases by district."
        assert found.structured_content["matches"] == {
            "dataset": 1,
            "pipeline": 1,
            "webapp": 0,
            "query": 0,
            "table": 0,
        }
        assert "Could not search tables" in found.structured_content["note"]
        assert "Showing 1 of 2 matches" in found.structured_content["note"]
        assert not dataset.is_error, text(dataset)
        assert dataset.structured_content["versions"][0]["version_id"] == VERSION_ID
        assert dataset.structured_content["total_versions"] == 2
        assert pipeline.structured_content["pipeline"] == "etl"
        assert pipeline.structured_content["selected_version"]["version"] == "v1"


@pytest.mark.workspace
@pytest.mark.anyio
async def test_end_to_end_with_demo_workspace(demo_env: dict[str, str]):
    env = demo_env
    async with running_service(env["OPENHEXA_URL"], httpx2.HTTPTransport()) as service:
        _client, tokens = await connect(
            service.http, [(env["OPENHEXA_WORKSPACE"], env["OPENHEXA_TOKEN"])]
        )

        async with mcp_session(service, tokens["access_token"]) as mcp:
            listed = await mcp.call_tool("openhexa_list_workspaces", {})
            workspace = await mcp.call_tool(
                "openhexa_get_workspace", {"workspace": env["OPENHEXA_WORKSPACE"]}
            )
            datasets = await mcp.call_tool(
                "openhexa_list_datasets", {"workspace": env["OPENHEXA_WORKSPACE"]}
            )
            files = await mcp.call_tool(
                "openhexa_list_dataset_files",
                {"workspace": env["OPENHEXA_WORKSPACE"], "dataset": DEMO_DATASET},
            )
            path = files.structured_content["files"][0]["path"]
            file_urls = await mcp.call_tool(
                "openhexa_get_dataset_file_urls",
                {"workspace": env["OPENHEXA_WORKSPACE"], "dataset": DEMO_DATASET, "paths": [path]},
            )
            reads = await _call_remaining_reads(mcp, env["OPENHEXA_WORKSPACE"])

    # Downloaded the way a sandbox would: without any OpenHEXA credential.
    url = file_urls.structured_content["urls"][path]
    async with httpx2.AsyncClient(timeout=30) as anonymous:
        whole = await anonymous.get(url)
        part = await anonymous.get(url, headers={"Range": "bytes=100-199"})
    with Client(env["OPENHEXA_URL"], env["OPENHEXA_WORKSPACE"], env["OPENHEXA_TOKEN"]) as library:
        file = library.datasets.get_file(library.datasets.get_version(DEMO_DATASET), path)
        with library.datasets.read(file) as stream:
            expected = stream.read()
    assert whole.content == expected
    assert part.content == expected[100:200]
    assert DEMO_DATASET in {d["dataset"] for d in datasets.structured_content["datasets"]}

    assert [ws["workspace"] for ws in listed.structured_content["workspaces"]] == [
        env["OPENHEXA_WORKSPACE"]
    ]
    assert not workspace.is_error, text(workspace)
    assert workspace.structured_content["workspace"] == env["OPENHEXA_WORKSPACE"]
    for result in reads:
        assert not result.is_error, text(result)


async def _call_remaining_reads(mcp: MCPClient, workspace: str) -> list[CallToolResult]:
    """Call the remaining read tools on whatever the workspace holds."""
    results = [
        await mcp.call_tool("openhexa_search", {"workspace": workspace, "query": "data"}),
        await mcp.call_tool("openhexa_list_database_tables", {"workspace": workspace}),
        await mcp.call_tool("openhexa_query_database", {"workspace": workspace, "sql": "select 1"}),
        await mcp.call_tool("openhexa_list_saved_queries", {"workspace": workspace}),
        pipelines := await mcp.call_tool("openhexa_list_pipelines", {"workspace": workspace}),
    ]
    for pipeline in pipelines.structured_content["pipelines"]:
        args = {"workspace": workspace, "pipeline": pipeline["pipeline"]}
        results.append(await mcp.call_tool("openhexa_get_pipeline", args))
        runs = await mcp.call_tool("openhexa_list_pipeline_runs", {**args, "limit": 1})
        results.append(runs)
        if runs.structured_content["runs"]:
            run = {"workspace": workspace, "run": runs.structured_content["runs"][0]["run"]}
            results.append(await mcp.call_tool("openhexa_get_pipeline_run", run))
            results.append(await mcp.call_tool("openhexa_get_pipeline_run_logs", run))
            source = await mcp.call_tool("openhexa_get_pipeline_source", args)
            assert source.structured_content["files"][0]["content"], text(source)
            results.append(source)
            break
    return results


@pytest.mark.anyio
async def test_cli_auth_endpoints_saved_workspace_reuse_and_revocation():
    async with running_service() as service:
        client, tokens = await connect(service.http, [("cases", "alice-cases")])
        bearer = {"Authorization": f"Bearer {tokens['access_token']}"}

        # List workspaces, enforce preset cap, mint and revoke a CLI session.
        listed = await service.http.get("/api/cli/workspaces", headers=bearer)
        assert listed.status_code == 200
        assert listed.json()["workspaces"] == [
            {"slug": "cases", "name": "Cases", "level": "write", "token_rejected": False}
        ]

        session = (
            await service.http.post(
                "/api/cli/sessions", headers=bearer, json={"workspace": "cases"}
            )
        ).json()
        assert session["level"] == "write"
        assert session["token"].startswith("hcs_")

        gql_body = {
            "query": "query($workspace: String!) { workspace(slug: $workspace) { slug } }",
            "variables": {"workspace": "cases"},
        }
        assert (
            await service.http.post(
                "/graphql/",
                headers={"Authorization": f"Bearer {session['token']}"},
                json=gql_body,
            )
        ).status_code == 200

        revoked = await service.http.delete(
            f"/api/cli/sessions/{session['session_id']}", headers=bearer
        )
        assert revoked.json() == {"revoked": True}
        assert (
            await service.http.post(
                "/graphql/",
                headers={"Authorization": f"Bearer {session['token']}"},
                json=gql_body,
            )
        ).status_code == 401

        # Second OAuth flow from the same signed-in browser reuses saved workspaces without token.
        connect_url, verifier = await authorize(service.http, client)
        req_id = parse_qs(urlsplit(connect_url).query)["request"][0]
        info = (await service.http.get("/api/connect", params={"request": req_id})).json()
        assert info["session"] == {"user_email": "alice@example.org"}
        assert [w["slug"] for w in info["saved_workspaces"]] == ["cases"]

        # Mixing saved workspaces with another user's token is rejected.
        mixed = await service.http.post(
            "/api/connect",
            headers={"Origin": PUBLIC_URL},
            json={
                "request": req_id,
                "action": "connect",
                "workspaces": [
                    {"slug": "cases", "reuse": True, "preset": "read_only"},
                    {"slug": "stock", "token": "bob-stock", "preset": "read_only"},
                ],
            },
        )
        assert mixed.status_code == 400
        assert "different OpenHEXA user" in mixed.json()["error"]

        reused = await service.http.post(
            "/api/connect",
            headers={"Origin": PUBLIC_URL},
            json={
                "request": req_id,
                "action": "connect",
                "workspaces": [{"slug": "cases", "reuse": True, "preset": "read_only"}],
            },
        )
        assert reused.status_code == 200, reused.text
        code = parse_qs(urlsplit(reused.json()["redirect_url"]).query)["code"][0]
        tokens2 = (
            await service.http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": REDIRECT_URI,
                    "client_id": client.client_id,
                    "client_secret": client.client_secret,
                    "code_verifier": verifier,
                },
            )
        ).json()
        listed2 = await service.http.get(
            "/api/cli/workspaces",
            headers={"Authorization": f"Bearer {tokens2['access_token']}"},
        )
        assert listed2.json()["workspaces"][0]["level"] == "read_only"
        # A read_only grant cannot mint a write CLI session.
        assert (
            await service.http.post(
                "/api/cli/sessions",
                headers={"Authorization": f"Bearer {tokens2['access_token']}"},
                json={"workspace": "cases", "level": "write"},
            )
        ).status_code == 403

        # Disconnecting the first grant revokes its OAuth access token immediately.
        grants = (await service.http.get("/api/account")).json()["grants"]
        first = next(g["id"] for g in grants if g["workspaces"]["cases"] == "write")
        assert (
            await service.http.delete(
                f"/api/account/grants/{first}", headers={"Origin": PUBLIC_URL}
            )
        ).status_code == 200
        assert (await service.http.get("/api/cli/workspaces", headers=bearer)).status_code == 401


@pytest.mark.anyio
async def test_step_up_connection_secret_approval():
    async with running_service() as service:
        _client, tokens = await connect(service.http, [("cases", "alice-cases")])
        bearer = {"Authorization": f"Bearer {tokens['access_token']}"}

        # Create a pending secret request; polling returns pending until browser approves.
        created = await service.http.post(
            "/api/cli/secret-requests",
            headers=bearer,
            json={"workspace": "cases", "connection": "dhis2"},
        )
        assert created.status_code == 200, created.text
        req_id = created.json()["id"]
        assert created.json()["approve_url"] == f"{PUBLIC_URL}/approve/{req_id}"
        assert (
            await service.http.get(f"/api/cli/secret-requests/{req_id}", headers=bearer)
        ).json() == {"status": "pending"}

        # Signed-in browser sees details and approves once; CLI consumes secrets once.
        info = await service.http.get(f"/api/approve/{req_id}")
        assert info.status_code == 200
        assert info.json()["authenticated"] is True
        assert info.json()["connection"] == "dhis2"
        assert 0 < info.json()["expires_in"] <= 600

        # A signed-out browser learns nothing about the request, only where to find a token.
        service.http.cookies.clear()
        signed_out = await service.http.get(f"/api/approve/{req_id}")
        assert signed_out.json() == {
            "authenticated": False,
            "openhexa_url": "https://openhexa.test",
        }
        signed_in = await service.http.post(
            "/api/account/workspaces",
            headers={"Origin": PUBLIC_URL},
            json={"slug": "cases", "token": "alice-cases"},
        )
        assert signed_in.status_code == 200

        approved = await service.http.post(
            f"/api/approve/{req_id}",
            headers={"Origin": PUBLIC_URL},
            json={"action": "approve"},
        )
        assert approved.status_code == 200

        pulled = await service.http.get(f"/api/cli/secret-requests/{req_id}", headers=bearer)
        assert pulled.status_code == 200, pulled.text
        assert pulled.json()["status"] == "approved"
        assert pulled.json()["connection"]["fields"] == {
            "url": "https://dhis2.test",
            "password": "top-secret",
        }
        # Single-use: a second poll is expired.
        assert (
            await service.http.get(f"/api/cli/secret-requests/{req_id}", headers=bearer)
        ).json() == {"status": "expired"}

        # Deny flow returns denied.
        req2 = (
            await service.http.post(
                "/api/cli/secret-requests",
                headers=bearer,
                json={"workspace": "cases", "connection": "dhis2"},
            )
        ).json()["id"]
        assert (
            await service.http.post(
                f"/api/approve/{req2}",
                headers={"Origin": PUBLIC_URL},
                json={"action": "deny"},
            )
        ).status_code == 200
        assert (
            await service.http.get(f"/api/cli/secret-requests/{req2}", headers=bearer)
        ).json() == {"status": "denied"}

"""Tests for the ordered level model, GraphQL proxy allowlist, ownership checks and CLI sessions."""

import ast
import importlib
import json
import pkgutil
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from graphql import FieldNode, OperationDefinitionNode, OperationType, parse
from starlette.applications import Starlette

import openhexa.companion as companion_pkg
from openhexa.companion.server.config import Config, Level
from openhexa.companion.server.proxy import (
    MUTATION_RULES,
    QUERY_RULES,
    GraphQLProxy,
)
from openhexa.companion.server.store import NewWorkspace, Store

SECRET_KEY = "test-secret-key-at-least-thirty-two-characters"


def _setup_store(
    grant_level: Level = Level.BUILDER,
    *,
    session_level: Level = Level.READ_ONLY,
) -> tuple[Config, Store, str, str]:
    config = Config(
        public_url="https://companion.test",
        openhexa_url="https://openhexa.test",
        secret_key=SECRET_KEY,
        database=":memory:",
    )
    store = Store(":memory:", config.fernet_key())
    store.save_client("c1", '{"client_id": "c1", "client_name": "Claude"}')
    req_id = store.create_pending("c1", "{}")
    code = store.complete_pending(
        req_id,
        user_id="u1",
        user_email="alice@example.org",
        workspaces=[NewWorkspace("ws-a", "Workspace A", "real-openhexa-token")],
        levels={"ws-a": grant_level},
    )
    assert code is not None
    loaded = store.get_code(code)
    assert loaded is not None
    issued = store.create_cli_session(
        grant_id=loaded.grant_id,
        workspace="ws-a",
        level=session_level,
        lifetime=600,
    )
    return config, store, loaded.grant_id, issued.token


@asynccontextmanager
async def _make_proxy(
    upstream_handler: Callable[[dict[str, Any]], dict[str, Any] | httpx2.Response],
    *,
    grant_level: Level = Level.BUILDER,
    session_level: Level = Level.READ_ONLY,
    max_body_bytes: int = 25 * 1024 * 1024,
) -> AsyncGenerator[tuple[Store, str, str, httpx2.AsyncClient]]:
    config, store, grant_id, token = _setup_store(
        grant_level=grant_level, session_level=session_level
    )

    def handle_upstream(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == "Bearer real-openhexa-token"
        result = upstream_handler(json.loads(request.read()))
        if isinstance(result, httpx2.Response):
            return result
        return httpx2.Response(200, json=result)

    proxy = GraphQLProxy(
        config,
        store,
        httpx2.MockTransport(handle_upstream),
        max_body_bytes=max_body_bytes,
    )
    app = Starlette(routes=proxy.routes())
    try:
        async with httpx2.AsyncClient(
            base_url="https://companion.test",
            transport=httpx2.ASGITransport(app=app),
            timeout=10,
        ) as client:
            yield store, grant_id, token, client
    finally:
        store.close()


def test_level_ordering():
    assert Level.READ_ONLY < Level.BUILDER < Level.FULL
    assert min(Level.FULL, Level.BUILDER) is Level.BUILDER
    assert max(Level.READ_ONLY, Level.FULL) is Level.FULL


def test_every_library_graphql_operation_is_covered_by_proxy_rules():
    """Keep `server/proxy.py` in sync with every query and mutation sent by the library."""
    missing: list[str] = []
    for modinfo in pkgutil.iter_modules(companion_pkg.__path__):
        if modinfo.ispkg or modinfo.name.startswith("_"):
            continue
        module = importlib.import_module(f"openhexa.companion.{modinfo.name}")
        for attr, value in vars(module).items():
            if not isinstance(value, str) or not attr.endswith(("_QUERY", "_MUTATION")):
                continue
            doc = parse(value)
            for defn in doc.definitions:
                if not isinstance(defn, OperationDefinitionNode):
                    continue
                rules = QUERY_RULES if defn.operation == OperationType.QUERY else MUTATION_RULES
                for sel in defn.selection_set.selections:
                    if isinstance(sel, FieldNode) and sel.name.value not in rules:
                        missing.append(
                            f"{modinfo.name}.{attr}:{defn.operation.value}:{sel.name.value}"
                        )
        # Also scan `transport.mutate("<field>", ...)` call sites directly in the AST.
        if module.__file__:
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "mutate"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(field := node.args[0].value, str)
                    and field not in MUTATION_RULES
                ):
                    missing.append(f"{modinfo.name}:mutation:{field}")
    assert missing == [], f"Library GraphQL operations missing from server/proxy.py: {missing}"


@pytest.mark.anyio
async def test_proxy_scrubs_config_and_blocks_secrets_and_graph_escapes():
    def upstream(body: dict[str, Any]) -> dict[str, Any]:
        query = body["query"]
        if "pipelineByCode" in query:
            return {
                "data": {
                    "pipelineByCode": {
                        "currentVersion": {"id": "v1", "config": {"api_key": "secret-val"}}
                    }
                }
            }
        if "datasetLinkBySlug" in query:
            return {"data": {"datasetLinkBySlug": {"dataset": {"workspace": {"slug": "ws-a"}}}}}
        return {
            "data": {
                "workspace": {
                    "slug": "ws-a",
                    "name": "Workspace A",
                    "configuration": {"API_SECRET": "top-secret"},
                }
            }
        }

    async with _make_proxy(upstream, grant_level=Level.BUILDER) as (_store, _grant, token, client):
        headers = {"Authorization": f"Bearer {token}"}
        # Allowed read: `configuration` and `config` are always wiped to None
        ok = await client.post(
            "/graphql/",
            headers=headers,
            json={"query": 'query { workspace(slug: "ws-a") { slug name configuration } }'},
        )
        assert ok.status_code == 200
        assert ok.json()["data"]["workspace"]["configuration"] is None

        pipe_query = (
            'query { pipelineByCode(workspaceSlug: "ws-a", code: "etl") '
            "{ currentVersion { id config } } }"
        )
        pipe = await client.post("/graphql/", headers=headers, json={"query": pipe_query})
        assert pipe.status_code == 200
        assert pipe.json()["data"]["pipelineByCode"]["currentVersion"]["config"] is None

        # Nested workspace { slug } is allowed
        link_ok = (
            'query { datasetLinkBySlug(workspaceSlug: "ws-a", datasetSlug: "ds") '
            "{ dataset { workspace { slug } } } }"
        )
        assert (
            await client.post("/graphql/", headers=headers, json={"query": link_ok})
        ).status_code == 200

        # Blocked: cross-workspace, graph escapes, secrets, aliased scrubs, writes, introspection
        blocked_queries = [
            'query { workspace(slug: "ws-b") { slug } }',
            'query { workspace(slug: "ws-a") { organization { workspaces { items { slug } } } } }',
            (
                'query { datasetLinkBySlug(workspaceSlug: "ws-a", datasetSlug: "ds") '
                "{ dataset { workspace { name } } } }"
            ),
            (
                'query { webapp(workspaceSlug: "ws-a", slug: "app") '
                "{ workspace { database { credentials { password } } } } }"
            ),
            'query { workspace(slug: "ws-a") { database { credentials { password } } } }',
            'query { workspace(slug: "ws-a") { connections { f: fields { code secret value } } } }',
            'query { connectionBySlug(workspaceSlug: "ws-a", connectionSlug: "dhis2") { fields { value } } }',
            'query { connectionBySlug(workspaceSlug: "ws-a", connectionSlug: "dhis2") { fields { secret v: value } } }',
            'query { connectionBySlug(workspaceSlug: "ws-a", connectionSlug: "dhis2") { fields { s: secret value } } }',
            (
                'query { connectionBySlug(workspaceSlug: "ws-a", connectionSlug: "dhis2") '
                "{ fields { ...V } } } fragment V on ConnectionField { value }"
            ),
            'query { pipelines(workspaceSlug: "ws-a") { items { webhookUrl } } }',
            (
                'query { pipelineByCode(workspaceSlug: "ws-a", code: "etl") '
                "{ currentVersion { x: config } } }"
            ),
            'query { workspace(slug: "ws-a") { env: configuration } }',
            'mutation { createDataset(input: {workspaceSlug: "ws-a", name: "X"}) { success } }',
            "query { __schema { types { name } } }",
        ]
        for query in blocked_queries:
            res = await client.post("/graphql/", headers=headers, json={"query": query})
            assert res.status_code == 403, f"Expected 403 for: {query}"
            assert res.json()["errors"][0]["extensions"]["code"] == "FORBIDDEN"


@pytest.mark.anyio
async def test_proxy_enforces_ownership_public_gates_token_leak_and_live_revocation():
    def upstream(body: dict[str, Any]) -> dict[str, Any]:
        query = body["query"]
        if "ProxyDatasetOwner" in query:
            owner = "ws-a" if body["variables"]["id"] == "ds-own" else "ws-other"
            return {"data": {"dataset": {"workspace": {"slug": owner}}}}
        if "createDatasetVersion" in query:
            return {"data": {"createDatasetVersion": {"success": True, "errors": []}}}
        if "updateDataset" in query:
            return {"data": {"updateDataset": {"success": True, "errors": []}}}
        if "prepareObjectUpload" in query:
            return {"data": {"prepareObjectUpload": {"success": True, "errors": []}}}
        if "createWebapp" in query:
            return {"data": {"createWebapp": {"success": True, "errors": []}}}
        return {"data": {}}

    async with _make_proxy(upstream, grant_level=Level.BUILDER, session_level=Level.BUILDER) as (
        store,
        grant_id,
        token,
        client,
    ):
        headers = {"Authorization": f"Bearer {token}"}
        # Owned dataset mutation succeeds; foreign dataset mutation is blocked
        own_mut = (
            'mutation { createDatasetVersion(input: {datasetId: "ds-own", name: "v1"}) '
            "{ success } }"
        )
        foreign_mut = (
            'mutation { createDatasetVersion(input: {datasetId: "ds-other", name: "v1"}) '
            "{ success } }"
        )
        assert (
            await client.post("/graphql/", headers=headers, json={"query": own_mut})
        ).status_code == 200
        assert (
            await client.post("/graphql/", headers=headers, json={"query": foreign_mut})
        ).status_code == 403

        # Public gates: public/ upload, isPublic webapp, dataset visibility=PUBLIC all need `full`
        pub_file = (
            'mutation { prepareObjectUpload(input: {workspaceSlug: "ws-a", '
            'objectKey: "public/leak.csv"}) { success } }'
        )
        priv_file = (
            'mutation { prepareObjectUpload(input: {workspaceSlug: "ws-a", '
            'objectKey: "reports/ok.csv"}) { success } }'
        )
        pub_app = (
            'mutation { createWebapp(input: {workspaceSlug: "ws-a", name: "App", '
            "isPublic: true, source: {static: []}}) { success } }"
        )
        pub_ds = (
            'mutation { updateDataset(input: {datasetId: "ds-own", visibility: PUBLIC}) '
            "{ success } }"
        )
        leak_app = (
            'mutation { createWebapp(input: {workspaceSlug: "ws-a", name: "App", '
            'source: {static: [{path: "app.js", content: "const t = \\"hcs_abc123\\";", '
            "encoding: TEXT}]}}) { success } }"
        )
        assert (
            await client.post("/graphql/", headers=headers, json={"query": pub_file})
        ).status_code == 403
        assert (
            await client.post("/graphql/", headers=headers, json={"query": priv_file})
        ).status_code == 200
        assert (
            await client.post("/graphql/", headers=headers, json={"query": pub_app})
        ).status_code == 403
        assert (
            await client.post("/graphql/", headers=headers, json={"query": pub_ds})
        ).status_code == 403
        assert (
            await client.post("/graphql/", headers=headers, json={"query": leak_app})
        ).status_code == 403

        # Live ceiling downgrade takes effect immediately on the active CLI session
        store.set_grant_workspaces("u1", grant_id, {"ws-a": Level.READ_ONLY})
        assert (
            await client.post("/graphql/", headers=headers, json={"query": priv_file})
        ).status_code == 403

        # Live revocation invalidates token immediately (401)
        assert store.revoke_all_cli_sessions("u1") == 1
        after_revoke = await client.post(
            "/graphql/",
            headers=headers,
            json={"query": 'query { workspace(slug: "ws-a") { slug } }'},
        )
        assert after_revoke.status_code == 401


@pytest.mark.anyio
async def test_proxy_rejects_oversized_request_with_413():
    async with _make_proxy(lambda _b: {"data": {}}, max_body_bytes=64) as (
        _store,
        _grant,
        token,
        client,
    ):
        response = await client.post(
            "/graphql/",
            headers={"Authorization": f"Bearer {token}"},
            json={"query": "query { me { user { id } } }" + " " * 100},
        )
        assert response.status_code == 413


@pytest.mark.anyio
async def test_proxy_returns_502_when_ownership_lookup_fails_upstream():
    def failing_upstream(_body: dict[str, Any]) -> httpx2.Response:
        return httpx2.Response(503, json={"errors": [{"message": "down"}]})

    async with _make_proxy(
        failing_upstream, grant_level=Level.BUILDER, session_level=Level.BUILDER
    ) as (_store, _grant, token, client):
        response = await client.post(
            "/graphql/",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "query": 'mutation { createDatasetVersion(input: {datasetId: "ds-1", name: "v1"}) '
                "{ success } }"
            },
        )
        assert response.status_code == 502
        assert response.json()["errors"][0]["extensions"]["code"] == "UPSTREAM_ERROR"


@pytest.mark.anyio
async def test_proxy_scrubs_connection_secrets_and_allows_sdk_dataset_reads():
    conn_payload = {
        "slug": "dhis2",
        "type": "DHIS2",
        "fields": [
            {"code": "url", "secret": False, "value": "https://dhis2.example.org"},
            {"code": "password", "secret": True, "value": "super-secret"},
        ],
    }
    datasets = {
        "ds-own": ("own-ds", "ws-a"),
        "ds-shared": ("shared-ds", "ws-partner"),
        "ds-foreign": ("foreign-ds", "ws-other"),
    }
    versions = {
        "ver-own": ("ds-own", "own-ds", "ws-a", "file-own"),
        "ver-shared": ("ds-shared", "shared-ds", "ws-partner", "file-shared"),
        "ver-foreign": ("ds-foreign", "foreign-ds", "ws-other", "file-foreign"),
    }
    file_uris = {
        "file-own": "ds-own/ver-own/data.csv",
        "file-shared": "ds-shared/ver-shared/data.csv",
        "file-foreign": "ds-foreign/ver-foreign/data.csv",
        "file-forged": "ds-own/ver-own/data.csv",  # claims ver-own, but fileByName returns file-own
    }

    def upstream(body: dict[str, Any]) -> dict[str, Any]:
        query = body["query"]
        variables = body.get("variables") or {}
        if "ProxyDatasetReadable" in query:
            slug, owner = datasets[variables["id"]]
            return {"data": {"dataset": {"slug": slug, "workspace": {"slug": owner}}}}
        if "ProxyVersionReadable" in query:
            _ds_id, slug, owner, _fid = versions[variables["id"]]
            return {
                "data": {
                    "datasetVersion": {"dataset": {"slug": slug, "workspace": {"slug": owner}}}
                }
            }
        if "ProxyFileUri" in query:
            return {"data": {"datasetVersionFile": {"uri": file_uris.get(variables["id"])}}}
        if "ProxyFileVersionOwner" in query:
            _ds_id, slug, owner, real_fid = versions[variables["id"]]
            return {
                "data": {
                    "datasetVersion": {
                        "dataset": {"slug": slug, "workspace": {"slug": owner}},
                        "fileByName": {"id": real_fid},
                    }
                }
            }
        if "ProxySharedDataset" in query:
            items = (
                [{"dataset": {"slug": "shared-ds", "workspace": {"slug": "ws-partner"}}}]
                if variables["slug"] == "shared-ds"
                else []
            )
            return {"data": {"workspace": {"datasets": {"items": items}}}}
        if "connectionBySlug" in query:
            return {"data": {"connectionBySlug": conn_payload}}
        if "connections" in query:
            return {"data": {"workspace": {"connections": [conn_payload]}}}
        if "prepareVersionFileDownload" in query:
            return {
                "data": {
                    "prepareVersionFileDownload": {
                        "success": True,
                        "errors": [],
                        "downloadUrl": "https://storage.test/signed",
                    }
                }
            }
        if "datasetVersion(" in query:
            return {"data": {"datasetVersion": {"id": "ver", "files": {"items": []}}}}
        return {"data": {"dataset": {"id": "ds", "versions": {"items": []}}}}

    async with _make_proxy(
        upstream, grant_level=Level.READ_ONLY, session_level=Level.READ_ONLY
    ) as (
        _store,
        _grant,
        token,
        client,
    ):
        headers = {"Authorization": f"Bearer {token}"}

        # Connections metadata allowed, secret field values scrubbed to None.
        conn_res = await client.post(
            "/graphql/",
            headers=headers,
            json={
                "query": 'query { connectionBySlug(workspaceSlug: "ws-a", connectionSlug: "dhis2") '
                "{ slug fields { code secret value } } }"
            },
        )
        assert conn_res.status_code == 200
        fields = {
            f["code"]: f["value"] for f in conn_res.json()["data"]["connectionBySlug"]["fields"]
        }
        assert fields == {"url": "https://dhis2.example.org", "password": None}

        # SDK read-only dataset/version/file download operations work for owned & shared datasets.
        for ok_query in (
            'query { dataset(id: "ds-own") { id } }',
            'query { dataset(id: "ds-shared") { id } }',
            'query { datasetVersion(id: "ver-own") { id } }',
            'query { datasetVersion(id: "ver-shared") { id } }',
            'mutation { prepareVersionFileDownload(input: {fileId: "file-own"}) { downloadUrl } }',
            'mutation { prepareVersionFileDownload(input: {fileId: "file-shared"}) { downloadUrl } }',
        ):
            res = await client.post("/graphql/", headers=headers, json={"query": ok_query})
            assert res.status_code == 200, f"Expected 200 for {ok_query}: {res.text}"

        # Unshared foreign datasets/versions/files and forged file IDs are rejected.
        for bad_query in (
            'query { dataset(id: "ds-foreign") { id } }',
            'query { datasetVersion(id: "ver-foreign") { id } }',
            'mutation { prepareVersionFileDownload(input: {fileId: "file-foreign"}) { downloadUrl } }',
            'mutation { prepareVersionFileDownload(input: {fileId: "file-forged"}) { downloadUrl } }',
        ):
            res = await client.post("/graphql/", headers=headers, json={"query": bad_query})
            assert res.status_code == 403, f"Expected 403 for {bad_query}"

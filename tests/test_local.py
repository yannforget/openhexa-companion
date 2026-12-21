"""`hexa local` (pull/status/clean/run --dry-run) and the in-container `LocalServer` runtime."""

import json
import shlex
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx2
import pytest
from click.testing import CliRunner, Result

from openhexa.companion.cli import main
from openhexa.companion.cli.runtime import LocalServer

Handler = Callable[[dict[str, Any]], dict[str, Any] | httpx2.Response]
FakeOpenHexa = Callable[[Handler], list[str]]

LOCAL = Path(".hexa/workspace")
REAL_TOKEN = "real-token-0123456789"
VERSIONS = {
    "docker": "Client: Docker Engine - Community\n Version: 29.0.0\nServer: Docker Engine\n",
    "podman": "Client: Podman Engine\nVersion: 5.8.9\n",
}


def _invoke(*args: str) -> Result:
    return CliRunner().invoke(main, list(args))


def _connection(password: str | None) -> Handler:
    def handler(_body: dict[str, Any]) -> dict[str, Any]:
        fields = [
            {"code": "url", "secret": False, "value": "https://dhis2.test"},
            {"code": "password", "secret": True, "value": password},
        ]
        return {
            "connectionBySlug": {
                "slug": "dhis2",
                "name": "DHIS2",
                "type": "DHIS2",
                "description": None,
                "fields": fields,
            }
        }

    return handler


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_pull_saves_connections_with_secrets(project: Path, fake_openhexa: FakeOpenHexa):
    fake_openhexa(_connection("s3cret"))

    first = _invoke("local", "pull", "connections/dhis2", "--json")
    again = _invoke("local", "pull", "connections/dhis2")
    forced = _invoke("local", "pull", "connections/dhis2", "--force")

    assert first.exit_code == 0, first.output
    saved = json.loads((LOCAL / "connections/dhis2.json").read_text())
    assert saved["type"] == "DHIS2"
    assert saved["fields"] == {"url": "https://dhis2.test", "password": "s3cret"}
    assert (LOCAL / ".gitignore").read_text().endswith("*\n")
    assert again.exit_code == 1
    assert "--force" in again.stderr
    assert forced.exit_code == 0, forced.output


def test_pull_validates_items_and_shared_slug_collisions(
    project: Path, fake_openhexa: FakeOpenHexa
):
    fake_openhexa(_connection(None))
    unreadable = _invoke("local", "pull", "connections/dhis2")
    invalid = _invoke("local", "pull", "connections/dhis2", "pipelines/etl")
    assert unreadable.exit_code == 1
    assert "cannot read password" in unreadable.stderr
    assert invalid.exit_code == 2
    assert "Invalid item 'pipelines/etl'" in invalid.stderr
    assert not LOCAL.exists()

    def colliding(body: dict[str, Any]) -> dict[str, Any]:
        owner = body["variables"]["owner"]
        dataset = {
            "id": f"id-{owner}",
            "slug": "population",
            "name": "Population",
            "description": "",
            "workspace": {"slug": owner},
            "targetId": f"id-{owner}",
            "latestVersion": {
                "id": "00000000-0000-0000-0000-000000000001",
                "name": "v1",
                "changelog": None,
                "createdAt": "2026-11-01T10:00:00+00:00",
            },
            "attributes": [],
        }
        shared = {"datasets": {"items": [{"dataset": {"id": "id-other"}}]}}
        return {"workspace": shared, "datasetLinkBySlug": {"dataset": dataset}}

    fake_openhexa(colliding)
    result = _invoke("local", "pull", "datasets/other/population")
    assert result.exit_code == 1
    assert "does not name the shared dataset other/population" in result.stderr
    assert not LOCAL.exists()


def test_status_and_clean_manage_local_workspace(project: Path):
    for version in ("v2", "v10"):
        (LOCAL / "datasets/population" / version).mkdir(parents=True)
        (LOCAL / "datasets/population" / version / "pop.csv").write_text("a\n")
    (LOCAL / "files/data").mkdir(parents=True)
    (LOCAL / "files/data/cases.csv").write_text("a,b\n")
    (LOCAL / "connections").mkdir()
    (LOCAL / "connections/dhis2.json").write_text("{}")

    status = _invoke("local", "status", "--json")
    assert status.exit_code == 0
    assert json.loads(status.stdout) == {
        "files": [{"path": "data/cases.csv", "size": 4}],
        "datasets": [{"dataset": "population", "versions": ["v2", "v10"], "used": "v10"}],
        "connections": ["dhis2"],
    }

    assert _invoke("local", "clean", "datasets/population@v2").exit_code == 1
    assert _invoke("local", "clean", "datasets/population@v2", "--yes").exit_code == 0
    assert _invoke("local", "clean", "datasets/population/v2", "--yes").exit_code == 3
    assert _invoke("local", "clean", "datasets/population/v10", "--yes").exit_code == 0
    assert not (LOCAL / "datasets/population").exists()
    assert _invoke("local", "clean", "--yes").exit_code == 0
    assert not LOCAL.exists()


def _fake_engine(bin_dir: Path, name: str, *, has_image: bool) -> None:
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / name
    script.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        f"  version) printf %s {shlex.quote(VERSIONS[name])} ;;\n"
        "  info) echo 'true true' ;;\n"
        f"  image) exit {0 if has_image else 1} ;;\n"
        "  *) exit 99 ;;\n"
        "esac\n"
    )
    script.chmod(0o755)


@pytest.fixture
def run_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_openhexa: FakeOpenHexa
) -> Path:
    (tmp_path / "pipe").mkdir()
    (tmp_path / "pipe/pipeline.py").write_text("")
    (tmp_path / ".hexa/workspace/datasets/population/v4").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.delenv("HEXA_CONTAINER_ENGINE", raising=False)
    for key, value in {
        "OPENHEXA_URL": "https://openhexa.test",
        "OPENHEXA_WORKSPACE": "ws",
        "OPENHEXA_TOKEN": REAL_TOKEN,
    }.items():
        monkeypatch.setenv(key, value)
    workspace = {"slug": "ws", "name": "WS", "description": "", "configuration": {}}
    fake_openhexa(lambda _body: {"workspace": {**workspace, "dockerImage": "blsq/custom:1.0"}})
    return tmp_path


@pytest.mark.parametrize("engine", ["docker", "podman"])
def test_dry_run_prints_the_engine_command(run_project: Path, engine: str):
    _fake_engine(run_project / "bin", engine, has_image=True)

    result = _invoke("local", "run", "pipe", "--dry-run", "-p", "country=BFA")

    assert result.exit_code == 0, result.output
    assert REAL_TOKEN not in result.output
    assert "Image: docker.io/blsq/custom:1.0 (the workspace's image)" in result.stderr
    assert "dataset population (v4)" in result.stderr
    command = shlex.split(result.stdout.strip())
    assert command[:2] == [engine, "run"]
    assert command[-2:] == ["docker.io/blsq/custom:1.0", "/hexa/runtime/runtime.py"]
    user_flag = "--userns=keep-id:uid=1000,gid=100" if engine == "podman" else "--group-add"
    assert user_flag in command
    assert any(v.endswith(":/hexa/workspace/datasets:rw,z") for v in command) == (
        engine == "podman"
    )


def test_dry_run_flags_and_errors(run_project: Path):
    no_engine = _invoke("local", "run", "pipe", "--dry-run")
    assert no_engine.exit_code == 1
    assert "No container engine answers" in no_engine.output

    _fake_engine(run_project / "bin", "podman", has_image=False)
    pull_msg = _invoke("local", "run", "pipe", "--dry-run", "--image", "my/image:2")
    assert pull_msg.exit_code == 0
    assert "a run would pull it" in pull_msg.stderr

    ignored = _invoke("local", "run", "pipe", "--dry-run", "--ignore-local", "datasets")
    assert "/hexa/workspace/datasets" not in ignored.stdout

    folder = run_project / ".hexa/workspace/connections"
    folder.mkdir()
    (folder / "dhis2.json").write_text('{"type": "DHIS2", "fields": {"password": null}}')
    bad_conn = _invoke("local", "run", "pipe", "--dry-run")
    assert bad_conn.exit_code == 1
    assert "has no value for password" in bad_conn.output

    ignored_all = _invoke("local", "run", "pipe", "--dry-run", "--ignore-local", "all")
    assert ignored_all.exit_code == 0
    assert "/hexa/workspace/datasets" not in ignored_all.stdout
    assert "/hexa/workspace/connections" not in ignored_all.stdout


class _UpstreamServer(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _FakeUpstream)
        self.received: list[tuple[str, dict[str, Any]]] = []


class _FakeUpstream(BaseHTTPRequestHandler):
    server: _UpstreamServer  # pyrefly: ignore[bad-override-mutable-attribute]

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.received.append((self.headers["Authorization"], body))
        if "workspace(" in body["query"]:
            dataset = {"slug": "remote", "workspace": {"slug": "ws"}}
            data: dict[str, Any] = {
                "workspace": {"datasets": {"items": [{"id": "1", "dataset": dataset}]}}
            }
        else:
            data = {"forwarded": True}
        content = json.dumps({"data": data}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


@contextmanager
def _serve[S: ThreadingHTTPServer](server: S) -> Generator[S]:
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def runtime_server(tmp_path: Path) -> Iterator[tuple[LocalServer, Path, _UpstreamServer]]:
    for path, content in {
        "datasets/population/v2/pop.csv": "old\n",
        "datasets/population/v10/pop.csv": "district,pop\nA,10\n",
        "connections/dhis.json": json.dumps(
            {"slug": "dhis", "type": "DHIS2", "fields": {"url": "https://dhis2.test"}}
        ),
        "files/reports/input.txt": "hello\n",
    }.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(content)
    with _serve(_UpstreamServer()) as upstream:
        host, port = upstream.server_address[:2]
        settings = {
            "openhexa_url": f"http://{host!s}:{port}",
            "token": REAL_TOKEN,
            "workspace": "ws",
        }
        with _serve(LocalServer(settings, tmp_path, tmp_path / "files")) as srv:
            yield srv, tmp_path, upstream


def _http(
    url: str, *, method: str = "GET", data: bytes | None = None, token: str | None = None
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=data, method=method)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def _gql(server: LocalServer, query: str, **variables: Any) -> dict[str, Any]:
    body = json.dumps({"query": query, "variables": variables}).encode()
    status, content = _http(
        f"{server.url}/graphql/", method="POST", data=body, token=server.run_token
    )
    assert status == 200
    return json.loads(content)


def test_runtime_reads_and_writes_local_datasets(
    runtime_server: tuple[LocalServer, Path, _UpstreamServer],
):
    server, workspace, _upstream = runtime_server
    link = _gql(
        server,
        "query($s: String!, $w: String!) { datasetLinkBySlug(datasetSlug: $s, "
        "workspaceSlug: $w) { dataset { id latestVersion { id name } } } }",
        s="population",
        w="ws",
    )["data"]["datasetLinkBySlug"]["dataset"]
    assert link["latestVersion"]["name"] == "v10"

    version = _gql(
        server,
        "query($id: ID!) { datasetVersion(id: $id) { fileByName(name: $n) { id } } }",
        id=link["latestVersion"]["id"],
        n="pop.csv",
    )["data"]["datasetVersion"]
    dl = _gql(
        server,
        "mutation($input: PrepareVersionFileDownloadInput!) { "
        "prepareVersionFileDownload(input: $input) { downloadUrl } }",
        input={"fileId": version["fileByName"]["id"]},
    )["data"]["prepareVersionFileDownload"]
    assert _http(dl["downloadUrl"]) == (200, b"district,pop\nA,10\n")

    new_v = _gql(
        server,
        "mutation($input: CreateDatasetVersionInput!) { createDatasetVersion(input: $input) "
        "{ success version { id } } }",
        input={"datasetId": "local:dataset:population", "name": "v11"},
    )["data"]["createDatasetVersion"]["version"]
    up_query = (
        "mutation($input: GenerateDatasetUploadUrlInput!) { "
        "generateDatasetUploadUrl(input: $input) { success errors uploadUrl } }"
    )
    url = _gql(server, up_query, input={"versionId": new_v["id"], "uri": "a/b.csv"})["data"][
        "generateDatasetUploadUrl"
    ]["uploadUrl"]
    assert _http(url, method="PUT", data=b"new")[0] == 200
    assert (workspace / "datasets/population/v11/a/b.csv").read_bytes() == b"new"
    assert _http(url, method="PUT", data=b"again")[0] == 409
    assert server.summary["new_versions"] == [{"dataset": "population", "version": "v11"}]


def test_runtime_forwarding_write_blocking_and_security(
    runtime_server: tuple[LocalServer, Path, _UpstreamServer],
):
    server, workspace, upstream = runtime_server
    assert _gql(server, "{ me { email } }") == {"data": {"forwarded": True}}
    assert upstream.received[0][0] == f"Bearer {REAL_TOKEN}"

    merged = _gql(server, '{ workspace(slug: "ws") { datasets { items { id } } } }')
    slugs = [i["dataset"]["slug"] for i in merged["data"]["workspace"]["datasets"]["items"]]
    assert slugs == ["remote", "population"]

    upstream.received.clear()
    conn = _gql(
        server,
        'query { connectionBySlug(workspaceSlug: "ws", connectionSlug: "dhis") '
        "{ __typename fields { code value } } }",
    )["data"]["connectionBySlug"]
    assert conn["__typename"] == "DHIS2Connection"
    _gql(
        server,
        "mutation($input: LogPipelineMessageInput!) { logPipelineMessage(input: $input) { success } }",
        input={"priority": "WARNING", "message": "careful"},
    )
    assert server.summary["messages"] == [{"priority": "WARNING", "message": "careful"}]

    refused = _gql(server, 'mutation { createDataset(input: {name: "x"}) { success } }')
    assert "--allow-remote-writes" in refused["errors"][0]["message"]
    assert upstream.received == []

    # Rejects real token and path traversal
    bad_tok = _http(
        f"{server.url}/graphql/",
        method="POST",
        data=b'{"query": "{ me { email } }"}',
        token=REAL_TOKEN,
    )
    assert bad_tok[0] == 401
    assert _http(f"{server.url}/local/datasets/../connections/dhis.json")[0] == 404
    assert _http(f"{server.url}/local/datasets/%2E%2E/connections/dhis.json")[0] == 404

    # Forwards remote writes when `--allow-remote-writes` is enabled
    host, port = upstream.server_address[:2]
    settings = {
        "openhexa_url": f"http://{host!s}:{port}",
        "token": REAL_TOKEN,
        "workspace": "ws",
        "allow_remote_writes": True,
    }
    with _serve(LocalServer(settings, workspace, workspace / "files")) as allowed_srv:
        _gql(allowed_srv, 'mutation { createDataset(input: {name: "x"}) { success } }')
    assert len(upstream.received) == 1


@pytest.mark.workspace
def test_pull_files_and_datasets_from_demo_workspace(
    project: Path, demo_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    for key, value in demo_env.items():
        monkeypatch.setenv(key, value)

    result = _invoke(
        "local", "pull", "files/regional_summary.parquet", "datasets/demo-monthly-sales-parquet"
    )

    assert result.exit_code == 0, result.output
    assert (LOCAL / "files/regional_summary.parquet").stat().st_size > 0
    versions = list((LOCAL / "datasets/demo-monthly-sales-parquet").iterdir())
    assert len(versions) == 1
    assert any(versions[0].iterdir())


def test_local_run_mints_and_revokes_scoped_proxy_session(
    run_project: Path, monkeypatch: pytest.MonkeyPatch
):
    import importlib

    from openhexa.companion.auth import CachedSession, ResolvedCredentials
    from openhexa.companion.cli.common import LazyClient

    local_mod = importlib.import_module("openhexa.companion.cli.local")

    _fake_engine(run_project / "bin", "docker", has_image=True)
    monkeypatch.setattr(
        LazyClient,
        "config",
        lambda _self: ResolvedCredentials(
            url="https://companion.test",
            workspace="ws",
            token="hcs_cached",
            is_companion_login=True,
        ),
    )

    minted: list[str | None] = []
    revoked: list[str] = []
    seen_tokens: list[str] = []

    def fake_mint(url: str, workspace: str, *, level: str | None = None, cache: bool = True):
        assert url == "https://companion.test"
        assert workspace == "ws"
        assert cache is False
        minted.append(level)
        return CachedSession(
            session_id=f"sess-{level}",
            token=f"hcs_{level}",
            workspace=workspace,
            level=level or "read_only",
            expires_at=9999999999,
        )

    def fake_run(_engine: Any, _cmd: Any, _name: Any, settings: dict[str, Any], **_kw: Any):
        seen_tokens.append(settings["token"])
        return 0, False

    monkeypatch.setattr(local_mod, "mint_session", fake_mint)
    monkeypatch.setattr(local_mod, "revoke_session", lambda _u, sid: revoked.append(sid) or True)
    monkeypatch.setattr(local_mod, "_run_container", fake_run)

    default_res = _invoke("local", "run", "pipe")
    write_res = _invoke("local", "run", "pipe", "--allow-remote-writes")

    assert default_res.exit_code == 0, default_res.output
    assert write_res.exit_code == 0, write_res.output
    assert minted == ["read_only", "builder"]
    assert seen_tokens == ["hcs_read_only", "hcs_builder"]
    assert revoked == ["sess-read_only", "sess-builder"]


def test_pull_connection_scaffold_and_step_up_approval(
    project: Path, fake_openhexa: FakeOpenHexa, monkeypatch: pytest.MonkeyPatch
):
    import importlib
    import stat

    from openhexa.companion.auth import ResolvedCredentials
    from openhexa.companion.cli.common import LazyClient

    local_mod = importlib.import_module("openhexa.companion.cli.local")
    fake_openhexa(_connection(None))

    # --scaffold writes non-secret values + empty placeholders with 0600 permissions.
    scaffolded = _invoke("local", "pull", "connections/dhis2", "--scaffold")
    assert scaffolded.exit_code == 0, scaffolded.output
    target = LOCAL / "connections/dhis2.json"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert json.loads(target.read_text())["fields"] == {"url": "https://dhis2.test", "password": ""}

    # Companion login triggers step-up approval when secrets are scrubbed by the proxy.
    orig_get = LazyClient.get

    def get_with_companion_config(self: LazyClient) -> Any:
        self._config = ResolvedCredentials(
            url="https://companion.test",
            workspace="ws",
            token="hcs_tok",
            is_companion_login=True,
        )
        return orig_get(self)

    monkeypatch.setattr(LazyClient, "get", get_with_companion_config)
    monkeypatch.setattr(
        local_mod,
        "pull_connection_secrets",
        lambda url, ws, slug, **_kw: {
            "slug": slug,
            "name": "DHIS2",
            "type": "DHIS2",
            "description": "",
            "fields": {"url": "https://dhis2.test", "password": "approved-secret"},
        },
    )
    approved = _invoke("local", "pull", "connections/dhis2", "--force")
    assert approved.exit_code == 0, approved.output
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert json.loads(target.read_text())["fields"] == {
        "url": "https://dhis2.test",
        "password": "approved-secret",
    }

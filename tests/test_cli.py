"""CLI foundations (exit codes, JSON output, credentials) and high-value command behaviour."""

import json
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from click.testing import CliRunner, Result

from openhexa.companion.cli import main
from openhexa.companion.cli.common import read_parameters

ENV_FILE = Path(__file__).parent.parent / ".env"
Handler = Callable[[dict[str, Any]], dict[str, Any] | httpx2.Response]
FakeOpenHexa = Callable[[Handler], list[str]]

SAVE_ENV = (
    "import json, os, sys; "
    "keys = ['PGHOST', 'PGPORT', 'PGDATABASE', 'PGUSER', 'PGPASSWORD', 'DATABASE_URL']; "
    "open(sys.argv[1], 'w').write(json.dumps({key: os.environ[key] for key in keys})); "
    "sys.exit(7)"
)


def _invoke(*args: str, env: dict[str, str] | None = None, input_text: str | None = None) -> Result:
    return CliRunner().invoke(main, list(args), env=env, input=input_text)


def _missing_connection(body: dict[str, Any]) -> dict[str, Any]:
    if "connectionBySlug" in body["query"]:
        return {"connectionBySlug": None}
    return {"workspace": {"connections": []}}


def test_cli_version_and_missing_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert _invoke("--version").exit_code == 0
    for key in ("OPENHEXA_URL", "OPENHEXA_WORKSPACE", "OPENHEXA_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("OPENHEXA_URL=https://openhexa.test\n")

    result = _invoke("--env-file", str(env_file), "datasets", "list")

    assert result.exit_code == 1
    assert "Missing OPENHEXA_WORKSPACE, OPENHEXA_TOKEN" in result.output


def test_parameters_are_read_as_json_or_strings(tmp_path: Path):
    params_file = tmp_path / "params.json"
    params_file.write_text('{"count": 1, "mode": "bad"}')

    parameters = read_parameters(("count=3", 'words=["a"]', "name=Kinshasa"), params_file)

    assert parameters == {"count": 3, "mode": "bad", "words": ["a"], "name": "Kinshasa"}


def test_invalid_run_id_is_a_clean_error(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENHEXA_URL", "https://openhexa.test")
    monkeypatch.setenv("OPENHEXA_WORKSPACE", "ws")
    monkeypatch.setenv("OPENHEXA_TOKEN", "token")

    result = _invoke("runs", "logs", "not-a-uuid")

    assert result.exit_code == 1
    assert "Error: Invalid run ID 'not-a-uuid'" in result.output


@pytest.mark.parametrize(
    ("args", "handler", "error_type", "exit_code"),
    [
        (["connections", "show", "dhis2"], _missing_connection, "NotFoundError", 3),
        (
            ["workspace", "update", "--homepage", "-"],
            lambda _b: {"updateWorkspace": {"success": False, "errors": ["PERMISSION_DENIED"]}},
            "PermissionDeniedError",
            4,
        ),
        (["datasets", "list"], lambda _b: httpx2.Response(401), "AuthenticationError", 4),
        (["datasets", "list"], lambda _b: httpx2.Response(502), "APIError", 1),
        (["datasets", "list", "--bogus"], lambda _b: {}, "UsageError", 2),
    ],
)
def test_errors_have_an_exit_code_and_json(
    fake_openhexa: FakeOpenHexa,
    args: list[str],
    handler: Handler,
    error_type: str,
    exit_code: int,
):
    fake_openhexa(handler)

    as_text = _invoke(*args, input_text="# Home\n")
    as_json = _invoke(*args, "--json", input_text="# Home\n")

    assert as_text.exit_code == exit_code, as_text.output
    assert "Error: " in as_text.stderr
    assert as_json.exit_code == exit_code, as_json.output
    assert as_json.stdout == ""
    error = json.loads(as_json.stderr)["error"]
    assert error["type"] == error_type
    assert error["message"]


def test_hexa_json_and_token_help(fake_openhexa: FakeOpenHexa):
    fake_openhexa(_missing_connection)
    listed = _invoke("connections", "list", env={"HEXA_JSON": "1"})
    failed = _invoke("connections", "show", "dhis2", env={"HEXA_JSON": "1"})
    assert listed.exit_code == 0
    assert json.loads(listed.stdout) == []
    assert "No connections in workspace ws" in listed.stderr
    assert json.loads(failed.stderr)["error"]["type"] == "NotFoundError"

    fake_openhexa(lambda _b: httpx2.Response(401))
    rejected = _invoke("workspace", "show")
    assert rejected.exit_code == 4
    assert "https://openhexa.test/user/account" in rejected.stderr


def test_cut_list_warns_on_stderr(fake_openhexa: FakeOpenHexa):
    slugs = ["cases", "deaths", "population"]

    def datasets(body: dict[str, Any]) -> dict[str, Any]:
        per_page = body["variables"]["perPage"]
        items = [
            {
                "dataset": {
                    "id": f"id-{s}",
                    "slug": s,
                    "name": s.title(),
                    "description": "",
                    "workspace": {"slug": "ws"},
                    "latestVersion": None,
                    "attributes": [],
                }
            }
            for s in slugs[:per_page]
        ]
        return {"workspace": {"datasets": {"totalPages": 1, "items": items}}}

    fake_openhexa(datasets)
    cut = _invoke("datasets", "list", "-n", "2", "--json")
    complete = _invoke("datasets", "list", "--json")

    assert [item["slug"] for item in json.loads(cut.stdout)] == ["cases", "deaths"]
    assert "use -n" in cut.stderr
    assert len(json.loads(complete.stdout)) == 3
    assert complete.stderr == ""


def test_files_upload_guards_overwrites_and_warns_on_public(
    fake_openhexa: FakeOpenHexa, tmp_path: Path
):
    (tmp_path / "cases.csv").write_text("a\n")

    def existing(_body: dict[str, Any]) -> dict[str, Any]:
        item = {"key": "data/cases.csv", "type": "FILE", "size": 2, "updatedAt": None}
        return {"workspace": {"bucket": {"objects": {"hasNextPage": False, "items": [item]}}}}

    queries = fake_openhexa(existing)
    blocked = _invoke("files", "upload", str(tmp_path / "cases.csv"), "--to", "data")
    assert blocked.exit_code == 1
    assert "--force" in blocked.stderr
    assert not any("prepareObjectUpload" in q for q in queries)

    def public_upload(body: dict[str, Any]) -> dict[str, Any] | httpx2.Response:
        if "url" in body:
            return httpx2.Response(200)
        if "prepareObjectUpload" in body["query"]:
            return {
                "prepareObjectUpload": {
                    "success": True,
                    "errors": [],
                    "uploadUrl": "https://storage.test/up",
                    "headers": None,
                }
            }
        item = {"key": "public/cases.csv", "type": "FILE", "size": 2, "updatedAt": None}
        return {
            "workspace": {
                "bucket": {"object": item, "objects": {"hasNextPage": False, "items": []}}
            }
        }

    fake_openhexa(public_upload)
    warned = _invoke("files", "upload", str(tmp_path / "cases.csv"), "--to", "public")
    assert warned.exit_code == 0, warned.output
    assert "anyone with the link" in warned.stderr


def test_database_exec_passes_pg_env_and_exits_with_child_code(
    fake_openhexa: FakeOpenHexa, tmp_path: Path
):
    def creds(_body: dict[str, Any]) -> dict[str, Any]:
        def make(user: str) -> dict[str, Any]:
            return {
                "host": "db.test",
                "port": 5432,
                "dbName": "ws",
                "username": user,
                "password": f"secret-{user}",
                "url": f"postgresql://{user}:secret-{user}@db.test:5432/ws",
            }

        return {
            "workspace": {
                "database": {"credentials": make("ws"), "readOnlyCredentials": make("ws_ro")}
            }
        }

    fake_openhexa(creds)
    saved = tmp_path / "env.json"

    ro = _invoke("database", "exec", "--", sys.executable, "-c", SAVE_ENV, str(saved))
    assert ro.exit_code == 7
    assert json.loads(saved.read_text())["PGUSER"] == "ws_ro"

    rw = _invoke(
        "database", "exec", "--write", sys.executable, "-c", SAVE_ENV, str(saved), "--json"
    )
    assert rw.exit_code == 7
    assert json.loads(saved.read_text())["PGUSER"] == "ws"

    fake_openhexa(
        lambda _b: {"workspace": {"database": {"credentials": None, "readOnlyCredentials": None}}}
    )
    denied = _invoke("database", "exec", "--", "psql")
    assert denied.exit_code == 4
    assert "only workspace editors and admins" in denied.stderr


def test_database_show_and_query(fake_openhexa: FakeOpenHexa, tmp_path: Path):
    def handler(body: dict[str, Any]) -> dict[str, Any]:
        if "table(name:" in body["query"]:
            return {
                "workspace": {
                    "database": {
                        "table": {
                            "name": "cases",
                            "count": 42,
                            "columns": [{"name": "district", "type": "text"}],
                        }
                    }
                }
            }
        return {
            "workspace": {
                "database": {
                    "executeSQL": {
                        "success": True,
                        "errors": [],
                        "errorMessage": None,
                        "columns": ["district"],
                        "rows": [{"district": "North"}],
                        "truncated": True,
                        "durationMs": 5,
                    }
                }
            }
        }

    fake_openhexa(handler)
    shown = _invoke("database", "show", "cases")
    sql_file = tmp_path / "q.sql"
    sql_file.write_text("select district from cases", encoding="utf-8")
    queried = _invoke("database", "query", "-f", str(sql_file), "-n", "10", "--json")

    assert shown.exit_code == 0
    assert "cases (42 rows)" in shown.stdout
    assert queried.exit_code == 0
    assert json.loads(queried.stdout)["rows"] == [["North"]]


def test_pipelines_update_sets_defaults_before_schedule(fake_openhexa: FakeOpenHexa):
    mutations: list[dict[str, Any]] = []
    version = {
        "id": "00000000-0000-0000-0000-000000000001",
        "name": None,
        "versionNumber": 1,
        "description": None,
        "externalLink": None,
        "createdAt": "2026-11-01T10:00:00+00:00",
        "timeout": None,
        "config": {"region": "north"},
        "parameters": [
            {
                "code": "country",
                "name": "Country",
                "type": "str",
                "required": True,
                "multiple": False,
                "default": None,
                "choices": None,
                "help": None,
            }
        ],
        "pipeline": {"code": "etl", "workspace": {"slug": "ws"}},
    }
    pipeline = {
        "id": "p1",
        "code": "etl",
        "name": "ETL",
        "description": "",
        "type": "zipFile",
        "schedule": None,
        "currentVersion": version,
    }

    def handler(body: dict[str, Any]) -> dict[str, Any]:
        if "updatePipelineVersion(" in body["query"]:
            mutations.append(body["variables"]["input"])
            return {
                "updatePipelineVersion": {
                    "success": True,
                    "errors": [],
                    "pipelineVersion": {**version, "config": body["variables"]["input"]["config"]},
                }
            }
        if "updatePipeline(" in body["query"]:
            mutations.append(body["variables"]["input"])
            return {
                "updatePipeline": {
                    "success": True,
                    "errors": [],
                    "details": None,
                    "pipeline": {**pipeline, "schedule": body["variables"]["input"]["schedule"]},
                }
            }
        return {"pipelineByCode": pipeline}

    fake_openhexa(handler)
    result = _invoke(
        "pipelines", "update", "etl", "--schedule", "0 6 * * 1", "-p", "country=BE", "--json"
    )
    assert result.exit_code == 0, result.output
    assert mutations == [
        {
            "id": "00000000-0000-0000-0000-000000000001",
            "config": {"region": "north", "country": "BE"},
        },
        {"id": "p1", "schedule": "0 6 * * 1"},
    ]


def test_datasets_update_sets_and_deletes_attributes(fake_openhexa: FakeOpenHexa):
    calls: list[tuple[str, dict[str, Any]]] = []
    dataset = {
        "id": "d1",
        "targetId": "t1",
        "slug": "cases",
        "name": "Cases",
        "description": "",
        "workspace": {"slug": "ws"},
        "latestVersion": None,
        "attributes": [{"key": "obsolete", "value": "old", "system": False}],
    }

    def handler(body: dict[str, Any]) -> dict[str, Any]:
        for op in ("updateDataset(", "setMetadataAttribute(", "deleteMetadataAttribute("):
            if op in body["query"]:
                name = op[:-1]
                calls.append((name, body["variables"]["input"]))
                if name == "updateDataset":
                    return {"updateDataset": {"success": True, "errors": [], "dataset": dataset}}
                return {name: {"success": True, "errors": []}}
        return {"datasetLinkBySlug": {"dataset": dataset}}

    fake_openhexa(handler)
    result = _invoke(
        "datasets",
        "update",
        "cases",
        "-d",
        "Updated",
        "--set-attr",
        "year=2026",
        "--set-attr",
        "source=DHIS2",
        "--delete-attr",
        "obsolete",
        "--json",
    )
    assert result.exit_code == 0, result.output
    assert calls == [
        ("updateDataset", {"datasetId": "d1", "description": "Updated"}),
        ("setMetadataAttribute", {"targetId": "t1", "key": "year", "value": 2026}),
        ("setMetadataAttribute", {"targetId": "t1", "key": "source", "value": "DHIS2"}),
        ("deleteMetadataAttribute", {"targetId": "t1", "key": "obsolete"}),
    ]


def test_webapps_download_reports_oversized_skipped_files(
    fake_openhexa: FakeOpenHexa, tmp_path: Path
):
    webapp = {
        "id": "w1",
        "slug": "site",
        "name": "Site",
        "description": "",
        "type": "STATIC",
        "url": "https://site.test/",
        "isPublic": False,
        "allowedOperations": [],
        "source": {"__typename": "GitSource", "publishedVersion": "v1"},
    }

    def handler(body: dict[str, Any]) -> dict[str, Any]:
        if "files(" in body["query"]:
            return {
                "webapp": {
                    "files": [
                        {
                            "path": "big.bin",
                            "type": "file",
                            "size": 12_000_000,
                            "encoding": "BASE64",
                            "tooLarge": True,
                            "content": None,
                        },
                        {
                            "path": "index.html",
                            "type": "file",
                            "size": 4,
                            "encoding": "TEXT",
                            "tooLarge": False,
                            "content": "<h1>",
                        },
                    ]
                }
            }
        return {"webapp": webapp}

    fake_openhexa(handler)
    output = tmp_path / "site"
    result = _invoke("webapps", "download", "site", "-o", str(output), "--json")

    assert result.exit_code == 1
    assert (output / "index.html").read_text() == "<h1>"
    assert not (output / "big.bin").exists()
    assert "Skipped big.bin (12.0 MB)" in result.stderr


@pytest.mark.workspace
def test_delete_needs_confirmation_without_terminal():
    if not ENV_FILE.exists():
        pytest.skip(".env with demo workspace credentials is missing")
    result = _invoke("--env-file", str(ENV_FILE), "files", "delete", "regional_summary.parquet")
    assert result.exit_code == 1
    assert "Add --yes to confirm" in result.output


@pytest.mark.workspace
def test_list_datasets_and_save_query(saved_query_slugs: list[str]):
    if not ENV_FILE.exists():
        pytest.skip(".env with demo workspace credentials is missing")
    env = ["--env-file", str(ENV_FILE)]
    listed = _invoke(*env, "datasets", "list", "--json")
    assert listed.exit_code == 0, listed.output
    assert all("slug" in item and "workspace" in item for item in json.loads(listed.output))

    name = f"companion test {uuid.uuid4().hex[:8]}"
    created = _invoke(
        *env, "queries", "create", name, "-", "--json", input_text="select 1 as one\n"
    )
    assert created.exit_code == 0, created.output
    slug = json.loads(created.output)["slug"]
    saved_query_slugs.append(slug)

    assert slug in _invoke(*env, "search", "-t", "query", name).stdout
    assert "select 1 as one" in _invoke(*env, "queries", "show", slug).stdout

"""Dataset operations, signed file URLs and content-type guessing."""

import json
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from click.testing import CliRunner

from openhexa.companion import Client, NotFoundError, PermissionDeniedError, transport
from openhexa.companion.cli import main
from openhexa.companion.transport import guess_content_type

# Dataset of the demo workspace with a single 505 MB Parquet file.
LARGE_DATASET = "large-parquet-range-request-demo-505-mb"
# Dataset shared with the demo workspace, with more versions than fit in a small page.
SHARED_DATASET = "bikes-in-brussels-6f971d"

VERSION_ID = "6f1d2c1e-8c4b-4f6e-9a57-0d1f3b0b6a11"
PATHS = ["README.md", "data/2023.parquet", "data/2024.parquet"]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("cases.parquet", "application/vnd.apache.parquet"),
        ("data/cases.csv", "text/csv"),
        ("cases.csv.gz", "application/gzip"),
        ("README", "application/octet-stream"),
    ],
)
def test_guess_content_type(path: str, expected: str):
    assert guess_content_type(path) == expected


def _url(path: str) -> str:
    return f"https://storage.test/{path}?signature=x"


def _url_answer(body: dict[str, Any], *, signed: bool = True) -> dict[str, Any]:
    variables = body["variables"]

    def file(path: str) -> dict[str, Any]:
        return {
            "id": path,
            "uri": f"dataset-id/{VERSION_ID}/{path}",
            "size": 10,
            "contentType": "application/octet-stream",
            "downloadUrl": _url(path) if signed else None,
        }

    version: dict[str, Any] = {
        "id": VERSION_ID,
        "name": "v3",
        "changelog": None,
        "createdAt": "2026-11-01T10:00:00+00:00",
        "fileByName": file(variables["path"]) if variables.get("path") in PATHS else None,
    }
    if "perPage" in variables and "files(" in body["query"]:
        page, size = variables["page"], variables["perPage"]
        version["files"] = {
            "totalPages": -(-len(PATHS) // size),
            "items": [file(path) for path in PATHS[(page - 1) * size : page * size]],
        }
    return {
        "datasetLinkBySlug": {
            "dataset": {
                "id": "dataset-id",
                "slug": "pop",
                "workspace": {"slug": "ws"},
                "targetId": "dataset-id",
                "latestVersion": version,
                "version": version,
            }
        }
    }


def _mock_client(answer: Callable[[dict[str, Any]], dict[str, Any]]) -> Client:
    def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"data": answer(json.loads(request.content))})

    return Client(
        "https://openhexa.test", "ws", "token", http_transport=httpx2.MockTransport(respond)
    )


def test_file_urls_of_all_files_span_pages(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(transport, "PAGE_SIZE", 2)
    client = _mock_client(_url_answer)
    version = client.datasets.get_version("pop")

    assert client.datasets.get_file_urls(version) == {path: _url(path) for path in PATHS}
    assert list(client.datasets.get_file_urls(version, limit=1)) == ["README.md"]


def test_file_urls_of_paths_keep_their_order():
    client = _mock_client(_url_answer)
    version = client.datasets.get_version("pop")

    urls = client.datasets.get_file_urls(version, ["data/2024.parquet", "README.md"])

    assert list(urls.items()) == [
        ("data/2024.parquet", _url("data/2024.parquet")),
        ("README.md", _url("README.md")),
    ]


def test_file_urls_of_missing_path_lists_the_files():
    client = _mock_client(_url_answer)
    version = client.datasets.get_version("pop")

    with pytest.raises(NotFoundError, match=r"no file 'data/2025\.parquet'.*data/2024\.parquet"):
        client.datasets.get_file_urls(version, ["README.md", "data/2025.parquet"])


def test_file_urls_need_download_permission():
    client = _mock_client(lambda body: _url_answer(body, signed=False))
    version = client.datasets.get_version("pop")

    with pytest.raises(PermissionDeniedError, match="download"):
        client.datasets.get_file_urls(version)
    with pytest.raises(PermissionDeniedError, match="download"):
        client.datasets.get_file_urls(version, ["README.md"])


def test_cli_prints_paths_and_urls(fake_openhexa: Callable[..., list[str]]):
    fake_openhexa(_url_answer)

    plain = CliRunner().invoke(main, ["datasets", "urls", "pop", "-n", "2"])
    as_json = CliRunner().invoke(main, ["datasets", "urls", "pop", "README.md", "--json"])

    assert plain.exit_code == 0, plain.output
    assert plain.stdout.splitlines() == [
        f"README.md\t{_url('README.md')}",
        f"data/2023.parquet\t{_url('data/2023.parquet')}",
    ]
    assert "Version v3" in plain.stderr
    assert "use -n to show more" in plain.stderr
    assert json.loads(as_json.stdout) == {
        "dataset": "pop",
        "version": "v3",
        "version_id": VERSION_ID,
        "urls": {"README.md": _url("README.md")},
    }


@pytest.mark.workspace
def test_workspace_homepage(client: Client):
    original = client.get_workspace().description
    try:
        updated = client.update_homepage(original + "\n\nEdited by the companion tests.")
        assert updated.description.endswith("Edited by the companion tests.")
    finally:
        client.update_homepage(original)
    assert client.get_workspace().description == original


@pytest.mark.workspace
def test_read_byte_ranges_of_large_file(client: Client):
    assert LARGE_DATASET in {dataset.slug for dataset in client.datasets.list()}
    version = client.datasets.get_version(LARGE_DATASET)
    [file] = client.datasets.list_files(version)
    assert file.size > 500_000_000

    with client.datasets.read(file, length=4) as stream:
        assert stream.read() == b"PAR1"
    with client.datasets.read(file, offset=file.size - 4) as stream:
        assert stream.read() == b"PAR1"


@pytest.mark.workspace
def test_versions_span_several_pages(client: Client, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(transport, "PAGE_SIZE", 10)
    dataset = client.datasets.get(SHARED_DATASET)
    assert dataset.workspace != client.workspace

    versions = client.datasets.list_versions(SHARED_DATASET)
    assert len(versions) > 10
    assert len({version.id for version in versions}) == len(versions)
    assert versions[0].name == dataset.latest_version


@pytest.mark.workspace
def test_find_shared_dataset_and_version_again(client: Client):
    latest = client.datasets.get_version(SHARED_DATASET)
    dataset = client.datasets.get(SHARED_DATASET)
    assert client.datasets.get(dataset.reference) == dataset

    found = client.datasets.get_version(dataset.reference, version_id=latest.id)
    assert found == latest
    with pytest.raises(NotFoundError, match=SHARED_DATASET):
        client.datasets.get(f"{client.workspace}/{SHARED_DATASET}")


@pytest.mark.workspace
def test_unknown_version_lists_valid_names(client: Client):
    latest = client.datasets.get(SHARED_DATASET).latest_version
    with pytest.raises(NotFoundError, match=re.escape(f"'{latest}'")):
        client.datasets.get_version(SHARED_DATASET, "no-such-version")


@pytest.mark.workspace
def test_publish_dataset(client: Client, tmp_path: Path):
    dataset = client.datasets.create(f"companion test {uuid.uuid4().hex[:8]}", "Temporary")
    try:
        version = client.datasets.create_version(dataset.slug, "v1", changelog="First")
        local = tmp_path / "cases.csv"
        local.write_text("district,cases\nA,1\n")
        client.datasets.upload(version, local)
        client.datasets.upload(version, b'{"a": 1}', path="meta/info.json")

        assert client.datasets.get_version(dataset.slug).name == "v1"
        files = {file.path: file for file in client.datasets.list_files(version)}
        assert set(files) == {"cases.csv", "meta/info.json"}
        assert files["cases.csv"].content_type == "text/csv"
        with client.datasets.read(client.datasets.get_file(version, "cases.csv")) as stream:
            assert stream.read() == local.read_bytes()

        client.datasets.set_attribute(dataset.slug, "source", "DHIS2")
        updated = client.datasets.set_attribute(dataset.slug, "countries", ["COD", "SEN"])
        assert updated.attributes == {"source": "DHIS2", "countries": ["COD", "SEN"]}
        assert client.datasets.delete_attribute(dataset.slug, "source").attributes == {
            "countries": ["COD", "SEN"]
        }

        assert client.datasets.update(dataset.slug, description="Cases").description == "Cases"
        second = client.datasets.create_version(dataset.slug, "v2")
        client.datasets.delete_version(second)
        assert client.datasets.get_version(dataset.slug) == version
    finally:
        client.datasets.delete(dataset.slug)

    with pytest.raises(NotFoundError, match=dataset.slug):
        client.datasets.get(dataset.slug)

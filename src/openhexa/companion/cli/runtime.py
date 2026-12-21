"""Standalone in-container runtime and local OpenHEXA API for `hexa local run`.

This single file is copied into the pipeline container image (which does not have
`openhexa-companion` installed), so it uses only the standard library and `graphql-core`
(a dependency of `openhexa.sdk`).

How a local run works:
  1. `hexa local run` mounts the pipeline code at `/home/jovyan/pipeline`, local
     workspace files at `/home/jovyan/workspace`, and optional local dataset/connection
     copies under `/hexa/workspace/`. It starts `python /hexa/runtime/runtime.py` and
     passes run settings (real OpenHEXA URL, real token, workspace slug, parameters,
     `allow_remote_writes`) as one JSON line on stdin.
  2. `main()` starts `LocalServer` on `127.0.0.1:<port>` with a throwaway `HEXA_TOKEN`
     (so the real workspace token never enters the pipeline's environment), then runs
     the image's normal `entrypoint.sh pipeline run` with `HEXA_SERVER_URL` pointed at
     that loopback server. To `openhexa.sdk`, the loopback server looks like OpenHEXA.
  3. Every GraphQL call from `openhexa.sdk` goes to `POST /graphql/`:
     - Run lifecycle (`logPipelineMessage`, `addPipelineOutput`, `updatePipelineHeartbeat`,
       `getFileByPath`) is always answered locally and recorded in `server.summary`.
     - Local copies (`connectionBySlug`, `datasetLinkBySlug`, and `workspace.datasets`)
       are served from `/hexa/workspace/` when present. Local datasets receive synthetic
       IDs (`local:dataset:<slug>`, `local:version:<slug>/<ver>`,
       `local:file:<slug>/<ver>/<path>`) so follow-up SDK queries, downloads, and
       `create_version()` uploads stay local via `GET`/`PUT /local/datasets/...`.
     - Everything else is forwarded to the real OpenHEXA GraphQL API using the real
       token — except write mutations (anything other than queries and
       `prepareVersionFileDownload`), which are refused unless `allow_remote_writes`
       is true.
  4. When the pipeline exits, `main()` writes `/hexa/run/summary.json` for `hexa local
     run` to display and exits with the pipeline's exit code.
"""

# ruff: noqa: T201 (in-container entrypoint prints pipeline logs and refusal notices)

import base64
import json
import mimetypes
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NamedTuple

from graphql import GraphQLError, OperationDefinitionNode, parse, value_from_ast_untyped
from graphql.language import FieldNode

LOCAL_WORKSPACE = Path("/hexa/workspace")
FILES_DIR = Path("/home/jovyan/workspace")
SUMMARY_PATH = Path("/hexa/run/summary.json")
ENTRYPOINT = "/usr/local/bin/entrypoint.sh"
LOCAL_DATASETS_URL_PREFIX = "/local/datasets/"
# GraphQL mutations that only read data and can safely be forwarded in read-only local runs.
READ_ONLY_MUTATIONS = {"prepareVersionFileDownload"}
CONNECTION_TYPENAMES = {
    "CUSTOM": "CustomConnection",
    "DHIS2": "DHIS2Connection",
    "GCS": "GCSConnection",
    "IASO": "IASOConnection",
    "POSTGRESQL": "PostgreSQLConnection",
    "S3": "S3Connection",
}
FORWARD_TIMEOUT = 120


def main() -> int:
    """Start the local OpenHEXA server, run the pipeline entrypoint, and save its summary."""
    settings = json.loads(sys.stdin.readline())
    sys.stdin.close()

    server = LocalServer(settings, LOCAL_WORKSPACE, FILES_DIR)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("HEXA_", "WORKSPACE_"))
    }
    environment.update(
        {
            "HEXA_ENVIRONMENT": "LOCAL_PIPELINE",
            "HEXA_SERVER_URL": server.url,
            "HEXA_TOKEN": server.run_token,
            "HEXA_WORKSPACE": settings["workspace"],
            "HEXA_RUN_ID": settings["run_id"],
            "HEXA_PIPELINE_CODE": settings["pipeline_code"],
            "HEXA_PIPELINE_NAME": settings["pipeline_code"],
            "HEXA_PIPELINE_TYPE": "zipFile",
            # `current_run.add_file_output` builds an output URI from this env var.
            "WORKSPACE_BUCKET_NAME": "local",
            "PYTHONUNBUFFERED": "1",
        }
    )

    config = base64.b64encode(json.dumps(settings["parameters"]).encode()).decode()
    started = time.monotonic()
    # Own process group so signals reach the pipeline (entrypoint.sh does not forward them).
    child = subprocess.Popen(
        [ENTRYPOINT, "pipeline", "run", f"--config={config}"],
        cwd="/home/jovyan",
        env=environment,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )

    def forward_signal(signum: int, _frame: object) -> None:
        try:
            os.killpg(child.pid, signum)
        except ProcessLookupError:
            pass

    signal.signal(signal.SIGINT, forward_signal)
    signal.signal(signal.SIGTERM, forward_signal)

    exit_code = child.wait()
    exit_code = exit_code if exit_code >= 0 else 128 - exit_code
    summary = {
        **server.summary,
        "exit_code": exit_code,
        "duration_seconds": round(time.monotonic() - started, 1),
    }
    SUMMARY_PATH.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    server.shutdown()
    return exit_code


class _RootField(NamedTuple):
    name: str
    alias: str
    args: dict[str, Any]
    nested: dict[str, dict[str, Any]]


class LocalServer(ThreadingHTTPServer):
    """Loopback HTTP server serving `/graphql/` and `/local/datasets/` during a local run."""

    daemon_threads = True

    def __init__(self, settings: dict[str, Any], workspace_dir: Path, files_dir: Path) -> None:
        super().__init__(("127.0.0.1", 0), _HTTPHandler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        # Throwaway token given to the pipeline so the real workspace token never enters its env.
        self.run_token = secrets.token_urlsafe(32)
        self.settings = settings
        self.datasets_dir = workspace_dir / "datasets"
        self.connections_dir = workspace_dir / "connections"
        self.files_dir = files_dir
        self._lock = threading.Lock()
        self.summary: dict[str, list[Any]] = {
            "messages": [],
            "outputs": [],
            "new_versions": [],
            "refused": [],
        }

    def handle_graphql(self, body: dict[str, Any]) -> tuple[int, bytes]:
        """Answer a GraphQL request from local copies, forward it to OpenHEXA, or refuse it."""
        try:
            operation, fields = _parse_graphql(body)
        except ValueError as err:
            return _graphql_error(f"Local run refused a request: {err}.")

        results = [self._answer_locally(f) for f in fields]
        handled = [data for was_handled, data in results if was_handled]
        if not handled:
            return self._forward_or_refuse(operation, fields, body)
        if len(fields) > 1:
            return _graphql_error(
                "Local run refused a request: it mixes fields answered from the local copy "
                "with others; send them in separate requests."
            )
        return 200, json.dumps({"data": {fields[0].alias: handled[0]}}).encode()

    def _answer_locally(self, field: _RootField) -> tuple[bool, Any]:
        """Handle one GraphQL root field locally; returns `(True, value)` or `(False, None)`."""
        args = field.args
        workspace = self.settings["workspace"]
        match field.name:
            # Pipeline run lifecycle (always handled locally).
            case "logPipelineMessage":
                data = args["input"]
                level = data.get("priority", "INFO")
                message = str(data.get("message", ""))
                self._record("messages", {"priority": level, "message": message})
                now = datetime.now(UTC).replace(microsecond=0).isoformat()
                print(f"{now} {level} {message}", flush=True)
                return True, {"success": True, "errors": []}

            case "addPipelineOutput":
                data = args["input"]
                if data.get("type") == "file":
                    path = _safe_path(self.files_dir, data.get("name"))
                    if path is None or not path.exists():
                        return True, {"success": False, "errors": ["FILE_NOT_FOUND"]}
                self._record("outputs", {"type": data.get("type"), "name": data.get("name")})
                return True, {"success": True, "errors": []}

            case "updatePipelineHeartbeat":
                return True, {"success": True, "errors": []}

            case "getFileByPath":
                path = _safe_path(self.files_dir, args.get("path"))
                if path is None or not path.exists():
                    return True, None
                key = path.relative_to(self.files_dir.resolve()).as_posix()
                return True, {
                    "key": key,
                    "name": path.name,
                    "path": key,
                    "size": path.stat().st_size if path.is_file() else None,
                    "type": "FILE" if path.is_file() else "DIRECTORY",
                    "updatedAt": _mtime_iso(path),
                }

            # Local connection override.
            case "connectionBySlug":
                slug = args.get("connectionSlug")
                if args.get("workspaceSlug") != workspace or not _is_single_segment(slug):
                    return False, None
                path = self.connections_dir / f"{slug}.json"
                if not path.is_file():
                    return False, None
                data = json.loads(path.read_text(encoding="utf-8"))
                kind = data["type"].upper()
                return True, {
                    "__typename": CONNECTION_TYPENAMES[kind],
                    "type": kind,
                    "fields": [{"code": k, "value": v} for k, v in data["fields"].items()],
                }

            # Local dataset reads and writes.
            case "datasetLinkBySlug":
                slug = args.get("datasetSlug")
                if args.get("workspaceSlug") != workspace or not self._has_local_dataset(slug):
                    return False, None
                return True, {"id": f"local:link:{slug}", "dataset": self._dataset_dict(str(slug))}

            case "dataset":
                return self._local_dataset_versions(args, field.nested)

            case "datasetVersion":
                return self._local_version_files(args, field.nested)

            case "prepareVersionFileDownload":
                parts = _parse_local_id(args["input"].get("fileId"), "file")
                if parts is None:
                    return False, None
                download_url = (
                    f"{self.url}{LOCAL_DATASETS_URL_PREFIX}{urllib.parse.quote('/'.join(parts))}"
                )
                return True, {"success": True, "errors": [], "downloadUrl": download_url}

            case "createDatasetVersion":
                return self._create_local_version(args["input"])

            case "generateDatasetUploadUrl":
                return self._local_upload_url(args["input"])

            case "createDatasetVersionFile":
                return self._confirm_local_upload(args["input"])

            case _:
                return False, None

    def _local_dataset_versions(
        self, args: dict[str, Any], nested: dict[str, dict[str, Any]]
    ) -> tuple[bool, Any]:
        parts = _parse_local_id(args.get("id"), "dataset")
        if parts is None:
            return False, None
        slug = parts[0]
        if not self._has_local_dataset(slug):
            return True, None
        data = self._dataset_dict(slug)
        versions = [self._version_dict(p) for p in reversed(self._sorted_versions(slug))]
        data["versions"] = _paginate(versions, nested.get("versions", {}))
        return True, data

    def _local_version_files(
        self, args: dict[str, Any], nested: dict[str, dict[str, Any]]
    ) -> tuple[bool, Any]:
        version_id = args.get("id")
        if _parse_local_id(version_id, "version") is None:
            return False, None
        version_dir = self._local_version_dir(version_id)
        if version_dir is None:
            return True, None
        data = self._version_dict(version_dir)
        files = sorted(p for p in version_dir.resolve().rglob("*") if p.is_file())
        data["files"] = _paginate(
            [self._file_dict(version_dir, p) for p in files], nested.get("files", {})
        )
        if "fileByName" in nested:
            path = _safe_path(version_dir, nested["fileByName"].get("name"))
            data["fileByName"] = (
                self._file_dict(version_dir, path) if path and path.is_file() else None
            )
        return True, data

    def _create_local_version(self, data: dict[str, Any]) -> tuple[bool, Any]:
        parts = _parse_local_id(data.get("datasetId"), "dataset")
        if parts is None:
            return False, None
        slug, name = parts[0], str(data.get("name", ""))
        if not self._has_local_dataset(slug):
            return True, {"success": False, "errors": ["DATASET_NOT_FOUND"], "version": None}
        if not _is_single_segment(name):
            return True, {"success": False, "errors": ["INVALID_NAME"], "version": None}
        version_dir = self.datasets_dir / slug / name
        try:
            version_dir.mkdir()
        except FileExistsError:
            return True, {"success": False, "errors": ["DUPLICATE_NAME"], "version": None}
        self._record("new_versions", {"dataset": slug, "version": name})
        return True, {"success": True, "errors": [], "version": self._version_dict(version_dir)}

    def _local_upload_url(self, data: dict[str, Any]) -> tuple[bool, Any]:
        version_id = data.get("versionId")
        if _parse_local_id(version_id, "version") is None:
            return False, None
        version_dir = self._local_version_dir(version_id)
        path = _safe_path(version_dir, data.get("uri")) if version_dir else None
        if path is None:
            return True, {"success": False, "errors": ["INVALID_URI"]}
        if path.exists():
            return True, {"success": False, "errors": ["ALREADY_EXISTS"]}
        relative = path.relative_to(self.datasets_dir.resolve()).as_posix()
        content_type = (
            data.get("contentType")
            or mimetypes.guess_type(path.name)[0]
            or "application/octet-stream"
        )
        return True, {
            "success": True,
            "errors": [],
            "uploadUrl": f"{self.url}{LOCAL_DATASETS_URL_PREFIX}{urllib.parse.quote(relative)}",
            "headers": {"Content-Type": content_type},
        }

    def _confirm_local_upload(self, data: dict[str, Any]) -> tuple[bool, Any]:
        version_id = data.get("versionId")
        if _parse_local_id(version_id, "version") is None:
            return False, None
        version_dir = self._local_version_dir(version_id)
        path = _safe_path(version_dir, data.get("uri")) if version_dir else None
        if version_dir is None or path is None or not path.is_file():
            return True, {"success": False, "errors": ["FILE_NOT_UPLOADED"], "file": None}
        return True, {"success": True, "errors": [], "file": self._file_dict(version_dir, path)}

    def _forward_or_refuse(
        self,
        operation: str,
        fields: list[_RootField],
        body: dict[str, Any],
    ) -> tuple[int, bytes]:
        field_names = [f.name for f in fields]
        is_write = operation != "query" and not set(field_names) <= READ_ONLY_MUTATIONS
        if is_write and not self.settings.get("allow_remote_writes"):
            joined = ", ".join(field_names)
            self._record("refused", joined)
            message = (
                f"Local run refused the remote write {joined}: local runs do not change the "
                "workspace. Use a local copy (for example `hexa local pull datasets/SLUG`), "
                "or run again with `hexa local run --allow-remote-writes`."
            )
            print(f"hexa: {message}", file=sys.stderr, flush=True)
            return _graphql_error(message)

        status, content = self._forward_to_openhexa(body)
        if status == 200 and any(f.name == "workspace" for f in fields):
            response = json.loads(content)
            for field in fields:
                if field.name == "workspace" and response.get("data"):
                    self._merge_local_datasets(response["data"].get(field.alias))
            return 200, json.dumps(response).encode()
        return status, content

    def _forward_to_openhexa(self, body: dict[str, Any]) -> tuple[int, bytes]:
        request = urllib.request.Request(
            self.settings["openhexa_url"].rstrip("/") + "/graphql/",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {self.settings['token']}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=FORWARD_TIMEOUT) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as err:
            return err.code, err.read()
        except urllib.error.URLError as err:
            return _graphql_error(f"Cannot reach OpenHEXA: {err.reason}")

    def _merge_local_datasets(self, workspace: dict[str, Any] | None) -> None:
        """Replace remote datasets with local copies in `workspace { datasets { items } }`."""
        if not workspace or "datasets" not in workspace or not self.datasets_dir.is_dir():
            return
        local_slugs = sorted(p.name for p in self.datasets_dir.iterdir() if p.is_dir())
        items = [
            i for i in workspace["datasets"]["items"] if i["dataset"]["slug"] not in local_slugs
        ]
        items += [
            {"id": f"local:link:{slug}", "dataset": self._dataset_dict(slug)}
            for slug in local_slugs
        ]
        workspace["datasets"]["items"] = items

    def _record(self, key: str, item: object) -> None:
        with self._lock:
            self.summary[key].append(item)

    def _has_local_dataset(self, slug: object) -> bool:
        return _is_single_segment(slug) and (self.datasets_dir / str(slug)).is_dir()

    def _local_version_dir(self, version_id: object) -> Path | None:
        parts = _parse_local_id(version_id, "version")
        if parts is None or len(parts) != 2 or not self._has_local_dataset(parts[0]):
            return None
        path = self.datasets_dir / parts[0] / parts[1]
        return path if _is_single_segment(parts[1]) and path.is_dir() else None

    def _sorted_versions(self, slug: str) -> list[Path]:
        paths = [p for p in (self.datasets_dir / slug).iterdir() if p.is_dir()]
        return sorted(
            paths,
            key=lambda p: [
                (0, int(part)) if part.isdigit() else (1, part.lower())
                for part in re.split(r"(\d+)", p.name)
            ],
        )

    def _dataset_dict(self, slug: str) -> dict[str, Any]:
        versions = self._sorted_versions(slug)
        return {
            "id": f"local:dataset:{slug}",
            "slug": slug,
            "name": slug,
            "description": "Local copy",
            "workspace": {"slug": self.settings["workspace"]},
            "latestVersion": self._version_dict(versions[-1]) if versions else None,
        }

    def _version_dict(self, path: Path) -> dict[str, Any]:
        return {
            "id": f"local:version:{path.parent.name}/{path.name}",
            "name": path.name,
            "description": None,
            "changelog": None,
            "createdAt": _mtime_iso(path),
        }

    def _file_dict(self, version_dir: Path, path: Path) -> dict[str, Any]:
        relative = path.relative_to(version_dir.resolve()).as_posix()
        uri = f"{version_dir.parent.name}/{version_dir.name}/{relative}"
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return {
            "id": f"local:file:{uri}",
            "uri": uri,
            "filename": path.name,
            "contentType": content_type,
            "size": path.stat().st_size,
            "createdAt": _mtime_iso(path),
        }


class _HTTPHandler(BaseHTTPRequestHandler):
    """Serves GraphQL at `/graphql/` and local dataset files at `/local/datasets/`."""

    server: LocalServer  # pyrefly: ignore[bad-override-mutable-attribute]
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if urllib.parse.urlsplit(self.path).path.rstrip("/") != "/graphql":
            self._send(404)
            return
        expected = f"Bearer {self.server.run_token}"
        if not secrets.compare_digest(self.headers.get("Authorization", ""), expected):
            self._send(401, b'{"errors": [{"message": "Invalid token."}]}', "application/json")
            return
        try:
            status, content = self.server.handle_graphql(json.loads(body or b"{}"))
        except Exception as err:  # noqa: BLE001 — HTTP boundary returns GraphQL error to SDK
            traceback.print_exc()
            status, content = _graphql_error(f"Local server error: {err!r}")
        self._send(status, content, "application/json")

    def do_GET(self) -> None:
        path = self._dataset_file_path()
        if path is None or not path.is_file():
            self._send(404)
            return
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(path.stat().st_size))
        self.end_headers()
        with path.open("rb") as source:
            shutil.copyfileobj(source, self.wfile)

    def do_PUT(self) -> None:
        """Write a new file into an existing local dataset version; never overwrite."""
        length = int(self.headers.get("Content-Length") or 0)
        path = self._dataset_file_path()
        datasets_dir = self.server.datasets_dir
        parts = path.relative_to(datasets_dir.resolve()).parts if path else ()
        if path is None or len(parts) < 3 or not datasets_dir.joinpath(*parts[:2]).is_dir():
            self.rfile.read(length)
            self._send(404)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        remaining = length
        try:
            with path.open("xb") as target:
                while remaining > 0 and (chunk := self.rfile.read(min(remaining, 1 << 20))):
                    target.write(chunk)
                    remaining -= len(chunk)
        except FileExistsError:
            self.rfile.read(length)
            self._send(409, b"File already exists")
            return
        if remaining > 0:
            path.unlink()
            self._send(400, b"Incomplete upload")
            return
        self._send(200)

    def _send(self, status: int, body: bytes = b"", content_type: str = "text/plain") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _dataset_file_path(self) -> Path | None:
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if not path.startswith(LOCAL_DATASETS_URL_PREFIX):
            return None
        return _safe_path(self.server.datasets_dir, path.removeprefix(LOCAL_DATASETS_URL_PREFIX))


def _parse_graphql(body: dict[str, Any]) -> tuple[str, list[_RootField]]:
    """Parse a single-operation GraphQL request into `(operation_type, root_fields)`."""
    try:
        document = parse(body.get("query") or "")
    except GraphQLError as err:
        raise ValueError(f"the request is not valid GraphQL ({err.message})") from None
    operations = [d for d in document.definitions if isinstance(d, OperationDefinitionNode)]
    if len(operations) != 1:
        raise ValueError("the request must hold exactly one operation")
    selections = operations[0].selection_set.selections
    if not all(isinstance(s, FieldNode) for s in selections):
        raise ValueError("the request uses fragments at its root")
    variables = body.get("variables") or {}
    fields = []
    for node in selections:
        if not isinstance(node, FieldNode):
            continue
        alias = node.alias.value if node.alias else node.name.value
        args = {a.name.value: value_from_ast_untyped(a.value, variables) for a in node.arguments}
        nested: dict[str, dict[str, Any]] = {}
        pending = list(node.selection_set.selections) if node.selection_set else []
        while pending:
            child = pending.pop()
            if isinstance(child, FieldNode):
                nested.setdefault(
                    child.name.value,
                    {
                        a.name.value: value_from_ast_untyped(a.value, variables)
                        for a in child.arguments
                    },
                )
                if child.selection_set:
                    pending.extend(child.selection_set.selections)
        fields.append(_RootField(node.name.value, alias, args, nested))
    return operations[0].operation.value, fields


def _safe_path(root: Path, relative: object) -> Path | None:
    """Resolve `relative` under `root`, returning `None` if it escapes `root`."""
    if not isinstance(relative, str) or not relative or relative.startswith("/"):
        return None
    root = root.resolve()
    path = (root / relative).resolve()
    return path if path.is_relative_to(root) and path != root else None


def _is_single_segment(name: object) -> bool:
    return isinstance(name, str) and name not in {"", ".", ".."} and "/" not in name


def _parse_local_id(value: object, kind: str) -> list[str] | None:
    """Extract parts from a synthetic `local:<kind>:...` ID, or `None` for remote IDs."""
    prefix = f"local:{kind}:"
    if not isinstance(value, str) or not value.startswith(prefix):
        return None
    return value.removeprefix(prefix).split("/", 2)


def _paginate(items: list[Any], args: dict[str, Any]) -> dict[str, Any]:
    page = int(args.get("page") or 1)
    per_page = int(args.get("perPage") or 15)
    start = (page - 1) * per_page
    return {
        "items": items[start : start + per_page],
        "totalPages": max(1, -(-len(items) // per_page)),
        "totalItems": len(items),
        "pageNumber": page,
    }


def _mtime_iso(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).replace(microsecond=0).isoformat()


def _graphql_error(message: str) -> tuple[int, bytes]:
    return 200, json.dumps({"errors": [{"message": message}]}).encode()


if __name__ == "__main__":
    sys.exit(main())

"""Pipeline packaging, deployment, scheduling and runs."""

import base64
import io
import time
import uuid
import zipfile
from pathlib import Path

import pytest

from openhexa.companion import APIError, Client, InvalidInputError, NotFoundError
from openhexa.companion.pipelines import package_pipeline
from openhexa.companion.runs import Run

# Pipeline of the demo workspace with several versions and finished runs.
DEMO_PIPELINE = "pi-demo-monthly-quality"
# Seconds to wait for a run of the test pipeline to finish.
RUN_TIMEOUT = 300

PIPELINE_CODE = """
from openhexa.sdk import current_run, parameter, pipeline


@pipeline(name="companion test", timeout=600)
@parameter("greeting", type=str, default="hello")
def companion_test(greeting):
    current_run.log_info(f"{greeting} from {VERSION}")


VERSION = "{version}"

if __name__ == "__main__":
    companion_test()
"""

SCHEDULED_CODE = """
from openhexa.sdk import parameter, pipeline


@pipeline(name="companion schedule test")
@parameter("country", type=str, required=True)
@parameter("year", type=int, default=2025)
def companion_schedule_test(country, year):
    pass
"""


def test_package_pipeline_skips_local_files(tmp_path: Path):
    files = [
        "pipeline.py",
        "lib/helpers.py",
        ".env",
        ".venv/lib/site.py",
        "lib/__pycache__/helpers.pyc",
        "workspace/data.csv",
    ]
    for name in files:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("")
    (tmp_path / "pipeline.py").write_text('@pipeline(name="x", timeout=120)\ndef x():\n    pass\n')

    encoded, timeout = package_pipeline(tmp_path)

    with zipfile.ZipFile(io.BytesIO(base64.b64decode(encoded))) as archive:
        assert sorted(archive.namelist()) == ["lib/helpers.py", "pipeline.py"]
    assert timeout == 120


def test_package_pipeline_reports_syntax_errors(tmp_path: Path):
    (tmp_path / "pipeline.py").write_text("def broken(:\n")

    with pytest.raises(InvalidInputError, match="line 1"):
        package_pipeline(tmp_path)


@pytest.mark.parametrize(
    ("status", "finished"),
    [("queued", False), ("running", False), ("success", True), ("failed", True), ("new", False)],
)
def test_run_knows_whether_it_finished(status: str, finished: bool):
    run = Run.model_validate(
        {"id": "run", "pipeline": {"code": "etl"}, "status": status, "progress": 0}
    )

    assert run.status == status
    assert run.finished is finished


@pytest.mark.workspace
def test_deploy_and_run(client: Client, tmp_path: Path):
    source = tmp_path / "pipeline"
    source.mkdir()
    (source / "pipeline.py").write_text(PIPELINE_CODE.replace("{version}", "first"))
    (source / ".env").write_text("SECRET=1\n")

    first = client.pipelines.create(f"companion test {uuid.uuid4().hex[:8]}", source)
    try:
        assert first.timeout == 600
        assert [parameter.code for parameter in first.parameters] == ["greeting"]
        assert [file.path for file in client.pipelines.list_files(first)] == ["pipeline.py"]

        (source / "pipeline.py").write_text(PIPELINE_CODE.replace("{version}", "second"))
        second = client.pipelines.publish(first.pipeline, source, version_name="second")
        assert second.label == "second [v2]"
        assert client.pipelines.get_version(first.pipeline).id == second.id

        run = client.runs.start(second, {"greeting": "hi"})
        deadline = time.monotonic() + RUN_TIMEOUT
        while not run.finished and time.monotonic() < deadline:
            time.sleep(5)
            run = client.runs.get(run.id)
        assert run.status == "success", run.logs

        messages = [message.message for message in run.messages]
        assert "hi from second" in messages
        succeeded = client.pipelines.list(last_run_status="success")
        assert first.pipeline in {pipeline.code for pipeline in succeeded}

        client.pipelines.delete_version(second)
        assert client.pipelines.get_version(first.pipeline).id == first.id
    finally:
        client.pipelines.delete(first.pipeline)

    with pytest.raises(NotFoundError, match=first.pipeline):
        client.pipelines.get(first.pipeline)


@pytest.mark.workspace
def test_unknown_parameter_is_refused(client: Client):
    version = client.pipelines.get_version(DEMO_PIPELINE)

    with pytest.raises(InvalidInputError, match="'mode'"):
        client.runs.start(version, {"no_such_parameter": 1})


@pytest.mark.workspace
def test_update_pipeline_and_its_defaults(client: Client, tmp_path: Path):
    (tmp_path / "pipeline.py").write_text(SCHEDULED_CODE)
    name = f"companion test {uuid.uuid4().hex[:8]}"
    version = client.pipelines.create(name, tmp_path)
    code = version.pipeline
    try:
        with pytest.raises(APIError, match="country") as refused:
            client.pipelines.update(code, schedule="0 6 * * 1")
        assert refused.value.codes == ("MISSING_VERSION_CONFIG",)

        with pytest.raises(InvalidInputError, match="no parameter 'region'"):
            client.pipelines.set_defaults(version, {"region": "north"})
        version = client.pipelines.set_defaults(version, {"country": "BE"})
        version = client.pipelines.set_defaults(version, {"year": 2026})
        assert version.config == {"country": "BE", "year": 2026}

        updated = client.pipelines.update(code, description="Weekly", schedule="0 6 * * 1")
        assert (updated.description, updated.schedule) == ("Weekly", "0 6 * * 1")
        assert client.pipelines.update(code, unschedule=True).schedule is None
    finally:
        client.pipelines.delete(code)

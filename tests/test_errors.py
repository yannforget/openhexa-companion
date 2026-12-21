"""Error mapping for responses the demo workspace cannot produce on demand."""

import httpx2
import pytest

from openhexa.companion import APIError, Client, PermissionDeniedError


def _client(response: httpx2.Response) -> Client:
    transport = httpx2.MockTransport(lambda _request: response)
    return Client("https://openhexa.test", "ws", "token", http_transport=transport)


def test_mutation_error_codes_are_kept():
    result = {"success": False, "errors": ["PERMISSION_DENIED"], "dataset": None}
    client = _client(httpx2.Response(200, json={"data": {"createDataset": result}}))

    with pytest.raises(PermissionDeniedError, match="may not create datasets") as error:
        client.datasets.create("Cases")

    assert error.value.codes == ("PERMISSION_DENIED",)


def test_server_error_names_the_host():
    client = _client(httpx2.Response(502, text="Bad Gateway"))

    with pytest.raises(APIError, match=r"openhexa\.test returned HTTP 502"):
        client.get_workspace()


def test_request_too_large_is_explained(tmp_path):
    (tmp_path / "pipeline.py").write_text("")
    client = _client(httpx2.Response(413, json={"error": "REQUEST_TOO_LARGE"}))

    with pytest.raises(APIError, match="larger than this OpenHEXA instance accepts") as error:
        client.pipelines.publish("cases", tmp_path)

    assert error.value.codes == ("REQUEST_TOO_LARGE",)


def test_forbidden_graphql_error_raises_permission_denied():
    body = {"errors": [{"message": "Blocked by policy", "extensions": {"code": "FORBIDDEN"}}]}
    client = _client(httpx2.Response(403, json=body))

    with pytest.raises(PermissionDeniedError, match="Blocked by policy") as error:
        client.get_workspace()

    assert error.value.codes == ("FORBIDDEN",)


def test_base_url_path_prefix_is_preserved():
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return httpx2.Response(
            200,
            json={
                "data": {
                    "workspace": {
                        "slug": "ws",
                        "name": "WS",
                        "description": "",
                        "configuration": {},
                        "dockerImage": None,
                    }
                }
            },
        )

    client = Client(
        "https://companion.test/proxy/ws",
        "ws",
        "token",
        http_transport=httpx2.MockTransport(handler),
    )
    client.get_workspace()

    assert seen == ["https://companion.test/proxy/ws/graphql/"]

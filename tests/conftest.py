import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest

from openhexa.companion import Client
from openhexa.companion.cli.common import LazyClient

ENV_FILE = Path(__file__).parent.parent / ".env"


@pytest.fixture(scope="session")
def demo_env() -> dict[str, str]:
    """The demo workspace credentials in `.env`: OPENHEXA_URL, _WORKSPACE and _TOKEN."""
    if not ENV_FILE.exists():
        pytest.skip(".env with demo workspace credentials is missing")
    env = {}
    for line in ENV_FILE.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.strip().startswith("#"):
            env[key.strip()] = value.strip().strip("\"'")
    return env


@pytest.fixture(scope="session")
def client(demo_env: dict[str, str]) -> Iterator[Client]:
    """A client for the demo workspace configured in `.env`."""
    env = demo_env
    with Client(env["OPENHEXA_URL"], env["OPENHEXA_WORKSPACE"], env["OPENHEXA_TOKEN"]) as client:
        yield client


@pytest.fixture
def saved_query_slugs(client: Client) -> Iterator[list[str]]:
    """Slugs of saved queries a test creates in the demo workspace, deleted after it."""
    slugs: list[str] = []
    yield slugs
    for slug in slugs:
        query = client._transport.query(
            "query($slug: String!) { savedQueryBySlug(slug: $slug) { id } }", {"slug": slug}
        )["savedQueryBySlug"]
        if query:
            client._transport.mutate(
                "deleteSavedQuery", {"id": query["id"]}, action=f"clean up saved query '{slug}'"
            )


# Answers a GraphQL request body with the `data` of the response, or an HTTP response.
Handler = Callable[[dict[str, Any]], dict[str, Any] | httpx2.Response]


@pytest.fixture
def fake_openhexa(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Handler], list[str]]]:
    """Make the CLI talk to a fake OpenHEXA; return the queries it receives.

    Requests to signed storage URLs reach the handler as `{"url": URL}`.
    """
    monkeypatch.delenv("HEXA_JSON", raising=False)
    created: list[Client] = []

    def install(handler: Handler) -> list[str]:
        queries: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path != "/graphql/":
                answer = handler({"url": str(request.url)})
                assert isinstance(answer, httpx2.Response)
                return answer
            body = json.loads(request.content)
            queries.append(body["query"])
            answer = handler(body)
            if isinstance(answer, httpx2.Response):
                return answer
            return httpx2.Response(200, json={"data": answer})

        transport = httpx2.MockTransport(respond)
        client = Client("https://openhexa.test", "ws", "token", http_transport=transport)
        created.append(client)
        monkeypatch.setattr(LazyClient, "get", lambda _self: client)
        return queries

    try:
        yield install
    finally:
        for client in created:
            client.close()

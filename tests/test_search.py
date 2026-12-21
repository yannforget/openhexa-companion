import json
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest

from openhexa.companion import Client, InvalidInputError, ItemType, SearchHit
from openhexa.companion.search import search_items


def _item(
    reference: str, name: str = "", kind: ItemType = ItemType.DATASET, **fields: Any
) -> SearchHit:
    return SearchHit(
        type=kind, reference=reference, name=name or reference, slug=reference, **fields
    )


def _found(items: list[SearchHit], query: str) -> list[str]:
    return [hit.reference for hit in search_items(items, query).hits]


def test_words_match_prefixes_without_case_or_accents():
    items = [
        _item("donnees-palu", "Données paludisme"),
        _item("malariaCases", kind=ItemType.PIPELINE),
        _item("other", "Autre", description="Nothing relevant"),
    ]

    assert _found(items, "DONNEES") == ["donnees-palu"]
    assert _found(items, "palu") == ["donnees-palu"]
    assert _found(items, "cases") == ["malariaCases"]
    assert set(_found(items, "malaria paludisme")) == {"malariaCases", "donnees-palu"}


def test_ranking_prefers_phrase_then_all_words_then_names():
    items = [
        _item("described", "Stock", description="malaria cases by district"),
        _item("some", "Malaria"),
        _item("both", "Cases of malaria"),
        _item("phrase", "Malaria cases"),
        _item("tagged", "Inventory", kind=ItemType.PIPELINE, tags=["malaria"]),
    ]

    assert _found(items, "malaria cases")[:3] == ["phrase", "both", "described"]
    assert _found(items, "malaria")[-1] == "described"


def test_ties_go_to_own_then_recent_items():
    old, new = datetime(2025, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)
    items = [
        _item("other/shared", "Population", shared=True, workspace="other", updated_at=new),
        _item("old", "Population", updated_at=old),
        _item("new", "Population", updated_at=new),
    ]

    assert _found(items, "population") == ["new", "old", "other/shared"]
    assert _found(items, "") == ["other/shared", "new", "old"]


def test_types_filter_and_counts():
    items = [_item(f"cases-{i}") for i in range(3)] + [_item("cases", kind=ItemType.TABLE)]

    result = search_items(items, "cases", types=["dataset"], limit=2)
    everything = search_items(items, "cases", limit=2)

    assert len(result.hits) == 2
    assert result.matches == {"dataset": 3}
    assert result.searched == 3
    assert everything.matches == {
        "dataset": 3,
        "pipeline": 0,
        "webapp": 0,
        "query": 0,
        "table": 1,
    }
    with pytest.raises(InvalidInputError, match="'file'"):
        search_items(items, "cases", types=["file"])


def test_extract_windows_matching_descriptions():
    short = [_item("a", "Cases", description="Weekly malaria cases reported by districts.")]
    long_desc = " ".join(["context"] * 25 + ["malaria incidence"] + ["details"] * 25)
    long_item = [_item("b", "Exports", description=long_desc)]

    assert search_items(short, "district").hits[0].extract == (
        "Weekly malaria cases reported by districts."
    )
    assert search_items([_item("c", "Cases")], "cases").hits[0].extract is None

    extract = search_items(long_item, "malaria").hits[0].extract
    assert extract is not None
    assert "malaria incidence" in extract
    assert extract.startswith("…")
    assert extract.endswith("…")


def test_client_search_reads_shared_datasets_and_survives_a_failing_database():
    requests: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        requests.append(body)
        if "database" in body["query"]:
            return httpx2.Response(200, json={"errors": [{"message": "database unavailable"}]})
        dataset = {
            "id": "1",
            "slug": "pop",
            "name": "Population",
            "description": None,
            "updatedAt": "2026-01-01T00:00:00Z",
        }
        workspace_data: dict[str, Any] = {
            "slug": "ws",
            "datasets": {
                "items": [
                    {"dataset": dataset | {"workspace": {"slug": "ws"}}},
                    {"dataset": dataset | {"workspace": {"slug": "other"}}},
                ]
            },
        }
        if body["variables"]["queries"]:
            workspace_data["savedQueries"] = {
                "items": [
                    {
                        "slug": "pop-by-region",
                        "name": "Population by region",
                        "description": None,
                        "updatedAt": "2026-01-01T00:00:00Z",
                    }
                ]
            }
        return httpx2.Response(
            200,
            json={
                "data": {
                    "workspace": workspace_data,
                    "pipelines": {"items": []},
                    "webapps": {"items": []},
                }
            },
        )

    with Client(
        "https://openhexa.test", "ws", "t", http_transport=httpx2.MockTransport(handle)
    ) as client:
        result = client.search()
        only_datasets = client.search(types=["dataset"])

    assert [(h.type, h.reference, h.shared) for h in result.hits] == [
        ("dataset", "pop", False),
        ("dataset", "other/pop", True),
        ("query", "pop-by-region", False),
    ]
    assert "database unavailable" in result.errors[ItemType.TABLE]
    assert only_datasets.errors == {}
    assert [h.type for h in only_datasets.hits] == ["dataset", "dataset"]
    assert not any("database" in req["query"] for req in requests[2:])


@pytest.mark.workspace
def test_search_of_demo_workspace(client: Client):
    result = client.search(limit=200)

    assert result.errors == {}
    assert {hit.type for hit in result.hits} >= {"dataset", "pipeline"}

"""Full-text search across an OpenHEXA workspace."""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field

from openhexa.companion.transport import (
    APIError,
    ApiModel,
    InvalidInputError,
    Transport,
    format_options,
    workspace_not_found,
)


class ItemType(StrEnum):
    DATASET = "dataset"
    PIPELINE = "pipeline"
    WEBAPP = "webapp"
    QUERY = "query"
    TABLE = "table"


# OpenHEXA's maximum page size, so one page holds the whole workspace catalog.
CATALOG_PAGE_SIZE = 10_000
EXTRACT_LENGTH = 160
# Splits camelCase identifiers so `malariaCases2024` also matches `cases`.
CAMEL_CASE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
WORD = re.compile(r"[^\W_]+")

CATALOG_QUERY = """
query Catalog(
  $workspace: String!, $perPage: Int!,
  $datasets: Boolean!, $pipelines: Boolean!, $webapps: Boolean!, $queries: Boolean!
) {
  workspace(slug: $workspace) {
    slug
    datasets(perPage: $perPage) @include(if: $datasets) {
      items { dataset { slug name description updatedAt workspace { slug } } }
    }
    savedQueries(perPage: $perPage) @include(if: $queries) {
      items { slug name description updatedAt }
    }
  }
  pipelines(workspaceSlug: $workspace, perPage: $perPage) @include(if: $pipelines) {
    items { code name description tags { name } updatedAt }
  }
  webapps(workspaceSlug: $workspace, perPage: $perPage) @include(if: $webapps) {
    items { slug name description }
  }
}
"""

TABLES_QUERY = """
query CatalogTables($workspace: String!, $perPage: Int!) {
  workspace(slug: $workspace) {
    database {
      tables(perPage: $perPage, withColumns: false, withCounts: false) { items { name } }
    }
  }
}
"""


class SearchHit(ApiModel):
    """An item found by workspace search.

    Attributes:
        type: `dataset`, `pipeline`, `webapp`, `query` or `table`.
        reference: Identifies the item in other operations: the slug of a dataset, or
            `workspace/slug` for one shared from another workspace; the code of a
            pipeline; the slug of a webapp or saved query; the name of a table.
        name: Display name.
        slug: Identifier within its workspace: slug, pipeline code or table name.
        description: Documentation of the item, in Markdown.
        tags: Tags of a pipeline.
        updated_at: When the item last changed, if OpenHEXA records it.
        workspace: Slug of the workspace that owns the item.
        shared: Whether the item is a dataset shared from another workspace.
        extract: Part of `description` around the first matched word, or `None` when
            the description did not match.
    """

    type: ItemType
    reference: str
    name: str
    slug: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    updated_at: datetime | None = None
    workspace: str = ""
    shared: bool = False
    extract: str | None = None


class SearchResult(ApiModel):
    """The result of a workspace search.

    Attributes:
        hits: Best matching items first, at most the requested number.
        matches: Number of matching items by type, including those not in `hits`.
        searched: Number of items searched, of the requested types.
        errors: Why some types could not be listed, by type.
    """

    hits: list[SearchHit]
    matches: dict[ItemType, int]
    searched: int
    errors: dict[ItemType, str] = Field(default_factory=dict)


def search_workspace(
    transport: Transport,
    workspace: str,
    query: str = "",
    types: Iterable[str] | None = None,
    limit: int = 20,
) -> SearchResult:
    """Fetch and search the items of `workspace`.

    Database tables are listed in a separate request, sent in parallel, so that a slow
    or failing workspace database only leaves tables out.

    Raises:
        InvalidInputError: A type is unknown or `limit` is below 1.
        NotFoundError: The workspace does not exist or the token cannot access it.
    """
    if limit < 1:
        raise InvalidInputError(f"Invalid limit {limit}: expected at least 1")
    wanted = _check_types(types)
    variables: dict[str, Any] = {"workspace": workspace, "perPage": CATALOG_PAGE_SIZE}
    with ThreadPoolExecutor(max_workers=2) as executor:
        tables = (
            executor.submit(transport.query, TABLES_QUERY, variables)
            if ItemType.TABLE in wanted
            else None
        )
        flags = {f"{t}s": t in wanted for t in ("dataset", "pipeline", "webapp")}
        flags["queries"] = ItemType.QUERY in wanted
        data = transport.query(CATALOG_QUERY, variables | flags)
        if data["workspace"] is None:
            raise workspace_not_found(transport, workspace)
        items = _items(data, workspace)
        errors: dict[ItemType, str] = {}
        if tables is not None:
            try:
                table_data = tables.result()["workspace"]
            except APIError as err:
                errors[ItemType.TABLE] = str(err)
            else:
                if table_data is not None:
                    items.extend(
                        SearchHit(
                            type=ItemType.TABLE,
                            reference=t["name"],
                            name=t["name"],
                            slug=t["name"],
                            workspace=workspace,
                        )
                        for t in table_data["database"]["tables"]["items"]
                    )
    return _search(items, query, wanted, limit, errors)


def search_items(
    items: Sequence[SearchHit],
    query: str,
    types: Iterable[str] | None = None,
    limit: int = 20,
) -> SearchResult:
    """Rank the `items` matching any word of `query`.

    Words match the start of words in names, slugs, tags and descriptions, ignoring
    case and accents; `camelCase` identifiers count as separate words. Items matching
    the whole query in their name or slug come first, then those matching every word,
    then the rest by weighted field score. Ties go to the workspace's own items, then
    to the most recently updated. An empty query returns the most recently updated items.

    Raises:
        InvalidInputError: A type is unknown or `limit` is below 1.
    """
    if limit < 1:
        raise InvalidInputError(f"Invalid limit {limit}: expected at least 1")
    return _search(items, query, _check_types(types), limit, {})


def _search(
    items: Sequence[SearchHit],
    query: str,
    wanted: tuple[ItemType, ...],
    limit: int,
    errors: dict[ItemType, str],
) -> SearchResult:
    candidates = [item for item in items if item.type in wanted]
    words = _words(query)
    ranked = _rank(candidates, words) if words else sorted(candidates, key=_recency)
    counts = Counter(hit.type for hit in ranked)
    return SearchResult(
        hits=ranked[:limit],
        matches={t: counts[t] for t in wanted},
        searched=len(candidates),
        errors=errors,
    )


def _rank(items: Sequence[SearchHit], words: list[str]) -> list[SearchHit]:
    unique = list(dict.fromkeys(words))
    scored: list[tuple[tuple[bool, bool, int, bool, bool, float], SearchHit]] = []
    for item in items:
        name = _words(item.name)
        split_slug = CAMEL_CASE.sub(" ", item.slug)
        slug = _words(f"{item.slug} {split_slug}" if split_slug != item.slug else item.slug)
        tags = _words(" ".join(item.tags))
        description = _words(item.description)
        fields = ((name, 3), (slug, 3), (tags, 2), (description, 1))
        score = 0
        matched = 0
        for word in unique:
            word_score = 0
            for tokens, weight in fields:
                if word in tokens:
                    word_score += weight * 2
                elif any(token.startswith(word) for token in tokens):
                    word_score += weight
            if word_score:
                matched += 1
                score += word_score
        if not matched:
            continue
        has_phrase = _has_phrase(name, words) or _has_phrase(slug, words)
        has_all = matched == len(unique)
        extract = _extract(item.description, unique)
        hit = item if extract is None else item.model_copy(update={"extract": extract})
        key = (not has_phrase, not has_all, -score, item.shared, *_recency(item))
        scored.append((key, hit))
    scored.sort(key=lambda pair: pair[0])
    return [hit for _, hit in scored]


def _extract(description: str, words: list[str]) -> str | None:
    text = " ".join(description.split())
    if not text:
        return None
    first = next(
        (m for m in WORD.finditer(text) if any(_fold(m.group(0)).startswith(w) for w in words)),
        None,
    )
    if first is None:
        return None
    if len(text) <= EXTRACT_LENGTH:
        return text
    start = max(0, first.start() - EXTRACT_LENGTH // 3)
    end = min(len(text), start + EXTRACT_LENGTH)
    start = max(0, end - EXTRACT_LENGTH)
    if start > 0:
        space = text.find(" ", start, first.start())
        if space != -1:
            start = space + 1
    if end < len(text):
        space = text.rfind(" ", first.end(), end)
        if space != -1:
            end = space
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end]}{suffix}"


def _recency(item: SearchHit) -> tuple[bool, float]:
    """Sort key putting the most recently updated items first, and undated ones last."""
    if item.updated_at is None:
        return (True, 0.0)
    return (False, -item.updated_at.timestamp())


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def _words(text: str) -> list[str]:
    return WORD.findall(_fold(text))


def _has_phrase(tokens: list[str], words: list[str]) -> bool:
    return any(tokens[i : i + len(words)] == words for i in range(len(tokens) - len(words) + 1))


def _check_types(types: Iterable[str] | None) -> tuple[ItemType, ...]:
    all_types = tuple(ItemType)
    if types is None:
        return all_types
    requested = set(types)
    unknown = sorted(requested.difference(all_types))
    if unknown:
        raise InvalidInputError(
            f"Unknown item types {format_options(unknown)}. Types: {format_options(all_types)}"
        )
    return tuple(t for t in all_types if t in requested)


def _items(data: dict[str, Any], workspace: str) -> list[SearchHit]:
    items = []
    links = data["workspace"].get("datasets")
    for link in links["items"] if links else []:
        dataset = link["dataset"]
        owner = dataset["workspace"]["slug"]
        shared = owner != workspace
        items.append(
            SearchHit(
                type=ItemType.DATASET,
                reference=f"{owner}/{dataset['slug']}" if shared else dataset["slug"],
                name=dataset["name"],
                slug=dataset["slug"],
                description=dataset["description"] or "",
                updated_at=dataset["updatedAt"],
                workspace=owner,
                shared=shared,
            )
        )
    pipelines = data.get("pipelines")
    for pipeline in pipelines["items"] if pipelines else []:
        items.append(
            SearchHit(
                type=ItemType.PIPELINE,
                reference=pipeline["code"],
                name=pipeline["name"] or pipeline["code"],
                slug=pipeline["code"],
                description=pipeline["description"] or "",
                tags=[tag["name"] for tag in pipeline["tags"]],
                updated_at=pipeline["updatedAt"],
                workspace=workspace,
            )
        )
    webapps = data.get("webapps")
    for webapp in webapps["items"] if webapps else []:
        items.append(
            SearchHit(
                type=ItemType.WEBAPP,
                reference=webapp["slug"],
                name=webapp["name"],
                slug=webapp["slug"],
                description=webapp["description"] or "",
                workspace=workspace,
            )
        )
    queries = data["workspace"].get("savedQueries")
    for query in queries["items"] if queries else []:
        items.append(
            SearchHit(
                type=ItemType.QUERY,
                reference=query["slug"],
                name=query["name"],
                slug=query["slug"],
                description=query["description"] or "",
                updated_at=query["updatedAt"],
                workspace=workspace,
            )
        )
    return items

"""GraphQL AST parsing and structural safety checks for the guardrailed proxy.

Three structural invariants are enforced here on every request, regardless of preset:
1. No subscriptions, introspection (`__*`), or fragments at the operation root.
2. No graph-escape or secret fields (`FORBIDDEN_FIELDS`), and any nested `workspace`
   selection (not at the operation root) may select only `slug`.
3. Scrubbed fields (`config`, `configuration`) cannot be aliased, so wiping them from
   the response JSON by key name is exact and cannot be bypassed.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from graphql import (
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLError,
    InlineFragmentNode,
    OperationDefinitionNode,
    OperationType,
    SelectionSetNode,
    parse,
    value_from_ast_untyped,
)

# Fields never reachable through the proxy: graph-escape edges to other workspaces, and
# secret-bearing fields (DB passwords, connection credentials, webhook trigger tokens).
FORBIDDEN_FIELDS = frozenset(
    {
        "organization",
        "organizationMembership",
        "links",
        "members",
        "invitations",
        "assistantConversations",
        "credentials",
        "readOnlyCredentials",
        "connections",
        "webhookUrl",
    }
)

# Fields allowed so `hexa` queries keep working, but always wiped to `None` in proxied
# responses; aliasing them is rejected here so key-name wiping cannot be bypassed.
SCRUBBED_FIELDS = frozenset({"config", "configuration"})


class ProxyRejectedError(Exception):
    """A GraphQL request rejected by the proxy, with an HTTP status and GraphQL error code."""

    def __init__(self, message: str, *, code: str = "FORBIDDEN", status: int = 403) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


@dataclass(frozen=True)
class SelectedField:
    """One root field in a GraphQL operation, with its resolved arguments."""

    name: str
    alias: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ParsedRequest:
    """Validated single-operation GraphQL request ready for policy evaluation."""

    operation: OperationType
    fields: tuple[SelectedField, ...]


def parse_request(body: Mapping[str, Any]) -> ParsedRequest:
    """Parse a GraphQL JSON payload and enforce structural safety invariants.

    Raises:
        ProxyRejectedError: The request is malformed or violates a structural invariant.
    """
    query = body.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ProxyRejectedError(
            "GraphQL request must include a non-empty query", code="BAD_REQUEST", status=400
        )
    raw_vars = body.get("variables")
    if raw_vars is None:
        variables: dict[str, Any] = {}
    elif isinstance(raw_vars, dict):
        variables = raw_vars
    else:
        raise ProxyRejectedError(
            "GraphQL variables must be a JSON object", code="BAD_REQUEST", status=400
        )
    try:
        document = parse(query)
    except GraphQLError as err:
        raise ProxyRejectedError(
            f"Invalid GraphQL query: {err.message}", code="BAD_REQUEST", status=400
        ) from None

    operation = _select_operation(document.definitions, body.get("operationName"))
    if operation.operation not in {OperationType.QUERY, OperationType.MUTATION}:
        raise ProxyRejectedError("GraphQL subscriptions are not supported by the proxy")

    fragments = {
        defn.name.value: defn
        for defn in document.definitions
        if isinstance(defn, FragmentDefinitionNode)
    }
    fields = _extract_root_fields(operation.selection_set, variables, fragments)
    return ParsedRequest(operation=operation.operation, fields=tuple(fields))


def _select_operation(
    definitions: tuple[Any, ...], operation_name: object
) -> OperationDefinitionNode:
    operations = [d for d in definitions if isinstance(d, OperationDefinitionNode)]
    if not operations:
        raise ProxyRejectedError(
            "GraphQL document contains no operation", code="BAD_REQUEST", status=400
        )
    if len(operations) == 1:
        op = operations[0]
        if operation_name and (op.name is None or op.name.value != operation_name):
            raise ProxyRejectedError(
                f"Unknown operation '{operation_name}'", code="BAD_REQUEST", status=400
            )
        return op
    if not isinstance(operation_name, str) or not operation_name:
        raise ProxyRejectedError(
            "GraphQL document has several operations; specify operationName",
            code="BAD_REQUEST",
            status=400,
        )
    for op in operations:
        if op.name is not None and op.name.value == operation_name:
            return op
    raise ProxyRejectedError(
        f"Unknown operation '{operation_name}'", code="BAD_REQUEST", status=400
    )


def _extract_root_fields(
    selection_set: SelectionSetNode,
    variables: dict[str, Any],
    fragments: dict[str, FragmentDefinitionNode],
) -> list[SelectedField]:
    fields: list[SelectedField] = []
    for selection in selection_set.selections:
        if not isinstance(selection, FieldNode):
            raise ProxyRejectedError("Fragments at the root of an operation are not allowed")
        name = selection.name.value
        if name.startswith("__"):
            raise ProxyRejectedError(f"GraphQL introspection field '{name}' is not allowed")
        _check_nested_selections(
            selection.selection_set, fragments, seen=frozenset(), slug_only=False
        )
        fields.append(
            SelectedField(
                name=name,
                alias=selection.alias.value if selection.alias else name,
                arguments=_resolve_arguments(selection, variables),
            )
        )
    return fields


def _resolve_arguments(node: FieldNode, variables: dict[str, Any]) -> dict[str, Any]:
    return {arg.name.value: value_from_ast_untyped(arg.value, variables) for arg in node.arguments}


def _check_nested_selections(
    selection_set: SelectionSetNode | None,
    fragments: dict[str, FragmentDefinitionNode],
    *,
    seen: frozenset[str],
    slug_only: bool,
) -> None:
    """Walk all nested selections (expanding fragments) and enforce field invariants."""
    if selection_set is None:
        return
    for selection in selection_set.selections:
        if isinstance(selection, FieldNode):
            name = selection.name.value
            if name.startswith("__") and name != "__typename":
                raise ProxyRejectedError(f"GraphQL introspection field '{name}' is not allowed")
            if slug_only and name not in {"slug", "__typename"}:
                raise ProxyRejectedError(
                    f"Nested workspace selection may only read 'slug', not '{name}'"
                )
            if name in FORBIDDEN_FIELDS:
                raise ProxyRejectedError(f"GraphQL field '{name}' is not allowed by the proxy")
            if name in SCRUBBED_FIELDS and selection.alias is not None:
                raise ProxyRejectedError(f"Aliasing field '{name}' is not allowed by the proxy")
            _check_nested_selections(
                selection.selection_set,
                fragments,
                seen=seen,
                slug_only=slug_only or name == "workspace",
            )
        elif isinstance(selection, InlineFragmentNode):
            _check_nested_selections(
                selection.selection_set, fragments, seen=seen, slug_only=slug_only
            )
        elif isinstance(selection, FragmentSpreadNode):
            frag_name = selection.name.value
            if frag_name in seen:
                raise ProxyRejectedError(
                    f"Cyclic fragment '{frag_name}'", code="BAD_REQUEST", status=400
                )
            fragment = fragments.get(frag_name)
            if fragment is None:
                raise ProxyRejectedError(
                    f"Unknown fragment '{frag_name}'", code="BAD_REQUEST", status=400
                )
            _check_nested_selections(
                fragment.selection_set,
                fragments,
                seen=seen | {frag_name},
                slug_only=slug_only,
            )

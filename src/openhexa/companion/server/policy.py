"""Capabilities and permission presets enforced by MCP tools and the GraphQL proxy.

Every workspace granted to an AI client has a capability ceiling stored in SQLite.
The UI exposes simple named presets; enforcement always checks capabilities directly
so future presets or per-capability controls need no storage or policy changes.
"""

from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum


class Capability(StrEnum):
    """One category of operations allowed on a workspace."""

    READ = "read"
    DOCS_WRITE = "docs_write"
    DATA_PUBLISH = "data_publish"
    WEBAPP_PUBLISH = "webapp_publish"
    PIPELINE_RUN = "pipeline_run"
    PIPELINE_DEPLOY = "pipeline_deploy"
    DELETE = "delete"
    PUBLIC_PUBLISH = "public_publish"


class Preset(StrEnum):
    """Named permission ceilings shown on the connect and account pages."""

    READ_ONLY = "read_only"
    BUILDER = "builder"
    FULL = "full"


@dataclass(frozen=True)
class PresetInfo:
    """Display metadata and capabilities for a permission preset."""

    id: Preset
    label: str
    description: str
    capabilities: frozenset[Capability]


READ_ONLY_CAPABILITIES = frozenset({Capability.READ})
BUILDER_CAPABILITIES = frozenset(
    {
        Capability.READ,
        Capability.DOCS_WRITE,
        Capability.DATA_PUBLISH,
        Capability.WEBAPP_PUBLISH,
    }
)
# Full enables all workspace operations; raw credentials, connections, webhook URLs and
# pipeline/workspace config dicts are never exposed through the proxy at any preset.
FULL_CAPABILITIES = frozenset(
    {
        Capability.READ,
        Capability.DOCS_WRITE,
        Capability.DATA_PUBLISH,
        Capability.WEBAPP_PUBLISH,
        Capability.PIPELINE_RUN,
        Capability.PIPELINE_DEPLOY,
        Capability.DELETE,
        Capability.PUBLIC_PUBLISH,
    }
)

PRESETS: tuple[PresetInfo, ...] = (
    PresetInfo(
        id=Preset.READ_ONLY,
        label="Read-only",
        description="Read datasets, files, database tables, SQL queries, pipelines and webapps.",
        capabilities=READ_ONLY_CAPABILITIES,
    ),
    PresetInfo(
        id=Preset.BUILDER,
        label="Builder",
        description=(
            "Read, edit documentation and saved queries, publish datasets, upload private "
            "workspace files and publish private webapps. No deletes, pipeline runs or deploys."
        ),
        capabilities=BUILDER_CAPABILITIES,
    ),
    PresetInfo(
        id=Preset.FULL,
        label="Full",
        description=(
            "Everything in Builder, plus running and deploying pipelines, deleting items and "
            "publishing public webapps or files. Database passwords and secrets stay hidden."
        ),
        capabilities=FULL_CAPABILITIES,
    ),
)

DEFAULT_PRESET = Preset.BUILDER
_PRESETS_BY_ID: dict[Preset, PresetInfo] = {preset.id: preset for preset in PRESETS}
_CAPABILITY_ORDER: tuple[Capability, ...] = tuple(Capability)


def preset_capabilities(preset: Preset | str) -> frozenset[Capability]:
    """Return the capabilities of `preset`.

    Raises:
        ValueError: `preset` is not a known preset name.
    """
    return _PRESETS_BY_ID[Preset(preset)].capabilities


def preset_for(capabilities: Collection[Capability]) -> Preset | None:
    """Return the preset matching `capabilities` exactly, or `None` if custom."""
    frozen = frozenset(capabilities)
    for preset in PRESETS:
        if preset.capabilities == frozen:
            return preset.id
    return None


def missing_capabilities(
    granted: frozenset[Capability], required: Collection[Capability]
) -> list[Capability]:
    """Return required capabilities absent from `granted`, in stable display order."""
    missing = set(required) - granted
    return [cap for cap in _CAPABILITY_ORDER if cap in missing]


def parse_capabilities(raw: str) -> frozenset[Capability]:
    """Parse a comma-separated capability list from SQLite, ignoring unknown names."""
    result: set[Capability] = set()
    for part in raw.split(","):
        name = part.strip()
        if not name:
            continue
        try:
            result.add(Capability(name))
        except ValueError:
            continue
    return frozenset(result)


def serialize_capabilities(capabilities: Collection[Capability]) -> str:
    """Serialize capabilities as a canonical comma-separated string for SQLite."""
    present = set(capabilities)
    return ",".join(cap.value for cap in _CAPABILITY_ORDER if cap in present)

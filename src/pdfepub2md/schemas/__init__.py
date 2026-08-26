"""WP01 — the interoperation contract as code.

INTERFACES.md preamble: "These schemas, not prose elsewhere in the set, are the
interoperation contract between independently implemented modules." Every
cross-component payload is validated at the producer and at the consumer.
"""

from pdfepub2md.schemas.base import Contract, Rfc3339, utc_now
from pdfepub2md.schemas.defs import (
    STATUS_ORDER,
    FileState,
    JobState,
    PageStatus,
    ReasonCode,
    Route,
    RouteChoice,
    Sha256,
    SourceFormat,
    downgrade,
    status_rank,
)
from pdfepub2md.schemas.models import (
    AssembledDocument,
    ExtractionResult,
    FabricationSignals,
    FileRecord,
    FileTask,
    FrontMatter,
    HeadingEvent,
    ItemUnit,
    JobFlags,
    JobManifest,
    PageSignals,
    PageUnit,
    RouteDecision,
    StateReport,
    StructuralEntry,
)
from pdfepub2md.schemas.sidecar import (
    SCHEMA_VERSION,
    ItemEntry,
    ModelVersions,
    PageEntry,
    SidecarMetadata,
    ToolVersions,
)

#: Every schema that is a cross-component payload, keyed by its INTERFACES.md ``$id``.
#: Used by the JSON Schema export and its drift test.
CONTRACTS: dict[str, type[Contract]] = {
    "JobManifest": JobManifest,
    "FileRecord": FileRecord,
    "PageSignals": PageSignals,
    "RouteDecision": RouteDecision,
    "ExtractionResult": ExtractionResult,
    "AssembledDocument": AssembledDocument,
    "SidecarMetadata": SidecarMetadata,
    "FileTask": FileTask,
}

__all__ = [
    "CONTRACTS",
    "SCHEMA_VERSION",
    "STATUS_ORDER",
    "AssembledDocument",
    "Contract",
    "ExtractionResult",
    "FabricationSignals",
    "FileRecord",
    "FileState",
    "FileTask",
    "FrontMatter",
    "HeadingEvent",
    "ItemEntry",
    "ItemUnit",
    "JobFlags",
    "JobManifest",
    "JobState",
    "ModelVersions",
    "PageEntry",
    "PageSignals",
    "PageStatus",
    "PageUnit",
    "ReasonCode",
    "Rfc3339",
    "Route",
    "RouteChoice",
    "RouteDecision",
    "Sha256",
    "SourceFormat",
    "StateReport",
    "StructuralEntry",
    "SidecarMetadata",
    "ToolVersions",
    "downgrade",
    "status_rank",
    "utc_now",
]

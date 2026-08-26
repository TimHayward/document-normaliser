"""WP08 — the vision extraction path and its fabrication controls (PIPELINE.md §6, D3).

The only network-egress component in the system (ARCHITECTURE.md §3).
"""

from pdfepub2md.extract.vision.client import (
    DEFAULT_VISION_MODEL,
    MAX_IMAGE_EDGE,
    AnthropicVisionClient,
    CassetteClient,
    VisionClient,
    VisionRefused,
    VisionResponse,
    cassette_key,
)
from pdfepub2md.extract.vision.extract import VisionOutcome, extract, vision_disabled
from pdfepub2md.extract.vision.prompt import (
    EXTRACTION_PROMPT,
    PROMPT_VERSION,
    parse_legibility,
    strip_legibility,
)
from pdfepub2md.extract.vision.signals import (
    DEFAULT_STATUS_THRESHOLDS,
    StatusThresholds,
    agreement,
    assign_status,
    compute,
    double_pass_diverges,
    illegible_marks,
    length_ratio,
)

__all__ = [
    "DEFAULT_STATUS_THRESHOLDS",
    "DEFAULT_VISION_MODEL",
    "EXTRACTION_PROMPT",
    "MAX_IMAGE_EDGE",
    "PROMPT_VERSION",
    "AnthropicVisionClient",
    "CassetteClient",
    "StatusThresholds",
    "VisionClient",
    "VisionOutcome",
    "VisionRefused",
    "VisionResponse",
    "agreement",
    "assign_status",
    "cassette_key",
    "compute",
    "double_pass_diverges",
    "extract",
    "illegible_marks",
    "length_ratio",
    "parse_legibility",
    "strip_legibility",
    "vision_disabled",
]

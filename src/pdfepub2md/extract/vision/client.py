"""The vision client seam — PIPELINE.md §6.

This is the only component in the system that opens a network connection
(ARCHITECTURE.md §3). Everything about its shape follows from that.

``VisionClient`` is a protocol with two implementations: :class:`CassetteClient`, which
replays recorded responses and is what the test suite runs against, and
:class:`AnthropicVisionClient`, which makes the real call. CI never constructs the second
one, which is how TEST_STRATEGY.md §2's zero-egress assertion stays true by construction
rather than by discipline.

Endpoint configuration is deliberately absent from this module. ARCHITECTURE.md §8 makes
the endpoint a deployment decision — Anthropic first-party by default, or any
Messages-API-compatible router — and the official SDK already resolves
``ANTHROPIC_BASE_URL`` and ``ANTHROPIC_AUTH_TOKEN`` from the environment. Reading those
here and passing them along would add a second, competing configuration path for no gain.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from pdfepub2md.extract.vision.prompt import EXTRACTION_PROMPT, PROMPT_VERSION
from pdfepub2md.pipeline import DeterministicError, TransientError

#: §6 caps the image's longest side before sending. ASSUMPTION, and the reason is cost:
#: visual tokens are ceil(w/28) × ceil(h/28), so this is the one knob that bounds per-page
#: spend directly (RISKS.md R4).
MAX_IMAGE_EDGE = 2200

#: The wire format's request ceiling (ARCHITECTURE.md §5, verified).
MAX_REQUEST_BYTES = 32 * 1024 * 1024

#: Default model. Overridden per deployment — via a router this will be that router's id
#: form (e.g. ``~anthropic/claude-opus-latest``).
DEFAULT_VISION_MODEL = "claude-opus-5"

MAX_TOKENS = 8000


@dataclass(frozen=True, slots=True)
class VisionResponse:
    """One transcription, plus what is needed to record its provenance."""

    text: str
    model: str
    """The model the API *reported*, not the id that was requested.

    RISKS.md R2: routers offer floating aliases like ``…-latest``, and
    TEST_STRATEGY.md §4 requires a re-sweep when the vision model changes. Recording the
    requested alias would hide exactly the change the sweep exists to detect.
    """

    prompt_version: str = PROMPT_VERSION


class VisionRefused(DeterministicError):
    """The API declined the content.

    PIPELINE.md §6 classes a content refusal ``deterministic`` and maps it to page FAILED
    with ``vision_refused``. Never retried: the same image and prompt will be declined
    again, and retrying would spend money to prove it.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, reason="vision_refused")


class VisionClient(Protocol):
    """Transcribes one rendered page."""

    model: str

    def transcribe(self, image: bytes, context: str | None = None) -> VisionResponse: ...


# --- cassettes -----------------------------------------------------------------------


def cassette_key(image: bytes, model: str, prompt_version: str) -> str:
    """Stable identity for a recorded exchange.

    Keyed on the image bytes plus the model and prompt version, because a response is only
    a valid replay for the exact request that produced it. A prompt bump therefore
    invalidates every cassette, which is intended — §6 versions the prompt precisely so
    old transcriptions are not silently reused under new instructions.
    """
    digest = hashlib.sha256(image).hexdigest()[:16]
    return f"{digest}-{model.replace('/', '_')}-{prompt_version}"


@dataclass
class CassetteClient:
    """Replays recorded responses. The only client CI ever constructs.

    A missing cassette is a hard failure rather than a fall-through to the network. If a
    test could silently reach the API when its recording was absent, "the suite makes no
    network calls" would be a hope rather than a property.
    """

    directory: Path
    model: str = DEFAULT_VISION_MODEL
    prompt_version: str = PROMPT_VERSION
    recorded: list[str] = field(default_factory=list)

    def path_for(self, image: bytes) -> Path:
        return self.directory / f"{cassette_key(image, self.model, self.prompt_version)}.json"

    def transcribe(self, image: bytes, context: str | None = None) -> VisionResponse:
        del context  # Recorded responses already reflect whatever context was sent.
        path = self.path_for(image)
        if not path.exists():
            raise DeterministicError(
                f"no cassette at {path.name}. Record one with --live, or check whether the "
                "prompt version changed (which invalidates every cassette by design).",
                reason="vision_failed",
            )
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.recorded.append(path.name)

        if payload.get("refused"):
            raise VisionRefused(payload.get("reason", "content refused"))
        return VisionResponse(
            text=payload["text"],
            model=payload.get("model", self.model),
            prompt_version=payload.get("prompt_version", self.prompt_version),
        )

    def save(self, image: bytes, response: VisionResponse) -> Path:
        """Write a cassette. Used by the ``--live`` recording path only."""
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.path_for(image)
        path.write_text(
            json.dumps(
                {
                    "text": response.text,
                    "model": response.model,
                    "prompt_version": response.prompt_version,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        return path


# --- the real client -----------------------------------------------------------------


@dataclass
class AnthropicVisionClient:
    """Calls the configured Messages API endpoint.

    Constructed with a bare client so the SDK resolves credentials and base URL from the
    environment (ARCHITECTURE.md §8). Pointing this at a router is therefore a matter of
    setting ``ANTHROPIC_BASE_URL`` and ``ANTHROPIC_AUTH_TOKEN`` — no code path here knows
    or cares which endpoint answered.
    """

    model: str = DEFAULT_VISION_MODEL
    max_tokens: int = MAX_TOKENS
    client: Any = None

    def _sdk(self) -> Any:
        """Build the SDK client on first use, not at construction.

        Constructing this object must stay free. A caller enables the vision path for a
        whole job, but most jobs never escalate a single page — and a PDF with a perfect
        text layer should not fail because an API SDK it was never going to call is absent.
        The error, when it comes, then names a dependency that was genuinely needed.
        """
        if self.client is None:
            self.client = _build_client()
        return self.client

    def transcribe(self, image: bytes, context: str | None = None) -> VisionResponse:
        if len(image) > MAX_REQUEST_BYTES:
            raise DeterministicError(
                f"rendered page is {len(image)} bytes, over the {MAX_REQUEST_BYTES} "
                "request limit even before encoding",
                reason="vision_failed",
            )

        blocks: list[dict[str, Any]] = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": base64.standard_b64encode(image).decode("ascii"),
                },
            },
            {"type": "text", "text": _with_context(context)},
        ]

        try:
            response = self._sdk().messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                messages=[{"role": "user", "content": blocks}],
            )
        except Exception as error:  # noqa: BLE001 - classified below, then re-raised
            raise _classify(error) from error

        if getattr(response, "stop_reason", None) == "refusal":
            raise VisionRefused("the endpoint declined to transcribe this page")

        text = "".join(
            block.text for block in response.content if getattr(block, "type", "") == "text"
        )
        if not text.strip():
            # §6: an empty response is a page failure, not an empty page.
            raise DeterministicError("empty transcription", reason="vision_failed")

        return VisionResponse(text=text, model=str(getattr(response, "model", self.model)))


def _with_context(context: str | None) -> str:
    """The fixed prompt, plus §6's continuity context when there is any.

    §6 passes "the previous page's final sentence for continuity". Appended after the
    instructions rather than woven into them, so the prompt's own text stays byte-identical
    across pages — which is what makes ``prompt_version`` meaningful.
    """
    if not context:
        return EXTRACTION_PROMPT
    return (
        f"{EXTRACTION_PROMPT}\n"
        "For continuity only, the previous page ended with the text below. Do not "
        "transcribe it, and do not let it influence what you read on this page:\n\n"
        f"{context}\n"
    )


def _classify(error: Exception) -> Exception:
    """Map an SDK error onto the PIPELINE.md §6 retry classes.

    §6: "429 and 5xx `transient`; content refusal by the API `deterministic`". Anything
    unrecognised is treated as transient, because the alternative — failing a page
    permanently on an error we did not anticipate — is the more expensive mistake to make.
    """
    status = getattr(error, "status_code", None)
    if status == 429 or (isinstance(status, int) and status >= 500):
        retry_after = _retry_after(error)
        return TransientError(f"endpoint returned {status}", retry_after=retry_after)
    if isinstance(status, int) and 400 <= status < 500:
        return DeterministicError(f"endpoint returned {status}: {error}", reason="vision_failed")
    return TransientError(f"vision request failed: {error}")


def _retry_after(error: Exception) -> float | None:
    """The server's ``Retry-After``, which ARCHITECTURE.md §6 requires be honoured."""
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    try:
        return float(headers.get("retry-after"))
    except (TypeError, ValueError):
        return None


def _build_client() -> Any:
    try:
        import anthropic
    except ImportError as error:  # pragma: no cover - depends on optional install
        raise DeterministicError(
            "the anthropic SDK is not installed; install it or run with --no-vision",
            reason="vision_failed",
        ) from error
    return anthropic.Anthropic()

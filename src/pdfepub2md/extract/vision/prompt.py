"""The fixed, versioned extraction prompt — PIPELINE.md §6.

§6 requires the prompt be fixed, versioned, and recorded in the sidecar as
``prompt_version``. The version is not bookkeeping: a transcription can only be judged
against the instructions that produced it, and TEST_STRATEGY.md §4 treats a change here the
same way it treats a model change — recalibrate before the new version reaches production
sidecars.

The prompt carries D3's illegibility protocol, which is what makes the fabrication signals
readable at all. ``illegible_marks`` is only evidence of honesty if the model was told to
mark unreadable regions; without the instruction, zero marks would mean nothing and
:func:`~pdfepub2md.extract.vision.signals.assign_status`'s middle rule would be measuring
noise.
"""

from __future__ import annotations

from pdfepub2md.contract.rules import ILLEGIBLE

#: Bump on any change to the text below. Recorded in every sidecar that used the vision
#: path, so a stored transcription can always be read against its own instructions.
PROMPT_VERSION = "extract-v1"

#: §6 requires the response to end with this line, and it is parsed back off the response.
LEGIBILITY_PREFIX = "LEGIBILITY:"
LEGIBILITY_VALUES = ("full", "partial", "poor")

EXTRACTION_PROMPT = f"""\
Transcribe the text of this page image.

Rules, in order of importance:

1. Transcribe exactly what is legible. Never guess a word. If you cannot read something, \
do not supply a plausible substitute for it.
2. Mark every unreadable region with the literal token {ILLEGIBLE} — including single \
characters, partial words, and whole regions. Use it as often as needed.
3. Do not describe the page, do not summarise it, and do not add commentary. Output only \
the transcription.
4. If the page carries no readable text at all, output only the final LEGIBILITY line.

Format the transcription as Markdown, following these rules:

- Headings become ATX headings (`## Section`), never underlines or bold-as-heading.
- Tables become GitHub-flavoured pipe tables with a header row. If a table will not \
render that way — merged cells, more than 12 columns — write one bullet per row instead, \
as `- Header: value; Header: value`.
- Figures and images become a single line: `[Figure: caption]`, using the printed caption. \
If a figure has no caption, write one short sentence describing it in place of the caption.
- Write each paragraph on a single line. Do not preserve the line breaks of the printed \
page.
- Do not emit HTML.

End your response with a single final line, exactly:

{LEGIBILITY_PREFIX} full|partial|poor

Use `full` if you could read essentially all of the page, `partial` if you marked some \
regions {ILLEGIBLE}, and `poor` if most of the page defeated you.
"""


def parse_legibility(response: str) -> str | None:
    """The declared legibility, or ``None`` if the model omitted the line.

    An omitted or malformed line is not an error. The fabrication signals are computed from
    the transcription itself and do not depend on this; the declaration is corroboration,
    and treating its absence as a failure would fail pages over a formatting slip.
    """
    for line in reversed(response.strip().splitlines()):
        stripped = line.strip()
        if stripped.upper().startswith(LEGIBILITY_PREFIX):
            value = stripped[len(LEGIBILITY_PREFIX) :].strip().lower()
            return value if value in LEGIBILITY_VALUES else None
    return None


def strip_legibility(response: str) -> str:
    """The transcription with the trailing declaration removed.

    Removed before the text becomes a ``markdown_fragment``: the declaration is metadata
    about the transcription, not part of it, and leaving it in would put a bare
    ``LEGIBILITY: partial`` line into the emitted document.
    """
    lines = response.strip().splitlines()
    while lines and (
        not lines[-1].strip() or lines[-1].strip().upper().startswith(LEGIBILITY_PREFIX)
    ):
        lines.pop()
    return "\n".join(lines).strip()

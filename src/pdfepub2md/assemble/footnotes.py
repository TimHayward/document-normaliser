"""Document-level footnote resolution (OUTPUT_CONTRACT.md §4).

The extractor marks candidates from typography alone; only here is the whole document
visible, and only here can two questions be answered:

**Does this reference have a note?** A superscript ``2`` might be a footnote marker or an
exponent. Nothing on the page distinguishes them. If no definition for note 2 exists
anywhere in the document, the marker was not a reference, and it is demoted back to plain
text — this is what keeps the emitted document free of dangling references without the
extractor having to guess.

**Where are the endnotes?** §4: "Endnotes are pulled forward to the same form; the note
text travels near its reference." Endnotes sit in a block at the end of the document, far
from every reference, so they arrive as ordinary numbered paragraphs. Pairing them with
the references still awaiting a definition is what turns them into GFM footnotes.
"""

from __future__ import annotations

import re

_REFERENCE_RE = re.compile(r"\[\^(\d{1,3})\]")
_DEFINITION_RE = re.compile(r"^\[\^(\d{1,3})\]:\s")
_ENDNOTE_RE = re.compile(r"^(\d{1,3})[.)]?\s+(\S.*)$", re.S)
_HEADING_RE = re.compile(r"^#{1,6}\s")
_ANCHOR_RE = re.compile(r"^<!-- (?:p\.\d+|item: \S+) -->$")


def resolve(blocks: list[str]) -> list[str]:
    """Resolve every footnote reference in an assembled document body.

    *blocks* are the body blocks in document order, anchors included. Returns them with
    endnotes promoted to definitions and unmatched references demoted to plain text.
    """
    referenced = _referenced_ids(blocks)
    defined = _defined_ids(blocks)

    promoted, defined = _promote_endnotes(blocks, referenced, defined)
    return _demote_unmatched(promoted, defined)


def _referenced_ids(blocks: list[str]) -> set[str]:
    ids: set[str] = set()
    for block in blocks:
        for line in block.split("\n"):
            if _DEFINITION_RE.match(line):
                continue
            ids.update(_REFERENCE_RE.findall(line))
    return ids


def _defined_ids(blocks: list[str]) -> set[str]:
    return {
        match.group(1)
        for block in blocks
        for line in block.split("\n")
        for match in [_DEFINITION_RE.match(line)]
        if match
    }


def _promote_endnotes(
    blocks: list[str], referenced: set[str], defined: set[str]
) -> tuple[list[str], set[str]]:
    """Convert trailing numbered paragraphs into definitions and move them to their
    reference.

    §4 says endnotes are "pulled forward", and the justification makes the movement the
    whole point: "chunkers that split long documents keep note and reference together,
    which raw endnote placement defeats". Converting the syntax in place would satisfy the
    letter and miss the purpose — a note 200 pages from its reference lands in a different
    chunk no matter how it is spelled.

    Promotion is deliberately narrow. A block is promoted only if it begins with a number
    that is referenced somewhere and still undefined, so an ordinary paragraph opening
    with a figure cannot be swallowed unless a matching unresolved reference happens to
    exist, and a numbered list survives untouched because nothing references its items.
    """
    outstanding = referenced - defined
    if not outstanding:
        return blocks, defined

    remaining: list[str] = []
    notes: list[tuple[str, str]] = []
    drained: set[int] = set()
    heading_ordinal = -1

    for block in blocks:
        if _HEADING_RE.match(block):
            heading_ordinal += 1
            remaining.append(block)
            continue

        match = _ENDNOTE_RE.match(block)
        if match and match.group(1) in outstanding:
            identifier = match.group(1)
            notes.append((identifier, match.group(2).strip()))
            outstanding.discard(identifier)
            defined = defined | {identifier}
            if heading_ordinal >= 0:
                drained.add(heading_ordinal)
            continue

        remaining.append(block)

    if not notes:
        return blocks, defined

    placements = [
        (_section_end_after(remaining, identifier), identifier, text)
        for identifier, text in notes
    ]
    # Insert from the back so earlier insertion points keep their indices.
    for position, identifier, text in sorted(placements, reverse=True):
        remaining.insert(position, f"[^{identifier}]: {text}")

    return _drop_emptied_headings(remaining, drained), defined


def _drop_emptied_headings(blocks: list[str], drained: set[int]) -> list[str]:
    """Remove a heading whose entire section was pulled forward as endnotes.

    A book's "Notes" heading exists to introduce its notes. Once every note has travelled
    to its reference, the heading introduces nothing, and leaving it behind puts an empty
    section in the structural map for retrieval to trip over.

    Narrow by construction: only headings that actually lost a block are candidates, and
    only if nothing remains under them. A heading that was empty in the source, or that
    kept any content, is untouched — deleting real structure is the worse error.
    """
    if not drained:
        return blocks

    output: list[str] = []
    ordinal = -1
    for index, block in enumerate(blocks):
        if _HEADING_RE.match(block):
            ordinal += 1
            if ordinal in drained and _section_is_empty(blocks, index):
                continue
        output.append(block)
    return output


def _section_is_empty(blocks: list[str], heading_index: int) -> bool:
    """Whether the section opened at *heading_index* holds nothing but page anchors."""
    for block in blocks[heading_index + 1 :]:
        if _HEADING_RE.match(block):
            return True
        if not _ANCHOR_RE.match(block):
            return False
    return True


def _section_end_after(blocks: list[str], identifier: str) -> int:
    """Index at which to insert the definition for *identifier*.

    §4 places definitions "at the end of the section in which the last reference occurs",
    so this is the position of the next heading after that reference — or the end of the
    document when the reference falls in its final section.
    """
    last_reference = -1
    for index, block in enumerate(blocks):
        if _DEFINITION_RE.match(block):
            continue
        if identifier in _REFERENCE_RE.findall(block):
            last_reference = index

    if last_reference < 0:
        return len(blocks)

    for index in range(last_reference + 1, len(blocks)):
        if _HEADING_RE.match(blocks[index]):
            return index
    return len(blocks)


def _demote_unmatched(blocks: list[str], defined: set[str]) -> list[str]:
    """Rewrite references with no definition back to the digits they came from.

    §4's syntax is only meaningful when the pair exists; a lone ``[^2]`` would render as
    literal brackets and would fail the contract validator, so the honest fallback is the
    plain number the source actually showed.
    """

    def rewrite(match: re.Match[str]) -> str:
        identifier = match.group(1)
        return match.group(0) if identifier in defined else identifier

    return [
        "\n".join(
            line if _DEFINITION_RE.match(line) else _REFERENCE_RE.sub(rewrite, line)
            for line in block.split("\n")
        )
        for block in blocks
    ]

"""The contract conformance validator (TEST_STRATEGY.md §5).

Checks emitted Markdown against OUTPUT_CONTRACT.md mechanically. TEST_STRATEGY.md calls
this "the interoperation check that WP-assigned modules produce compatible fragments" —
it is not a style pass. Every fixture output must go through it.

Violations carry a rule id and a line number rather than a bare bool, because these
messages are the debugging surface for every extractor that emits a fragment.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pdfepub2md.contract.rules import PERMITTED_COMMENTS, Rule

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->")
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9-]*(\s[^<>]*)?/?>")
_AUTOLINK_RE = re.compile(r"<[a-zA-Z][a-zA-Z0-9+.-]*:[^<>\s]+>|<[^<>\s@]+@[^<>\s]+>")
_INLINE_CODE_RE = re.compile(r"`+[^`]*`+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_FENCE_RE = re.compile(r"^(```|~~~)")
_DELIMITER_ROW_RE = re.compile(r"^\|(?:\s*:?-{1,}:?\s*\|)+$")
_FOOTNOTE_DEF_RE = re.compile(r"^\[\^([^\]]+)\]:\s")
_FOOTNOTE_REF_RE = re.compile(r"\[\^([^\]]+)\]")
_BLOCK_PREFIX_RE = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]\s|>|\||#{1,6}\s|\[\^)")


@dataclass(frozen=True, slots=True)
class Violation:
    rule: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"line {self.line}: [{self.rule}] {self.message}"


def _split_front_matter(text: str) -> tuple[list[str], int]:
    """Return body lines and the 1-based line number the body starts at.

    Front matter (§11) is YAML and is not Markdown, so the Markdown rules below must
    not be applied to it. The offset is kept so reported line numbers stay true to the
    file the reader is looking at.
    """
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        return lines, 1
    for index in range(1, len(lines)):
        if lines[index] == "---":
            return lines[index + 1 :], index + 2
    return lines, 1


def _code_fence_mask(lines: list[str]) -> list[bool]:
    """True for lines inside a fenced code block, fence lines included.

    §1 permits fenced code blocks, and their contents are verbatim: HTML, pipes and
    hard wraps inside a fence are content, not contract violations.
    """
    mask = [False] * len(lines)
    fence: str | None = None
    for index, line in enumerate(lines):
        match = _FENCE_RE.match(line)
        if fence is None and match:
            fence = match.group(1)
            mask[index] = True
        elif fence is not None:
            mask[index] = True
            if line.startswith(fence):
                fence = None
    return mask


def _strip_inline_code(line: str) -> str:
    return _INLINE_CODE_RE.sub("", line)


def _check_encoding(lines: list[str], offset: int, out: list[Violation]) -> None:
    """§12: LF line endings, no trailing spaces, single blank line between blocks."""
    blank_run = 0
    for index, line in enumerate(lines):
        number = index + offset
        if line.endswith("\r"):
            out.append(Violation(Rule.ENCODING_LF, number, "CRLF line ending; §12 requires LF"))
        stripped = line.rstrip("\r")
        if stripped != stripped.rstrip():
            out.append(Violation(Rule.ENCODING_TRAILING_WHITESPACE, number, "trailing whitespace"))
        if stripped.strip() == "":
            blank_run += 1
            if blank_run == 2:
                out.append(
                    Violation(
                        Rule.ENCODING_BLANK_LINES,
                        number,
                        "consecutive blank lines; §12 allows one blank line between blocks",
                    )
                )
        else:
            blank_run = 0


def _check_headings(
    lines: list[str], offset: int, fenced: list[bool], *, document: bool, out: list[Violation]
) -> None:
    """§2: exactly one H1, and depth is never skipped."""
    levels: list[tuple[int, int]] = []
    for index, line in enumerate(lines):
        if fenced[index]:
            continue
        match = _HEADING_RE.match(line)
        if match:
            levels.append((len(match.group(1)), index + offset))

    h1s = [number for level, number in levels if level == 1]
    if document and not h1s:
        out.append(
            Violation(Rule.HEADING_H1_REQUIRED, offset, "document has no H1; §2 requires one")
        )
    for extra in h1s[1:]:
        out.append(
            Violation(
                Rule.HEADING_H1_UNIQUE, extra, "second H1; §2 permits exactly one per document"
            )
        )

    if not document:
        # Gap-free depth is a whole-document property, and Assemble is the component that
        # establishes it — `_normalise_headings` renumbers detected levels against the depth
        # actually reached, exactly as Assemble owns anchor insertion (INTERFACES.md §4).
        #
        # An extractor cannot produce a gap-free fragment even in principle: it sees one page
        # or one spine item, and a page that legitimately opens at H3 because its section
        # began earlier would have to either renumber against a document it cannot see, or
        # drop the heading. Checking this per fragment would force extractors to break the
        # contract in order to satisfy the validator — the same trap the footnote rule below
        # avoids for the same reason.
        return

    previous = 0
    for level, number in levels:
        if previous and level > previous + 1:
            out.append(
                Violation(
                    Rule.HEADING_GAP_FREE,
                    number,
                    f"heading depth jumps H{previous} to H{level}; §2 forbids skipped levels",
                )
            )
        previous = level


def _check_html(lines: list[str], offset: int, fenced: list[bool], out: list[Violation]) -> None:
    """§1: no raw HTML except the §7 anchors and the §9 flag blocks."""
    for index, line in enumerate(lines):
        if fenced[index]:
            continue
        number = index + offset
        bare = _strip_inline_code(line)

        for comment in _HTML_COMMENT_RE.findall(bare):
            on_own_line = line.strip() == comment
            permitted = any(pattern.match(comment) for pattern in PERMITTED_COMMENTS)
            if on_own_line and permitted:
                continue
            out.append(
                Violation(
                    Rule.ANCHOR_FORMAT,
                    number,
                    "comment is not a permitted §7 anchor or §9 flag on its own line",
                )
            )

        without_comments = _HTML_COMMENT_RE.sub("", bare)
        without_autolinks = _AUTOLINK_RE.sub("", without_comments)
        if _HTML_TAG_RE.search(without_autolinks):
            out.append(
                Violation(Rule.HTML_RAW, number, "raw HTML tag; §1 permits none outside §7 and §9")
            )


def _cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.strip().strip("|").split("|")]


def _check_tables(lines: list[str], offset: int, fenced: list[bool], out: list[Violation]) -> None:
    """§3: pipe tables need a header row, a delimiter row and a consistent column count.

    The contract's fallback rule makes this strict on purpose: anything not confidently
    a table must be emitted as text, never as a malformed table, so a ragged pipe block
    is always a defect in the emitter rather than an acceptable approximation.
    """
    index = 0
    while index < len(lines):
        if fenced[index] or not lines[index].lstrip().startswith("|"):
            index += 1
            continue

        start = index
        block: list[str] = []
        while index < len(lines) and not fenced[index] and lines[index].lstrip().startswith("|"):
            block.append(lines[index].strip())
            index += 1

        number = start + offset
        if len(block) < 2 or not _DELIMITER_ROW_RE.match(block[1]):
            out.append(
                Violation(
                    Rule.TABLE_PIPE_SYNTAX,
                    number,
                    "pipe table has no delimiter row under its header; §3 requires a header row",
                )
            )
            continue

        widths = {len(_cells(row)) for row in block}
        if len(widths) > 1:
            out.append(
                Violation(
                    Rule.TABLE_PIPE_SYNTAX,
                    number,
                    f"pipe table has ragged rows (column counts {sorted(widths)})",
                )
            )


def _check_footnotes(
    lines: list[str], offset: int, fenced: list[bool], out: list[Violation]
) -> None:
    """§4: every GFM footnote reference has a definition and every definition is used."""
    defined: dict[str, int] = {}
    referenced: dict[str, int] = {}
    for index, line in enumerate(lines):
        if fenced[index]:
            continue
        number = index + offset
        bare = _strip_inline_code(line)
        definition = _FOOTNOTE_DEF_RE.match(bare)
        if definition:
            defined.setdefault(definition.group(1), number)
            bare = bare[definition.end() :]
        for identifier in _FOOTNOTE_REF_RE.findall(bare):
            referenced.setdefault(identifier, number)

    for identifier, number in referenced.items():
        if identifier not in defined:
            out.append(
                Violation(
                    Rule.FOOTNOTE_UNDEFINED, number, f"footnote reference {identifier} is undefined"
                )
            )
    for identifier, number in defined.items():
        if identifier not in referenced:
            out.append(
                Violation(
                    Rule.FOOTNOTE_UNREFERENCED,
                    number,
                    f"footnote definition {identifier} is never referenced",
                )
            )


def _check_hard_wraps(
    lines: list[str], offset: int, fenced: list[bool], out: list[Violation]
) -> None:
    """§12: no hard wrapping — one paragraph per line.

    A paragraph is a run of consecutive plain lines; two or more of them means a source
    wrap survived. Hard wraps insert linebreak tokens mid-sentence and defeat
    paragraph-level chunking, which is the reason the rule exists at all.
    """
    run_start: int | None = None
    run_length = 0
    for index in range(len(lines) + 1):
        line = lines[index] if index < len(lines) else ""
        inside_fence = index < len(lines) and fenced[index]
        plain = (
            not inside_fence
            and line.strip() != ""
            and not _BLOCK_PREFIX_RE.match(line)
            and not line.lstrip().startswith("<!--")
            and not line.startswith("    ")
        )
        if plain:
            if run_start is None:
                run_start = index + offset
            run_length += 1
            continue
        if run_length > 1 and run_start is not None:
            out.append(
                Violation(
                    Rule.WHITESPACE_HARD_WRAP,
                    run_start,
                    f"paragraph spans {run_length} lines; §12 requires one paragraph per line",
                )
            )
        run_start, run_length = None, 0


def _run(lines: list[str], offset: int, *, document: bool) -> list[Violation]:
    fenced = _code_fence_mask(lines)
    out: list[Violation] = []
    _check_encoding(lines, offset, out)
    _check_headings(lines, offset, fenced, document=document, out=out)
    _check_html(lines, offset, fenced, out)
    _check_tables(lines, offset, fenced, out)
    if document:
        # Footnote pairing is a whole-document property. §4 gathers definitions "at the
        # end of the section in which the last reference occurs", and a section spans
        # pages, so a page fragment holding a reference whose definition lands on the
        # next page is correct — not a violation. Checking it per fragment would force
        # extractors to break the contract in order to satisfy the validator.
        _check_footnotes(lines, offset, fenced, out)
    _check_hard_wraps(lines, offset, fenced, out)
    return sorted(out, key=lambda violation: (violation.line, violation.rule))


def check_body(text: str) -> list[Violation]:
    """Validate a region of contract Markdown that is not a whole document.

    Anchors are permitted and an H1 is not required, which is what the
    OUTPUT_CONTRACT.md §13 worked examples are: assembled output with anchors already
    inserted, shown without the surrounding document. Assemble uses this to check one
    page region at a time and report the offending page rather than a whole-file diff.
    """
    return _run(text.split("\n"), 1, document=False)


def check_document(text: str) -> list[Violation]:
    """Validate a complete emitted Markdown document, front matter included."""
    body, offset = _split_front_matter(text)
    return _run(body, offset, document=True)


def check_fragment(text: str) -> list[Violation]:
    """Validate one ExtractionResult ``markdown_fragment``.

    A fragment is not a document: it needs no H1, and it must not carry its own anchor.
    INTERFACES.md §4 gives anchor formatting a single owner in Assemble, so an anchor
    appearing here means two components are both trying to own it.
    """
    lines = text.split("\n")
    violations = _run(lines, 1, document=False)
    anchors = PERMITTED_COMMENTS[:2]
    for index, line in enumerate(lines):
        if any(pattern.match(line.strip()) for pattern in anchors):
            violations.append(
                Violation(
                    Rule.FRAGMENT_ANCHOR,
                    index + 1,
                    "fragment carries a unit anchor; INTERFACES.md §4 reserves those for Assemble",
                )
            )
    return sorted(violations, key=lambda violation: (violation.line, violation.rule))

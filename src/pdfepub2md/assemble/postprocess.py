"""Running heads, footers and de-hyphenation (OUTPUT_CONTRACT.md §8).

These run after page extraction, not during it, because every rule here needs statistics
over the whole document: a line is only a running head if it recurs across pages, and a
hyphen is only spurious if the joined word is attested elsewhere. PIPELINE.md §8 places
them in Assemble for exactly that reason.

§8's justification: "repeated furniture is pure token waste and pollutes retrieval;
conservative de-hyphenation repairs tokenisation without inventing words."
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from pdfepub2md.extract.text_layer import SOFT_HYPHEN

#: §8 ASSUMPTION thresholds for recognising repeated furniture.
MIN_REPEAT_FRACTION = 0.40
MIN_OCCURRENCES = 3

#: §8: bare page numbers in a top or bottom block, arabic or roman.
FOLIO_RE = re.compile(r"^\s*[\divxlcIVXLC]+\s*$")

_DIGITS_RE = re.compile(r"\d+")
_WHITESPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


@dataclass(frozen=True, slots=True)
class Furniture:
    """The normalised lines recognised as running heads and footers."""

    heads: frozenset[str]
    feet: frozenset[str]

    def is_furniture(self, line: str, *, at_top: bool) -> bool:
        normalised = normalise(line)
        if not normalised:
            return False
        return normalised in (self.heads if at_top else self.feet)


def normalise(line: str) -> str:
    """§8's normalised form: digits collapsed to ``#``, whitespace collapsed.

    Collapsing digits is what lets "14   THE MEASUREMENT PROBLEM" and "15   THE
    MEASUREMENT PROBLEM" be recognised as the same running head.
    """
    collapsed = _DIGITS_RE.sub("#", line)
    return _WHITESPACE_RE.sub(" ", collapsed).strip()


def find_furniture(pages: list[list[str]]) -> Furniture:
    """Identify running heads and footers across *pages*.

    Each page is a list of *blocks*, and a block may span several lines — a table is one
    block of many. Only the first line of the first block and the last line of the last
    block can be furniture, since §8 locates it in "the top or bottom text block".

    Position matters: §8 requires the line to recur "in the same page-relative position".
    A phrase that happens to head one page and foot another is not furniture, and counting
    the two together would delete real text.
    """
    page_count = len([page for page in pages if page])
    if page_count == 0:
        return Furniture(frozenset(), frozenset())

    tops: Counter[str] = Counter()
    bottoms: Counter[str] = Counter()
    for page in pages:
        edges = _edges(page)
        if edges is None:
            continue
        top, bottom = edges
        tops[normalise(top)] += 1
        bottoms[normalise(bottom)] += 1

    threshold = max(MIN_OCCURRENCES, MIN_REPEAT_FRACTION * page_count)
    return Furniture(
        heads=frozenset(line for line, count in tops.items() if line and count >= threshold),
        feet=frozenset(line for line, count in bottoms.items() if line and count >= threshold),
    )


def _edges(blocks: list[str]) -> tuple[str, str] | None:
    """The page's first and last physical lines."""
    present = [block for block in blocks if block.strip()]
    if not present:
        return None
    return present[0].split("\n")[0], present[-1].split("\n")[-1]


def strip_furniture(page: list[str], furniture: Furniture) -> list[str]:
    """Drop running heads, footers and bare folios from one page of blocks.

    Only the offending line is removed, not the block containing it: a running head that
    shares a block with the first line of body text must not take that text with it.

    §8: the folio's function is taken over by the §7 anchor, so removing it loses nothing
    a consuming model can use — the anchor cites the page more reliably than a printed
    number that may not match the physical page at all.
    """
    blocks = [block for block in page if block.strip()]
    if not blocks:
        return []

    first_line = blocks[0].split("\n")[0]
    if _is_removable(first_line, furniture, at_top=True):
        blocks[0] = "\n".join(blocks[0].split("\n")[1:])
        blocks = [block for block in blocks if block.strip()]
    if not blocks:
        return []

    last_line = blocks[-1].split("\n")[-1]
    if _is_removable(last_line, furniture, at_top=False):
        blocks[-1] = "\n".join(blocks[-1].split("\n")[:-1])
        blocks = [block for block in blocks if block.strip()]
    return blocks


def _is_removable(line: str, furniture: Furniture, *, at_top: bool) -> bool:
    if line.startswith("#") or line.startswith("|") or line.startswith("<!--"):
        return False
    return bool(FOLIO_RE.match(line)) or furniture.is_furniture(line, at_top=at_top)


def dehyphenate(text: str, vocabulary: frozenset[str]) -> str:
    """Resolve every soft hyphen introduced at a line wrap.

    §8: join "when the joined word appears elsewhere in the document unhyphenated, or
    appears in a reference wordlist; otherwise the hyphen is kept". Keeping the hyphen is
    the safe default — "well-known" broken across lines must survive as "well-known", and
    a joined form nobody can attest would be an invented word.
    """
    if SOFT_HYPHEN not in text:
        return text

    def resolve(match: re.Match[str]) -> str:
        left, right = match.group(1), match.group(2)
        joined = f"{left}{right}"
        if joined.lower() in vocabulary:
            return joined
        return f"{left}-{right}"

    return re.sub(rf"([^\W\d_]+){SOFT_HYPHEN}([^\W\d_]+)", resolve, text)


def build_vocabulary(texts: list[str], wordlist: frozenset[str] = frozenset()) -> frozenset[str]:
    """Words attested by the document itself, plus any reference wordlist.

    The union is deliberate here, and deliberately different from routing. §8 admits two
    grounds for rejoining a split word — "appears elsewhere in the document unhyphenated,
    or appears in a reference wordlist" — and both are sound, because the question is
    whether *this* joined form is a real word and the document is good evidence about its
    own vocabulary.

    Routing asks a different question and had to drop the document clause: a mis-mapped
    text layer repeats its garbage consistently, so document attestation cannot tell
    garbage from prose (RISKS.md R8). Recall matters there, precision here. Do not
    "harmonise" these two rules; they diverge on purpose.

    Soft hyphens are stripped before harvesting so a word that only ever appears split
    cannot vouch for its own joining.
    """
    words: set[str] = set(wordlist)
    for text in texts:
        cleaned = text.replace(SOFT_HYPHEN, "\x00")
        words.update(match.group(0).lower() for match in _WORD_RE.finditer(cleaned))
    words.discard("")
    return frozenset(words)


def has_unresolved_hyphens(text: str) -> bool:
    return SOFT_HYPHEN in text

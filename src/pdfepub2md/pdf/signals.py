"""PageSignals computation (PIPELINE.md §2).

Pure arithmetic over page text and image geometry, deliberately free of any PDF library.
TEST_STRATEGY.md §4 replays routing decisions offline from recorded signals, so every
function here has to be reproducible from data the sidecar already carries.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING

from pdfepub2md.schemas import PageSignals

if TYPE_CHECKING:
    from pdfepub2md.pdf.reader import DocumentHandle, PdfReader

REPLACEMENT_CHARACTER = "�"

#: PIPELINE.md §2 counts "alphabetic tokens of length ≥ 3".
_TOKEN_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)

#: The vendored SCOWL wordlist. See RISKS.md R8 for the licence and the calibration that
#: selected it, and scripts/build_wordlist.py for how it is derived from upstream.
WORDLIST_PACKAGE = "pdfepub2md.assets.wordlists"
DEFAULT_WORDLIST = "en.txt"


def tokens(text: str) -> list[str]:
    """Alphabetic tokens of length ≥ 3, lowercased."""
    return [match.group(0).lower() for match in _TOKEN_RE.finditer(text)]


@dataclass(frozen=True, slots=True)
class Lexicon:
    """Decides whether a token is a real word, by wordlist membership alone.

    PIPELINE.md §2 previously also counted a token attested by occurring ≥ 2 times in the
    document. That clause is gone, and its absence is the whole point of the signal. A
    broken ToUnicode map is a bijection from glyph to wrong character, so it preserves
    token repetition exactly: mis-mapped text scored 0.837 under the old rule, identical
    to real prose, which left rule 3 with no discriminating power at all. Membership in a
    fixed vocabulary is the only test that separates them — measured 0.771 against 0.000.

    The document-attestation idea survives where it belongs, in
    :func:`pdfepub2md.assemble.postprocess.build_vocabulary`: for rejoining a hyphenated
    word, evidence from the document itself is exactly the right test. Recall matters
    here, precision matters there. RISKS.md R8 records the whole argument.
    """

    wordlist: frozenset[str]

    @classmethod
    def from_words(cls, words: Iterable[str]) -> Lexicon:
        cleaned = {
            unicodedata.normalize("NFC", word.strip()).lower() for word in words
        }
        return cls(wordlist=frozenset(cleaned - {""}))

    @classmethod
    def from_wordlist_file(cls, path: Path) -> Lexicon:
        """Load a wordlist asset, one word per line."""
        return cls.from_words(path.read_text(encoding="utf-8").splitlines())

    def is_word(self, token: str) -> bool:
        return token in self.wordlist

    def __bool__(self) -> bool:
        return bool(self.wordlist)


#: An empty lexicon. Every page scores 0.0, so rule 3 would send the whole document to
#: OCR — which is why callers must disable rule 3 rather than pass this by accident.
EMPTY_LEXICON = Lexicon(wordlist=frozenset())


@cache
def default_lexicon() -> Lexicon:
    """The vendored English wordlist, read once per process.

    Cached because it is ~89,000 entries and every document needs it; reading it per file
    would make the wordlist the dominant cost of converting a short PDF.
    """
    source = files(WORDLIST_PACKAGE).joinpath(DEFAULT_WORDLIST)
    return Lexicon.from_words(source.read_text(encoding="utf-8").splitlines())


def replacement_ratio(text: str) -> float:
    """U+FFFD count over character count; 0 when there are no characters.

    A high ratio means the text layer decodes through a broken ToUnicode map — glyphs
    are present but their character codes are wrong.
    """
    if not text:
        return 0.0
    return text.count(REPLACEMENT_CHARACTER) / len(text)


def lexicon_hit_rate(text: str, lexicon: Lexicon) -> float:
    """Fraction of qualifying tokens the lexicon recognises.

    A page with no qualifying tokens scores 0.0, which routes it to OCR under rule 3.
    That is the correct outcome: a page whose text layer yields nothing word-shaped is
    exactly the case OCR exists for, and rule 1 will usually have caught it already.
    """
    page_tokens = tokens(text)
    if not page_tokens:
        return 0.0
    return sum(1 for token in page_tokens if lexicon.is_word(token)) / len(page_tokens)


def signals_for(text: str, image_coverage: float, lexicon: Lexicon) -> PageSignals:
    """The four PIPELINE.md §2 signals for one page."""
    return PageSignals(
        chars=len(text),
        replacement_ratio=replacement_ratio(text),
        lexicon_hit_rate=lexicon_hit_rate(text, lexicon),
        image_coverage=min(1.0, max(0.0, image_coverage)),
    )


def page_signals(
    reader: PdfReader, doc: DocumentHandle, page_no: int, lexicon: Lexicon
) -> PageSignals:
    """The INTERFACES.md §7 ``page_signals`` operation, as a free function over the seam.

    See :mod:`pdfepub2md.pdf.reader` for why this is not a reader method: the lexicon is
    document-scoped and the reader is page-scoped.
    """
    return signals_for(
        reader.page_text(doc, page_no), reader.page_image_coverage(doc, page_no), lexicon
    )

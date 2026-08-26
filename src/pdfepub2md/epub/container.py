"""OCF container access (PIPELINE.md §7, decision D6).

D6 chose direct OCF traversal with stdlib ``zipfile`` over EbookLib, which is AGPL and was
designed out for the same reason PyMuPDF is confined to one module (RISKS.md R1). An EPUB
is a zip whose ``container.xml`` and OPF are plain members, so nothing is lost by reading
it directly.

Order matters here. PIPELINE.md §7 puts the DRM check *first*, and F13 asserts "no
extraction attempted" — so the encryption test happens before any content member is read,
not merely before content is emitted.
"""

from __future__ import annotations

import warnings
import zipfile
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

#: ARCHITECTURE.md §8 archive-bomb bounds (ASSUMPTION, escalated as RISKS.md R6).
MAX_MEMBER_BYTES = 2 * 1024**3
MAX_COMPRESSION_RATIO = 200

MIMETYPE_MEMBER = "mimetype"
EPUB_MIMETYPE = b"application/epub+zip"
ENCRYPTION_MEMBER = "META-INF/encryption.xml"
CONTAINER_MEMBER = "META-INF/container.xml"

#: BeautifulSoup's stdlib parser. ARCHITECTURE.md §5 chose BS4 for its tolerance of
#: malformed XHTML; ``html.parser`` preserves ``epub:type`` as a literal attribute name,
#: verified against a generated fixture, and adds no dependency beyond BS4 itself.
PARSER = "html.parser"


def parse(markup: str) -> BeautifulSoup:
    """Parse EPUB markup, suppressing the XML-parsed-as-HTML warning.

    container.xml and the OPF are XML, and we parse them with an HTML parser on purpose:
    ARCHITECTURE.md §5 chose BS4 for tolerance of malformed markup, and the XML tree builder
    would pull in lxml, a dependency the package does not declare. BS4 warns on every such
    parse; the choice is deliberate, so the warning is noise.

    Filtered here rather than at module scope because pytest resets global warning filters,
    and a suppression that only works outside the test suite is not a suppression.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        return BeautifulSoup(markup, PARSER)


class EpubError(Exception):
    """Base for EPUB container failures."""


class DrmProtected(EpubError):
    """``META-INF/encryption.xml`` is present.

    PIPELINE.md §7 maps this to FileRecord REJECTED with ``drm_protected``. ARCHITECTURE.md
    §8 is emphatic that the system "never attempts circumvention", so this is a refusal and
    not a problem to be worked around.

    RISKS.md R9 records the known cost: some DRM-free EPUBs carry ``encryption.xml`` purely
    for font obfuscation and are rejected too. Distinguishing the entry types risks silently
    dropping encrypted *content*, so the conservative rule stands and the reason code makes
    occurrences visible.
    """


class ArchiveBomb(EpubError):
    """A member declares an implausible expansion. REJECTED ``archive_bomb``."""


class EpubParseError(EpubError):
    """The container or OPF could not be read.

    PIPELINE.md §7 classes this ``deterministic`` — never retried — and maps it to
    FileRecord FAILED with ``epub_parse_error``.
    """


@dataclass(frozen=True, slots=True)
class MemberGuard:
    """Bounds on what a single zip member may expand to."""

    max_bytes: int = MAX_MEMBER_BYTES
    max_ratio: int = MAX_COMPRESSION_RATIO

    def check(self, info: zipfile.ZipInfo) -> None:
        if info.file_size > self.max_bytes:
            raise ArchiveBomb(
                f"{info.filename} declares {info.file_size} bytes uncompressed"
            )
        if info.compress_size > 0:
            ratio = info.file_size / info.compress_size
            if ratio > self.max_ratio:
                raise ArchiveBomb(f"{info.filename} expands {ratio:.0f}:1")


class EpubContainer:
    """Read access to an OCF container, with the D6 refusals applied on open.

    The guard runs on the *declared* size from the zip directory rather than on the bytes
    already read, so a bomb is refused before it is expanded — checking afterwards would be
    checking after the damage.
    """

    def __init__(self, path: Path, guard: MemberGuard | None = None) -> None:
        self._guard = guard or MemberGuard()
        try:
            self._zip = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as error:
            raise EpubParseError(f"{path.name} is not a readable zip: {error}") from error

        self._names = set(self._zip.namelist())

        # DRM first, before any content member is touched (PIPELINE.md §7, F13).
        if ENCRYPTION_MEMBER in self._names:
            self._zip.close()
            raise DrmProtected(f"{path.name} carries {ENCRYPTION_MEMBER}")

    def __enter__(self) -> EpubContainer:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._zip.close()

    # --- membership ---------------------------------------------------------------

    def has(self, name: str) -> bool:
        return name in self._names

    @property
    def is_epub(self) -> bool:
        """The ``mimetype`` member test PIPELINE.md §1 sniffs on at intake."""
        if MIMETYPE_MEMBER not in self._names:
            return False
        return self.read(MIMETYPE_MEMBER).strip() == EPUB_MIMETYPE

    def read(self, name: str) -> bytes:
        """Read one member, refusing an implausible expansion."""
        try:
            info = self._zip.getinfo(name)
        except KeyError as error:
            raise EpubParseError(f"missing member {name}") from error
        self._guard.check(info)
        try:
            return self._zip.read(name)
        except (zipfile.BadZipFile, OSError) as error:
            raise EpubParseError(f"cannot read {name}: {error}") from error

    def read_text(self, name: str) -> str:
        """Read a member as text.

        XHTML declares its own encoding, but the OCF spec requires UTF-8 for the container
        and OPF, and real EPUBs are overwhelmingly UTF-8 throughout. A decode error is
        repaired rather than fatal: losing one mis-encoded character is a better outcome
        than failing an otherwise readable book.
        """
        return self.read(name).decode("utf-8", errors="replace")

    # --- structure ----------------------------------------------------------------

    @property
    def opf_path(self) -> str:
        """The OPF path from ``META-INF/container.xml``'s first rootfile."""
        if CONTAINER_MEMBER not in self._names:
            raise EpubParseError(f"no {CONTAINER_MEMBER}")

        soup = parse(self.read_text(CONTAINER_MEMBER))
        rootfile = soup.find("rootfile")
        full_path = rootfile.get("full-path") if rootfile else None
        if not full_path:
            raise EpubParseError(f"{CONTAINER_MEMBER} declares no rootfile full-path")
        return str(full_path)

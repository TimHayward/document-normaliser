"""pdfepub2md — PDF and EPUB to AI-consumable Markdown.

The specification lives in docs/framework/. Those documents are authoritative:
where this code and a framework document disagree, the document is right.
"""

__version__ = "0.1.0"

#: Value of the ``generator`` front-matter field (OUTPUT_CONTRACT.md §11) and of
#: ``tool_versions.application`` in the sidecar (METADATA_SCHEMA.md §1).
APPLICATION = f"pdfepub2md {__version__}"

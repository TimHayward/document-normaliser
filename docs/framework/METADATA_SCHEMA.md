# METADATA_SCHEMA.md

The metadata sidecar (decision D4). Format: JSON, UTF-8, one object per source document. Naming: `{stem}.metadata.json` beside `{stem}.md` in the same output directory. Write condition: PIPELINE.md §10 (on request via `sidecar: always`, or automatically whenever any page is not `ok` or any page FAILED).

## 1. Schema

Field types use JSON Schema vocabulary. R = required, O = optional. The machine-readable version of this schema is `SidecarMetadata` in INTERFACES.md; that copy is authoritative for implementation.

| Field | Type | R/O | Meaning |
|---|---|---|---|
| `schema_version` | string (semver) | R | Version of this sidecar schema |
| `source_filename` | string | R | Original upload filename |
| `source_sha256` | string (64 hex) | R | Content hash of the source file |
| `format` | "pdf" \| "epub" | R | Detected source format |
| `output_filename` | string | R | Emitted Markdown filename |
| `page_count` | integer ≥ 0 | R for pdf | Physical page count; absent for epub |
| `spine_item_count` | integer ≥ 0 | R for epub | Spine items processed; absent for pdf |
| `job_id` | string (uuid) | R | Owning job |
| `started_at` / `completed_at` | string (RFC 3339 UTC) | R | Processing timestamps for this file |
| `tool_versions` | object: {application, pymupdf, tesseract, bs4} → string | R | Exact versions used; keys absent for tools not invoked |
| `model_versions` | object: {vision_model, prompt_version} → string | R when vision used | Model id string and prompt protocol version |
| `token_count` | integer ≥ 0 | R | Token count of the emitted Markdown |
| `token_count_method` | "anthropic_count_tokens" \| "bytes/4" | R | How token_count was produced |
| `structural_map` | array of {level: int 1..6, text: string, anchor: string} | R | Ordered headings with nearest preceding anchor |
| `pages` | array of PageEntry | R for pdf | One entry per physical page, in order |
| `items` | array of ItemEntry | R for epub | One entry per spine item, in order |
| `warnings` | array of string | O | Non-fatal conditions (e.g. `notes_unresolved`) |

PageEntry:

| Field | Type | R/O | Meaning |
|---|---|---|---|
| `page` | integer ≥ 1 | R | Physical page number |
| `route` | "text_layer" \| "ocr" \| "vision" | R | Final extraction route (vision implies it began as ocr) |
| `status` | "ok" \| "low_confidence" \| "suspect" \| "failed" | R | Per PIPELINE.md §5 and §6 |
| `signals` | object | R | The PageSignals that drove routing: chars, replacement_ratio, lexicon_hit_rate, image_coverage |
| `ocr_confidence` | number 0..100 | R when route ≠ text_layer | Tesseract page_conf |
| `ocr_low_frac` | number 0..1 | O | Fraction of words below word-confidence 60 |
| `fabrication` | object | R when route = vision | ocr_vision_agreement (0..1), length_ratio (number or null), illegible_marks (int) |
| `failure_reason` | string | R when status = failed | Reason code from PIPELINE.md |

ItemEntry (EPUB): `item_id` (string, R), `href` (string, R), `status` ("ok" \| "failed", R), `failure_reason` (O).

## 2. Design notes

- Per-page routing signals are stored precisely so threshold recalibration (TEST_STRATEGY.md §4) can replay decisions offline against real traffic without reprocessing files.
- Timestamps are UTC only; local-time ambiguity has no place in provenance.
- The sidecar never contains extracted text. Text lives in the Markdown; the sidecar is provenance and quality only, so it can be retained on a different schedule from content if the user later requires it.

## 3. Complete populated example

```json
{
  "schema_version": "1.0.0",
  "source_filename": "hartley-ledgers-1893.pdf",
  "source_sha256": "9f2c1a7e0b4d5c6f8a9b0c1d2e3f40516273849fa0b1c2d3e4f5061728394a5b",
  "format": "pdf",
  "output_filename": "hartley-ledgers-1893.md",
  "page_count": 3,
  "job_id": "6f1d2c34-9a8b-4c5d-8e7f-102938475665",
  "started_at": "2026-08-25T10:14:03Z",
  "completed_at": "2026-08-25T10:15:41Z",
  "tool_versions": {
    "application": "pdfepub2md 0.1.0",
    "pymupdf": "1.28.2",
    "tesseract": "5.3.4"
  },
  "model_versions": {
    "vision_model": "claude-sonnet-5",
    "prompt_version": "extract-v1"
  },
  "token_count": 1874,
  "token_count_method": "anthropic_count_tokens",
  "structural_map": [
    { "level": 1, "text": "Hartley Ledgers 1893", "anchor": "p.1" },
    { "level": 2, "text": "March Accounts", "anchor": "p.2" }
  ],
  "pages": [
    {
      "page": 1,
      "route": "text_layer",
      "status": "ok",
      "signals": { "chars": 1412, "replacement_ratio": 0.0, "lexicon_hit_rate": 0.93, "image_coverage": 0.02 }
    },
    {
      "page": 2,
      "route": "ocr",
      "status": "low_confidence",
      "signals": { "chars": 0, "replacement_ratio": 0.0, "lexicon_hit_rate": 0.0, "image_coverage": 0.97 },
      "ocr_confidence": 78.4,
      "ocr_low_frac": 0.14
    },
    {
      "page": 3,
      "route": "vision",
      "status": "suspect",
      "signals": { "chars": 0, "replacement_ratio": 0.0, "lexicon_hit_rate": 0.0, "image_coverage": 0.99 },
      "ocr_confidence": 31.2,
      "ocr_low_frac": 0.61,
      "fabrication": {
        "ocr_vision_agreement": 0.38,
        "length_ratio": 1.42,
        "illegible_marks": 0
      }
    }
  ],
  "warnings": []
}
```

# PIPELINE.md

Each processing stage as a named unit. Types named here are the schemas in INTERFACES.md. Every stage is idempotent by construction: its output is stored under (file_sha256, page_number|item_id, stage_name, tool_version) and a stage finding its key present returns the stored output.

Error mode classes: `transient` (retried, max 2, backoff) and `deterministic` (never retried; propagates per the stated behaviour).

## 1. Stage: Intake

- Input: multipart HTTP stream.
- Output: JobManifest with one FileRecord per file; blobs written to `/blobs/{sha256}`.
- Behaviour: streams to storage while hashing; enforces ARCHITECTURE.md §6 limits and §8 refusals via magic-byte sniff (`%PDF-` prefix; ZIP local header plus `mimetype` member equal to `application/epub+zip`). Violations set the FileRecord to REJECTED with a reason code; the job proceeds.
- Errors: storage write failure `transient`; limit and sniff violations `deterministic` per file.
- Interface exposed: `POST /jobs` returning JobManifest; `GET /jobs/{id}` returning current JobManifest plus states.

## 2. Stage: PdfInventory

- Input: FileRecord (format pdf).
- Output: PageInventory: page count, per-page PageSignals.
- Behaviour: opens with PyMuPDF. If `is_encrypted` and no supplied password authenticates, FileRecord → REJECTED (`encrypted_no_password`). For each page, computes the signals used by PageRoute:
  - `chars`: length of `get_text("text")`.
  - `replacement_ratio`: U+FFFD count divided by chars (0 when chars is 0).
  - `lexicon_hit_rate`: fraction of alphabetic tokens of length ≥ 3 present in the reference wordlist. Wordlist membership only: an earlier revision also counted a token attested by occurring ≥ 2 times in the document, but that clause defeats the signal. A broken ToUnicode map is a bijection from glyph to wrong character, so it preserves token repetition exactly and mis-mapped text scores identically to prose under that clause — measured at 0.837 for both. Rule 3 below is the only consumer, and it exists to catch precisely that case. The document-attestation clause is retained deliberately in OUTPUT_CONTRACT.md §8, where the question is different and it is correct. See RISKS.md R8.
  - `image_coverage`: summed area of image blocks (`get_text("dict")` blocks with `type == 1`, verified field) divided by page area, clamped to 1.
- Errors: unparseable file `deterministic` → FileRecord FAILED (`pdf_parse_error`).

## 3. Stage: PageRoute (decision D2, part 1)

- Input: PageSignals.
- Output: RouteDecision ∈ {text_layer, ocr, none} with the evaluated signals attached.
- Rules, evaluated in order (all numeric values ASSUMPTION initial operating points; calibration method in TEST_STRATEGY.md §4; recorded per page in the sidecar so recalibration is data-driven):
  1. `chars < 32` → route `ocr` (blank pages resolve there, but only §5 can tell a blank page from an unreadable one: both yield no words, and `image_coverage` is what separates them — see R13).
  2. `replacement_ratio ≥ 0.05` → route `ocr` (broken ToUnicode maps produce replacement-heavy text). **Inert under PyMuPDF**, which falls back to glyph indices rather than emitting U+FFFD, so such files reach rule 3 as mis-decoded text instead; kept because the signal is real for other readers (R14).
  3. `lexicon_hit_rate < 0.40` → route `ocr` (garbage text layer: glyphs extract but decode wrongly).
  4. `image_coverage ≥ 0.90 and chars < 200` → route `ocr` (scanned page with stray text furniture).
  5. Otherwise → route `text_layer`.
- A single document may therefore mix routes page by page, which is the design intent.
- Errors: none (pure function).

## 4. Stage: TextExtract (route text_layer)

- Input: page handle.
- Output: ExtractionResult (source `text_layer`, status `ok`, confidence 1.0 by definition of the route).
- Behaviour: `get_text("dict")` blocks; reading order per OUTPUT_CONTRACT.md §10; serialises to contract Markdown fragments with structural events (heading candidates by font size, table candidates by ruling lines and aligned word columns). Table detection specifics are an implementation judgement bounded by the contract's fallback: anything not confidently a table is emitted as text, never as a malformed table. 
- Errors: per-page extraction exception `deterministic` → page FAILED (`text_extract_error`); file continues.

## 5. Stage: OcrExtract (route ocr; decision D2, part 2)

- Input: page handle.
- Output: ExtractionResult (source `ocr`) plus the rendered image retained at `/work/…/render.png` for possible escalation.
- Behaviour: render at 300 dpi (`get_pixmap(dpi=300)`, verified); Tesseract `image_to_data` (per-word confidence verified). Computes:
  - `page_conf`: mean confidence over words with conf ≥ 0.
  - `low_frac`: fraction of words with conf < 60.
- Acceptance (ASSUMPTION operating points, calibrated per TEST_STRATEGY.md §4):
  - `page_conf ≥ 85 and low_frac ≤ 0.10` → status `ok`.
  - `70 ≤ page_conf < 85` → status `low_confidence`, no escalation.
  - `page_conf < 70 or low_frac > 0.25` → escalate to VisionExtract.
- Empty result (no words recognised): resolved on `image_coverage` from the same PageSignals that drove routing, because "nothing on the page" and "nothing legible on the page" are the same observation and opposite outcomes (R13).
  - `image_coverage < 0.10` → the page is blank: emit anchor only, status `ok`.
  - otherwise → the page carries ink that OCR could not read at all: escalate to VisionExtract, exactly as `page_conf = 0` already implies.
- Errors: Tesseract process failure `transient`; render failure `deterministic` → page emits anchor only, status `ok`.

## 6. Stage: VisionExtract with fabrication controls (decision D3)

- Input: rendered page image, the OCR ExtractionResult, page context (document title, previous page's final sentence for continuity).
- Output: ExtractionResult (source `vision`) with FabricationSignals.
- Egress: this is the only stage that leaves the host. Image is base64 in an image content block (format verified as supported). Image longest side is capped at 2200 px before sending (ASSUMPTION; bounds visual token cost, which is ceil(w/28) × ceil(h/28) per the verified formula).
- Prompt protocol (fixed, versioned, recorded in the sidecar as `prompt_version`):
  - Transcribe exactly what is legible; mark every unreadable region with the literal token `⟦illegible⟧`; never guess a word; output a final line `LEGIBILITY: full|partial|poor`.
  - Serialise directly to the OUTPUT_CONTRACT.md fragment rules (headings, tables, figure markers).
- FabricationSignals computed on return:
  - `ocr_vision_agreement`: F1 over lowercased word multisets between the Tesseract output and the vision output, digits compared strictly. 
  - `length_ratio`: vision word count divided by OCR word count (∞-safe: OCR count 0 gives ratio recorded as null).
  - `illegible_marks`: count of `⟦illegible⟧` tokens.
- Status assignment (ASSUMPTION operating points, calibrated):
  - `agreement ≥ 0.60` → `ok` (vision corroborates the degraded OCR).
  - `agreement < 0.60 and illegible_marks ≥ 1` → `low_confidence` (model acknowledged difficulty; plausible on poor scans).
  - `agreement < 0.50 and illegible_marks == 0 and page_conf < 40` → `suspect` (fluent text from a page deterministic OCR could barely read, with no admission of difficulty: the fabrication signature).
  - `length_ratio` outside [0.5, 2.0] (when non-null) → downgrade one step (`ok` → `low_confidence` → `suspect`).
- Page FAILED (`vision_failed`) when: the API call exhausts retries; the response is empty; or the page is `suspect` and the job flag `strict` is true. With `strict` false (default), `suspect` content is included flagged per OUTPUT_CONTRACT.md §9; it is never silently accepted as `ok`.
- Optional control, off by default (`double_pass: true` per job): a second independent call; normalised word-level edit distance between the two transcriptions > 0.15 (ASSUMPTION) → `suspect`. Doubles the cost of escalated pages; RISKS.md R3 carries the trade.
- Errors: 429 and 5xx `transient`; content refusal by the API `deterministic` → page FAILED (`vision_refused`).

## 7. Stage: EpubConvert (decision D6)

- Input: FileRecord (format epub).
- Output: one ExtractionResult per spine item, status `ok` (no confidence machinery: EPUB text is authoritative).
- Behaviour, all mechanisms verified in framework preparation:
  1. DRM check first: zip member `META-INF/encryption.xml` present → FileRecord REJECTED (`drm_protected`). Font-obfuscation-only encryption.xml entries also reject under this rule; distinguishing them is an open item (RISKS.md R9) because processing a partially encrypted container risks silent content loss.
  2. Parse `META-INF/container.xml` for the OPF path; parse the OPF manifest (id → href, media-type) and spine (ordered idrefs). Spine order is the document order; manifest items not in the spine are consulted only when referenced (images, notes).
  3. Per spine item, parse XHTML with BeautifulSoup and map: h1..h6 per contract §2; p to paragraphs; table to contract §3; ol, ul, blockquote, pre, code to their GFM forms; img to figure markers (§5) using alt then figcaption as caption.
  4. Footnotes and endnotes: `epub:type="noteref"` links resolve to their target `aside epub:type="footnote|endnote"` (in-item or cross-item via manifest href); emitted as GFM footnotes at the reference's section per contract §4; resolved note bodies are suppressed at their original location. Legacy EPUB2 without epub:type: anchors whose target element carries class containing `footnote` or `note` are treated the same (heuristic, [unverified] coverage; fallback: unresolved notes remain plain links and the sidecar records `notes_unresolved: true`).
  5. Item boundary anchors per contract §7.
- Errors: malformed container or OPF `deterministic` → FileRecord FAILED (`epub_parse_error`); a single malformed spine item is skipped with a page-style failure marker and the file continues.

## 8. Stage: Assemble

- Input: ordered ExtractionResults for the file.
- Output: AssembledDocument (full Markdown string plus structural map).
- Behaviour: concatenates fragments in page or spine order with anchors; applies running head and footer removal and de-hyphenation (contract §8: these need whole-document statistics, hence post-page placement); enforces heading uniqueness and gap-free hierarchy; builds the structural map (ordered list of headings with level and anchor) for the sidecar.
- Errors: none expected beyond programming defects; any exception → FileRecord FAILED (`assemble_error`).

## 9. Stage: Emit

- Input: AssembledDocument.
- Output: `/out/{file_sha}/{stem}.md` where stem is the source filename stem, sanitised (NFC, path separators and control characters stripped, collision suffix `-2`, `-3` within the job).
- Errors: storage `transient`.

## 10. Stage: SidecarWrite (decision D4, write condition)

- Input: AssembledDocument, all per-page ExtractionResults, JobManifest entry.
- Output: `/out/{file_sha}/{stem}.metadata.json` per METADATA_SCHEMA.md.
- Write condition: written when the job flag `sidecar: always` is set, or automatically when any page has status other than `ok` or the file has any FAILED page. Rationale: a clean born-digital conversion needs no sidecar for consumption, but any degradation must be inspectable; silent degradation is prohibited by D3.
- Token counting: `token_count` is computed by calling the Anthropic `count_tokens` endpoint with the emitted Markdown (verified: endpoint accepts messages and returns an input token estimate without billing) when vision egress is permitted for the job; otherwise a local approximation is recorded with `token_count_method: "bytes/4"` so a zero-egress job stays zero-egress. The method used is always recorded.
- Errors: count_tokens failure degrades to the local method, `deterministic`, never fails the file.

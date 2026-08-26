# ARCHITECTURE.md

Framework for a web application converting uploaded PDF and EPUB files into Markdown optimised for AI model consumption. This document defines system boundaries, components, data flow, storage layout, the failure and retry model, and technology choices. It also holds the decision register for the seven required decisions.

## 1. Decision register

| # | Decision | Resolution | Specified in |
|---|----------|------------|--------------|
| D1 | Markdown output contract | GFM subset with HTML-comment anchors, YAML front matter, linearised table fallback | OUTPUT_CONTRACT.md |
| D2 | Extraction routing | Page-level signal set (char count, replacement ratio, lexicon hit rate, image coverage) with three routes: text layer, deterministic OCR, AI vision | PIPELINE.md §4 |
| D3 | OCR fabrication control | OCR-vision agreement scoring, mandatory illegibility protocol in the vision prompt, length sanity bounds, optional double-pass, four-state page status | PIPELINE.md §6 |
| D4 | Metadata sidecar | JSON sidecar, written on request or automatically when any page is not `ok`; full provenance | METADATA_SCHEMA.md |
| D5 | Job and bundle model | Two-level state machine (job, file) plus page states; per-file isolation; content-addressed resumability; retention defaults escalated | §6 and §7 below |
| D6 | EPUB path | Direct OCF traversal with stdlib zipfile plus BeautifulSoup; spine order authoritative; DRM files rejected, never circumvented | PIPELINE.md §7 |
| D7 | Data handling and legal boundaries | All deterministic processing local to the service; only rasterised page images escalated to the vision path leave the system; refusal list defined | §8 below |

Assumptions are marked ASSUMPTION inline throughout the set and consolidated in RISKS.md.

## 2. System boundaries

In scope: browser upload of a bundle, job orchestration, per-file conversion, Markdown and sidecar emission, download of results, storage lifecycle.

Out of scope: user accounts and authentication policy (the design assumes a single authenticated tenant; multi-tenancy is an open item in RISKS.md), document editing, format targets other than Markdown, hosting and CI selection.

External dependencies that cross the boundary: a Messages-API-compatible endpoint for the vision extraction path only, Anthropic first-party by default. Nothing else leaves the system. See §8.

## 3. Components

1. **Upload API**. Accepts a multipart bundle, streams each file to blob storage, computes SHA-256 during streaming, validates count and size limits, creates the job manifest. Rejects individual files that fail type sniffing without failing the bundle.
2. **Job orchestrator**. Owns the job and file state machines, fans out one worker task per file, aggregates terminal states, exposes job status. Never touches file content.
3. **File worker**. Runs the pipeline stages in PIPELINE.md for one file. A worker crash affects only its file.
4. **Route engine**. Per-page classification for PDFs (PIPELINE.md §4). Pure function over page signals; no I/O beyond reading the page.
5. **Deterministic extractors**. PDF text-layer extractor (PyMuPDF), OCR extractor (Tesseract via pytesseract), EPUB converter (zipfile plus BeautifulSoup).
6. **Vision extractor**. Sends rasterised page images to the configured Messages API endpoint under the fabrication-control protocol. The only network-egress component.
7. **Assembler and post-processor**. Merges page results in order, removes running heads and footers, de-hyphenates, inserts anchors, writes front matter.
8. **Sidecar writer**. Emits the metadata JSON per METADATA_SCHEMA.md when its write condition holds.
9. **Storage layer**. Content-addressed blob store plus job workspace. §7.
10. **Web UI**. Upload, per-file progress, per-page status badges, result download. Thin client over the Upload API and orchestrator status endpoint.

## 4. Data flow

```
browser ──multipart──▶ Upload API ──▶ blob store (source files, by SHA-256)
                          │
                          ▼
                    Job orchestrator ──▶ job manifest (jobs/{job_id}/manifest.json)
                          │  one task per file
                          ▼
                     File worker
        ┌── PDF ────────────────────────┐        ┌── EPUB ─────────────┐
        │ page inventory                │        │ DRM check           │
        │ route engine per page         │        │ OPF parse           │
        │  ├─ text layer → extractor    │        │ spine traversal     │
        │  ├─ OCR → Tesseract           │        │ XHTML → Markdown    │
        │  └─ escalate → vision API ────┼──▶ configured endpoint (images only)
        │ page results (work/…)         │        └─────────────────────┘
        └───────────────┬───────────────┘
                        ▼
              Assembler + post-processor
                        ▼
        out/{file_sha}/{stem}.md  [+ {stem}.metadata.json]
                        ▼
              orchestrator marks file terminal; job terminal when all files terminal
```

## 5. Technology choices

| Concern | Choice | Rationale | Rejected alternatives |
|---|---|---|---|
| Runtime | Python 3.12 | All required extraction libraries verified working on 3.12 in this framework's verification run; both implementing models are strongest in Python for this domain | Node.js (weaker deterministic PDF tooling), JVM/Tika (heavier, coarser page-level control) |
| PDF parsing and rasterisation | PyMuPDF 1.28 | Verified in this framework's preparation: `get_text` in text, dict and words modes; `sort=True` reading-order sort; block `type` field separating text (0) and image (1) blocks; `get_pixmap(dpi=N)` rasterisation; `is_encrypted` and `needs_pass`. Single library covers inventory, extraction and rendering | pdfminer.six (no rasterisation, slower; licence MIT [unverified], fallback if the AGPL escalation in RISKS.md R1 resolves against PyMuPDF), pypdfium2 (capabilities [unverified]), Poppler CLI (process-spawn overhead, coarser structure) |
| OCR | Tesseract 5.3 via pytesseract (Apache 2.0 wrapper, verified from package metadata; engine licence [unverified], widely published as Apache 2.0) | Verified: `image_to_data` returns per-word confidence 0 to 100 with -1 sentinel rows, which D2 and D3 depend on | Cloud OCR services (violates D7 default of local deterministic processing; escalation path exists via vision anyway) |
| Vision extraction | Anthropic Messages API wire format, image content blocks. The *endpoint* is configurable (§8): Anthropic first-party by default, or any Messages-API-compatible router. The wire format is the commitment; the counterparty is not | Verified against Anthropic documentation: base64, URL and Files API image sources; JPEG, PNG, GIF, WebP accepted; 32 MB request limit; visual token cost is ceil(w/28) × ceil(h/28) patches, giving a computable per-image cost basis; `count_tokens` accepts images and returns an estimate without billing | Self-hosted open vision models (accuracy and hosting burden unquantified; would need its own evaluation, out of scope) |
| EPUB | stdlib zipfile + BeautifulSoup 4 (MIT, verified) | EbookLib is AGPL (verified from package metadata), same escalation as PyMuPDF; direct OCF traversal was verified feasible: container.xml and OPF are plain zip members, spine and manifest are plain XML, `epub:type` attributes parse with BeautifulSoup | EbookLib (AGPL; also verified working, retained as fallback if R1 resolves permissively) |
| HTML parsing | BeautifulSoup 4.14 (MIT, verified) | Verified parsing of `epub:type` noteref and footnote structures | lxml alone (works, but BS4 tolerance of malformed XHTML is the deciding factor; tolerance claim [unverified], fallback is lxml recover mode) |
| Job queue | Any at-least-once task queue; interface defined in INTERFACES.md so the choice does not bind the architecture | Per scope, no vendor selected. Constraint: the queue MUST deliver at least once and the pipeline is idempotent to absorb duplicates | n/a |
| Blob storage | Filesystem layout in §7; an object store mapping is 1:1 (path becomes key) | Same reasoning | n/a |

Licence exposure of PyMuPDF (AGPL or commercial) is escalated as RISKS.md R1 and MUST be resolved by the user before public deployment. The pipeline isolates PyMuPDF behind the `PdfReader` interface in INTERFACES.md so a swap to pdfminer.six plus pypdfium2 changes one module.

## 6. Job and bundle model (D5)

Upload limits, all ASSUMPTION, escalated in RISKS.md R6: at most 50 files per bundle, 200 MB per file, 1 GB per bundle, 2000 pages per PDF. Files over any limit are REJECTED individually; the bundle proceeds.

State machines (authoritative; INTERFACES.md carries the enum schemas):

```
Job:  CREATED → VALIDATING → RUNNING → COMPLETED
                                     → COMPLETED_WITH_ERRORS   (≥1 file not SUCCEEDED, ≥1 SUCCEEDED)
                                     → FAILED                  (0 files SUCCEEDED)
                CREATED|VALIDATING|RUNNING → CANCELLED

File: QUEUED → PROCESSING → SUCCEEDED
                          → FAILED      (unrecoverable error mid-pipeline)
              QUEUED → REJECTED         (pre-processing refusal: limits, type sniff, DRM, encrypted without password)

Page: PENDING → ROUTED → EXTRACTED{ok | low_confidence | suspect} | FAILED
```

Partial failure semantics: file isolation is absolute. No exception, timeout or refusal in one file's worker may alter another file's state. A FAILED or REJECTED file still yields a file entry in the job result listing its reason code. Page failure does not fail the file: the assembled Markdown carries a failure placeholder per OUTPUT_CONTRACT.md §9 and the file completes SUCCEEDED with the page listed in its sidecar, except when more than 50 per cent of pages fail (ASSUMPTION threshold, RISKS.md R6), in which case the file is FAILED.

Retry: each pipeline stage is retried at most twice on transient errors (I/O, API 429 and 5xx with exponential backoff honouring Retry-After). Deterministic errors (parse failure, refusal) are never retried.

Resumability: every stage writes its output under a key of (file_sha256, page_number, stage_name, tool_version) as defined in §7. Re-running a job or file skips any stage whose output key already exists. Because inputs are content-addressed, a re-uploaded identical file resumes at the assembler if page work exists.

## 7. Storage layout and lifecycle

```
/data
  /blobs/{sha256}                      source files, content-addressed, deduplicated
  /jobs/{job_id}/manifest.json         JobManifest (INTERFACES.md)
  /jobs/{job_id}/events.ndjson         append-only state transitions
  /work/{file_sha}/pages/{n}/render.png        rasterised page (OCR and vision routes only)
  /work/{file_sha}/pages/{n}/{stage}.json      stage outputs, ExtractionResult schema
  /out/{file_sha}/{stem}.md
  /out/{file_sha}/{stem}.metadata.json
```

Lifecycle: `/work` page images and stage outputs are deleted when the owning job reaches a terminal state plus a grace window of 72 hours for inspection (ASSUMPTION). `/blobs` sources are deleted 30 days after the last referencing job reaches a terminal state (ASSUMPTION; both figures escalated, RISKS.md R7). `/out` persists until user deletion. Deletion is a hard requirement for page images because they may contain the most sensitive renderings of user content.

## 8. Data handling and legal boundaries (D7)

Where content travels: source files, rendered page images and all deterministic processing remain on the service host. The only egress is the vision extraction path: a rasterised page image plus the fixed extraction prompt is sent to **the configured Messages API endpoint** over TLS. No source file is ever sent whole. EPUB content never leaves the system (no vision path exists for EPUB).

The endpoint is configuration, not architecture. The default is the Anthropic API first-party. A Messages-API-compatible router (OpenRouter and equivalents) may be configured instead, and doing so places that operator in the path: they receive the rasterised page images and the prompt. The framework does not assert who the counterparty is, because it cannot — that is a deployment decision, and stating one endpoint here while another is configured would be exactly the drift the document set exists to prevent. The exposure is escalated as RISKS.md R2.

User control: a per-job flag `allow_vision` (default true) disables the escalation entirely; with it false, pages that would escalate are marked FAILED with reason `vision_disabled`. This gives the user a zero-egress mode.

Refusals (file REJECTED, reason recorded, no partial processing):
- EPUB with META-INF/encryption.xml present (DRM). Detection verified as a zip member test. The system never attempts circumvention.
- Encrypted PDF where `needs_pass` is true and no password was supplied with the upload.
- Files whose sniffed magic bytes match neither PDF (%PDF-) nor OCF/ZIP with an EPUB mimetype member.
- Files exceeding the limits in §6.
- Archive bombs: ZIP members whose declared uncompressed size exceeds 2 GB or whose compression ratio exceeds 200:1 (ASSUMPTION bounds, RISKS.md R6).

Data residency of the configured endpoint is a user decision and is escalated (RISKS.md R2); the framework does not assert a region, nor — where a router is configured — how many parties are in the path.

## 9. Failure and retry model summary

- Transient vs deterministic error classification is defined per stage in PIPELINE.md.
- At-least-once queue delivery plus idempotent stages means duplicate execution is harmless: a stage finding its output key present returns it without recomputation.
- The orchestrator is the single writer of job and file states; workers report transitions through it, never write manifest state directly.
- A worker heartbeat lapse of 10 minutes (ASSUMPTION) returns the file to QUEUED at most once; a second lapse marks it FAILED with reason `worker_lost`.

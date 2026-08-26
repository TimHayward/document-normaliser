# BUILD_PLAN.md

Implementation split into discrete work packages. Assignment policy per the brief: ambiguous, architecture-bearing or cross-cutting work to Claude Opus 5; well-specified, bounded, deterministic modules to Claude Sonnet 5. Acceptance criteria are binary and reference the fixture IDs in TEST_STRATEGY.md. A package is complete only when its criteria pass and its outputs validate against INTERFACES.md.

Dependency order is topological top to bottom; packages at the same tier may proceed in parallel.

## WP01 Schemas and validation library

- Deliverable: INTERFACES.md schemas as code, shared validation helpers, the SidecarMetadata schema generated from METADATA_SCHEMA.md, and the contract conformance validator of TEST_STRATEGY.md §5.
- Dependencies: none.
- Assigned: **Opus 5**. Rationale: this package is the interoperation contract itself; an error here propagates into every other package, and generating SidecarMetadata from the prose tables requires judgement about conditional requirements.
- Acceptance: [ ] every schema in INTERFACES.md loads and validates its own examples; [ ] the METADATA_SCHEMA.md §3 example validates; [ ] the conformance validator rejects each of a committed set of deliberately malformed Markdown samples (one per contract rule) and accepts the OUTPUT_CONTRACT.md §13 after-examples.

## WP02 Storage layer

- Deliverable: content-addressed blob writes with streaming SHA-256, the ARCHITECTURE.md §7 layout, stage-output keying, lifecycle deletion tasks.
- Dependencies: WP01.
- Assigned: **Sonnet 5**. Rationale: fully specified, deterministic, no design freedom.
- Acceptance: [ ] identical content uploaded twice occupies one blob; [ ] stage outputs are retrievable by their key tuple; [ ] lifecycle deletion removes /work and /blobs entries on the specified schedule in an accelerated-clock test and never touches /out.

## WP03 Upload API and intake

- Deliverable: PIPELINE.md §1 including sniffing, limits, refusals, JobManifest creation.
- Dependencies: WP01, WP02.
- Assigned: **Sonnet 5**. Rationale: bounded I/O module with enumerated refusal rules.
- Acceptance: [ ] F13, F14, F15, F16 produce their exact REJECTED reasons at intake or inventory; [ ] a 3-file bundle with one rejection yields a manifest with the other two QUEUED; [ ] streamed hash equals a reference hash for a large file.

## WP04 Job orchestrator

- Deliverable: state machines, FileTask dispatch, sole-writer state endpoint, heartbeat and worker-loss handling, job status API.
- Dependencies: WP01, WP02.
- Assigned: **Opus 5**. Rationale: concurrency, at-least-once semantics and failure aggregation are the cross-cutting correctness core; state bugs here corrupt every result.
- Acceptance: [ ] the four bundle and state tests of TEST_STRATEGY.md §2 pass, including the duplicate-delivery idempotency test and the worker-loss sequence.

## WP05 PdfReader module and page inventory

- Deliverable: the PdfReader seam (INTERFACES.md §7) over PyMuPDF; PdfInventory and PageRoute stages exactly per PIPELINE.md §2 and §3.
- Dependencies: WP01.
- Assigned: **Sonnet 5**. Rationale: routing rules are specified to thresholds and rule order; the seam signatures are given; no judgement remains.
- Acceptance: [ ] F01 routes all text_layer; [ ] F06 all ocr; [ ] F08 and F09 route per-page as specified; [ ] F10b routes ocr by rule 3 with rule_fired recorded (F10a's rule-2 case is unreachable under PyMuPDF — R14 — and is covered instead by the reader test named there); [ ] F14 rejects then processes with password; [ ] every RouteDecision validates.

## WP06 Text-layer extractor and Markdown serialiser

- Deliverable: PIPELINE.md §4 including heading detection, table detection with contract fallback, multi-column reading order, figure and equation handling.
- Dependencies: WP01, WP05.
- Assigned: **Opus 5**. Rationale: this is the judgement-dense package (layout analysis, table confidence, column clustering); the contract bounds it but does not mechanise it.
- Acceptance: [ ] F01 through F05, F17, F18 golden diffs pass; [ ] F02 interleaving assertion holds; [ ] all fragments pass the WP01 conformance validator.

## WP07 OCR stage

- Deliverable: PIPELINE.md §5: rendering, Tesseract invocation, confidence computation, acceptance and escalation decision, render retention for escalation.
- Dependencies: WP01, WP05.
- Assigned: **Sonnet 5**. Rationale: deterministic wrapper with specified maths and thresholds.
- Acceptance: [ ] F06 pages reach ok with recorded metrics written to baseline.json; [ ] F07 pages escalate; [ ] the blank-render case emits anchor-only per specification.

## WP08 Vision extractor and fabrication controls

- Deliverable: PIPELINE.md §6: API client with retry and Retry-After handling, image capping, the versioned prompt protocol, FabricationSignals computation, status assignment, strict and double_pass flags, allow_vision refusal.
- Dependencies: WP01, WP07.
- Assigned: **Opus 5**. Rationale: prompt design, fabrication-signature logic and cost-bearing behaviour are architecture-bearing and were flagged by the user as the highest-risk area.
- Acceptance: [ ] F07 fabrication assertion passes; [ ] the suspect pathway triggers on the F07 variant constructed to elicit fluent invention; [ ] allow_vision: false test shows zero egress; [ ] all ExtractionResults validate including conditional fabrication fields.

## WP09 EPUB converter

- Deliverable: PIPELINE.md §7 end to end, including DRM rejection, OPF and spine traversal, XHTML mapping, footnote resolution, legacy heuristic with warning emission.
- Dependencies: WP01.
- Assigned: **Sonnet 5**. Rationale: mechanisms verified and enumerated; mapping table is explicit; bounded scope.
- Acceptance: [ ] F11, F12 pass their assertions; [ ] F13 rejects before any content read; [ ] a malformed spine item is skipped with the file completing.

## WP10 Assembler, post-processor, emit and sidecar

- Deliverable: PIPELINE.md §8 to §10: ordering, running-head removal, de-hyphenation, anchor insertion, front matter, filename sanitisation, sidecar write condition and token counting with the zero-egress fallback.
- Dependencies: WP01, WP06, WP07, WP08, WP09.
- Assigned: **Sonnet 5**. Rationale: whole-document statistics and write conditions are fully specified; golden fixtures pin behaviour.
- Acceptance: [ ] F05 running-head and hyphenation assertions pass; [ ] sidecar auto-write triggers exactly on the specified conditions across F01 (absent), F07 (present); [ ] token_count_method reflects the job's egress setting; [ ] METADATA_SCHEMA validation passes for every produced sidecar.

## WP11 Test harness, fixtures and calibration tooling

- Deliverable: fixture generators and degradation scripts for F01 to F18, the baseline.json mechanism, the metric envelope CI gate, the threshold sweep replay tool of TEST_STRATEGY.md §4, the network-capture shim.
- Dependencies: WP01 (validator); consumed by all.
- Assigned: **Opus 5**. Rationale: the harness defines what correct means for every other package and the calibration tool embodies the framework's empirical method; cross-cutting by nature.
- Acceptance: [ ] every fixture generates deterministically from its script; [ ] the gate fails on a seeded regression (a deliberately degraded build) and passes on baseline.

## WP12 Web UI

- Deliverable: upload with per-file progress, per-page status badges from the sidecar-equivalent status stream, result and sidecar download, job flag controls (allow_vision, strict, double_pass, sidecar).
- Dependencies: WP03, WP04.
- Assigned: **Sonnet 5**. Rationale: thin client over defined APIs; no architectural freedom.
- Acceptance: [ ] all four flags round-trip into the JobManifest; [ ] a COMPLETED_WITH_ERRORS job renders per-file reasons; [ ] downloads deliver the emitted artefacts byte-identical.

## Integration gate

After WP10: a full-bundle run of {F01, F07, F09, F11, F13, F15} through the deployed pipeline must produce the exact terminal manifest, outputs and sidecars the fixture assertions define. This gate, not per-package completion, is the definition of an implementable framework having been implemented.

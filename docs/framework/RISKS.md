# RISKS.md

Open risks, cost exposure for the AI OCR path, and decisions deferred to the user with the information needed to make them. Items marked ESCALATED require a user decision before or during build; items marked OPEN are residual risks the design mitigates but cannot eliminate.

## R1. AGPL licensing of PyMuPDF (ESCALATED, blocks public deployment)

PyMuPDF is dual licensed AGPL 3.0 or Artifex commercial (verified from package metadata). EbookLib is likewise AGPL (verified) and has already been designed out of the EPUB path. For a network-served application, AGPL obliges source disclosure of the combined work to users of the service. Decision needed: accept AGPL obligations, purchase the Artifex commercial licence, or direct a swap to the fallback stack (pdfminer.six for text, plus a rasteriser; capabilities and licences of the fallback [unverified] and would need the same verification pass). The PdfReader seam (INTERFACES.md §7) confines the swap to one module either way. Information needed from you: intended distribution model and appetite for source disclosure.

## R2. Data residency and counterparties on the vision path (ESCALATED)

Rasterised page images leave the system on the escalation path only, to the endpoint configured per ARCHITECTURE.md §8. The framework asserts no region and no retention position.

**How many parties see the images depends on that configuration.** Pointed at the Anthropic API directly, there is one counterparty. Pointed at a Messages-API-compatible router — OpenRouter and equivalents — there are two: the router receives the page images and the prompt, and forwards to whichever provider it selects. Router-side retention, logging and provider selection are governed by that operator's terms, not Anthropic's, and the framework has no visibility into them.

Decision needed: whether the default `allow_vision: true` is acceptable for your expected content; which endpoint to configure; and any contractual or regional requirements to apply to *each* party in the resulting path. The zero-egress mode (`allow_vision: false`) exists and is tested (TEST_STRATEGY.md §2), and remains the only configuration under which the framework can state where the content went.

Two operational consequences of routing rather than calling directly:

- `count_tokens` is a first-party Anthropic endpoint. A router is unlikely to expose it, so `token_count` falls back to the local `bytes/4` method. PIPELINE.md §10 already specifies that degradation and records it in `token_count_method`, so this needs no change — but R4's cost method loses its measurement basis and would need the router's own accounting instead.
- Routers commonly offer floating model aliases (`…-latest`). TEST_STRATEGY.md §4 requires a re-sweep whenever the vision model version changes, which a floating alias would hide. The sidecar therefore records the model **the response reports**, not the alias that was configured, so a silent alias move surfaces as a changed `model_versions.vision_model` value.

## R3. Residual fabrication risk (OPEN)

The controls in PIPELINE.md §6 detect the dominant fabrication signature (fluent output where deterministic OCR could barely read, with no admitted illegibility) but cannot catch a plausible substitution that happens to agree with noisy OCR tokens. Mitigations in force: never-silent statuses, inline flags, strict mode, optional double-pass. The double-pass control doubles vision cost on escalated pages; whether to default it on is a cost-versus-assurance decision deferred to you once the measured escalation rate (R4 method) is known.

## R4. Cost exposure of the AI OCR path (method, per the no-invented-figures constraint)

Verified basis: an image costs ceil(width/28) × ceil(height/28) visual tokens, and the `count_tokens` endpoint returns billable-equivalent input estimates without charge. Measurement method, to be executed in WP11 and reported before you set defaults:

- Per page: input tokens = visual tokens of the capped render (computable exactly from pixel dimensions) + fixed prompt tokens (count once via count_tokens) ; output tokens measured empirically over the F06/F07 sweep from real responses.
- Per bundle: (escalation rate measured on the calibration sweep and later on real traffic from sidecar data) × pages × per-page cost, doubled where double_pass is on.
- Monetary conversion uses the Anthropic pricing page current at measurement time; no rate is asserted here.

Until measured, the framework caps exposure structurally: escalation only from the OCR stage (never direct-to-vision), image size capping, and the per-job allow_vision switch.

### WP11 execution status: partial, and R4 stays open

`scripts/cost.py` executes the method as far as it goes offline. **One of the three per-page terms is measured; two are not, so the per-page cost is not known and R3's `double_pass` default stays blocked.**

Measured exactly, needing no network:

| | tokens |
|---|---|
| A4 at 300 dpi, uncapped (2479 × 3508 px) | 11,214 |
| after the 2200 px longest-side cap (1555 × 2200 px) | **4,424** |

The cap removes 61% of the input-side visual tokens on every escalated page. That is the single largest lever in the model and it is already in force, which is worth knowing even while the rest is unmeasured.

Not measured, and deliberately not estimated:

- **Prompt tokens.** R4 says "count once via count_tokens", which is a network call. `scripts/cost.py` prints a local `bytes/4` figure (~367) explicitly labelled as an estimate. It is the right order of magnitude and it is not a measurement.
- **Output tokens.** These need real responses over the F06/F07 sweep. No cassette has been recorded and no API key is configured, so there is nothing to count.
- **Escalation rate on real traffic.** The calibration corpus escalates at 65.7%, but it is degraded on purpose and that figure describes the fixtures rather than any bundle a user would send. `calibrate.py record --sidecars` replays real sidecars when there are some.

Filling those in with estimates would produce a per-page cost, and a per-page cost would settle R3's cost-versus-assurance decision — on numbers nobody measured. That is precisely what the no-invented-figures constraint exists to prevent, so the report states the gap instead of closing it.

## R5. Multi-column and complex layout limits (OPEN)

The clustering rule in OUTPUT_CONTRACT.md §10 handles one and two column layouts and full-width interruptions. Three-plus column layouts, marginalia and heavily designed pages will degrade to sort-order output. F02 pins the two-column guarantee; anything beyond is explicitly not guaranteed in this version. Extension is future scope, not an implicit promise.

## R6. Operating limits (ESCALATED, defaults proposed)

Proposed and marked ASSUMPTION in ARCHITECTURE.md §6 and §8: 50 files per bundle, 200 MB per file, 1 GB per bundle, 2000 pages per file, majority-page-failure threshold of 50 per cent, archive-bomb bounds (2 GB declared, 200:1 ratio), worker heartbeat 10 minutes. Information needed: your expected document sizes and concurrency; the defaults are conservative starting points, not derived from your workload.

## R7. Retention (ESCALATED, defaults proposed)

Proposed: /work page images deleted 72 hours after job terminal state; source blobs 30 days after last referencing job; outputs kept until user deletion. Page images are the most sensitive artefact and the 72 hour window exists solely for failure inspection. Information needed: any regulatory retention or deletion obligations attaching to the content you expect to process.

## R8. Reference wordlist (RESOLVED; was OPEN, minor)

Originally filed as a de-hyphenation concern. That was too narrow: the wordlist has a second consumer, `lexicon_hit_rate` in PIPELINE.md §2, which drives routing rule 3. Implementation established that the two consumers need opposite rules and that the original definition of the routing signal could not work.

**What was wrong.** §2 counted a token as a hit if it was in the wordlist *or* occurred ≥ 2 times in the document. A broken ToUnicode map is a bijection from glyph to wrong character, so it preserves token repetition exactly. Measured on the framework documents as an English corpus, with a consistent letter permutation modelling that failure:

| Corpus | no wordlist | held-out wordlist | wordlist-only |
|---|---|---|---|
| Real English | 0.837 | 0.900 | 0.771 |
| Mis-mapped | 0.837 | 0.837 | 0.000 |

The attestation clause dominated, so supplying a wordlist changed nothing and rule 3 had zero true positives while retaining false positives on short documents. It was strictly harmful as specified.

**Resolution.** §2 now uses wordlist membership only. OUTPUT_CONTRACT.md §8 keeps the document-attestation clause, which is correct there: for rejoining a split word, evidence from the document itself is exactly the right test, and precision matters more than recall.

**The asset.** SCOWL 2020.12.07, size level 60, English plus American and British spellings, words plus capitalised forms and proper names; 89,032 entries after normalising to the routing tokeniser's shape. Vendored at `src/pdfepub2md/assets/wordlists/en.txt` and reproducible via `scripts/build_wordlist.py` from the upstream release (md5 `dc991f30f95946f937a1699a24930356`).

Licence, verified from the upstream `Copyright` file: use, copying, modification, distribution and sale are granted without fee, with attribution. Sub-components are public domain (Moby, ENABLE, 12dicts, UK wordlist) or permissive (WordNet, VarCon/Ispell BSD). Only the UK Advanced Cryptics Dictionary imposes a further condition — its notice must be reproduced verbatim — which is why the whole upstream notice ships as `en.COPYRIGHT` rather than being summarised. No component is non-free, so this does not constrain deployment the way R1 does.

**Calibration.** The sweep over size levels 35 to 80 (method per TEST_STRATEGY.md §4) selected size 60 on separation margin: real-text minimum 0.790 against mis-mapped maximum 0.024. Larger levels score better on real text but admit more mis-mapped tokens and cost disproportionate size. The sweep **confirmed the existing 0.40 threshold** rather than revising it: every threshold from 0.30 to 0.70 separates the two classes perfectly on the calibration corpus, so 0.40 sits mid-gap with margin on both sides and is retained.

Residual: coverage is English only. That is now R11.

## R9. EPUB font-obfuscation false rejection (OPEN, minor)

Some DRM-free EPUBs carry encryption.xml solely for font obfuscation. The current rule rejects them (PIPELINE.md §7) because distinguishing entry types risks silently dropping encrypted content resources. Expected impact is a conservative false-rejection of a small class of files; the sidecar-equivalent rejection reason makes occurrences visible so the rule can be revisited with data.

## R10. Heading detection on unconventional typography (OPEN)

Font-size-ratio heading detection (contract §2) fails on documents that signal structure by position or colour alone. Failure mode is flat structure (fewer headings), not wrong text. The structural map in the sidecar makes the symptom observable; F04 pins the conventional case.

## R11. Language scope of routing rule 3 (OPEN)

The reference wordlist resolved in R8 is English. Rule 3 therefore assumes English text, and this version guarantees nothing else — an explicit non-guarantee in the manner of R5, not an oversight.

Failure mode, and it is not graceful. Text in another language scores against an English wordlist exactly as mis-mapped text does: near zero. Every page of a French or German PDF with a perfect text layer routes to `ocr`, and pages that OCR cannot read confidently escalate to the vision path, which is the one place the system spends money (R4). A non-English document is therefore both wrong and expensive, and the two symptoms arrive together.

Rule 3 cannot distinguish "mis-mapped English" from "clean text in a language I do not have a wordlist for" — in both cases it sees tokens it does not recognise. Nothing in the signal set resolves the ambiguity, which is why this is stated rather than engineered around.

Mitigation in force: the condition is recorded as a `lexicon_coverage_low` warning wherever a document scores uniformly low, so occurrences are visible in the sidecar and the rule can be revisited with data — the same pattern R9 uses. Decision D3 forbids silent degradation, and an entire document routed away from its usable text layer is degradation.

Extension paths, none of them adopted here: ship wordlists per language and score against the best match; detect language before routing; or replace the vocabulary signal with a language-independent one such as character-bigram plausibility. Each is a change to PIPELINE.md §2 and needs its own calibration.

## R12. The §5 acceptance bands cannot see missing text (OPEN, escalated)

Found empirically while building F06 and F07 against a real Tesseract, not by inspection.

PIPELINE.md §5 decides a scanned page's fate from two figures: `page_conf`, the mean confidence over recognised words, and `low_frac`, the proportion of those words scoring under 60. **Both describe confidence in the words that were found. Neither is sensitive to the words that were not.**

Tesseract does not report low confidence for text it failed to detect — it reports nothing at all for it, and remains confident about whatever it did recognise. So as a page degrades, the two signals do not decline together with legibility. Measured on the F07 degradation ladder, one page of F01:

| degradation | page_conf | low_frac | words read | verdict |
|---|---|---|---|---|
| none | 96.34 | 0.000 | 142 | accept |
| mild | 95.58 | 0.007 | 143 | accept |
| moderate | 85.59 | 0.117 | 154 | flag |
| **more** | **85.87** | **0.133** | **15** | **flag** |
| heavy | 0.00 | 0.000 | 0 | escalate (was: accepted as an empty page — see R13) |

The fourth row is the problem. Roughly a tenth of the page survives, and the pipeline accepts it as merely doubtful: no escalation, no failure. The emitted Markdown would carry a fragment of the page under a `low_confidence` note, and the sidecar would record a page confidence of 85.87 — an accurate figure about an almost entirely absent transcription.

This is a gap in the signal set, not in the implementation. Nothing in §5 measures recall, and for a scanned page there is no text layer to compare a word count against, so no existing signal can be repurposed.

**Impact.** Silent content loss on marginal scans — the exact failure decision D3 exists to prevent, arriving through §5 rather than through §6. The vision path's `length_ratio` catches the analogous problem *after* escalation; nothing catches it before.

**Candidate directions**, none adopted, each a change to §5 and each needing its own calibration:
- Compare recognised word count against an ink estimate for the page (dark-pixel coverage predicts roughly how much text a page holds).
- Compare against sibling pages of the same document, where a page reading a tenth of its neighbours' word count is suspicious regardless of confidence.
- Treat a sharp drop in word count relative to the document's median as an escalation trigger in its own right.

The condition is pinned by `tests/test_scans.py::test_a_page_can_lose_most_of_its_text_and_still_be_flagged_rather_than_escalated`, which asserts the current behaviour so the gap stays visible and any fix is deliberate.

The WP11 sweep since measured the same page from the other direction: it is the *only* page in the calibration corpus that any candidate threshold vector wrongly accepts, and it does so as soon as `accept_low_frac` is loosened to 0.20. The shipped 0.10 keeps it flagged rather than accepted, which narrows the exposure without closing it — the page is still emitted, still `low_confidence`, and still nine-tenths absent.

## R13. A destroyed scan was indistinguishable from a blank page (RESOLVED)

Found by the WP11 threshold sweep, in the row R12 had already recorded but not interrogated: the heavy degradation that reads **0 words at `page_conf` 0.00** and lands on the `empty` verdict.

PIPELINE.md §3 rule 1 carried the inference in a parenthetical — "blank pages resolve there: OCR of an empty render yields no words and the page emits nothing but its anchor" — and §5 listed the consequence under its error clause: empty render ⇒ anchor only, status `ok`. Both read the *absence of recognised words* as evidence the page was empty. It is not. It is equally the signature of a page so degraded that Tesseract found nothing to read, and the two demand opposite handling: one is correctly silent, the other is total content loss reported as success.

Measured across the calibration set (`scripts/calibrate.py record`):

| page | `chars` | `image_coverage` | OCR words | was | should be |
|---|---|---|---|---|---|
| blank PDF page | 0 | **0.000** | 0 | anchor only, `ok` | anchor only, `ok` |
| F07-heavy (blur 0.5, noise 0.40, skew 1.0, scale 0.70) | 0 | **0.987** | 0 | anchor only, **`ok`** | **escalate** |

Both route to `ocr` by rule 1. Both produce an empty `OcrResult`. Under the previous reading the entire content of a scanned page vanished at status `ok`, with no warning, no `low_confidence` note and nothing in the sidecar to indicate anything had been lost — a worse outcome than R12's, which at least flags the page.

**Why this one is resolved and R12 is not.** R12 is a gap in the *signal set*: no available measurement is sensitive to partially missing text. R13 needed no new signal. `image_coverage` is already computed by §2 for every page, already drives routing rule 4, and is already recorded in every sidecar — and it separates the two cases with the whole interval between 0.000 and 0.987 to spare. The threshold is set at 0.10, an order of magnitude above every blank page measured and an order of magnitude below every scan; §2 already clamps the value to 1, and §4's decorative-image floor uses 1% of page area, so 10% is comfortably clear of a page bearing nothing but a logo.

§3 rule 1 and §5 are corrected accordingly. Pinned by `tests/test_scanned_pipeline.py::test_a_blank_page_emits_only_its_anchor` and `::test_a_page_of_unreadable_ink_escalates_rather_than_passing_as_blank`, which assert the two halves against each other so neither can regress into the other.

**Residual exposure.** A scanned page that is genuinely blank — a white leaf photographed as an image — has high `image_coverage` and no ink, so it now escalates to the vision path and costs money to confirm it is empty. That is the safe direction of the trade (R4's cost against D3's silent-degradation prohibition), it is bounded by the section separator and blank-leaf frequency of real books, and the vision path's own `illegible_marks` signal describes the outcome correctly when it happens. Revisit only if measured escalation volume makes it material.

## R14. Routing rule 2 has no reachable true positive under PyMuPDF (OPEN, minor)

Found while building F10a, which could not be built.

PIPELINE.md §3 rule 2 routes a page to `ocr` when `replacement_ratio ≥ 0.05`, and TEST_STRATEGY.md §1 gives it a fixture: F10a, "text layer with corrupted ToUnicode emitting replacement characters". The premise is that a broken glyph→Unicode map makes an extractor emit U+FFFD. **MuPDF does not do this.** Faced with a map it cannot use, it falls back to the font's own glyph indices and returns consistently mis-decoded text — which is F10b's failure mode, reached by F10a's cause.

Six constructions were tried against PyMuPDF 1.28.2, all through the `PdfReader` seam:

| construction | extracted |
|---|---|
| ToUnicode `bfrange` mapping all codes to U+FFFD | mis-decoded (the range destination increments) |
| ToUnicode `bfchar`, 1-byte codes, base-14 font | correct text (the map is ignored for base-14) |
| ToUnicode `bfchar`, 2-byte codes, embedded Type0 font | mis-decoded |
| as above with a fully-formed `/Type /CMap` stream dict | mis-decoded |
| embedded font program stripped | correct text (falls back to a substitute font) |
| U+FFFD drawn literally | NUL bytes — no bundled font carries the glyph |

`replacement_ratio` is therefore approximately always 0 in this deployment, and rule 2 never fires.

**Why this is minor, and unlike R8.** Rule 3 was actively harmful before R8: it had false positives and no true positives, so it misrouted real documents. Rule 2 is merely inert. Nothing routes wrongly because of it, and — measured, not assumed — the files it was meant to catch are caught anyway: a corrupt ToUnicode map produces mis-decoded text, and mis-decoded text is exactly what rule 3 now detects. Coverage is intact; only the `rule_fired` recorded in the sidecar differs from what §3 anticipates, which matters for diagnosis rather than for correctness.

**Not removed.** Rule 2 is cheap, it is correct as written, and `replacement_ratio` is a genuine signal that other readers do produce — R1 may yet force the reader swap that makes it live. An inert rule that would work if its input appeared is worth keeping; the wrong response to a rule that never fires is to delete the rule when the reader is the thing that changed.

**F10a is unbuildable as specified** and TEST_STRATEGY.md §1 is annotated accordingly rather than left describing a fixture nobody can construct. The finding is pinned by `tests/test_pdf_reader.py::test_a_corrupted_tounicode_map_does_not_produce_replacement_characters`, which builds the broken map for real and asserts what this reader does with it, and by `::test_the_mis_decoded_result_is_still_caught_by_rule_3`, which asserts the coverage claim above rather than merely stating it. A PyMuPDF upgrade that starts emitting U+FFFD fails the first of those, which is the intended trigger to reopen this.

## Decisions deferred to the user, consolidated

1. R1 licence position (before public deployment).
2. R2 vision egress default and account posture (before first real content).
3. R6 limits and R7 retention (before launch; defaults run in the interim).
4. R3 double_pass default (after WP11 reports measured escalation rate and per-page cost).
5. R11 language scope (before processing non-English content; English-only is the current guarantee).
6. R12 the §5 recall gap (before trusting the pipeline on marginal scans; it currently flags rather than escalates pages that have lost most of their text).
7. R14 routing rule 2 (no decision needed while PyMuPDF is the reader — the rule is inert and its cases are caught by rule 3; revisit only if R1 forces a reader swap).

R13 needed no decision and was fixed. R8 and R11 were resolved in M1.5.

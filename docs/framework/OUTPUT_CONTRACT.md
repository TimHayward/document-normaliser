# OUTPUT_CONTRACT.md

The Markdown contract (decision D1). This is the exact target every extraction route must serialise to. The consumer is an AI model: retrieval chunking, long-context loading and token efficiency drive every rule below, and each rule states its justification against that goal.

## 1. Dialect

GitHub Flavoured Markdown subset: ATX headings, pipe tables, GFM footnotes, fenced code blocks, standard emphasis. No raw HTML except the comment anchors in §7 and the flag blocks in §9. Rationale: GFM is the dialect most heavily represented in model training data, so structural signals (headings, tables, footnote syntax) are cheaply and reliably interpreted; exotic constructs waste tokens on syntax models parse less consistently. [unverified] as a training-corpus claim; the fallback position is that GFM is the lowest common denominator across renderers, which alone justifies the choice.

## 2. Heading hierarchy

- Exactly one H1 per document, taken from document metadata title, else the first detected title-sized text, else the source filename stem.
- Detected section headings map to H2 downwards preserving relative depth. Depth is never skipped: a jump from H2 to H4 in the source is emitted as H2 then H3.
- Heading detection for PDFs: a text line whose font size is at least 1.2 times the document's modal body size (ASSUMPTION multiplier, calibrated per TEST_STRATEGY.md), or bold at modal size beginning a block, ranked into levels by descending size. For EPUB, h1 to h6 map directly, demoted so the document H1 remains unique.
- Justification: retrieval chunkers split on headings; a strict, gap-free hierarchy yields self-describing chunks whose ancestry can be reconstructed from levels alone.

## 3. Tables

- Primary form: GFM pipe table, header row required. If the source table has no header row, a header of `Col 1 … Col n` is synthesised.
- Cell content is flattened to a single line; internal newlines become `; `.
- Fallback when a table will not render as GFM (any of: merged cells spanning rows, nested tables, more than 12 columns (ASSUMPTION), cells containing block content): linearised record form, one bullet per row, `Header: value` pairs separated by `; `, preceded by a line `Table (linearised): {caption or n rows × m cols}`.
- Justification: pipe tables are token-dense and models align columns well at modest widths; beyond that width or with merged structure, alignment collapses and the linearised form preserves the header-to-value binding that question answering actually needs, at similar token cost.

## 4. Footnotes and endnotes

GFM footnote syntax: inline `[^12]`, definitions gathered at the end of the section in which the last reference occurs. Endnotes are pulled forward to the same form; the note text travels near its reference. Justification: chunkers that split long documents keep note and reference together, which raw endnote placement defeats.

## 5. Images and figures

- Images are not embedded and image files are not emitted. Each figure becomes a single line: `[Figure{ n}: {caption}]` using the source caption; absent a caption, `[Figure: no caption]`.
- On the vision route, the model is instructed to include a one-sentence description in place of the caption when none exists.
- Decorative images (EPUB images under 24 px in either declared dimension, or PDF image blocks under 1 per cent of page area, ASSUMPTION thresholds) are dropped silently.
- Justification: the output is for text-model consumption; a marker preserves the fact and position of a figure for citation at a cost of a few tokens, whereas base64 or file references are dead weight.

## 6. Equations

- Where a LaTeX source is recoverable (EPUB MathML mapped where a deterministic mapping exists, otherwise vision route transcription), inline maths as `$…$` and display maths as `$$…$$`.
- Where not recoverable, the extracted glyph text is kept verbatim wrapped as `` `…` `` with a trailing marker `[equation]`.
- Justification: LaTeX is the densest widely trained equation encoding; the verbatim fallback avoids fabricating structure the extractor cannot see. MathML-to-LaTeX coverage is partial [unverified]; fallback is the verbatim form.

## 7. Anchors for citation

Every page boundary (PDF) or spine-item boundary (EPUB) emits an HTML comment on its own line:

```
<!-- p.14 -->
<!-- item: ch03.xhtml -->
```

Justification: comments are invisible in rendering, cost roughly 5 tokens, survive chunking as plain text, and give the model a stable citation handle back to the source. Section anchors are not additionally emitted because headings already serve that role.

## 8. Running heads, footers and de-hyphenation

- A line is removed as a running head or footer when a normalised form (digits collapsed to `#`, whitespace collapsed) appears in the same page-relative position (top or bottom text block) on at least 40 per cent of pages, minimum 3 occurrences (ASSUMPTION thresholds).
- Bare page numbers matching `^\s*[\divxlc]+\s*$` in top or bottom blocks are removed; the anchor of §7 replaces their function.
- De-hyphenation: a line ending `-` is joined to the next line when the joined word appears elsewhere in the document unhyphenated, or appears in a reference wordlist; otherwise the hyphen is kept. The wordlist is a build-time asset; its source is an open item (RISKS.md R8).
- Justification: repeated furniture is pure token waste and pollutes retrieval; conservative de-hyphenation repairs tokenisation without inventing words.

## 9. Extraction status flags in output

- A page extracted with status `low_confidence` or `suspect` is preceded by a flag comment: `<!-- extraction: ocr|vision; status: low_confidence|suspect -->`.
- Regions the vision model marks illegible appear inline as `⟦illegible⟧`.
- A FAILED page emits exactly: `<!-- p.N: extraction failed ({reason}) -->` and nothing else for that page.
- Justification: a consuming model must be able to weight or disregard unreliable spans; silent inclusion of doubtful text is the failure mode D3 exists to prevent.

## 10. Reading order for multi-column layouts

Text blocks are ordered by column assignment then vertical position. Column assignment: cluster block x-midpoints; two clusters whose gap exceeds 15 per cent of page width (ASSUMPTION) define a two-column page; blocks spanning more than 70 per cent of width (headings, full-width figures) are emitted at their vertical position across columns. The PyMuPDF `sort=True` ordering (verified available) is the baseline; the clustering pass overrides it only when the column test fires. Justification: interleaved column text is the single most damaging extraction defect for model consumption because it corrupts sentences, not merely structure.

## 11. Front matter

YAML front matter, minimal by design:

```yaml
---
title: "…"
source: "original-filename.pdf"
sha256: "…"
pages: 214            # PDF only
generator: "pdfepub2md {version}"
---
```

Everything else lives in the sidecar. Justification: front matter is loaded into context with the document, so it carries only what a model needs to identify the text; provenance detail would be repeated token cost on every load.

## 12. Whitespace and encoding

UTF-8, LF line endings, single blank line between blocks, no trailing spaces, no hard wrapping (one paragraph per line). Justification: hard wraps insert linebreak tokens mid-sentence and defeat paragraph-level chunking.

## 13. Worked examples

### 13.1 Body-text page (born digital)

Before (extracted lines, simplified):

```
14                     THE MEASUREMENT PROBLEM
The apparatus records a definite outcome even though the
formalism assigns amplitudes to every branch. This ten-
sion has driven a century of interpretation.
```

After:

```
<!-- p.14 -->
The apparatus records a definite outcome even though the formalism assigns amplitudes to every branch. This tension has driven a century of interpretation.
```

Running head and folio removed (§8), hyphenation repaired (`ten-sion` → `tension`, joined form present elsewhere in document), paragraph unwrapped to one line (§12), anchor inserted (§7).

### 13.2 Table

Before (a 3 by 3 grid with header row: Region, Q1, Q2; rows for North and South):

After:

```
| Region | Q1 | Q2 |
| --- | --- | --- |
| North | 4,120 | 4,388 |
| South | 3,077 | 3,290 |
```

The same table with a merged cell spanning both data rows in column Q2 fails the GFM test and is emitted as:

```
Table (linearised): 2 rows × 3 cols
- Region: North; Q1: 4,120; Q2: 4,388 (merged across North and South)
- Region: South; Q1: 3,077; Q2: 4,388 (merged across North and South)
```

### 13.3 Multi-column page

Before (physical line order interleaves columns):

```
Column detection begins        The second column continues
with block clustering.         the argument independently.
```

After (column-major order per §10):

```
<!-- p.7 -->
Column detection begins with block clustering.

The second column continues the argument independently.
```

### 13.4 Scanned page (OCR route, degraded)

Before (Tesseract output, page confidence below acceptance, vision escalation ran, one region unresolvable):

After:

```
<!-- p.31 -->
<!-- extraction: vision; status: low_confidence -->
The ledger entry for March records a payment of ⟦illegible⟧ shillings against the account of J. Hartley.
```

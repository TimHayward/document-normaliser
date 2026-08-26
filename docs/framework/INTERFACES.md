# INTERFACES.md

Machine-readable contracts between components. All schemas are JSON Schema draft 2020-12. Every cross-component payload MUST validate against its schema at the producer and the consumer; validation failure is a `deterministic` error attributed to the producer. These schemas, not prose elsewhere in the set, are the interoperation contract between independently implemented modules.

Shared definitions used below:

```json
{
  "$defs": {
    "Sha256":   { "type": "string", "pattern": "^[0-9a-f]{64}$" },
    "Uuid":     { "type": "string", "format": "uuid" },
    "Rfc3339":  { "type": "string", "format": "date-time" },
    "JobState":  { "enum": ["CREATED","VALIDATING","RUNNING","COMPLETED","COMPLETED_WITH_ERRORS","FAILED","CANCELLED"] },
    "FileState": { "enum": ["QUEUED","PROCESSING","SUCCEEDED","FAILED","REJECTED"] },
    "PageStatus":{ "enum": ["ok","low_confidence","suspect","failed"] },
    "Route":     { "enum": ["text_layer","ocr","vision"] },
    "ReasonCode":{ "enum": ["limit_exceeded","type_sniff_failed","drm_protected","encrypted_no_password","pdf_parse_error","epub_parse_error","text_extract_error","vision_failed","vision_refused","vision_disabled","assemble_error","worker_lost","archive_bomb"] }
  }
}
```

## 1. JobManifest

Producer: Upload API. Consumers: orchestrator, UI, sidecar writer.

```json
{
  "$id": "JobManifest",
  "type": "object",
  "required": ["job_id","created_at","state","flags","files"],
  "additionalProperties": false,
  "properties": {
    "job_id":     { "$ref": "#/$defs/Uuid" },
    "created_at": { "$ref": "#/$defs/Rfc3339" },
    "state":      { "$ref": "#/$defs/JobState" },
    "flags": {
      "type": "object",
      "required": ["allow_vision","strict","double_pass","sidecar"],
      "additionalProperties": false,
      "properties": {
        "allow_vision": { "type": "boolean", "default": true },
        "strict":       { "type": "boolean", "default": false },
        "double_pass":  { "type": "boolean", "default": false },
        "sidecar":      { "enum": ["always","auto"], "default": "auto" }
      }
    },
    "files": { "type": "array", "minItems": 1, "maxItems": 50, "items": { "$ref": "FileRecord" } }
  }
}
```

## 2. FileRecord

```json
{
  "$id": "FileRecord",
  "type": "object",
  "required": ["file_sha256","original_filename","size_bytes","format","state"],
  "additionalProperties": false,
  "properties": {
    "file_sha256":       { "$ref": "#/$defs/Sha256" },
    "original_filename": { "type": "string", "minLength": 1, "maxLength": 512 },
    "size_bytes":        { "type": "integer", "minimum": 1 },
    "format":            { "enum": ["pdf","epub","unknown"] },
    "state":             { "$ref": "#/$defs/FileState" },
    "reason":            { "$ref": "#/$defs/ReasonCode" },
    "password_supplied": { "type": "boolean", "default": false },
    "output_filename":   { "type": "string" },
    "started_at":        { "$ref": "#/$defs/Rfc3339" },
    "completed_at":      { "$ref": "#/$defs/Rfc3339" }
  }
}
```

## 3. PageSignals and RouteDecision

Producer: PdfInventory / PageRoute. Consumers: extractors, sidecar writer.

```json
{
  "$id": "PageSignals",
  "type": "object",
  "required": ["chars","replacement_ratio","lexicon_hit_rate","image_coverage"],
  "additionalProperties": false,
  "properties": {
    "chars":             { "type": "integer", "minimum": 0 },
    "replacement_ratio": { "type": "number", "minimum": 0, "maximum": 1 },
    "lexicon_hit_rate":  { "type": "number", "minimum": 0, "maximum": 1 },
    "image_coverage":    { "type": "number", "minimum": 0, "maximum": 1 }
  }
}
```

```json
{
  "$id": "RouteDecision",
  "type": "object",
  "required": ["page","route","signals","rule_fired"],
  "additionalProperties": false,
  "properties": {
    "page":       { "type": "integer", "minimum": 1 },
    "route":      { "enum": ["text_layer","ocr"] },
    "signals":    { "$ref": "PageSignals" },
    "rule_fired": { "type": "integer", "minimum": 1, "maximum": 5 }
  }
}
```

## 4. ExtractionResult

Producer: TextExtract, OcrExtract, VisionExtract, EpubConvert. Consumer: Assemble, SidecarWrite. One per page (PDF) or spine item (EPUB).

```json
{
  "$id": "ExtractionResult",
  "type": "object",
  "required": ["unit","route","status","markdown_fragment"],
  "additionalProperties": false,
  "properties": {
    "unit": {
      "oneOf": [
        { "type": "object", "required": ["page"], "properties": { "page": { "type": "integer", "minimum": 1 } }, "additionalProperties": false },
        { "type": "object", "required": ["item_id","href"], "properties": { "item_id": {"type":"string"}, "href": {"type":"string"} }, "additionalProperties": false }
      ]
    },
    "route":             { "$ref": "#/$defs/Route" },
    "status":            { "$ref": "#/$defs/PageStatus" },
    "markdown_fragment": { "type": "string" },
    "ocr_confidence":    { "type": "number", "minimum": 0, "maximum": 100 },
    "ocr_low_frac":      { "type": "number", "minimum": 0, "maximum": 1 },
    "fabrication": {
      "type": "object",
      "required": ["ocr_vision_agreement","length_ratio","illegible_marks"],
      "additionalProperties": false,
      "properties": {
        "ocr_vision_agreement": { "type": "number", "minimum": 0, "maximum": 1 },
        "length_ratio":         { "type": ["number","null"], "minimum": 0 },
        "illegible_marks":      { "type": "integer", "minimum": 0 }
      }
    },
    "failure_reason":  { "$ref": "#/$defs/ReasonCode" },
    "heading_events":  { "type": "array", "items": { "type": "object", "required": ["level","text"], "additionalProperties": false, "properties": { "level": {"type":"integer","minimum":1,"maximum":6}, "text": {"type":"string"} } } }
  },
  "allOf": [
    { "if": { "properties": { "route": { "const": "vision" } }, "required": ["route"] }, "then": { "required": ["fabrication","ocr_confidence"] } },
    { "if": { "properties": { "status": { "const": "failed" } }, "required": ["status"] }, "then": { "required": ["failure_reason"] } }
  ]
}
```

`markdown_fragment` MUST already conform to OUTPUT_CONTRACT.md rules for its content (headings as events plus rendered text, tables, figure markers, illegible markers). The fragment excludes the unit anchor; Assemble inserts anchors so anchor formatting has a single owner.

## 5. AssembledDocument

Producer: Assemble. Consumers: Emit, SidecarWrite.

```json
{
  "$id": "AssembledDocument",
  "type": "object",
  "required": ["markdown","structural_map","front_matter"],
  "additionalProperties": false,
  "properties": {
    "markdown": { "type": "string" },
    "front_matter": {
      "type": "object",
      "required": ["title","source","sha256","generator"],
      "additionalProperties": false,
      "properties": {
        "title":    { "type": "string" },
        "source":   { "type": "string" },
        "sha256":   { "$ref": "#/$defs/Sha256" },
        "pages":    { "type": "integer", "minimum": 0 },
        "generator":{ "type": "string" }
      }
    },
    "structural_map": {
      "type": "array",
      "items": { "type": "object", "required": ["level","text","anchor"], "additionalProperties": false,
        "properties": { "level": {"type":"integer","minimum":1,"maximum":6}, "text": {"type":"string"}, "anchor": {"type":"string"} } }
    }
  }
}
```

## 6. SidecarMetadata

The authoritative machine form of METADATA_SCHEMA.md. Field set and constraints exactly as that document's tables; the JSON Schema is mechanical transcription of those tables and both models MUST generate it from METADATA_SCHEMA.md §1 verbatim (single source of truth for field semantics, single schema id `SidecarMetadata`, `additionalProperties: false` at every level, conditional requirements: `pages` required iff format pdf, `items` required iff format epub, `fabrication` required iff route vision, `failure_reason` required iff status failed, `model_versions` required iff any page route is vision).

## 7. PdfReader (internal seam for the licence escalation)

The only interface PyMuPDF may be called through, so RISKS.md R1 can be resolved by swapping one module:

```json
{
  "$id": "PdfReader.methods",
  "description": "Language-level interface; signatures given as typed pseudocode.",
  "methods": {
    "open(path, password?) -> DocumentHandle | raises Encrypted | raises ParseError": {},
    "page_count(doc) -> int": {},
    "page_signals(doc, page_no) -> PageSignals": {},
    "page_blocks(doc, page_no) -> ordered blocks: {type: text|image, bbox: [x0,y0,x1,y1], lines?: [{spans: [{text, size, flags}]}]}": {},
    "render_png(doc, page_no, dpi) -> bytes": {}
  }
}
```

## 8. Orchestrator task contract

Queue message (producer: orchestrator; consumer: file worker), at-least-once delivery assumed:

```json
{
  "$id": "FileTask",
  "type": "object",
  "required": ["job_id","file_sha256","attempt"],
  "additionalProperties": false,
  "properties": {
    "job_id":      { "$ref": "#/$defs/Uuid" },
    "file_sha256": { "$ref": "#/$defs/Sha256" },
    "attempt":     { "type": "integer", "minimum": 1, "maximum": 2 }
  }
}
```

Worker → orchestrator transition report: `POST /internal/files/{sha}/state` with body `{ "job_id": Uuid, "state": FileState, "reason": ReasonCode? }`. The orchestrator is the sole writer of manifest state (ARCHITECTURE.md §9).

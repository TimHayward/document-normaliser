# document-normaliser

Converts PDF and EPUB files into Markdown optimised for AI model consumption.

The specification is in [docs/framework/](docs/framework/) and is authoritative. Start
with `ARCHITECTURE.md` for the decision register, `PIPELINE.md` for the stages and
`OUTPUT_CONTRACT.md` for the Markdown target.

## Running it

You need [uv](https://docs.astral.sh/uv/), which fetches the Python 3.12 that
`.python-version` pins. Scanned pages additionally need Tesseract 5.3+; it is found
automatically in the standard Windows and Unix install locations, and `TESSERACT_CMD`
overrides that. Without it, born-digital files convert normally and scanned ones are
refused with a message saying why, rather than silently producing nothing.

```bash
uv sync
uv run pdfepub2md serve      # then open http://127.0.0.1:8000
```

`serve` runs the API, the web UI and the file workers in one process. `--data-dir/-d` sets
the storage root (default `data/`), and `--host`, `--port` and `--workers` do what they look
like.

To convert a single file without the server:

```bash
uv run pdfepub2md convert mydoc.pdf -d data
```

Output lands in `data/out/<sha256>/`: the Markdown, plus a `.metadata.json` sidecar **only
when some page was not clean**. A missing sidecar is itself the signal that nothing needed
saying about the conversion.

### Job flags

The same four options exist on the CLI and in the UI, because both build the same job
manifest.

- `--no-vision` — never call a model. Escalating pages fail visibly instead, and the run
  makes no network connection at all.
- `--strict` — drop pages suspected of fabrication rather than flagging them inline.
- `--double-pass` — transcribe escalated pages twice and compare. Doubles the cost of those
  pages.
- `--sidecar always` — write the metadata sidecar even for a clean conversion.

`uv run pdfepub2md convert --help` lists the rest, including `--password` for encrypted PDFs
and `--wordlist`/`--no-wordlist` for the routing lexicon.

### The vision path

Pages that OCR cannot read escalate to a vision model. That path is an optional dependency:

```bash
uv sync --extra vision
```

The endpoint comes entirely from the environment, so pointing it at OpenRouter or any other
Messages-API-compatible router needs no code change:

```bash
export ANTHROPIC_BASE_URL="https://openrouter.ai/api/v1"
export ANTHROPIC_AUTH_TOKEN="sk-or-..."
export ANTHROPIC_API_KEY=""        # explicitly empty, or the SDK prefers it
uv run pdfepub2md convert mydoc.pdf --vision-model "~anthropic/claude-opus-latest"
```

Two things worth knowing. The client is built on first use, not at startup, so `serve` runs
fine without the extra installed and only fails if a page actually escalates. And
`--no-vision` is a guarantee rather than a preference — the test suite asserts at socket
level that no connection is opened.

## Development

```bash
uv sync
uv run pytest                  # ~16 min; includes real-OCR and integration tests
uv run pytest -m "not slow"    # ~30s, for the edit loop
uv run ruff check .
```

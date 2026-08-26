# document-normaliser

Converts PDF and EPUB files into Markdown optimised for AI model consumption.

The specification is in [docs/framework/](docs/framework/) and is authoritative. Start
with `ARCHITECTURE.md` for the decision register, `PIPELINE.md` for the stages and
`OUTPUT_CONTRACT.md` for the Markdown target.

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
```

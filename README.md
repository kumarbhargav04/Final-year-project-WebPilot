# Final-year-project-WebPilot

## WebPilot AI

Intelligent Browser Automation Agent for Automated Web Research, Information Extraction, and Task Execution.

## Core Capabilities

- **Multimodal Browser Perception**: Combines live DOM tree analysis, Playwright AI-mode Accessibility Tree (`aria_snapshot`) inspection, and Set-of-Mark (SoM) annotated visual screenshot grounding.
- **Iterative Observe → Decide → Act → Verify Loop**: Dynamically interprets natural-language instructions, builds task-specific execution plans, handles cookie consent banners, navigates pagination, recovers from selector errors via ARIA/CSS/coordinate fallbacks, and pauses on CAPTCHA/human verification or form-submission approval.
- **Synchronized Output Architecture**: Single validated `TaskDocument` JSON model powers the default human-readable workspace, the optional Developer JSON tree modal, SQLite persistence, and **CSV / Excel (.xlsx) / JSON** exports.
- **Deduplication & Evidence Provenance**: Removes duplicate records across pages, flags missing/inferred fields, and preserves source URLs, page titles, timestamps, and verbatim evidence snippets.

## Running Locally

```powershell
python main.py
```

Then open `http://127.0.0.1:8000` in your browser.

Configure optional Gemini, OpenAI, Anthropic, or Ollama/OpenAI-compatible credentials in `.env` or via the **LLM Settings** button in the top bar. When no API key is configured, WebPilot AI runs in `local` DOM + Accessibility Tree + visual layout mode without fabricating data.

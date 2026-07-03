# Infoflow

An AI-powered OSINT pipeline for discovering and analyzing business relationships around a target entity. Given a seed background file describing a company or individual, Infoflow generates search queries, collects search-engine results, downloads source documents, extracts entity mentions, canonicalizes findings, and integrates everything into a narrative intelligence report, which can be fed again into the workflow from step one to obtain further, more detailed info.

The architecture is inspired by [Karpathy's LLM Wiki publication](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f), which describes a pattern where an LLM maintains a persistent, structured knowledge base rather than re-deriving answers from raw documents on each query. Every new source adds to and refines the wiki, so knowledge compounds. Infoflow adopts this pattern and extends it in one direction: automated, target-oriented OSINT, the product of which can be re-fed to the workflow and further refined.

---

## Table of Contents

- [Overview](#overview)
- [Pipeline Stages](#pipeline-stages)
- [Quick Start](#quick-start)
- [Installation](#installation)
- [Configuration](#configuration)
- [Usage](#usage)
- [Data Files](#data-files)
- [Worked example (EuroChem)](#worked-example-eurochem)
- [Data & Privacy](#data--privacy)
- [Project Structure](#project-structure)

---

## Overview

Infoflow runs a 7-stage pipeline:

```
Seed background → Search queries → SERP collection → Document download
    → Entity extraction → Flattening → Relationship summary → Background update
```

### Search profile and generated files

The target, the search objective, and the per-stage extraction and
classification rules live in a single **search profile** YAML (for example
`prompts/search_profile_trading_partners.yml`). Before running the pipeline,
render the profile into the prompts and config:

```bash
PYTHONPATH=src python -m infoflow_pipeline.render_query_prompt \
    --profile prompts/search_profile_trading_partners.yml
```

This writes the rendered prompts and the runtime config:

- `prompts/01_search_queries_generation_prompt.rendered.txt`
- `prompts/04_file_level_extractions_prompt.rendered.txt`
- `prompts/06_relationship_findings_prompt.rendered.txt`
- `prompts/07_updated_background_report_prompt.rendered.txt`
- `workflow.config.json` — generated from `workflow.config_template.json`, with
  `target_profile.target_name` / `aliases` filled from the profile's `target_data`

The rendered prompts and `workflow.config.json` are generated artifacts and are
git-ignored. The tracked sources are the `*_prompt.txt` templates,
`workflow.config_template.json`, and the search profile.

### Human review

Each stage reads inputs produced by the previous stage and writes its own outputs to disk. 

All stages can be run automatically in sequence (consuming the product of the previous stage without human review) or can be individually started (with human review of the output/input files at the end of a particular stage); the runner can resume from any point. 

All human reviewable CSV files are delimited by ";" only to avoid interference by commas in the evidence snippet text.


**External services required:**

| Service | Purpose |
|---|---|
| OpenAI API (or DeepSeek) | Query generation, entity extraction, summarization, report update |
| DataForSEO API (or SerpAPI) | Search engine results (SERP) collection |
| Cloudflare Browser Rendering API | JavaScript-heavy page fetching (optional) |

---

## Pipeline Stages

### Stage 1 — `generate-query-list`

Reads the seed background file and calls an LLM to produce 100 targeted search
queries. The model returns a plain list of query strings; the stage writes each
to the `keyword` column and fills `language_code`, `location_code`, and `depth`
from config (`search.languages_scope` / `geography_scope` / `default_depth`).

- **Input:** `sample_data/00_seed_background.txt`
- **Output:** `01_search_queries.csv` (columns: `keyword`, `language_code`, `location_code`, `depth`)
- **Model:** configured under `models.query_generation` (default: `gpt-5`)

NOTE: the initial '00_seed_background.txt' file can be one of the following:
- an available OSINT narrative on the target
- a minimal seed info file, stating expressly target name and the aliases only
- the final output of Stage 7 run, in line with Karpathy's pattern of self-compounding knowledge file.

---

### Stage 2 — `collect-search-results`

Submits each query to the DataForSEO organic SERP API and collects unique result URLs.

- **Input:** `01_search_queries.csv`
- **Output:** `02_discovered_urls.csv`, `02_query_url_provenance.csv`
- **API:** DataForSEO (`dataforseo_login` / `dataforseo_password`)

---

### Stage 3 — `download-documents`

Downloads each URL. Tries plain HTTP, then Trafilatura extraction, then Cloudflare Browser Rendering. Applies per-domain rate limiting and retry logic.

- **Input:** `02_discovered_urls.csv`
- **Output:** `03_source_documents/<id>.txt`, download metadata columns written back to `02_discovered_urls.csv`

---

### Stage 4 - `extract-file-findings`

Sends each downloaded document to an LLM for entity extraction. Finds business relationships and transaction signals. Writes a checkpoint file after each processed document.

- **Input:** `03_source_documents/`, `02_discovered_urls.csv`
- **Output:** `04_file_level_extractions.json`, `04_file_level_extractions.checkpoint.json`
- **Model:** configured under `models.file_analysis` (default: `gpt-5-mini`)
- **Presort categories:** `EXCLUDED`, `RELEVANT`, `UNCLEAR` (excluded/priority file rules come from the search profile)

---

### Stage 5 - `flatten-findings`

Flattens the nested extraction JSON into two CSVs. Applies post-processing by re-checking `NOT_IN_TEXT` items against configured target terms in source text and promoting matching rows into the relevant output.

- **Input:** `04_file_level_extractions.json`, source text files from `paths.download_lookup_dirs`
- **Output:** `05_relevant_entity_rows.csv`, `05_nonrelevant_or_unclassified_rows.csv`

---

### Stage 6 - `summarize-relationships`

Reviews each relevant entity row with full source-text context. Classifies each relationship, assigns a canonical entity name, and deduplicates across sources.

- **Input:** `05_relevant_entity_rows.csv`, `04_file_level_extractions.json`, source text files from `paths.download_lookup_dirs`
- **Output:** `06_relationship_findings.json`, `06_relationship_run_report.json`, `06_canonical_name_review.csv`
- **Model:** configured under `models.relationship_summary` (default: `gpt-5`)
- **Classifications:** `same_as_target_company`, `direct_connection`, `probable_connection`, `context_reference`, `geographic_jurisdiction_only`, `unclear`

---

### Stage 7 - `update-background-report` *(optional)*

Integrates the canonicalized findings into the seed background narrative. Preserves all existing content. Emits a structured change log and an HTML diff. Disable with `workflow.enable_background_update: false`.

- **Input:** `06_relationship_findings.json`, `sample_data/00_seed_background.txt`
- **Output:** `07_updated_background_report.txt`, `07_background_change_log.csv`, `07_background_diff.html`, `07_background_update_artifacts/`
- **Model:** configured under `models.background_update` (default: `gpt-5`)

---

## Quick Start

```bash
# 1. Clone and install
git clone <repo-url>
cd infoflow
pip install -r requirements.txt

# 2. Set credentials
export OPENAI_API_KEY=sk-...
export SEO_USER=your_dataforseo_login
export SEO_PASS=your_dataforseo_password

# 3. Describe your target
#    Edit the search profile (prompts/search_profile_trading_partners.yml):
#    set target_data.target_name / target_aliases and the search_objective.
#    Also describe the target in sample_data/00_seed_background.txt.

# 4. Render the prompts and generate workflow.config.json
PYTHONPATH=src python -m infoflow_pipeline.render_query_prompt \
    --profile prompts/search_profile_trading_partners.yml

# 5. Run the full pipeline
python main.py
```

NOTE: the target name and aliases are set once, in the search profile. The renderer copies them into the generated `workflow.config.json` (used for regex/alias matching in stages 4–6). Describe the target in the seed background file as well, so the query-generation LLM has context.

---

## Installation

**Requirements:** Python 3.11+

```bash
pip install -r requirements.txt
```

If you need Playwright for JavaScript-rendered pages:

```bash
playwright install chromium
```

**Dependencies:**

| Package | Purpose |
|---|---|
| `requests>=2.32` | HTTP document fetching |
| `beautifulsoup4>=4.12` | HTML parsing |
| `trafilatura>=2.0` | Web content extraction |
| `markdownify>=1.2` | HTML-to-text conversion |
| `pandas>=2.3` | CSV/dataframe processing |
| `openai>=2.9` | LLM API client |
| `PyYAML>=6.0` | Search profile and YAML config parsing |
| `pdfminer.six>=20250506` | PDF text extraction |
| `playwright>=1.55` | Browser automation |
| `playwright-stealth>=1.0` | Anti-bot evasion for Playwright |

---

## Configuration

Operational settings live in `workflow.config_template.json`; the runtime
`workflow.config.json` is generated from it by the renderer (see
[Search profile and generated files](#search-profile-and-generated-files)).
Edit the **template** for provider, model, path, and search settings, and the
**search profile** for target identity. Every path can be absolute or relative
to the config file.

### `target_profile`

The renderer fills this from the search profile's `target_data`, so the
generated `workflow.config.json` contains:

```json
"target_profile": {
  "target_name": "Acme Corp",
  "aliases": ["Acme", "АКМЕ"]
}
```

The template can also reference an external YAML/JSON file directly instead of
relying on the renderer:

```json
"target_profile": "targets/acme.yaml"
```

---

### `providers` — credentials

Credentials can be inline strings or references to environment variables:

```json
"providers": {
  "openai_api_key":        { "env": "OPENAI_API_KEY" },
  "openai_base_url":       "https://api.openai.com/v1",
  "deepseek_api_key":      { "env": "DEEP_API_KEY" },
  "deepseek_base_url":     "https://api.deepseek.com",
  "dataforseo_login":      { "env": "SEO_USER" },
  "dataforseo_password":   { "env": "SEO_PASS" },
  "serpapi_api_key":       { "env": "SERPAPI_KEY" },
  "cloudflare_api_token":  { "env": "FLARE_API_KEY" },
  "cloudflare_account_id": { "env": "FLARE_CLIENT_ID" }
}
```

---

### `provider` — LLM provider selection

Top-level key choosing which LLM backend all stages use. One of `openai` (default)
or `deepseek`. Override per run on the CLI with `--provider`.

```json
"provider": "openai"
```

- `openai` — OpenAI Responses API, using the per-stage models in `models`.
- `deepseek` — DeepSeek Chat Completions API, using the per-stage models in
  `deepseek_models`. The DeepSeek tiers mirror the OpenAI ones: `pro` wherever
  OpenAI uses `gpt-5`, `flash` wherever it uses `gpt-5-mini` (file analysis).

---

### `models` / `deepseek_models` — LLM selection per stage

The active map is chosen by `provider`. Both share the same four stage keys.

```json
"models": {
  "query_generation":    "gpt-5",
  "file_analysis":       "gpt-5-mini",
  "relationship_summary": "gpt-5",
  "background_update":   "gpt-5"
},
"deepseek_models": {
  "query_generation":    "deepseek-v4-pro",
  "file_analysis":       "deepseek-v4-flash",
  "relationship_summary": "deepseek-v4-pro",
  "background_update":   "deepseek-v4-pro"
}
```

---

### `search` — SERP provider options

DataForSEO is the default and recommended SERP backend. SerpAPI is supported
as an alternative — switch with `search.provider` in the config or
`--serp-provider serpapi` on the CLI (`python main.py auto --serp-provider serpapi`).
It requires a `serpapi_api_key` credential (env `SERPAPI_KEY` by default).

| Key | Default | Description |
|---|---|---|
| `provider` | `dataforseo` | SERP backend: `dataforseo` or `serpapi` |
| `api_base_url` | `https://api.dataforseo.com` | DataForSEO base URL |
| `api_path` | `/v3/serp/google/organic/live/regular` | DataForSEO SERP endpoint |
| `api_retries` | `3` | Retry count on API error |
| `default_depth` | `50` | Results per query (the `depth` column) |
| `geography_scope` | `2826` | DataForSEO `location_code` applied to every query (default: United Kingdom) |
| `languages_scope` | `en` | DataForSEO `language_code` applied to every query |
| `serpapi_location` | `Germany` | SerpAPI location string (used only when `provider: serpapi`) |
| `serpapi_gl` | `de` | SerpAPI `gl` (country) parameter |
| `serpapi_hl` | `en` | SerpAPI `hl` (language) parameter |

NOTE: `geography_scope` and `languages_scope` set the location and language codes written into every query row by stage 1 and validated by stage 2. Change them here to retarget the search; both stages read these values from config.

---

### `fetch` — document download behavior

| Key | Default | Description |
|---|---|---|
| `req_timeout` | `[10.0, 50.0]` | `[connect_timeout, read_timeout]` in seconds |
| `req_retries` | `2` | HTTP retry count |
| `trafi_retries` | `1` | Trafilatura retry count |
| `backoff` | `0.8` | Exponential backoff multiplier |
| `cf_retries` | `4` | Cloudflare browser rendering retries |
| `cf_backoff_base` | `2.0` | Cloudflare backoff base seconds |
| `cf_backoff_cap` | `20.0` | Cloudflare max backoff seconds |
| `cloudflare_api_base_url` | `https://api.cloudflare.com/client/v4` | Cloudflare API |
| `cloudflare_nav_timeout_ms` | `60000` | Navigation timeout |
| `cloudflare_action_timeout_ms` | `120000` | Action timeout |
| `cloudflare_extra_wait_ms` | `4000` | Extra wait after page load |
| `denylist_domains` | `[]` | Domains to skip entirely |
| `per_domain_min_interval_sec` | `1.0` | Minimum seconds between requests to the same domain |
| `jitter_range_sec` | `[0.05, 0.25]` | Random jitter added to each request |

---

### `analysis` — LLM processing parameters

| Key | Default | Description |
|---|---|---|
| `query_generation_max_attempts` | `2` | Retries for query generation |
| `max_full_file_bytes` | `71680` | Max bytes per file sent to LLM (~70 KB) |
| `chunk_radius` | `5000` | Context window radius for chunked analysis |
| `summary_max_attempts` | `2` | Retries for relationship summarization |
| `background_update_max_attempts` | `2` | Retries for background update |
| `background_block_size` | `10` | Findings per background-update block |

---

### `workflow` — pipeline switches

| Key | Default | Description |
|---|---|---|
| `enable_background_update` | `true` | Set `false` to skip stage 7 |

---

### `paths` — output file locations

All paths can be overridden. Defaults:

| Key | Default |
|---|---|
| `query_seed_file` | `sample_data/00_seed_background.txt` |
| `master_query_csv` | `01_search_queries.csv` |
| `master_url_csv` | `02_discovered_urls.csv` |
| `query_url_map_csv` | `02_query_url_provenance.csv` |
| `downloads_dir` | `03_source_documents` |
| `download_lookup_dirs` | `[03_source_documents]` |
| `file_review_json` | `04_file_level_extractions.json` |
| `relevant_csv` | `05_relevant_entity_rows.csv` |
| `other_csv` | `05_nonrelevant_or_unclassified_rows.csv` |
| `findings_json` | `06_relationship_findings.json` |
| `findings_report_json` | `06_relationship_run_report.json` |
| `findings_review_csv` | `06_canonical_name_review.csv` |
| `background_file` | `sample_data/00_seed_background.txt` |
| `background_output_text` | `07_updated_background_report.txt` |
| `background_output_csv` | `07_background_change_log.csv` |
| `background_output_diff` | `07_background_diff.html` |
| `background_artifacts_dir` | `07_background_update_artifacts` |

---

## Usage

### Run the full pipeline

```bash
python main.py
# or equivalently:
python main.py auto
python main.py run
```

### Choose the LLM provider

```bash
# Default OpenAI provider (uses the `models` map)
python main.py auto --provider openai

# DeepSeek provider (uses the `deepseek_models` map; requires DEEP_API_KEY)
python main.py auto --provider deepseek
```

Without `--provider`, the top-level `provider` key in the config is used.

### Resume from a specific stage

```bash
python main.py auto --from-stage summarize-relationships
python main.py auto --from-stage download-documents --to-stage flatten-findings
```

### Run a single stage

```bash
python main.py step generate-query-list
python main.py step download-documents
# or invoke the stage name directly:
python main.py flatten-findings
python main.py update-background-report
```

### List all stages

```bash
python main.py stages
```

### Use an alternate config file

```bash
python main.py --config /path/to/other.config.json auto
```

---

## Data Files

### Inputs

| File | Description |
|---|---|
| `00_seed_background.txt` | Freeform narrative describing the target: name, aliases, locale hints, prior findings |
| `prompts/search_profile_trading_partners.yml` | Search profile: target identity, search objective, extraction and classification rules |
| `workflow.config_template.json` | Config template; the renderer fills `target_profile` and writes `workflow.config.json` |

### Outputs (in stage order)

| File | Description |
|---|---|
| `01_search_queries.csv` | Generated search queries with language/location parameters |
| `02_discovered_urls.csv` | Deduplicated URL ledger with download tracking metadata |
| `02_query_url_provenance.csv` | Query-to-URL mapping for traceability |
| `03_source_documents/<id>.txt` | Normalized text extracted from each downloaded page or PDF |
| `03_source_documents/<id>.html` | Saved rendered HTML artifact for non-PDF pages |
| `03_source_documents/<id>.pdf` | Saved PDF artifact when the fetched source is a PDF |
| `04_file_level_extractions.json` | Per-file entity extraction results with evidence snippets |
| `04_file_level_extractions.checkpoint.json` | Rolling checkpoint written during stage 4 processing |
| `05_relevant_entity_rows.csv` | Entities with transaction signals (semicolon-delimited) |
| `05_nonrelevant_or_unclassified_rows.csv` | Files presorted `UNCLEAR` plus parser errors, held for review |
| `06_relationship_findings.json` | Canonical, deduplicated relationship findings |
| `06_relationship_run_report.json` | Execution metadata and error log for stage 6 |
| `06_canonical_name_review.csv` | Entity canonicalization decisions and variant mapping |
| `07_updated_background_report.txt` | Enriched narrative (with `[section_id:]` and `[file_id:]` citations) |
| `07_background_change_log.csv` | Per-item amendment log with action type and section reference |
| `07_background_diff.html` | Side-by-side visual diff of the background before and after update |

### `06_relationship_findings.json` record schema

```json
{
  "canonical_name": "Acme Logistics",
  "entity_name_raw": "Acme Logistics GmbH",
  "entity_type_guess": "company",
  "classification": "direct_connection",
  "connection_narrative": "...",
  "evidence_analysis": {
    "source_text_snippets": ["..."]
  },
  "source_narrative": {
    "file_id": "...",
    "target_company": "Acme Corp",
    "source_url": "https://example.com/source",
    "source_type": "company website",
    "source_origin_summary": "...",
    "date_last_updated": "2026-04-01",
    "relevant_country": "DE",
    "source_text_summary": "..."
  },
  "negative_or_cautionary_points": []
}
```

---

## Worked example (EuroChem)

[`examples/eurochem/`](examples/eurochem/) contains a complete, real run of
the pipeline against EuroChem Group AG — every stage's input and output,
from the seed background through the final updated report. It's the fastest
way to see what a full run produces before configuring your own target. See
[`examples/eurochem/README.md`](examples/eurochem/README.md) for details.

---

## Data & Privacy

- All credentials are supplied via environment variables (see
  [Environment Variables](#environment-variables)); none are stored in this
  repository.
- The EuroChem worked example includes a small subset of downloaded source
  documents, all from public, authoritative sources (court judgments,
  government registers). It's included for demonstration only — see
  [`examples/eurochem/README.md`](examples/eurochem/README.md) for details.

---

## Project Structure

```text
infoflow/
|-- main.py                           # CLI entry point
|-- workflow.config_template.json     # Config template (workflow.config.json is generated from it)
|-- requirements.txt
|
|-- sample_data/
|   `-- 00_seed_background.txt        # Example seed background
|
|-- examples/
|   `-- eurochem/                     # Full worked example (inputs + all stage outputs)
|
|-- prompts/
|   |-- search_profile_trading_partners.yml   # Search profile (target, objective, rules)
|   |-- 01_search_queries_generation_prompt.txt
|   |-- 04_file_level_extractions_prompt.txt
|   |-- 06_relationship_findings_prompt.txt
|   `-- 07_updated_background_report_prompt.txt
|   (rendered *_prompt.rendered.txt files are generated and git-ignored)
|
|-- src/
|   |-- infoflow_pipeline/
|   |   |-- config.py                 # WorkflowConfig dataclass, SecretRef, config loader
|   |   |-- render_query_prompt.py    # Renders prompts + workflow.config.json from a profile
|   |   |-- runner.py                 # Stage registry, CLI dispatcher, workflow runner
|   |   |-- generate_query_list.py    # Stage 1
|   |   |-- collect_search_results.py # Stage 2
|   |   |-- download_documents.py     # Stage 3
|   |   |-- extract_file_findings.py  # Stage 4
|   |   |-- flatten_findings.py       # Stage 5
|   |   |-- summarize_relationships.py # Stage 6
|   |   `-- update_background_report.py # Stage 7
|   `-- clientdcf/
|       `-- client.py                 # DataForSEO REST client
|
`-- gui/
    |-- app.py                        # Streamlit app
    |-- runner_bridge.py              # Subprocess bridge to main.py
    `-- profile_form.py               # Search profile YAML editor
```

---

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `OPENAI_API_KEY` | Yes (OpenAI provider) | OpenAI API key |
| `DEEP_API_KEY` | Yes (DeepSeek provider) | DeepSeek API key; required when `--provider deepseek` |
| `SEO_USER` | Yes (`dataforseo` provider) | DataForSEO login |
| `SEO_PASS` | Yes (`dataforseo` provider) | DataForSEO password |
| `SERPAPI_KEY` | Yes (`serpapi` provider) | SerpAPI key; required when `search.provider` is `serpapi` |
| `FLARE_API_KEY` | No | Cloudflare Browser Rendering API token |
| `FLARE_CLIENT_ID` | No | Cloudflare account ID |

---

## Local GUI (optional)

A small local [Streamlit](https://streamlit.io/) front-end lives in `gui/`. It is a
thin wrapper over the same CLI: it edits the two input files in a run folder, shells
out to `python main.py … --run` for every action while streaming the terminal output
into a log pane, and lets you open and edit the generated artifacts between stages.
Local, single-user, free, no hosting.

Launch it with the **same interpreter you use for pipeline runs** — the GUI
spawns each stage with `sys.executable`, so the run inherits that environment's
dependencies:

```powershell
# Windows / .venv-codex (recommended):
.\.venv-codex\Scripts\python.exe -m pip install -r requirements-gui.txt
.\run_gui.ps1
#   (run_gui.ps1 launches gui/app.py with .venv-codex\Scripts\python.exe)
```

```bash
# Generic:
python -m pip install -r requirements-gui.txt
python -m streamlit run gui/app.py
```

Then in the browser:

1. **Sidebar** — create or pick a run folder (under `runs/`), choose the LLM provider,
   and enter API keys (held in the session only and injected into the run process —
   never written to disk).
2. **Inputs tab** — edit the seed and the search profile; the profile is YAML-validated
   before you render.
3. **Run tab** — `Render prompts + config`, then `Run all stages` (or a single stage /
   stage range, or `Test mode` for a cheap smoke pass). Watch the live terminal output.
   There is no stop button by design — kill a stuck run from Task Manager.
4. **Outputs tab** — open any generated file: CSVs in an editable grid (kept
   `;`-delimited), JSON/TXT in a text editor, the stage-7 diff rendered inline. Saved
   edits are what the next stage consumes.

New run folders are scaffolded with `seed.txt` and a `search_profile.yml` copied from
`prompts/search_profile_trading_partners.yml`.

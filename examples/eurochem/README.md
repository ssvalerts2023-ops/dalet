# Worked example: EuroChem

This is a full, real run of the pipeline against the public search profile in
[`search_profile.yml`](search_profile.yml), targeting EuroChem Group AG. It
shows every stage's input and output so you can see what a complete run
produces without having to run the pipeline yourself first.

## What's here

| Stage | File(s) | What it is |
|---|---|---|
| Inputs | `seed.txt`, `search_profile.yml`, `workflow.config.json` | The seed background text and target profile that drove this run. |
| 1. Query generation | `01_search_queries.csv`, `01_search_queries_generation_prompt.rendered.txt` | Search queries generated from the profile, and the exact prompt used. |
| 2. Discovery | `02_discovered_urls.csv`, `02_query_url_provenance.csv` | URLs found per query, and which query surfaced each URL. |
| 3. Download | `03_source_documents/` | A **10-document subset** of the sources that were downloaded (see below). |
| 4. File-level extraction | `04_file_level_extractions.json`, `04_file_level_extractions_prompt.rendered.txt` | Per-document entity/claim extraction. |
| 5. Flattening | `05_relevant_entity_rows.csv`, `05_nonrelevant_or_unclassified_rows.csv` | Extractions flattened into rows, split by relevance. |
| 6. Relationship findings | `06_relationship_findings.json`, `06_relationship_run_report.json`, `06_canonical_name_review.csv`, `06_relationship_findings_prompt.rendered.txt` | Synthesized relationships between EuroChem and counterparties. |
| 7. Background update | `07_updated_background_report.txt`, `07_background_diff.html`, `07_background_change_log.csv`, `07_country_relevance.csv`, `07_background_update_artifacts/`, `07_updated_background_report_prompt.rendered.txt` | The seed background rewritten with the new findings, plus a diff and per-block audit trail. |

## About `03_source_documents/`

The real run downloaded ~99 source documents. Republishing all of them would
add tens of megabytes of scraped third-party content to this repo, so only
**10 representative documents** are included here — all from public,
authoritative sources (UK/US court judgments, the EU Court of Justice,
`legislation.gov.uk`, and the US Federal Register). Each is present as both
its raw download (`.pdf`/`.html`) and its extracted plain text (`.txt`), and
each one is referenced in `04_file_level_extractions.json`.

The stage 4-7 outputs above were produced from the **full** 99-document run,
so they reference some `file_id` values (in `source_url`/evidence fields)
that don't have a corresponding file in this trimmed `03_source_documents/`
folder. That's expected — those outputs are kept complete and unmodified so
the example reflects a real pipeline result end to end.

## Reproducing this run

1. Copy `seed.txt` to `sample_data/00_seed_background.txt` (or point
   `workflow.config.json`'s `paths.query_seed_file` / `paths.background_file`
   at wherever you keep it).
2. Copy `search_profile.yml` into `prompts/` (or wherever you keep profiles)
   and render it with `render_query_prompt.py` to regenerate the
   `*_prompt.rendered.txt` files.
3. Set the provider credentials referenced in `workflow.config.json`'s
   `providers` block as environment variables (see the main
   [README](../../README.md) for the full list).
4. Run `python main.py auto` from the project root with a fresh output
   directory — it will reproduce this same stage-by-stage structure.

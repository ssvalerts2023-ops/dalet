from __future__ import annotations

import csv
import json
import re
from pathlib import Path

from infoflow_pipeline.config import WorkflowConfig, load_default_config
from infoflow_pipeline.llm_client import LLMClient, build_llm_client


PROMPT_FILE = Path("prompts/01_search_queries_generation_prompt.txt")
SEED_FILE = Path("background_source.txt")
OUTPUT_CSV = Path("master_query_list.csv")
MODEL = "gpt-5"
MAX_ATTEMPTS = 2
TARGET_NAME = ""
ALIASES: list[str] = []
CSV_DELIMITER = ";"

EXPECTED_HEADER = ["keyword", "language_code", "location_code", "depth"]
EXPECTED_ROW_COUNT = 100  # target number of queries requested from the model

# Acceptance band: accept the model output without retrying when the number of
# unique query strings is in [MIN_ACCEPTABLE_ROWS, MAX_ACCEPTABLE_ROWS).
# Outside the band the stage retries; once attempts are exhausted it accepts the
# last non-empty output anyway rather than failing the run.
MIN_ACCEPTABLE_ROWS = 90
MAX_ACCEPTABLE_ROWS = 120

# Per-row search parameters appended to each model-supplied keyword.
# The model returns only the list of query strings; these come from config.
LANGUAGE_CODE = "en"
LOCATION_CODE = "2826"
DEPTH = 50

# Test mode (--test): keep only the first TEST_MAX_QUERIES generated queries.
TEST_ENABLED = False
TEST_MAX_QUERIES = 25

LIST_MARKER_PATTERN = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")


def configure(config: WorkflowConfig) -> None:
    global PROMPT_FILE, SEED_FILE, OUTPUT_CSV, MODEL, MAX_ATTEMPTS
    global TARGET_NAME, ALIASES
    global LANGUAGE_CODE, LOCATION_CODE, DEPTH
    global TEST_ENABLED, TEST_MAX_QUERIES

    PROMPT_FILE = config.prompts.query_generation
    SEED_FILE = config.paths.query_seed_file
    OUTPUT_CSV = config.paths.master_query_csv
    MODEL = config.model_for("query_generation")
    MAX_ATTEMPTS = max(1, config.analysis.query_generation_max_attempts)
    TARGET_NAME = config.target_profile.target_name
    ALIASES = list(config.target_profile.aliases)
    LANGUAGE_CODE = config.search.languages_scope
    LOCATION_CODE = config.search.geography_scope
    DEPTH = config.search.default_depth

    TEST_ENABLED = config.test.enabled
    TEST_MAX_QUERIES = max(1, config.test.max_queries)
    if TEST_ENABLED:
        # In test mode use the test depth and keep only the first N queries.
        DEPTH = config.test.depth


def load_prompt_template() -> str:
    return PROMPT_FILE.read_text(encoding="utf-8")


def build_prompt(template: str, seed_text: str) -> str:
    return (
        template.replace("{TARGET_NAME}", TARGET_NAME)
        .replace("{ALIASES_JSON}", json.dumps(ALIASES, ensure_ascii=False))
        .replace("{SEED_FILE_TEXT}", seed_text)
    )


def call_model(client: LLMClient, prompt: str) -> str:
    # Query generation returns a plain list/CSV of keywords, not a JSON object.
    return client.generate(prompt, MODEL, json_mode=False)


def strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```") and cleaned.endswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 2:
            return "\n".join(lines[1:-1]).strip()
    return cleaned


def _clean_keyword(line: str) -> str:
    text = LIST_MARKER_PATTERN.sub("", line.strip()).strip()
    if text.endswith(","):
        text = text[:-1].rstrip()
    return text


def _candidates_from_json(text: str) -> list[str] | None:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    if isinstance(payload, list):
        return [str(item) for item in payload]
    return None


def _candidates_from_lines(text: str) -> list[str]:
    candidates = []
    for line in text.splitlines():
        keyword = _clean_keyword(line)
        if keyword and keyword not in ("[", "]"):
            candidates.append(keyword)
    return candidates


def parse_keywords(raw_output: str) -> list[str]:
    """Extract the list of query strings the model returned, deduplicated."""
    cleaned = strip_code_fences(raw_output)

    candidates = _candidates_from_json(cleaned)
    if candidates is None:
        candidates = _candidates_from_lines(cleaned)

    keywords: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        keyword = candidate.strip()
        if not keyword:
            continue
        key = keyword.casefold()
        if key in seen:
            continue
        seen.add(key)
        keywords.append(keyword)

    if not keywords:
        raise ValueError("Model output did not contain any query strings.")
    return keywords


def is_acceptable_count(count: int) -> bool:
    return MIN_ACCEPTABLE_ROWS <= count < MAX_ACCEPTABLE_ROWS


def build_retry_prompt(prompt_template: str, seed_text: str, reason: str) -> str:
    return (
        build_prompt(prompt_template, seed_text)
        + "\n\nVALIDATION REMINDER\n"
        + f"Your previous answer was not accepted: {reason}\n"
        + f"Return a list of about {EXPECTED_ROW_COUNT} unique query strings "
        + f"(at least {MIN_ACCEPTABLE_ROWS} and fewer than {MAX_ACCEPTABLE_ROWS}), "
        + "one per line, with no header, numbering, prose, or code fences."
    )


def build_query_rows(keywords: list[str]) -> list[list[str]]:
    rows = [list(EXPECTED_HEADER)]
    for keyword in keywords:
        rows.append([keyword, LANGUAGE_CODE, LOCATION_CODE, str(DEPTH)])
    return rows


def write_master_query_csv(rows: list[list[str]]) -> None:
    OUTPUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_CSV.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=CSV_DELIMITER, lineterminator="\n")
        writer.writerows(rows)


def main(config: WorkflowConfig | None = None) -> None:
    if config is None:
        config = load_default_config()
    configure(config)

    if not SEED_FILE.is_file():
        raise FileNotFoundError(f"Query seed/background file not found: {SEED_FILE}")

    prompt_template = load_prompt_template()
    seed_text = SEED_FILE.read_text(encoding="utf-8")
    prompt = build_prompt(prompt_template, seed_text)

    client = build_llm_client(config)

    last_keywords: list[str] = []
    last_error = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        raw_output = call_model(client, prompt)

        try:
            keywords = parse_keywords(raw_output)
        except Exception as exc:
            last_error = str(exc)
            prompt = build_retry_prompt(prompt_template, seed_text, last_error)
            continue

        last_keywords = keywords

        if TEST_ENABLED:
            keywords = keywords[:TEST_MAX_QUERIES]
            rows = build_query_rows(keywords)
            write_master_query_csv(rows)
            print(f"[TEST] Wrote first {len(rows) - 1} query rows (depth {DEPTH}) to {OUTPUT_CSV}")
            return

        count = len(keywords)
        if is_acceptable_count(count):
            rows = build_query_rows(keywords)
            write_master_query_csv(rows)
            print(f"Wrote {len(rows) - 1} query rows to {OUTPUT_CSV}")
            return

        last_error = (
            f"parsed {count} query strings, outside the acceptable range "
            f"{MIN_ACCEPTABLE_ROWS}-{MAX_ACCEPTABLE_ROWS - 1}"
        )
        prompt = build_retry_prompt(prompt_template, seed_text, last_error)

    # Attempts exhausted: accept the last non-empty output rather than fail.
    if last_keywords:
        rows = build_query_rows(last_keywords)
        write_master_query_csv(rows)
        print(
            f"Accepted {len(rows) - 1} query rows after {MAX_ATTEMPTS} attempt(s) "
            f"(outside the preferred {MIN_ACCEPTABLE_ROWS}-{MAX_ACCEPTABLE_ROWS - 1} range): {OUTPUT_CSV}"
        )
        return

    raise ValueError(
        f"Failed to generate any query strings after {MAX_ATTEMPTS} attempt(s): {last_error}"
    )


if __name__ == "__main__":
    main()

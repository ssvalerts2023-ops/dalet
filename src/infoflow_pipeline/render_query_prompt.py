"""
Deterministically render the stage prompts and the runtime workflow.config.json
from a search-profile YAML.

Five artifacts are produced:

1. The stage-01 query prompt (default 01_search_queries_generation_prompt.rendered.txt):
   profile-owned content (target identity, search objective, query suggestions)
   is filled into the base template. The runtime placeholder {SEED_FILE_TEXT} is
   left untouched so generate_query_list.py can fill it when the stage runs.

2. The stage-04 extraction prompt (default 04_file_level_extractions_prompt.rendered.txt):
   the search objective, excluded/priority file rules, and the per-entity
   extraction instructions and schema are filled in. Target identity
   ({TARGET_NAME}, {ALIASES}) and the per-file placeholders ({FILE_ID},
   {SOURCE_URL}, {FILE_TEXT}) are left untouched so extract_file_findings.py
   fills them from config at runtime.

3. The stage-06 relationship prompt (default 06_relationship_findings_prompt.rendered.txt):
   the search objective and the relationship classification rules are filled in.
   summarize_relationships.py appends INPUT A/B/C at runtime, so this prompt has
   no runtime placeholders.

4. The stage-07 background prompt (default 07_updated_background_report_prompt.rendered.txt):
   the search objective is filled in. update_background_report.py appends the
   pass inputs at runtime, so this prompt has no runtime placeholders.

5. workflow.config.json: produced from workflow.config_template.json with
   target_profile.target_name and target_profile.aliases filled from the
   profile's target_data. The rest of the template is copied verbatim, so the
   remaining pipeline code keeps loading the same workflow.config.json name.

Stage-01 placeholders:
  {TARGET_NAME}        target_data.target_name (required in profile)
  {ALIASES_JSON}       target_data.target_aliases as a JSON array
  {search_objective}   search_objective (required)
  {query_suggestions}  query_suggestions rendered as a bullet list

Stage-04 placeholders (filled by the renderer):
  {search_objective}   search_objective (required)
  {excluded_files}     excluded_files rendered as a bullet list
  {priority_files}     priority_files rendered as a bullet list
  {entity_extraction}  entity_extraction rendered as lead text + bullets
  {entity_schema}      entity_schema rendered as a JSON object

Stage-06 placeholders (filled by the renderer):
  {search_objective}            search_objective (required)
  {relationship_classification} relationship_classification rendered as a bullet list

Stage-07 placeholders (filled by the renderer):
  {search_objective}   search_objective (required)

Runtime placeholders left untouched:
  stage 01: {SEED_FILE_TEXT}
  stage 04: {TARGET_NAME}, {ALIASES}, {FILE_ID}, {SOURCE_URL}, {FILE_TEXT}
  stage 06: (none)
  stage 07: (none)
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import yaml

from infoflow_pipeline.config import PROJECT_ROOT, _resolve_run


DEFAULT_PROFILE_FILE = PROJECT_ROOT / "prompts" / "search_profile_prompt.yml"
DEFAULT_TEMPLATE_FILE = PROJECT_ROOT / "prompts" / "01_search_queries_generation_prompt.txt"
DEFAULT_OUTPUT_FILE = PROJECT_ROOT / "prompts" / "01_search_queries_generation_prompt.rendered.txt"
DEFAULT_EXTRACTION_TEMPLATE_FILE = PROJECT_ROOT / "prompts" / "04_file_level_extractions_prompt.txt"
DEFAULT_EXTRACTION_OUTPUT_FILE = (
    PROJECT_ROOT / "prompts" / "04_file_level_extractions_prompt.rendered.txt"
)
DEFAULT_RELATIONSHIP_TEMPLATE_FILE = PROJECT_ROOT / "prompts" / "06_relationship_findings_prompt.txt"
DEFAULT_RELATIONSHIP_OUTPUT_FILE = (
    PROJECT_ROOT / "prompts" / "06_relationship_findings_prompt.rendered.txt"
)
DEFAULT_BACKGROUND_TEMPLATE_FILE = PROJECT_ROOT / "prompts" / "07_updated_background_report_prompt.txt"
DEFAULT_BACKGROUND_OUTPUT_FILE = (
    PROJECT_ROOT / "prompts" / "07_updated_background_report_prompt.rendered.txt"
)
DEFAULT_CONFIG_TEMPLATE_FILE = PROJECT_ROOT / "workflow.config_template.json"
DEFAULT_CONFIG_OUTPUT_FILE = PROJECT_ROOT / "workflow.config.json"

QUERY_RUNTIME_PLACEHOLDERS = {"{SEED_FILE_TEXT}"}
EXTRACTION_RUNTIME_PLACEHOLDERS = {
    "{TARGET_NAME}",
    "{ALIASES}",
    "{FILE_ID}",
    "{SOURCE_URL}",
    "{FILE_TEXT}",
}
RELATIONSHIP_RUNTIME_PLACEHOLDERS: set[str] = set()
BACKGROUND_RUNTIME_PLACEHOLDERS: set[str] = set()

BULLET_SPLIT_PATTERN = re.compile(r"(?:^|\s)-\s+")
LEADING_BULLET_PATTERN = re.compile(r"^\s*-\s+")
PLACEHOLDER_PATTERN = re.compile(r"\{[A-Za-z_][^{}\n]*\}")


def load_profile(path: Path) -> dict:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Search profile must contain a YAML mapping at the root: {path}")
    return payload


def as_items(value) -> list[str]:
    """Normalize a YAML list, a folded '- a - b' string, or a plain string to a list."""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = strip_swallowed_comments(str(value)).strip()
    if not text:
        return []
    if text.startswith("-"):
        parts = [part.strip() for part in BULLET_SPLIT_PATTERN.split(text)]
        return [part for part in parts if part]
    return [text]


def as_alias_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [part.strip() for part in str(value).split(",") if part.strip()]


def strip_swallowed_comments(text: str) -> str:
    """Drop '#'-prefixed fragments that YAML folded scalars swallow as content.

    Lines indented deeper than a '>' block are treated by YAML as part of the
    value, so intended comments survive folding. Everything from the first
    '#' onward is removed.
    """
    hash_index = text.find("#")
    if hash_index == -1:
        return text
    return text[:hash_index]


def block_text(value) -> str:
    """Return the value as a multi-line block, preserving internal newlines."""
    cleaned = strip_swallowed_comments(str(value or ""))
    lines = [line.rstrip() for line in cleaned.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def render_bullets(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


def render_bullet_list(value) -> str:
    return render_bullets(as_items(value))


def render_lead_and_bullets(value) -> str:
    """Render a folded 'lead text - a - b' value as lead line plus a bullet list."""
    text = block_text(value)
    if not text:
        return ""
    collapsed = " ".join(text.split())
    parts = [part.strip() for part in BULLET_SPLIT_PATTERN.split(collapsed) if part.strip()]
    if len(parts) <= 1:
        return text
    if LEADING_BULLET_PATTERN.match(text):
        return render_bullets(parts)
    lead, *bullets = parts
    if not bullets:
        return lead
    return lead + "\n" + render_bullets(bullets)


def render_entity_schema(value) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, indent=2)
    return block_text(value)


def render_query_suggestions(profile: dict) -> str:
    items = as_items(profile.get("query_suggestions"))
    if not items:
        return ""
    return "\n" + render_bullets(items)


def replace_placeholder(text: str, placeholder: str, value: str) -> str:
    """Replace `placeholder` with `value`. When `value` is multi-line and the
    placeholder sits alone on its line, indent every value line to the
    placeholder's column so the substitution nests cleanly."""
    if "\n" not in value:
        return text.replace(placeholder, value)

    line_pattern = re.compile(r"^([ \t]*)" + re.escape(placeholder) + r"[ \t]*$", re.MULTILINE)

    def repl(match: re.Match) -> str:
        indent = match.group(1)
        return "\n".join(indent + line if line else line for line in value.split("\n"))

    new_text, count = line_pattern.subn(repl, text)
    return new_text if count else text.replace(placeholder, value)


def check_unresolved_placeholders(text: str, runtime_placeholders: set[str]) -> None:
    leftovers = sorted(
        {match for match in PLACEHOLDER_PATTERN.findall(text) if match not in runtime_placeholders}
    )
    if leftovers:
        raise ValueError(
            "Rendered prompt still contains unresolved placeholders: " + ", ".join(leftovers)
        )


def profile_target_identity(profile: dict) -> tuple[str, list[str]]:
    target_data = profile.get("target_data") or {}
    target_name = str(target_data.get("target_name") or "").strip()
    if not target_name:
        raise ValueError("Search profile is missing required key: target_data.target_name")
    aliases = as_alias_list(target_data.get("target_aliases"))
    return target_name, aliases


def require_objective(profile: dict) -> str:
    objective = block_text(profile.get("search_objective"))
    if not objective:
        raise ValueError("Search profile is missing required key: search_objective")
    return objective


def render_prompt(template_text: str, profile: dict) -> str:
    target_name, aliases = profile_target_identity(profile)
    objective = require_objective(profile)

    replacements = {
        "{TARGET_NAME}": target_name,
        "{ALIASES_JSON}": json.dumps(aliases, ensure_ascii=False),
        "{search_objective}": objective,
        "{query_suggestions}": render_query_suggestions(profile),
    }

    text = template_text
    for placeholder, value in replacements.items():
        text = replace_placeholder(text, placeholder, value)

    check_unresolved_placeholders(text, QUERY_RUNTIME_PLACEHOLDERS)
    return text


def render_extraction_prompt(template_text: str, profile: dict) -> str:
    objective = require_objective(profile)

    # Target identity ({TARGET_NAME}, {ALIASES}) is filled at runtime by
    # extract_file_findings.fill_prompt from config, so it is left untouched here.
    replacements = {
        "{search_objective}": objective,
        "{excluded_files}": render_bullet_list(profile.get("excluded_files")),
        "{priority_files}": render_bullet_list(profile.get("priority_files")),
        "{entity_extraction}": render_lead_and_bullets(profile.get("entity_extraction")),
        "{entity_schema}": render_entity_schema(profile.get("entity_schema")),
    }

    text = template_text
    for placeholder, value in replacements.items():
        text = replace_placeholder(text, placeholder, value)

    check_unresolved_placeholders(text, EXTRACTION_RUNTIME_PLACEHOLDERS)
    return text


def render_relationship_prompt(template_text: str, profile: dict) -> str:
    objective = require_objective(profile)

    # summarize_relationships.py appends INPUT A/B/C after this prompt at runtime,
    # so there are no runtime placeholders to leave untouched.
    replacements = {
        "{search_objective}": objective,
        "{relationship_classification}": render_bullet_list(
            profile.get("relationship_classification")
        ),
    }

    text = template_text
    for placeholder, value in replacements.items():
        text = replace_placeholder(text, placeholder, value)

    check_unresolved_placeholders(text, RELATIONSHIP_RUNTIME_PLACEHOLDERS)
    return text


def render_background_prompt(template_text: str, profile: dict) -> str:
    objective = require_objective(profile)

    # update_background_report.py appends the pass inputs after this prompt at
    # runtime, so there are no runtime placeholders to leave untouched.
    text = replace_placeholder(template_text, "{search_objective}", objective)

    check_unresolved_placeholders(text, BACKGROUND_RUNTIME_PLACEHOLDERS)
    return text


def render_config(config_template_text: str, profile: dict) -> str:
    """Fill target identity from the profile into the config template JSON."""
    config = json.loads(config_template_text)
    if not isinstance(config, dict):
        raise ValueError("Config template root must be a JSON object")

    target_name, aliases = profile_target_identity(profile)

    target_profile = config.get("target_profile")
    if not isinstance(target_profile, dict):
        target_profile = {}
        config["target_profile"] = target_profile
    target_profile["target_name"] = target_name
    target_profile["aliases"] = aliases

    # Carry profile-owned URL exclusions into the runtime config so the dedup
    # stage can drop matching URLs (string-contains, case-insensitive).
    search = config.get("search")
    if not isinstance(search, dict):
        search = {}
        config["search"] = search
    search["excluded_urls"] = as_items(profile.get("excluded_urls"))

    # Carry the geography scope (DataForSEO location code) from the profile when
    # target_data.geography_scope is set; otherwise the config template default
    # (e.g. "2826") stands.
    target_data = profile.get("target_data") or {}
    geography_scope = target_data.get("geography_scope")
    if geography_scope is not None and str(geography_scope).strip():
        search["geography_scope"] = str(geography_scope).strip()

    return json.dumps(config, ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render the stage prompts and workflow.config.json from a search-profile YAML."
    )
    parser.add_argument(
        "--run",
        type=str,
        default=None,
        help=(
            "Per-run workspace folder (a name under the project root, or an absolute path). "
            "When given, the search profile is read from this folder (unless --profile is set) "
            "and the rendered prompts are written into it. The shared prompt templates are "
            "still read from prompts/."
        ),
    )
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE_FILE)
    parser.add_argument("--template", type=Path, default=DEFAULT_TEMPLATE_FILE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_FILE)
    parser.add_argument("--extraction-template", type=Path, default=DEFAULT_EXTRACTION_TEMPLATE_FILE)
    parser.add_argument("--extraction-output", type=Path, default=DEFAULT_EXTRACTION_OUTPUT_FILE)
    parser.add_argument(
        "--relationship-template", type=Path, default=DEFAULT_RELATIONSHIP_TEMPLATE_FILE
    )
    parser.add_argument(
        "--relationship-output", type=Path, default=DEFAULT_RELATIONSHIP_OUTPUT_FILE
    )
    parser.add_argument("--background-template", type=Path, default=DEFAULT_BACKGROUND_TEMPLATE_FILE)
    parser.add_argument("--background-output", type=Path, default=DEFAULT_BACKGROUND_OUTPUT_FILE)
    parser.add_argument("--config-template", type=Path, default=DEFAULT_CONFIG_TEMPLATE_FILE)
    parser.add_argument("--config-output", type=Path, default=DEFAULT_CONFIG_OUTPUT_FILE)
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Print the rendered stage-01 prompt and skip writing any files.",
    )
    args = parser.parse_args(argv)

    if args.run:
        # Per-run mode: take the profile from the run folder (unless one was
        # given explicitly) and write the rendered prompts AND the rendered
        # config into the run folder, so the run folder is fully self-contained.
        # The prompt/config templates are still read from the project root.
        run_config = _resolve_run(args.run, PROJECT_ROOT)
        run_dir = run_config.run_dir
        if args.profile == DEFAULT_PROFILE_FILE:
            args.profile = run_config.search_profile_file
        args.output = run_dir / DEFAULT_OUTPUT_FILE.name
        args.extraction_output = run_dir / DEFAULT_EXTRACTION_OUTPUT_FILE.name
        args.relationship_output = run_dir / DEFAULT_RELATIONSHIP_OUTPUT_FILE.name
        args.background_output = run_dir / DEFAULT_BACKGROUND_OUTPUT_FILE.name
        args.config_output = run_dir / DEFAULT_CONFIG_OUTPUT_FILE.name

    profile = load_profile(args.profile)

    template_text = args.template.read_text(encoding="utf-8")
    rendered = render_prompt(template_text, profile)

    if args.stdout:
        print(rendered)
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    print(f"Rendered query prompt written to {args.output}")
    print(f"  profile:  {args.profile}")
    print(f"  template: {args.template}")

    extraction_template_text = args.extraction_template.read_text(encoding="utf-8")
    extraction_rendered = render_extraction_prompt(extraction_template_text, profile)
    args.extraction_output.parent.mkdir(parents=True, exist_ok=True)
    args.extraction_output.write_text(extraction_rendered, encoding="utf-8")
    print(f"Rendered extraction prompt written to {args.extraction_output}")
    print(f"  template: {args.extraction_template}")

    relationship_template_text = args.relationship_template.read_text(encoding="utf-8")
    relationship_rendered = render_relationship_prompt(relationship_template_text, profile)
    args.relationship_output.parent.mkdir(parents=True, exist_ok=True)
    args.relationship_output.write_text(relationship_rendered, encoding="utf-8")
    print(f"Rendered relationship prompt written to {args.relationship_output}")
    print(f"  template: {args.relationship_template}")

    background_template_text = args.background_template.read_text(encoding="utf-8")
    background_rendered = render_background_prompt(background_template_text, profile)
    args.background_output.parent.mkdir(parents=True, exist_ok=True)
    args.background_output.write_text(background_rendered, encoding="utf-8")
    print(f"Rendered background prompt written to {args.background_output}")
    print(f"  template: {args.background_template}")

    config_template_text = args.config_template.read_text(encoding="utf-8")
    config_text = render_config(config_template_text, profile)
    args.config_output.parent.mkdir(parents=True, exist_ok=True)
    args.config_output.write_text(config_text, encoding="utf-8")
    print(f"Config written to {args.config_output}")
    print(f"  config template: {args.config_template}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

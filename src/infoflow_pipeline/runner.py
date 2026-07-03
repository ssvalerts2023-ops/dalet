from __future__ import annotations

import argparse
import importlib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from .config import (
    DEFAULT_CONFIG_PATH,
    SUPPORTED_PROVIDERS,
    SUPPORTED_SEARCH_PROVIDERS,
    WorkflowConfig,
    load_workflow_config,
)


StageFunc = Callable[[WorkflowConfig | None], None]


@dataclass(frozen=True)
class StageDefinition:
    module_name: str
    description: str
    output_paths: Callable[[WorkflowConfig], list[Path]]


STAGE_DEFINITIONS: dict[str, StageDefinition] = {
    "generate-query-list": StageDefinition(
        module_name="infoflow_pipeline.generate_query_list",
        description="Generate the seed query CSV from the configured seed/background file.",
        output_paths=lambda cfg: [cfg.paths.master_query_csv],
    ),
    "collect-search-results": StageDefinition(
        module_name="infoflow_pipeline.collect_search_results",
        description="Collect SERP URLs from the generated query list.",
        output_paths=lambda cfg: [
            cfg.paths.master_query_csv,
            cfg.paths.master_url_csv,
            cfg.paths.query_url_map_csv,
        ],
    ),
    "download-documents": StageDefinition(
        module_name="infoflow_pipeline.download_documents",
        description="Download and normalize source documents for discovered URLs.",
        output_paths=lambda cfg: [
            cfg.paths.master_url_csv,
            cfg.paths.downloads_dir,
        ],
    ),
    "extract-file-findings": StageDefinition(
        module_name="infoflow_pipeline.extract_file_findings",
        description=(
            "Run file-level extraction over the downloaded source corpus and "
            "immediately flatten the findings into relevant / non-relevant CSVs."
        ),
        output_paths=lambda cfg: [
            cfg.paths.file_review_json,
            cfg.paths.file_review_json.with_suffix(".checkpoint.json"),
            cfg.paths.relevant_csv,
            cfg.paths.other_csv,
        ],
    ),
    "summarize-relationships": StageDefinition(
        module_name="infoflow_pipeline.summarize_relationships",
        description="Run row-level relationship review and canonicalization.",
        output_paths=lambda cfg: [
            cfg.paths.findings_json,
            cfg.paths.findings_report_json,
            cfg.paths.findings_review_csv,
        ],
    ),
    "update-background-report": StageDefinition(
        module_name="infoflow_pipeline.update_background_report",
        description="Apply relationship findings to the rolling background report.",
        output_paths=lambda cfg: [
            cfg.paths.background_output_text,
            cfg.paths.background_output_csv,
            cfg.paths.background_output_diff,
            cfg.paths.background_artifacts_dir,
            cfg.paths.country_relevance_csv,
        ],
    ),
}

STAGE_ORDER = list(STAGE_DEFINITIONS)


def _load_stage_function(stage_name: str) -> StageFunc:
    try:
        module_name = STAGE_DEFINITIONS[stage_name].module_name
    except KeyError as exc:
        raise ValueError(f"Unknown stage: {stage_name}") from exc

    module = importlib.import_module(module_name)
    stage_fn = getattr(module, "main", None)
    if stage_fn is None:
        raise ValueError(f"Stage module has no main(): {module_name}")
    return stage_fn


def run_stage(stage_name: str, config: WorkflowConfig) -> None:
    stage_fn = _load_stage_function(stage_name)
    stage_fn(config)


def run_render(run_name: str) -> int:
    """Pre-first step: render the stage prompts and the config into the run folder.

    Reads the search profile and seed from the run folder (crashing if either is
    missing) and the templates from the project root, then writes the rendered
    prompts and workflow.config.json into the run folder.
    """
    from infoflow_pipeline import render_query_prompt

    return render_query_prompt.main(["--run", run_name])


def _print_stage_outputs(stage_name: str, config: WorkflowConfig) -> None:
    outputs = STAGE_DEFINITIONS[stage_name].output_paths(config)
    print("Expected outputs:")
    for path in outputs:
        print(f"  - {path}")


def _print_next_step_hint(stage_name: str, config: WorkflowConfig) -> None:
    index = STAGE_ORDER.index(stage_name)
    if index == len(STAGE_ORDER) - 1:
        print("This was the final stage.")
        return

    next_stage = STAGE_ORDER[index + 1]
    run_arg = f' --run "{config.run.name}"' if config.run else f' --config "{config.config_path}"'
    print(f"Next stage: {next_stage}")
    print(
        "If you want to review or edit this stage's interim files, modify them in place, "
        f"then run: python main.py step {next_stage}{run_arg}"
    )


def print_stage_list(config: WorkflowConfig) -> None:
    print("Workflow stages:")
    for index, stage_name in enumerate(STAGE_ORDER, start=1):
        stage = STAGE_DEFINITIONS[stage_name]
        print(f"{index}. {stage_name}: {stage.description}")
        for output in stage.output_paths(config):
            print(f"   output -> {output}")


def run_workflow(
    config: WorkflowConfig,
    *,
    from_stage: str | None = None,
    to_stage: str | None = None,
) -> None:
    start_index = STAGE_ORDER.index(from_stage) if from_stage else 0
    end_index = STAGE_ORDER.index(to_stage) if to_stage else len(STAGE_ORDER) - 1
    selected_stages = STAGE_ORDER[start_index : end_index + 1]

    if not config.workflow.enable_background_update:
        selected_stages = [name for name in selected_stages if name != "update-background-report"]

    for stage_name in selected_stages:
        print(f"\n=== Running stage: {stage_name} ===")
        run_stage(stage_name, config)


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run the Infoflow workflow either end to end in auto mode or one stage at a time in step mode."
        )
    )
    parser.add_argument(
        "mode",
        nargs="?",
        default="auto",
        choices=["render", "auto", "run", "step", "stages", *STAGE_ORDER],
        help=(
            "render (pre-first step: render prompts + config into the run folder), "
            "auto mode, step mode, list stages, or run a specific stage directly."
        ),
    )
    parser.add_argument(
        "stage",
        nargs="?",
        choices=STAGE_ORDER,
        help="Stage name to run in step mode.",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help=(
            "Path to workflow config JSON. Defaults to the rendered "
            "workflow.config.json inside the --run folder."
        ),
    )
    parser.add_argument(
        "--run",
        type=str,
        required=True,
        help=(
            "Per-run workspace folder (a name under the project root, or an absolute path). "
            "It must already exist and contain a search_profile file and a seed .txt file "
            "(with 'seed' in the name). All interim and output artifacts are written into it."
        ),
    )
    parser.add_argument(
        "--provider",
        choices=SUPPORTED_PROVIDERS,
        default=None,
        help=(
            "LLM provider for all stages. Overrides the config 'provider' field. "
            "'openai' uses the configured OpenAI models; 'deepseek' uses the DeepSeek "
            "pro/flash tiers (pro where OpenAI uses gpt-5, flash where it uses gpt-5-mini)."
        ),
    )
    parser.add_argument(
        "--serp-provider",
        choices=SUPPORTED_SEARCH_PROVIDERS,
        default=None,
        help=(
            "SERP backend for stage 2. Overrides the config 'search.provider' field. "
            "'dataforseo' (default) keeps the original path; 'serpapi' is a temporary, "
            "reversible override that queries Google via SerpApi (needs SERPAPI_KEY)."
        ),
    )
    parser.add_argument("--from-stage", choices=STAGE_ORDER, help="First stage to run in auto mode.")
    parser.add_argument("--to-stage", choices=STAGE_ORDER, help="Last stage to run in auto mode.")
    parser.add_argument(
        "--test",
        action="store_true",
        help=(
            "Test run: render the run folder, then run the full pipeline end to end with "
            "reduced limits (first N queries at low depth, and a capped random URL sample) "
            "for a fast, cheap smoke test. Limits come from the [test] config section."
        ),
    )
    args = parser.parse_args(argv)

    if args.mode == "render":
        return run_render(args.run)

    # ``--test`` enables the test limits for whatever is run (a single stage, a
    # stage range, or the full pipeline). Only the full-pipeline smoke pass also
    # re-renders the run folder first; single-stage / range runs are left to use
    # the existing rendered prompts + config and any interim files the user
    # edited.
    full_run = args.mode in {"auto", "run"} and not args.from_stage and not args.to_stage
    if args.test and full_run:
        print("[TEST] Rendering run folder, then running the full pipeline with test limits.")
        render_rc = run_render(args.run)
        if render_rc != 0:
            return render_rc

    config = load_workflow_config(args.config, run=args.run)
    if args.provider is not None:
        config = replace(config, provider=args.provider)
    if args.serp_provider is not None:
        config = replace(config, search=replace(config.search, provider=args.serp_provider))
    if args.test:
        config = replace(config, test=replace(config.test, enabled=True))
    print(f"LLM provider: {config.provider}")
    print(f"SERP provider: {config.search.provider}")
    if args.test:
        print(
            f"[TEST] limits: first {config.test.max_queries} queries, depth "
            f"{config.test.depth}, max {config.test.max_urls} URLs, "
            f"max {config.test.max_summary_entities} summary entities."
        )

    if args.mode in {"auto", "run"}:
        run_workflow(config, from_stage=args.from_stage, to_stage=args.to_stage)
    elif args.mode == "step":
        if not args.stage:
            parser.error("step mode requires a stage name. Example: python main.py step flatten-findings")
        run_stage(args.stage, config)
        print()
        _print_stage_outputs(args.stage, config)
        _print_next_step_hint(args.stage, config)
    elif args.mode == "stages":
        print_stage_list(config)
    else:
        run_stage(args.mode, config)
        print()
        _print_stage_outputs(args.mode, config)

    return 0

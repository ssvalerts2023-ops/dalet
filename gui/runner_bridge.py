"""
Bridge between the Streamlit GUI and the Infoflow CLI.

The GUI never imports the pipeline stages directly: the stages keep module-global
state set by ``configure()``, which is not safe to re-invoke inside a long-lived
Streamlit process. Instead every action shells out to ``python main.py … --run``
exactly as a human would on the command line, and this module owns:

* locating the project root and ``main.py``,
* discovering / creating / validating per-run folders,
* building the child environment (project secrets injected, never written to
  disk),
* assembling the argv for each pipeline action, and
* launching the child and yielding its merged stdout/stderr line by line so the
  GUI can stream it into a log pane.

There is deliberately no cancellation support: the log pane is for supervision
only; the operator kills a stuck run from Task Manager.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


# gui/ lives directly under the project root (next to main.py).
PROJECT_ROOT = Path(__file__).resolve().parent.parent
MAIN_PY = PROJECT_ROOT / "main.py"

# Default home for run folders created from the GUI. Any absolute path works too;
# the CLI's --run accepts an absolute path or a name relative to the project root.
RUNS_DIR = PROJECT_ROOT / "runs"

# The profile template a new run folder is seeded with. The eurochem example
# profile is the basis so new runs inherit its full set of rules (excluded/
# priority files, entity schema, relationship classification, …); the GUI form
# only overrides the four user-facing fields. Falls back to the prompts/
# sample if the example profile is absent.
PROFILE_TEMPLATE = PROJECT_ROOT / "examples" / "eurochem" / "search_profile.yml"
if not PROFILE_TEMPLATE.is_file():
    PROFILE_TEMPLATE = PROJECT_ROOT / "prompts" / "search_profile_trading_partners.yml"

# Canonical input file names. The loader (config._resolve_run) only requires the
# substrings "seed" (in a .txt) and "search_profile"; these names satisfy it and
# keep exactly one match each.
SEED_FILENAME = "seed.txt"
PROFILE_FILENAME = "search_profile.yml"

# Secret env vars the pipeline reads (see workflow.config_template.json -> providers).
# label -> env var name. Optional ones are only needed by specific stages.
SECRET_ENV_VARS: dict[str, str] = {
    "OpenAI API key": "OPENAI_API_KEY",
    "DataForSEO login": "SEO_USER",
    "DataForSEO password": "SEO_PASS",
    "DeepSeek API key": "DEEP_API_KEY",
    "Cloudflare API token (optional)": "FLARE_API_KEY",
    "Cloudflare account id (optional)": "FLARE_CLIENT_ID",
}

# Stage names, in pipeline order. Sourced from the runner so the GUI never drifts
# from the real stage list. Falls back to a hardcoded copy if the import fails
# (e.g. a dependency missing) so the GUI still loads.
def _load_stage_order() -> list[str]:
    try:
        if str(PROJECT_ROOT / "src") not in sys.path:
            sys.path.insert(0, str(PROJECT_ROOT / "src"))
        from infoflow_pipeline.runner import STAGE_ORDER  # type: ignore

        return list(STAGE_ORDER)
    except Exception:
        return [
            "generate-query-list",
            "collect-search-results",
            "download-documents",
            "extract-file-findings",
            "summarize-relationships",
            "update-background-report",
        ]


STAGE_ORDER = _load_stage_order()


@dataclass(frozen=True)
class RunFolder:
    name: str
    path: Path

    @property
    def seed_file(self) -> Path | None:
        return _single_input(self.path, "seed", {".txt"})

    @property
    def profile_file(self) -> Path | None:
        return _single_input(self.path, "search_profile", None)

    @property
    def config_file(self) -> Path:
        return self.path / "workflow.config.json"

    def validate(self) -> list[str]:
        """Return a list of human-readable problems; empty means ready to render."""
        problems: list[str] = []
        seeds = _all_inputs(self.path, "seed", {".txt"})
        profiles = _all_inputs(self.path, "search_profile", None)
        if len(seeds) == 0:
            problems.append("No seed .txt file (a file with 'seed' in the name).")
        elif len(seeds) > 1:
            problems.append(
                "Multiple seed files: " + ", ".join(p.name for p in seeds) + ". Keep one."
            )
        if len(profiles) == 0:
            problems.append("No search_profile file (a file with 'search_profile' in the name).")
        elif len(profiles) > 1:
            problems.append(
                "Multiple profile files: " + ", ".join(p.name for p in profiles) + ". Keep one."
            )
        return problems


def _all_inputs(run_dir: Path, name_contains: str, suffixes: set[str] | None) -> list[Path]:
    needle = name_contains.casefold()
    out: list[Path] = []
    if not run_dir.is_dir():
        return out
    for entry in sorted(run_dir.iterdir()):
        if not entry.is_file():
            continue
        if needle not in entry.name.casefold():
            continue
        if suffixes is not None and entry.suffix.casefold() not in suffixes:
            continue
        out.append(entry)
    return out


def _single_input(run_dir: Path, name_contains: str, suffixes: set[str] | None) -> Path | None:
    matches = _all_inputs(run_dir, name_contains, suffixes)
    return matches[0] if len(matches) == 1 else None


def list_run_folders(runs_dir: Path = RUNS_DIR) -> list[RunFolder]:
    if not runs_dir.is_dir():
        return []
    folders = [
        RunFolder(name=entry.name, path=entry)
        for entry in sorted(runs_dir.iterdir())
        if entry.is_dir()
    ]
    return folders


def create_run_folder(name: str, runs_dir: Path = RUNS_DIR) -> RunFolder:
    """Create ``runs_dir/name`` and scaffold an empty seed + a profile template.

    Raises ValueError on a bad/duplicate name so the GUI can show the message.
    """
    safe = name.strip()
    if not safe or any(ch in safe for ch in '\\/:*?"<>|'):
        raise ValueError("Enter a folder name without path separators or special characters.")
    run_dir = runs_dir / safe
    if run_dir.exists():
        raise ValueError(f"A run folder named {safe!r} already exists.")
    run_dir.mkdir(parents=True)

    (run_dir / SEED_FILENAME).write_text("", encoding="utf-8")
    if PROFILE_TEMPLATE.is_file():
        shutil.copyfile(PROFILE_TEMPLATE, run_dir / PROFILE_FILENAME)
    else:
        (run_dir / PROFILE_FILENAME).write_text("", encoding="utf-8")
    return RunFolder(name=safe, path=run_dir)


def build_env(secrets: dict[str, str]) -> dict[str, str]:
    """Merge non-empty secret values onto the current environment for the child.

    ``secrets`` maps env-var name -> value. Empty values are skipped so an
    already-exported shell variable is not clobbered with a blank.
    """
    env = os.environ.copy()
    for var, value in secrets.items():
        if value and value.strip():
            env[var] = value.strip()
    # Stream stdout live: a child writing to a pipe (not a TTY) block-buffers its
    # output and would otherwise only flush at exit, so the log appears all at
    # once. Force unbuffered output. UTF-8 also avoids encode errors when stages
    # print non-ASCII entity names on Windows (cp1252 console default).
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def build_command(
    *,
    mode: str,
    run_path: Path,
    stage: str | None = None,
    provider: str | None = None,
    serp_provider: str | None = None,
    from_stage: str | None = None,
    to_stage: str | None = None,
    test: bool = False,
) -> list[str]:
    """Assemble the argv for one ``python main.py`` invocation.

    ``mode`` is one of: render, auto, step, stages, or a bare stage name.
    ``run_path`` is passed absolute so the loader resolves it unambiguously.
    """
    # ``-u`` forces unbuffered stdout/stderr so the GUI can stream output live.
    cmd = [sys.executable, "-u", str(MAIN_PY), mode]
    if mode == "step":
        if not stage:
            raise ValueError("step mode requires a stage name")
        cmd.append(stage)
    cmd += ["--run", str(run_path)]
    if provider:
        cmd += ["--provider", provider]
    if serp_provider:
        cmd += ["--serp-provider", serp_provider]
    if from_stage:
        cmd += ["--from-stage", from_stage]
    if to_stage:
        cmd += ["--to-stage", to_stage]
    if test:
        cmd.append("--test")
    return cmd


def stream_command(cmd: list[str], env: dict[str, str]) -> Iterator[str]:
    """Run ``cmd`` and yield merged stdout/stderr line by line, then a final
    status line. Runs synchronously on the calling thread (no cancellation)."""
    yield "$ " + " ".join(_display_arg(part) for part in cmd) + "\n"
    try:
        process = subprocess.Popen(
            cmd,
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        yield f"\n[failed to launch] {exc}\n"
        return

    assert process.stdout is not None
    for line in process.stdout:
        yield line
    process.wait()
    yield f"\n[process exited with code {process.returncode}]\n"


def _display_arg(arg: str) -> str:
    return f'"{arg}"' if " " in arg else arg

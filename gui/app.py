"""
Infoflow GUI — a local Streamlit control panel.

Run it with:

    streamlit run gui/app.py

It is a thin front-end over the existing CLI: it edits the two input files in a
per-run folder (seed + search profile), shells out to ``python main.py … --run``
for every pipeline action while streaming the terminal output into a log pane,
and lets you open and edit the generated artifacts between stages.

Local, single-user, no auth, no hosting. Secrets entered here are injected into
the child process environment only and are never written to disk.
"""

from __future__ import annotations

import html
import io
import re
import time
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

import profile_form as pf
import runner_bridge as rb


st.set_page_config(page_title="Infoflow", layout="wide")

CSV_SEP = ";"  # Infoflow's human-reviewable CSVs are semicolon-delimited.


# ----------------------------------------------------------------------------
# Small file-editing helpers. Editors are keyed by absolute path so selecting a
# different file loads it fresh; a "Reload from disk" control re-reads a file that
# changed underneath us (e.g. after a render/run).
# ----------------------------------------------------------------------------
def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def text_editor(
    path: Path, *, ctx: str, height: int = 360, language_hint: str = "", show_download: bool = False
) -> None:
    # Widget keys are namespaced by ``ctx`` because the same file can be rendered
    # in more than one place in a single run (e.g. the profile appears in both the
    # Inputs editor and the Outputs file list); Streamlit requires unique keys.
    state_key = f"text::{ctx}::{path}"
    if state_key not in st.session_state:
        st.session_state[state_key] = _read_text(path) if path.is_file() else ""

    cols = st.columns([1, 1, 1, 5])
    if cols[0].button("Save", key=f"save::{ctx}::{path}", type="primary"):
        path.write_text(st.session_state[state_key], encoding="utf-8")
        st.toast(f"Saved {path.name}")
    if cols[1].button("Reload", key=f"reload::{ctx}::{path}"):
        st.session_state[state_key] = _read_text(path) if path.is_file() else ""
        st.rerun()
    if show_download:
        with cols[2]:
            download_button(path, ctx=ctx)

    st.text_area(
        path.name,
        key=state_key,
        height=height,
        label_visibility="collapsed",
    )
    if language_hint:
        st.caption(language_hint)


def csv_editor(path: Path, *, ctx: str, show_download: bool = False) -> None:
    state_key = f"csv::{ctx}::{path}"
    if state_key not in st.session_state:
        try:
            st.session_state[state_key] = pd.read_csv(path, sep=CSV_SEP, dtype=str).fillna("")
            st.session_state[f"{state_key}::ok"] = True
        except Exception as exc:  # malformed / not really a table — fall back to text
            st.session_state[f"{state_key}::ok"] = False
            st.session_state[f"{state_key}::err"] = str(exc)

    if not st.session_state.get(f"{state_key}::ok", False):
        st.warning(
            f"Could not parse as a `{CSV_SEP}`-delimited table "
            f"({st.session_state.get(f'{state_key}::err', '')}). Editing as plain text."
        )
        text_editor(path, ctx=ctx, language_hint="csv (raw)", show_download=show_download)
        return

    cols = st.columns([1, 1, 1, 5])
    save = cols[0].button("Save", key=f"save::{ctx}::{path}", type="primary")
    if cols[1].button("Reload", key=f"reload::{ctx}::{path}"):
        for k in (state_key, f"{state_key}::ok", f"{state_key}::err"):
            st.session_state.pop(k, None)
        st.rerun()
    if show_download:
        with cols[2]:
            download_button(path, ctx=ctx)

    edited = st.data_editor(
        st.session_state[state_key],
        key=f"editor::{ctx}::{path}",
        num_rows="dynamic",
        width="stretch",
        height=420,
    )
    st.caption("semicolon-delimited")

    if save:
        # Keep the semicolon delimiter; pandas quotes any field containing it.
        edited.to_csv(path, sep=CSV_SEP, index=False)
        st.session_state[state_key] = edited
        st.toast(f"Saved {path.name}")


def download_button(path: Path, *, ctx: str) -> None:
    try:
        data = path.read_bytes()
    except OSError as exc:
        st.error(f"Cannot read {path.name}: {exc}")
        return
    st.download_button(
        "Download", data=data, file_name=path.name, key=f"dl::{ctx}::{path}"
    )


# ----------------------------------------------------------------------------
# Sidebar — run folder, provider, secrets
# ----------------------------------------------------------------------------
def _create_run_callback() -> None:
    """Create the run folder named in the text_input (on_click handler).

    Runs before widgets are instantiated on the next script run, so it may safely
    clear ``new_run_name`` and preselect the new folder via ``run_select`` — both
    are widget-keyed values that cannot be mutated once their widgets exist.
    """
    name = st.session_state.get("new_run_name", "")
    try:
        created = rb.create_run_folder(name)
        st.session_state["new_run_name"] = ""
        st.session_state["run_select"] = created.name
        st.session_state["_create_msg"] = ("ok", f"Created {created.name}")
    except ValueError as exc:
        st.session_state["_create_msg"] = ("err", str(exc))


def sidebar() -> rb.RunFolder | None:
    # Brand: "Dalet" — 4px larger than st.title's default h1 (2.75rem) and emerald.
    st.sidebar.markdown(
        "<h1 style='color:#10b981; font-size:3rem; font-weight:700; margin:0 0 .25rem 0;'>"
        "Dalet</h1>",
        unsafe_allow_html=True,
    )
    st.sidebar.caption("Local control panel")

    folders = rb.list_run_folders()
    names = [f.name for f in folders]

    selected = st.sidebar.selectbox(
        "Run folder",
        options=names,
        index=0 if names else None,
        placeholder="No runs yet — create one below",
        key="run_select",
        help="Choose or create a project folder where all generated files will also land",
    )

    with st.sidebar.expander("➕ New run folder", expanded=not names):
        st.text_input("Folder name", key="new_run_name", placeholder="acme_2026")
        # Creation runs in a callback so it may clear the text_input and preselect
        # the new folder — both are widget-keyed and can only be mutated before the
        # widgets are re-instantiated, which is exactly when on_click callbacks run.
        st.button("Create run", key="create_run", on_click=_create_run_callback)
        msg = st.session_state.pop("_create_msg", None)
        if msg:
            (st.success if msg[0] == "ok" else st.error)(msg[1])

    st.sidebar.divider()
    provider = st.sidebar.radio(
        "LLM provider", options=["openai", "deepseek"], horizontal=True, key="provider",
        help="Choose LLM provider for the run",
    )
    serp_provider = st.sidebar.radio(
        "SERP provider", options=["dataforseo", "serpapi"], horizontal=True, key="serp_provider",
        help="Choose SERP (google API) provider for the run",
    )

    if not selected:
        return None
    return next(f for f in folders if f.name == selected)


# ----------------------------------------------------------------------------
# Tabs
# ----------------------------------------------------------------------------
# Search-profile kinds shown in the Inputs dropdown. Only the first is wired up;
# the rest are stubs that exist but change nothing for now.
SEARCH_PROFILE_OPTIONS = [
    "Trading partners search",
    "Asset search",
    "Related entities search",
    "UBO search",
]


def inputs_tab(run: rb.RunFolder) -> None:
    seed = run.seed_file
    profile = run.profile_file

    # Safety net: a normally-created run folder has both files; only surface the
    # create actions if one is missing.
    if seed is None or profile is None:
        if seed is None:
            st.warning("No single seed .txt file in this folder.")
            if st.button("Create seed.txt"):
                (run.path / rb.SEED_FILENAME).write_text("", encoding="utf-8")
                st.rerun()
        if profile is None:
            st.warning("No single search_profile file in this folder.")
            if st.button("Create search_profile.yml from template"):
                template = rb.PROFILE_TEMPLATE
                content = template.read_text(encoding="utf-8") if template.is_file() else ""
                (run.path / rb.PROFILE_FILENAME).write_text(content, encoding="utf-8")
                st.rerun()
        return

    keys = _pf_keys(profile)
    seed_key = f"seedtext::{seed}"

    # Pre-populate every field from disk once; Reload clears these to re-read.
    if keys["target_name"] not in st.session_state:
        fields = pf.read_fields(profile)
        st.session_state.setdefault(keys["target_name"], fields.target_name)
        st.session_state.setdefault(keys["aliases_csv"], fields.aliases_csv)
        st.session_state.setdefault(keys["search_objective"], fields.search_objective)
        st.session_state.setdefault(keys["query_suggestions"], fields.query_suggestions)
    if seed_key not in st.session_state:
        st.session_state[seed_key] = _read_text(seed)

    # Keyed container so the label-enlarging CSS (see _FONT_CSS) applies only to
    # the Inputs tab.
    with st.container(key="inputs_panel"):
        st.selectbox(
            "Search profile",
            options=SEARCH_PROFILE_OPTIONS,
            index=0,
            key="search_profile_kind",
            help="A search profile is a ready-made search engine : it bundles the objective, prompts, extraction rules and source filters for one kind of investigation (e.g. search for trading partners, assets, UBO). Pick the preset that matches what you want to find.",
        )
        st.text_input(
            "Target entity name",
            key=keys["target_name"],
            help="input the name of the entity that is the target of the search. Skip Ltd, SA and other suffixes",
        )
        st.text_input(
            "Known aliases (comma-separated)",
            key=keys["aliases_csv"],
            help="Input one or more known aliases of the target entity, e.g. in other languages",
        )
        st.text_area(
            "Seed info available",
            key=seed_key,
            height=240,
            help="input any information already known about the target entity. This will make basis for the final search report",
        )

        cols = st.columns([1, 1, 6])
        save_gen = cols[0].button("Save", type="primary", key="inputs_save_gen")
        cols[1].button(
            "Reload",
            type="secondary",
            key="inputs_reload",
            on_click=_reload_inputs_cb,
            args=([*keys.values(), seed_key],),
        )

        with st.expander("Advanced users: edit search prompts directly"):
            st.text_area("Describe the search objective", key=keys["search_objective"], height=240)
            st.text_area(
                "Any specific suggestions re queries?", key=keys["query_suggestions"], height=160
            )

    if save_gen:
        try:
            pf.write_fields(
                profile,
                target_name=st.session_state[keys["target_name"]],
                aliases_csv=st.session_state[keys["aliases_csv"]],
                search_objective=st.session_state[keys["search_objective"]],
                query_suggestions=st.session_state[keys["query_suggestions"]],
            )
            seed.write_text(st.session_state[seed_key], encoding="utf-8")
        except Exception as exc:
            st.toast(f"Could not save inputs: {exc}", icon="⚠️")
        else:
            _generate_prompts(run)


# Session keys for the four editable profile fields, namespaced by file path.
def _pf_keys(profile: Path) -> dict[str, str]:
    return {
        "target_name": f"pf_name::{profile}",
        "aliases_csv": f"pf_aliases::{profile}",
        "search_objective": f"pf_obj::{profile}",
        "query_suggestions": f"pf_qs::{profile}",
    }


def _reload_inputs_cb(keys: list[str]) -> None:
    # Clearing widget-keyed state must happen in a callback (before the widgets
    # are re-instantiated); the next run repopulates each field from disk.
    for k in keys:
        st.session_state.pop(k, None)


def _generate_prompts(run: rb.RunFolder) -> None:
    """Run the render pre-step (offline templating) silently and popup the result.

    The render runs exactly as before in the background; only its terminal output
    is hidden — a "Saved" toast is shown instead.
    """
    cmd = rb.build_command(mode="render", run_path=run.path)
    with st.spinner("Saving…"):
        log = "".join(rb.stream_command(cmd, rb.build_env({})))
    if "[process exited with code 0]" in log:
        st.toast("Saved")
    else:
        st.toast("Save failed — check the run folder", icon="⚠️")


# Friendly labels for the per-stage buttons. Keys are the internal stage ids
# (rb.STAGE_ORDER); the command and button key still use the id.
STAGE_LABELS = {
    "generate-query-list": "Generate list of search queries",
    "collect-search-results": "Collect URLs returned by queries",
    "download-documents": "Download URLs",
    "extract-file-findings": "Filter downloaded files for relevance",
    "summarize-relationships": "Summarize selected relationships",
    "update-background-report": "Update background report",
}

# Hover-box explanations shown to the right of each stage button. Stages absent
# here (update-background-report) get no box.
STAGE_HELP = {
    "generate-query-list": (
        "On the basis of the seed file and the search profile, the chosen model "
        "will generate a list of google queries to find the relevant information"
    ),
    "collect-search-results": (
        "The chosen SERP engine (google response API) will return URLs in response "
        "to the generated queries"
    ),
    "download-documents": (
        "Collected URLs are downloaded via Cloudflare API, or through simple "
        "'requests' for PDFs"
    ),
    "extract-file-findings": (
        "The model will quickly review the downloaded files and filter out "
        "irrelevant to save tokens"
    ),
    "summarize-relationships": (
        "The model analyses and summarizes filtered files in the relevant sections "
        "of the updated background report, and produces a clean report plus a diff "
        "compared to the original seed file"
    ),
}


# Run-tab buttons: (button_id, label, [stage ids run in sequence]). The last
# button runs Summarize + Update together under one label — a UI convenience only;
# the workflow (rb.STAGE_ORDER) is unchanged and both stages still run normally.
RUN_BUTTONS = [
    ("generate-query-list", STAGE_LABELS["generate-query-list"], ["generate-query-list"]),
    ("collect-search-results", STAGE_LABELS["collect-search-results"], ["collect-search-results"]),
    ("download-documents", STAGE_LABELS["download-documents"], ["download-documents"]),
    ("extract-file-findings", STAGE_LABELS["extract-file-findings"], ["extract-file-findings"]),
    (
        "summarize-and-update",
        "Summarize files and update background report",
        ["summarize-relationships", "update-background-report"],
    ),
]

# Hover-box text per button_id. The merged button reuses the Summarize text.
RUN_BUTTON_HELP = {
    "generate-query-list": STAGE_HELP.get("generate-query-list"),
    "collect-search-results": STAGE_HELP.get("collect-search-results"),
    "download-documents": STAGE_HELP.get("download-documents"),
    "extract-file-findings": STAGE_HELP.get("extract-file-findings"),
    "summarize-and-update": STAGE_HELP.get("summarize-relationships"),
}


def _css_content(text: str) -> str:
    """Escape a string for use in a CSS ``content:`` value."""
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\A ")


def _stage_btn_key(run_name: str, stage: str) -> str:
    """A CSS-safe Streamlit key for a per-stage button (drives the st-key class)."""
    slug = re.sub(r"\W+", "_", f"{run_name}_{stage}")
    return f"stagebtn_{slug}"


def _run_and_stream(cmd: list[str], env: dict[str, str], log_box) -> bool:
    """Stream the child's output into ``log_box``; return True on exit code 0.

    The child runs unbuffered (see runner_bridge), so lines arrive live; we
    refresh the display in ~3s batches with a final flush to stay responsive.
    """
    chunks: list[str] = []
    last_draw = 0.0
    refresh_sec = 3.0

    def draw() -> None:
        log_box.code("".join(chunks)[-20000:], language="text")

    with st.spinner("Running… (output streams below)"):
        for line in rb.stream_command(cmd, env):
            chunks.append(line)
            now = time.monotonic()
            if now - last_draw >= refresh_sec:
                draw()
                last_draw = now
        draw()

    text = "".join(chunks)
    st.session_state["last_log"] = text
    return "[process exited with code 0]" in text


def run_tab(run: rb.RunFolder, provider: str, serp_provider: str) -> None:
    problems = run.validate()
    if problems:
        st.error("Fix these in the **Inputs** tab before rendering:")
        for p in problems:
            st.write(f"- {p}")

    test_mode = st.checkbox(
        "Test mode",
        key="test_mode",
        help="Reduced-limit smoke test: 25 queries, ≤25 URLs per query, ≤100 downloaded URLs, ≤100 summarized files to final report",
    )

    # Stages that completed successfully this session (per run folder) → green.
    completed: set[str] = st.session_state.setdefault("completed_stages", {}).setdefault(
        run.name, set()
    )

    # Per-stage run buttons, left-aligned. (Render prompts + Run all now live on
    # the Inputs tab.)
    btn_col, _spacer = st.columns([1, 1])
    clicked: tuple[str, list[str]] | None = None  # (button_id, stage ids to run)
    with btn_col:
        for button_id, label, stages in RUN_BUTTONS:
            if st.button(
                label,
                key=_stage_btn_key(run.name, button_id),
                disabled=bool(problems),
                width="stretch",
            ):
                clicked = (button_id, stages)

    # Turn completed buttons green. Streamlit tags each keyed widget's container
    # with a `st-key-<key>` class, which we target here.
    if completed:
        rules = "\n".join(
            f".st-key-{_stage_btn_key(run.name, s)} button {{"
            " background-color:#1a7f37; border-color:#1a7f37; color:#ffffff; }"
            for s in completed
        )
        st.markdown(f"<style>{rules}</style>", unsafe_allow_html=True)

    # Hover explanation box to the right of each button. Text is Dalet green
    # (#10b981) at the button font size; pure CSS :hover so no rerun is needed.
    help_rules = []
    for button_id, text in RUN_BUTTON_HELP.items():
        if not text:
            continue
        cls = f"st-key-{_stage_btn_key(run.name, button_id)}"
        help_rules.append(
            f".{cls} {{ position: relative; }}\n"
            f'.{cls}:hover::after {{ content: "{_css_content(text)}";'
            " position:absolute; left:calc(100% + 10px); top:0; width:340px;"
            " white-space:pre-wrap; color:#10b981; background:#1b1f24;"
            " padding:8px 11px; border-radius:6px; font-size:18px; line-height:1.35;"
            " box-shadow:0 4px 14px rgba(0,0,0,.3); z-index:1000; pointer-events:none; }"
        )
    st.markdown("<style>" + "\n".join(help_rules) + "</style>", unsafe_allow_html=True)

    env = rb.build_env({})
    cmd: list[str] | None = None
    if clicked:
        _button_id, stages = clicked
        if len(stages) == 1:
            cmd = rb.build_command(
                mode="step",
                stage=stages[0],
                run_path=run.path,
                provider=provider,
                serp_provider=serp_provider,
                test=test_mode,
            )
        else:
            # Run the stages in sequence via a stage range (workflow unchanged).
            cmd = rb.build_command(
                mode="auto",
                run_path=run.path,
                provider=provider,
                serp_provider=serp_provider,
                from_stage=stages[0],
                to_stage=stages[-1],
                test=test_mode,
            )

    st.divider()
    st.subheader("Terminal output")
    log_box = st.empty()

    if cmd is not None:
        # Synchronous: the script blocks here while the child runs (no cancel
        # button by design — kill from Task Manager if needed).
        ok = _run_and_stream(cmd, env, log_box)
        if ok:
            if clicked:
                completed.add(clicked[0])
            st.toast("Done")
            # Rerun so the just-completed button repaints green.
            st.rerun()
        else:
            if clicked:
                completed.discard(clicked[0])
            st.toast("Finished with errors", icon="⚠️")
    elif st.session_state.get("last_log"):
        log_box.code(st.session_state["last_log"][-20000:], language="text")
    else:
        log_box.info("Run an action above to see live terminal output here.")


OUTPUT_HINTS = {
    "01_search_queries.csv": "Generated search queries",
    "02_discovered_urls.csv": (
        "Collected and deduplicated URLs.\n"
        "After download stage, to see exactly why a URL didn't download, open this "
        "file and read fetch_status + failure_stage + fetch_error (and the "
        "cloudflare_* columns for render failures)."
    ),
    "05_relevant_entity_rows.csv": (
        "Entities kept as relevant. A downloaded file was dropped as irrelevant if "
        "it didn't mention the target expressly, only listed the target in a generic "
        'directory or "clients" list, was a bulk import/export database page, or '
        "showed no actual dealing (no contract, invoice, shipment, payment, etc.). "
        "Everything with real transaction evidence is kept here."
    ),
    # 06_relationship_findings.json: no note
    "07_background_diff.html": "Diff of the generated report with the seed file",
    "07_updated_background_report.txt": "Clean version of the final report.",
}

# Only these files are shown in the Outputs selector (matched by stem, so the
# extension does not matter). All other files are still generated on disk by the
# pipeline; they are simply hidden from this list.
ALLOWED_OUTPUT_STEMS = {
    "01_search_queries",
    "02_discovered_urls",
    "05_relevant_entity_rows",
    # 06_relationship_findings is an interim artifact of the merged Summarize +
    # Update button — still written to the folder, just hidden from this list.
    "07_background_diff",
    "07_updated_background_report",
}


def outputs_tab(run: rb.RunFolder) -> None:
    files = sorted(
        (p for p in run.path.iterdir() if p.is_file() and p.stem in ALLOWED_OUTPUT_STEMS),
        key=lambda p: p.name,
    )
    if not files:
        st.info("None of the reviewable output files exist yet. Run the stages first.")
        return

    names = [p.name for p in files]
    selected_name = st.selectbox("File", options=names, key="output_file")
    path = run.path / selected_name

    hint = OUTPUT_HINTS.get(selected_name)
    if hint:
        note = html.escape(hint).replace("\n", "<br>")
        st.markdown(
            f"<div style='font-size:18px'>{note}</div>",
            unsafe_allow_html=True,
        )

    # Space between the note and the Save / Reload / Download button row.
    st.markdown("<br>", unsafe_allow_html=True)

    suffix = path.suffix.lower()
    if suffix == ".csv":
        # Save / Reload / Download on one line (Save first).
        csv_editor(path, ctx="outputs", show_download=True)
    elif suffix in {".txt", ".json", ".yml", ".yaml", ".md", ".log"}:
        text_editor(path, ctx="outputs", language_hint=suffix.lstrip("."), show_download=True)
    elif suffix in {".html", ".htm"}:
        download_button(path, ctx="outputs")
        components.html(_read_text(path), height=600, scrolling=True)
    else:
        download_button(path, ctx="outputs")
        st.info("Binary or unsupported type — use Download.")


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
# Bump the font 2px (Streamlit base is 16px) in three areas: the sidebar, the
# tab names, and the input widgets (text areas + text inputs).
_FONT_CSS = """
<style>
section[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p,
section[data-testid="stSidebar"] label p,
section[data-testid="stSidebar"] label { font-size: 18px; }

.stTabs [data-baseweb="tab"] [data-testid="stMarkdownContainer"] p,
.stTabs [data-baseweb="tab"] { font-size: 18px; }

[data-testid="stTextArea"] textarea,
[data-testid="stTextInput"] input { font-size: 18px; }

.stButton button, .stButton button p,
.stDownloadButton button, .stDownloadButton button p,
[data-testid="stCheckbox"] [data-testid="stMarkdownContainer"] p { font-size: 18px; }

/* Inputs-tab field labels ("Search profile", "Target entity name", …) +4px. */
.st-key-inputs_panel [data-testid="stWidgetLabel"] p { font-size: 18px; }

/* Inputs-tab expander header ("Advanced users: edit search prompts directly"). */
.st-key-inputs_panel [data-testid="stExpander"] summary p { font-size: 18px; }

/* Keep the help "?" icon right next to the label text. The label is a flex row
   whose text span expands to full width, pushing the icon to the far edge (seen
   on selectbox "Run folder"/"Search profile" and text_input "Known aliases").
   Shrink the label to its content width so the icon must sit beside the text. */
[data-testid="stWidgetLabel"] {
    width: fit-content !important;
    max-width: 100% !important;
    justify-content: flex-start !important;
    gap: 0.4rem !important;
}
[data-testid="stWidgetLabel"] > span:first-child { flex: 0 1 auto !important; }
</style>
"""


def _inject_css() -> None:
    st.markdown(_FONT_CSS, unsafe_allow_html=True)


def main() -> None:
    _inject_css()
    run = sidebar()
    provider = st.session_state.get("provider", "openai")
    serp_provider = st.session_state.get("serp_provider", "dataforseo")

    if run is None:
        st.title("Infoflow control panel")
        st.write(
            "Create or select a **run folder** in the sidebar to begin. "
            "Each run folder holds your `seed.txt` and `search_profile.yml` and "
            "receives every generated file."
        )
        return

    # Blank heading (non-breaking space) keeps the original vertical spacing so
    # the rest of the page does not shift up now that the title text is removed.
    st.title(" ")
    problems = run.validate()
    st.caption(f"📂 {run.name}")
    if problems:
        st.warning("Inputs incomplete — see the Inputs tab.")

    tab_inputs, tab_run, tab_outputs = st.tabs(["📝 Inputs", "▶️ Run", "📄 Outputs"])
    with tab_inputs:
        inputs_tab(run)
    with tab_run:
        run_tab(run, provider, serp_provider)
    with tab_outputs:
        outputs_tab(run)


if __name__ == "__main__":
    main()

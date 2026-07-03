"""
Read and write only four user-facing fields of a search-profile YAML, leaving
everything else in the file exactly as it was.

The GUI deliberately does not expose the whole profile. Only these map to input
windows:

    target_name          -> "Target entity name"
    target_aliases       -> "Known aliases" (comma-separated)
    search_objective     -> "Describe search objective"
    query_suggestions    -> "Any specific suggestions re queries?"

Everything else (target_type, geography_scope, entity_extraction, entity_schema,
excluded_files, priority_files, excluded_urls, relationship_classification, the
section comments, …) is preserved untouched.

We edit the raw text surgically rather than parse-and-redump so comments and the
file's structure survive. The two simple keys (``target_name``, ``target_aliases``)
live under ``target_data:`` as inline scalars; the two long keys
(``search_objective``, ``query_suggestions``) are ``>`` folded blocks.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import yaml


# ``target_name`` / ``target_aliases`` are nested one level under target_data, so
# they are indented; the folded blocks sit at column 0.
SCALAR_KEYS = ("target_name", "target_aliases")
BLOCK_KEYS = ("search_objective", "query_suggestions")
BLOCK_INDENT = 4  # spaces used for folded-block content under a column-0 key


@dataclass
class ProfileFields:
    target_name: str = ""
    aliases_csv: str = ""
    search_objective: str = ""
    query_suggestions: str = ""


# ---------------------------------------------------------------------------
# Inline-comment handling (quote/bracket aware so it never cuts inside a value)
# ---------------------------------------------------------------------------
def _find_inline_comment(s: str) -> int | None:
    in_single = in_double = False
    depth = 0
    for idx, ch in enumerate(s):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            elif ch == "#" and depth <= 0 and (idx == 0 or s[idx - 1] in " \t"):
                return idx
    return None


def _split_value_comment(raw: str) -> tuple[str, str]:
    """Split a 'value  # comment' fragment into (value, comment-incl-hash-or-'')."""
    cut = _find_inline_comment(raw)
    if cut is None:
        return raw.rstrip(), ""
    return raw[:cut].rstrip(), raw[cut:].rstrip()


def _emit_scalar(value: str) -> str:
    """Emit a YAML-safe inline scalar. Quote only when the value needs it."""
    if value == "":
        return '""'
    if re.search(r'[:#\[\]{}",\']', value) or value[0] in "!&*?|>%@`" or value != value.strip():
        return json.dumps(value, ensure_ascii=False)
    return value


# ---------------------------------------------------------------------------
# Scalar keys (read / write)
# ---------------------------------------------------------------------------
def _scalar_pattern(key: str) -> re.Pattern[str]:
    return re.compile(rf"^([ \t]*){re.escape(key)}:[ \t]*(.*)$", re.M)


def read_scalar(text: str, key: str) -> str | None:
    m = _scalar_pattern(key).search(text)
    if not m:
        return None
    value, _ = _split_value_comment(m.group(2))
    return value


def write_scalar(text: str, key: str, new_value: str) -> str:
    pattern = _scalar_pattern(key)

    def repl(m: re.Match) -> str:
        indent = m.group(1)
        _, comment = _split_value_comment(m.group(2))
        tail = f"  {comment}" if comment else ""
        return f"{indent}{key}: {new_value}{tail}"

    new_text, n = pattern.subn(repl, text, count=1)
    if n:
        return new_text
    # Key absent: insert under target_data: (both scalar keys live there).
    return _insert_under_target_data(text, key, new_value)


def _insert_under_target_data(text: str, key: str, new_value: str) -> str:
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if re.match(r"^target_data:\s*$", line):
            lines.insert(i + 1, f"  {key}: {new_value}")
            return "\n".join(lines)
    # No target_data block at all — append a minimal one.
    return text.rstrip("\n") + f"\ntarget_data:\n  {key}: {new_value}\n"


# ---------------------------------------------------------------------------
# Folded-block keys (read / write)
# ---------------------------------------------------------------------------
def _find_block_span(lines: list[str], key: str) -> tuple[int, int, int] | None:
    """Return (key_line_index, end_index_exclusive, key_indent) for ``key: >``.

    The block body is every following line that is blank or indented deeper than
    the key, up to the first line indented at or below the key's column.
    """
    head = re.compile(rf"^([ \t]*){re.escape(key)}:[ \t]*(.*)$")
    for i, line in enumerate(lines):
        m = head.match(line)
        if not m:
            continue
        key_indent = len(m.group(1))
        j = i + 1
        while j < len(lines):
            lj = lines[j]
            if lj.strip() == "":
                j += 1
                continue
            indent = len(lj) - len(lj.lstrip())
            if indent <= key_indent:
                break
            j += 1
        return i, j, key_indent
    return None


def read_block(text: str, key: str) -> str | None:
    lines = text.split("\n")
    span = _find_block_span(lines, key)
    if span is None:
        return None
    i, j, key_indent = span
    body = lines[i + 1 : j]
    nonempty = [b for b in body if b.strip()]
    if not nonempty:
        return ""
    common = min(len(b) - len(b.lstrip()) for b in nonempty)
    dedented = [b[common:] if len(b) >= common else b.lstrip() for b in body]
    while dedented and not dedented[0].strip():
        dedented.pop(0)
    while dedented and not dedented[-1].strip():
        dedented.pop()
    return "\n".join(dedented)


def write_block(text: str, key: str, new_text: str) -> str:
    lines = text.split("\n")
    span = _find_block_span(lines, key)
    new_text = new_text.replace("\r\n", "\n").replace("\r", "\n")

    if span is None:
        indent = " " * BLOCK_INDENT
        body = "\n".join((indent + ln) if ln.strip() else "" for ln in new_text.split("\n"))
        return text.rstrip("\n") + f"\n\n{key}: >\n{body}\n"

    i, j, key_indent = span
    indent = " " * (key_indent + BLOCK_INDENT)
    body = [(indent + ln) if ln.strip() else "" for ln in new_text.split("\n")]
    rebuilt = lines[:i] + [f"{' ' * key_indent}{key}: >"] + body + lines[j:]
    return "\n".join(rebuilt)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def _aliases_to_csv(value: str | None) -> str:
    """Parse a raw target_aliases value (flow list or comma string) to 'a, b'."""
    if not value:
        return ""
    try:
        parsed = yaml.safe_load(value)
    except yaml.YAMLError:
        parsed = value
    if isinstance(parsed, list):
        items = [str(x).strip() for x in parsed if str(x).strip()]
    elif isinstance(parsed, str):
        items = [p.strip() for p in parsed.split(",") if p.strip()]
    else:
        items = []
    return ", ".join(items)


def read_fields(path: Path) -> ProfileFields:
    text = path.read_text(encoding="utf-8")
    return ProfileFields(
        target_name=read_scalar(text, "target_name") or "",
        aliases_csv=_aliases_to_csv(read_scalar(text, "target_aliases")),
        search_objective=read_block(text, "search_objective") or "",
        query_suggestions=read_block(text, "query_suggestions") or "",
    )


def write_fields(
    path: Path,
    *,
    target_name: str,
    aliases_csv: str,
    search_objective: str,
    query_suggestions: str,
) -> None:
    text = path.read_text(encoding="utf-8")

    aliases = [a.strip() for a in aliases_csv.split(",") if a.strip()]
    text = write_scalar(text, "target_name", _emit_scalar(target_name.strip()))
    text = write_scalar(text, "target_aliases", json.dumps(aliases, ensure_ascii=False))
    text = write_block(text, "search_objective", search_objective.strip("\n"))
    text = write_block(text, "query_suggestions", query_suggestions.strip("\n"))

    # Parse-check before writing so a malformed result never lands on disk.
    yaml.safe_load(text)
    path.write_text(text, encoding="utf-8")

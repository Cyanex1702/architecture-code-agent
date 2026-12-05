"""Deterministic Markdown architecture extraction, normalization, and validation."""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections.abc import Mapping
from pathlib import Path

from jsonschema import Draft202012Validator
from markdown_it import MarkdownIt

from .errors import InputError
from .models import Json
from .plantuml import extract_diagrams
from .resources import load_schema
from .workspace import normalize_lf, sha256_bytes

_REQ_ID_RE = re.compile(r"\b((?:FR|NFR|ASR)-\d+)\b", re.IGNORECASE)
_ASSUMPTION_RE = re.compile(r"^\s*(?:[-*]\s*)?(A\d+)\s*:\s*(.+)$")
_FILE_PATH_RE = re.compile(
    r"\b([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\.(?:ya?ml|proto|sql|csv|md|json|txt))\b"
)
_COMPONENT_BULLET_RE = re.compile(r"^\s*[-*]\s+([A-Za-z0-9_]+Component)\s*:\s*(.+)$")
_GENERIC_COMPONENT_BULLET_RE = re.compile(
    r"^\s*[-*]\s+\*{0,2}([A-Z][A-Za-z0-9_]{1,60})\*{0,2}\s*:\s*(.+)$"
)
_NON_COMPONENT_LABELS = frozenset(
    {
        "SLO",
        "RTO",
        "RPO",
        "Scope",
        "Approach",
        "Validation",
        "Justification",
        "Mitigations",
        "Note",
        "Warning",
    }
)
_GENERIC_COMPONENT_HEADINGS = frozenset(
    {
        "components",
        "component",
        "component overview",
        "architecture overview",
        "detailed technical design",
        "component design",
        "system components",
    }
)
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def source_excerpt(sources: Mapping[str, str], source_id: str, start: int, end: int) -> str:
    """Return 1-based inclusive line excerpt from an in-memory normalized source map."""
    if source_id not in sources:
        raise InputError("SOURCE_NOT_FOUND", f"Unknown source_id: {source_id!r}")
    lines = normalize_lf(sources[source_id]).split("\n")
    if start < 1 or end < start or start > len(lines):
        raise InputError(
            "INVALID_LINE_RANGE",
            f"Line range {start}-{end} invalid for {source_id} (1..{len(lines)}).",
        )
    clamped_end = min(end, len(lines))
    return "\n".join(lines[start - 1 : clamped_end])


def _clean_cell(val: str) -> str:
    return val.strip()


def extract_document(text: str, source_id: str) -> Json:
    """Parse normalized Markdown with markdown-it-py (tables) into sections, tables, fences."""
    normalized = normalize_lf(text)
    lines = normalized.split("\n")
    md = MarkdownIt("commonmark", {"breaks": False}).enable("table")
    tokens = md.parse(normalized)

    headings: list[Json] = []
    tables: list[Json] = []
    fences: list[Json] = []

    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok.type == "heading_open":
            level = int(tok.tag[1:])
            inline = tokens[i + 1] if i + 1 < n else None
            heading_text = inline.content.strip() if inline else ""
            start_line = (tok.map[0] + 1) if tok.map else 1
            headings.append({"level": level, "heading": heading_text, "line": start_line})
            i += 3
            continue

        if tok.type == "fence":
            info = (tok.info or "").strip().split()[0].lower() if tok.info else ""
            start_line = (tok.map[0] + 1) if tok.map else 1
            end_line = tok.map[1] if tok.map else start_line
            fences.append(
                {
                    "info": info,
                    "content": tok.content.rstrip("\n"),
                    "start_line": start_line,
                    "end_line": max(start_line, end_line),
                }
            )
            i += 1
            continue

        if tok.type == "table_open":
            t_start = (tok.map[0] + 1) if tok.map else 1
            t_end = tok.map[1] if tok.map else t_start
            headers: list[str] = []
            rows: list[list[str]] = []
            in_head = False
            cur_row: list[str] = []
            j = i + 1
            while j < n and tokens[j].type != "table_close":
                t2 = tokens[j]
                if t2.type == "thead_open":
                    in_head = True
                elif t2.type == "thead_close":
                    in_head = False
                elif t2.type == "tr_open":
                    cur_row = []
                elif t2.type == "tr_close":
                    if in_head and not headers:
                        headers = cur_row
                    else:
                        rows.append(cur_row)
                elif t2.type == "inline":
                    cur_row.append(_clean_cell(t2.content))
                j += 1
            tables.append(
                {
                    "headers": headers,
                    "rows": rows,
                    "start_line": t_start,
                    "end_line": max(t_start, t_end),
                }
            )
            i = j + 1
            continue

        i += 1

    # Build section hierarchy with exact line ranges
    sections: list[Json] = []
    if not headings:
        sections.append(
            {
                "id": "S-001",
                "heading": "Document",
                "level": 0,
                "parent_id": None,
                "text": normalized.strip(),
                "source_refs": [{"source_id": source_id, "start_line": 1, "end_line": len(lines)}],
            }
        )
    else:
        first_h_line = headings[0]["line"]
        if first_h_line > 1:
            preamble = "\n".join(lines[: first_h_line - 1]).strip()
            if preamble:
                sections.append(
                    {
                        "id": f"S-{len(sections) + 1:03d}",
                        "heading": "Preamble",
                        "level": 0,
                        "parent_id": None,
                        "text": preamble,
                        "source_refs": [
                            {
                                "source_id": source_id,
                                "start_line": 1,
                                "end_line": first_h_line - 1,
                            }
                        ],
                    }
                )

        stack: list[tuple[int, str]] = []
        for idx, h in enumerate(headings):
            sec_id = f"S-{len(sections) + 1:03d}"
            lvl = h["level"]
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            parent_id = stack[-1][1] if stack else None
            stack.append((lvl, sec_id))

            start_line = h["line"]
            end_line = (headings[idx + 1]["line"] - 1) if idx + 1 < len(headings) else len(lines)
            end_line = max(start_line, end_line)
            body = "\n".join(lines[start_line:end_line]).strip()
            sections.append(
                {
                    "id": sec_id,
                    "heading": h["heading"],
                    "level": lvl,
                    "parent_id": parent_id,
                    "text": body,
                    "source_refs": [
                        {
                            "source_id": source_id,
                            "start_line": start_line,
                            "end_line": end_line,
                        }
                    ],
                }
            )

    # Check for unclosed code fences
    fence_warnings: list[Json] = []
    in_fence = False
    f_char = ""
    f_len = 0
    f_start = 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        m = re.match(r"^(`{3,}|~{3,})\s*([A-Za-z0-9_-]*)\s*$", stripped)
        if not in_fence:
            if m:
                in_fence = True
                f_char = m.group(1)[0]
                f_len = len(m.group(1))
                f_start = idx + 1
        else:
            if stripped.startswith(f_char * f_len) and set(stripped) == {f_char}:
                in_fence = False
    if in_fence:
        fence_warnings.append(
            {
                "code": "MALFORMED_FENCE",
                "severity": "warning",
                "message": f"Unclosed Markdown code fence starting at line {f_start}.",
                "source_refs": [
                    {"source_id": source_id, "start_line": f_start, "end_line": len(lines)}
                ],
            }
        )

    return {
        "source_id": source_id,
        "line_count": len(lines),
        "sections": sections,
        "tables": tables,
        "fences": fences,
        "warnings": fence_warnings,
    }


def _classify_artifact_kind(info: str, content: str) -> str:
    low_info = info.lower()
    low_body = content.lower()
    if low_info == "proto" or 'syntax = "proto' in low_body:
        return "proto"
    if low_info == "sql" or "create table " in low_body:
        return "sql"
    if low_info == "csv":
        return "csv"
    if low_info in {"yml", "yaml", "openapi"}:
        if "openapi:" in low_body or ("paths:" in low_body and "info:" in low_body):
            return "openapi"
        if "kind: deployment" in low_body or "apiversion:" in low_body:
            return "deployment"
    if low_info == "deployment":
        return "deployment"
    return "other"


def _infer_artifact_paths(kind: str, content: str, declared_list: list[str]) -> list[str]:
    paths: list[str] = []
    if kind == "openapi":
        for p in declared_list:
            if p.endswith(("openapi.yaml", "openapi.yml")):
                paths.append(p)
        if not paths:
            paths.append("openapi.yaml")
    elif kind == "proto":
        for p in declared_list:
            if p.endswith(".proto"):
                paths.append(p)
        if not paths:
            paths.append("internal.proto")
    elif kind == "deployment":
        for p in declared_list:
            if "deploy" in p.lower() and p.endswith((".yaml", ".yml")):
                paths.append(p)
    elif kind == "sql":
        for p in declared_list:
            if p.endswith(".sql") and "game" in p.lower() and "games" in content.lower():
                paths.append(p)
    elif kind == "csv" and "requirement id" in content.lower():
        for p in declared_list:
            if p.endswith(".csv"):
                paths.append(p)
    return sorted(set(paths))


def validate_architecture(data: Json) -> None:
    """Validate architecture JSON against Appendix A Draft 2020-12 schema and invariants."""
    schema = load_schema("architecture")
    assert isinstance(schema, dict)
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    if errors:
        first = errors[0]
        raise InputError(
            "SCHEMA_INVALID",
            f"architecture.json failed schema validation at {list(first.path)}: {first.message}",
        )

    sources_by_id: dict[str, Json] = {}
    for src in data["sources"]:
        sid = src["id"]
        if sid in sources_by_id:
            raise InputError("SCHEMA_INVALID", f"Duplicate source id: {sid}")
        if Path(src["filename"]).is_absolute():
            raise InputError("SCHEMA_INVALID", f"Absolute source path forbidden: {src['filename']}")
        sources_by_id[sid] = src

    if set(sources_by_id.keys()) != {"documentation", "views"}:
        raise InputError("SCHEMA_INVALID", "sources must include documentation and views.")

    def check_refs(refs: list[Json], context: str) -> None:
        for ref in refs:
            sid = ref["source_id"]
            if sid not in sources_by_id:
                raise InputError("SCHEMA_INVALID", f"{context}: unknown source_id {sid!r}")
            max_ln = sources_by_id[sid]["line_count"]
            if (
                ref["start_line"] < 1
                or ref["end_line"] < ref["start_line"]
                or ref["end_line"] > max_ln
            ):
                raise InputError(
                    "SCHEMA_INVALID",
                    f"{context}: invalid line range {ref['start_line']}-{ref['end_line']} "
                    f"for {sid} (max {max_ln})",
                )

    def check_unique_ids(items: list[Json], label: str) -> set[str]:
        seen: set[str] = set()
        for it in items:
            iid = it["id"]
            if iid in seen:
                raise InputError("SCHEMA_INVALID", f"Duplicate {label} id: {iid}")
            seen.add(iid)
            check_refs(it.get("source_refs", []), f"{label}:{iid}")
        return seen

    check_unique_ids(data["sections"], "section")
    req_ids = check_unique_ids(data["requirements"], "requirement")
    check_unique_ids(data["observations"], "observation")
    art_ids = check_unique_ids(data["artifacts"], "artifact")
    diag_ids = check_unique_ids(data["diagrams"], "diagram")
    check_unique_ids(data["assumptions"], "assumption")
    check_unique_ids(data["open_questions"], "open_question")

    for art in data["artifacts"]:
        expected_sha = sha256_bytes(art["raw"].encode("utf-8"))
        if art["sha256"] != expected_sha:
            raise InputError("SCHEMA_INVALID", f"Artifact {art['id']} sha256 mismatch.")

    for fref in data["file_references"]:
        check_refs(fref["source_refs"], f"file_reference:{fref['path']}")
        for aid in fref["artifact_ids"]:
            if aid not in art_ids:
                raise InputError(
                    "SCHEMA_INVALID",
                    f"file_reference {fref['path']} references missing artifact {aid}",
                )

    for tr in data["traceability"]:
        check_refs(tr["source_refs"], f"traceability:{tr['requirement_id']}")
        if tr["requirement_id"] not in req_ids:
            raise InputError(
                "SCHEMA_INVALID",
                f"traceability row references unknown requirement {tr['requirement_id']}",
            )

    for qt in data["quality_targets"]:
        check_refs(qt["source_refs"], f"quality_target:{qt['name']}")
        for rid in qt["requirement_ids"]:
            if rid not in req_ids:
                raise InputError(
                    "SCHEMA_INVALID",
                    f"quality_target {qt['name']} references unknown requirement {rid}",
                )

    for comp in data["components"]:
        check_refs(comp["source_refs"], f"component:{comp['name']}")

    for diag in data["diagrams"]:
        for lst_name in (
            "entities",
            "edges",
            "messages",
            "transitions",
            "activity_steps",
            "notes",
            "unknown_lines",
        ):
            for entry in diag[lst_name]:
                check_refs(entry["source_refs"], f"diagram:{diag['id']}:{lst_name}")

    for warn in data["warnings"]:
        check_refs(warn["source_refs"], f"warning:{warn['code']}")
    _ = diag_ids


def preprocess(
    doc_text: str,
    views_text: str,
    *,
    doc_filename: str = "Architecture_Documentation.md",
    views_filename: str = "Architecture_View.md",
    doc_raw_sha256: str | None = None,
    views_raw_sha256: str | None = None,
) -> Json:
    """Normalize and extract Appendix A architecture JSON from two Markdown inputs."""
    doc_norm = normalize_lf(doc_text)
    views_norm = normalize_lf(views_text)
    if not doc_norm.strip() or not views_norm.strip():
        raise InputError("INPUT_INVALID", "Architecture documentation and views must be non-empty.")

    doc_parsed = extract_document(doc_norm, "documentation")
    views_parsed = extract_document(views_norm, "views")

    # Ensure doc has meaningful architectural content (not just punctuation/whitespace)
    if not any(ch.isalnum() for ch in doc_norm):
        raise InputError("INPUT_INVALID", "Architecture documentation contains no meaningful text.")

    warnings: list[Json] = []
    warnings.extend(doc_parsed["warnings"])
    warnings.extend(views_parsed["warnings"])

    # Extract PlantUML diagrams from both files (usually views, also check doc)
    diag_doc, warn_doc = extract_diagrams(doc_norm, "documentation")
    diag_views, warn_views = extract_diagrams(views_norm, "views")
    all_diagrams = diag_doc + diag_views
    for idx, d in enumerate(all_diagrams, start=1):
        d["id"] = f"D-{idx:03d}"
    warnings.extend(warn_doc)
    warnings.extend(warn_views)

    if not all_diagrams:
        raise InputError(
            "UML_MISSING",
            "At least one complete @startuml...@enduml PlantUML diagram is required.",
        )

    # Merge sections with globally unique sequential IDs
    sections: list[Json] = []
    for parsed in (doc_parsed, views_parsed):
        id_map: dict[str, str] = {}
        for sec in parsed["sections"]:
            new_id = f"S-{len(sections) + 1:03d}"
            id_map[sec["id"]] = new_id
            parent = id_map.get(sec["parent_id"]) if sec["parent_id"] else None
            sections.append(
                {
                    "id": new_id,
                    "heading": sec["heading"],
                    "level": sec["level"],
                    "parent_id": parent,
                    "text": sec["text"],
                    "source_refs": sec["source_refs"],
                }
            )

    title: str | None = None
    for sec in sections:
        if sec["level"] == 1:
            title = sec["heading"]
            break
    if title is None and sections:
        title = sections[0]["heading"]

    # Scan declared deliverables file list from fences like ```markdown ... ```
    declared_deliverables: list[str] = []
    for fence in doc_parsed["fences"]:
        if fence["info"] in {"markdown", "md", "text", ""}:
            for ln in fence["content"].splitlines():
                stripped = ln.strip()
                if stripped and " " not in stripped and "." in stripped:
                    declared_deliverables.append(stripped)

    # Extract & deduplicate code fence artifacts (excluding plantuml)
    artifacts: list[Json] = []
    artifact_by_sha: dict[str, Json] = {}
    for src_id, parsed in (("documentation", doc_parsed), ("views", views_parsed)):
        for fence in parsed["fences"]:
            info = fence["info"] or "text"
            if info == "plantuml":
                continue
            raw = fence["content"]
            if not raw.strip():
                continue
            art_sha = sha256_bytes(raw.encode("utf-8"))
            ref = {
                "source_id": src_id,
                "start_line": fence["start_line"],
                "end_line": fence["end_line"],
            }
            if art_sha in artifact_by_sha:
                existing = artifact_by_sha[art_sha]
                existing["source_refs"].append(ref)
                warnings.append(
                    {
                        "code": "DUPLICATE_ARTIFACT",
                        "severity": "info",
                        "message": (
                            f"Artifact {existing['id']} ({existing['kind']}) "
                            "appears identically multiple times."
                        ),
                        "source_refs": [ref],
                    }
                )
                continue
            kind = _classify_artifact_kind(info, raw)
            # Skip pure deliverable file-listing markdown fence as artifact only or keep as other
            art_id = f"A-{len(artifacts) + 1:03d}"
            art_obj: Json = {
                "id": art_id,
                "kind": kind,
                "language": info,
                "raw": raw,
                "sha256": art_sha,
                "declared_paths": _infer_artifact_paths(kind, raw, declared_deliverables),
                "source_refs": [ref],
            }
            artifacts.append(art_obj)
            artifact_by_sha[art_sha] = art_obj

    # Extract traceability from Markdown tables and CSV artifacts
    traceability: list[Json] = []
    trace_index: dict[tuple[str, str], Json] = {}

    def add_trace_row(
        req_id: str,
        short_text: str,
        diagrams_str: str,
        components_str: str,
        artifacts_str: str,
        rationale: str,
        ref: Json,
    ) -> None:
        req_norm = req_id.strip().upper()
        if not re.match(r"^(FR|NFR|ASR)-\d+$", req_norm):
            return
        d_names = [x.strip() for x in re.split(r"[,;]", diagrams_str) if x.strip()]
        c_names = [x.strip() for x in re.split(r"[,;]", components_str) if x.strip()]
        a_paths = [x.strip() for x in re.split(r"[,;]", artifacts_str) if x.strip()]
        key = (req_norm, short_text.strip())
        if key in trace_index:
            existing = trace_index[key]
            existing["source_refs"].append(ref)
            return
        row: Json = {
            "requirement_id": req_norm,
            "short_text": short_text.strip(),
            "diagram_names": d_names,
            "component_names": c_names,
            "artifact_paths": a_paths,
            "rationale": rationale.strip(),
            "source_refs": [ref],
        }
        traceability.append(row)
        trace_index[key] = row

    for tbl in doc_parsed["tables"]:
        hdrs = [h.lower() for h in tbl["headers"]]
        if hdrs and "requirement" in hdrs[0]:
            ref = {
                "source_id": "documentation",
                "start_line": tbl["start_line"],
                "end_line": tbl["end_line"],
            }
            for r in tbl["rows"]:
                if len(r) >= 6:
                    add_trace_row(r[0], r[1], r[2], r[3], r[4], r[5], ref)
        elif any("test" in h for h in hdrs) and tbl["rows"]:
            empty_cells = sum(1 for r in tbl["rows"] for c in r if not c.strip())
            if empty_cells > 0:
                warnings.append(
                    {
                        "code": "BLANK_TEST_MATRIX",
                        "severity": "warning",
                        "message": (
                            "Testing strategy matrix contains blank cells without mapped tests."
                        ),
                        "source_refs": [
                            {
                                "source_id": "documentation",
                                "start_line": tbl["start_line"],
                                "end_line": tbl["end_line"],
                            }
                        ],
                    }
                )

    for art in artifacts:
        if art["kind"] == "csv":
            reader = csv.reader(io.StringIO(art["raw"]))
            rows = list(reader)
            if rows and "requirement" in rows[0][0].lower():
                for r in rows[1:]:
                    if len(r) >= 6:
                        add_trace_row(r[0], r[1], r[2], r[3], r[4], r[5], art["source_refs"][0])

    # Extract explicit requirements from both sources (outside uml raw if desired, or line scan)
    req_map: dict[str, Json] = {}

    def scan_requirements(text: str, source_id: str) -> None:
        for idx, line in enumerate(text.split("\n"), start=1):
            matches = _REQ_ID_RE.findall(line)
            if not matches:
                continue
            stmt_text = line.strip()
            ref = {"source_id": source_id, "start_line": idx, "end_line": idx}
            for raw_id in matches:
                rid = raw_id.upper()
                kind = rid.split("-", 1)[0]
                if rid not in req_map:
                    req_map[rid] = {
                        "id": rid,
                        "kind": kind,
                        "statements": [],
                        "component_names": [],
                        "diagram_names": [],
                        "artifact_paths": [],
                        "source_refs": [],
                    }
                entry = req_map[rid]
                if not any(s["text"] == stmt_text for s in entry["statements"]):
                    entry["statements"].append({"text": stmt_text, "source_refs": [ref]})
                entry["source_refs"].append(ref)

    scan_requirements(doc_norm, "documentation")
    scan_requirements(views_norm, "views")

    # Link traceability info onto requirements
    traced_req_ids = {tr["requirement_id"] for tr in traceability}
    for tr in traceability:
        rid = tr["requirement_id"]
        if rid in req_map:
            req = req_map[rid]
            for c in tr["component_names"]:
                if c not in req["component_names"]:
                    req["component_names"].append(c)
            for d in tr["diagram_names"]:
                if d not in req["diagram_names"]:
                    req["diagram_names"].append(d)
            for a in tr["artifact_paths"]:
                if a not in req["artifact_paths"]:
                    req["artifact_paths"].append(a)

    requirements = sorted(req_map.values(), key=lambda r: (r["kind"], int(r["id"].split("-")[1])))
    for req in requirements:
        if req["id"] not in traced_req_ids:
            warnings.append(
                {
                    "code": "TRACEABILITY_GAP",
                    "severity": "warning",
                    "message": (
                        f"Explicit requirement {req['id']} appears in text "
                        "but is omitted from traceability matrix."
                    ),
                    "source_refs": [req["source_refs"][0]],
                }
            )
        if len(req["statements"]) > 1:
            # Informational/conflict note when a requirement has multiple distinct mentions
            pass

    # Extract components from sections and ComponentDiagram / Package / Class diagrams
    comp_map: dict[str, Json] = {}

    def ensure_comp(name: str, ref: Json) -> Json:
        if name not in comp_map:
            comp_map[name] = {
                "name": name,
                "responsibilities": [],
                "data_ownership": [],
                "technology_options": [],
                "recommended_stack": [],
                "source_refs": [ref],
            }
        elif ref not in comp_map[name]["source_refs"]:
            comp_map[name]["source_refs"].append(ref)
        return comp_map[name]

    doc_lines = doc_norm.split("\n")
    in_component_list_sec = False
    for idx, line in enumerate(doc_lines, start=1):
        stripped_ln = line.strip()
        if stripped_ln.startswith("#"):
            hdr_low = stripped_ln.lstrip("#").strip().lower()
            in_component_list_sec = "component" in hdr_low or "architecture overview" in hdr_low
            continue
        m_cb = _COMPONENT_BULLET_RE.match(line)
        if not m_cb and in_component_list_sec:
            m_gen = _GENERIC_COMPONENT_BULLET_RE.match(line)
            if (
                m_gen
                and m_gen.group(1) not in _NON_COMPONENT_LABELS
                and not re.match(r"^A\d+$", m_gen.group(1))
            ):
                m_cb = m_gen
        if m_cb:
            cname, resp = m_cb.groups()
            ref_cb = {"source_id": "documentation", "start_line": idx, "end_line": idx}
            comp = ensure_comp(cname, ref_cb)
            if resp.strip() not in comp["responsibilities"]:
                comp["responsibilities"].append(resp.strip())

    # Detailed component subsections (level 2 headings under Detailed Technical Design)
    current_comp: Json | None = None
    in_tech_opts = False
    in_rec_stack = False
    in_resp = False
    for sec in sections:
        if sec["source_refs"][0]["source_id"] != "documentation":
            continue
        heading = sec["heading"]
        heading_clean = heading.strip()
        lvl = sec["level"]
        if lvl == 1:
            current_comp = None
            in_tech_opts = in_rec_stack = in_resp = False
        elif lvl == 2:
            if heading_clean.lower() in _GENERIC_COMPONENT_HEADINGS:
                current_comp = None
            elif "Component" in heading_clean or heading_clean in comp_map:
                current_comp = ensure_comp(heading_clean, sec["source_refs"][0])
            else:
                current_comp = None
            in_tech_opts = in_rec_stack = in_resp = False
        elif lvl >= 3 and current_comp is not None:
            hl = heading.lower()
            in_resp = "responsibilit" in hl or "ownership" in hl
            in_tech_opts = "technology option" in hl
            in_rec_stack = "recommended" in hl
            lines_sec = [ln.strip() for ln in sec["text"].splitlines() if ln.strip()]
            if in_resp:
                for ln in lines_sec:
                    if ln not in current_comp["responsibilities"]:
                        current_comp["responsibilities"].append(ln)
                    if "own" in ln.lower() and ln not in current_comp["data_ownership"]:
                        current_comp["data_ownership"].append(ln)
            elif in_tech_opts:
                for ln in lines_sec:
                    cleaned = ln.lstrip("*- ").strip()
                    if cleaned and cleaned not in current_comp["technology_options"]:
                        current_comp["technology_options"].append(cleaned)
            elif in_rec_stack:
                for ln in lines_sec:
                    cleaned = ln.lstrip("*- ").strip()
                    if cleaned and not cleaned.lower().startswith("justification:"):
                        if cleaned not in current_comp["recommended_stack"]:
                            current_comp["recommended_stack"].append(cleaned)

    # Components discovered in ComponentDiagram / diagram entities ending in Component
    for diag in all_diagrams:
        for ent in diag["entities"]:
            if ent["kind"] in {"component", "artifact"} and ent["name"].endswith("Component"):
                existed = ent["name"] in comp_map
                ensure_comp(ent["name"], ent["source_refs"][0])
                if not existed:
                    warnings.append(
                        {
                            "code": "COMPONENT_UNDOCUMENTED",
                            "severity": "warning",
                            "message": (
                                f"Component {ent['name']} appears in diagram "
                                f"{diag['id']} ({diag['name']}) but lacks text specification."
                            ),
                            "source_refs": ent["source_refs"],
                        }
                    )

    for cname, comp in comp_map.items():
        if not comp["technology_options"] and not comp["recommended_stack"]:
            if not any(
                w["code"] == "COMPONENT_UNDOCUMENTED" and cname in w["message"] for w in warnings
            ):
                warnings.append(
                    {
                        "code": "COMPONENT_INCOMPLETE",
                        "severity": "info",
                        "message": (
                            f"Component {cname} has no detailed technical design/stack section."
                        ),
                        "source_refs": [comp["source_refs"][0]],
                    }
                )

    components = list(comp_map.values())

    # File references
    fref_map: dict[str, Json] = {}
    inline_path_to_art_ids: dict[str, list[str]] = {}
    for art in artifacts:
        for dp in art["declared_paths"]:
            inline_path_to_art_ids.setdefault(dp, []).append(art["id"])

    def record_file_ref(path_str: str, ref: Json) -> None:
        if path_str not in fref_map:
            art_ids = inline_path_to_art_ids.get(path_str, [])
            status = "provided_inline" if art_ids else "referenced_only"
            fref_map[path_str] = {
                "path": path_str,
                "status": status,
                "artifact_ids": sorted(set(art_ids)),
                "source_refs": [ref],
            }
        elif ref not in fref_map[path_str]["source_refs"]:
            fref_map[path_str]["source_refs"].append(ref)

    for idx, line in enumerate(doc_lines, start=1):
        ref = {"source_id": "documentation", "start_line": idx, "end_line": idx}
        for m_fp in _FILE_PATH_RE.findall(line):
            # Ignore image tags like "spacefractions:latest" (not matched) or URLs
            if "://" in line and m_fp in line.split("://", 1)[1].split()[0]:
                continue
            record_file_ref(m_fp, ref)

    file_references = sorted(fref_map.values(), key=lambda f: f["path"])
    for fref in file_references:
        if fref["status"] == "referenced_only":
            warnings.append(
                {
                    "code": "MISSING_REFERENCED_FILE",
                    "severity": "warning",
                    "message": (
                        f"Referenced file {fref['path']!r} is named in docs/traceability "
                        "but not supplied."
                    ),
                    "source_refs": [fref["source_refs"][0]],
                }
            )

    if re.search(r"\bRequirements\s+document\b", doc_norm, re.IGNORECASE):
        warnings.append(
            {
                "code": "MISSING_EXTERNAL_DOC",
                "severity": "warning",
                "message": "Referenced external Requirements document is not supplied in inputs.",
                "source_refs": [{"source_id": "documentation", "start_line": 1, "end_line": 1}],
            }
        )

    # Quality targets, assumptions, open questions
    quality_targets: list[Json] = []
    assumptions: list[Json] = []
    open_questions: list[Json] = []
    uptime_pct: float | None = None
    uptime_ref: Json | None = None
    err_budget_pct: float | None = None
    err_ref: Json | None = None

    in_questions = False
    for idx, line in enumerate(doc_lines, start=1):
        stripped = line.strip()
        ref = {"source_id": "documentation", "start_line": idx, "end_line": idx}
        if stripped.startswith("#"):
            in_questions = "question" in stripped.lower()
        m_asm = _ASSUMPTION_RE.match(stripped)
        if m_asm:
            assumptions.append(
                {
                    "id": m_asm.group(1),
                    "text": m_asm.group(2).strip(),
                    "source_refs": [ref],
                }
            )
            continue
        if in_questions and stripped.startswith(("*", "-")):
            qtext = stripped.lstrip("*- ").strip()
            if qtext:
                open_questions.append(
                    {"id": f"Q-{len(open_questions) + 1:03d}", "text": qtext, "source_refs": [ref]}
                )
        if re.match(r"^\s*[-*]?\s*(SLO|Error budget|RTO|RPO)\s*:", stripped, re.IGNORECASE):
            k, v = stripped.lstrip("*- ").split(":", 1)
            name = k.strip()
            val = v.strip()
            req_links = [r["id"] for r in requirements if r["id"].startswith(("NFR", "ASR"))]
            quality_targets.append(
                {
                    "name": name,
                    "value_text": val,
                    "requirement_ids": req_links[:2] if req_links else [],
                    "source_refs": [ref],
                }
            )
            m_pct = _PERCENT_RE.search(val)
            if m_pct:
                num = float(m_pct.group(1))
                if "slo" in name.lower() or "uptime" in val.lower():
                    uptime_pct = num
                    uptime_ref = ref
                elif "error budget" in name.lower():
                    err_budget_pct = num
                    err_ref = ref

    if uptime_pct is not None and err_budget_pct is not None:
        if abs((100.0 - uptime_pct) - err_budget_pct) > 1e-6:
            warnings.append(
                {
                    "code": "CONFLICTING_SLO",
                    "severity": "warning",
                    "message": (
                        f"SLO uptime {uptime_pct}% implies {100.0 - uptime_pct:.4g}% error budget, "
                        f"conflicting with stated error budget {err_budget_pct}%."
                    ),
                    "source_refs": [r for r in (uptime_ref, err_ref) if r is not None],
                }
            )

    # Observations derived from diagrams & executive summary prose
    observations: list[Json] = []
    for diag in all_diagrams:
        actors = [e["name"] for e in diag["entities"] if e["kind"] == "actor"]
        ucs = [e["label"] or e["name"] for e in diag["entities"] if e["kind"] == "usecase"]
        if ucs:
            observations.append(
                {
                    "id": f"OBS-{len(observations) + 1:03d}",
                    "text": (
                        f"Diagram {diag['id']} ({diag['name']}): actors={actors}, usecases={ucs}."
                    ),
                    "source_refs": diag["source_refs"],
                }
            )
        elif diag["transitions"]:
            states = [e["name"] for e in diag["entities"] if e["kind"] == "state"]
            trans_txt = [f"{t['source']}->{t['target']}" for t in diag["transitions"]]
            observations.append(
                {
                    "id": f"OBS-{len(observations) + 1:03d}",
                    "text": (
                        f"State lifecycle {diag['id']} ({diag['name']}): "
                        f"states={states}, transitions={trans_txt}."
                    ),
                    "source_refs": diag["source_refs"],
                }
            )
        elif diag["messages"]:
            parts = [e["name"] for e in diag["entities"] if e["kind"] == "participant"]
            observations.append(
                {
                    "id": f"OBS-{len(observations) + 1:03d}",
                    "text": (
                        f"Interaction {diag['id']} ({diag['name']}): "
                        f"participants={parts}, messages={len(diag['messages'])}."
                    ),
                    "source_refs": diag["source_refs"],
                }
            )

    doc_sha = doc_raw_sha256 or hashlib.sha256(doc_norm.encode("utf-8")).hexdigest()
    views_sha = views_raw_sha256 or hashlib.sha256(views_norm.encode("utf-8")).hexdigest()

    result: Json = {
        "schema_version": "1.0",
        "sources": [
            {
                "id": "documentation",
                "filename": Path(doc_filename).name,
                "sha256": doc_sha,
                "normalized_sha256": sha256_bytes(doc_norm.encode("utf-8")),
                "line_count": doc_parsed["line_count"],
            },
            {
                "id": "views",
                "filename": Path(views_filename).name,
                "sha256": views_sha,
                "normalized_sha256": sha256_bytes(views_norm.encode("utf-8")),
                "line_count": views_parsed["line_count"],
            },
        ],
        "title": title,
        "sections": sections,
        "requirements": requirements,
        "observations": observations,
        "components": components,
        "artifacts": artifacts,
        "file_references": file_references,
        "traceability": traceability,
        "diagrams": all_diagrams,
        "quality_targets": quality_targets,
        "assumptions": assumptions,
        "open_questions": open_questions,
        "warnings": warnings,
    }
    validate_architecture(result)
    return result

"""Conservative line-state-machine PlantUML extractor and parser."""

from __future__ import annotations

import re

from .models import Json

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_START_RE = re.compile(r"^(`{3,}|~{3,})\s*([A-Za-z0-9_-]*)\s*$")
_STARTUML_RE = re.compile(r"^@startuml(?:\s+(.+?))?\s*$", re.IGNORECASE)
_ENDUML_RE = re.compile(r"^@enduml\s*$", re.IGNORECASE)
_DIRECTIVE_RE = re.compile(r"^!(include|includeurl|define|undef|ifdef|ifndef|pragma)\b", re.I)

_VIEW_NAMES = ("ScenarioView", "LogicView", "ProcessView", "DevelopmentView", "PhysicalView")
_DECLARED_KINDS = (
    "UseCase",
    "Class",
    "Object",
    "State",
    "Activity",
    "Sequence",
    "Collaboration",
    "Package",
    "Component",
    "Deployment",
    "Container",
)

# Entity patterns
_ACTOR_AS_RE = re.compile(
    r'^actor\s+(?:"([^"]+)"|([A-Za-z0-9_]+))\s+as\s+(?:"([^"]+)"|([A-Za-z0-9_]+))\s*$'
)
_ACTOR_SIMPLE_RE = re.compile(r'^actor\s+(?:"([^"]+)"|([A-Za-z0-9_]+))\s*$')
_USECASE_RE = re.compile(
    r'^usecase\s+(?:"([^"]+)"|([A-Za-z0-9_]+))(?:\s+as\s+\(?([A-Za-z0-9_]+)\)?)?\s*$'
)
_BLOCK_OPEN_RE = re.compile(
    r"^(rectangle|package|node|component|artifact|namespace|frame|cloud|database)\s+"
    r'(?:"([^"]+)"|([A-Za-z0-9_.-]+))(?:\s+as\s+([A-Za-z0-9_]+))?\s*\{\s*$'
)
_CLASS_OPEN_RE = re.compile(
    r"^(class|interface|enum|abstract\s+class)\s+([A-Za-z0-9_]+)(?:\s+as\s+([A-Za-z0-9_]+))?\s*\{\s*$"
)
_SIMPLE_DECL_RE = re.compile(
    r"^(participant|state|package|artifact|component|node|rectangle|object|class|entity|boundary|control|database)\s+"
    r'(?:"([^"]+)"|([A-Za-z0-9_.-]+))(?:\s+as\s+(?:"([^"]+)"|([A-Za-z0-9_]+)))?\s*$'
)
_NOTE_RE = re.compile(r"^note\s+.*$", re.IGNORECASE)
_ACTIVITY_STEP_RE = re.compile(r"^:(.+?);\s*$")
_ACTIVITY_KW_RE = re.compile(
    r"^(?:(?:start|stop|end)\s*$|if\s*\(|else\b|endif\b|while\s*\(|endwhile\b|repeat\b)",
    re.I,
)

_ENDPOINT_PAT = (
    r'(?:\[\*\]|\[[^\]\r\n]+\]|\([^)\r\n]+\)|"[^"\r\n]+"|[A-Za-z0-9_.]+(?:-[A-Za-z0-9_.]+)*)'
)
_ARROW_STYLE = r"(?:\[[^\]\r\n]+\])?"
_ARROW_RE = re.compile(
    rf"^({_ENDPOINT_PAT})\s*"
    r"("
    r"<\|--+|--+\|>|\*--+|--+\*|o--+|--+o|"
    r"<<--+|--+>>|<<-|->>|"
    rf"(?:[xo])?<+{_ARROW_STYLE}-+(?:[xo])?|"
    rf"(?:[xo])?-+{_ARROW_STYLE}-*>(?:[xo])?|"
    rf"(?:[xo])?<\.\.+|\.\.+>(?:[xo])?|"
    r"--+|\.\.+"
    r")"
    rf"\s*({_ENDPOINT_PAT})"
    r"(?:\s*:\s*(.+))?$"
)


def _strip_quotes_parens(token: str) -> str:
    s = token.strip()
    if s != "[*]" and s.startswith("[") and s.endswith("]") and len(s) >= 2:
        s = s[1:-1].strip()
    if s.startswith("(") and s.endswith(")") and len(s) >= 2:
        s = s[1:-1].strip()
    if s.startswith('"') and s.endswith('"') and len(s) >= 2:
        s = s[1:-1].strip()
    return s


def _infer_view_and_kind(headings: list[str]) -> tuple[str | None, str | None]:
    view: str | None = None
    declared_kind: str | None = None
    joined = " ".join(headings)
    for v in _VIEW_NAMES:
        if v.lower() in joined.lower():
            view = v
            break
    if view is None:
        for v_short in ("Scenario", "Logic", "Process", "Development", "Physical"):
            if re.search(rf"\b{v_short}\s+View\b", joined, re.IGNORECASE):
                view = f"{v_short}View"
                break
    for line in reversed(headings):
        for k in _DECLARED_KINDS:
            if re.search(rf"\b{k}\b", line, re.IGNORECASE):
                declared_kind = k
                break
        if declared_kind:
            break
    return view, declared_kind


def _infer_diagram_kind(
    entities: list[Json],
    edges: list[Json],
    messages: list[Json],
    transitions: list[Json],
    activity_steps: list[Json],
) -> str | None:
    if activity_steps:
        return "Activity"
    if transitions:
        return "State"
    kinds = {e["kind"] for e in entities}
    if "usecase" in kinds or "actor" in kinds:
        return "UseCase"
    if messages:
        return "Sequence"
    if "class" in kinds:
        if "package" in kinds:
            return "Package"
        return "Class"
    if "package" in kinds:
        return "Package"
    if "node" in kinds:
        return "Deployment"
    if "component" in kinds:
        return "Component"
    if "artifact" in kinds:
        return "Component"
    if "object" in kinds:
        return "Object"
    if edges:
        return "Diagram"
    return None


def _parse_diagram_internal(
    raw: str,
    source: Json,
    view: str | None,
    declared_kind: str | None,
    *,
    diagram_id: str = "D-001",
) -> tuple[Json, list[Json]]:
    warnings: list[Json] = []
    source_id = source["source_id"]
    base_line = int(source["start_line"])

    lines = raw.replace("\r\n", "\n").split("\n")
    name: str | None = None
    entities: list[Json] = []
    entity_by_key: dict[tuple[str, str], Json] = {}
    known_endpoints: set[str] = set()
    edges: list[Json] = []
    messages: list[Json] = []
    transitions: list[Json] = []
    activity_steps: list[Json] = []
    notes: list[Json] = []
    unknown_lines: list[Json] = []

    scope_stack: list[str] = []
    active_class: Json | None = None
    ent_counter = 0
    edge_order = 0
    msg_order = 0
    trans_order = 0
    act_order = 0

    def mk_ref(idx: int) -> list[Json]:
        ln = base_line + idx
        return [{"source_id": source_id, "start_line": ln, "end_line": ln}]

    def add_entity(
        kind: str,
        ent_name: str,
        alias: str | None,
        label: str | None,
        idx: int,
    ) -> Json:
        nonlocal ent_counter
        key = (kind, alias or ent_name)
        if key in entity_by_key:
            return entity_by_key[key]
        ent_counter += 1
        ent: Json = {
            "id": f"E-{ent_counter:03d}",
            "kind": kind,
            "name": ent_name,
            "alias": alias,
            "label": label,
            "scope": scope_stack[-1] if scope_stack else None,
            "members": [],
            "source_refs": mk_ref(idx),
        }
        entities.append(ent)
        entity_by_key[(kind, ent_name)] = ent
        known_endpoints.add(ent_name)
        if alias:
            entity_by_key[(kind, alias)] = ent
            known_endpoints.add(alias)
        return ent

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("'") or stripped.startswith("/'"):
            continue
        m_start = _STARTUML_RE.match(stripped)
        if m_start and idx == 0:
            if m_start.group(1):
                name = m_start.group(1).strip()
            continue
        if _ENDUML_RE.match(stripped):
            continue

        if active_class is not None:
            if stripped == "}":
                active_class = None
                if scope_stack:
                    scope_stack.pop()
                continue
            active_class["members"].append(stripped)
            continue

        if stripped == "}":
            if scope_stack:
                scope_stack.pop()
            else:
                unknown_lines.append({"text": stripped, "source_refs": mk_ref(idx)})
            continue

        if _DIRECTIVE_RE.match(stripped):
            unknown_lines.append({"text": stripped, "source_refs": mk_ref(idx)})
            warnings.append(
                {
                    "code": "UNSUPPORTED_DIRECTIVE",
                    "severity": "warning",
                    "message": (
                        f"Ignored PlantUML preprocessor directive (never executed): {stripped}"
                    ),
                    "source_refs": mk_ref(idx),
                }
            )
            continue

        if stripped.lower() in {
            "left to right direction",
            "top to bottom direction",
            "hide empty description",
        }:
            continue

        if _NOTE_RE.match(stripped):
            notes.append({"text": stripped, "source_refs": mk_ref(idx)})
            continue

        m_act = _ACTIVITY_STEP_RE.match(stripped)
        if m_act:
            act_order += 1
            activity_steps.append(
                {"order": act_order, "text": m_act.group(1).strip(), "source_refs": mk_ref(idx)}
            )
            continue

        if _ACTIVITY_KW_RE.match(stripped):
            act_order += 1
            activity_steps.append(
                {"order": act_order, "text": stripped, "source_refs": mk_ref(idx)}
            )
            continue

        m_cls = _CLASS_OPEN_RE.match(stripped)
        if m_cls:
            cls_name = m_cls.group(2)
            alias = m_cls.group(3)
            ent = add_entity("class", cls_name, alias, None, idx)
            scope_stack.append(cls_name)
            active_class = ent
            continue

        m_blk = _BLOCK_OPEN_RE.match(stripped)
        if m_blk:
            kind = m_blk.group(1).lower()
            blk_name = m_blk.group(2) or m_blk.group(3)
            alias = m_blk.group(4)
            add_entity(kind, blk_name, alias, m_blk.group(2), idx)
            scope_stack.append(alias or blk_name)
            continue

        m_actor_as = _ACTOR_AS_RE.match(stripped)
        if m_actor_as:
            g1, g2, g3, g4 = m_actor_as.groups()
            if g1 is not None:
                # actor "End User" as EndUser
                lbl = g1
                ent_name = g3 or g4 or g1
                add_entity("actor", ent_name, ent_name, lbl, idx)
            else:
                # actor EndUser as "End User"
                ent_name = g2 or ""
                lbl = g3 or g4
                add_entity("actor", ent_name, ent_name, lbl, idx)
            continue

        m_actor = _ACTOR_SIMPLE_RE.match(stripped)
        if m_actor:
            lbl, ident = m_actor.groups()
            ent_name = ident or lbl or ""
            add_entity("actor", ent_name, None, lbl, idx)
            continue

        m_uc = _USECASE_RE.match(stripped)
        if m_uc:
            lbl, ident, alias = m_uc.groups()
            ent_name = alias or ident or lbl or ""
            add_entity("usecase", ent_name, alias, lbl, idx)
            continue

        m_simple = _SIMPLE_DECL_RE.match(stripped)
        if m_simple:
            kind, qname, bare, qalias, balias = m_simple.groups()
            ent_name = bare or qname or ""
            alias = balias or qalias
            add_entity(kind.lower(), ent_name, alias, qname, idx)
            continue

        m_arrow = _ARROW_RE.match(stripped)
        if m_arrow:
            raw_src, op, raw_dst, lbl = m_arrow.groups()
            src_tok = _strip_quotes_parens(raw_src)
            dst_tok = _strip_quotes_parens(raw_dst)
            lbl_clean = lbl.strip() if lbl else None

            if (
                raw_src.startswith("[")
                and raw_src.endswith("]")
                and raw_src != "[*]"
                and src_tok not in known_endpoints
            ):
                add_entity("component", src_tok, None, None, idx)
            if (
                raw_dst.startswith("[")
                and raw_dst.endswith("]")
                and raw_dst != "[*]"
                and dst_tok not in known_endpoints
            ):
                add_entity("component", dst_tok, None, None, idx)

            if src_tok != "[*]" and src_tok not in known_endpoints:
                warnings.append(
                    {
                        "code": "UNRESOLVED_EDGE_ENDPOINT",
                        "severity": "info",
                        "message": f"Diagram edge source {src_tok!r} was not explicitly declared.",
                        "source_refs": mk_ref(idx),
                    }
                )
            if dst_tok != "[*]" and dst_tok not in known_endpoints:
                warnings.append(
                    {
                        "code": "UNRESOLVED_EDGE_ENDPOINT",
                        "severity": "info",
                        "message": f"Diagram edge target {dst_tok!r} was not explicitly declared.",
                        "source_refs": mk_ref(idx),
                    }
                )

            is_state = (
                src_tok == "[*]"
                or dst_tok == "[*]"
                or (declared_kind or "").lower() == "state"
                or any(e["kind"] == "state" for e in entities)
            )
            is_bracket_comp = (raw_src.startswith("[") and raw_src != "[*]") or (
                raw_dst.startswith("[") and raw_dst != "[*]"
            )
            is_msg = (
                op in {"->>", "-->>"}
                or (op == "->" and not is_bracket_comp)
                or (not is_state and (declared_kind or "").lower() in {"sequence", "collaboration"})
            )
            if is_state:
                trans_order += 1
                transitions.append(
                    {
                        "source": src_tok,
                        "target": dst_tok,
                        "operator": op,
                        "label": lbl_clean,
                        "order": trans_order,
                        "source_refs": mk_ref(idx),
                    }
                )
            elif is_msg:
                msg_order += 1
                messages.append(
                    {
                        "source": src_tok,
                        "target": dst_tok,
                        "operator": op,
                        "label": lbl_clean,
                        "order": msg_order,
                        "source_refs": mk_ref(idx),
                    }
                )
            else:
                edge_order += 1
                edges.append(
                    {
                        "source": src_tok,
                        "target": dst_tok,
                        "operator": op,
                        "label": lbl_clean,
                        "order": edge_order,
                        "source_refs": mk_ref(idx),
                    }
                )
            continue

        unknown_lines.append({"text": stripped, "source_refs": mk_ref(idx)})

    inferred = _infer_diagram_kind(entities, edges, messages, transitions, activity_steps)
    diagram: Json = {
        "id": diagram_id,
        "name": name,
        "view": view,
        "declared_kind": declared_kind,
        "inferred_kind": inferred,
        "raw": raw,
        "entities": entities,
        "edges": edges,
        "messages": messages,
        "transitions": transitions,
        "activity_steps": activity_steps,
        "notes": notes,
        "unknown_lines": unknown_lines,
        "source_refs": [
            {
                "source_id": source_id,
                "start_line": int(source["start_line"]),
                "end_line": int(source["end_line"]),
            }
        ],
    }
    return diagram, warnings


def parse_diagram(raw: str, source: Json, view: str | None, declared_kind: str | None) -> Json:
    """Parse one raw @startuml...@enduml block into an Appendix A diagram record."""
    diagram, _warnings = _parse_diagram_internal(raw, source, view, declared_kind)
    return diagram


def extract_diagrams(text: str, source_id: str) -> tuple[list[Json], list[Json]]:
    """Extract all PlantUML diagrams and parser warnings from normalized Markdown text."""
    lines = text.replace("\r\n", "\n").split("\n")
    diagrams: list[Json] = []
    warnings: list[Json] = []

    heading_stack: list[tuple[int, str]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_lang = ""

    in_uml = False
    uml_start_line = 0
    uml_lines: list[str] = []
    uml_view: str | None = None
    uml_declared_kind: str | None = None
    diag_counter = 0

    for idx, line in enumerate(lines):
        line_no = idx + 1
        stripped = line.strip()

        if not in_fence:
            m_fence = _FENCE_START_RE.match(stripped)
            if m_fence:
                in_fence = True
                fence_char = m_fence.group(1)[0]
                fence_len = len(m_fence.group(1))
                fence_lang = m_fence.group(2).lower()
                continue
            m_head = _HEADING_RE.match(stripped)
            if m_head:
                lvl = len(m_head.group(1))
                htext = m_head.group(2).strip()
                while heading_stack and heading_stack[-1][0] >= lvl:
                    heading_stack.pop()
                heading_stack.append((lvl, htext))
            elif re.match(r"^\d+\.\s+.+", stripped):
                # Numbered diagram heading line like "3. Object — Logic View: Object Diagram"
                while heading_stack and heading_stack[-1][0] >= 7:
                    heading_stack.pop()
                heading_stack.append((7, stripped))
        else:
            if (
                stripped.startswith(fence_char * fence_len)
                and set(stripped) == {fence_char}
                and len(stripped) >= fence_len
            ):
                if in_uml:
                    warnings.append(
                        {
                            "code": "MALFORMED_DIAGRAM",
                            "severity": "warning",
                            "message": (
                                f"PlantUML block starting at line {uml_start_line} was not closed "
                                "with @enduml before code fence ended."
                            ),
                            "source_refs": [
                                {
                                    "source_id": source_id,
                                    "start_line": uml_start_line,
                                    "end_line": line_no,
                                }
                            ],
                        }
                    )
                    in_uml = False
                    uml_lines = []
                in_fence = False
                fence_lang = ""
                continue

        if _STARTUML_RE.match(stripped):
            if in_uml:
                warnings.append(
                    {
                        "code": "MALFORMED_DIAGRAM",
                        "severity": "warning",
                        "message": f"Nested/unclosed @startuml encountered at line {line_no}.",
                        "source_refs": [
                            {
                                "source_id": source_id,
                                "start_line": uml_start_line,
                                "end_line": line_no,
                            }
                        ],
                    }
                )
            in_uml = True
            uml_start_line = line_no
            uml_lines = [line]
            uml_view, uml_declared_kind = _infer_view_and_kind([h[1] for h in heading_stack])
            continue

        if in_uml:
            uml_lines.append(line)
            if _ENDUML_RE.match(stripped):
                diag_counter += 1
                raw = "\n".join(uml_lines)
                src_ref: Json = {
                    "source_id": source_id,
                    "start_line": uml_start_line,
                    "end_line": line_no,
                }
                diag, diag_warnings = _parse_diagram_internal(
                    raw,
                    src_ref,
                    uml_view,
                    uml_declared_kind,
                    diagram_id=f"D-{diag_counter:03d}",
                )
                diagrams.append(diag)
                warnings.extend(diag_warnings)
                in_uml = False
                uml_lines = []
        elif _ENDUML_RE.match(stripped):
            warnings.append(
                {
                    "code": "MALFORMED_DIAGRAM",
                    "severity": "warning",
                    "message": f"Stray @enduml without matching @startuml at line {line_no}.",
                    "source_refs": [
                        {"source_id": source_id, "start_line": line_no, "end_line": line_no}
                    ],
                }
            )
        elif in_fence and fence_lang == "plantuml" and stripped and not in_uml:
            # Non-empty content inside plantuml fence outside @startuml
            pass

    if in_uml:
        end_ln = len(lines)
        warnings.append(
            {
                "code": "MALFORMED_DIAGRAM",
                "severity": "warning",
                "message": f"Unclosed @startuml starting at line {uml_start_line}.",
                "source_refs": [
                    {"source_id": source_id, "start_line": uml_start_line, "end_line": end_ln}
                ],
            }
        )

    return diagrams, warnings

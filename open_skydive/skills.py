"""Watch-Once -> Zero-Token Compiled Skills & Multi-Anchor Self-Healing Selectors.

Records a verified sequence of actions (from user demonstration or cloud plan),
compiles each UI target into a DPI- and position-independent MultiAnchorSelector
(AutomationId + ControlType + Name + parent + relative window coords + fingerprint),
and replays compiled skills locally at 0 LLM tokens. Escalates cleanly if any
anchor drifts below `min_confidence`.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Mapping

from open_skydive.capabilities import CapabilityGrant, required_capabilities_for_tool
from open_skydive.keys import redact_text

SKILL_SCHEMA_VERSION = 1
_SAFE_SKILL_ID = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,63}$")


def _node_attr(node: Any, key: str, default: Any = None) -> Any:
    if isinstance(node, Mapping):
        return node.get(key, default)
    return getattr(node, key, default)


def _norm(text: str | None) -> str:
    return " ".join((text or "").strip().lower().split())


def compute_patch_hash(rgba_bytes: bytes) -> str:
    """Short non-reversible hash of a 64x64 UI patch for optional drift tie-breaking."""
    return hashlib.sha256(rgba_bytes).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class MultiAnchorSelector:
    """Self-healing UI element selector invariant to window moves and DPI scaling."""

    automation_id: str = ""
    control_type: str = ""
    name: str = ""
    parent_name: str = ""
    window_title_pattern: str = ""
    rel_x: float = 0.5  # [0.0..1.0] inside window rect
    rel_y: float = 0.5  # [0.0..1.0] inside window rect
    fingerprint: str = ""
    patch_hash: str = ""

    @classmethod
    def from_node(
        cls,
        node: Any,
        win_rect: tuple[int, int, int, int],
        *,
        window_title_pattern: str = "",
        patch_hash: str = "",
    ) -> "MultiAnchorSelector":
        wl, wt, wr, wb = win_rect
        ww = max(1, wr - wl)
        wh = max(1, wb - wt)
        nl = int(_node_attr(node, "left", 0))
        nt = int(_node_attr(node, "top", 0))
        nr = int(_node_attr(node, "right", 0))
        nb = int(_node_attr(node, "bottom", 0))
        cx = (nl + nr) * 0.5
        cy = (nt + nb) * 0.5
        return cls(
            automation_id=str(_node_attr(node, "automation_id", "")),
            control_type=str(_node_attr(node, "control_type", "")),
            name=str(_node_attr(node, "name", "")),
            parent_name=str(_node_attr(node, "parent_name", "")),
            window_title_pattern=window_title_pattern,
            rel_x=round(max(0.0, min(1.0, (cx - wl) / ww)), 4),
            rel_y=round(max(0.0, min(1.0, (cy - wt) / wh)), 4),
            fingerprint=str(_node_attr(node, "fingerprint", "")),
            patch_hash=patch_hash,
        )


@dataclass(frozen=True, slots=True)
class AnchorMatch:
    found: bool
    confidence: float
    center_x: int | None
    center_y: int | None
    node: Any | None
    reasons: tuple[str, ...]


def score_candidate(
    selector: MultiAnchorSelector,
    node: Any,
    win_rect: tuple[int, int, int, int],
) -> tuple[float, tuple[str, ...]]:
    """Compute a weighted [0..1] match score using independent UIA + geometric anchors."""
    score = 0.0
    max_weight = 0.0
    reasons: list[str] = []

    sel_aid = _norm(selector.automation_id)
    node_aid = _norm(_node_attr(node, "automation_id", ""))
    if sel_aid:
        max_weight += 0.35
        if node_aid == sel_aid:
            score += 0.35
            reasons.append("automation_id")

    sel_type = _norm(selector.control_type)
    node_type = _norm(_node_attr(node, "control_type", ""))
    if sel_type:
        max_weight += 0.15
        if node_type == sel_type:
            score += 0.15
            reasons.append("control_type")

    sel_name = _norm(selector.name)
    node_name = _norm(_node_attr(node, "name", ""))
    if sel_name:
        max_weight += 0.25
        if node_name == sel_name:
            score += 0.25
            reasons.append("name_exact")
        elif node_name:
            ratio = SequenceMatcher(None, sel_name, node_name).ratio()
            if ratio >= 0.72:
                score += 0.25 * ratio
                reasons.append(f"name_fuzzy:{ratio:.2f}")

    sel_parent = _norm(selector.parent_name)
    node_parent = _norm(_node_attr(node, "parent_name", ""))
    if sel_parent:
        max_weight += 0.10
        if node_parent == sel_parent:
            score += 0.10
            reasons.append("parent")

    sel_fp = str(selector.fingerprint or "").strip()
    node_fp = str(_node_attr(node, "fingerprint", "")).strip()
    if sel_fp:
        max_weight += 0.10
        if node_fp == sel_fp:
            score += 0.10
            reasons.append("fingerprint")

    # Relative geometry anchor (survives window move and uniform DPI scaling).
    wl, wt, wr, wb = win_rect
    ww = max(1, wr - wl)
    wh = max(1, wb - wt)
    nl = int(_node_attr(node, "left", 0))
    nt = int(_node_attr(node, "top", 0))
    nr = int(_node_attr(node, "right", 0))
    nb = int(_node_attr(node, "bottom", 0))
    rel_x = ((nl + nr) * 0.5 - wl) / ww
    rel_y = ((nt + nb) * 0.5 - wt) / wh
    dist = math.hypot(rel_x - selector.rel_x, rel_y - selector.rel_y)
    geom_score = max(0.0, 1.0 - (dist / 0.35))
    geom_weight = 0.05 if max_weight > 0 else 1.0
    max_weight += geom_weight
    if geom_score > 0.2:
        score += geom_weight * geom_score
        reasons.append(f"rel_pos:{geom_score:.2f}")

    normalized = (score / max_weight) if max_weight > 0 else 0.0
    return (round(max(0.0, min(1.0, normalized)), 4), tuple(reasons))


def resolve_anchor(
    selector: MultiAnchorSelector,
    nodes: list[Any],
    win_rect: tuple[int, int, int, int],
    *,
    min_confidence: float = 0.60,
) -> AnchorMatch:
    """Resolve the best matching UIA node for `selector`, or flag drift."""
    best_score = 0.0
    best_node: Any = None
    best_reasons: tuple[str, ...] = ()

    for node in nodes:
        if _node_attr(node, "is_offscreen", False):
            continue
        sc, reasons = score_candidate(selector, node, win_rect)
        if sc > best_score:
            best_score = sc
            best_node = node
            best_reasons = reasons

    if best_node is None or best_score < min_confidence:
        return AnchorMatch(
            found=False,
            confidence=best_score,
            center_x=None,
            center_y=None,
            node=best_node,
            reasons=best_reasons,
        )

    nl = int(_node_attr(best_node, "left", 0))
    nt = int(_node_attr(best_node, "top", 0))
    nr = int(_node_attr(best_node, "right", 0))
    nb = int(_node_attr(best_node, "bottom", 0))
    return AnchorMatch(
        found=True,
        confidence=best_score,
        center_x=int(round((nl + nr) * 0.5)),
        center_y=int(round((nt + nb) * 0.5)),
        node=best_node,
        reasons=best_reasons,
    )


@dataclass(frozen=True, slots=True)
class SkillStep:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    selector: MultiAnchorSelector | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class CompiledSkill:
    skill_id: str
    name: str
    description: str
    capabilities: list[str]
    steps: list[SkillStep]
    schema_version: int = SKILL_SCHEMA_VERSION
    min_confidence: float = 0.60
    created_ms: int = field(default_factory=lambda: int(time.time() * 1000))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CompiledSkill":
        skill_id = str(data["skill_id"])
        if not _SAFE_SKILL_ID.match(skill_id):
            raise ValueError(f"Invalid skill_id {skill_id!r}; use lowercase alnum, '-' or '_'")
        steps: list[SkillStep] = []
        for raw_step in data.get("steps", []):
            raw_sel = raw_step.get("selector")
            sel = MultiAnchorSelector(**raw_sel) if isinstance(raw_sel, Mapping) else None
            steps.append(
                SkillStep(
                    tool=str(raw_step["tool"]),
                    args=dict(raw_step.get("args", {})),
                    selector=sel,
                    note=str(raw_step.get("note", "")),
                )
            )
        return cls(
            skill_id=skill_id,
            name=str(data.get("name", data["skill_id"])),
            description=str(data.get("description", "")),
            capabilities=sorted(set(str(c) for c in data.get("capabilities", []))),
            steps=steps,
            schema_version=int(data.get("schema_version", SKILL_SCHEMA_VERSION)),
            min_confidence=float(data.get("min_confidence", 0.60)),
            created_ms=int(data.get("created_ms", 0)),
        )


def _assert_no_secrets(obj: Any, path: str = "skill") -> None:
    if isinstance(obj, str):
        if redact_text(obj) != obj:
            raise ValueError(f"Secret-shaped value rejected at {path}")
    elif isinstance(obj, Mapping):
        for k, v in obj.items():
            _assert_no_secrets(v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _assert_no_secrets(item, f"{path}[{idx}]")


class SkillRecorder:
    """Watch-Once recorder capturing verified steps and multi-anchor selectors."""

    def __init__(self) -> None:
        self._steps: list[SkillStep] = []

    def record_step(
        self,
        tool: str,
        args: dict[str, Any] | None = None,
        *,
        target_node: Any = None,
        win_rect: tuple[int, int, int, int] | None = None,
        window_title_pattern: str = "",
        patch_rgba: bytes | None = None,
        note: str = "",
    ) -> SkillStep:
        selector: MultiAnchorSelector | None = None
        if target_node is not None and win_rect is not None:
            selector = MultiAnchorSelector.from_node(
                target_node,
                win_rect,
                window_title_pattern=window_title_pattern,
                patch_hash=compute_patch_hash(patch_rgba) if patch_rgba else "",
            )
        safe_args = dict(args or {})
        _assert_no_secrets(safe_args, f"step.{tool}.args")
        step = SkillStep(tool=tool, args=safe_args, selector=selector, note=redact_text(note))
        self._steps.append(step)
        return step

    @property
    def steps(self) -> list[SkillStep]:
        return list(self._steps)

    def clear(self) -> None:
        self._steps.clear()

    def compile(
        self,
        skill_id: str,
        name: str,
        *,
        description: str = "",
        min_confidence: float = 0.60,
    ) -> CompiledSkill:
        return compile_skill(
            skill_id=skill_id,
            name=name,
            steps=self._steps,
            description=description,
            min_confidence=min_confidence,
        )


def compile_skill(
    skill_id: str,
    name: str,
    steps: list[SkillStep],
    *,
    description: str = "",
    min_confidence: float = 0.60,
) -> CompiledSkill:
    """Compile recorded steps into a validated, capability-declared 0-token skill."""
    if not _SAFE_SKILL_ID.match(skill_id):
        raise ValueError(f"Invalid skill_id {skill_id!r}; use lowercase alnum, '-' or '_'")
    caps: set[str] = set()
    for step in steps:
        caps.update(required_capabilities_for_tool(step.tool))
        if step.selector is not None:
            caps.add("ui_read")
        _assert_no_secrets(step.args, f"skill.{skill_id}.{step.tool}")
    return CompiledSkill(
        skill_id=skill_id,
        name=redact_text(name),
        description=redact_text(description),
        capabilities=sorted(caps),
        steps=list(steps),
        min_confidence=min_confidence,
    )


def default_skills_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "open-skydive" / "skills"
    return Path.home() / ".config" / "open-skydive" / "skills"


class SkillStore:
    """Persist and load non-secret JSON skill packs."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or default_skills_dir()

    def save(self, skill: CompiledSkill) -> Path:
        if not _SAFE_SKILL_ID.match(skill.skill_id):
            raise ValueError(f"Invalid skill_id {skill.skill_id!r}")
        payload = skill.to_dict()
        _assert_no_secrets(payload)
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{skill.skill_id}.json"
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path

    def load(self, skill_id: str) -> CompiledSkill:
        if not _SAFE_SKILL_ID.match(skill_id):
            raise ValueError(f"Invalid skill_id {skill_id!r}")
        path = self.directory / f"{skill_id}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        _assert_no_secrets(data)
        return CompiledSkill.from_dict(data)

    def list_skills(self) -> list[CompiledSkill]:
        if not self.directory.exists():
            return []
        skills: list[CompiledSkill] = []
        for p in sorted(self.directory.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                _assert_no_secrets(data)
                skills.append(CompiledSkill.from_dict(data))
            except Exception:
                continue
        return skills

    def delete(self, skill_id: str) -> bool:
        if not _SAFE_SKILL_ID.match(skill_id):
            raise ValueError(f"Invalid skill_id {skill_id!r}")
        path = self.directory / f"{skill_id}.json"
        if path.exists():
            path.unlink()
            return True
        return False


@dataclass(frozen=True, slots=True)
class ReplayStepResult:
    index: int
    tool: str
    status: str  # "ok" | "dry_run" | "escalate_needed" | "aborted"
    resolved_x: int | None
    resolved_y: int | None
    confidence: float | None
    reasons: tuple[str, ...] = ()
    detail: str = ""


@dataclass(frozen=True, slots=True)
class SkillReplayResult:
    skill_id: str
    ok: bool
    status: str  # "completed" | "dry_run_ok" | "denied_capabilities" | "escalate_needed" | "aborted"
    tokens_used: int  # Always 0 for compiled skill replay
    steps_run: int
    step_results: list[ReplayStepResult]
    failed_step_index: int | None = None
    reason: str = ""


def replay_skill(
    skill: CompiledSkill,
    *,
    grant: CapabilityGrant,
    dry_run: bool = True,
    uia_snapshot_fn: Callable[[], tuple[list[Any], tuple[int, int, int, int]]] | None = None,
    dispatch_fn: Callable[[str, dict[str, Any], bool], Any] | None = None,
    aborted_fn: Callable[[], bool] | None = None,
) -> SkillReplayResult:
    """Replay a compiled skill locally at 0 LLM tokens with self-healing selectors."""
    missing = grant.missing(set(skill.capabilities))
    if missing:
        return SkillReplayResult(
            skill_id=skill.skill_id,
            ok=False,
            status="denied_capabilities",
            tokens_used=0,
            steps_run=0,
            step_results=[],
            reason=f"Missing capabilities: {', '.join(missing)}",
        )

    step_results: list[ReplayStepResult] = []
    for idx, step in enumerate(skill.steps):
        if aborted_fn is not None and aborted_fn():
            step_results.append(ReplayStepResult(idx, step.tool, "aborted", None, None, None, (), "Kill switch / yield active"))
            return SkillReplayResult(
                skill_id=skill.skill_id,
                ok=False,
                status="aborted",
                tokens_used=0,
                steps_run=idx,
                step_results=step_results,
                failed_step_index=idx,
                reason="Aborted before step execution",
            )

        args = dict(step.args)
        rx: int | None = args.get("x")
        ry: int | None = args.get("y")
        conf: float | None = None
        reasons: tuple[str, ...] = ()

        if step.selector is not None:
            if uia_snapshot_fn is None:
                step_results.append(
                    ReplayStepResult(idx, step.tool, "escalate_needed", None, None, 0.0, (), "No UIA snapshot provider")
                )
                return SkillReplayResult(
                    skill_id=skill.skill_id,
                    ok=False,
                    status="escalate_needed",
                    tokens_used=0,
                    steps_run=idx,
                    step_results=step_results,
                    failed_step_index=idx,
                    reason="No UIA snapshot provider for selector resolution",
                )
            nodes, win_rect = uia_snapshot_fn()
            match = resolve_anchor(step.selector, nodes, win_rect, min_confidence=skill.min_confidence)
            conf = match.confidence
            reasons = match.reasons
            if not match.found or match.center_x is None or match.center_y is None:
                step_results.append(
                    ReplayStepResult(
                        idx,
                        step.tool,
                        "escalate_needed",
                        None,
                        None,
                        match.confidence,
                        match.reasons,
                        f"Anchor drifted (conf={match.confidence:.2f} < {skill.min_confidence:.2f})",
                    )
                )
                return SkillReplayResult(
                    skill_id=skill.skill_id,
                    ok=False,
                    status="escalate_needed",
                    tokens_used=0,
                    steps_run=idx,
                    step_results=step_results,
                    failed_step_index=idx,
                    reason=f"Selector drifted on step {idx} ({step.tool})",
                )
            rx, ry = match.center_x, match.center_y
            args["x"] = rx
            args["y"] = ry

        if dispatch_fn is not None:
            dispatch_fn(step.tool, args, dry_run)
        step_results.append(
            ReplayStepResult(
                idx,
                step.tool,
                "dry_run" if dry_run else "ok",
                rx,
                ry,
                conf,
                reasons,
                step.note,
            )
        )

    return SkillReplayResult(
        skill_id=skill.skill_id,
        ok=True,
        status="dry_run_ok" if dry_run else "completed",
        tokens_used=0,
        steps_run=len(step_results),
        step_results=step_results,
    )

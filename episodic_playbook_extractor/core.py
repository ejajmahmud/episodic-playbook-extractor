"""Core trajectory distillation algorithms for structured episodic playbooks."""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple


class ExtractorError(ValueError):
    """Raised when episode trajectories or steps are invalid."""


_VERIFY_TOOLS = ("test", "pytest", "unittest", "verify", "check", "lint", "assert", "health", "validate")


@dataclass(frozen=True)
class TrajectoryStep:
    """Single tool execution turn inside an agent episode."""

    step_index: int
    tool_name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    outcome_status: str = "ok"  # ok | error
    output_summary: str = ""
    error_message: str = ""
    duration_ms: int = 0

    def __post_init__(self) -> None:
        if self.step_index < 0:
            raise ExtractorError("step_index must be >= 0")
        if not self.tool_name or not self.tool_name.strip():
            raise ExtractorError("tool_name must be non-empty")
        if self.outcome_status not in ("ok", "error"):
            raise ExtractorError(f"outcome_status must be 'ok' or 'error' for step {self.step_index}")
        if self.duration_ms < 0:
            raise ExtractorError("duration_ms must be >= 0")


@dataclass(frozen=True)
class EpisodeTrajectory:
    """Complete multi-turn tool-execution trace for an agent task."""

    episode_id: str
    goal: str
    domain: str
    steps: Tuple[TrajectoryStep, ...]
    final_success: bool = True
    final_verification: str = ""

    def __post_init__(self) -> None:
        if not self.episode_id or not self.episode_id.strip():
            raise ExtractorError("episode_id must be non-empty")
        if not self.goal or not self.goal.strip():
            raise ExtractorError(f"goal must be non-empty for {self.episode_id}")
        if not self.domain or not self.domain.strip():
            raise ExtractorError(f"domain must be non-empty for {self.episode_id}")
        if not self.steps:
            raise ExtractorError(f"steps must not be empty for {self.episode_id}")


@dataclass(frozen=True)
class FailurePitfall:
    """Distilled failure pattern and optional recovery action observed in trajectories."""

    tool_name: str
    error_signature: str
    occurrence_count: int
    recovery_tool: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tool_name": self.tool_name,
            "error_signature": self.error_signature,
            "occurrence_count": self.occurrence_count,
            "recovery_tool": self.recovery_tool,
        }


@dataclass(frozen=True)
class PlaybookEntry:
    """Structured reusable episodic memory distilled from one or more episodes."""

    playbook_id: str
    goal_pattern: str
    domain: str
    preconditions: Tuple[str, ...]
    winning_sequence: Tuple[str, ...]
    failure_pitfalls: Tuple[FailurePitfall, ...]
    verification_anchor: str
    source_episode_ids: Tuple[str, ...]
    success_rate: float
    confidence: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "playbook_id": self.playbook_id,
            "goal_pattern": self.goal_pattern,
            "domain": self.domain,
            "preconditions": list(self.preconditions),
            "winning_sequence": list(self.winning_sequence),
            "failure_pitfalls": [p.to_dict() for p in self.failure_pitfalls],
            "verification_anchor": self.verification_anchor,
            "source_episode_ids": list(self.source_episode_ids),
            "success_rate": round(self.success_rate, 4),
            "confidence": round(self.confidence, 4),
        }


def _normalize_goal_key(goal: str, domain: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", goal.lower()) if len(w) >= 3]
    head = "-".join(words[:5]) if words else "task"
    return f"{domain.lower()}::{head}"


def _extract_preconditions(steps: Sequence[TrajectoryStep]) -> List[str]:
    pre: List[str] = []
    for st in steps:
        for k, v in sorted(st.arguments.items()):
            token = f"param:{k}"
            if token not in pre and v is not None and str(v).strip():
                pre.append(token)
        if st.outcome_status == "error" and st.error_message:
            sig = f"avoid:{st.tool_name}:{st.error_message.split(':')[0].strip()}"
            if sig not in pre:
                pre.append(sig)
    return pre[:8]


def _pick_verifier(ep: EpisodeTrajectory, ok_steps: Sequence[TrajectoryStep]) -> str:
    if ep.final_verification and ep.final_verification.strip():
        return ep.final_verification.strip()
    for st in reversed(ok_steps):
        low = st.tool_name.lower()
        if any(marker in low for marker in _VERIFY_TOOLS):
            return f"{st.tool_name} -> {st.output_summary or 'passed'}"
    if ok_steps:
        last = ok_steps[-1]
        return f"{last.tool_name} -> {last.output_summary or 'ok'}"
    return "manual_verification_required"


def _distill_winning_sequence(steps: Sequence[TrajectoryStep]) -> List[str]:
    ordered = sorted(steps, key=lambda s: s.step_index)
    ok_steps = [s for s in ordered if s.outcome_status == "ok"]
    seq: List[str] = []
    for st in ok_steps:
        arg_keys = ",".join(sorted(st.arguments.keys()))
        label = f"{st.tool_name}({arg_keys})" if arg_keys else st.tool_name
        # Collapse immediate identical retry loops
        if not seq or seq[-1] != label:
            seq.append(label)
    return seq


def extract_single_playbook(trajectory: EpisodeTrajectory) -> PlaybookEntry:
    """Distills a single episode trajectory into a structured PlaybookEntry."""
    ordered = sorted(trajectory.steps, key=lambda s: s.step_index)
    ok_steps = [s for s in ordered if s.outcome_status == "ok"]
    winning = _distill_winning_sequence(ordered)

    pitfalls: List[FailurePitfall] = []
    for idx, st in enumerate(ordered):
        if st.outcome_status == "error":
            sig = (st.error_message or st.output_summary or "unknown_error").strip()[:100]
            recovery = ""
            for nxt in ordered[idx + 1 :]:
                if nxt.outcome_status == "ok":
                    recovery = nxt.tool_name
                    break
            pitfalls.append(
                FailurePitfall(
                    tool_name=st.tool_name,
                    error_signature=sig,
                    occurrence_count=1,
                    recovery_tool=recovery,
                )
            )

    verifier = _pick_verifier(trajectory, ok_steps)
    preconditions = _extract_preconditions(ordered)
    success_rate = 1.0 if trajectory.final_success else 0.0
    confidence = 0.85 if (trajectory.final_success and winning) else 0.35

    return PlaybookEntry(
        playbook_id=f"pb-{trajectory.episode_id}",
        goal_pattern=trajectory.goal,
        domain=trajectory.domain,
        preconditions=tuple(preconditions),
        winning_sequence=tuple(winning),
        failure_pitfalls=tuple(pitfalls),
        verification_anchor=verifier,
        source_episode_ids=(trajectory.episode_id,),
        success_rate=success_rate,
        confidence=confidence,
    )


def extract_playbooks(trajectories: Sequence[EpisodeTrajectory]) -> Tuple[PlaybookEntry, ...]:
    """Aggregates and distills multiple trajectories into deduplicated domain playbooks."""
    if not trajectories:
        raise ExtractorError("trajectories must not be empty")

    clusters: Dict[str, List[EpisodeTrajectory]] = defaultdict(list)
    for ep in trajectories:
        clusters[_normalize_goal_key(ep.goal, ep.domain)].append(ep)

    results: List[PlaybookEntry] = []
    for idx, key in enumerate(sorted(clusters)):
        eps = clusters[key]
        singles = [extract_single_playbook(e) for e in eps]

        winning_candidates = [s.winning_sequence for s, e in zip(singles, eps) if e.final_success and s.winning_sequence]
        if winning_candidates:
            seq_counts = Counter(winning_candidates)
            best_seq = seq_counts.most_common(1)[0][0]
        else:
            best_seq = singles[0].winning_sequence

        pre_seen: List[str] = []
        for s in singles:
            for p in s.preconditions:
                if p not in pre_seen:
                    pre_seen.append(p)

        pitfall_map: Dict[Tuple[str, str], Tuple[int, str]] = {}
        for s in singles:
            for pf in s.failure_pitfalls:
                k = (pf.tool_name, pf.error_signature)
                prev_cnt, prev_rec = pitfall_map.get(k, (0, ""))
                pitfall_map[k] = (prev_cnt + pf.occurrence_count, prev_rec or pf.recovery_tool)

        merged_pitfalls = tuple(
            FailurePitfall(t, err, cnt, rec)
            for (t, err), (cnt, rec) in sorted(pitfall_map.items(), key=lambda x: (-x[1][0], x[0][0]))
        )

        success_cnt = sum(1 for e in eps if e.final_success)
        success_rate = success_cnt / float(len(eps))
        confidence = min(0.99, success_rate * (0.75 + 0.08 * min(3, len(eps))))

        verifiers = [s.verification_anchor for s, e in zip(singles, eps) if e.final_success]
        verifier = verifiers[0] if verifiers else singles[0].verification_anchor

        results.append(
            PlaybookEntry(
                playbook_id=f"pb-{idx + 1}",
                goal_pattern=eps[0].goal,
                domain=eps[0].domain,
                preconditions=tuple(pre_seen[:8]),
                winning_sequence=best_seq,
                failure_pitfalls=merged_pitfalls,
                verification_anchor=verifier,
                source_episode_ids=tuple(e.episode_id for e in eps),
                success_rate=success_rate,
                confidence=confidence,
            )
        )

    return tuple(results)

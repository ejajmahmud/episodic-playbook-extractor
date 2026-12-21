"""CLI entrypoint for Episodic Playbook Extractor."""
import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from .core import EpisodeTrajectory, ExtractorError, TrajectoryStep, extract_playbooks


def _demo_trajectories() -> List[EpisodeTrajectory]:
    return [
        EpisodeTrajectory(
            episode_id="ep-101",
            goal="Fix failing auth tests in CI",
            domain="python-ci",
            steps=(
                TrajectoryStep(1, "pytest_run", {"target": "tests/"}, "error", "ImportError", "Missing JWT_SECRET"),
                TrajectoryStep(2, "export_env", {"name": "JWT_SECRET"}, "ok", "Exported JWT_SECRET"),
                TrajectoryStep(3, "pytest_run", {"target": "tests/"}, "ok", "18 passed"),
            ),
            final_success=True,
        )
    ]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Distill raw tool trajectories into episodic playbooks.")
    parser.add_argument("--demo", action="store_true", help="Run built-in demo extraction.")
    parser.add_argument("--input", type=str, help="Path to JSON file containing trajectories list.")
    args = parser.parse_args(argv)

    if not args.demo and not args.input:
        parser.print_help(sys.stderr)
        return 1

    try:
        if args.demo:
            trajectories = _demo_trajectories()
        else:
            raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
            trajectories = [
                EpisodeTrajectory(
                    episode_id=ep["episode_id"],
                    goal=ep["goal"],
                    domain=ep["domain"],
                    steps=tuple(
                        TrajectoryStep(
                            step_index=int(st["step_index"]),
                            tool_name=st["tool_name"],
                            arguments=st.get("arguments", {}),
                            outcome_status=st.get("outcome_status", "ok"),
                            output_summary=st.get("output_summary", ""),
                            error_message=st.get("error_message", ""),
                            duration_ms=int(st.get("duration_ms", 0)),
                        )
                        for st in ep.get("steps", [])
                    ),
                    final_success=bool(ep.get("final_success", True)),
                    final_verification=ep.get("final_verification", ""),
                )
                for ep in raw.get("trajectories", [])
            ]
        playbooks = extract_playbooks(trajectories)
        print(json.dumps({"playbooks": [p.to_dict() for p in playbooks]}, indent=2))
        return 0
    except (OSError, KeyError, TypeError, ValueError, ExtractorError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Unit tests for episodic_playbook_extractor."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

from episodic_playbook_extractor import (
    EpisodeTrajectory,
    ExtractorError,
    TrajectoryStep,
    extract_playbooks,
    extract_single_playbook,
)
from episodic_playbook_extractor.cli import main as cli_main


class TestEpisodicPlaybookExtractor(unittest.TestCase):
    def test_distills_winning_sequence_and_collapses_retries(self) -> None:
        ep = EpisodeTrajectory(
            episode_id="ep1",
            goal="Deploy service container",
            domain="devops",
            steps=(
                TrajectoryStep(1, "docker_build", {"tag": "v1"}, "error", "", "Missing Dockerfile"),
                TrajectoryStep(2, "locate_file", {"pattern": "Dockerfile"}, "ok", "Found infra/Dockerfile"),
                TrajectoryStep(3, "docker_build", {"file": "infra/Dockerfile"}, "ok", "Built image"),
                TrajectoryStep(4, "docker_build", {"file": "infra/Dockerfile"}, "ok", "Built image"),
                TrajectoryStep(5, "health_check", {"url": "/health"}, "ok", "200 OK"),
            ),
            final_success=True,
        )
        pb = extract_single_playbook(ep)
        self.assertEqual(pb.winning_sequence, ("locate_file(pattern)", "docker_build(file)", "health_check(url)"))
        self.assertEqual(len(pb.failure_pitfalls), 1)
        self.assertEqual(pb.failure_pitfalls[0].recovery_tool, "locate_file")
        self.assertIn("health_check", pb.verification_anchor)

    def test_merges_multiple_episodes_with_pitfall_counts(self) -> None:
        ep1 = EpisodeTrajectory(
            "e1", "Run database migration", "sql",
            (
                TrajectoryStep(1, "migrate", {"env": "prod"}, "error", "", "Lock timeout"),
                TrajectoryStep(2, "kill_idle_tx", {}, "ok", "Cleared locks"),
                TrajectoryStep(3, "migrate", {"env": "prod"}, "ok", "Applied 3 migrations"),
            ),
            final_success=True,
        )
        ep2 = EpisodeTrajectory(
            "e2", "Run database migration", "sql",
            (
                TrajectoryStep(1, "migrate", {"env": "prod"}, "error", "", "Lock timeout"),
                TrajectoryStep(2, "migrate", {"env": "prod"}, "error", "", "Still locked"),
            ),
            final_success=False,
        )
        pbs = extract_playbooks([ep1, ep2])
        self.assertEqual(len(pbs), 1)
        self.assertAlmostEqual(pbs[0].success_rate, 0.5)
        self.assertEqual(pbs[0].failure_pitfalls[0].occurrence_count, 2)

    def test_validation_errors(self) -> None:
        with self.assertRaises(ExtractorError):
            extract_playbooks([])
        with self.assertRaises(ExtractorError):
            TrajectoryStep(-1, "tool")
        with self.assertRaises(ExtractorError):
            TrajectoryStep(0, "tool", outcome_status="invalid")
        with self.assertRaises(ExtractorError):
            EpisodeTrajectory("id", "goal", "dom", ())

    def test_explicit_verification_anchor_and_preconditions(self) -> None:
        ep = EpisodeTrajectory(
            "e-explicit",
            "Rotate TLS certificate",
            "security",
            (
                TrajectoryStep(1, "issue_cert", {"domain": "api.internal"}, "ok", "Issued cert"),
                TrajectoryStep(2, "reload_proxy", {"node": "edge-1"}, "ok", "Reloaded"),
            ),
            final_success=True,
            final_verification="curl https://api.internal/health -> 200",
        )
        pb = extract_single_playbook(ep)
        self.assertEqual(pb.verification_anchor, "curl https://api.internal/health -> 200")
        self.assertIn("param:domain", pb.preconditions)
        self.assertIn("param:node", pb.preconditions)

    def test_cli_demo_and_input(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["--demo"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(len(data["playbooks"]), 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "traces.json"
            p.write_text(
                json.dumps({
                    "trajectories": [
                        {
                            "episode_id": "ep-9",
                            "goal": "Lint repository",
                            "domain": "ci",
                            "steps": [
                                {"step_index": 0, "tool_name": "ruff_check", "outcome_status": "ok", "output_summary": "0 issues"}
                            ],
                            "final_success": True,
                        }
                    ]
                }),
                encoding="utf-8",
            )
            out = io.StringIO()
            with redirect_stdout(out):
                rc2 = cli_main(["--input", str(p)])
            self.assertEqual(rc2, 0)
            parsed = json.loads(out.getvalue())
            self.assertEqual(parsed["playbooks"][0]["winning_sequence"], ["ruff_check"])

        err = io.StringIO()
        with redirect_stderr(err):
            rc3 = cli_main([])
        self.assertEqual(rc3, 1)


if __name__ == "__main__":
    unittest.main()

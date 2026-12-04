"""Offline regression tests for scripts/score_report.py against official PDF rules."""
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import score_report  # noqa: E402


class ScoreReportTests(unittest.TestCase):
    def test_replays_official_pdf_scoring_and_side_quests(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = Path(tmp) / "world-demo"
            ev = world / "evidence" / "1"
            ev.mkdir(parents=True)
            steps = ev / "steps.jsonl"
            # Minimal valid 4-step trajectory achieving side quest + iron_pickaxe
            events = [
                {"step": 1, "confirmed": {"items": ["log2", "wooden_pickaxe"], "deaths": 0, "placed_torch": False}},
                {"step": 2, "confirmed": {"items": ["stone_pickaxe", "furnace", "coal"], "deaths": 0, "placed_torch": False}},
                {"step": 3, "confirmed": {"items": ["torch"], "deaths": 0, "placed_torch": True}},
                {"step": 4, "confirmed": {"items": ["iron_pickaxe"], "deaths": 0, "placed_torch": False}},
            ]
            steps.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
            result = score_report.score_from_steps(steps)
            self.assertEqual(result["tech"], 55)
            self.assertEqual(result["side"], 5)
            self.assertEqual(result["checkpoints"], {"wood": 1, "stone": 2, "iron": 4})
            self.assertGreater(result["score"], 99.0)

    def test_score_gate_requires_all_runs_to_pass_without_rounding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = root / "world-demo" / "result.json"
            steps = result.parent / "evidence" / "1" / "steps.jsonl"
            steps.parent.mkdir(parents=True)
            steps.write_text(json.dumps({"confirmed": {"items": ["iron_pickaxe"]}}) + "\n",
                             encoding="utf-8")
            official = score_report.score_from_steps(steps)
            result.write_text(json.dumps({"episodes": [{"scoring": official}]}), encoding="utf-8")
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(score_report.main(["--min-score", str(official["score"]), str(root)]), 0)
                self.assertEqual(score_report.main(["--min-score", str(official["score"] + 0.001), str(root)]), 1)
                self.assertEqual(score_report.main(["--min-score", "0", str(root), str(result)]), 1)
                self.assertEqual(score_report.main(["--min-score", "0", str(root), str(root / "missing")]), 1)
                steps.unlink()
                self.assertEqual(score_report.main(["--min-score", "0", str(root)]), 1)


if __name__ == "__main__":
    unittest.main()

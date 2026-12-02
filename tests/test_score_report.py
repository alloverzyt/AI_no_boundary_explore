"""Offline regression tests for scripts/score_report.py against official PDF rules."""
import json
import sys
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


if __name__ == "__main__":
    unittest.main()

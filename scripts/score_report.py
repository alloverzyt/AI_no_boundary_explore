"""Official PDF scoring breakdown and comparison report.

Uses the official ``evaluation_adapters/pdf_scoring.py`` rules directly without
modifying any scoring formulas, and reports unrounded scores alongside a clean
human-readable breakdown.
"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV_ZIP = ROOT / "比赛资料库/02_比赛信息整理/官方资料存档/下载/赛道B_智能体开发包.zip"


def _load_official_score_class():
    # Always replay the read-only reference ZIP, not a mutable extraction.
    with zipfile.ZipFile(DEV_ZIP) as archive:
        member = next(n for n in archive.namelist() if n.endswith("evaluation_adapters/pdf_scoring.py"))
        source = archive.read(member).decode("utf-8")
    namespace = {}
    exec(compile(source, member, "exec"), namespace)
    return namespace["Score"]


def score_from_steps(steps_path: Path) -> dict:
    """Replay confirmed environment events from steps.jsonl through official Score."""
    Score = _load_official_score_class()
    scorer = Score()
    with steps_path.open(encoding="utf-8") as stream:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            event = json.loads(line)
            confirmed = event.get("confirmed") or {}
            scorer.complete_step(
                confirmed.get("items") or (),
                deaths=int(confirmed.get("deaths") or 0),
                placed_torch=bool(confirmed.get("placed_torch")),
            )
            if scorer.first["iron_pickaxe"] is not None:
                break
    return scorer.result()


def load_result_score(result_path: Path) -> tuple[dict, dict | None]:
    doc = json.loads(result_path.read_text(encoding="utf-8"))
    episode = doc["episodes"][0]
    scoring = episode.get("scoring")
    steps_path = result_path.parent / "evidence" / "1" / "steps.jsonl"
    replayed = score_from_steps(steps_path) if steps_path.is_file() else None
    return episode, replayed


def format_breakdown(label: str, scoring: dict) -> str:
    cp = scoring["checkpoints"]
    fa = scoring["first_acquired"]
    eff_wood = 8 * 1500 / (1500 + cp["wood"]) if cp["wood"] is not None else 0.0
    eff_stone = 12 * 6000 / (6000 + cp["stone"]) if cp["stone"] is not None else 0.0
    eff_iron = 20 * 36000 / (36000 + cp["iron"]) if cp["iron"] is not None else 0.0
    lines = [
        f"=== {label} ===",
        f"总分 (不舍入): {scoring['score']}",
        f"  科技树分 (满分55): {scoring['tech']}  补充项={scoring['supplemented']}",
        f"  支线任务分 (满分5): {scoring['side']}  (coal={fa['coal']}, torch={fa['torch']}, placed_torch={fa['placed_torch']})",
        f"  效率分 (满分40): {scoring['efficiency']}",
        f"    - 木制检查点 C木={cp['wood']} -> {eff_wood:.4f} / 8",
        f"    - 石器检查点 C石={cp['stone']} -> {eff_stone:.4f} / 12",
        f"    - 铁器检查点 C铁={cp['iron']} -> {eff_iron:.4f} / 20",
        f"  死亡扣分: -{scoring['death_penalty']} (deaths={scoring['deaths']})",
        f"  里程碑首达步数: " + ", ".join(f"{k}={v}" for k, v in fa.items() if v is not None),
    ]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", nargs="+", type=Path, help="world-*/result.json or directory containing it")
    parser.add_argument("--min-score", type=float,
                        help="fail unless every run has matching official and replayed scores at or above this value")
    args = parser.parse_args(argv)
    if args.min_score is not None and not 0 <= args.min_score <= 100:
        parser.error("--min-score must be between 0 and 100")
    failed = False
    seen = set()
    for target in args.results:
        paths = [target] if target.is_file() else sorted(target.glob("world-*/result.json"))
        if len(paths) != 1:
            print(f"{target}: expected one result.json, found {len(paths)}", file=sys.stderr)
            failed = True
            continue
        path = paths[0].resolve()
        if path in seen:
            print(f"{path}: duplicate result", file=sys.stderr)
            failed = True
            continue
        seen.add(path)
        try:
            episode, replayed = load_result_score(path)
            official = episode.get("scoring")
            scoring = official or replayed
            if not scoring:
                raise ValueError("no full-mode scoring available")
            print(format_breakdown(str(path), scoring))
            match = False
            if replayed and official:
                match = abs(replayed["score"] - official["score"]) < 1e-12
                print(f"  官方 pdf_scoring.py 重放复核一致: {match}")
            if args.min_score is not None and (not match or not scoring["score"] >= args.min_score):
                print(f"{path}: score gate failed (needs verified score >= {args.min_score:g})", file=sys.stderr)
                failed = True
        except (OSError, ValueError, KeyError, IndexError, TypeError) as error:
            print(f"{path}: {error}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""
Video category classifier for the pipeline-reviewer.

Classifies a work as AI-generated (`ai`), real-person (`real`), AI+real mixed
(`mixed`), or `unknown` from observation notes and an optional explicit
category label. Classification is evidence-based: AI signals (AI-generated
label, digital avatar, virtual person, AI art, model synthesis, animation) and
real signals (real-person on camera, live-action, on-site shooting, real owner
test). Both present -> mixed; neither present -> unknown pending review.

This module reads text evidence only; it does not parse pixels or audio.

Usage:
    python category_classifier.py --notes "画面左下角有 AI 生成标签，数字人口播"
    python category_classifier.py --category real
"""

import argparse
import json
import sys
from pathlib import Path

RUBRIC_PATH = Path(__file__).resolve().parent.parent / "assets" / "performance_rubric.json"


def load_rubric(path: Path = RUBRIC_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_category(name: str, rubric: dict) -> str:
    if not name:
        return ""
    key = name.strip().lower()
    return rubric.get("category_aliases", {}).get(key, "")


def classify(notes: str = "", explicit: str = "", rubric: dict | None = None) -> dict:
    rubric = rubric or load_rubric()
    signals = rubric.get("category_signals", {})
    normalized = (notes or "").lower()

    ai_hits = [w for w in signals.get("ai", []) if w.lower() in normalized]
    real_hits = [w for w in signals.get("real", []) if w.lower() in normalized]

    resolved = resolve_category(explicit, rubric)
    if resolved:
        category = resolved
    elif ai_hits and real_hits:
        category = "mixed"
    elif ai_hits:
        category = "ai"
    elif real_hits:
        category = "real"
    else:
        category = "unknown"

    meta = rubric.get("categories", {}).get(category, {})
    note = ""
    if category == "unknown":
        note = "AI / 真人信号不足，需结合画面复核归类；暂按待确认处理。"
    elif category == "mixed":
        note = "同时命中 AI 与真人信号，按 AI+真人混合归类。"

    return {
        "category": category,
        "category_label": meta.get("label", "类别待确认"),
        "ai_signals": ai_hits,
        "real_signals": real_hits,
        "note": note,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Classify AI / real / mixed video")
    parser.add_argument("--notes", default="", help="Observation notes mentioning AI label or real-person shooting")
    parser.add_argument("--category", default="", help="Explicit category label or alias")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    result = classify(args.notes, args.category)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

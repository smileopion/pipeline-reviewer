#!/usr/bin/env python3
"""
Performance (real-platform-data) audit engine for the pipeline-reviewer.

Scores an already-published work using its real creator-center metrics:
plays, likes, comments, favorites, shares, danmaku. The composite blends a
likes band score (60%) and an engagement-rate score (40%), then maps to an
S/A/B/C tier. Content six-dimension scores live in the sibling specialist
engines; this engine does not override data-driven tiers.

Data is treated as evidence only. Missing/zero metrics are reported as
insufficient data rather than fabricated numbers.

Usage:
    python performance_engine.py --platform douyin \
        --metrics '{"plays": 12000, "likes": 1350, "comments": 120, "favorites": 90, "shares": 40, "danmaku": 18}'
    python performance_engine.py --metrics-file metrics.json --platform kuaishou
"""

import argparse
import json
import sys
from pathlib import Path

RUBRIC_PATH = Path(__file__).resolve().parent.parent / "assets" / "performance_rubric.json"
INTERACTION_KEYS = ("likes", "comments", "favorites", "shares", "danmaku")


def load_rubric(path: Path = RUBRIC_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_platform(name: str, rubric: dict) -> str:
    key = (name or "generic").strip().lower()
    return rubric.get("aliases", {}).get(key, "generic")


def _band_score(value: float, bands: list[dict], key: str) -> tuple[float, dict]:
    for band in bands:
        if value >= band["min"]:
            return band[key], band
    return bands[-1][key], bands[-1]


def engagement_rate(metrics: dict) -> float | None:
    plays = float(metrics.get("plays") or 0)
    if plays <= 0:
        return None
    interactions = sum(float(metrics.get(k) or 0) for k in INTERACTION_KEYS)
    return round(interactions / plays * 100, 2)


def score_performance(metrics: dict, rubric: dict, platform: str) -> dict:
    likes = float(metrics.get("likes") or 0)
    rate = engagement_rate(metrics)
    weights = rubric["score_weights"]

    if rate is None:
        return {
            "data_complete": False,
            "engagement_rate": None,
            "likes": likes,
            "likes_score": 0,
            "engagement_score": 0,
            "composite": 0.0,
            "band_note": "后台播放数据缺失或为 0，未核算互动率。",
        }

    likes_score, likes_band = _band_score(likes, rubric["likes_score_bands"], "score")
    engagement_score, engagement_band = _band_score(rate, rubric["engagement_bands"], "score")
    composite = round(weights["likes"] * likes_score + weights["engagement"] * engagement_score, 1)

    return {
        "data_complete": True,
        "engagement_rate": rate,
        "likes": likes,
        "likes_score": likes_score,
        "engagement_score": engagement_score,
        "composite": composite,
        "likes_band": likes_band["label"],
        "engagement_band": engagement_band["label"],
    }


def tier_for(score: float, tiers: list[dict]) -> tuple[str, str]:
    for tier in tiers:
        if score >= tier["min"]:
            return tier["id"], tier["label"]
    return tiers[-1]["id"], tiers[-1]["label"]


def review(metrics: dict, platform: str, guard_verdict: str = "pass") -> dict:
    rubric = load_rubric()
    platform = resolve_platform(platform, rubric)
    meta = rubric["platforms"][platform]
    perf = score_performance(metrics, rubric, platform)

    blockers: list[str] = []
    suggestions: list[str] = []

    if not perf["data_complete"]:
        blockers.append("后台播放/互动数据缺失，无法核算表现档位；请补全后台数据后再审。")
        composite = 0.0
        tier, tier_label = "C", next(t["label"] for t in rubric["tiers"] if t["id"] == "C")
        verdict = "reject"
    else:
        composite = perf["composite"]
        tier, tier_label = tier_for(composite, rubric["tiers"])
        decision = rubric["decision"]
        if composite < decision["reject_below"]:
            verdict = "reject"
        elif composite < decision["pass_min"]:
            verdict = "revise"
        else:
            verdict = "pass"

        target = meta["engagement_target"]
        if perf["engagement_rate"] < target:
            blockers.append(f"互动率 {perf['engagement_rate']}% 低于 {meta['label']}目标 {target}%，结尾与话题引导偏弱。")
        if perf["likes"] < 100:
            blockers.append("点赞未过百，起量能力偏弱，需优化开场钩子与点赞引导。")
        elif perf["likes"] < 1000:
            suggestions.append("点赞已过百但未过千，可强化完播与互动话题，冲击千赞档。")
        if perf["engagement_rate"] >= target and perf["likes"] >= 1000:
            suggestions.append("点赞与互动率均达标，保持选题与表达节奏。")

    if guard_verdict == "block":
        verdict = "reject"
        blockers.insert(0, "内容命中安全守卫拦截，整条链路不予通过。")

    return {
        "platform": platform,
        "platform_label": meta["label"],
        "composite": composite,
        "tier": tier,
        "tier_label": tier_label,
        "verdict": verdict,
        "metrics": {k: metrics.get(k, 0) for k in rubric["metrics"]},
        "breakdown": perf,
        "blockers": blockers,
        "suggestions": suggestions,
        "guard_verdict": guard_verdict,
        "disclaimer": "表现档位由账号后台真实数据核算，为合规与优化参考，不替代人工最终判断；真实流量还受账号权重、发布时间、素材质量与投流等因素影响。",
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Real-platform performance audit engine")
    parser.add_argument("--platform", default="generic")
    parser.add_argument("--metrics", default="", help="JSON metrics object")
    parser.add_argument("--metrics-file", help="Path to JSON metrics file")
    parser.add_argument("--guard-verdict", default="pass", choices=["pass", "review", "block"])
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.metrics_file:
        metrics = json.loads(Path(args.metrics_file).read_text(encoding="utf-8"))
    elif args.metrics:
        metrics = json.loads(args.metrics)
    else:
        metrics = {}
    result = review(metrics, args.platform, args.guard_verdict)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

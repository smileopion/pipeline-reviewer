#!/usr/bin/env python3
"""
Performance (real-platform-data) audit engine for the pipeline-reviewer.

Scores an already-published work using its real creator-center metrics:
plays, likes, comments, favorites, shares, danmaku. The work is first
classified as AI / real / mixed / unknown, then mapped to a category-specific
likes band (AI 百赞 A; 真人 千赞 A / 万赞 S / 十万赞 S+; mixed aligns real).
The composite blends a likes band score (60%) and an engagement-rate score
(40%). Content six-dimension scores live in the sibling specialist engines;
this engine does not override data-driven tiers.

Data is treated as evidence only. Missing/zero metrics are reported as
insufficient data rather than fabricated numbers.

Usage:
    python performance_engine.py --platform douyin \
        --metrics '{"plays": 12000, "likes": 1350, "comments": 120, "favorites": 90, "shares": 40, "danmaku": 18, "category": "ai", "notes": "左下角 AI 生成标签"}'
    python performance_engine.py --metrics-file metrics.json --platform kuaishou
"""

import argparse
import json
import sys
from pathlib import Path

RUBRIC_PATH = Path(__file__).resolve().parent.parent / "assets" / "performance_rubric.json"
INTERACTION_KEYS = ("likes", "comments", "favorites", "shares", "danmaku")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import category_classifier  # noqa: E402


def load_rubric(path: Path = RUBRIC_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_platform(name: str, rubric: dict) -> str:
    key = (name or "generic").strip().lower()
    return rubric.get("aliases", {}).get(key, "generic")


def _band(value: float, bands: list[dict]) -> dict:
    for band in bands:
        if value >= band["min"]:
            return band
    return bands[-1]


def engagement_rate(metrics: dict) -> float | None:
    plays = float(metrics.get("plays") or 0)
    if plays <= 0:
        return None
    interactions = sum(float(metrics.get(k) or 0) for k in INTERACTION_KEYS)
    return round(interactions / plays * 100, 2)


def score_performance(metrics: dict, rubric: dict, category: str) -> dict:
    likes = float(metrics.get("likes") or 0)
    interactions = sum(float(metrics.get(k) or 0) for k in INTERACTION_KEYS)
    plays = float(metrics.get("plays") or 0)
    weights = rubric["score_weights"]
    # Unknown-category samples still band by magnitude against the real-person
    # thresholds (the neutral car-feed default); the pending-review blocker in
    # review() keeps the classification caveat visible.
    band_cat = category if category in rubric["categories"] and category != "unknown" else "real"
    bands = rubric["categories"][band_cat]["tiers"]

    # No play number but visible likes/comments: the platform hides plays (e.g.
    # Douyin). Tier by the likes band only; engagement rate stays uncomputed.
    if plays <= 0:
        if likes > 0 or interactions > 0:
            likes_band = _band(likes, bands)
            return {
                "data_complete": "partial",
                "engagement_rate": None,
                "likes": likes,
                "likes_score": likes_band["score"],
                "engagement_score": 0,
                "composite": likes_band["score"],
                "likes_band": likes_band["label"],
                "engagement_band": None,
                "tier": likes_band["id"],
                "tier_label": likes_band["label"],
                "band_note": "播放量平台未公开，按点赞档位定档，互动率未核算。",
            }
        return {
            "data_complete": False,
            "engagement_rate": None,
            "likes": likes,
            "likes_score": 0,
            "engagement_score": 0,
            "composite": 0.0,
            "likes_band": None,
            "engagement_band": None,
            "band_note": "后台播放与互动数据均缺失，未核算表现档位。",
        }

    # Plays public but likes hidden on the card (e.g. B站/懂车帝 list view).
    # Tier by the plays band; other visible interactions still feed engagement.
    if likes <= 0:
        plays_band = _band(plays, rubric["plays_tiers"])
        rate = engagement_rate(metrics) if interactions > 0 else None
        return {
            "data_complete": "partial_plays",
            "engagement_rate": rate,
            "likes": likes,
            "likes_score": plays_band["score"],
            "engagement_score": 0,
            "composite": plays_band["score"],
            "likes_band": plays_band["label"],
            "engagement_band": None,
            "tier": plays_band["id"],
            "tier_label": plays_band["label"],
            "band_note": "点赞未公开，按播放档位定档；互动率按可见互动项核算。",
        }

    rate = engagement_rate(metrics)
    likes_band = _band(likes, bands)
    engagement_band = _band(rate, rubric["engagement_bands"])
    composite = round(
        weights["likes"] * likes_band["score"] + weights["engagement"] * engagement_band["score"], 1)

    return {
        "data_complete": True,
        "engagement_rate": rate,
        "likes": likes,
        "likes_score": likes_band["score"],
        "engagement_score": engagement_band["score"],
        "composite": composite,
        "likes_band": likes_band["label"],
        "engagement_band": engagement_band["label"],
        "tier": likes_band["id"],
        "tier_label": likes_band["label"],
    }


def _verdict_for(tier: str, rubric: dict) -> str:
    decision = rubric["decision"]
    if tier in decision["pass_tiers"]:
        return "pass"
    if tier == decision["revise_tier"]:
        return "revise"
    return "reject"


def review(metrics: dict, platform: str, guard_verdict: str = "pass",
           category: str = "", notes: str = "") -> dict:
    rubric = load_rubric()
    platform = resolve_platform(platform, rubric)
    meta = rubric["platforms"][platform]

    notes = notes or str(metrics.get("notes") or "")
    explicit = category or str(metrics.get("category") or "")
    classification = category_classifier.classify(notes, explicit, rubric)
    category_key = classification["category"]
    category_meta = rubric["categories"][category_key]

    perf = score_performance(metrics, rubric, category_key)

    blockers: list[str] = []
    suggestions: list[str] = []

    if perf["data_complete"] is False:
        blockers.append("后台播放/互动数据缺失，无法核算表现档位；请补全后台数据后再审。")
        composite = 0.0
        tier, tier_label = "C", category_meta["tiers"][-1]["label"]
        verdict = "reject"
    else:
        composite = perf["composite"]
        tier, tier_label = perf["tier"], perf["tier_label"]
        verdict = _verdict_for(tier, rubric)

        target = meta["engagement_target"]
        if perf["engagement_rate"] is not None and perf["engagement_rate"] < target:
            blockers.append("互动率低于平台目标，结尾与话题引导偏弱。")

        # Likes floor / ladder suggestions apply only when likes are visible.
        # In partial_plays mode likes are hidden on the card, so the plays band
        # already drives the tier; do not penalize on an unseen likes number.
        likes_based = perf["data_complete"] != "partial_plays"
        ladder_cat = "ai" if category_key == "ai" else "real"
        if likes_based:
            ai_floor = 100
            real_floor = 1000
            floor = ai_floor if ladder_cat == "ai" else real_floor
            floor_label = "百赞" if ladder_cat == "ai" else "千赞"
            if perf["likes"] < floor:
                blockers.append(f"点赞未达{floor_label}通过门槛，需优化开场钩子与点赞引导。")
            elif ladder_cat == "real" and perf["likes"] < 10000:
                suggestions.append("点赞已过千但未过万，可强化完播与互动话题，冲击万赞 S 档。")
            elif ladder_cat == "real" and perf["likes"] < 100000:
                suggestions.append("点赞已过万但未到十万，可延续选题与表达节奏，冲击十万赞 S+ 档。")
            elif ladder_cat == "ai" and perf["likes"] < 1000:
                suggestions.append("点赞已过百但未过千，可强化完播与互动话题，冲击千赞 S 档。")
            elif ladder_cat == "ai" and perf["likes"] < 10000:
                suggestions.append("点赞已过千但未到万，可延续选题与表达节奏，冲击万赞 S+ 档。")
            if perf["engagement_rate"] is not None and perf["engagement_rate"] >= target and perf["likes"] >= floor:
                suggestions.append("点赞与互动率均达标，保持选题与表达节奏。")

        if category_key == "unknown":
            blockers.append("视频类别待确认：请结合画面左下角 AI 标签或真人实拍特征复核归类。")

    if guard_verdict == "block":
        verdict = "reject"
        blockers.insert(0, "内容命中安全守卫拦截，整条链路不予通过。")

    reported_metrics = {k: metrics.get(k, 0) for k in rubric["metrics"]}
    return {
        "platform": platform,
        "platform_label": meta["label"],
        "category": category_key,
        "category_label": classification["category_label"],
        "classification": {
            "ai_signals": classification["ai_signals"],
            "real_signals": classification["real_signals"],
            "note": classification["note"],
        },
        "composite": composite,
        "tier": tier,
        "tier_label": tier_label,
        "verdict": verdict,
        "metrics": reported_metrics,
        "breakdown": perf,
        "blockers": blockers,
        "suggestions": suggestions,
        "guard_verdict": guard_verdict,
        "disclaimer": "表现档位由账号后台真实数据按类别口径核算，为合规与优化参考，不替代人工最终判断；真实流量还受账号权重、发布时间、素材质量与投流等因素影响。",
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Real-platform performance audit engine")
    parser.add_argument("--platform", default="generic")
    parser.add_argument("--metrics", default="", help="JSON metrics object")
    parser.add_argument("--metrics-file", help="Path to JSON metrics file")
    parser.add_argument("--category", default="", help="Explicit category: ai / real / mixed")
    parser.add_argument("--notes", default="", help="Observation notes for category signals")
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
    result = review(metrics, args.platform, args.guard_verdict, args.category, args.notes)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""
Pipeline-reviewer orchestrator.

Reuses the sibling specialist reviewers for content stages and the built-in
performance engine for real-platform data, then aggregates one full-link report:

    script (script-reviewer) -> image (image-reviewer) -> video (video-reviewer)
    -> performance (performance_engine, 账号后台真实数据)

The orchestrator performs no pixel/audio analysis and invents no dimension
scores; content stage scores come from the sibling engines, performance scores
from the built-in engine. The orchestrator only decides routing scope,
weighting, verdict precedence and cross-stage consolidation.

Decision rule (data-first)
- When the performance stage has valid data, the overall tier / verdict follows
  the performance report; content six-dimension scores stay as diagnostics.
- When performance data is missing, fall back to weighted content aggregation.
- Verdict precedence: reject > revise > pass. A blocked guard verdict forces
  reject on the whole pipeline.
- Missing stages are listed under `missing` and excluded from weighting.

Usage:
    python pipeline_review.py --platform douyin --stage chain \
        --script "..." --image "封面观察记录：..." --video "成片观察记录：..." \
        --performance '{"plays": 12000, "likes": 1350, "comments": 120, "favorites": 90, "shares": 40, "danmaku": 18}'
    python pipeline_review.py --payload review_payload.json --platform generic
"""

import argparse
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "assets" / "pipeline_config.json"

sys.path.insert(0, str(ROOT / "scripts"))
import category_classifier  # noqa: E402

STAGE_ENGINE = {
    "script": {"kind": "sibling", "skill": "script-reviewer", "module": "review_engine"},
    "image": {"kind": "sibling", "skill": "image-reviewer", "module": "image_review_engine"},
    "video": {"kind": "sibling", "skill": "video-reviewer", "module": "video_review_engine"},
    "performance": {"kind": "builtin", "module": "performance_engine"},
}

STAGE_LABEL = {"script": "脚本", "image": "封面图", "video": "成片", "performance": "平台表现"}
STAGE_INPUT_KEY = {"script": "script", "image": "image", "video": "video", "performance": "performance"}

TIERS = [
    ("S", 85, 100, "S 档（优质，可交付）"),
    ("A", 70, 84, "A 档（达标，可交付）"),
    ("B", 55, 69, "B 档（可修改后过）"),
    ("C", 0, 54, "C 档（打回重做）"),
]

VERDICT_RANK = {"pass": 0, "revise": 1, "reject": 2}


def _load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"stage_weights": {"script": 0.25, "image": 0.20, "video": 0.20, "performance": 0.35}}


def _load_engine(stage: str):
    """Import a sibling engine by path, or the built-in performance engine."""
    spec_info = STAGE_ENGINE[stage]
    if spec_info["kind"] == "builtin":
        spec = importlib.util.spec_from_file_location(
            f"pipeline_{stage}_engine", ROOT / "scripts" / f"{spec_info['module']}.py")
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    engine_path = (ROOT.parent / spec_info["skill"] / "scripts"
                   / f"{spec_info['module']}.py")
    if not engine_path.exists():
        return None
    spec = importlib.util.spec_from_file_location(
        f"pipeline_{stage}_engine", engine_path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tier_for(score: float) -> tuple[str, str]:
    for code, low, high, label in TIERS:
        if low <= score <= high:
            return code, label
    return "C", TIERS[-1][3]


def _worst_verdict(verdicts: list[str]) -> str:
    if not verdicts:
        return "unknown"
    return max(verdicts, key=lambda v: VERDICT_RANK.get(v, 0))


def _normalize_metrics(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return {}


def review_stage(stage: str, payload: str | dict, platform: str, guard_verdict: str,
                 category: str = "", notes: str = "") -> dict:
    engine = _load_engine(stage)
    if engine is None:
        return {
            "available": False,
            "stage": stage,
            "stage_label": STAGE_LABEL[stage],
            "note": f"{STAGE_LABEL[stage]}阶段审核技能未安装，无法评分。",
        }
    if stage == "performance":
        report = engine.review(_normalize_metrics(payload), platform, guard_verdict, category, notes)
    else:
        report = engine.review(str(payload or ""), platform, guard_verdict)
    report["available"] = True
    report["stage"] = stage
    report["stage_label"] = STAGE_LABEL[stage]
    return report


def review_pipeline(payload: dict, platform: str, guard_verdict: str = "pass") -> dict:
    config = _load_config()
    default_weights = {"script": 0.25, "image": 0.20, "video": 0.20, "performance": 0.35}
    base_weights = config.get("stage_weights", default_weights)

    category_hint = str(payload.get("category") or "")
    notes_hint = str(payload.get("notes") or "")
    classification = category_classifier.classify(notes_hint, category_hint)
    category_key = classification["category"]
    category_label = classification["category_label"]
    profiles = config.get("category_weights", {})
    profile = profiles.get(category_key, profiles.get("unknown", {}))
    weights = {k: float(profile.get(k, base_weights.get(k, 1 / 4))) for k in base_weights}

    stages = payload.get("stages") or ["script", "image", "video", "performance"]
    texts = payload.get("texts", {})

    reports: dict[str, dict] = {}
    missing: list[str] = []
    available_scores: list[float] = []
    available_weights: list[float] = []
    verdicts: list[str] = []
    platform_label = "通用平台"

    for stage in stages:
        if stage not in STAGE_ENGINE:
            continue
        raw = texts.get(STAGE_INPUT_KEY[stage])
        if stage == "performance":
            metrics = _normalize_metrics(raw)
            engagement = sum(float(metrics.get(k) or 0) for k in
                             ("likes", "comments", "favorites", "shares", "danmaku"))
            plays = float(metrics.get("plays") or 0)
            if not metrics or (engagement <= 0 and plays <= 0):
                missing.append(stage)
                reports[stage] = {
                    "available": False,
                    "stage": stage,
                    "stage_label": STAGE_LABEL[stage],
                    "note": "未提供有效的后台表现数据（播放/点赞/互动），该阶段未评分。",
                }
                continue
        else:
            raw = (raw or "").strip()
            if not raw:
                missing.append(stage)
                reports[stage] = {
                    "available": False,
                    "stage": stage,
                    "stage_label": STAGE_LABEL[stage],
                    "note": f"未提供{STAGE_LABEL[stage]}观察记录，该阶段未评分。",
                }
                continue

        report = review_stage(stage, raw, platform, guard_verdict, category_hint, notes_hint)
        reports[stage] = report
        if not report.get("available"):
            missing.append(stage)
            continue
        verdicts.append(report.get("verdict", "unknown"))
        available_scores.append(float(report.get("composite", 0)))
        available_weights.append(float(weights.get(stage, 1 / len(stages))))
        platform_label = report.get("platform_label", platform_label)

    perf = reports.get("performance")
    perf_authoritative = bool(perf and perf.get("available"))
    if perf and perf.get("available") and perf.get("category"):
        category_key = perf["category"]
        category_label = perf.get("category_label", category_label)

    if perf_authoritative:
        composite = float(perf.get("composite", 0))
        tier, tier_label = perf.get("tier"), perf.get("tier_label")
        verdict = perf.get("verdict", _worst_verdict(verdicts))
    elif available_scores:
        total_w = sum(available_weights) or 1.0
        composite = round(
            sum(s * w for s, w in zip(available_scores, available_weights)) / total_w, 1)
        tier, tier_label = _tier_for(composite)
        verdict = _worst_verdict(verdicts)
    else:
        composite = 0.0
        tier, tier_label = _tier_for(composite)
        verdict = _worst_verdict(verdicts)

    if guard_verdict == "block":
        verdict = "reject"
        guard_block = True
    else:
        guard_block = False

    blockers, suggestions = [], []
    for stage, report in reports.items():
        if not report.get("available"):
            continue
        prefix = f"【{STAGE_LABEL[stage]}】"
        for b in report.get("blockers", []):
            blockers.append(prefix + b)
        for s in report.get("suggestions", []):
            suggestions.append(prefix + s)

    if guard_block:
        blockers.insert(0, "内容命中安全守卫拦截，整条链路不予通过。")

    return {
        "platform": platform,
        "platform_label": platform_label,
        "category": category_key,
        "category_label": category_label,
        "classification": {
            "ai_signals": classification["ai_signals"],
            "real_signals": classification["real_signals"],
            "note": classification["note"],
        },
        "stages": reports,
        "weights": {k: v for k, v in weights.items() if k in stages},
        "category_weights": weights,
        "missing": missing,
        "composite": composite,
        "tier": tier,
        "tier_label": tier_label,
        "verdict": verdict,
        "data_first": perf_authoritative,
        "blockers": blockers,
        "suggestions": suggestions,
        "guard_verdict": guard_verdict,
        "disclaimer": "全链路结论由专项审核引擎与真实后台数据汇总；有有效表现数据时以数据档位为准，内容六维分为诊断建议。结果为合规与优化参考，不替代人工最终判断。",
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Pipeline full-link reviewer")
    parser.add_argument("--platform", default="generic")
    parser.add_argument("--stage", default="chain",
                        choices=["script", "image", "video", "performance", "chain"])
    parser.add_argument("--script", default="")
    parser.add_argument("--image", default="")
    parser.add_argument("--video", default="")
    parser.add_argument("--performance", default="", help="JSON metrics object")
    parser.add_argument("--category", default="", help="Explicit category: ai / real / mixed")
    parser.add_argument("--notes", default="", help="Observation notes for category signals")
    parser.add_argument("--payload", help="JSON payload file with texts/stages")
    parser.add_argument("--guard-verdict", default="pass",
                        choices=["pass", "review", "block"])
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.payload:
        payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
    else:
        stages = (["script", "image", "video", "performance"]
                  if args.stage == "chain" else [args.stage])
        payload = {
            "stages": stages,
            "category": args.category,
            "notes": args.notes,
            "texts": {
                "script": args.script, "image": args.image, "video": args.video,
                "performance": args.performance,
            },
        }
    result = review_pipeline(payload, args.platform, args.guard_verdict)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

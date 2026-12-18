#!/usr/bin/env python3
"""
Pipeline-reviewer orchestrator.

Reuses the three sibling specialist reviewers as stage engines and aggregates
their per-stage reports into one full-link report:

    script (script-reviewer) -> image (image-reviewer) -> video (video-reviewer)

The orchestrator performs no pixel/audio analysis and invents no dimension
scores; every stage score comes from the corresponding specialist engine. The
orchestrator only decides routing scope, weighting, verdict precedence and
cross-stage consolidation.

Design rules
- Stage engines are located by relative path to sibling skills; a missing
  engine is reported as unavailable rather than crashing the pipeline.
- Verdict precedence: reject > revise > pass. A blocked guard verdict forces
  reject on the whole pipeline.
- Composite score is a weighted average over available stages; weights come
  from assets/pipeline_config.json.
- Missing stages are listed under `missing` and excluded from weighting.

Usage:
    python pipeline_review.py --platform douyin --stage chain \
        --script "..." --image "封面观察记录：..." --video "成片观察记录：..."
    python pipeline_review.py --payload review_payload.json --platform generic
"""

import argparse
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "assets" / "pipeline_config.json"

STAGE_ENGINE = {
    "script": {"skill": "script-reviewer", "module": "review_engine"},
    "image": {"skill": "image-reviewer", "module": "image_review_engine"},
    "video": {"skill": "video-reviewer", "module": "video_review_engine"},
}

STAGE_LABEL = {"script": "脚本", "image": "封面图", "video": "成片"}
STAGE_INPUT_KEY = {"script": "script", "image": "image", "video": "video"}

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
    return {"stage_weights": {"script": 0.34, "image": 0.33, "video": 0.33}}


def _load_engine(stage: str):
    """Import a sibling reviewer engine module by file path."""
    spec_info = STAGE_ENGINE[stage]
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
    worst = max(verdicts, key=lambda v: VERDICT_RANK.get(v, 0))
    return worst


def review_stage(stage: str, text: str, platform: str, guard_verdict: str) -> dict:
    engine = _load_engine(stage)
    if engine is None:
        return {
            "available": False,
            "stage": stage,
            "stage_label": STAGE_LABEL[stage],
            "note": f"{STAGE_LABEL[stage]}阶段审核技能未安装，无法评分。",
        }
    report = engine.review(text, platform, guard_verdict)
    report["available"] = True
    report["stage"] = stage
    report["stage_label"] = STAGE_LABEL[stage]
    return report


def review_pipeline(payload: dict, platform: str, guard_verdict: str = "pass") -> dict:
    config = _load_config()
    default_weights = {"script": 0.34, "image": 0.33, "video": 0.33}
    weights = config.get("stage_weights", default_weights)
    stages = payload.get("stages") or ["script", "image", "video"]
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
        text = (texts.get(STAGE_INPUT_KEY[stage]) or "").strip()
        if not text:
            missing.append(stage)
            reports[stage] = {
                "available": False,
                "stage": stage,
                "stage_label": STAGE_LABEL[stage],
                "note": f"未提供{STAGE_LABEL[stage]}观察记录，该阶段未评分。",
            }
            continue
        report = review_stage(stage, text, platform, guard_verdict)
        reports[stage] = report
        if not report.get("available"):
            missing.append(stage)
            continue
        verdicts.append(report.get("verdict", "unknown"))
        available_scores.append(float(report.get("composite", 0)))
        available_weights.append(float(weights.get(stage, 1 / len(stages))))
        platform_label = report.get("platform_label", platform_label)

    if available_scores:
        total_w = sum(available_weights) or 1.0
        composite = round(
            sum(s * w for s, w in zip(available_scores, available_weights)) / total_w,
            1,
        )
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
        "stages": reports,
        "weights": {k: v for k, v in weights.items() if k in stages},
        "missing": missing,
        "composite": composite,
        "tier": tier,
        "tier_label": tier_label,
        "verdict": verdict,
        "blockers": blockers,
        "suggestions": suggestions,
        "guard_verdict": guard_verdict,
        "disclaimer": "全链路结论由三个专项审核引擎阶段评分加权汇总，为合规与优化参考，不替代人工最终判断。",
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Pipeline full-link reviewer")
    parser.add_argument("--platform", default="generic")
    parser.add_argument("--stage", default="chain",
                        choices=["script", "image", "video", "chain"])
    parser.add_argument("--script", default="")
    parser.add_argument("--image", default="")
    parser.add_argument("--video", default="")
    parser.add_argument("--payload", help="JSON payload file with texts/stages")
    parser.add_argument("--guard-verdict", default="pass",
                        choices=["pass", "review", "block"])
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.payload:
        payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
    else:
        stages = ["script", "image", "video"] if args.stage == "chain" else [args.stage]
        payload = {
            "stages": stages,
            "texts": {"script": args.script, "image": args.image, "video": args.video},
        }
    result = review_pipeline(payload, args.platform, args.guard_verdict)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

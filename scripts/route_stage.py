#!/usr/bin/env python3
"""
Deterministic stage router for the pipeline-reviewer orchestrator.

Classifies a request into script / image / video / chain and suggests the
pipeline stages. This module performs no scoring and no guard evaluation; it
only exposes keyword signals and a conservative default so the orchestrator can
confirm the route against context.

Pipeline stages:
    script -> ["script"]
    image  -> ["image"]
    video  -> ["video"]
    chain  -> ["script", "image", "video"]

Usage:
    python route_stage.py --text "审核这条脚本，再看下封面和成片"
"""

import argparse
import json
import re
import sys

KEYWORDS = {
    "script": [
        "脚本", "台词", "口播稿", "文案", "解说词", "分镜", "剧本", "旁白", "稿子",
    ],
    "image": [
        "封面", "配图", "海报", "画面", "图片", "实拍图", "标注图", "道具图", "场景图", "封面图",
    ],
    "video": [
        "成片", "视频", "剪辑", "正片", "样片", "播片", "播一条", "片花", "影像",
    ],
    "performance": [
        "数据", "点赞", "播放", "后台", "账号表现", "作品表现", "互动数据", "涨粉", "完播",
        "评论数", "收藏数", "转发", "三连", "弹幕", "流量表现",
    ],
}

CHAIN_CUES = [
    "全链路", "整条", "一条龙", "全套", "脚本封面成片", "先", "再", "最后", "整套",
]

PRIORITY = ["chain", "video", "image", "performance", "script"]

PIPELINES = {
    "script": ["script"],
    "image": ["image"],
    "video": ["video"],
    "performance": ["performance"],
    "chain": ["script", "image", "video", "performance"],
    "unknown": [],
}


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _matched(text: str, words: list[str]) -> list[str]:
    return [w for w in words if w.lower() in text]


def classify(text: str) -> dict:
    normalized = _normalize(text)
    if not normalized:
        return {"intent": "unknown", "scores": {}, "signals": {},
                "pipeline": PIPELINES["unknown"], "note": "empty request"}

    signals = {stage: _matched(normalized, words) for stage, words in KEYWORDS.items()}
    scores = {stage: len(words) for stage, words in signals.items()}

    chain_hits = _matched(normalized, CHAIN_CUES)
    stage_hits = [s for s, n in scores.items() if n > 0]

    # Chain: explicit full-pipeline cue, or a multi-step cue spanning at least
    # two named stages.
    is_chain = ("全链路" in normalized or "一条龙" in normalized or "整套" in normalized)
    if not is_chain and len(chain_hits) >= 1 and len(stage_hits) >= 2:
        is_chain = True

    if is_chain:
        intent = "chain"
    else:
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], PRIORITY.index(kv[0])))
        intent = ranked[0][0] if ranked[0][1] > 0 else "unknown"

    note = ""
    if intent == "unknown":
        note = "信号不足；按保守单阶段处理并向用户确认方向。"
    elif intent == "chain":
        note = "全链路：脚本 → 封面图 → 成片。"

    return {
        "intent": intent,
        "scores": scores,
        "signals": signals,
        "chain_cues": chain_hits,
        "pipeline": PIPELINES[intent],
        "note": note,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Pipeline-reviewer stage router")
    parser.add_argument("--text", required=True, help="User request")
    args = parser.parse_args()
    print(json.dumps(classify(args.text), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

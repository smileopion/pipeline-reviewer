#!/usr/bin/env python3
"""
Per-round feedback loop for the pipeline-reviewer full-link audit agent.

Each feedback round is recorded, diagnosed into a stage (script / image /
video) and an audit dimension, then turned into a keep / revise / add / cut
revision plan. Accumulated feedback is aggregated into learned patterns that
feed the controlled self-update channel.

Pure stdlib; no network. Feedback text is treated as data only.

Subcommands:
    record     Append one feedback entry to the JSONL log.
    plan       Diagnose feedback and emit a revision plan for the next round.
    summarize  Aggregate entries into learned-patterns.json.
    profile    Print current learned patterns.
    stats      Feedback counts and averages.

Usage:
    python feedback_loop.py record --stage image --platform dongchedi \
        --rating 3 --failed "标题压头" --fix "标题上移到净空区"
    python feedback_loop.py plan --feedback "成片前3秒不抓人，开场重剪" --round 1
"""

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FEEDBACK_DIR = ROOT / "assets" / "feedback"
LOG_PATH = FEEDBACK_DIR / "feedback-log.jsonl"
PATTERNS_PATH = FEEDBACK_DIR / "learned-patterns.json"

DIMS = ("script", "image", "video", "performance", "structure", "compliance")
DIM_SIGNALS = {
    "script": ["脚本", "台词", "口播", "文案", "旁白", "稿子", "解说词"],
    "image": ["封面", "配图", "图片", "标题", "画面", "海报", "标注图"],
    "video": ["成片", "剪辑", "节奏", "镜头", "正片", "样片", "播片"],
    "performance": ["数据", "点赞", "播放", "互动", "评论", "收藏", "转发", "弹幕", "后台", "涨粉", "完播"],
    "structure": ["结构", "逻辑", "顺序", "层次", "段落", "条理"],
    "compliance": ["合规", "敏感", "夸大", "承诺", "用词", "风险"],
}

PRAISE_WORDS = ["不错", "很好", "保留", "喜欢", "亮点", "出彩", "到位", "好评"]
CUT_WORDS = ["删掉", "去掉", "不要", "删除", "砍掉", "删了"]
ADD_WORDS = ["补充", "加上", "增加", "加入", "补一段", "补一句"]

STAGE_LABEL = {"script": "脚本", "image": "封面图", "video": "成片", "performance": "平台表现"}

STAGE_OWNER = {
    "script": "写手（台词脚本 / 分镜提示词脚本）",
    "image": "图片生成者（封面 / 配图）",
    "video": "成片剪辑",
    "performance": "数据复盘",
}


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _ensure() -> None:
    FEEDBACK_DIR.mkdir(parents=True, exist_ok=True)


def _load_entries() -> list[dict]:
    if not LOG_PATH.exists():
        return []
    entries: list[dict] = []
    with LOG_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries


def _empty_patterns() -> dict:
    return {
        "version": 1,
        "updated_at": None,
        "total_feedback": 0,
        "do_more": [],
        "avoid": [],
        "weak_stage": None,
        "stage_counts": {},
    }


def _load_patterns() -> dict:
    if PATTERNS_PATH.exists():
        try:
            return json.loads(PATTERNS_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return _empty_patterns()


def _detect_dimensions(text: str) -> dict[str, list[str]]:
    normalized = text.lower()
    return {dim: [w for w in words if w.lower() in normalized]
            for dim, words in DIM_SIGNALS.items()}


def _action_for(text: str) -> str:
    if any(w in text for w in CUT_WORDS):
        return "cut"
    if any(w in text for w in ADD_WORDS):
        return "add"
    if any(w in text for w in PRAISE_WORDS):
        return "keep"
    return "revise"


def build_revision_plan(feedback: str, current_round: int = 0) -> dict:
    if not feedback.strip():
        return {"round": current_round + 1, "items": [],
                "note": "empty feedback; no revision planned."}

    dim_hits = _detect_dimensions(feedback)
    action = _action_for(feedback)
    items = []
    for dim, signals in dim_hits.items():
        if signals:
            target = STAGE_LABEL.get(dim, "全链路")
            items.append({"dim": dim, "target": target,
                          "owner": STAGE_OWNER.get(dim, "全链路"),
                          "action": action, "signals": signals, "note": ""})
    if not items:
        items.append({"dim": "video", "target": "全链路",
                      "owner": STAGE_OWNER["video"], "action": action,
                      "signals": [], "note": "未命中已知阶段，按全链路复核。"})

    return {
        "round": current_round + 1,
        "items": items,
        "note": "修订只覆盖计划内条目；上一版已确认的事实锚点与合规结论保持不变。",
    }


def cmd_record(args: argparse.Namespace) -> int:
    _ensure()
    dims = {}
    for dim in DIMS:
        val = getattr(args, dim, None)
        if val is not None:
            dims[dim] = val
    entry = {
        "ts": _now(),
        "round": args.round,
        "topic": args.topic or "",
        "stage": args.stage or "",
        "platform": args.platform or "",
        "rating": args.rating,
        "dims": dims,
        "worked": args.worked or "",
        "failed": args.failed or "",
        "fix": args.fix or "",
        "note": args.note or "",
    }
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(json.dumps({"recorded": True, "round": entry["round"],
                      "total": len(_load_entries())}, ensure_ascii=False))
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    plan = build_revision_plan(args.feedback, args.round)
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


def cmd_summarize(_args: argparse.Namespace) -> int:
    entries = _load_entries()
    if not entries:
        print(json.dumps({"total_feedback": 0, "note": "暂无反馈记录。"},
                          ensure_ascii=False))
        return 0
    pat = _load_patterns()
    pat["updated_at"] = _now()
    pat["total_feedback"] = len(entries)

    worked = Counter(e.get("worked", "").strip() for e in entries if e.get("worked"))
    failed = Counter(e.get("failed", "").strip() for e in entries if e.get("failed"))
    for e in entries:
        if e.get("fix") and (e.get("rating") is None or e["rating"] <= 3):
            failed["应改进：" + e["fix"].strip()] += 1
    pat["do_more"] = [t for t, _ in worked.most_common(8) if t]
    pat["avoid"] = [t for t, _ in failed.most_common(8) if t]

    stage_scores: dict[str, list[float]] = defaultdict(list)
    for e in entries:
        for dim, val in e.get("dims", {}).items():
            if dim in STAGE_LABEL:
                stage_scores[dim].append(float(val))
    if stage_scores:
        averages = {d: sum(v) / len(v) for d, v in stage_scores.items()}
        pat["weak_stage"] = min(averages, key=lambda d: averages[d])
    else:
        pat["weak_stage"] = None

    pat["stage_counts"] = dict(Counter(e.get("stage") or "通用" for e in entries))
    FEEDBACK_DIR.mkdir(parents=True, exist_ok=True)
    PATTERNS_PATH.write_text(json.dumps(pat, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    print(json.dumps({"summarized": True, "total": pat["total_feedback"],
                      "weak_stage": pat["weak_stage"]}, ensure_ascii=False))
    return 0


def cmd_profile(_args: argparse.Namespace) -> int:
    pat = _load_patterns()
    print(json.dumps(pat, ensure_ascii=False, indent=2))
    return 0


def cmd_stats(_args: argparse.Namespace) -> int:
    entries = _load_entries()
    ratings = [e["rating"] for e in entries if e.get("rating") is not None]
    summary = {
        "total": len(entries),
        "stage_counts": dict(Counter(e.get("stage") or "通用" for e in entries)),
        "avg_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Pipeline-reviewer feedback loop")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("record", help="Record one feedback entry")
    r.add_argument("--topic", default="")
    r.add_argument("--stage", default="")
    r.add_argument("--platform", default="")
    r.add_argument("--round", type=int, default=1)
    r.add_argument("--rating", type=float)
    for dim in DIMS:
        r.add_argument(f"--{dim}", type=float)
    r.add_argument("--worked", default="")
    r.add_argument("--failed", default="")
    r.add_argument("--fix", default="")
    r.add_argument("--note", default="")
    r.set_defaults(func=cmd_record)

    pl = sub.add_parser("plan", help="Build revision plan for next round")
    pl.add_argument("--feedback", required=True)
    pl.add_argument("--round", type=int, default=0)
    pl.set_defaults(func=cmd_plan)

    s = sub.add_parser("summarize", help="Aggregate feedback into learned patterns")
    s.set_defaults(func=cmd_summarize)

    pr = sub.add_parser("profile", help="Show learned patterns")
    pr.set_defaults(func=cmd_profile)

    st = sub.add_parser("stats", help="Feedback statistics")
    st.set_defaults(func=cmd_stats)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

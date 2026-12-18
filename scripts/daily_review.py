#!/usr/bin/env python3
"""
Daily data-testing and trend-refresh cycle for the pipeline-reviewer.

Videos are time-sensitive. Samples are OTHER people's public benchmark videos
browsed the previous evening (同行 / 竞品 / 热门公开视频), not the owner's
private creator-center works. This module does not read the network itself:
the browser session collects the publicly visible metrics, title, author, link
and observation notes, then this script normalizes samples, re-runs the
performance engine, buckets findings by owner (writer / image generator /
editor), archives a daily snapshot, and refreshes the reusable trend store
from the day's hot memes / formats / topics.

Sample schema:
    {"platform": "douyin", "category": "ai", "author": "...", "link": "...",
     "title": "...", "metrics": {"plays": 0, "likes": 1200, ...},
     "notes": "开场 / 形式 / 封面观察", "script_note": "...", "image_note": "..."}

Subcommands:
    collect        Evaluate today's samples, write a daily snapshot and digest.
    refresh-trends Merge supplied trend entries into assets/trends.json.
    digest         Read the latest snapshot and active trends for the handoff.

Usage:
    python daily_review.py collect --samples samples.json
    python daily_review.py refresh-trends --trends trends_input.json
    python daily_review.py digest
"""

import argparse
import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import performance_engine  # noqa: E402
import feedback_loop  # noqa: E402

FEEDBACK_DIR = ROOT / "assets" / "feedback"
TRENDS_PATH = ROOT / "assets" / "trends.json"
STANDARDS_PATH = ROOT / "assets" / "standards.json"
LOG_PATH = FEEDBACK_DIR / "feedback-log.jsonl"

OWNER_TO_DIMENSION = {"writer": "script", "image_generator": "image", "editor": "video"}
TOP_N = 12

CST = timezone(timedelta(hours=8))
OWNER_WRITER = feedback_loop.STAGE_OWNER["script"]
OWNER_IMAGE = feedback_loop.STAGE_OWNER["image"]
OWNER_EDITOR = feedback_loop.STAGE_OWNER["video"]

VALID_PLATFORMS = {"douyin", "kuaishou", "dongchedi", "bilibili"}


def _now() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def _ensure() -> None:
    FEEDBACK_DIR.mkdir(parents=True, exist_ok=True)


def _load_json(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _load_trends() -> dict:
    if TRENDS_PATH.exists():
        try:
            return json.loads(TRENDS_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"global": {"memes": [], "topics": []},
            "platforms": {p: {"memes": [], "formats": [], "topics": []}
                          for p in VALID_PLATFORMS}}


def _save_trends(trends: dict) -> None:
    TRENDS_PATH.write_text(json.dumps(trends, ensure_ascii=False, indent=2),
                           encoding="utf-8")


def _load_standards() -> dict:
    if STANDARDS_PATH.exists():
        try:
            return json.loads(STANDARDS_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"updated_at": None, "dimensions": {
        "script": {"owner": "写手", "do_more": [], "avoid": []},
        "image": {"owner": "图片生成者", "do_more": [], "avoid": []},
        "video": {"owner": "成片剪辑", "do_more": [], "avoid": []},
        "performance": {"owner": "数据复盘", "do_more": [], "avoid": []}}}


def _save_standards(standards: dict) -> None:
    STANDARDS_PATH.write_text(json.dumps(standards, ensure_ascii=False, indent=2),
                              encoding="utf-8")


def _merge_terms(target: list, items: list[str]) -> list:
    seen, merged = set(target), list(target)
    for item in items:
        item = item.strip()
        if item and item not in seen:
            seen.add(item)
            merged.append(item)
    return merged[:TOP_N]


def _owner_buckets() -> dict:
    return {o: {"blockers": [], "suggestions": []}
            for o in ("writer", "image_generator", "editor")}


def _map_gap_to_owner(blocker: str) -> str:
    text = blocker
    if any(k in text for k in ("封面", "配图", "标题", "画面主体", "构图", "配色")):
        return "image_generator"
    if any(k in text for k in ("剪辑", "节奏", "镜头衔接", "机位", "成片")):
        return "editor"
    # 钩子、选题、台词、互动引导等默认回到写手
    return "writer"


def evaluate_sample(sample: dict) -> dict:
    platform = sample.get("platform", "generic")
    metrics = sample.get("metrics", {})
    notes = sample.get("notes", "")
    category = sample.get("category", "")

    report = performance_engine.review(metrics, platform, "pass", category, notes)

    # Optional full-chain observations when the agent collected script/image/video notes.
    chain = None
    texts = {}
    for key in ("script", "image", "video"):
        if sample.get(f"{key}_note"):
            texts[key] = sample[f"{key}_note"]
    if texts:
        import pipeline_review
        chain = pipeline_review.review_pipeline(
            {"stages": list(texts.keys()), "category": category, "notes": notes,
             "texts": texts}, platform)

    buckets = _owner_buckets()
    for b in report.get("blockers", []):
        buckets[_map_gap_to_owner(b)]["blockers"].append(b)
    for s in report.get("suggestions", []):
        buckets[_map_gap_to_owner(s)]["suggestions"].append(s)

    if chain:
        for stage, stage_report in chain.get("stages", {}).items():
            if not stage_report.get("available"):
                continue
            owner_key = {"script": "writer", "image": "image_generator",
                         "video": "editor"}.get(stage)
            if owner_key:
                for b in stage_report.get("blockers", []):
                    buckets[owner_key]["blockers"].append(
                        f"【{stage_report.get('stage_label', stage)}】{b}")
                for s in stage_report.get("suggestions", []):
                    buckets[owner_key]["suggestions"].append(
                        f"【{stage_report.get('stage_label', stage)}】{s}")

    return {
        "source": "benchmark_public",
        "author": sample.get("author", ""),
        "link": sample.get("link", ""),
        "title": sample.get("title", ""),
        "platform": report["platform"],
        "platform_label": report["platform_label"],
        "category": report["category"],
        "category_label": report["category_label"],
        "tier": report["tier"],
        "tier_label": report["tier_label"],
        "verdict": report["verdict"],
        "composite": report["composite"],
        "metrics": report["metrics"],
        "engagement_rate": report["breakdown"].get("engagement_rate"),
        "owner_actions": buckets,
        "note": notes,
        "disclaimer": "样本为公开可见的他人视频数据，仅作对标参考；播放量在平台不公开时按 0 计，不臆造缺失数值。",
    }


def _refresh_standards(results: list[dict]) -> dict:
    standards = _load_standards()
    for result in results:
        high = result["tier"] in ("S+", "S") and result["verdict"] != "reject"
        for owner, parts in result["owner_actions"].items():
            dimension = OWNER_TO_DIMENSION.get(owner)
            if not dimension:
                continue
            # 硬伤 / 失分点无论样本档位都进 avoid；可延续优点按档位入 do_more/avoid。
            standards["dimensions"][dimension]["avoid"] = _merge_terms(
                standards["dimensions"][dimension].get("avoid", []),
                parts["blockers"])
            suggestion_bucket = "do_more" if high else "avoid"
            standards["dimensions"][dimension][suggestion_bucket] = _merge_terms(
                standards["dimensions"][dimension].get(suggestion_bucket, []),
                parts["suggestions"])
    standards["updated_at"] = _now()
    _save_standards(standards)
    return standards


def cmd_collect(args: argparse.Namespace) -> int:
    _ensure()
    payload = _load_json(args.samples)
    samples = payload.get("samples", [])
    date = payload.get("date") or datetime.now(CST).strftime("%Y-%m-%d")

    results = [evaluate_sample(s) for s in samples]

    counts = {"S+": 0, "S": 0, "A": 0, "B": 0, "C": 0}
    verdicts = {"pass": 0, "revise": 0, "reject": 0}
    owner_actions = _owner_buckets()
    for r in results:
        counts[r["tier"]] = counts.get(r["tier"], 0) + 1
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
        for owner, parts in r["owner_actions"].items():
            owner_actions[owner]["blockers"].extend(parts["blockers"])
            owner_actions[owner]["suggestions"].extend(parts["suggestions"])

    # Deduplicate owner actions while keeping order, blockers and suggestions apart.
    for owner, parts in owner_actions.items():
        for kind in ("blockers", "suggestions"):
            seen, dedup = set(), []
            for item in parts[kind]:
                if item not in seen:
                    seen.add(item)
                    dedup.append(item)
            parts[kind] = dedup

    standards = _refresh_standards(results)

    snapshot = {
        "date": date,
        "source": "benchmark_public",
        "generated_at": _now(),
        "sample_count": len(results),
        "tier_counts": counts,
        "verdict_counts": verdicts,
        "owner_actions": owner_actions,
        "samples": results,
    }

    snapshot_path = FEEDBACK_DIR / f"daily-{date}.json"
    snapshot_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2),
                             encoding="utf-8")

    # Archive a feedback-log entry per sample for later pattern aggregation.
    with LOG_PATH.open("a", encoding="utf-8") as f:
        for r in results:
            entry = {
                "ts": _now(), "round": 0, "topic": r["title"],
                "stage": "performance", "platform": r["platform"],
                "rating": {"S+": 5, "S": 5, "A": 4, "B": 3, "C": 2}.get(r["tier"], 3),
                "dims": {"performance": r["composite"]},
                "worked": "",
                "failed": "; ".join(
                    r["owner_actions"]["writer"]["blockers"] +
                    r["owner_actions"]["writer"]["suggestions"] +
                    r["owner_actions"]["image_generator"]["blockers"] +
                    r["owner_actions"]["image_generator"]["suggestions"]),
                "fix": "", "note": f"{r['category_label']} {r['tier_label']}",
            }
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    print(json.dumps({"collected": True, "date": date, "samples": len(results),
                      "tier_counts": counts, "verdict_counts": verdicts,
                      "standards_updated_at": standards.get("updated_at"),
                      "snapshot": str(snapshot_path)}, ensure_ascii=False, indent=2))
    return 0


def _normalize_entries(raw: list, bucket: str) -> list[dict]:
    entries = []
    for item in raw or []:
        if isinstance(item, str):
            item = {"term": item}
        term = (item.get("term") or "").strip()
        if not term:
            continue
        entries.append({
            "term": term,
            "type": item.get("type", bucket.rstrip("s")),
            "platforms": item.get("platforms", []),
            "note": item.get("note", ""),
            "first_seen": item.get("first_seen") or _now(),
            "strength": item.get("strength", "medium"),
            "stale": False,
        })
    return entries


def cmd_refresh_trends(args: argparse.Namespace) -> int:
    payload = _load_json(args.trends)
    trends = _load_trends()
    now = datetime.now(CST)

    global_memes = _normalize_entries(payload.get("global", {}).get("memes", []), "meme")
    global_topics = _normalize_entries(payload.get("global", {}).get("topics", []), "topic")
    trends["global"]["memes"] = _merge(trends["global"]["memes"], global_memes)
    trends["global"]["topics"] = _merge(trends["global"]["topics"], global_topics)

    supplied_platforms = payload.get("platforms", {})
    for platform, buckets in trends["platforms"].items():
        raw = supplied_platforms.get(platform, {})
        for bucket_key in ("memes", "formats", "topics"):
            merged = _merge(buckets[bucket_key], _normalize_entries(raw.get(bucket_key, []), bucket_key))
            buckets[bucket_key] = merged

    # Mark entries older than stale_hours as stale.
    stale_after = now - timedelta(hours=trends.get("stale_hours", 24))
    for group in (trends["global"]["memes"], trends["global"]["topics"]):
        _mark_stale(group, stale_after)
    for buckets in trends["platforms"].values():
        for group in buckets.values():
            _mark_stale(group, stale_after)

    trends["updated_at"] = _now()
    _save_trends(trends)
    total = sum(len(g) for g in trends["global"].values()) + \
        sum(len(v) for p in trends["platforms"].values() for v in p.values())
    print(json.dumps({"refreshed": True, "updated_at": trends["updated_at"],
                      "active_entries": total}, ensure_ascii=False, indent=2))
    return 0


def _merge(existing: list[dict], incoming: list[dict]) -> list[dict]:
    by_term = {e["term"]: e for e in existing}
    for entry in incoming:
        by_term[entry["term"]] = entry
    return list(by_term.values())


def _mark_stale(group: list[dict], stale_after: datetime) -> None:
    for entry in group:
        try:
            seen = datetime.fromisoformat(entry.get("first_seen", ""))
            entry["stale"] = seen < stale_after
        except (ValueError, TypeError):
            entry["stale"] = False


def cmd_digest(_args: argparse.Namespace) -> int:
    if not FEEDBACK_DIR.exists():
        print(json.dumps({"note": "暂无每日样本快照。"}, ensure_ascii=False))
        return 0
    snapshots = sorted(FEEDBACK_DIR.glob("daily-*.json"))
    latest = json.loads(snapshots[-1].read_text(encoding="utf-8")) if snapshots else None

    trends = _load_trends()
    active_trends = {"global": [], "platforms": {}}
    active_trends["global"] = [e for e in trends["global"]["memes"] + trends["global"]["topics"]
                               if not e.get("stale")]
    for platform, buckets in trends["platforms"].items():
        active_trends["platforms"][platform] = [
            e for group in buckets.values() for e in group if not e.get("stale")]

    standards = _load_standards()
    output = {"latest_snapshot": latest, "active_trends": active_trends,
              "trends_updated_at": trends.get("updated_at"),
              "standards": standards, "standards_updated_at": standards.get("updated_at")}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Daily data-testing and trend cycle")
    sub = parser.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect", help="Evaluate today's samples and archive snapshot")
    c.add_argument("--samples", required=True, help="JSON file with samples list")
    c.set_defaults(func=cmd_collect)

    t = sub.add_parser("refresh-trends", help="Merge trend entries into trends.json")
    t.add_argument("--trends", required=True, help="JSON file with trend entries")
    t.set_defaults(func=cmd_refresh_trends)

    d = sub.add_parser("digest", help="Latest snapshot + active trends handoff")
    d.set_defaults(func=cmd_digest)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

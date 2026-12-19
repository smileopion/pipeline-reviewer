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
GLOBAL_TREND_BUCKETS = ("memes", "topics", "script_types", "visual_language")
PLATFORM_TREND_BUCKETS = ("memes", "formats", "topics", "script_types", "visual_language")
TREND_TYPE_MAP = {"script_types": "script_type", "visual_language": "visual_language"}


def _now() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def _ensure() -> None:
    FEEDBACK_DIR.mkdir(parents=True, exist_ok=True)


def _load_json(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _default_trends() -> dict:
    return {"global": {b: [] for b in GLOBAL_TREND_BUCKETS},
            "platforms": {p: {b: [] for b in PLATFORM_TREND_BUCKETS}
                          for p in VALID_PLATFORMS}}


def _load_trends() -> dict:
    if TRENDS_PATH.exists():
        try:
            trends = json.loads(TRENDS_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            trends = _default_trends()
    else:
        trends = _default_trends()
    # Backfill any buckets missing from an older store so refresh/digest never KeyError.
    global_buckets = trends.setdefault("global", {})
    for b in GLOBAL_TREND_BUCKETS:
        global_buckets.setdefault(b, [])
    platforms = trends.setdefault("platforms", {})
    for p in VALID_PLATFORMS:
        buckets = platforms.setdefault(p, {})
        for b in PLATFORM_TREND_BUCKETS:
            buckets.setdefault(b, [])
    return trends


def _save_trends(trends: dict) -> None:
    TRENDS_PATH.write_text(json.dumps(trends, ensure_ascii=False, indent=2),
                           encoding="utf-8")


def _load_standards() -> dict:
    if STANDARDS_PATH.exists():
        try:
            return json.loads(STANDARDS_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"version": "1.0.0", "updated_at": None,
            "description": "从每日公开对标样本中实时归纳的视频审核标准：高表现样本的共性做法（do_more）与低量样本的失分点（avoid），按写手 / 图片生成者 / 成片维度沉淀。样本积累后再经受控自更新固化到 references/s-tier-conditions.md。",
            "dimensions": {
                "script": {"owner": "写手", "do_more": [], "avoid": [], "prompt_suggestions": []},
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
    if any(k in text for k in ("剪辑", "镜头衔接", "机位", "成片", "节奏控制")):
        return "editor"
    # 钩子、选题、台词、互动引导等默认回到写手
    return "writer"


def _tier_bands(rubric: dict, category: str, mode: str) -> list[dict]:
    """Threshold bands that anchored this sample's tier, in high-to-low order."""
    if mode == "partial_plays":
        return rubric["plays_tiers"]
    cat = category if category in rubric["categories"] else "real"
    return rubric["categories"][cat]["tiers"]


def _goal_for_category(rubric: dict, report: dict, mode: str) -> str:
    """Reusable conditions for the writer to reach this benchmark tier."""
    category = report["category"]
    category_label = report["category_label"]
    tier = report["tier"]
    bands = _tier_bands(rubric, category, mode)
    current = next((b for b in bands if b["id"] == tier), None)
    target = rubric["platforms"][report["platform"]]["engagement_target"]
    threshold = f"≥ {current['min']}" if current else "按当前档位口径"
    if mode == "partial_plays":
        anchor_line = f"播放档位进入 {tier} 需播放量 {threshold}；"
    elif mode == "missing":
        anchor_line = "当前数据不足，先补全可见后台指标后再对照门槛。"
    else:
        anchor_line = f"{category_label} 进入 {tier} 需点赞 {threshold}；"
    return (
        f"对标条件（供写手复刻）：{anchor_line}互动率目标 ≥{target}%（{report['platform_label']}）。"
        "内容要素：前 3 秒钩子点题、单一强选题、口语化有节奏、中段与结尾设互动引导；"
        "分镜景别机位与衔接写清，可直接落地。"
    )


def _gap_to_next(rubric: dict, report: dict, mode: str) -> dict:
    """What the sample still lacks to reach the next higher band, plus action."""
    tier = report["tier"]
    bands = _tier_bands(rubric, report["category"], mode)
    order = [b["id"] for b in bands]
    try:
        idx = order.index(tier)
    except ValueError:
        idx = -1
    if mode == "missing":
        return {"next_tier": None, "shortfall": None,
                "action": "先补全可见后台数据，再评估档位与改进动作。"}
    if idx < 0 or idx == len(bands) - 1:
        return {"next_tier": None, "shortfall": None,
                "action": "已处当前类别最低档，需从开场钩子、选题强度与互动引导整体重做。"}
    if idx == 0:
        return {"next_tier": None, "shortfall": None,
                "action": "已达爆款顶档，保持选题与表达节奏即可。"}
    higher = bands[idx - 1]
    metrics = report["metrics"]
    likes = metrics.get("likes", 0)
    plays = metrics.get("plays", 0)
    if mode == "partial_plays":
        shortfall = max(0, higher["min"] - plays)
        anchor = "播放"
        current = plays
    else:
        shortfall = max(0, higher["min"] - likes)
        anchor = "点赞"
        current = likes
    action = report.get("suggestions") or ["对照上一档门槛强化完播与互动话题，冲击更高档位。"]
    return {"next_tier": higher["id"], "shortfall": shortfall, "anchor": anchor,
            "current": current, "next_threshold": higher["min"],
            "action": action[0]}


def _build_attribution(sample: dict, report: dict) -> dict:
    """Explain why this benchmark sample sits at its likes/plays tier, and give
    the writer a reachable benchmark condition. Values come only from visible
    metrics; missing figures are not estimated."""
    metrics = report["metrics"]
    breakdown = report["breakdown"]
    mode = breakdown.get("data_complete")
    likes = metrics.get("likes", 0)
    plays = metrics.get("plays", 0)
    comments = metrics.get("comments", 0)
    favorites = metrics.get("favorites", 0)
    shares = metrics.get("shares", 0)
    danmaku = metrics.get("danmaku", 0)

    rubric = performance_engine.load_rubric()
    mode_label = "missing" if mode is False else mode

    metric_basis = (
        f"可见指标（{report['platform_label']}）：点赞 {likes}、评论 {comments}、收藏 {favorites}、"
        f"转发 {shares}、弹幕 {danmaku}、播放 {plays}；卡片层或详情页未公开的指标按 0 计，不估算。"
    )

    if mode is False:
        band_reason = ["播放量与互动均未公开，数据不足，按最低档处理，当前无法判断真实点赞/播放水平。"]
    elif mode == "partial":
        band_reason = [
            f"播放量平台未公开，按可见点赞 {likes} 落档：{report['category_label']} 点赞档位 "
            f"{report['tier']}（{report['tier_label']}）；互动率未核算。"]
    elif mode == "partial_plays":
        band_reason = [
            f"点赞在卡片层未公开，按可见播放 {plays} 落档：播放档位 {report['tier']}"
            f"（{report['tier_label']}）；可见互动项计入互动率，不套用未公开点赞门槛。"]
    else:
        rate = breakdown.get("engagement_rate")
        band_reason = [
            f"点赞 {likes} 落入 {report['category_label']} 点赞档位 {report['tier']}；播放 {plays}，"
            f"互动率 {rate}%；综合分按 0.6×点赞分 + 0.4×互动率分核算。"]

    drivers: list[str] = []
    if sample.get("script_type"):
        drivers.append(f"脚本类型：{sample['script_type']}")
    if sample.get("visual_note"):
        drivers.append(f"镜头语言：{sample['visual_note']}")
    if sample.get("notes"):
        drivers.append(f"观察记录：{sample['notes']}")

    return {
        "data_mode": mode_label,
        "metric_basis": metric_basis,
        "band_reason": band_reason,
        "driver_factors": drivers,
        "benchmark_goal": _goal_for_category(rubric, report, mode_label),
        "gap_to_next": _gap_to_next(rubric, report, mode_label),
        "caveat": "真实流量还受账号权重、发布时间、素材质量与投流等脚本外因素影响；归因仅作对标参考，不替代人工最终判断。",
    }


def evaluate_sample(sample: dict) -> dict:
    platform = sample.get("platform", "generic")
    metrics = sample.get("metrics", {})
    notes = sample.get("notes", "")
    category = sample.get("category", "")

    report = performance_engine.review(metrics, platform, "pass", category, notes)

    # Benchmark samples carry rough observation notes, not deliverable scripts /
    # covers / edits under review, so sibling content engines are not run
    # against them; only performance-derived actions are aggregated into standards.
    buckets = _owner_buckets()
    for b in report.get("blockers", []):
        buckets[_map_gap_to_owner(b)]["blockers"].append(b)
    for s in report.get("suggestions", []):
        buckets[_map_gap_to_owner(s)]["suggestions"].append(s)

    return {
        "source": "benchmark_public",
        "author": sample.get("author", ""),
        "link": sample.get("link", ""),
        "title": sample.get("title", ""),
        "platform": report["platform"],
        "platform_label": report["platform_label"],
        "category": report["category"],
        "category_label": report["category_label"],
        "script_type": sample.get("script_type", ""),
        "visual_note": sample.get("visual_note", ""),
        "tier": report["tier"],
        "tier_label": report["tier_label"],
        "verdict": report["verdict"],
        "composite": report["composite"],
        "metrics": report["metrics"],
        "engagement_rate": report["breakdown"].get("engagement_rate"),
        "attribution": _build_attribution(sample, report),
        "owner_actions": buckets,
        "note": notes,
        "disclaimer": "样本为公开可见的他人视频数据，仅作对标参考；播放量在平台不公开时按 0 计，不臆造缺失数值。",
    }


def _derive_prompt_suggestions(result: dict) -> list[str]:
    """Writer-side prompt suggestions from a high-tier sample's script type
    and observed editing / lens language. Low-tier observations are not promoted."""
    if not (result["tier"] in ("S+", "S") and result["verdict"] != "reject"):
        return []
    suggestions: list[str] = []
    script_type = (result.get("script_type") or "").strip()
    if script_type:
        suggestions.append(
            f"脚本类型「{script_type}」：借鉴其开场钩子与叙事结构，套用到本选题。")
    visual_note = (result.get("visual_note") or "").strip()
    if visual_note:
        suggestions.append(
            f"镜头语言「{visual_note}」：分镜提示词对应写明景别、机位与镜头衔接。")
    return suggestions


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
        # Writer-side prompt suggestions seeded from high-tier script type / lens language.
        standards["dimensions"]["script"]["prompt_suggestions"] = _merge_terms(
            standards["dimensions"]["script"].get("prompt_suggestions", []),
            _derive_prompt_suggestions(result))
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
            "type": item.get("type", TREND_TYPE_MAP.get(bucket, bucket.rstrip("s"))),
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

    for bucket in GLOBAL_TREND_BUCKETS:
        global_entries = _normalize_entries(payload.get("global", {}).get(bucket, []), bucket)
        trends["global"][bucket] = _merge(trends["global"][bucket], global_entries)

    supplied_platforms = payload.get("platforms", {})
    for platform, buckets in trends["platforms"].items():
        raw = supplied_platforms.get(platform, {})
        for bucket in PLATFORM_TREND_BUCKETS:
            merged = _merge(buckets[bucket], _normalize_entries(raw.get(bucket, []), bucket))
            buckets[bucket] = merged

    # Mark entries older than stale_hours as stale.
    stale_after = now - timedelta(hours=trends.get("stale_hours", 24))
    for group in trends["global"].values():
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
    active_trends["global"] = [e for group in trends["global"].values()
                               for e in group if not e.get("stale")]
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

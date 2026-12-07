#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据复盘 → 次日内容/视频规则（只读）。

由 next_day.py 调用，输出 content_feedback 字段给每日内容包构造脚本：
- 优先取「前一天」的复盘数据；前一天数据未就绪（无记录或触达过小）时，
  回看最多 7 天内最近一条有效记录，并明确标注 source_date / is_yesterday。
- 按 feedback-rules.json 的优先级选规则，每轮最多 1 个主变量，避免小样本过度拟合。
- 绝不发帖、不回评、不修改任何平台数据或复盘快照。
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HB = ROOT / "heyban"
CONFIG = HB / "config"


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _metric(snap: dict, path: str):
    """从复盘快照里按 a.b.c 路径取指标，缺失返回 None。"""
    cur = snap
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _compare(value, op: str, threshold) -> bool:
    if value is None or threshold is None:
        return False
    try:
        v, t = float(value), float(threshold)
    except (TypeError, ValueError):
        return False
    return {
        ">=": v >= t, "<=": v <= t,
        ">": v > t, "<": v < t, "==": v == t,
    }.get(op, False)


def _evidence(snap: dict) -> dict:
    posts = snap.get("posts", {}) or {}
    dy = ((posts.get("douyin") or {}).get("metrics") or {})
    xh = ((posts.get("xhs") or {}).get("metrics") or {})
    ov = ((posts.get("xhs") or {}).get("account_overview_7d") or {})
    a = snap.get("analysis", {}) or {}
    return {
        "reach": a.get("reach"),
        "engagement": a.get("engagement"),
        "engagement_rate": a.get("engagement_rate"),
        "douyin_views": dy.get("views"),
        "douyin_bounce_2s": dy.get("bounce_2s"),
        "douyin_completion_rate": dy.get("completion_rate"),
        "xhs_views": xh.get("views"),
        "xhs_cover_ctr": ov.get("cover_ctr"),
    }


def _publish_hint(snap: dict, cfg: dict) -> str:
    """只做提醒，不折算成内容规则；窗口外的历史发布不追责。"""
    posts = snap.get("posts", {}) or {}
    outside = []
    for p, label in (("douyin", "抖音"), ("xhs", "小红书")):
        raw = str((posts.get(p) or {}).get("published_at", ""))
        m = re.search(r"(\d{1,2}):(\d{2})", raw)
        if not m:
            continue
        minute = int(m.group(1)) * 60 + int(m.group(2))
        if p == "douyin":
            ok = (12 * 60 <= minute <= 13 * 60) or (18 * 60 <= minute <= 20 * 60)
        else:
            ok = 15 * 60 <= minute <= 16 * 60
        if not ok:
            outside.append(f"{label}{m.group(1).zfill(2)}:{m.group(2)}")
    if not outside:
        return "复盘日发布时间均在建议窗口内，继续按窗口发。"
    return f"复盘日 {', '.join(outside)} 在建议窗口外；{cfg.get('publish_hint', '')}"


def feedback_for(d: date) -> dict:
    """返回当天应使用的数据反馈规则；任何异常都安全关闭。"""
    cfg_path = CONFIG / "feedback-rules.json"
    if not cfg_path.exists():
        return {"enabled": False, "reason": "未配置 feedback-rules.json"}
    try:
        cfg = _load(cfg_path)
        src_cfg = cfg.get("source", {})
        hist_path = ROOT / src_cfg.get("history", "heyban/output/social-analytics/history.json")
        hist = _load(hist_path) if hist_path.exists() else []
    except Exception as e:
        return {"enabled": False, "reason": f"读取复盘数据失败：{type(e).__name__}"}

    min_reach = float(src_cfg.get("min_reach", 10))
    lookback = int(src_cfg.get("lookback_days", 7))
    by_date = {x.get("date"): x for x in hist if isinstance(x, dict) and x.get("date")}

    chosen, is_yesterday, reason = None, False, ""
    yesterday = (d - timedelta(days=1)).isoformat()
    cand = by_date.get(yesterday)
    if cand and (_metric(cand, "analysis.reach") or 0) >= min_reach:
        chosen, is_yesterday = cand, True
        reason = "使用前一天的复盘数据。"
    else:
        why_no = ("前一天无复盘记录" if not cand else
                  f"前一天触达 {_metric(cand, 'analysis.reach') or 0} 低于阈值 {min_reach:g}")
        for i in range(2, lookback + 1):
            day = (d - timedelta(days=i)).isoformat()
            s = by_date.get(day)
            if s and (_metric(s, "analysis.reach") or 0) >= min_reach:
                chosen = s
                reason = f"{why_no}，回看最近有效日 {day}（非前一天，仅供参考）。"
                break
        if chosen is None:
            return {
                "enabled": False,
                "reason": f"{why_no}，近 {lookback} 天也无有效触达数据；沿用默认内容与视频规则，不据此调整。",
                "source_date": None,
                "is_yesterday": False,
                "changes": [],
            }

    rules = cfg.get("priorities", [])
    fired = []
    for r in rules:
        cond = r.get("when", {})
        value = _metric(chosen, cond.get("metric", ""))
        if _compare(value, cond.get("op", ">="), cond.get("value")):
            label = r.get("reason_label") or cond.get("metric", "指标")
            try:
                why = r.get("why", "").format(
                    metric_label=label, value=value,
                    threshold=cond.get("value"),
                )
            except (KeyError, ValueError, TypeError):
                why = f"复盘显示 {label} {value}。"
            fired.append({
                "id": r.get("id", ""),
                "priority": r.get("priority", 99),
                "scope": r.get("scope", []),
                "title": r.get("title", ""),
                "copy_instruction": r.get("copy_instruction", ""),
                "video_instruction": r.get("video_instruction", ""),
                "patch_paths": r.get("patch_paths", []),
                "why": why,
            })
    fired.sort(key=lambda x: x["priority"])
    max_changes = int((cfg.get("guard") or {}).get("max_changes", 1))
    changes = fired[:max_changes]

    return {
        "enabled": bool(changes),
        "reason": reason if changes else reason + " 指标均未越过阈值，沿用默认规则。",
        "source_date": chosen.get("date"),
        "is_yesterday": is_yesterday,
        "collected_at": chosen.get("collected_at"),
        "evidence": _evidence(chosen),
        "changes": changes,
        "deferred": [x["id"] for x in fired[max_changes:]],
        "keeps": cfg.get("keeps", []),
        "publish_hint": _publish_hint(chosen, cfg),
        "guard": cfg.get("guard", {}),
        "version": cfg.get("version", ""),
    }


def main() -> int:
    ap = __import__("argparse").ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD，默认今天")
    args = ap.parse_args()
    d = date.fromisoformat(args.date) if args.date else date.today()
    print(json.dumps(feedback_for(d), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

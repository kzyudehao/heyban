#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
今日选题调度器：算出指定日期该写哪个板块、给出去重后的候选选题与写作规则摘要。

用法:
    python3 heyban/scripts/next_day.py                    # 今天
    python3 heyban/scripts/next_day.py --date 2026-11-10 # 指定日期
    python3 heyban/scripts/next_day.py --week            # 打印未来 7 天板块排期

每日自动化应先运行本脚本，把输出的 JSON 作为选题依据，再撰写 pack.json。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
OUTPUT = ROOT / "output"
WEEKDAY_CN = ["", "周一", "周二", "周三", "周四", "周五", "周六", "周日"]

try:
    from content_feedback import feedback_for as _feedback_for
except ImportError:  # 兼容以模块方式导入时 sys.path 未含 scripts 目录
    _feedback_for = None


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def pillar_for(d: date, topics: dict) -> str:
    return topics["rotation"]["weekday_pillar"].get(str(d.isocalendar().weekday), "career")


def used_recently(today: date, days: int = 30) -> set[str]:
    path = OUTPUT / "history.json"
    if not path.exists():
        return set()
    try:
        used = load(path).get("used", [])
    except Exception:
        return set()
    cutoff = (today - timedelta(days=days)).isoformat()
    return {u.get("topic_id", "") for u in used if u.get("date", "") >= cutoff}


def pick(topics: dict, pid: str, used: set[str], n: int = 3) -> list[dict]:
    pool = topics["pillars"][pid]["topics"]
    fresh = [t for t in pool if t["id"] not in used]
    # 同板块内按 ISO 周数轮转起点，避免每周挑到同一条
    offset = (date.today().isocalendar().week * 2) % max(len(pool), 1)
    ordered = fresh[offset:] + fresh[:offset] if fresh else pool
    return ordered[:n]


def recent_focuses(today: date, days: int = 4) -> list[str]:
    """近几天用过的配图功能焦点，供调度避开重复。"""
    path = OUTPUT / "index.json"
    if not path.exists():
        return []
    try:
        packs = load(path).get("packs", [])
    except Exception:
        return []
    cutoff = (today - timedelta(days=days)).isoformat()
    rows = [p for p in packs if p.get("date", "") < today.isoformat()
            and p.get("date", "") >= cutoff and p.get("_image_focus")]
    rows.sort(key=lambda p: p.get("date", ""), reverse=True)
    return [p["_image_focus"] for p in rows]


def recent_industries(today: date, days: int) -> list[str]:
    """近几天用过的行业示例看板，供调度避开重复。"""
    path = OUTPUT / "index.json"
    if not path.exists():
        return []
    try:
        packs = load(path).get("packs", [])
    except Exception:
        return []
    cutoff = (today - timedelta(days=days)).isoformat()
    rows = [p for p in packs if p.get("date", "") < today.isoformat()
            and p.get("date", "") >= cutoff and p.get("_industry")]
    rows.sort(key=lambda p: p.get("date", ""), reverse=True)
    return [p["_industry"] for p in rows]


def brand_mention_for(d: date) -> dict:
    """官网/优惠码的低频轮转与平台合规位置（配置缺失时安全关闭）。"""
    path = CONFIG / "brand-mention.json"
    if not path.exists():
        return {"enabled": False, "reason": "未配置 brand-mention.json"}
    cfg = load(path)
    facts = cfg.get("facts", {})
    cadence = cfg.get("cadence", {})
    weekdays = cadence.get("weekdays", [3, 5])
    enabled = d.isocalendar().weekday in weekdays
    # 找下一个露出日（最多找 14 天）
    nxt = None
    for i in range(1, 15):
        x = d + timedelta(days=i)
        if x.isocalendar().weekday in weekdays:
            nxt = x.isoformat()
            break
    copy = cfg.get("copy", {})
    return {
        "enabled": enabled,
        "date": d.isoformat(),
        "site": facts.get("site", ""),
        "site_name": facts.get("site_name", ""),
        "promo_code": facts.get("promo_code", ""),
        "promo_text": facts.get("promo_text", ""),
        "body_line": copy.get("body_line", "") if enabled else "",
        "comment_line": copy.get("comment_line", "") if enabled else "",
        "platforms": cfg.get("platforms", {}) if enabled else {},
        "next_mention_date": nxt,
        "rule": cadence.get("note", ""),
        "copy_rule": copy.get("rule", ""),
    }


def recent_discussion_points(today: date, days: int = 3) -> list[str]:
    path = OUTPUT / "index.json"
    if not path.exists():
        return []
    try:
        packs = load(path).get("packs", [])
    except Exception:
        return []
    cutoff = (today - timedelta(days=days)).isoformat()
    rows = [p for p in packs if p.get("date", "") < today.isoformat()
            and p.get("date", "") >= cutoff]
    rows.sort(key=lambda p: p.get("date", ""), reverse=True)
    used: list[str] = []
    for p in rows:
        used.extend(((p.get("discussion_plan") or {}).get("pain_points")) or [])
    return used


def discussion_plan_for(d: date) -> dict:
    """每日讨论参与计划：只读生成话术依据，不自动评论、不自动私信。"""
    path = CONFIG / "discussion-plan.json"
    if not path.exists():
        return {"enabled": False, "reason": "未配置 discussion-plan.json"}
    cfg = load(path)
    if not cfg.get("enabled", False):
        return {"enabled": False, "reason": "配置已关闭"}
    bm = brand_mention_for(d)
    points = list(cfg.get("topics", {}).get("pain_points", []))
    recent = recent_discussion_points(
        d, (cfg.get("rotation") or {}).get("exclude_recent_days", 3))
    fresh = [x for x in points if x not in recent] or points
    n = int((cfg.get("rotation") or {}).get("per_day", 3))
    offset = (d.toordinal() // 3) % max(len(fresh), 1)
    picked = fresh[offset:] + fresh[:offset]
    return {
        "enabled": True,
        "date": d.isoformat(),
        "manual_only": bool(cfg.get("manual_only", True)),
        "topics": list(cfg.get("topics", {}).get("primary", [])),
        "pain_points": picked[:n],
        "recent_excluded": recent,
        "quota": cfg.get("quota", {}),
        "voice": cfg.get("voice", ""),
        "reply_shape": list(cfg.get("reply_shape", [])),
        "heyban_rule": cfg.get("heyban_rule", ""),
        "platforms": cfg.get("platforms", {}),
        "brand_day": bool(bm.get("enabled")),
        "next_brand_date": bm.get("next_mention_date", ""),
        "site": bm.get("site", "") if bm.get("enabled") else "",
        "promo_code": bm.get("promo_code", "") if bm.get("enabled") else "",
        "promo_text": bm.get("promo_text", "") if bm.get("enabled") else "",
        "body_line": bm.get("body_line", "") if bm.get("enabled") else "",
        "comment_line": bm.get("comment_line", "") if bm.get("enabled") else "",
        "note": cfg.get("note", ""),
    }


# ---------------------------------------------------------------- 标题防重与热点信号
_NUM_UNIT_RE = re.compile(r"\d+\s*(?:人小队|人小组|张卡|小时|分钟|天|周|月|条|件|个|张|列|格|遍|次|篇|字|口|人|岁|句)")
_PUNCT_RE = re.compile(r"[《》「」『』（）()\[\]【】：:，,。？?！!、·#@\s]")


def _viral_cfg() -> dict:
    path = CONFIG / "viral-patterns.json"
    return load(path) if path.exists() else {}


def _recent_title_rows(d: date, days: int) -> list[dict]:
    path = OUTPUT / "history.json"
    if not path.exists():
        return []
    try:
        used = load(path).get("used", [])
    except Exception:
        return []
    cutoff = (d - timedelta(days=days)).isoformat()
    rows = [u for u in used if cutoff <= str(u.get("date", "")) < d.isoformat()
            and u.get("title")]
    rows.sort(key=lambda u: u.get("date", ""), reverse=True)
    return rows


def _norm_title(text: str) -> str:
    """标题归一化：去标点、数字统一成 #、人群标签统一成「人群」，只比骨架。"""
    s = _PUNCT_RE.sub("", str(text))
    for tok in _viral_cfg().get("title_novelty", {}).get("crowd_tokens", []):
        s = s.replace(tok, "人群")
    return re.sub(r"\d+", "#", s)


def _ngrams(s: str, n: int = 3) -> set[str]:
    return {s[i:i + n] for i in range(max(0, len(s) - n + 1))}


def _title_similarity(a: str, b: str) -> float:
    ga, gb = _ngrams(_norm_title(a)), _ngrams(_norm_title(b))
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def _core_phrases(title: str, lexicon: list[str]) -> set[str]:
    text = str(title)
    out = {p for p in lexicon if p and p in text}
    out.update(_NUM_UNIT_RE.findall(text))
    return out


def check_title_novelty(title: str, d: date | None = None, *, days: int | None = None,
                        threshold: float | None = None, max_shared: int | None = None) -> dict:
    """检查候选标题是否与近 N 天标题近重复。供自动化与构建器共用。"""
    d = d or date.today()
    nv = _viral_cfg().get("title_novelty", {})
    days = days if days is not None else int(nv.get("history_days", 14))
    threshold = threshold if threshold is not None else float(nv.get("similarity_threshold", 0.34))
    max_shared = max_shared if max_shared is not None else int(nv.get("max_shared_core_phrases", 1))
    lexicon = list(nv.get("core_phrase_lexicon", []))
    rows = _recent_title_rows(d, days)
    conflicts = []
    for row in rows:
        old = row.get("title", "")
        sim = round(_title_similarity(title, old), 3)
        shared = sorted(_core_phrases(title, lexicon) & _core_phrases(old, lexicon))
        if sim >= threshold or len(shared) > max_shared:
            conflicts.append({
                "date": row.get("date", ""), "title": old,
                "similarity": sim, "shared_core_phrases": shared,
            })
    return {
        "title": title,
        "ok": not conflicts,
        "date": d.isoformat(),
        "window_days": days,
        "similarity_threshold": threshold,
        "max_shared_core_phrases": max_shared,
        "recent_titles": [{"date": r.get("date", ""), "title": r.get("title", "")} for r in rows],
        "conflicts": conflicts,
        "rule": nv.get("rule", ""),
    }


def title_guard_for(d: date, topics: dict | None = None) -> dict:
    """给写稿环节用的防重提示：近重复核心词组、骨架与建议换用的标题公式。"""
    nv = _viral_cfg().get("title_novelty", {})
    rows = _recent_title_rows(d, int(nv.get("history_days", 14)))
    lexicon = list(nv.get("core_phrase_lexicon", []))
    phrase_freq: dict[str, int] = {}
    skeleton_freq: dict[str, int] = {}
    for row in rows:
        title = row.get("title", "")
        for phrase in _core_phrases(title, lexicon):
            phrase_freq[phrase] = phrase_freq.get(phrase, 0) + 1
        sk = _norm_title(title)
        skeleton_freq[sk] = skeleton_freq.get(sk, 0) + 1
    repeated = sorted((p for p, c in phrase_freq.items() if c >= 2),
                      key=lambda p: (-phrase_freq[p], p))
    repeated_skeletons = [{"skeleton": s, "count": c} for s, c in skeleton_freq.items() if c >= 2]
    topic_cfg = topics or load(CONFIG / "topics.json")
    formulas = list(topic_cfg.get("title_formulas", []))
    n = min(int(nv.get("formula_suggestions", 2)), len(formulas))
    offset = d.toordinal() % max(len(formulas), 1)
    suggestions = [formulas[(offset + i) % len(formulas)] for i in range(n)]
    return {
        "date": d.isoformat(),
        "window_days": int(nv.get("history_days", 14)),
        "recent_titles": [{"date": r.get("date", ""), "title": r.get("title", "")} for r in rows],
        "repeated_core_phrases": repeated,
        "banned_core_phrases": repeated,
        "repeated_skeletons": repeated_skeletons,
        "formula_suggestions": suggestions,
        "exclude_formula_recent_days": int(nv.get("formula_exclude_recent_days", 3)),
        "rule": nv.get("rule", ""),
    }


def trend_brief_for(d: date, industry: str = "", pillar: str = "", crowd: str = "") -> dict:
    """把热点新闻检索与行业协作痛点检索变成当天固定查询词。"""
    cfg = _viral_cfg()
    tpl = cfg.get("trend_query_templates", {})
    subs = {
        "industry": industry or "小团队",
        "pillar": pillar or "职场",
        "crowd": crowd or "打工人",
        "month": d.month,
        "week": d.isocalendar().week,
        "date": d.isoformat(),
    }

    def fill(kind: str) -> list[str]:
        out = []
        for t in tpl.get(kind, []):
            try:
                out.append(str(t).format(**subs))
            except (KeyError, IndexError, ValueError):
                out.append(str(t))
        return out

    pain_map = cfg.get("industry_pain_points", {})
    pains = pain_map.get(industry) or pain_map.get("default", [])
    return {
        "date": d.isoformat(),
        "industry": industry,
        "pillar": pillar,
        "news_queries": fill("news"),
        "pain_queries": fill("pain"),
        "benchmark_queries": fill("benchmark"),
        "industry_pain_points": list(pains),
        "title_grounding_prompt": cfg.get("title_grounding_prompt", ""),
    }


def account_reference_for(d: date, n: int = 2) -> dict:
    """从原有运营账号的本地成稿库里轮转取 2 条，作为场景/收口参考（不借标题）。"""
    path = CONFIG / "account-archive.json"
    if not path.exists():
        return {"enabled": False, "reason": "未配置 account-archive.json"}
    cfg = load(path)
    entries = list(cfg.get("entries", []))
    recent_titles = {r.get("title", "") for r in _recent_title_rows(d, 14)}
    fresh = [e for e in entries
             if str(e.get("date", "")) < d.isoformat() and e.get("title") not in recent_titles]
    if not fresh:
        fresh = entries
    offset = d.toordinal() % max(len(fresh), 1)
    picked = [fresh[(offset + i) % len(fresh)] for i in range(min(n, len(fresh)))]
    return {
        "enabled": True,
        "source": cfg.get("source", ""),
        "profile_url": cfg.get("profile_url", ""),
        "profile_nickname": cfg.get("profile_nickname", ""),
        "access_note": cfg.get("access_note", ""),
        "voice_traits": list(cfg.get("voice_traits", [])),
        "scene_bank": list(cfg.get("scene_bank", [])),
        "interaction_bank": list(cfg.get("interaction_bank", [])),
        "overused_phrases": list(cfg.get("overused_phrases", [])),
        "usage_rule": cfg.get("usage_rule", ""),
        "total_entries": len(entries),
        "picked": picked,
    }


def build(d: date) -> dict:
    topics = load(CONFIG / "topics.json")
    viral = load(CONFIG / "viral-patterns.json")
    pid = pillar_for(d, topics)
    used = used_recently(d)
    ib_path = CONFIG / "industry-boards.json"
    ib = load(ib_path) if ib_path.exists() else {}
    industries = ib.get("industries", {})
    isel = ib.get("selection", {})
    recent_ind = recent_industries(d, isel.get("exclude_recent_days", 4)) if industries else []
    preferred = isel.get("pillar_preference", {}).get(pid, "")
    ids = sorted(industries)
    rotation = ids[d.toordinal() % len(ids)] if ids else ""
    fresh = [x for x in ids if x not in recent_ind]
    if preferred and preferred in fresh:
        industry_suggested = preferred
    elif fresh:
        industry_suggested = fresh[d.toordinal() % len(fresh)]
    else:
        industry_suggested = rotation
    focus_cfg = load(CONFIG / "image-focus.json") if (CONFIG / "image-focus.json").exists() else {}
    focuses = focus_cfg.get("focuses", {})
    recent = recent_focuses(d, focus_cfg.get("selection", {}).get("exclude_recent_days", 4))
    fb = focus_cfg.get("selection", {}).get("pillar_fallback", {}).get(pid, "")
    focus_suggested = fb or (sorted(focuses)[d.toordinal() % len(focuses)] if focuses else "")
    pillar_name = topics["pillars"][pid]["name"]
    pillar_kw = viral.get("pillar_keywords", {}).get(pid, "职场")
    crowd_hint = "打工人"
    try:
        crowd_hint = next((t.get("crowd", "") for t in pick(topics, pid, used, 1)
                           if t.get("crowd")), "打工人")
    except Exception:
        pass
    trend_brief = trend_brief_for(d, industry_suggested, pillar_kw, crowd_hint)
    search_today = [pillar_kw]
    for key in ("news_queries", "pain_queries", "benchmark_queries"):
        if trend_brief.get(key):
            search_today.append(trend_brief[key][0])
    title_guard = title_guard_for(d, topics)
    return {
        "date": d.isoformat(),
        "weekday": WEEKDAY_CN[d.isocalendar().weekday],
        "iso_week": d.isocalendar().week,
        "pillar_id": pid,
        "pillar": topics["pillars"][pid]["name"],
        "core": topics["pillars"][pid]["core"],
        "board": topics["pillars"][pid]["board"],
        "image_focus_suggested": focus_suggested,
        "image_focus_recent": recent,
        "image_focus_options": [
            {"id": k, "badge": v.get("badge", ""), "label": v.get("label", ""),
             "hint": v.get("hint", ""), "keywords": v.get("keywords", [])}
            for k, v in focuses.items()
        ],
        "industry_suggested": industry_suggested,
        "industry_recent": recent_ind,
        "industry_options": [
            {"id": k, "name": v.get("name", ""), "scene": v.get("scene", ""),
             "template_category": v.get("template_category", ""),
             "views": [ib.get("view_ids", {}).get(x, x) for x in v.get("views", [])],
             "cards": sum(len(c["cards"]) for c in v.get("lists", []))}
            for k, v in industries.items()
        ],
        "suggested_topics": pick(topics, pid, used),
        "used_topic_ids_recent_30d": sorted(x for x in used if x),
        "search_keywords": viral["search_keywords"],
        "search_keywords_today": search_today,
        "trend_brief": trend_brief,
        "account_reference": account_reference_for(d),
        "title_guard": title_guard,
        "benchmark_accounts": viral["benchmark_accounts"],
        "hooks": viral["hooks"],
        "structures": viral["structures"],
        "emotions": viral["emotions"],
        "cover_styles": viral["cover_styles"],
        "discussion_prompts": viral["discussion_prompts"],
        "checklist": viral["checklist"],
        "crowd_tags": topics["crowd_tags"],
        "title_formulas": topics["title_formulas"],
        "hashtag_pool": topics["hashtag_pool"],
        "sample_cards": topics["sample_cards"],
        "xhs_publish_window": topics["account"]["xhs_publish_window"],
        "brand_mention": brand_mention_for(d),
        "discussion_plan": discussion_plan_for(d),
        "content_feedback": _feedback_for(d) if _feedback_for else {
            "enabled": False, "reason": "content_feedback 模块不可用"
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD，默认今天")
    ap.add_argument("--week", action="store_true", help="打印未来 7 天板块排期")
    ap.add_argument("--check-title", help="检查候选标题是否与近 14 天标题近重复，输出 JSON")
    args = ap.parse_args()
    topics = load(CONFIG / "topics.json")
    d = date.fromisoformat(args.date) if args.date else date.today()
    if args.check_title:
        print(json.dumps(check_title_novelty(args.check_title, d), ensure_ascii=False, indent=2))
        return 0
    if args.week:
        for i in range(7):
            x = d + timedelta(days=i)
            pid = pillar_for(x, topics)
            print(f'{x.isoformat()}  {WEEKDAY_CN[x.isocalendar().weekday]}  {topics["pillars"][pid]["name"]}')
        return 0
    print(json.dumps(build(d), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

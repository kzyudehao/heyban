#!/usr/bin/env python3
"""抖音 / 小红书 / B站 / 知乎已发布内容数据复盘（只读，多日历史看板）。

从本机已授权的创作平台页面读取已发布内容的公开数据，保存每日原始快照到
output/social-analytics/，并生成可按日期切换查看的看板 social-analytics.html。

边界：
- 只读，不发帖、不回复评论、不修改平台数据；
- 不打印、不落盘任何 Cookie；登录态复用 config/social_auth/<platform>/；
- 平台页面无权限或登录态失效时如实标注，不编造数据；
- 四平台均已保存扫码登录态；B站 / 知乎从创作中心稿件管理只读采集，页面未返回的指标显示「—」、不伪造数字。

用法：
  python3 scripts/social_analytics.py                 # 复盘昨天（没有则最近已发布日）
  python3 scripts/social_analytics.py --date 2026-11-21
  python3 scripts/social_analytics.py --all           # 刷新全部已发布日（自动化每日调用）
  python3 scripts/social_analytics.py --no-collect    # 只用已有快照重建看板
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HB = ROOT / "heyban"
CFG = json.loads((HB / "config" / "social-publish.json").read_text(encoding="utf-8"))
STATE_FILE = ROOT / CFG["state_file"]
AUTH_ROOT = ROOT / CFG["auth_dir"]
OUT = HB / "output" / "social-analytics"
HTML_OUT = HB / "social-analytics.html"
COLLECT_PLATFORMS = ("douyin", "xhs", "bilibili", "zhihu")
PLATFORM_NAMES = {"douyin": "抖音", "xhs": "小红书", "bilibili": "B站", "zhihu": "知乎"}
SCOPE_NOTE = ("四平台均为只读采集：抖音/小红书创作中心、B站稿件管理、知乎内容管理。"
              "平台页面未返回或权限不足的指标显示「—」，不用估算值补齐。")

XHS_STAT_KEYS = ["views", "comments", "likes", "collects", "shares"]
DY_LABELS = {
    "播放": "views", "点赞": "likes", "评论": "comments", "分享": "shares",
    "收藏": "collects", "完播率": "completion_rate", "2秒跳出率": "bounce_2s", "吸粉量": "followers_gained",
}
# B站稿件卡片上的 title 属性就是指标名，映射成统一字段；弹幕/硬币单列保留。
BILI_LABELS = {
    "播放": "views", "点赞": "likes", "评论": "comments", "收藏": "collects",
    "分享": "shares", "弹幕": "danmaku", "硬币": "coins",
}
# 知乎内容管理里「赞同」和「喜欢」是两个独立指标，不能合并成一个点赞数。
ZHIHU_LABELS = {"阅读": "views", "赞同": "likes", "评论": "comments",
                "收藏": "collects", "喜欢": "love"}
MAX_DAYS = 60  # 批量刷新时最多回溯的天数，防止自动化单次跑太久


def num(s: str):
    s = (s or "").strip().replace(",", "")
    if not s:
        return None
    if s.endswith("%"):
        try:
            return float(s[:-1])
        except ValueError:
            return None
    try:
        return int(s) if "." not in s else float(s)
    except ValueError:
        return None


def read_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}


def published_for(target: str) -> dict:
    state = read_state()
    return {p: v for p, v in state.get(target, {}).items() if v.get("status") == "success"}


def published_dates() -> list[str]:
    state = read_state()
    return sorted(d for d, pv in state.items()
                  if isinstance(pv, dict) and any(
                      isinstance(v, dict) and v.get("status") == "success" for v in pv.values()))


def open_ctx(pw, platform: str):
    return pw.chromium.launch_persistent_context(
        user_data_dir=str(AUTH_ROOT / platform),
        headless=True,
        executable_path=CFG["chrome"] if Path(CFG["chrome"]).exists() else None,
        args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
        locale="zh-CN",
        viewport={"width": 1440, "height": 1000},
    )


def collect_douyin(page, title: str, shot_dir: Path) -> dict:
    page.goto("https://creator.douyin.com/creator-micro/content/manage", wait_until="domcontentloaded", timeout=60000)
    time.sleep(8)
    card_text = page.evaluate(
        """(t) => {
            const cards=[...document.querySelectorAll('[class*=video-card-]')]
              .filter(e=>e.innerText && e.innerText.includes(t));
            return cards.length ? cards[cards.length-1].innerText : '';
        }""", title)
    if not card_text:
        raise RuntimeError(f"抖音作品管理页未找到标题包含「{title}」的作品")
    metrics = {}
    for label, key in DY_LABELS.items():
        m = re.search(re.escape(label) + r"\s*\n\s*([0-9.]+%?)", card_text)
        if m:
            metrics[key] = num(m.group(1))
    tm = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日\s+(\d{2}:\d{2})", card_text)
    page.screenshot(path=str(shot_dir / "douyin-manage.png"))
    return {
        "title": title,
        "published_at": tm.group(0) if tm else "",
        "metrics": metrics,
        "source": "抖音创作者中心 · 内容管理（作品卡片）",
        "source_url": "https://creator.douyin.com/creator-micro/content/manage",
        "evidence": "douyin-manage.png",
    }


def collect_xhs(page, title: str, shot_dir: Path) -> dict:
    page.goto("https://creator.xiaohongshu.com/new/note-manager", wait_until="domcontentloaded", timeout=60000)
    time.sleep(7)
    notes = page.evaluate(
        """() => [...document.querySelectorAll('.note-card')].map(c=>({
            title: c.querySelector('.note-card__title')?.innerText || '',
            time: c.querySelector('.note-card__time')?.innerText || '',
            stats: [...c.querySelectorAll('.note-card__stat span')].map(s=>s.innerText.trim())
        }))""")
    hit = next((n for n in notes if title in n["title"] or n["title"] in title), None)
    if not hit:
        raise RuntimeError(f"小红书笔记管理页未找到标题包含「{title}」的笔记")
    stats = hit["stats"][:5]
    metrics = {k: num(v) for k, v in zip(XHS_STAT_KEYS, stats)}
    page.screenshot(path=str(shot_dir / "xhs-note-manager.png"))

    page.goto("https://creator.xiaohongshu.com/new/home", wait_until="domcontentloaded", timeout=60000)
    time.sleep(5)
    body = page.locator("body").inner_text()
    period = re.search(r"统计周期\s+([\d\-]+\s*至\s*[\d\-]+)", body)
    overview = {"period": period.group(1) if period else ""}
    for label, key in [
        ("曝光数", "impressions"), ("观看数", "views"), ("封面点击率", "cover_ctr"),
        ("点赞数", "likes"), ("评论数", "comments"), ("收藏数", "collects"),
        ("分享数", "shares"), ("净涨粉", "net_followers"), ("主页访客", "profile_visits"),
    ]:
        m = re.search(re.escape(label) + r"\s*\n\s*([0-9.]+%?)", body)
        if m:
            overview[key] = num(m.group(1))
    page.screenshot(path=str(shot_dir / "xhs-home.png"))

    others = []
    for n in notes:
        if n is hit or n["title"] == hit["title"]:
            continue
        vals = n["stats"][:5]
        others.append({
            "title": n["title"], "published_at": n["time"],
            "metrics": {k: num(v) for k, v in zip(XHS_STAT_KEYS, vals)},
        })
    return {
        "title": hit["title"],
        "published_at": hit["time"],
        "metrics": metrics,
        "account_overview_7d": overview,
        "other_notes": others[:5],
        "source": "小红书创作服务平台 · 笔记管理 / 账号概览",
        "source_url": "https://creator.xiaohongshu.com/new/note-manager",
        "evidence": "xhs-note-manager.png",
        "limitation": "内容分析页显示「暂未开通数据权限」，单篇数据仅取笔记管理列表可见指标。",
    }


def collect_bilibili(page, title: str, shot_dir: Path) -> dict:
    """B站创作中心 → 内容管理 → 稿件管理：从稿件卡片只读读取指标。"""
    page.goto("https://member.bilibili.com/platform/home", wait_until="domcontentloaded", timeout=60000)
    time.sleep(5)
    try:
        if not page.locator(".article-card").count():
            page.get_by_text("内容管理", exact=True).first.click(timeout=5000)
            time.sleep(4)
    except Exception:
        pass
    page.wait_for_selector(".article-card", timeout=15000)
    cards = page.locator(".article-card").all()
    hit = next((c for c in cards if title in (c.inner_text() or "")), None)
    if not hit:
        raise RuntimeError(f"B站稿件管理页未找到标题包含「{title}」的稿件")
    metrics = {}
    for st in hit.locator(".view-stat").all():
        key = BILI_LABELS.get((st.get_attribute("title") or "").strip())
        v = st.locator(".icon-text").first.inner_text() if st.locator(".icon-text").count() else ""
        if key and v:
            metrics[key] = num(v)
    pub = hit.locator(".pubdate .date").first.inner_text() if hit.locator(".pubdate .date").count() else ""
    href = hit.locator('a[href*="/video/BV"]').first.get_attribute("href") if hit.locator('a[href*="/video/BV"]').count() else ""
    page.screenshot(path=str(shot_dir / "bilibili-articles.png"))
    return {
        "title": title,
        "published_at": pub.strip(),
        "url": ("https:" + href) if href and href.startswith("//") else (href or ""),
        "metrics": metrics,
        "source": "B站创作中心 · 内容管理 / 稿件管理（稿件卡片）",
        "source_url": "https://member.bilibili.com/platform/home",
        "evidence": "bilibili-articles.png",
        "limitation": "卡片只展示累计值；单稿趋势页需平台额外权限，未作估算。",
    }


def collect_zhihu(page, title: str, shot_dir: Path, published_at: str = "") -> dict:
    """知乎创作中心 → 内容管理 → 文章：从内容卡片只读读取指标。"""
    page.goto("https://www.zhihu.com/creator/manage/creation/article",
              wait_until="domcontentloaded", timeout=60000)
    time.sleep(7)
    cards = page.locator("[class*='CreationManage-CreationCard']").all()
    hit = next((c for c in cards if title in (c.inner_text() or "")), None)
    if not hit:
        raise RuntimeError(f"知乎内容管理页未找到标题包含「{title}」的文章")
    text = hit.inner_text() or ""
    metrics = {}
    for label, key in ZHIHU_LABELS.items():
        m = re.search(r"([0-9.,]+)\s*\n\s*" + re.escape(label), text)
        if m:
            metrics[key] = num(m.group(1))
    rel = re.search(r"发布于\s*([^\n]+)", text)
    page.screenshot(path=str(shot_dir / "zhihu-articles.png"))
    return {
        "title": title,
        "published_at": published_at or (rel.group(1).strip() if rel else ""),
        "published_label": rel.group(1).strip() if rel else "",
        "metrics": metrics,
        "source": "知乎创作中心 · 内容管理 / 文章（内容卡片）",
        "source_url": "https://www.zhihu.com/creator/manage/creation/article",
        "evidence": "zhihu-articles.png",
        "limitation": "内容卡片显示相对发布时间；精确发布时间取本机发布记录，指标为采集时点快照。",
    }


def totals(posts: dict) -> dict:
    """从当日各平台指标汇总触达/互动，供趋势表与诊断共用。"""
    reach = 0
    engagement = 0
    for p in COLLECT_PLATFORMS:
        m = (posts.get(p) or {}).get("metrics", {}) or {}
        reach += m.get("views") or 0
        # 知乎「喜欢」与「赞同」分列，两者都算正向互动；B站弹幕/硬币不计入互动总数。
        engagement += sum(m.get(k) or 0 for k in ("likes", "comments", "collects", "shares", "love"))
    return {
        "reach": reach,
        "engagement": engagement,
        "engagement_rate": round(engagement / reach * 100, 2) if reach else 0,
    }


def in_window(platform: str, minute: int) -> bool:
    """按 social-publish.json 的窗口判断；平台改时间只改配置，不改这里的逻辑。"""
    text = window_text(platform)
    for part in re.split(r"[/,，;；]", text):
        m = re.search(r"(\d{1,2}):(\d{2})\s*[-~—至]\s*(\d{1,2}):(\d{2})", part)
        if not m:
            continue
        start = int(m.group(1)) * 60 + int(m.group(2))
        end = int(m.group(3)) * 60 + int(m.group(4))
        if start <= minute <= end:
            return True
    return False


def window_text(platform: str) -> str:
    return CFG["platforms"][platform]["window"]


def analyze(snapshot: dict) -> dict:
    """数据驱动的通用诊断：只基于当日真实指标，不引用任何具体稿件内容。"""
    posts = snapshot["posts"]
    dy = (posts.get("douyin") or {}).get("metrics", {}) or {}
    xh = (posts.get("xhs") or {}).get("metrics", {}) or {}
    ov = (posts.get("xhs") or {}).get("account_overview_7d", {}) or {}
    t = totals(posts)
    reach, engagement = t["reach"], t["engagement"]
    insights = []

    views = [(PLATFORM_NAMES[p], ((posts.get(p) or {}).get("metrics") or {}).get("views"))
             for p in COLLECT_PLATFORMS]
    views = [(n, v) for n, v in views if v is not None]
    if len(views) >= 2 and any(v for _, v in views):
        ordered = sorted(views, key=lambda x: x[1], reverse=True)
        hi, hr = ordered[0]
        lo, lr = ordered[1]
        ratio = (hr / lr) if lr else 0
        insights.append({
            "level": "info", "title": f"{hi}触达高于{lo}",
            "text": f"{hi} {hr}，{lo} {lr}，约 {ratio:.1f} 倍。同一天分发下可优先复盘高触达平台的开头与封面打法。",
        })
    elif reach == 0:
        insights.append({
            "level": "warn", "title": "暂无触达数据",
            "text": "平台页面尚未返回播放/浏览数，可能是发布刚完成或数据延迟；下次采集再判断。",
        })

    if reach:
        rate = t["engagement_rate"]
        if engagement == 0:
            insights.append({
                "level": "warn", "title": "互动为零是首要问题",
                "text": f"合计触达 {reach}，点赞/评论/收藏/分享合计 0，互动率 0%。先改开头和收口，不用急着换选题。",
            })
        elif rate < 3:
            insights.append({
                "level": "warn", "title": "互动偏低",
                "text": f"合计触达 {reach}、互动 {engagement}，互动率 {rate}%。可在结尾把讨论问题说得更具体，给读者一个明确的回应入口。",
            })
        else:
            insights.append({
                "level": "info", "title": "互动已跑起来",
                "text": f"合计触达 {reach}、互动 {engagement}，互动率 {rate}%。把评论里出现最多的追问记下来，作为下一条的选题。",
            })

    bounce = dy.get("bounce_2s")
    if bounce is not None:
        insights.append({
            "level": "warn" if bounce >= 40 else "info",
            "title": "抖音前 2 秒流失" + ("明显" if bounce >= 40 else "可接受"),
            "text": f"2 秒跳出率 {bounce:g}%。" + (
                "开场还没把具体结果和人群钩子送到观众面前，把第一句改成结论、背景解释后移。"
                if bounce >= 40 else "开场钩子基本留住了人，可继续测更强的第一句。"),
        })
    comp = dy.get("completion_rate")
    if comp is not None:
        insights.append({
            "level": "info", "title": "抖音完播表现",
            "text": f"完播率 {comp:g}%（口径以平台为准）。完播偏低就缩短铺垫、把结果前置；偏高则可适当加长方法段。",
        })
    ctr = ov.get("cover_ctr")
    if ctr is not None:
        insights.append({
            "level": "info", "title": "小红书封面点击空间",
            "text": f"账号近 7 日封面点击率 {ctr:g}%（{ov.get('period') or '统计周期未返回'}），"
                    f"每 100 次曝光约 {ctr:.1f} 次点进。首图可继续用「人群标签 + 具体数字」大字路线，一次只测一个变量。",
        })

    bm = (posts.get("bilibili") or {}).get("metrics", {}) or {}
    zm = (posts.get("zhihu") or {}).get("metrics", {}) or {}
    if bm.get("views") is not None:
        insights.append({
            "level": "info", "title": "B站稿件数据已纳入",
            "text": f"稿件播放 {bm.get('views')} · 点赞 {bm.get('likes', 0)} · 评论 {bm.get('comments', 0)}"
                    f" · 收藏 {bm.get('collects', 0)}；弹幕/硬币仅在明细展示，不计入互动总数。",
        })
    if zm.get("views") is not None:
        insights.append({
            "level": "info", "title": "知乎文章数据已纳入",
            "text": f"文章阅读 {zm.get('views')} · 赞同 {zm.get('likes', 0)} · 喜欢 {zm.get('love', 0)}"
                    f" · 评论 {zm.get('comments', 0)}；赞同与喜欢是平台两个独立指标，明细里分列展示。",
        })

    for p in COLLECT_PLATFORMS:
        raw = (posts.get(p) or {}).get("published_at", "")
        m = re.search(r"(\d{1,2}):(\d{2})", str(raw))
        if not m:
            continue
        minute = int(m.group(1)) * 60 + int(m.group(2))
        if not in_window(p, minute):
            insights.append({
                "level": "warn", "title": f"{PLATFORM_NAMES[p]}发布时间在建议窗口外",
                "text": f"实际 {m.group(1).zfill(2)}:{m.group(2)}，建议窗口 {window_text(p)}。"
                        "冷启动阶段时段会明显影响初始分发，下次先卡窗口再测内容。",
            })

    insights.append({
        "level": "info", "title": "样本小，别急着否掉选题",
        "text": "账号粉丝基数小，单篇个位数到两位数浏览属冷启动常态；本结论只针对开场、封面与发布时段，不构成对选题的否定。",
    })
    actions = [
        "前 3 秒把结果先说出来，背景解释后移到第 4 句。",
        "首图沿用「人群标签 + 具体数字」大字，一版只测一个变量。",
        "按窗口发布：抖音 15:00（每日一次）、小红书 15:00-16:00、知乎 16:00-18:00、B站 17:00-20:00。",
        "发布后 1 小时由你本人回评并参与相关话题讨论，把评论当二次分发入口。",
    ]
    return {**t, "insights": insights, "actions": actions}


def load_history() -> list[dict]:
    p = OUT / "history.json"
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (ValueError, OSError):
        return []


def upsert(hist: list[dict], snap: dict) -> list[dict]:
    return sorted([h for h in hist if h.get("date") != snap["date"]] + [snap],
                  key=lambda x: x.get("date", ""))


def esc(x) -> str:
    return html.escape(str(x if x is not None else "—"))


PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Heyban · 数据复盘看板</title>
<style>
:root{--bg:#F4F6FA;--panel:#fff;--ink:#1C2431;--ink2:#59647A;--ink3:#9AA4B4;--line:#E9EDF4;
--red:#FF2442;--red-soft:#FFF1F3;--soft:#F7F9FC;--blue:#2F6BFF;--green:#1E9E6A;--amber:#C27C15;
--shadow:0 10px 30px rgba(28,36,49,.06)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
.top{height:64px;background:#fff;border-bottom:1px solid var(--line);display:flex;align-items:center;gap:14px;
padding:0 26px;position:sticky;top:0;z-index:20}
.mark{width:34px;height:34px;border-radius:10px;background:var(--red);color:#fff;display:grid;place-items:center;
font-weight:900;font-size:17px;flex:none}
.t1{font-size:16px;font-weight:850}.t2{font-size:11.5px;color:var(--ink3);margin-top:2px}
.spacer{flex:1}.ghost{font-size:12.5px;font-weight:700;color:var(--ink2);border:1px solid var(--line);
border-radius:9px;padding:8px 13px;text-decoration:none}.ghost:hover{border-color:var(--red);color:var(--red)}
.layout{display:flex;gap:18px;padding:20px 26px 50px;align-items:flex-start;max-width:1600px;margin:0 auto}
.side{width:230px;flex:none;position:sticky;top:84px}
.main{flex:1;min-width:0;display:flex;flex-direction:column;gap:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:16px;box-shadow:var(--shadow)}
.card-h{display:flex;align-items:center;gap:10px;padding:15px 20px;border-bottom:1px solid var(--line)}
.card-h h2{font-size:14.5px;font-weight:850}.card-h .sub{font-size:11.5px;color:var(--ink3)}
.card-h .r{margin-left:auto}.card-b{padding:18px 20px}
.sec{font-size:11px;font-weight:800;color:var(--ink3);letter-spacing:1.3px;margin:2px 4px 11px}
.hday{display:block;width:100%;text-align:left;border-radius:11px;padding:11px 12px;margin-bottom:6px;
border:1px solid transparent;transition:all .18s;background:transparent}
.hday:hover{background:var(--soft)}.hday.on{background:var(--red-soft);border-color:#FFD3DA}
.hday .d1{font-size:13px;font-weight:800;display:flex;align-items:center;gap:7px}
.hday .d1 em{font-style:normal;font-size:10px;font-weight:700;color:var(--red);background:#fff;
border:1px solid #FFD3DA;border-radius:5px;padding:2px 6px}
.hday .d2{font-size:11px;color:var(--ink3);margin-top:4px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
.kpi{border:1px solid var(--line);border-radius:12px;padding:15px;background:var(--soft)}
.kpi .k{font-size:11.5px;color:var(--ink3);font-weight:700}
.kpi .v{font-size:26px;font-weight:850;margin-top:5px;letter-spacing:-.5px}
.kpi .s{font-size:11px;color:var(--ink3);margin-top:2px}
.kpi.hot{background:var(--red-soft);border-color:#FFD3DA}.kpi.hot .v{color:var(--red)}
.plats{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}
.plat{border:1px solid var(--line);border-radius:12px;overflow:hidden}
.plat .ph{padding:11px 14px;background:var(--soft);border-bottom:1px solid var(--line);
font-size:12.5px;font-weight:850;display:flex;align-items:center;gap:8px}
.plat .ph .badge{margin-left:auto;font-size:10.5px;font-weight:700;color:var(--ink3)}
.plat .pd{padding:12px 14px}
.row{display:flex;justify-content:space-between;gap:10px;padding:6px 0;font-size:12.5px;
border-bottom:1px dashed var(--line)}.row:last-child{border-bottom:0}
.row span:first-child{color:var(--ink3)}.row b{font-weight:800}
.muted{font-size:11.5px;color:var(--ink3);line-height:1.8}
.ins{border-left:3px solid #C9D2E0;padding:2px 0 2px 13px;margin-bottom:13px}
.ins.warn{border-left-color:var(--red)}.ins.info{border-left-color:var(--blue)}
.ins b{font-size:13px}.ins p{margin:3px 0 0;color:var(--ink2);font-size:12.5px;line-height:1.8}
.act{display:flex;gap:9px;align-items:flex-start;padding:9px 0;border-bottom:1px dashed var(--line);font-size:12.5px}
.act:last-child{border-bottom:0}.act i{font-style:normal;width:20px;height:20px;border-radius:6px;
background:var(--red-soft);color:var(--red);font-weight:850;display:grid;place-items:center;flex:none;font-size:11px}
table{width:100%;border-collapse:collapse;font-size:12.5px}
th,td{text-align:left;padding:10px 9px;border-bottom:1px solid var(--line);white-space:nowrap}
th{font-size:11px;color:var(--ink3);font-weight:800;letter-spacing:.4px;background:var(--soft)}
tr{cursor:pointer}tr:hover td{background:var(--red-soft)}
tr.on td{background:var(--red-soft);font-weight:750}
.bar{height:6px;border-radius:4px;background:var(--red);display:inline-block;vertical-align:middle;min-width:2px}
.empty{text-align:center;padding:60px 20px;color:var(--ink3)}.empty h3{color:var(--ink);margin-bottom:8px}
.note{font-size:11.5px;color:var(--ink3);line-height:1.9;background:var(--soft);border-radius:9px;
padding:11px 13px;margin-top:12px}
code{background:var(--soft);border:1px solid var(--line);border-radius:5px;padding:2px 6px;font-size:11.5px}
@media(max-width:1000px){.layout{flex-direction:column}.side{width:100%;position:static}
.kpis,.plats{grid-template-columns:repeat(2,1fr)}}
</style></head><body>
<header class="top"><div class="mark">H</div>
<div><div class="t1">Heyban · 数据复盘看板</div>
<div class="t2">只读采集 · 每天自动更新 · 按日期查看每日发布效果</div></div>
<div class="spacer"></div><a class="ghost" href="dashboard.html">← 返回每日工作台</a></header>
<div class="layout">
<aside class="side"><div class="card"><div class="card-b">
<div class="sec">发布日 · 点击切换</div><div id="days"></div>
<div class="note" id="sidenote"></div>
</div></div></aside>
<main class="main" id="main"></main>
</div>
<script>window.HB_SOCIAL_HISTORY=__HISTORY__;window.HB_SOCIAL_NOTES=__NOTES__;window.HB_SOCIAL_SCOPE=__SCOPE__;</script>
<script>
const HIST=window.HB_SOCIAL_HISTORY||[], NOTES=window.HB_SOCIAL_NOTES||[];
let ci=HIST.length-1;
function esc(s){return String(s==null?'—':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function num(v){return (v===null||v===undefined)?'—':String(v);}
function titleOf(s){const p=s.posts||{};return ['douyin','xhs','bilibili','zhihu'].map(k=>(p[k]||{}).title).find(Boolean)||'';}
function reachOf(s){const a=s.analysis||{};return a.reach!=null?a.reach:((((s.posts||{}).douyin||{}).metrics||{}).views||0);}
function renderDays(){
  document.getElementById('days').innerHTML=HIST.length?HIST.map((s,i)=>
    `<button class="hday ${i===ci?'on':''}" onclick="pick(${i})">
      <div class="d1">${esc(s.date)} <em>${esc(reachOf(s))} 触达</em></div>
      <div class="d2">${esc(titleOf(s))}</div></button>`).join(''):'<div class="muted">暂无复盘数据</div>';
  const last=HIST[HIST.length-1];
  document.getElementById('sidenote').innerHTML='<b>覆盖平台</b><br>抖音 · 小红书 · B站 · 知乎（只读）<br><br>'+
    '<b>更新方式</b><br>每天自动刷新已发布日数据<br><br>'+
    '<b>最近采集</b><br>'+esc(last?last.collected_at:'—');
}
function pick(i){ci=i;renderDays();renderDetail();window.scrollTo({top:0,behavior:'smooth'});}
function kpi(k,v,s,hot){return `<div class="kpi ${hot?'hot':''}"><div class="k">${esc(k)}</div>
  <div class="v">${esc(v)}</div><div class="s">${esc(s)}</div></div>`;}
function platCard(name,p,platform){
  const m=(p&&p.metrics)||{};
  const labels = platform==='zhihu'
    ? [['阅读','views'],['赞同','likes'],['评论','comments'],['收藏','collects'],['喜欢','love']]
    : [['播放 / 浏览','views'],['点赞','likes'],['评论','comments'],['收藏','collects'],['分享','shares']];
  if(platform==='douyin') labels.push(['完播率','completion_rate'],['2秒跳出率','bounce_2s'],['新增粉丝','followers_gained']);
  if(platform==='bilibili') labels.push(['弹幕','danmaku'],['硬币','coins']);
  const rows=labels.map(([n,k])=>{
    const v=m[k], isPct=(k==='completion_rate'||k==='bounce_2s')&&v!=null;
    return `<div class="row"><span>${n}</span><b>${isPct?esc(v)+'%':num(v)}</b></div>`;
  }).join('');
  const ov=(p&&p.account_overview_7d)||{};
  const extra=platform==='xhs'&&ov.period?`<div class="muted" style="margin-top:9px">
    账号近 7 日（${esc(ov.period)}）：曝光 ${num(ov.impressions)} · 封面点击率 ${ov.cover_ctr!=null?esc(ov.cover_ctr)+'%':'—'} · 净涨粉 ${num(ov.net_followers)}</div>`:'';
  return `<div class="plat"><div class="ph">${esc(name)}<span class="badge">${p&&p.stale?'旧快照 · ':''}${esc(p&&p.published_at||'发布时间未返回')}</span></div>
    <div class="pd">${p?rows:'<div class="muted">当日未发布或未采集</div>'}${extra}</div></div>`;
}
function renderDetail(){
  const el=document.getElementById('main');
  if(!HIST.length){el.innerHTML='<div class="card"><div class="empty"><h3>还没有复盘数据</h3>'+
    '<p>发布内容后运行：<br><br><code>python3 heyban/scripts/social_analytics.py --all</code></p></div></div>';return;}
  const s=HIST[ci], p=s.posts||{}, a=s.analysis||{}, t=a;
  const dy=p.douyin, xh=p.xhs, bb=p.bilibili, zz=p.zhihu;
  const cards=`<div class="kpis">
    ${kpi('合计触达',num(t.reach),'播放 + 浏览',true)}
    ${kpi('合计互动',num(t.engagement),'赞/评/藏/分享')}
    ${kpi('互动率',num(t.engagement_rate)+'%','互动 ÷ 触达')}
    ${kpi('采集时间',esc((s.collected_at||'').slice(5,16)),'平台快照')}</div>`;
  const plats=`<div class="plats">${platCard('抖音',dy,'douyin')}${platCard('小红书',xh,'xhs')}`+
    `${platCard('B站',bb,'bilibili')}${platCard('知乎',zz,'zhihu')}</div>`;
  const ins=(a.insights||[]).map(x=>`<div class="ins ${esc(x.level)}"><b>${esc(x.title)}</b><p>${esc(x.text)}</p></div>`).join('');
  const acts=(a.actions||[]).map((x,i)=>`<div class="act"><i>${i+1}</i><span>${esc(x)}</span></div>`).join('');
  const max=Math.max(1,...HIST.map(x=>((x.analysis||{}).reach)||0));
  const trend=HIST.map((x,i)=>{
    const ax=x.analysis||{}, ps=x.posts||{};
    const v=((ps.douyin||{}).metrics||{}).views||0, hv=((ps.xhs||{}).metrics||{}).views||0;
    const bv=((ps.bilibili||{}).metrics||{}).views||0, zv=((ps.zhihu||{}).metrics||{}).views||0;
    return `<tr class="${i===ci?'on':''}" onclick="pick(${i})"><td>${esc(x.date)}</td>
      <td>${esc(titleOf(x))}</td><td>${num(v)}</td><td>${num(hv)}</td><td>${num(bv)}</td><td>${num(zv)}</td>
      <td>${num(ax.engagement)}</td><td>${num(ax.engagement_rate)}%</td>
      <td><span class="bar" style="width:${Math.round(((ax.reach)||0)/max*90)}px"></span> ${num(ax.reach)}</td></tr>`;
  }).join('');
  const notes=NOTES.length?`<div class="note">${NOTES.map(esc).join('<br>')}</div>`:'';
  const limits=['xhs','bilibili','zhihu'].map(k=>(p[k]||{}).limitation).filter(Boolean);
  el.innerHTML=`
    <div class="card"><div class="card-h"><h2>${esc(s.date)} · 发布效果</h2>
      <span class="sub">${esc(titleOf(s))}</span></div><div class="card-b">${cards}</div></div>
    <div class="card"><div class="card-h"><h2>分平台明细</h2>
      <span class="sub">数据取自平台公开页面 · 采集时点快照</span></div><div class="card-b">${plats}
      <div class="note">${esc(window.HB_SOCIAL_SCOPE||'')} ${limits.map(esc).join(' ')}</div></div></div>
    <div class="card"><div class="card-h"><h2>历史趋势 · 每天的数据</h2>
      <span class="sub">点击任意一行查看当天详情</span></div><div class="card-b" style="overflow:auto">
      <table><thead><tr><th>发布日期</th><th>标题</th><th>抖音播放</th><th>小红书浏览</th>
      <th>B站播放</th><th>知乎阅读</th><th>互动</th><th>互动率</th><th>合计触达</th></tr></thead><tbody>${trend}</tbody></table></div></div>
    <div class="card"><div class="card-h"><h2>诊断与下一步</h2>
      <span class="sub">按当日真实指标生成 · 样本小仅供参考</span></div>
      <div class="card-b">${ins||'<div class="muted">当日无可诊断指标</div>'}
      <div class="sec" style="margin-top:18px">下一条内容动作</div>${acts}</div></div>
    ${notes}`;
}
renderDays();renderDetail();
</script>
</body></html>"""


def render_html(hist: list[dict], notes: list[str]) -> str:
    return (PAGE.replace("__HISTORY__", json.dumps(hist, ensure_ascii=False))
                .replace("__NOTES__", json.dumps(notes, ensure_ascii=False))
                .replace("__SCOPE__", json.dumps(SCOPE_NOTE, ensure_ascii=False)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="复盘指定发布日期 YYYY-MM-DD")
    ap.add_argument("--all", action="store_true", help="刷新全部已发布日（自动化每日调用）")
    ap.add_argument("--no-collect", action="store_true", help="只用已有快照重建看板")
    args = ap.parse_args()

    dates = published_dates()
    if args.date:
        targets = [args.date]
    elif args.all:
        targets = dates[-MAX_DAYS:]
    else:
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        targets = [yesterday] if yesterday in dates else ([dates[-1]] if dates else [])

    hist = load_history()
    notes: list[str] = []
    if not targets:
        notes.append("发布记录中还没有 status=success 的内容，待用户发布成功后再复盘。")

    from playwright.sync_api import sync_playwright
    for target in targets:
        published = published_for(target)
        if not published:
            notes.append(f"{target} 无发布成功记录，跳过。")
            continue
        if args.no_collect:
            if any(h.get("date") == target for h in hist):
                notes.append(f"{target} 沿用已有快照（--no-collect）。")
            else:
                notes.append(f"{target} 尚无快照，去掉 --no-collect 后可采集。")
            continue
        shot_dir = OUT / target
        shot_dir.mkdir(parents=True, exist_ok=True)
        prev = next((h for h in hist if h.get("date") == target), {})
        prev_posts = prev.get("posts", {}) or {}
        posts = {}
        with sync_playwright() as pw:
            for p in COLLECT_PLATFORMS:
                st = published.get(p)
                if not st:
                    continue
                title = st.get("title", "")
                print(f"采集 {PLATFORM_NAMES[p]}（{target}）：{title}")
                ctx = None
                try:
                    ctx = open_ctx(pw, p)
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    if p == "douyin":
                        posts[p] = collect_douyin(page, title, shot_dir)
                    elif p == "xhs":
                        posts[p] = collect_xhs(page, title, shot_dir)
                    elif p == "bilibili":
                        posts[p] = collect_bilibili(page, title, shot_dir)
                    else:
                        posts[p] = collect_zhihu(page, title, shot_dir, st.get("time", ""))
                except Exception as e:
                    msg = str(e).split("\n")[0][:160]
                    if p in prev_posts:
                        stale = dict(prev_posts[p])
                        stale["stale"] = True
                        posts[p] = stale
                        notes.append(f"{target} {PLATFORM_NAMES[p]}采集失败（{type(e).__name__}）：{msg}；沿用上次快照并标为旧数据。")
                    else:
                        notes.append(f"{target} {PLATFORM_NAMES[p]}采集失败（{type(e).__name__}）：{msg}；无旧快照可沿用。")
                    print(f"  ! {PLATFORM_NAMES[p]}采集失败：{msg}", file=sys.stderr)
                finally:
                    if ctx:
                        try:
                            ctx.close()
                        except Exception:
                            pass
        if not posts:
            notes.append(f"{target} 四个平台均未采集到数据，未更新快照。")
            continue
        snap = {
            "date": target,
            "collected_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "posts": posts,
        }
        snap["analysis"] = analyze(snap)
        hist = upsert(hist, snap)
        (OUT / f"{target}.json").write_text(
            json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  触达 {snap['analysis']['reach']} · 互动 {snap['analysis']['engagement']} · "
              f"互动率 {snap['analysis']['engagement_rate']}%")

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "history.json").write_text(
        json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "data.js").write_text(
        "// 由 social_analytics.py 生成，不含任何凭据\nwindow.HB_SOCIAL_HISTORY = "
        + json.dumps(hist, ensure_ascii=False) + ";\n", encoding="utf-8")
    HTML_OUT.write_text(render_html(hist, notes), encoding="utf-8")
    print(f"已保存快照目录：{OUT.relative_to(ROOT)}")
    print(f"已生成看板：{HTML_OUT.relative_to(ROOT)}（{len(hist)} 个发布日）")
    for n in notes:
        print("  · " + n)


if __name__ == "__main__":
    main()

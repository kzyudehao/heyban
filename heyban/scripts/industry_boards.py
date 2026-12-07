#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
行业示例看板：配置校验、数据适配、本地预览渲染与画廊生成。

config/industry-boards.json 是唯一数据源，本脚本提供两条下游适配：
  as_preset()       -> board-presets.json 结构，供程序化示意图 / build_pack.py 使用
  as_capture_demo() -> capture_real.py 的 DEMO 结构，供登录 heyban.cn 建真实示例数据使用

预览图由本机 Chrome 渲染，不访问 heyban.cn、不登录、不改线上数据，
图片上明确标注「示例数据预览 · 非产品截图」。
若 assets/real/<id>/ 下已有 capture_real.py 从 heyban.cn 截取的真实页面，
画廊会优先展示真实截图并标注来源，同时给出线上看板链接。

用法:
  python3 heyban/scripts/industry_boards.py --list
  python3 heyban/scripts/industry_boards.py --validate
  python3 heyban/scripts/industry_boards.py --render              # 渲染全部行业
  python3 heyban/scripts/industry_boards.py --render --industry hr
  python3 heyban/scripts/industry_boards.py --gallery            # 只重建画廊页（自动优先真实截图）
"""
from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_pack as bp  # noqa: E402  复用 shoot / find_chrome / esc

ROOT = HERE.parent
CONFIG = ROOT / "config"
TEMPLATES = ROOT / "templates"
CFG_PATH = CONFIG / "industry-boards.json"
EXAMPLES = ROOT / "output" / "examples"
REAL = ROOT / "assets" / "real"
GALLERY = ROOT / "industry-boards.html"
BOARD_SIZE = (1440, 980)
DETAIL_SIZE = (1200, 900)

PLACEHOLDER = re.compile(r"(任务\s*\d|示例\s*[A-Za-z0-9]|待办\s*\d|事项\s*\d|TODO|test\d)", re.I)
PRIORITIES = {"高", "中", "低"}
CARD_FIELDS = ("tags", "due", "priority", "member", "complexity", "attachments", "comments",
               "description", "linked", "follow")


def esc(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def load() -> dict:
    return json.loads(CFG_PATH.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 校验
def validate(doc: dict) -> list[str]:
    issues: list[str] = []
    inds = doc.get("industries", {})
    catalog = doc.get("feature_catalog", {})
    colors = doc.get("tag_colors", {})
    categories = set(doc.get("template_categories", []))
    views = set(doc.get("view_ids", {}))
    if doc.get("default_industry") not in inds:
        issues.append("default_industry 不在 industries 里")
    if not inds:
        return ["industries 为空"]

    for iid, ind in inds.items():
        p = f"{iid}"
        for k in ("name", "scene", "project", "board", "board_sub", "template_category",
                  "views", "automation", "features_used", "lists", "detail"):
            if not ind.get(k):
                issues.append(f"{p} 缺字段 {k}")
        if issues and any(x.startswith(p + " 缺") for x in issues):
            continue
        if ind.get("template_category") not in categories:
            issues.append(f"{p} 模板分类不在 brand.md 的模板库分类里：{ind.get('template_category')}")
        bad_views = [v for v in ind.get("views", []) if v not in views]
        if bad_views:
            issues.append(f"{p} 未知视图 {bad_views}")
        bad_feat = [f for f in ind.get("features_used", []) if f not in catalog]
        if bad_feat:
            issues.append(f"{p} 未知功能键 {bad_feat}（只许用 brand.md 第 1 节的真实功能）")
        auto = ind.get("automation", {})
        if not auto.get("when") or not auto.get("actions"):
            issues.append(f"{p} 自动化规则缺 when / actions")

        lists = ind.get("lists", [])
        if len(lists) != 4:
            issues.append(f"{p} 必须正好 4 列（capture_real.py 只处理 4 列），实为 {len(lists)}")
        titles: list[str] = []
        daily = 0
        decorated = 0
        for col in lists:
            cards = col.get("cards", [])
            if len(cards) < 3:
                issues.append(f"{p} 列「{col.get('name','')}」只有 {len(cards)} 张卡，至少 3 张")
            for card in cards:
                t = str(card.get("title", ""))
                titles.append(t)
                if not t or len(t) > 20 or PLACEHOLDER.search(t):
                    issues.append(f"{p} 卡片标题不真实：{t!r}")
                filled = sum(1 for f in CARD_FIELDS if card.get(f))
                if filled < 4:
                    issues.append(f"{p} 卡片「{t}」只填了 {filled} 个字段，示例太单薄")
                if card.get("priority") not in PRIORITIES:
                    issues.append(f"{p} 卡片「{t}」优先级非法：{card.get('priority')}")
                for tg in card.get("tags", []):
                    if tg not in colors:
                        issues.append(f"{p} 标签「{tg}」没有配色")
                if any(tg in ("生活", "团队日常", "学习") for tg in card.get("tags", [])):
                    daily += 1
                if "due_offset" in card:
                    decorated += 1
                    if not card.get("tags"):
                        issues.append(f"{p} 装饰卡「{t}」没有标签")
        if len(titles) < 14:
            issues.append(f"{p} 只有 {len(titles)} 张卡，至少 14 张")
        dup = {t for t in titles if titles.count(t) > 1}
        if dup:
            issues.append(f"{p} 卡片标题重复：{sorted(dup)}")
        if daily < 2:
            issues.append(f"{p} 只有 {daily} 条生活/团队日常卡，brand.md 禁止全是工作事项")
        if decorated < 4:
            issues.append(f"{p} 只有 {decorated} 张卡带 due_offset，真实看板装饰不足")

        d = ind.get("detail", {})
        if d.get("card_title") not in titles:
            issues.append(f"{p} detail.card_title「{d.get('card_title')}」不在卡片里")
        for k in ("description", "start", "due", "tags", "priority", "member", "complexity",
                  "checklist", "comments", "activity"):
            if not d.get(k):
                issues.append(f"{p} detail 缺 {k}")
        if len(d.get("checklist", [])) < 3 or len(d.get("comments", [])) < 2:
            issues.append(f"{p} detail 的清单 / 评论太少")
        for tg in d.get("tags", []):
            if tg not in colors:
                issues.append(f"{p} detail 标签「{tg}」没有配色")
    return issues


# ---------------------------------------------------------------- 适配
def as_preset(doc: dict, iid: str) -> dict:
    """转成 board-presets.json 的结构，可直接喂给 render_board / render_detail。"""
    ind = doc["industries"][iid]
    return {
        "project": ind["project"],
        "board_sub": ind["board_sub"],
        "lists": [
            {"name": col["name"], "cards": [dict(c) for c in col["cards"]]}
            for col in ind["lists"]
        ],
        "detail": dict(ind["detail"]),
        "callouts": [],
        "industry": iid,
        "industry_name": ind["name"],
    }


def as_capture_demo(doc: dict, iid: str) -> dict:
    """转成 capture_real.py 的 DEMO 结构（线上建示例数据用，本脚本不执行）。"""
    ind = doc["industries"][iid]
    cards_map: dict[str, list[str]] = {}
    decorate: list[dict] = []
    for col in ind["lists"]:
        cards_map[col["name"]] = [c["title"] for c in col["cards"]]
        for c in col["cards"]:
            if "due_offset" in c:
                decorate.append({"title": c["title"], "tag": c["tags"][0],
                                 "offset": int(c["due_offset"])})
    return {
        "project": ind["project"],
        "board": ind["board"],
        "lists": [col["name"] for col in ind["lists"]],
        "cards": cards_map,
        "decorate": decorate,
        "tags": sorted({d["tag"] for d in decorate}),
        "detail_title": ind["detail"]["card_title"],
        "industry": iid,
        "industry_name": ind["name"],
    }


def feature_labels(doc: dict, iid: str) -> list[str]:
    catalog = doc.get("feature_catalog", {})
    return [catalog.get(k, k) for k in doc["industries"][iid].get("features_used", [])]


# ---------------------------------------------------------------- 预览渲染
def _tag_html(name: str, colors: dict) -> str:
    color = colors.get(name, "#7A8699")
    return f'<span class="tag" style="background:{esc(color)}">{esc(name)}</span>'


def render_board_html(doc: dict, iid: str) -> str:
    ind = doc["industries"][iid]
    colors = doc["tag_colors"]
    tpl = (TEMPLATES / "industry-board.html").read_text(encoding="utf-8")
    view_names = doc["view_ids"]
    vtabs = "".join(
        f'<div class="vtab{" on" if k == ind["views"][0] else ""}">{esc(label)}</div>'
        for k, label in view_names.items()
    )
    cols, no = [], 0
    for col in ind["lists"]:
        cards_html = []
        for c in col["cards"]:
            no += 1
            tags = "".join(_tag_html(t, colors) for t in c.get("tags", []))
            due = str(c.get("due", ""))
            cls = "due ok" if "已完成" in due else ("due" if ("今天" in due or "明天" in due) else "due normal")
            badges = [f'<span class="b {cls}">{esc(due)}</span>',
                      f'<span class="b pri">{esc(c.get("priority", ""))}优先</span>']
            if c.get("complexity"):
                badges.append(f'<span class="b">{esc(c["complexity"])}</span>')
            if c.get("attachments"):
                badges.append(f'<span class="b">📎 {int(c["attachments"])}</span>')
            if c.get("comments"):
                badges.append(f'<span class="b">💬 {int(c["comments"])}</span>')
            if c.get("linked"):
                badges.append('<span class="b rel">关联</span>')
            if c.get("follow"):
                badges.append('<span class="b">★ 关注</span>')
            cards_html.append(
                '<div class="card">'
                f'<div class="tags">{tags}</div>'
                f'<div class="title"><span class="num">#{no}</span>{esc(c["title"])}</div>'
                f'<div class="badges">{"".join(badges)}'
                f'<span class="member">{esc(str(c.get("member", "我"))[0])}</span></div>'
                '</div>'
            )
        cols.append(
            '<div class="col"><div class="colhead">'
            f'<span class="n">{esc(col["name"])}</span>'
            f'<span class="cnt">{len(col["cards"])}</span></div>'
            + "".join(cards_html) + '<div class="add">＋ 添加卡片</div></div>'
        )
    repl = {
        "__PROJECT__": esc(ind["project"]), "__BOARD__": esc(ind["board"]),
        "__BOARD_SUB__": esc(ind["board_sub"]), "__INDUSTRY__": esc(ind["name"]),
        "__VIEW_TABS__": vtabs, "__LISTS__": "".join(cols),
    }
    for k, v in repl.items():
        tpl = tpl.replace(k, v)
    return tpl


def render_detail_html(doc: dict, iid: str) -> str:
    ind = doc["industries"][iid]
    d = ind["detail"]
    colors = doc["tag_colors"]
    tpl = (TEMPLATES / "industry-detail.html").read_text(encoding="utf-8")
    tags = "".join(_tag_html(t, colors) for t in d.get("tags", []))
    checks, done = [], 0
    for item in d.get("checklist", []):
        ok = bool(item.get("done"))
        done += int(ok)
        checks.append(
            f'<div class="chk{" done" if ok else ""}">'
            f'<div class="box{" on" if ok else ""}">{"✓" if ok else ""}</div>'
            f'<span>{esc(item["text"])}</span></div>'
        )
    comments = "".join(
        f'<div class="comment"><div class="cav">{esc(str(c.get("who", "我"))[0])}</div>'
        f'<div class="cbody"><b>{esc(c.get("who", "我"))} · 刚刚</b>{esc(c.get("text", ""))}</div></div>'
        for c in d.get("comments", [])
    )
    rows = [
        ("成员", esc(d.get("member", ""))), ("标签", "、".join(esc(t) for t in d.get("tags", []))),
        ("开始", esc(d.get("start", ""))), ("日期", esc(d.get("due", ""))),
        ("清单", f'{done}/{len(d.get("checklist", []))} 项已完成'),
        ("附件", f'{int(d.get("attachments", 0))} 个文件'), ("封面", "未设置"),
        ("计时器", "未开始"), ("复杂度", esc(d.get("complexity", ""))),
        ("关联卡片", esc(d.get("linked", "") or "无")), ("自定义", "未添加"),
    ]
    add_rows = "".join(
        f'<div class="row"><span class="k">{k}</span><span class="v">{v}</span></div>'
        for k, v in rows
    )
    if d.get("follow"):
        add_rows += '<div class="row green">♧ 已关注</div>'
    all_titles = [c["title"] for col in ind["lists"] for c in col["cards"]]
    card_no = all_titles.index(d["card_title"]) + 1 if d["card_title"] in all_titles else 1
    total = len(d.get("checklist", [])) or 1
    repl = {
        "__CARD_NO__": f"#{card_no}", "__CARD_TITLE__": esc(d["card_title"]),
        "__BOARD__": esc(ind["board"]), "__LIST_NAME__": esc(d.get("list_name", "")),
        "__PROJECT__": esc(ind["project"]), "__INDUSTRY__": esc(ind["name"]),
        "__TAGS__": tags, "__DUE__": esc(d.get("due", "")),
        "__DESCRIPTION__": esc(d.get("description", "")),
        "__CHECKLIST__": "".join(checks), "__DONE__": str(done), "__TOTAL__": str(total),
        "__PCT__": str(round(done / total * 100)), "__COMMENTS__": comments,
        "__ACTIVITY__": "<br>".join(esc(x) for x in d.get("activity", [])),
        "__ADD_ROWS__": add_rows,
    }
    for k, v in repl.items():
        tpl = tpl.replace(k, v)
    return tpl


def render_all(doc: dict, ids: list[str] | None = None) -> list[dict]:
    ids = ids or list(doc["industries"])
    chrome = bp.find_chrome()
    EXAMPLES.mkdir(parents=True, exist_ok=True)
    out = []
    with tempfile.TemporaryDirectory(prefix="heyban_industry_") as td:
        tmp = Path(td)
        for iid in ids:
            day = EXAMPLES / iid
            day.mkdir(parents=True, exist_ok=True)
            for name, html_text, size in (
                ("board.png", render_board_html(doc, iid), BOARD_SIZE),
                ("detail.png", render_detail_html(doc, iid), DETAIL_SIZE),
            ):
                # 每个行业用不同的临时文件名：shoot() 会按文件名生成 html / chrome profile，
                # 同名会互相覆盖并复用 profile。
                stage = tmp / f"{iid}_{name}"
                bp.shoot(html_text, stage, size, chrome, tmp)
                shutil.copyfile(stage, day / name)
            out.append({"id": iid, "dir": f"output/examples/{iid}",
                        "board": f"output/examples/{iid}/board.png",
                        "detail": f"output/examples/{iid}/detail.png"})
            print(f"  ✓ {iid}: board.png / detail.png")
    return out


# ---------------------------------------------------------------- 画廊
def build_gallery(doc: dict, rendered: list[dict]) -> str:
    inds = doc["industries"]
    nav = "".join(
        f'<a class="nav" href="#{esc(iid)}">{esc(ind["name"])}</a>'
        for iid, ind in inds.items()
    )
    by_id = {r["id"]: r for r in rendered}
    real_ids = [iid for iid in inds
                if (REAL / iid / "board.png").exists() and (REAL / iid / "detail.png").exists()]
    sections = []
    for iid, ind in inds.items():
        r = by_id.get(iid, {"id": iid, "board": f"output/examples/{iid}/board.png",
                            "detail": f"output/examples/{iid}/detail.png"})
        labels = feature_labels(doc, iid)
        chips = "".join(f'<span class="chip">{esc(x)}</span>' for x in labels)
        views = "、".join(doc["view_ids"][v] for v in ind["views"])
        auto = ind["automation"]
        is_real = iid in real_ids
        if is_real:
            board_src = f"assets/real/{iid}/board.png"
            detail_src = f"assets/real/{iid}/detail.png"
            cap_board = "看板视图 · heyban.cn 真实页面截图"
            cap_detail = "卡片详情 · heyban.cn 真实页面截图"
        else:
            board_src, detail_src = r["board"], r["detail"]
            cap_board = "看板视图 · 示例数据预览（非产品截图）"
            cap_detail = "卡片详情 · 示例数据预览（非产品截图）"
        state_file = CONFIG / f"heyban-demo-{iid}.json"
        board_url = ""
        if state_file.exists():
            try:
                board_url = json.loads(state_file.read_text(encoding="utf-8")).get("board_url", "")
            except Exception:
                pass
        live = (f'<a class="live" href="{esc(board_url)}" target="_blank" rel="noreferrer">'
                '打开线上看板 ↗</a>') if board_url else ""
        badge = ('<span class="tag-real">已建真实看板</span>' if is_real
                 else '<span class="tag-demo">本机预览</span>')
        cols = "".join(
            f'<div class="col"><b>{esc(col["name"])}</b><span>{len(col["cards"])} 张</span>'
            + "".join(f'<div class="ct">{esc(c["title"])}</div>' for c in col["cards"])
            + "</div>"
            for col in ind["lists"]
        )
        n_cards = sum(len(c["cards"]) for c in ind["lists"])
        sections.append(f'''
<section class="ind" id="{esc(iid)}">
  <div class="ind-h"><div><h2>{esc(ind["name"])}</h2><p>{esc(ind["scene"])}</p></div>
    <div class="ind-meta">{badge}<span>模板库 · {esc(ind["template_category"])}</span>
      <span>视图 · {esc(views)}</span><span>{len(ind["lists"])} 列 / {n_cards} 张卡</span>{live}</div></div>
  <div class="auto"><b>自动化示例</b>　卡片{esc(auto["when"])} → {"；".join(esc(a) for a in auto["actions"])}</div>
  <div class="chips">{chips}</div>
  <div class="imgs">
    <figure><img src="{esc(board_src)}" alt="{esc(ind['name'])} 看板"><figcaption>{cap_board}</figcaption></figure>
    <figure><img src="{esc(detail_src)}" alt="{esc(ind['name'])} 卡片详情"><figcaption>{cap_detail}</figcaption></figure>
  </div>
  <details><summary>展开这一套的列表与卡片数据</summary><div class="cols">{cols}</div></details>
</section>''')
    return f'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Heyban · 行业示例看板库</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{background:#F4F6FA;color:#1C2431;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",system-ui,sans-serif;font-size:14px;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:1280px;margin:0 auto;padding:28px 26px 70px}}
header{{background:#fff;border:1px solid #E9EDF4;border-radius:16px;padding:24px 26px;box-shadow:0 10px 30px rgba(28,36,49,.06)}}
h1{{font-size:23px;font-weight:850;letter-spacing:-.3px}}
.lead{{font-size:13px;color:#59647A;line-height:1.9;margin-top:10px}}
.lead b{{color:#FF2442}}
.note{{margin-top:14px;font-size:12px;color:#8A6100;background:#FFF8E6;border:1px solid #FFE6A8;border-radius:9px;padding:10px 13px;line-height:1.8}}
.navs{{display:flex;gap:8px;flex-wrap:wrap;margin-top:18px}}
.nav{{font-size:12px;font-weight:700;background:#F7F9FC;border:1px solid #E9EDF4;border-radius:999px;padding:8px 13px;color:#59647A}}
.nav:hover{{border-color:#FF2442;color:#FF2442;background:#FFF1F3}}
.ind{{background:#fff;border:1px solid #E9EDF4;border-radius:16px;padding:24px 26px;margin-top:22px;box-shadow:0 10px 30px rgba(28,36,49,.06);scroll-margin-top:20px}}
.ind-h{{display:flex;align-items:flex-start;gap:18px;flex-wrap:wrap}}
.ind-h h2{{font-size:19px;font-weight:850}}
.ind-h p{{font-size:12.5px;color:#9AA4B4;margin-top:7px;line-height:1.7}}
.ind-meta{{margin-left:auto;display:flex;gap:8px;flex-wrap:wrap}}
.ind-meta span{{font-size:11.5px;font-weight:700;background:#F7F9FC;border:1px solid #E9EDF4;border-radius:999px;padding:7px 12px;color:#59647A;white-space:nowrap}}
.ind-meta .tag-real{{background:#E9F9EE;border-color:#BCE8CC;color:#187A43;font-weight:800}}
.ind-meta .tag-demo{{background:#FFF8E6;border-color:#FFE6A8;color:#8A6100}}
.ind-meta .live{{font-size:11.5px;font-weight:750;background:#FFF1F3;border:1px solid #FFD3DA;color:#E5344F;border-radius:999px;padding:7px 12px;text-decoration:none;white-space:nowrap}}
.ind-meta .live:hover{{background:#FFE1E5}}
.auto{{margin-top:16px;font-size:12.5px;line-height:1.8;color:#59647A;background:#F5F9FF;border:1px solid #DCE8FF;border-radius:10px;padding:11px 14px}}
.auto b{{color:#2F6BFF}}
.chips{{display:flex;gap:7px;flex-wrap:wrap;margin-top:14px}}
.chip{{font-size:11.5px;font-weight:700;background:#FFF1F3;border:1px solid #FFD3DA;color:#E5344F;border-radius:7px;padding:6px 10px}}
.imgs{{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:18px}}
figure{{border:1px solid #E9EDF4;border-radius:12px;overflow:hidden;background:#F7F9FC}}
figure img{{width:100%;display:block}}
figcaption{{font-size:11.5px;color:#9AA4B4;padding:9px 13px;border-top:1px solid #E9EDF4;background:#fff}}
details{{margin-top:16px;border:1px solid #E9EDF4;border-radius:11px;background:#FBFCFD}}
summary{{padding:12px 15px;font-size:12.5px;font-weight:750;cursor:pointer;color:#59647A}}
.cols{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;padding:0 15px 16px}}
.col b{{font-size:12.5px;display:block;margin-bottom:4px}}
.col span{{font-size:11px;color:#9AA4B4}}
.ct{{font-size:12px;color:#59647A;padding:6px 0;border-bottom:1px dashed #E9EDF4;line-height:1.5}}
footer{{text-align:center;font-size:11.5px;color:#9AA4B4;margin-top:28px;line-height:1.9}}
@media(max-width:900px){{.imgs{{grid-template-columns:1fr}}.cols{{grid-template-columns:1fr 1fr}}.ind-meta{{margin-left:0}}}}
</style></head><body><div class="wrap">
<header>
  <h1>Heyban · 行业示例看板库</h1>
  <p class="lead">按 <b>brand.md 第 1 节</b>里确实存在的功能配置示例数据：项目 → 看板 → 列表 → 卡片四层，
  看板 / 甘特图 / 日历 / 列表四种视图，卡片字段（成员、开始与截止、优先级、标签、复杂度、附件、描述、评论、关注、关联卡片），
  模板库分类、自动化（一键移卡 + 加标签 / 截止日 / 成员）、归档与恢复、站内与微信提醒、任务动态留痕。
  每套 4 列 14-15 张卡，行业真实事项里混着团队日常与生活琐事，不用「任务 1」占位、不摆空板。</p>
  <div class="note">已有 <b>{len(real_ids)} / {len(inds)}</b> 个行业在 heyban.cn 建好了真实示例看板，
  这些行业展示<b>生产环境真实页面截图</b>（由 <code>capture_real.py --industry &lt;id&gt;</code> 登录后创建项目 / 看板 / 卡片并截取，
  可点各行业的「打开线上看板」核对）；其余行业仍是<b>示例数据预览（非产品截图）</b>，
  由本机浏览器按配置渲染，未登录 heyban.cn。配置源：<code>config/industry-boards.json</code>。</div>
  <div class="navs">{nav}</div>
</header>
{''.join(sections)}
<footer>预览图与数据由 <code>scripts/industry_boards.py</code> 生成 · 配置改动后重跑 <code>--render</code> 即可刷新<br>
示例看板用于内容配图与演示，发布与评论回复由你完成。</footer>
</div></body></html>
'''


def main() -> int:
    ap = argparse.ArgumentParser(description="行业示例看板配置库")
    ap.add_argument("--list", action="store_true", help="列出全部行业")
    ap.add_argument("--validate", action="store_true", help="校验配置")
    ap.add_argument("--render", action="store_true", help="渲染预览 PNG")
    ap.add_argument("--gallery", action="store_true", help="只重建画廊页")
    ap.add_argument("--industry", help="只处理指定行业 id（配合 --render）")
    args = ap.parse_args()

    doc = load()
    issues = validate(doc)
    if args.list or args.validate:
        for iid, ind in doc["industries"].items():
            n = sum(len(c["cards"]) for c in ind["lists"])
            print(f"  {iid:12s} {ind['name']:<18s} 模板={ind['template_category']:<6s} "
                  f"视图={'/'.join(ind['views']):<18s} {len(ind['lists'])} 列 / {n} 张卡")
        if issues:
            print("\n校验未通过：")
            for x in issues:
                print("  MISS " + x)
            return 1
        print(f"\n校验通过：{len(doc['industries'])} 个行业 / "
              f"{sum(len(c['cards']) for i in doc['industries'].values() for c in i['lists'])} 张卡")
        if not args.render:
            return 0

    if issues:
        print("配置校验未通过，停止渲染：", file=sys.stderr)
        for x in issues:
            print("  MISS " + x, file=sys.stderr)
        return 1

    if args.gallery and not args.render:
        rendered = [{"id": iid, "board": f"output/examples/{iid}/board.png",
                     "detail": f"output/examples/{iid}/detail.png"}
                    for iid in doc["industries"]
                    if (EXAMPLES / iid / "board.png").exists()]
        GALLERY.write_text(build_gallery(doc, rendered), encoding="utf-8")
        print(f"画廊已重建：{GALLERY}")
        return 0

    if args.render or not (args.list or args.validate):
        ids = [args.industry] if args.industry else list(doc["industries"])
        if args.industry and args.industry not in doc["industries"]:
            print(f"未知行业：{args.industry}", file=sys.stderr)
            return 1
        rendered = render_all(doc, ids)
        (EXAMPLES / "index.json").write_text(
            json.dumps({"version": 1, "source": "config/industry-boards.json",
                        "rendered": rendered}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        all_rows = [{"id": iid, "board": f"output/examples/{iid}/board.png",
                     "detail": f"output/examples/{iid}/detail.png"}
                    for iid in doc["industries"]
                    if (EXAMPLES / iid / "board.png").exists()]
        GALLERY.write_text(build_gallery(doc, all_rows), encoding="utf-8")
        print(f"\n完成：{len(rendered)} 个行业预览 → {EXAMPLES}\n画廊：{GALLERY}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

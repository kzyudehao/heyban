#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Heyban 每日内容包构建器

用法:
    python3 build_pack.py --pack heyban/output/2026-11-09/pack.json
    python3 build_pack.py --pack <path> --no-images          # 只重建文档与索引
    python3 build_pack.py --pack <path> --force-generated    # 忽略真实截图，强制用示意图
    python3 build_pack.py --self-test                       # 环境自检

输入: pack.json（由每日自动化撰写，可含 platforms 多平台成稿）
输出: 同目录下 01-cover.png / 02-board.png / 03-detail.png / zhihu-cover.png
     README.md（含多平台适配章节）/ post.txt（小红书纯文本）/ platforms.md（三平台成稿）
     并更新 heyban/output/index.json、data.js、platform-rules.js、history.json

真实截图覆盖: 把真实产品界面截图放到 heyban/assets/real/board.png 与 detail.png，
构建时自动套上圈注，替换 02 / 03 两张示意图；缺图时回退到程序化生成。
「功能焦点」: config/image-focus.json 定义若干焦点，每个焦点指定从真实截图裁切放大的
功能区域（列表 / 卡片 / 截止日 / 标签 / 筛选 / 字段 / 自动化）与对应圈注。每天按当日
推文自动选焦点（pack.image_focus 可显式指定），并排除近几天用过的，保证配图不重样。
下半部文案随当日推文走：优先取 pack.json 的 image_story（board / detail 各自含
kicker / headline / steps / foot_note），未写时用当日封面副标题 + 通用方法叙事兜底，
不再列固定功能点。
圈注坐标在 config/image-focus.json 里按实际界面调整。
「行业示例看板」: config/industry-boards.json 是示例数据的唯一来源；pack.json 可写 industry 指定行业。
有 assets/real/<industry>/ 的真实截图时优先用该行业截图，没有时仍用默认真实截图；
程序化示意图（--force-generated / 无真实截图）改用该行业的 preset。行业只决定示例数据，
不改变当日选题与文案；行业预览由 scripts/industry_boards.py --render 本地生成，不登录。
"""
from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # heyban/
CONFIG = ROOT / "config"
TEMPLATES = ROOT / "templates"
OUTPUT = ROOT / "output"

COVER_SIZE = (1080, 1440)
BOARD_SIZE = (1080, 1350)
DETAIL_SIZE = (1080, 1350)
# 知乎文章封面：16:9 横版（常见推荐 1200×675），核心信息收在中央安全区，
# 这样信息流里被裁成宽幅或方形时，标题仍完整。
ZHIHU_COVER_SIZE = (1200, 675)

COVER_STYLES = {
    "red":    dict(bg="#FF2442", ink="#FFFFFF", accent="#FFE14D", line="rgba(255,255,255,.22)",
                   ghost="rgba(255,255,255,.05)", inkline="rgba(255,255,255,.55)",
                   badgeink="#1C2431", badgetshadow="rgba(0,0,0,.18)"),
    "cream":  dict(bg="#F6EFE3", ink="#1C2431", accent="#FF5A36", line="rgba(28,36,49,.12)",
                   ghost="rgba(28,36,49,.03)", inkline="rgba(28,36,49,.35)",
                   badgeink="#FFFFFF", badgetshadow="rgba(0,0,0,.10)"),
    "ink":    dict(bg="#1C2431", ink="#FFFFFF", accent="#7CE0C3", line="rgba(255,255,255,.14)",
                   ghost="rgba(255,255,255,.04)", inkline="rgba(255,255,255,.42)",
                   badgeink="#12202A", badgetshadow="rgba(0,0,0,.25)"),
    "yellow": dict(bg="#FFD84D", ink="#1C2431", accent="#FF2442", line="rgba(28,36,49,.12)",
                   ghost="rgba(28,36,49,.03)", inkline="rgba(28,36,49,.38)",
                   badgeink="#FFFFFF", badgetshadow="rgba(0,0,0,.12)"),
}

# 卡片详情页两处圈注（相对 1080x1350 画布）；改版式时同步调整
DETAIL_CALLOUTS = [
    {"label": "截止日期", "note": "到点微信提醒，不靠脑子记", "top": 296, "left": 676, "w": 336, "h": 96},
    {"label": "标签分类", "note": "颜色一标，筛选只要 1 秒", "top": 462, "left": 676, "w": 336, "h": 92},
]

# 真实产品界面截图覆盖层
ASSETS_REAL = ROOT / "assets" / "real"
REAL_ANNOT = CONFIG / "real-annotations.json"
FOCUS_CFG = CONFIG / "image-focus.json"
INDUSTRY_CFG = CONFIG / "industry-boards.json"
FOOTER_H = 112

CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/usr/bin/google-chrome", "/usr/bin/chromium",
]


def esc(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def load_json(path: Path):
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def find_chrome() -> str:
    for p in CHROME_CANDIDATES:
        if Path(p).exists():
            return p
    for name in ("google-chrome", "chromium", "chrome"):
        w = shutil.which(name)
        if w:
            return w
    raise RuntimeError("找不到 Chrome / Chromium，无法渲染配图。请安装 Chrome 或使用 --no-images。")


# ---------------------------------------------------------------- 封面
def visual_len(s: str) -> float:
    return sum(1.0 if ord(c) > 0x2E80 else 0.56 for c in s)


def xhs_strip_brand() -> bool:
    """小红书配图是否去除品牌署名/水印。

    2026-12-02 实测：小红书笔记的正文、图片 OCR 与标签只要含 Heyban / heyban.cn
    就被判违规、审核不通过。此开关只作用于小红书三张配图（01/02/03），
    不影响抖音封面与知乎封面。唯一来源：config/brand-mention.json 的
    platforms.xhs.strip_brand，默认开启。
    """
    try:
        doc = load_json(CONFIG / "brand-mention.json")
        return bool(doc["platforms"]["xhs"].get("strip_brand", True))
    except Exception:
        return True


def render_cover(pack: dict, cover_override: dict | None = None, strip_brand: bool = False) -> str:
    tpl = (TEMPLATES / "cover.html").read_text(encoding="utf-8")
    cover = cover_override if cover_override is not None else pack["main"].get("cover", {})
    style = COVER_STYLES.get(cover.get("style", "red"), COVER_STYLES["red"])

    lines = cover.get("headline") or [pack["main"]["title"]]
    lines = [str(x) for x in lines][:3]
    longest = max(visual_len(x) for x in lines)
    size = max(56, min(126, int(900 / longest)))
    hi = cover.get("hl_index", len(lines) - 1)
    if isinstance(hi, bool) or not isinstance(hi, int) or not (0 <= hi < len(lines)):
        hi = len(lines) - 1
    headline_html = "".join(
        f'<span class="line{" hl" if i == hi else ""}" style="font-size:{size}px">{esc(x)}</span>'
        for i, x in enumerate(lines)
    )

    d = date.fromisoformat(pack["date"])
    serial = f'NO.{d.isocalendar().week:02d} &nbsp;·&nbsp; {esc(pack.get("weekday", ""))} &nbsp;·&nbsp; {d.strftime("%m.%d")}'
    repl = {
        "__BG__": style["bg"], "__INK__": style["ink"], "__ACCENT__": style["accent"],
        "__LINE__": style["line"], "__GHOST__": style["ghost"], "__INKLINE__": style["inkline"],
        "__BADGEINK__": style["badgeink"], "__BADGESHADOW__": style["badgetshadow"],
        "__KICKER__": esc(cover.get("kicker", "打工人 · 效率")),
        "__SERIAL__": serial, "__HEADLINE__": headline_html,
        "__SUB__": esc(cover.get("sub", "")), "__BADGE__": esc(cover.get("badge", "附我的看板")),
        "__LOGO__": "" if strip_brand else "<b>Heyban</b><br>看板管理法 · 把我的一周摊开",
    }
    for k, v in repl.items():
        tpl = tpl.replace(k, v)
    return tpl


def render_douyin_cover(pack: dict) -> str:
    """抖音平台发布用的竖封面：3:4（1080×1440），复用首图的简洁大字风格。

    与小红书首图同源（同一 headline/kicker/sub，保证文案前后一致、不编造），
    仅把底部徽标换成更口语的口播钩子；平台改版或换风格只改 main.cover。
    """
    main = pack.get("main", {})
    cov = dict(main.get("cover", {}))
    hook = pack.get("douyin_cover_badge") or "一张纸也能做"
    cov["badge"] = hook
    return render_cover(pack, cov)


def render_zhihu_cover(pack: dict) -> str:
    """知乎文章封面：1200×675 横版，冷灰底 + 青绿点缀，区别于小红书/抖音封面。

    知乎封面在不同位置可能被裁成不同比例，因此主标题收在画面中央约 55% 宽度、
    垂直居中的安全带内；顶部 kicker / 底部署名是可裁区，裁掉不影响信息。
    文案仍取自 main.cover，不新增产品事实、不带官网与优惠码。
    """
    tpl = (TEMPLATES / "zhihu-cover.html").read_text(encoding="utf-8")
    cov = pack["main"].get("cover", {})
    lines = [str(x) for x in (cov.get("headline") or [pack["main"]["title"]])][:3]
    longest = max(visual_len(x) for x in lines)
    size = max(38, min(64, int(620 / longest)))
    hi = cov.get("hl_index", len(lines) - 1)
    if isinstance(hi, bool) or not isinstance(hi, int) or not (0 <= hi < len(lines)):
        hi = len(lines) - 1
    headline_html = "".join(
        f'<span class="line{" hl" if i == hi else ""}" style="font-size:{size}px">{esc(x)}</span>'
        for i, x in enumerate(lines)
    )
    d = date.fromisoformat(pack["date"])
    serial = f'NO.{d.isocalendar().week:02d} &nbsp;·&nbsp; {esc(pack.get("weekday", ""))} &nbsp;·&nbsp; {d.strftime("%m.%d")}'
    repl = {
        "__BG__": "#F4F6F8", "__INK__": "#16212E", "__ACCENT__": "#2E7D72",
        "__MUTED__": "#6B7787", "__LINE__": "rgba(22,33,46,.10)",
        "__DOT__": "rgba(22,33,46,.10)",
        "__KICKER__": esc(cov.get("kicker", "打工人 · 效率实测")),
        "__SERIAL__": serial, "__HEADLINE__": headline_html,
        "__SUB__": esc(cov.get("sub", "")),
        "__FOOT__": esc(pack.get("main", {}).get("discussion", "先给正事留个位置")),
    }
    for k, v in repl.items():
        tpl = tpl.replace(k, v)
    return tpl


# ---------------------------------------------------------------- 看板图
def tag_html(name: str, colors: dict, cls: str = "tag") -> str:
    color = colors.get(name, "#7A8699")
    return f'<span class="{cls}" style="background:{esc(color)}">{esc(name)}</span>'


def legend_html(items: list[dict], foot_note: str) -> str:
    """圈注说明统一放到底部图例，避免气泡遮挡界面内容。"""
    marks = "①②"
    lis = "".join(
        f'<div class="lg"><b>{marks[i]}</b> {esc(c["label"])} · {esc(c.get("note", ""))}</div>'
        for i, c in enumerate(items[:2])
    )
    return f'<div class="legend">{lis}</div><div class="f1">{esc(foot_note)}</div>'


def render_board(pack: dict, preset: dict, colors: dict) -> str:
    tpl = (TEMPLATES / "board.html").read_text(encoding="utf-8")
    cols = []
    for col in preset["lists"]:
        cards = []
        for c in col["cards"]:
            tags = "".join(tag_html(t, colors) for t in c.get("tags", []))
            due = c.get("due", "")
            cls = "due done" if "已完成" in due else ("due" if ("今天" in due or "明天" in due) else "due normal")
            pri = c.get("priority", "中")
            pri_txt = {"高": "高优先", "中": "中优先", "低": "低优先"}.get(pri, pri)
            extra = []
            if c.get("complexity"):
                extra.append(f'<span class="cmt">{esc(c["complexity"])}</span>')
            if c.get("comments"):
                extra.append(f'<span class="cmt">评论 {int(c["comments"])}</span>')
            if c.get("attachments"):
                extra.append(f'<span class="cmt">附件 {int(c["attachments"])}</span>')
            if c.get("linked"):
                extra.append('<span class="cmt">关联</span>')
            if c.get("follow"):
                extra.append('<span class="cmt">★ 已关注</span>')
            cards.append(
                '<div class="card">'
                f'<div class="tags">{tags}</div>'
                f'<div class="ctitle">{esc(c["title"])}</div>'
                '<div class="meta">'
                f'<span class="{cls}">{esc(due)}</span>'
                f'<span class="pri">{esc(pri_txt)}</span>'
                '<span class="mspacer"></span>'
                + "".join(extra) +
                f'<span class="miniav">{esc(str(c.get("member", "我"))[0])}</span>'
                '</div></div>'
            )
        cols.append(
            '<div class="col"><div class="colhead">'
            f'<span class="bar"></span><span class="n">{esc(col["name"])}</span>'
            f'<span class="cnt">{len(col["cards"])}</span></div>'
            + "".join(cards) +
            '<div class="add">+ 添加卡片</div></div>'
        )

    marks = preset.get("callouts", [])[:2]
    callouts = [
        f'<div class="callout" style="top:{int(c["top"])}px;left:{int(c["left"])}px;'
        f'width:{int(c["w"])}px;height:{int(c["h"])}px"><div class="num">{i}</div></div>'
        for i, c in enumerate(marks, 1)
    ]
    repl = {
        "__PROJECT__": esc(preset["project"]),
        "__BOARD_SUB__": esc(preset.get("board_sub", "")),
        "__COLBAR__": "#2F6BFF",
        "__LISTS__": "".join(cols),
        "__CALLOUTS__": "".join(callouts),
        "__LEGEND__": legend_html(marks, "图为示例数据 · 看板 / 列表 / 卡片三层结构"),
    }
    for k, v in repl.items():
        tpl = tpl.replace(k, v)
    return tpl


# ---------------------------------------------------------------- 详情页
def render_detail(preset: dict, colors: dict) -> str:
    tpl = (TEMPLATES / "detail.html").read_text(encoding="utf-8")
    d = preset["detail"]
    checks, done = [], 0
    for item in d.get("checklist", []):
        ok = bool(item.get("done"))
        done += int(ok)
        checks.append(
            f'<div class="chk{" done" if ok else ""}">'
            f'<div class="box{" on" if ok else ""}">{"✓" if ok else ""}</div>'
            f'<span class="tx">{esc(item["text"])}</span></div>'
        )
    total = len(d.get("checklist", [])) or 1
    comments = "".join(
        '<div class="comment"><div class="cav">我</div>'
        f'<div class="cbody"><b>{esc(c.get("who","我"))} · 刚刚</b>{esc(c.get("text",""))}</div></div>'
        for c in d.get("comments", [])
    )
    callouts = "".join(
        f'<div class="callout" style="top:{c["top"]}px;left:{c["left"]}px;'
        f'width:{c["w"]}px;height:{c["h"]}px"><div class="num">{i}</div></div>'
        for i, c in enumerate(DETAIL_CALLOUTS, 1)
    )
    member = str(d.get("member", "我"))
    extra_side = ""
    if d.get("linked"):
        extra_side += ('<div class="sect"><div class="lbl">关联卡片</div>'
                       f'<div class="graybox">{esc(d["linked"])}</div></div>')
    if d.get("follow"):
        extra_side += ('<div class="sect"><div class="lbl">关注</div>'
                       '<div class="graybox">★ 已关注</div></div>')
    if d.get("activity"):
        extra_side += ('<div class="sect"><div class="lbl">任务动态</div>'
                       + "".join(f'<div class="graybox" style="font-size:15px;margin-bottom:7px">'
                                 f'{esc(x)}</div>' for x in d["activity"][:3]) + '</div>')
    repl = {
        "__PROJECT__": esc(preset["project"]),
        "__LIST_NAME__": esc(d.get("list_name", "进行中")),
        "__CARD_TITLE__": esc(d["card_title"]),
        "__DESCRIPTION__": esc(d.get("description", "")),
        "__CHECKLIST__": "".join(checks),
        "__DONE__": str(done), "__TOTAL__": str(total),
        "__PCT__": str(round(done / total * 100)),
        "__COMMENTS__": comments,
        "__DUE__": esc(d.get("due", "")),
        "__TAGS__": "".join(tag_html(t, colors) for t in d.get("tags", [])),
        "__PRIORITY__": esc(d.get("priority", "中")),
        "__CALLOUTS__": callouts,
        "__LEGEND__": legend_html(DETAIL_CALLOUTS, "图为示例数据 · 卡片详情"),
        "__MEMBER__": esc(member), "__MEMBER_SHORT__": esc(member[0]),
        "__COMPLEXITY__": esc(d.get("complexity") or "2 （约 2 小时）"),
        "__ATTACHMENTS__": esc(f'📎 已上传 {int(d["attachments"])} 个文件'
                               if d.get("attachments") else
                               ("暂无附件" if "attachments" in d else "📎 已上传 1 个文件")),
        "__EXTRA_SIDE__": extra_side,
    }
    for k, v in repl.items():
        tpl = tpl.replace(k, v)
    return tpl


# ---------------------------------------------------------------- 截图
def shoot(html_text: str, out_png: Path, size: tuple[int, int], chrome: str, tmp: Path) -> None:
    html_path = tmp / (out_png.stem + ".html")
    html_path.write_text(html_text, encoding="utf-8")
    w, h = size
    cmd = [
        chrome, "--headless", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
        "--allow-file-access-from-files",
        f"--screenshot={out_png}", f"--window-size={w},{h}",
        "--force-device-scale-factor=1", "--virtual-time-budget=1500",
        f"--user-data-dir={tmp / ('profile_' + out_png.stem)}",
        f"file://{html_path}",
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if not out_png.exists() or out_png.stat().st_size < 3000:
        raise RuntimeError(f"截图失败 {out_png.name}: {r.stderr[-500:]}")
    # 用 Pillow 校验尺寸并规范为 RGB PNG
    try:
        from PIL import Image
        with Image.open(out_png) as im:
            if im.size != size:
                print(f"  ! {out_png.name} 尺寸 {im.size} != 预期 {size}，已按比例裁切")
                im = im.crop((0, 0, size[0], size[1]))
            im.convert("RGB").save(out_png, "PNG", optimize=True)
    except ImportError:
        pass


# ---------------------------------------------------------------- 真实截图覆盖
# ---------------------------------------------------------------- 功能焦点
def load_focus_cfg() -> dict | None:
    """功能焦点配置；缺失时返回 None，走旧的整图 + 固定圈注路径。"""
    if not FOCUS_CFG.exists():
        return None
    try:
        return load_json(FOCUS_CFG)
    except Exception as e:
        print(f"  ! 功能焦点配置读取失败，回退旧版式：{e}")
        return None


def industry_info(pack: dict) -> tuple[str, dict, dict] | None:
    """读 pack.industry，返回 (id, 行业配置, preset)。配置缺失 / 未知行业时返回 None。

    局部 import 避免与 industry_boards.py（它会 import 本模块复用 shoot）形成循环依赖。
    """
    iid = pack.get("industry")
    if not iid or not INDUSTRY_CFG.exists():
        return None
    try:
        import industry_boards as boards
        doc = boards.load()
        if iid not in doc.get("industries", {}):
            print(f"  ! 未知行业 {iid}，示例看板沿用默认数据")
            return None
        return iid, doc["industries"][iid], boards.as_preset(doc, iid)
    except Exception as e:
        print(f"  ! 行业示例看板读取失败，沿用默认数据：{e}")
        return None


def focus_text(pack: dict) -> str:
    """把当日推文里能反映「今天讲什么」的字段拼成一段，供关键词打分。"""
    m = pack.get("main", {})
    parts = [
        str(pack.get("pillar", "")), str(pack.get("core", "")), str(pack.get("board", "")),
        str(m.get("title", "")), str(m.get("body", "")),
        str((m.get("cover") or {}).get("sub", "")),
    ]
    cov = m.get("cover") or {}
    parts += [str(x) for x in (cov.get("headline") or [])]
    story = pack.get("image_story") or {}
    for key in ("board", "detail"):
        s = story.get(key) or {}
        parts += [str(s.get("headline", ""))]
        parts += [f'{x.get("t","")}{x.get("d","")}' for x in (s.get("steps") or [])]
    for a in pack.get("alts", []):
        parts += [str(a.get("title", "")), str(a.get("angle", ""))]
    return " ".join(parts)


def recent_focus_ids(before_date: str, days: int) -> list[str]:
    """从 index.json 读最近几天用过的焦点，最近一天排在最前。"""
    path = OUTPUT / "index.json"
    if not path.exists():
        return []
    try:
        packs = load_json(path).get("packs", [])
    except Exception:
        return []
    cutoff = (date.fromisoformat(before_date) - timedelta(days=days)).isoformat()
    rows = [p for p in packs if p.get("date", "") < before_date and p.get("date", "") >= cutoff]
    rows.sort(key=lambda p: p.get("date", ""), reverse=True)
    return [p.get("_image_focus", "") for p in rows if p.get("_image_focus")]


def choose_focus(pack: dict, cfg: dict) -> tuple[str, dict]:
    """选当日功能焦点。优先级：显式指定 > 关键词打分 > 板块兜底 > 日期轮转。

    关键词打分会排除最近几天用过的焦点，保证连续几天的配图不重样。
    返回 (focus_id, focus_spec)。
    """
    focuses = cfg["focuses"]
    sel = cfg.get("selection", {})
    default = sel.get("default", next(iter(focuses)))
    text = focus_text(pack)
    explicit = pack.get("image_focus")

    if isinstance(explicit, dict):
        explicit = explicit.get("board") or explicit.get("detail")
    if isinstance(explicit, str) and explicit in focuses:
        return explicit, focuses[explicit]

    recent = recent_focus_ids(pack["date"], sel.get("exclude_recent_days", 4))
    banned = set(recent)
    m = pack.get("main", {})
    title = str(m.get("title", "")) + " " + str((m.get("cover") or {}).get("sub", ""))
    scored = []
    for fid, spec in focuses.items():
        kws = spec.get("keywords", [])
        # 标题/副标题里的命中权重更高，避免「列表 / 状态」这类泛词抢过当天真正的主题
        score = sum(3 for kw in kws if kw in title) + sum(1 for kw in kws if kw in text)
        scored.append((score, fid, spec))
    scored.sort(key=lambda x: (-x[0], x[1]))

    fresh = [s for s in scored if s[1] not in banned]
    pool = fresh or scored
    if pool[0][0] > 0:
        fid, spec = pool[0][1], pool[0][2]
        why = f'关键词得分 {pool[0][0]}' + ("（已排除近期焦点）" if fresh else "")
        return fid, {**spec, "_why": why}

    fb = sel.get("pillar_fallback", {}).get(pack.get("pillar_id", ""), default)
    if fb in focuses:
        return fb, {**focuses[fb], "_why": "板块兜底"}
    ids = sorted(focuses)
    idx = date.fromisoformat(pack["date"]).toordinal() % len(ids)
    fid = ids[idx]
    return fid, {**focuses[fid], "_why": "日期轮转"}


def focus_view_spec(spec: dict, key: str, canvas: dict) -> dict:
    """把某个焦点的 board/detail 规格转成渲染用的画布坐标配置。"""
    v = dict(spec[key])
    x, y, w, h = v["crop"]
    cw, ch = canvas.get("w", 1080), canvas.get("h", 675)
    sx, sy = cw / w, ch / h
    marks = []
    for m in v.get("callouts", [])[:2]:
        num = m.get("num", "right")
        top = round((m["y"] - y) * sy)
        left = round((m["x"] - x) * sx)
        bw = round(m["w"] * sx)
        bh = round(m["h"] * sy)
        # 编号圆点挂在圈注外沿：上方 17px，num=right 时再往右 17px。
        # 圈注贴着画布边缘时圆点会被裁掉（如 cards/board 圈1 top=11），
        # 统一收进安全区，避免逐个焦点手改坐标。
        top = max(20, min(top, ch - bh - 4))
        if num == "right":
            left = min(left, cw - 20 - bw)
            bw = min(bw, cw - 20 - left)
        else:
            left = max(20, left)
            bw = min(bw, cw - 4 - left)
        marks.append({"top": top, "left": left, "w": bw, "h": bh, "num": num})
    v["callouts"] = marks
    v["crop"] = [x, y, w, h]
    return v


def resolve_real_sources(focus: tuple[str, dict] | None = None,
                         industry: str | None = None,
                         date: str | None = None) -> dict:
    """返回 {输出文件名: (真实截图路径, 渲染配置)}；没有真实截图时为空。

    有功能焦点时按焦点裁切放大真实界面的对应功能区域；无焦点（旧配置 / 兼容路径）
    时整张缩小并沿用 real-annotations.json 的固定圈注。
    指定行业且 assets/real/<industry>/ 里两张截图齐全时，改用该行业的真实截图；
    否则回退默认 assets/real/，保证旧内容包不受影响。
    """
    base = ASSETS_REAL
    daily = OUTPUT / date / "shots" if date else None
    if daily and (daily / "board.png").exists() and (daily / "detail.png").exists():
        # capture_real.py --date 按当天文案在线建板后截取的真实界面，优先于任何固定图。
        base = daily
        print(f"  使用当日内容截图：{daily.relative_to(ROOT.parent)}")
    elif industry:
        cand = ASSETS_REAL / industry
        if (cand / "board.png").exists() and (cand / "detail.png").exists():
            base = cand
        else:
            print(f"  ! 暂无 assets/real/{industry}/ 的真实截图，沿用默认真实界面")
    out = {}
    names = (("board", "02-board.png"), ("detail", "03-detail.png"))
    if focus:
        fid, spec = focus
        fcfg = load_focus_cfg() or {}
        canvas = fcfg.get("canvas", {"w": 1080, "h": 675})
        for key, outname in names:
            v = focus_view_spec(spec, key, canvas)
            # 2026-11-24 用户反馈：03 详情图必须显示完整卡片，不再按焦点切局部。
            # 焦点特写只用于 02-board；03-detail 恒用 detail_view 全卡视图。
            if key == "detail" and fcfg.get("detail_view", {}).get("crop"):
                dv = fcfg["detail_view"]
                v["crop"] = list(dv["crop"])
                v["callouts"] = []
                v["foot_note"] = dv.get("foot_note", v.get("foot_note", ""))
            src = base / v.get("source", f"{key}.png")
            if not src.exists():
                continue
            v["_focus_id"] = fid
            v["_focus_label"] = spec.get("label", "")
            v["_focus_badge"] = spec.get("badge", "")
            out[outname] = (src, v)
        return out
    # 兼容旧路径：整图 + 固定圈注
    if not REAL_ANNOT.exists():
        return {}
    try:
        cfg = load_json(REAL_ANNOT)
    except Exception:
        return {}
    for key, outname in names:
        c = cfg.get(key, {})
        src = base / c.get("source", f"{key}.png")
        if src.exists():
            out[outname] = (src, c)
    return out


# 未写 image_story 时的兜底：只讲方法，不列功能点、不出现产品名、不硬截正文
FALLBACK_STEPS = {
    "board": [
        {"t": "先摊开，不整理", "d": "把所有事搬到一处，别边挑边搬"},
        {"t": "按到期那天重排", "d": "不按想起来的顺序"},
        {"t": "一周扫一次", "d": "看哪天挤了三件，趁早挪开"},
    ],
    "detail": [
        {"t": "写死一个到期的日子", "d": "「大概这周」不算，写具体哪天"},
        {"t": "再补一个分类", "d": "工作 / 生活 / 学习，够用就行"},
        {"t": "换成一张纸也成立", "d": "管用的不是软件，是这两件事"},
    ],
}


def derive_image_story(pack: dict, key: str, cfg: dict) -> dict:
    """02/03 下半部文案随当日推文走，不列功能点。

    优先用 pack.image_story[key]（每日内容包按当天推文手写，含 kicker / headline /
    steps / foot_note）；未写时用当日封面的人群标签与副标题，配一组通用方法叙事，
    保证每天都不再出现固定的「看板视图 / 截止日期 / 标签分类」功能清单。
    """
    m = pack.get("main", {})
    cov = m.get("cover", {})
    kicker = cov.get("kicker") or pack.get("pillar", "打工人")
    explicit = (pack.get("image_story") or {}).get(key) or {}

    if explicit.get("steps"):
        return {
            "kicker": explicit.get("kicker") or kicker,
            "headline": explicit.get("headline") or cov.get("sub") or m.get("title", ""),
            "steps": explicit["steps"][:3],
            "foot_note": explicit.get("foot_note") or cfg.get("foot_note") or "图为示例数据",
        }
    return {
        "kicker": kicker,
        "headline": cov.get("sub") or m.get("title", ""),
        "steps": [dict(x) for x in FALLBACK_STEPS.get(key, FALLBACK_STEPS["board"])],
        "foot_note": cfg.get("foot_note") or "图为示例数据",
    }


def fit_real_image(src: Path, dst: Path, size: tuple[int, int], crop: list[int] | None = None) -> str:
    """真实截图输出成顶部截图条（1080x675）。

    有 crop（原图 [x,y,w,h]，宽高比 1.6）时先按焦点裁切功能区域再等比缩放，
    让每天上半部聚焦不同的界面功能；无 crop 时整张等比缩放并裁掉底部空白。
    注意不能生成完整 1080x1350 画布，否则模板再用 background-size:1080px 675px
    会二次压缩，导致截图压扁、圈注坐标全部偏移。
    返回采样出的深色 hex，供叠加模板把下半部做成同色，避免色差断层。
    """
    from PIL import Image
    im = Image.open(src).convert("RGB")
    shot_h = round(size[0] * 750 / 1200)  # 截图视口 1200x750 → 1080x675
    if crop:
        x, y, w, h = crop
        x = max(0, min(x, im.width - w))
        y = max(0, min(y, im.height - h))
        im = im.crop((x, y, x + w, y + h)).resize((size[0], shot_h), Image.LANCZOS)
    else:
        nh = round(im.height * size[0] / im.width)
        im = im.resize((size[0], nh), Image.LANCZOS)
        if nh > shot_h:
            im = im.crop((0, 0, size[0], shot_h))
    # 多点采样取最暗色：详情页弹窗是白色且可能占满底部中点，
    # 只取底部中间会误判成浅色，导致下半部说明区白字不可读。
    samples = [
        im.getpixel((x, y))
        for x in (8, im.width // 2, im.width - 8)
        for y in (im.height - 8, im.height // 2)
    ]
    bg_px = min(samples, key=lambda c: sum(c))
    dark = "#%02X%02X%02X" % bg_px
    im.save(dst, "PNG")
    return dark


def render_real_overlay(bg: Path, cfg: dict, dark: str, story: dict, strip_brand: bool = False) -> str:
    """真实截图 + 当日推文叙事文案 + 当日功能焦点角标；下半部不列功能清单。"""
    tpl = (TEMPLATES / "real-overlay.html").read_text(encoding="utf-8")
    # 2026-11-24 用户反馈：小红书看板配图不要红框圈注。保留真实截图原貌，
    # 仅用下方叙事文案与右侧功能焦点角标点题，不再叠红框/编号圆点。
    marks = []  # 不再注入 callout；保留 cfg 坐标供自检与其它下游使用
    callouts = ""
    legend = ""
    badge = cfg.get("_focus_badge", "")
    focus_html = (
        f'<div class="focus"><div class="dot"></div>'
        f'<div class="fl">今日焦点</div><div class="fv">{esc(badge)}</div></div>'
        if badge else ""
    )
    steps_html = "".join(
        f'<div class="st"><div class="idx">{i:02d}</div><div class="tx">'
        f'<div class="t">{esc(s.get("t", ""))}</div>'
        f'<div class="d">{esc(s.get("d", ""))}</div>'
        f'</div></div>'
        for i, s in enumerate(story.get("steps", [])[:3], 1)
    )
    repl = {
        "__BG__": bg.as_uri(),
        "__DARK__": dark,
        "__CALLOUTS__": callouts,
        "__FOCUS__": focus_html,
        "__KICKER__": esc(story.get("kicker") or "打工人 · 今日"),
        "__HEADLINE__": esc(story.get("headline") or cfg.get("headline", "")),
        "__STEPS__": steps_html,
        "__FOOTNOTE__": esc(story.get("foot_note") or cfg.get("foot_note")
                            or legend or "图为真实产品界面 · 示例数据"),
        "__DOMAIN__": "" if strip_brand else "<b>heyban.cn</b>",
    }
    for k, v in repl.items():
        tpl = tpl.replace(k, v)
    return tpl


# ---------------------------------------------------------------- 文档
def build_readme(pack: dict, image_names: list[str], real_set: set[str] | None = None) -> str:
    real_set = real_set or set()
    m = pack["main"]
    lines = [
        f'# {pack["date"]}（{pack.get("weekday","")}）· 今日内容包', "",
        f'> 板块：**{pack.get("pillar","")}**　｜　周轮动：第 {date.fromisoformat(pack["date"]).isocalendar().week} 周　｜　'
        f'发布窗口：{pack.get("publish",{}).get("xhs_time","15:00-16:00")}', "",
        "---", "", "## 一、今日热点信号（联网趋势，非小红书官方榜单）", "",
    ]
    for i, s in enumerate(pack.get("trend_signals", []), 1):
        lines += [f'**{i}. [{esc(s.get("keyword", ""))}] {esc(s.get("signal", ""))}**', ""]
        if s.get("why_it_works"):
            lines += [f'- 为什么有效：{esc(s["why_it_works"])}']
        if s.get("source"):
            lines += [f'- 来源：{esc(s["source"])}']
        lines.append("")
    vb = pack.get("viral_breakdown", {})
    if vb:
        lines += ["## 二、爆款结构拆解", "",
                  f'- 钩子类型：{esc(vb.get("hook",""))}',
                  f'- 结构：{esc(vb.get("structure",""))}',
                  f'- 低粉也能起量的原因：{esc(vb.get("why_low_fan_works",""))}', "", "---", ""]
    lines += ["## 三、主推内容（可直接发布）", "", f'### 标题', "", m["title"], "", "### 正文", "", m["body"], ""]
    lines += ["### 话题标签", "", " ".join(m.get("tags", [])), ""]
    lines += ["### 结尾引导讨论", "", m.get("discussion", ""), ""]
    platforms = pack.get("platforms") or {}
    dy = m.get("douyin", {})
    if dy and not platforms.get("douyin"):
        lines += ["### 抖音同步版（30-45 秒口播）", "", f'**标题**：{dy.get("title","")}', "", "```", dy.get("script", ""), "```", ""]
    if platforms:
        lines += ["---", "", "## 四、多平台适配版（同一选题，换叙述方式）", "",
                  "> 三个平台均为成品成稿，不是小红书正文换标题。完整文案也可直接取 `platforms.md`，"
                  "或在工作台里一键切换、复制、微调。", ""]
        for pid, label in (("bilibili", "B站"), ("douyin", "抖音"), ("zhihu", "知乎")):
            v = platforms.get(pid)
            if not v:
                continue
            meta = v.get("meta", {})
            info = "　｜　".join(x for x in (meta.get("duration", ""),
                                            ("建议 " + meta["publish"]) if meta.get("publish") else "",
                                            ("、".join(meta.get("topics", [])))) if x)
            lines += [f'### {label} · {esc(v.get("title", ""))}', ""]
            if info:
                lines += [info, ""]
            lines += ["```", v.get("body", ""), "```", ""]
            notes = v.get("notes") or []
            if notes:
                lines += ["**改编说明**", ""] + [f'- {esc(str(n).lstrip("· ").strip())}' for n in notes] + [""]
    alts = pack.get("alts", [])
    if alts:
        lines += [f'## {"五" if platforms else "四"}、备选选题', ""]
        for i, a in enumerate(alts, 1):
            lines += [f'{i}. **{esc(a.get("title",""))}**　—　{esc(a.get("angle",""))}',
                      f'   - 钩子：{esc(a.get("hook",""))}', ""]
    fid = pack.get("_image_focus", "")
    badge = ""
    if fid and FOCUS_CFG.exists():
        try:
            badge = (load_json(FOCUS_CFG)["focuses"].get(fid) or {}).get("badge", "")
        except Exception:
            pass
    focus_note = f'（`{fid}`）' if fid else ""
    lines += [f'## {"六" if platforms else "五"}、配图（已自动生成）', ""]
    if fid:
        lines += [f'> 今日功能焦点：**{esc(badge or fid)}**{focus_note}　—　从 7 个真实功能里按当日推文选取，'
                  '并排除近几天用过的焦点，逐日轮换、逐步把看板功能介绍一遍（卡片拆分 / 列表流转 / '
                  '截止日期 / 标签分类 / 筛选与视图 / 卡片详情 / 自动化与操作）。'
                  '02 / 03 上半部来自 heyban.cn 生产环境登录后截取的真实页面（由 `capture_real.py` 生成，'
                  '非本机渲染示意图）：02-board 按当日焦点取景特写，03-detail 固定展示完整卡片'
                  '（标题 / 字段 / 描述 / 清单 / 评论），并在截图前给部分卡片设置真实封面让页面更饱满。'
                  '按 2026-11-24 起的新规范不在截图上叠红框圈注，下半部仍是当日方法叙事，不列功能清单。', ""]
    ind_id = pack.get("_industry", "")
    if ind_id:
        lines += [f'> 今日示例看板：**{esc(pack.get("_industry_name") or ind_id)}**（`{ind_id}`）'
                  f'　—　模板库「{esc(pack.get("_industry_template", ""))}」，'
                  '示例数据取自 `config/industry-boards.json`；行业只决定看板里的示例内容，'
                  '不改变当日选题与文案。预览见 `industry-boards.html`。', ""]
    captions = {
        "01-cover.png": "首图 · 大字标题，3:4 竖版",
        "02-board.png": f'看板总览 · 真实界面「{esc(badge or "功能")}」特写 + 当日推文的方法三步',
        "03-detail.png": f'卡片详情 · 真实界面「{esc(badge or "功能")}」特写 + 当日推文的收口三行',
        "zhihu-cover.png": "知乎文章封面 · 1200×675 横版，核心信息居中适配多种裁切",
    }
    for n in image_names:
        src = "heyban.cn 生产环境真实页面截图" if n in real_set else "程序化生成示意图"
        lines += [f'- `{n}` — {captions.get(n, "配图")}（{src}）', ""]
    lines += [f'## {"七" if platforms else "六"}、发布清单（这部分由你完成）', "",
              "- [ ] 15:00-16:00 发布小红书（首图 + 3 张配图）",
              "- [ ] 抖音同步分发（口播字幕用上面的抖音版）",
              "- [ ] B站 / 知乎按需分发（用 `platforms.md` 里的成稿）",
              "- [ ] 知乎：设封面 `zhihu-cover.png`，并按 `platforms.md` 的锚点手动插入 02-board / 03-detail 看板截图",
              "- [ ] 发布后黄金 1 小时：回复评论区全部留言",
              f'- [ ] 引导讨论：{m.get("discussion", "大家平时用什么工具管理任务？")}', ""]
    dp = pack.get("discussion_plan") or {}
    if dp.get("enabled"):
        q = dp.get("quota") or {}
        lines += ["## 八、平台讨论参与（手动）", "",
                  f'> 今日重点痛点：{"、".join(dp.get("pain_points", []))}', "",
                  f'- 每平台 {q.get("per_platform", 2)} 条、全天不超过 {q.get("max_total", 8)} 条；'
                  '脚本不自动评论、不回私信，全部由你手动发。',
                  f'- 话术结构：{" → ".join(dp.get("reply_shape", []))}',
                  f'- {dp.get("heyban_rule", "")}']
        for k, label in (("xhs", "小红书"), ("douyin", "抖音"), ("bilibili", "B站"), ("zhihu", "知乎")):
            pv = (dp.get("platforms") or {}).get(k) or {}
            terms = "、".join(pv.get("search") or [])
            lines += [f'- {label}：{pv.get("where", "")}；搜 {terms}；{pv.get("brand_placement", "")}']
        if dp.get("brand_day"):
            lines += ["", f'> 今天是露出日：{dp.get("site", "")} / {dp.get("promo_code", "")} {dp.get("promo_text", "")}'
                      ' 只按上面各平台位置放，不要进小红书正文（实测违规）、知乎正文/评论或抖音口播。',
                      f'> 置顶评论 / 简介：{dp.get("comment_line", "")}']
        else:
            lines += ["", f'> 今天不是露出日：讨论里只讲方法，不提官网和优惠码；下次露出日 {dp.get("next_brand_date", "")}。']
        lines += [""]
    lines += ["---", "", "> 文案与配图由自动化生成，发布前请按 brand.md 自检清单快速过一遍。"]
    return "\n".join(lines) + "\n"


def build_post_txt(pack: dict) -> str:
    m = pack["main"]
    return "\n".join([
        m["title"], "", m["body"], "", " ".join(m.get("tags", [])), "",
        f'（{m.get("discussion", "")}）',
    ]) + "\n"


def build_platforms_md(pack: dict) -> str:
    """独立的多平台成稿文件，方便直接复制去各平台发布。"""
    m, platforms = pack["main"], pack.get("platforms") or {}
    labels = (("xhs", "小红书（原文）"), ("bilibili", "B站"), ("douyin", "抖音"), ("zhihu", "知乎"))
    lines = [f'# {pack["date"]} · 多平台适配文案', "",
             f'> 主推选题：{m["title"]}', "",
             "> 同一选题，四种叙述方式。平台调性见 `config/platform-rules.json`，"
             "软植入铁律见 `config/brand.md` 第 9 节。", "",
             "> 发布与评论回复由你完成；四个平台的互动提问各不相同，请勿混用。", "", "---", ""]
    for pid, label in labels:
        if pid == "xhs":
            lines += [f'## {label}', "", m["title"], "", m["body"], "",
                      " ".join(m.get("tags", [])), "", f'（{m.get("discussion", "")}）', "", "---", ""]
            continue
        v = platforms.get(pid)
        if not v:
            continue
        meta = v.get("meta", {})
        info = "　｜　".join(x for x in (meta.get("duration", ""),
                                        ("建议 " + meta["publish"]) if meta.get("publish") else "",
                                        ("、".join(meta.get("topics", [])))) if x)
        lines += [f'## {label}', ""]
        if info:
            lines += [info, ""]
        lines += [f'### 标题', "", v.get("title", ""), "", "### 正文 / 脚本", "", v.get("body", ""), ""]
        notes = v.get("notes") or []
        if notes:
            lines += ["### 改编说明", ""] + [f'- {str(n).lstrip("· ").strip()}' for n in notes] + [""]
        if pid == "zhihu":
            plan = v.get("image_plan") or []
            if plan:
                lines += ["### 看板截图插入位置（手动）", "",
                          "> 标题与正文已由脚本填好；图片请你在知乎编辑窗口按下面锚点手动插入，脚本不自动插图。", ""]
                for i, slot in enumerate(plan[:4], 1):
                    anchor = esc(str(slot.get("after_text", "")))
                    fname = esc(str(slot.get("file", "")))
                    cap = esc(str(slot.get("caption", "")))
                    line = f'{i}. 在「{anchor}」这段之后插入 `{fname}`'
                    lines += [line + (f' — {cap}' if cap else ''), ""]
        lines += ["---", ""]
    dp = pack.get("discussion_plan") or {}
    if dp.get("enabled"):
        lines += ["## 平台讨论参与（手动，不自动回评）", "",
                  f'今日痛点：{"、".join(dp.get("pain_points", []))}', "",
                  f'{dp.get("voice", "")}', "", dp.get("heyban_rule", ""), ""]
        for k, label in (("xhs", "小红书"), ("douyin", "抖音"), ("bilibili", "B站"), ("zhihu", "知乎")):
            pv = (dp.get("platforms") or {}).get(k) or {}
            lines += [f'- **{label}**：{pv.get("where", "")}；{pv.get("brand_placement", "")}']
        if dp.get("brand_day"):
            lines += ["", f'露出日话术：官网与优惠码只放置顶评论/简介「{dp.get("comment_line", "")}」；'
                      '小红书正文不写域名（实测违规）。']
        else:
            lines += ["", f'非露出日：只讲方法，不提官网和优惠码；下次露出日 {dp.get("next_brand_date", "")}。']
        lines += [""]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 索引
def update_index(pack: dict, day_dir: Path, image_names: list[str],
                 real_set: set[str] | None = None) -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    idx_path = OUTPUT / "index.json"
    idx = {"updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "packs": []}
    if idx_path.exists():
        try:
            idx = load_json(idx_path)
        except Exception:
            pass
    entry = dict(pack)
    entry["_dir"] = day_dir.name
    entry["_images"] = image_names
    entry["_real_images"] = sorted(real_set or set())
    idx["packs"] = [p for p in idx.get("packs", []) if p.get("date") != pack["date"]]
    idx["packs"].append(entry)
    idx["packs"].sort(key=lambda p: p.get("date", ""), reverse=True)
    idx["packs"] = idx["packs"][:60]
    idx["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    idx_path.write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
    # file:// 下 fetch JSON 会被 CORS 拦截，因此同步产出可直接 <script src> 的 data.js
    js = "window.HB_DATA = " + json.dumps(idx, ensure_ascii=False, separators=(",", ":")) + ";\n"
    (OUTPUT / "data.js").write_text(js, encoding="utf-8")
    # 平台调性规则同步成 <script> 可加载的 js，供工作台 / 规则引擎 / AI 精修共用
    rules_path = CONFIG / "platform-rules.json"
    if rules_path.exists():
        rules = load_json(rules_path)
        (OUTPUT / "platform-rules.js").write_text(
            "window.HB_PLATFORM_RULES = "
            + json.dumps(rules, ensure_ascii=False, separators=(",", ":")) + ";\n",
            encoding="utf-8")

    hist_path = OUTPUT / "history.json"
    hist = {"used": []}
    if hist_path.exists():
        try:
            hist = load_json(hist_path)
        except Exception:
            pass
    used = [u for u in hist.get("used", []) if u.get("date") != pack["date"]]
    used.append({
        "date": pack["date"],
        "pillar_id": pack.get("pillar_id", ""),
        "topic_id": pack.get("main", {}).get("topic_id", ""),
        "title": pack.get("main", {}).get("title", ""),
        "image_focus": pack.get("_image_focus", ""),
        "industry": pack.get("_industry", ""),
    })
    hist["used"] = used[-180:]
    hist_path.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 主流程
def validate(pack: dict) -> None:
    for key in ("date", "pillar", "main"):
        if key not in pack:
            raise ValueError(f"pack.json 缺少必填字段: {key}")
    date.fromisoformat(pack["date"])
    m = pack["main"]
    for key in ("title", "body", "tags", "cover"):
        if key not in m:
            raise ValueError(f"pack.json 的 main 缺少必填字段: {key}")
    if not isinstance(m["tags"], list) or not (6 <= len(m["tags"]) <= 10):
        print(f"  ! 提示：话题标签当前 {len(m['tags'])} 个，规范要求 6-10 个")
    if m["body"].count("Heyban") > 2:
        print("  ! 提示：正文中 Heyban 出现超过 2 次，软植入可能过硬，请复核")
    if xhs_strip_brand():
        bad = []
        for label, text in (
            ("正文", m.get("body", "")),
            ("标签", " ".join(m.get("tags", []))),
            ("置顶评论", pack.get("publish", {}).get("comment_starter", "")),
        ):
            for token in ("heyban", "zr2333", "9折"):
                if token in text.lower():
                    bad.append(f"{label}含「{token}」")
        if bad:
            print("  ! 小红书去品牌化自检未通过：" + "、".join(bad)
                  + "（2026-12-02 实测审核拒绝，必须清除）")


def self_test() -> int:
    ok = True
    for p in (CONFIG / "brand.md", CONFIG / "topics.json", CONFIG / "viral-patterns.json",
              CONFIG / "board-presets.json", CONFIG / "platform-rules.json", FOCUS_CFG,
              INDUSTRY_CFG, CONFIG / "discussion-plan.json"):
        print(("  OK  " if p.exists() else "  MISS") + f" {p.relative_to(ROOT)}")
        ok &= p.exists()
    # 功能焦点配置自检：裁切比例、圈注越界、取景是否重复
    if FOCUS_CFG.exists():
        try:
            fcfg = load_json(FOCUS_CFG)
            seen, issues = {}, []
            for fid, spec in fcfg.get("focuses", {}).items():
                for key in ("board", "detail"):
                    v = spec[key]
                    x, y, w, h = v["crop"]
                    if abs(w / h - 1.6) > 0.02:
                        issues.append(f"{fid}/{key} 裁切比例 {w/h:.3f}≠1.6")
                    sig = tuple(v["crop"])
                    if sig in seen:
                        issues.append(f"取景重复 {seen[sig]} / {fid}/{key}")
                    seen[sig] = f"{fid}/{key}"
                    for i, m in enumerate(v.get("callouts", []), 1):
                        if (m["x"] < x or m["y"] < y or m["x"] + m["w"] > x + w
                                or m["y"] + m["h"] > y + h):
                            issues.append(f"{fid}/{key} 圈{i} 越界")
                    # 换算到输出画布后，编号圆点（外沿 17px）不能被裁掉
                    canvas = fcfg.get("canvas", {"w": 1080, "h": 675})
                    for i, c in enumerate(focus_view_spec(spec, key, canvas)["callouts"], 1):
                        right_edge = c["left"] + c["w"] + (17 if c["num"] == "right" else 0)
                        if (c["top"] < 17 or c["left"] < 0 or c["top"] + c["h"] > canvas["h"]
                                or right_edge > canvas["w"]):
                            issues.append(f"{fid}/{key} 圈{i} 编号圆点会被裁切")
            # 03 详情图固定全卡视图：比例必须 1.6，且 crop 不能越出原图
            dv = fcfg.get("detail_view", {})
            if dv.get("crop"):
                dx, dy, dw, dh = dv["crop"]
                if abs(dw / dh - 1.6) > 0.02:
                    issues.append(f"detail_view 裁切比例 {dw/dh:.3f}≠1.6")
            if issues:
                ok = False
                for s in issues:
                    print("  MISS " + s)
            else:
                print(f"  OK   功能焦点 {len(fcfg['focuses'])} 个 / {len(seen)} 个取景，坐标全部合法")
        except Exception as e:
            print(f"  MISS 功能焦点配置解析失败：{e}")
            ok = False
    # 行业示例看板配置自检：真实功能边界、卡片字段密度、生活化混搭、标题不重复
    if INDUSTRY_CFG.exists():
        try:
            import industry_boards as boards
            idoc = boards.load()
            iissues = boards.validate(idoc)
            if iissues:
                ok = False
                for s in iissues[:10]:
                    print("  MISS " + s)
            else:
                n = sum(len(c["cards"]) for i in idoc["industries"].values() for c in i["lists"])
                print(f"  OK   行业示例看板 {len(idoc['industries'])} 个 / {n} 张卡，字段与生活化校验通过")
        except Exception as e:
            print(f"  MISS 行业示例看板配置解析失败：{e}")
            ok = False
    for p in (TEMPLATES / "cover.html", TEMPLATES / "zhihu-cover.html",
              TEMPLATES / "board.html", TEMPLATES / "detail.html",
              TEMPLATES / "real-overlay.html", TEMPLATES / "industry-board.html",
              TEMPLATES / "industry-detail.html"):
        print(("  OK  " if p.exists() else "  MISS") + f" {p.relative_to(ROOT)}")
        ok &= p.exists()
    try:
        from PIL import Image  # noqa
        print("  OK   Pillow 可用")
    except ImportError:
        print("  MISS Pillow 不可用"); ok = False
    try:
        print("  OK   Chrome: " + find_chrome())
    except RuntimeError as e:
        print("  MISS " + str(e)); ok = False
    real = resolve_real_sources()
    if real:
        print("  OK   真实界面截图: " + ", ".join(sorted(real)))
    else:
        print("  --   未发现 assets/real/ 截图，将使用程序化示意图")
    print("\n自检" + ("通过" if ok else "未通过"))
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Heyban 每日内容包构建器")
    ap.add_argument("--pack", help="pack.json 路径")
    ap.add_argument("--no-images", action="store_true", help="跳过配图渲染")
    ap.add_argument("--self-test", action="store_true", help="环境自检")
    ap.add_argument("--force-generated", action="store_true",
                    help="忽略 assets/real/ 里的真实截图，强制用程序化示意图")
    args = ap.parse_args()

    if args.self_test:
        return self_test()
    if not args.pack:
        ap.error("需要 --pack <pack.json> 或 --self-test")

    pack_path = Path(args.pack).resolve()
    if not pack_path.exists():
        print(f"找不到 {pack_path}", file=sys.stderr)
        return 1
    pack = load_json(pack_path)
    validate(pack)
    # 标题防重：与近 14 天历史标题比对，命中近重复时明确告警，由写稿环节回改。
    try:
        import next_day
        novelty = next_day.check_title_novelty(
            pack["main"]["title"], date.fromisoformat(pack["date"]))
        pack["title_novelty"] = novelty
        pack_path.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
        if novelty.get("ok"):
            print(f"  标题防重：通过（近 {novelty['window_days']} 天）")
        else:
            print(f"  ! 标题近重复警告：与 {len(novelty['conflicts'])} 条历史标题冲突，请回第4步改标题")
            for c in novelty["conflicts"][:3]:
                print(f"    - {c['date']} {c['title']}（重合 {c['similarity']}，词组 {', '.join(c['shared_core_phrases'])}）")
    except Exception as e:
        print(f"  ! 标题防重检查跳过：{type(e).__name__}: {e}")
    # 讨论参与计划由 next_day.py 统一算出（话题轮转 + 品牌露出日）；
    # 老内容包或手工稿缺字段时自动补齐，不要求每日撰写时手动填。
    if not pack.get("discussion_plan"):
        try:
            import next_day
            pack["discussion_plan"] = next_day.discussion_plan_for(date.fromisoformat(pack["date"]))
            pack_path.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
            print("已补齐讨论参与计划 discussion_plan")
        except Exception as e:
            print(f"  ! 讨论参与计划生成失败：{type(e).__name__}: {e}")
    day_dir = pack_path.parent
    day_dir.mkdir(parents=True, exist_ok=True)

    presets = load_json(CONFIG / "board-presets.json")
    colors = dict(presets["tag_colors"])
    pillar_id = pack.get("pillar_id", "career")
    base = presets.get(pillar_id) or presets["career"]
    preset = dict(base)
    if pack.get("board_override"):
        preset.update(pack["board_override"])

    # 行业示例看板：只换示例数据，不动当日选题与文案
    ind_info = industry_info(pack)
    if ind_info:
        iid, ind, ind_preset = ind_info
        pack["_industry"] = iid
        pack["_industry_name"] = ind["name"]
        pack["_industry_template"] = ind["template_category"]
        preset = ind_preset
        try:
            import industry_boards as boards
            colors = {**colors, **boards.load().get("tag_colors", {})}
        except Exception:
            pass
        print(f"今日示例看板：{ind['name']} [{iid}] · 模板库「{ind['template_category']}」 · "
              f"{len(ind['lists'])} 列 / {sum(len(c['cards']) for c in ind['lists'])} 张卡")

    image_names = ["01-cover.png", "02-board.png", "03-detail.png", "zhihu-cover.png"]
    focus_cfg = load_focus_cfg()
    focus = choose_focus(pack, focus_cfg) if focus_cfg else None
    if focus:
        pack["_image_focus"] = focus[0]
        pack["_image_focus_badge"] = focus[1].get("badge", focus[0])
        print(f"今日功能焦点：{focus[1].get('badge', focus[0])} "
              f"[{focus[0]}] · {focus[1].get('_why', '')}")
    real_map = {} if args.force_generated else resolve_real_sources(
        focus, ind_info[0] if ind_info else None, pack.get("date"))
    real_set = set(real_map)
    if real_set:
        print(f"检测到真实界面截图：{', '.join(sorted(real_set))}")
    strip_xhs = xhs_strip_brand()
    if not args.no_images:
        chrome = find_chrome()
        with tempfile.TemporaryDirectory(prefix="heyban_render_") as td:
            tmp = Path(td)
            print("渲染配图中…")
            for name, content, size in [
                (image_names[0], render_cover(pack, strip_brand=strip_xhs), COVER_SIZE),
                (image_names[1], render_board(pack, preset, colors), BOARD_SIZE),
                (image_names[2], render_detail(preset, colors), DETAIL_SIZE),
                (image_names[3], render_zhihu_cover(pack), ZHIHU_COVER_SIZE),
            ]:
                if name in real_map:
                    src, cfg = real_map[name]
                    fitted = tmp / (Path(name).stem + "_real_base.png")
                    dark = fit_real_image(src, fitted, size, cfg.get("crop"))
                    key = "board" if name == "02-board.png" else "detail"
                    story = derive_image_story(pack, key, cfg)
                    content = render_real_overlay(
                        fitted, cfg, dark, story,
                        strip_brand=strip_xhs and name != "zhihu-cover.png")
                shoot(content, day_dir / name, size, chrome, tmp)
                tag = "真实界面" if name in real_map else "生成"
                print(f"  ✓ {name} [{tag}]  {(day_dir / name).stat().st_size // 1024} KB")
            # 抖音平台发布用竖封面（3:4，简洁大字），fill 优先使用，避免 9:16 视频封面被裁变形
            dyn = "cover_douyin_vertical.png"
            shoot(render_douyin_cover(pack), day_dir / dyn, COVER_SIZE, chrome, tmp)
            print(f"  ✓ {dyn} [生成·抖音竖封面 3:4]  {(day_dir / dyn).stat().st_size // 1024} KB")
    else:
        print("已跳过配图渲染（--no-images）")

    (day_dir / "README.md").write_text(build_readme(pack, image_names, real_set), encoding="utf-8")
    (day_dir / "post.txt").write_text(build_post_txt(pack), encoding="utf-8")
    if pack.get("platforms"):
        (day_dir / "platforms.md").write_text(build_platforms_md(pack), encoding="utf-8")
    update_index(pack, day_dir, image_names, real_set)
    print(f"\n完成：{day_dir}")
    print(f"  主推：{pack['main']['title']}")
    if pack.get("platforms"):
        print(f"  多平台：{', '.join(sorted(pack['platforms']))} → platforms.md")
    print(f"  索引：{OUTPUT / 'data.js'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

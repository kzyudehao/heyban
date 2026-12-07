#!/usr/bin/env python3
"""数据驱动的视频渲染引擎：按 timeline.json 的时间轴逐帧绘制，字幕与配音精确对齐。

所有叙事内容（列 / 卡片 / 高亮词 / 阶段大字 / 真实截图取景）来自当日 pack.json 的
`video_story` 字段；本文件只负责通用的确定性绘制（散落卡片 -> 分列 -> 聚焦 -> 结果 -> 方法 -> CTA）
与真实页面窗体贴图。渲染逻辑经过 11-16 密集抽帧验证：窗体段落级稳定、不逐句闪动，卡片不越列框。

用法：
  python3 heyban/scripts/video_render.py --date 2026-11-17 --platform both
  python3 heyban/scripts/video_render.py --date 2026-11-17 --platform douyin
"""
import argparse
import json
import math
import os
import random
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

try:
    import imageio_ffmpeg
except ImportError as e:
    sys.exit(f"缺少依赖，请先 pip install imageio-ffmpeg：{e}")

ROOT = Path(__file__).resolve().parents[2]
FF = imageio_ffmpeg.get_ffmpeg_exe()

# ---------------- 字体与配色（通用，与当日内容无关） ----------------
FP = "/System/Library/Fonts/PingFang.ttc"
FB = "/System/Library/Fonts/STHeiti Medium.ttc"
_fc = {}


def font(sz, bold=False):
    k = (sz, bold)
    if k not in _fc:
        _fc[k] = ImageFont.truetype(FB if bold else FP, sz, index=0)
    return _fc[k]


BG = (250, 246, 237)
INK = (30, 33, 38)
MUT = (130, 125, 117)
RED = (226, 68, 44)
GOLD = (214, 150, 38)
GREEN = (40, 148, 96)
COL_PALETTE = [(140, 135, 127), (222, 133, 44), (58, 116, 170),
               (40, 148, 96), (150, 96, 176), (198, 110, 44)]

# 全局像素缩放系数：由 render() 按目标分辨率设置（设计基准 720 / 1280）。
# 让卡片高度、字号上限、描边、字幕框 padding 等绝对像素随 1080P 等比放大，
# 避免「画布变大但字和卡片不变」导致字小、卡片比例失调。
PX = 1.0


def P(v):
    return int(round(v * PX))

# 真实页面截图裁切（heyban.cn 生产环境原图 2400x1500）。可由 video_story.shots 覆盖。
DEFAULT_SHOTS = {
    "full_board": ("assets/real/board.png", [0, 0, 2400, 1500], "真实页面 · 完整看板"),
    "board": ("assets/real/board.png", [20, 350, 2260, 940], "真实页面 · 本周待办"),
    "board_mid": ("assets/real/board.png", [590, 350, 1140, 900], "真实页面 · 进行中 / 等回复"),
    "board_done": ("assets/real/board.png", [1690, 330, 590, 580], "真实页面 · 已完成这一列"),
    "detail": ("assets/real/detail.png", [320, 35, 1755, 1440], "真实页面 · 卡片详情"),
    "detail_desc": ("assets/real/detail.png", [330, 90, 1290, 810], "真实页面 · 描述与清单"),
}

# 阶段判定关键词（顺序即优先级，CTA 必须最前）。可由 video_story.rules 覆盖。
DEFAULT_RULES = [
    ("cta", ["今晚翻出", "评论区报", "评论区聊", "评论区说说", "评论区点菜", "收藏", "三连", "点菜"]),
    ("gather", ["全挪进", "摆成 3 列", "摆成3列", "摆成 4 列", "摆成4列", "后来我只改", "把这一页", "把18条", "先归集", "第一步", "全搬进来", "倒空"]),
    ("columns", ["往右挪", "只留这一列", "只盯这一列", "另外两列", "另外的列", "做完一件划掉"]),
    ("annotate", ["问一句", "这周不做", "不做会怎样", "答不上来", "补一句", "当初为什么", "下次照", "描述里", "每张卡", "每一张", "一张卡", "第二步"]),
    ("review", ["周五", "20 分钟", "20分钟", "抄一张", "已完成那一列", "只回看", "完成区", "只留 3 件", "只留3件", "第三步"]),
    ("result", ["没再翻", "真的动起来", "真动了", "第一次说清", "少问了", "没再写到凌晨", "不用重新推"]),
    ("method", ["管用的不是", "一张纸", "不用工具", "工具只是载体", "换工具", "边界", "纸笔", "纸更快", "小结：", "一张 A4"]),
    ("hook", ["先说结论", "列了", "18 条", "18条", "周日晚上", "还躺", "一件没动", "最难的"]),
    ("scatter", ["不是自律", "不是不自律", "许愿池", "越写越长", "省事", "省力的划掉", "做完了", "做完就散", "焦虑", "白忙", "流水账"]),
]
WIN_STAGES = ("gather", "columns", "annotate", "review")


# ---------------- 通用绘制 ----------------
def lerp(a, b, p):
    return a + (b - a) * p


def ease(p):
    p = max(0.0, min(1.0, p))
    return p * p * (3 - 2 * p)


def clamp01(p):
    return max(0.0, min(1.0, p))


def segs(text, highlights):
    if not highlights:
        return [(text, False)]
    pat = "(" + "|".join(re.escape(k) for k in sorted(highlights, key=len, reverse=True)) + ")"
    out = []
    for part in re.split(pat, text):
        if part:
            out.append((part, part in highlights))
    return out


def wrap(d, text, f, maxw):
    lines, cur = [], ""
    for ch in text:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        if d.textlength(cur + ch, font=f) <= maxw or not cur:
            cur += ch
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def draw_text(d, xy, text, f, fill, maxw=None, spacing=6, hl=None, center=False):
    x, y = xy
    lines = wrap(d, text, f, maxw) if maxw else [text]
    fh = f.size + spacing
    for li, line in enumerate(lines):
        if hl:
            parts = segs(line, hl)
            widths = [d.textlength(s, font=f) for s, _ in parts]
            cx = x - sum(widths) / 2 if center else x
            for (s, is_hl), w in zip(parts, widths):
                d.text((cx, y + li * fh), s, font=f, fill=RED if is_hl else fill)
                cx += w
        else:
            if center:
                d.text((x - d.textlength(line, font=f) / 2, y + li * fh), line, font=f, fill=fill)
            else:
                d.text((x, y + li * fh), line, font=f, fill=fill)
    return len(lines) * fh


# ---------------- 叙事配置 ----------------
def load_story(pack, date):
    s = pack.get("video_story") or {}
    cols = s.get("columns") or ["待办", "进行中", "等回复", "已完成"]
    cards = s.get("cards") or []
    if not cards:
        raise SystemExit("pack.json 缺少 video_story.cards，无法渲染视频")
    colors = s.get("colors") or COL_PALETTE[:len(cols)]
    colcolor = {name: tuple(colors[i % len(colors)]) for i, name in enumerate(cols)}
    shots = dict(DEFAULT_SHOTS)
    # 真实截图跟随当日 industry：团队向稿用 assets/real/<industry>/ 的小队截图，
    # 否则视频画面（个人待办）会与文案示例（团队任务）对不上。缺目录时沿用根目录默认图。
    ind = pack.get("industry") or ""
    if ind:
        ind_dir = ROOT / "heyban" / "assets" / "real" / ind
        if (ind_dir / "board.png").exists() and (ind_dir / "detail.png").exists():
            rel = f"assets/real/{ind}"
            for key in ("full_board", "board", "board_mid", "board_done"):
                old = shots[key]
                shots[key] = (f"{rel}/board.png", old[1], old[2])
            for key in ("detail", "detail_desc"):
                old = shots[key]
                shots[key] = (f"{rel}/detail.png", old[1], old[2])
    # 当日截图优先于行业固定图：线上真实建板截图（capture_real.py --date）>
    # 本机按文案渲染的截图（daily_board_shots.py）> assets/real/<industry>/。
    # 这样视频里贴出的列名/任务卡与当天正文是同一批内容。
    live_dir = ROOT / "heyban" / "output" / date / "shots"
    local_dir = ROOT / "heyban" / "output" / date / "video" / "shots"
    shot_dir = bsize = dsize = None
    if (live_dir / "board.png").exists() and (live_dir / "detail.png").exists():
        shot_dir, bsize, dsize = live_dir, (2400, 1500), (2400, 1500)
    elif (local_dir / "board.png").exists() and (local_dir / "detail.png").exists():
        shot_dir, bsize, dsize = local_dir, (1440, 980), (1200, 900)
    if shot_dir:
        rel = shot_dir.relative_to(ROOT / "heyban").as_posix()
        bcrop = [0, 0, bsize[0], bsize[1]]
        dcrop = [0, 0, dsize[0], dsize[1]]
        shots.update({
            # contain 完整显示（见 fitted_shot），裁切区给全图，保证 4 列一张不少。
            "full_board": (f"{rel}/board.png", bcrop, "今日看板 · 一眼看清先做哪件"),
            "board": (f"{rel}/board.png", bcrop, "今日看板 · 全部先倒进来"),
            "board_mid": (f"{rel}/board.png", bcrop, "今日看板 · 分到各列"),
            "board_done": (f"{rel}/board.png", bcrop, "今日看板 · 已经做成"),
            "detail": (f"{rel}/detail.png", dcrop, "今日卡片 · 第一步写成动词句"),
            "detail_desc": (f"{rel}/detail.png", dcrop, "今日卡片 · 描述与清单"),
        })
    for k, v in (s.get("shots") or {}).items():
        shots[k] = (v["path"], v["crop"], v.get("cap", k))
    # 应用场景：优先用 pack 里显式写的 scene/chat_scene；否则按当日文案自动造一个，
    # 从机制上保证 hook/scatter/annotate/review 不再回退到抽象浮动任务卡。
    scene = s.get("scene") or s.get("chat_scene")
    copy = s.get("copy", {})
    card_tuples = [(c["title"], c.get("short", c["title"]), c["column"]) for c in cards]
    if not scene:
        scene = make_scene_from_copy(copy, card_tuples, s.get("label", "打工人 · 效率"))
    return {
        "label": s.get("label", "打工人 · 效率"),
        "cols": cols,
        "cards": [(c["title"], c.get("short", c["title"]), c["column"]) for c in cards],
        "colcolor": colcolor,
        "highlights": s.get("highlights", []),
        "copy": copy,
        "chat_scene": scene,
        "rules": s.get("rules") or DEFAULT_RULES,
        "shot_rules": s.get("shot_rules") or [
            ("detail", ["一张卡", "每张卡", "描述里", "详情"]),
            ("detail_desc", ["问一句", "这周不做", "补一句", "写清"]),
            ("board_done", ["已完成", "完成区", "周五", "回看"]),
            ("board_mid", ["全挪进", "摆成", "只留", "挪走"]),
            ("board", ["看板", "混着放", "买猫粮", "取快递", "待办", "清单"]),
        ],
        "shots": shots,
    }


def stage_for(text, i, n, rules):
    for st, kws in rules:
        if any(k in text for k in kws):
            return st
    r = i / max(1, n - 1)
    return "hook" if r < .18 else "scatter" if r < .36 else "gather" if r < .5 else \
           "annotate" if r < .66 else "review" if r < .78 else "method" if r < .9 else "cta"


def smooth_stages(stages):
    """相邻两句同阶段、中间一句孤立时跟随邻居，避免结尾金句被关键词误判后闪回开头画面。
    例如「是敢把18条砍成3件」含 18条 命中 hook，但夹在两句 method 中间，应归 method。"""
    out = list(stages)
    for i in range(1, len(out) - 1):
        if out[i - 1] == out[i + 1] and out[i] != out[i - 1]:
            out[i] = out[i - 1]
    return out


def beat_at(beats, t):
    for i, b in enumerate(beats):
        if t < b["end"] or i == len(beats) - 1:
            return i, clamp01((t - b["start"]) / max(0.001, b["end"] - b["start"]))
    return len(beats) - 1, 1.0


def stage_progress(stages, idx, i, local):
    s = stages[i]
    arr = idx[s]
    a, b = arr[0], arr[-1] + 1
    return s, clamp01((i + local - a) / max(1, b - a))


# ---------------- 卡片几何 ----------------
def board_geom(platform, W, H, cols, cards):
    nc = len(cols)
    cw = int(W * (.78 / nc if nc <= 3 else .205))
    gapx = int(W * (.02 if nc <= 3 else .028))
    card_h = P(42 if platform == "douyin" else 36)
    gap = P(6 if platform == "douyin" else 5)
    hdr = P(38 if platform == "douyin" else 44)
    pad = P(10)
    nmax = max(1, max(sum(1 for c in cards if c[2] == col) for col in cols))
    ch = hdr + nmax * card_h + (nmax - 1) * gap + pad
    total = nc * (cw + gapx) - gapx
    x0 = (W - total) / 2
    top = int(H * (.245 if platform == "douyin" else .24))
    return cw, ch, gapx, top, card_h, gap, hdr, x0


def scattered_pos(W, H, cards):
    rng = random.Random(7)
    return [(rng.uniform(.10, .82) * W, rng.uniform(.20, .72) * H, rng.uniform(-.16, .16))
            for _ in cards]


def draw_card(d, x, y, w, h, title, short, colcolor, colname, scale=1.0, alpha=255, detail=None, done=False):
    c = colcolor[colname]
    w, h = int(w * scale), int(h * scale)
    x, y = int(x - w / 2), int(y - h / 2)
    d.rounded_rectangle((x + P(3), y + P(4), x + w + P(3), y + h + P(4)), radius=P(12 * scale),
                        fill=(210, 198, 180, min(90, alpha)))
    d.rounded_rectangle((x, y, x + w, y + h), radius=P(12 * scale),
                        fill=(255, 255, 255, alpha), outline=(*c, min(210, alpha)), width=max(1, P(2 * scale)))
    d.rounded_rectangle((x, y, x + w, y + max(P(5), P(6 * scale))), radius=P(3 * scale), fill=(*c, alpha))
    fs = max(9, min(int(w * .115), P(17 * scale)))
    f = font(fs, True)
    while d.textlength(short, font=f) > w - P(12 * scale) and fs > 8:
        fs -= 1
        f = font(fs, True)
    d.text((x + w / 2, y + h * .30), short, font=f, fill=(*INK, alpha), anchor="mm")
    if detail:
        d.text((x + P(8 * scale), y + h - P(30 * scale)), detail[:16],
               font=font(max(9, P(12 * scale))), fill=(*c, alpha))
    if done:
        d.ellipse((x + w - P(26 * scale), y + h - P(26 * scale), x + w - P(8 * scale), y + h - P(8 * scale)), fill=(*GREEN, alpha))
        d.line((x + w - P(22 * scale), y + h - P(17 * scale), x + w - P(19 * scale), y + h - P(14 * scale),
                x + w - P(13 * scale), y + h - P(21 * scale)), fill=(255, 255, 255, alpha), width=max(1, P(2 * scale)))


def draw_columns(d, W, top, cw, ch, x0, gapx, cols, colcolor, hdr, appear):
    xs = [x0 + k * (cw + gapx) for k in range(len(cols))]
    for k, name in enumerate(cols):
        a = int(38 + 150 * appear)
        d.rounded_rectangle((xs[k], top, xs[k] + cw, top + ch), radius=P(16),
                            fill=(255, 255, 255, int(150 * appear)),
                            outline=(*colcolor[name], int(200 * appear)), width=P(3))
        d.rounded_rectangle((xs[k], top, xs[k] + cw, top + hdr), radius=P(16), fill=(*colcolor[name], a))
        d.rounded_rectangle((xs[k], top + hdr - P(16), xs[k] + cw, top + hdr), fill=(*colcolor[name], a))
        f = font(P(20), True)
        d.text((xs[k] + cw / 2 - d.textlength(name, font=f) / 2, top + (hdr - f.size) / 2 - P(2)),
               name, font=f, fill=(255, 255, 255))
    return xs


def draw_clock(d, cx, cy, r, label, sub):
    d.ellipse((cx - r - P(8), cy - r - P(8), cx + r + P(8), cy + r + P(8)), fill=(255, 246, 228, 255), outline=(*GOLD, 255), width=P(5))
    for k in range(12):
        a = math.pi * 2 * k / 12 - math.pi / 2
        d.line((cx + math.cos(a) * (r - P(12)), cy + math.sin(a) * (r - P(12)),
                cx + math.cos(a) * (r - P(5)), cy + math.sin(a) * (r - P(5))), fill=(*MUT, 255), width=P(2))
    d.line((cx, cy, cx, cy - r * .55), fill=(*INK, 255), width=P(6))
    d.line((cx, cy, cx + r * .6, cy), fill=(*RED, 255), width=P(4))
    d.ellipse((cx - P(5), cy - P(5), cx + P(5), cy + P(5)), fill=INK)
    f = font(max(P(12), int(r * .30)), True)
    d.text((cx - d.textlength(label, font=f) / 2, cy + r * .34), label, font=f, fill=RED)
    if sub:
        d.text((cx, cy + r + P(26)), sub, font=font(max(P(15), int(r * .24)), True),
               fill=(*RED, 255), anchor="mt")


# ---------------- 真实使用场景：群聊界面（替代抽象漂浮卡片） ----------------
def draw_chat_scene(d, W, H, cs, msg_p, st_p, st, cp):
    """仿真即时通讯群聊窗口，把痛点段的抽象漂浮卡片换成真实使用场景。
    消息内容来自 video_story.chat_scene，与当日文案同源，不额外编造事实。
    msg_p 为痛点段全局进度（气泡单调递增不倒退），st_p 为阶段内进度（结论/大字淡入）。"""
    # 字号基准宽度封顶 1080：横版 1920 若按 W 缩放会偏大，导致名字贴顶栏、结果条被字幕盖住
    UW = min(W, 1080)
    ax0, ay0, ax1, ay1 = int(W * .06), int(H * .115), int(W * .94), int(H * .665)
    # 柔和阴影 + 窗体
    d.rounded_rectangle((ax0 + P(6), ay0 + P(9), ax1 + P(6), ay1 + P(9)),
                        radius=P(22), fill=(40, 34, 26, 42))
    d.rounded_rectangle((ax0, ay0, ax1, ay1), radius=P(22),
                        fill=(247, 248, 250, 255), outline=(206, 210, 216, 255), width=P(2))
    # 顶栏：群名 + 未读徽标
    barh = P(84)
    d.rounded_rectangle((ax0, ay0, ax1, ay0 + barh + P(14)), radius=P(22), fill=(235, 238, 243, 255))
    d.rectangle((ax0, ay0 + barh - P(6), ax1, ay0 + barh + P(14)), fill=(235, 238, 243, 255))
    d.line((ax0 + P(30), ay0 + barh * .62, ax0 + P(42), ay0 + barh * .48,
            ax0 + P(42), ay0 + barh * .76), fill=(90, 96, 104, 255), width=P(3))
    f_title = font(int(UW * .031), True)
    d.text(((ax0 + ax1) / 2, ay0 + barh * .60), cs.get("title", "项目小队"),
           font=f_title, fill=(*INK, 255), anchor="mm")
    badge = cs.get("badge", "")
    if badge:
        fbadge = font(int(UW * .021), True)
        tw = d.textlength(badge, font=fbadge)
        bx1, bx0 = ax1 - P(16), ax1 - P(16) - tw - P(22)
        d.rounded_rectangle((bx0, ay0 + barh * .40, bx1, ay0 + barh * .84),
                            radius=P(15), fill=(*RED, 255))
        d.text(((bx0 + bx1) / 2, ay0 + barh * .62), badge, font=fbadge,
               fill=(255, 255, 255, 255), anchor="mm")
    # 消息区：气泡按进度逐条冒出（布局按总数固定，出现时不跳动）
    msgs = cs.get("messages", [])
    my = ay0 + barh + P(22)
    slot = int((ay1 - my - P(18)) / max(1, len(msgs)))
    r = P(17)
    shown = max(0, min(len(msgs), math.ceil(clamp01(msg_p * 1.25) * len(msgs))))
    f_name = font(int(UW * .018))
    f_txt = font(int(UW * .026))
    for k, m in enumerate(msgs[:shown]):
        yy = my + k * slot
        self = bool(m.get("self"))
        name = m.get("from", "")
        col = COL_PALETTE[(sum(ord(c) for c in name) + k) % len(COL_PALETTE)]
        cx = ax1 - P(38) if self else ax0 + P(38)
        d.ellipse((cx - r, yy + P(4) - r, cx + r, yy + P(4) + r), fill=(*col, 255))
        d.text((cx, yy + P(4)), name[:1], font=font(P(19), True), fill=(255, 255, 255, 255), anchor="mm")
        ftime = m.get("t", "")
        label = (name + "  " + ftime) if ftime else name
        nx = ax1 - P(62) - d.textlength(label, font=f_name) if self else ax0 + P(62)
        d.text((nx, yy - P(2)), label, font=f_name, fill=(150, 156, 164, 255))
        maxw = int((ax1 - ax0) * .60)
        lines = wrap(d, m.get("text", ""), f_txt, maxw - P(24))
        bwid = min(maxw, max(d.textlength(ln, font=f_txt) for ln in lines) + P(26)) if lines else maxw
        bhei = len(lines) * (f_txt.size + P(6)) + P(16)
        by0 = yy + P(16)
        if self:
            bx1 = ax1 - P(62); bx0 = bx1 - bwid
            bfill, bout = (221, 245, 228, 255), (150, 205, 168, 255)
        else:
            bx0 = ax0 + P(62); bx1 = bx0 + bwid
            bfill, bout = (255, 255, 255, 255), (214, 218, 224, 255)
        d.rounded_rectangle((bx0, by0, bx1, by0 + bhei), radius=P(12), fill=bfill, outline=bout, width=P(2))
        ty = by0 + P(8)
        for ln in lines:
            d.text((bx0 + P(13), ty), ln, font=f_txt, fill=(*INK, 255))
            ty += f_txt.size + P(6)
    # 结论/结果条：hook 段把「问8遍 + 1张卡」送到画面，保留前 2 秒给结果的口径
    a = int(245 * clamp01(st_p * 2))
    if st == "hook":
        res = cp.get("clock") or {}
        label, sub = res.get("label", ""), res.get("sub", "")
        ry = ay1 + P(20)
        if label:
            f2 = font(int(UW * .030), True)
            d.text((W / 2, ry), label, font=f2, fill=(*RED, a), anchor="mt")
            if sub:
                f3 = font(int(UW * .026), True)
                d.text((W / 2, ry + f2.size + P(8)), sub, font=f3, fill=(*INK, a), anchor="mt")
    else:
        big = cp.get("scatter_big", "")
        if big:
            d.text((W / 2, H * .71), big, font=font(int(UW * .042), True),
                   fill=(*INK, int(210 * clamp01(st_p * 2))), anchor="mm")


def draw_inbox_scene(d, W, H, sc, msg_p, st_p, st, cp):
    """仿真「未读消息/收件箱」应用场景：把痛点段的浮卡换成真实的消息列表现场。
    条目内容来自 video_story.scene.items，必须与当日文案同源，不额外编造事实。
    用于个人向稿（如 47 条未读），与团队向的群聊场景互斥。"""
    UW = min(W, 1080)
    ax0, ay0, ax1, ay1 = int(W * .06), int(H * .105), int(W * .94), int(H * .70)
    d.rounded_rectangle((ax0 + P(6), ay0 + P(9), ax1 + P(6), ay1 + P(9)),
                        radius=P(22), fill=(40, 34, 26, 42))
    d.rounded_rectangle((ax0, ay0, ax1, ay1), radius=P(22),
                        fill=(249, 250, 252, 255), outline=(206, 210, 216, 255), width=P(2))
    barh = P(88)
    d.rounded_rectangle((ax0, ay0, ax1, ay0 + barh + P(12)), radius=P(22), fill=(234, 238, 244, 255))
    d.rectangle((ax0, ay0 + barh - P(6), ax1, ay0 + barh + P(12)), fill=(234, 238, 244, 255))
    f_title = font(int(UW * .030), True)
    d.text((ax0 + P(30), ay0 + barh * .52), sc.get("title", "收件箱"),
           font=f_title, fill=(*INK, 255), anchor="lm")
    badge = sc.get("badge", "")
    if badge:
        fb = font(int(UW * .023), True)
        tw = d.textlength(badge, font=fb)
        bx1, bx0 = ax1 - P(18), ax1 - P(18) - tw - P(26)
        d.rounded_rectangle((bx0, ay0 + barh * .30, bx1, ay0 + barh * .74),
                            radius=P(15), fill=(*RED, 255))
        d.text(((bx0 + bx1) / 2, ay0 + barh * .52), badge, font=fb,
               fill=(255, 255, 255, 255), anchor="mm")
    items = sc.get("items", [])[:6]
    my = ay0 + barh + P(24)
    slot = int((ay1 - my - P(20)) / max(1, len(items)))
    shown = max(0, min(len(items), math.ceil(clamp01(msg_p * 1.35) * len(items))))
    f_from = font(int(UW * .021), True)
    f_txt = font(int(UW * .024))
    for k, m in enumerate(items[:shown]):
        yy = my + k * slot
        unread = bool(m.get("unread", True))
        col = COL_PALETTE[k % len(COL_PALETTE)]
        r = P(16)
        cx = ax0 + P(38)
        d.rounded_rectangle((cx - r, yy + P(2) - r, cx + r, yy + P(2) + r),
                            radius=P(6), fill=(*col, 255))
        d.text((cx, yy + P(2)), (m.get("from", "消息") or "消息")[:1],
               font=font(P(18), True), fill=(255, 255, 255, 255), anchor="mm")
        head = m.get("from", "")
        t = m.get("t", "")
        label = f"{head}  {t}" if t else head
        d.text((ax0 + P(64), yy - P(2)), label, font=f_from,
               fill=(*INK, 255) if unread else (140, 144, 150, 255))
        if unread:
            d.ellipse((ax1 - P(34), yy + P(2) - P(7), ax1 - P(20), yy + P(2) + P(7)), fill=(*RED, 255))
        txt = m.get("text", "")
        lines = wrap(d, txt, f_txt, int((ax1 - ax0) * .84))
        ty = yy + P(22)
        for ln in lines[:2]:
            d.text((ax0 + P(64), ty), ln, font=f_txt,
                   fill=(*INK, 255) if unread else (128, 132, 138, 255))
            ty += f_txt.size + P(2)
        if k < shown - 1:
            d.line((ax0 + P(28), yy + slot - P(8), ax1 - P(28), yy + slot - P(8)),
                   fill=(226, 229, 234, 255), width=P(1))
    a = int(240 * clamp01(st_p * 2))
    if st == "hook":
        res = cp.get("clock") or {}
        label, sub = res.get("label", ""), res.get("sub", "")
        # 横版 B站字幕框顶边约 H*.775，时间锚点放在窗口下方会被字幕压住；
        # 横版改为贴在窗口内侧底部，竖版保持原位置。
        ry = ay1 - P(70) if W > 1200 else ay1 + P(18)
        if label:
            f2 = font(int(UW * .032), True)
            d.text((W / 2, ry), label, font=f2, fill=(*RED, a), anchor="mt")
            if sub:
                d.text((W / 2, ry + f2.size + P(8)), sub, font=font(int(UW * .026), True),
                       fill=(*INK, a), anchor="mt")
    else:
        big = cp.get("scatter_big", "")
        if big:
            d.text((W / 2, H * .74), big, font=font(int(UW * .040), True),
                   fill=(*INK, int(220 * clamp01(st_p * 2))), anchor="mm")


def make_scene_from_copy(copy, cards, story_label):
    """无 chat_scene / scene 配置时，用当日文案里的 clock + 卡片标题造一个收件箱现场，
    保证任何一天都不会回退到抽象浮卡。条目文字全部取自 cards.title（文案事实）。"""
    clock = copy.get("clock") or {}
    label = clock.get("label") or story_label
    badge = ""
    m = re.search(r"(\d+)\s*条", label)
    if m:
        badge = m.group(1) + "条未读"
    items = []
    for i, (title, short, cn) in enumerate(cards[:6]):
        items.append({"from": ["工作消息", "邮件", "群聊", "待办"][i % 4],
                      "t": f"{9 + i // 3:02d}:{['02', '17', '38', '46'][i % 4]}",
                      "text": title, "unread": i < 4})
    return {"type": "inbox", "title": "消息 · 未读", "badge": badge or label[:8], "items": items}


def draw_scene(d, W, H, sc, msg_p, st_p, st, cp):
    if sc.get("type") == "chat" or "messages" in sc:
        draw_chat_scene(d, W, H, sc, msg_p, st_p, st, cp)
    else:
        draw_inbox_scene(d, W, H, sc, msg_p, st_p, st, cp)


# ---------------- 真实页面窗体贴图 ----------------
_shot_cache = {}
_fitted = {}


def shot_image(key, story):
    if key not in _shot_cache:
        rel, (x, y, w, h), cap = story["shots"][key]
        path = ROOT / "heyban" / rel
        _shot_cache[key] = (Image.open(path).convert("RGB").crop((x, y, x + w, y + h)), cap)
    return _shot_cache[key]


def fitted_shot(key, bw, bh, story):
    """contain 模式完整显示截图：保证看板所有列都在画面内，不裁切。
    留白用看板深色背景填充，与截图融为一体（而非米色边框）。"""
    ck = (key, bw, bh)
    if ck not in _fitted:
        src, cap = shot_image(key, story)
        iw, ih = src.size
        sc = min(bw / iw, bh / ih)
        nw, nh = max(1, int(iw * sc)), max(1, int(ih * sc))
        rs = src.resize((nw, nh), Image.LANCZOS).convert("RGBA")
        canvas = Image.new("RGBA", (bw, bh), (31, 33, 38, 255))
        canvas.paste(rs, ((bw - nw) // 2, (bh - nh) // 2))
        _fitted[ck] = (canvas, cap)
    return _fitted[ck]


def draw_window(im, box, fa, key, cross_key, cross_p, story):
    if fa <= 6:
        return
    d = ImageDraw.Draw(im, "RGBA")
    x0, y0, x1, y1 = [int(v) for v in box]
    bw, bh = x1 - x0, y1 - y0
    # 背景遮罩只覆盖贴图框附近（带一点上下 margin），不再写死大范围，避免框变矮后遮住过多画面。
    d.rectangle((0, max(0, y0 - P(40)), im.width, min(im.height, y1 + P(40))), fill=(*BG, fa))
    bar, pad = P(34), P(10)
    fx0, fy0, fx1, fy1 = x0 - pad, y0 - bar - pad, x1 + pad, y1 + pad
    d.rounded_rectangle((fx0 + P(5), fy0 + P(7), fx1 + P(5), fy1 + P(7)), radius=P(18), fill=(60, 45, 30, min(34, fa // 5)))
    d.rounded_rectangle((fx0, fy0, fx1, fy1), radius=P(16), fill=(252, 250, 245, fa), outline=(*GOLD, min(150, fa)), width=P(2))
    d.rounded_rectangle((fx0, fy0, fx1, fy0 + bar), radius=P(16), fill=(244, 239, 229, fa))
    d.rectangle((fx0, fy0 + bar - P(16), fx1, fy0 + bar), fill=(244, 239, 229, fa))
    for k, c in enumerate([(232, 86, 80), (232, 186, 60), (96, 190, 110)]):
        cx, cy = fx0 + P(20) + k * P(20), fy0 + bar // 2
        d.ellipse((cx - P(6), cy - P(6), cx + P(6), cy + P(6)), fill=(*c, fa))
    cap = fitted_shot(key, bw, bh, story)[1]
    tw = d.textlength(cap, font=font(P(15), True))
    d.text(((fx0 + fx1 - tw) / 2, fy0 + bar // 2 - P(9)), cap, font=font(P(15), True), fill=(*MUT, fa))
    content = fitted_shot(key, bw, bh, story)[0]
    if cross_key and cross_p > 0:
        content = Image.blend(content, fitted_shot(cross_key, bw, bh, story)[0], cross_p)
    if fa < 250:
        content = content.copy()
        content.putalpha(content.getchannel("A").point(lambda a: a * fa // 255))
    im.paste(content, (x0, y0), content)


def draw_final_board(im, a, cp, story, platform, W, H, ref_d):
    """结尾贴一张完整的行业看板截图：干净边框 + 顶部图注，稳定展示不闪。"""
    if a <= 6:
        return 0
    # 按截图实际比例自适应（当日生成图 1440x980，行业真实图 2400x1500）。
    src0, _ = shot_image("full_board", story)
    ratio = src0.height / src0.width
    bw = int(W * (.76 if platform == "douyin" else .40))
    bh = int(bw * ratio)
    bx = int((W - bw) / 2)
    by = int(H * (.175 if platform == "douyin" else .105))
    d = ImageDraw.Draw(im, "RGBA")
    pad = P(12)
    # 柔和阴影 + 浅边框（比中段的假浏览器窗更克制）
    d.rounded_rectangle((bx + P(5), by + P(7), bx + bw + P(5), by + bh + P(7)),
                        radius=P(16), fill=(60, 45, 30, min(40, a // 4)))
    d.rounded_rectangle((bx - pad, by - pad, bx + bw + pad, by + bh + pad),
                        radius=P(16), fill=(253, 251, 246, a), outline=(*GOLD, min(210, a)), width=P(2))
    # 完整截图：用整图，等比缩放铺满，不做局部裁切
    src, _ = shot_image("full_board", story)
    sc = bw / src.width
    rs = src.resize((bw, int(src.height * sc)), Image.LANCZOS)
    content = rs.convert("RGBA")
    if a < 250:
        content = content.copy()
        content.putalpha(content.getchannel("A").point(lambda v: v * a // 255))
    im.paste(content, (bx, by), content)
    # 顶部图注条：去掉假浏览器三色点，只留一句说明
    bar = P(38)
    d.rounded_rectangle((bx, by, bx + bw, by + bar), radius=P(14), fill=(247, 243, 234, a))
    d.rectangle((bx, by + bar - P(14), bx + bw, by + bar), fill=(247, 243, 234, a))
    cap = (cp.get("final_board_cap") or "今日看板 · 一眼看清先做哪件")
    fcap = font(int(W * (.022 if platform == "douyin" else .018)), True)
    tw = d.textlength(cap, font=fcap)
    d.text((bx + bw / 2 - tw / 2, by + bar / 2 - fcap.size / 2 - P(2)),
           cap, font=fcap, fill=(*INK, a))
    return by + bh + pad


def shot_for_text(text, rules):
    for key, kws in rules:
        if any(k in text for k in kws):
            return key
    return None


# 阶段 -> 代表性截图。一个阶段内固定同一张图，避免逐句换图导致的视觉闪动。
STAGE_SHOT = {"gather": "board", "columns": "board_mid",
              "annotate": "detail_desc", "review": "board_done"}


def build_window_segments(beats, stages, story):
    """把连续贴图句子按「阶段」聚合成段：段内同一张图、只做段落级淡入淡出。
    阶段切换处前后两段各自淡出/淡入（中间有极短空档），不再逐句交叉淡化，消除闪动。"""
    segs, cur = [], None
    for i, b in enumerate(beats):
        st = stages[i]
        key = STAGE_SHOT.get(st) if st in WIN_STAGES else None
        if key is None:
            if cur:
                segs.append(cur)
                cur = None
            continue
        if cur is None:
            cur = {"start": b["start"], "end": b["end"], "stage": st,
                   "beats": [(b["start"], b["end"], key)]}
        elif cur["stage"] == st:
            cur["end"] = b["end"]
            cur["beats"].append((b["start"], b["end"], key))
        else:
            segs.append(cur)
            cur = {"start": b["start"], "end": b["end"], "stage": st,
                   "beats": [(b["start"], b["end"], key)]}
    if cur:
        segs.append(cur)
    # 极短段（<1.2s）多为「到11月」这类孤立过渡句被关键词误判，若单独成段会
    # 切成另一张截图一闪而过、与前后画面抢时间。并入前一段并沿用其截图 key，
    # 让过渡句停留在同一张看板上，段内不再硬切。
    MIN_SEG = 1.2
    if len(segs) > 1:
        merged = []
        for s in segs:
            if merged and (s["end"] - s["start"]) < MIN_SEG:
                prev = merged[-1]
                k = prev["beats"][-1][2]
                prev["end"] = s["end"]
                prev["beats"].extend((bs, be, k) for bs, be, _ in s["beats"])
            else:
                merged.append(s)
        segs = merged
        # 首段若本身过短（无前段可并入），改用第二段的图覆盖，避免开头一闪。
        if len(segs) > 1 and (segs[0]["end"] - segs[0]["start"]) < MIN_SEG:
            k = segs[1]["beats"][0][2]
            segs[0]["beats"] = [(bs, be, k) for bs, be, _ in segs[0]["beats"]]
    return segs


def window_state(t, segs, fade=0.55, xfade=0.0, fade_in=None, fade_out=None):
    """整段贴图区间用淡入淡出包络：只在最开头/最结尾淡变，段内保持满显。
    fade_in/fade_out 可分别指定；结尾淡出要短，避免提前清空与下一段大字之间留白。"""
    if not segs:
        return None
    g_start, g_end = segs[0]["start"], segs[-1]["end"]
    span = g_end - g_start
    a = 1.0
    fi = min(fade if fade_in is None else fade_in, span / 2)
    fo = min(fade if fade_out is None else fade_out, span / 2)
    if t < g_start + fi:
        a = clamp01((t - g_start) / fi)
    elif t > g_end - fo:
        a = clamp01((g_end - t) / fo)
    for si, seg in enumerate(segs):
        if t < seg["start"] - .001 or t > seg["end"] + .001:
            continue
        cur_key = seg["beats"][-1][2]
        for (bs, be, bk) in seg["beats"]:
            if bs - .001 <= t <= be + .001:
                cur_key = bk
                break
        return int(255 * a), cur_key, None, 0.0
    return None


# ---------------- 渲染主循环 ----------------
def render(platform, W, H, fps, out, date, story):
    global PX
    PX = W / (720 if platform == "douyin" else 1280)
    BASE = ROOT / "heyban" / "output" / date / "video"
    tl = json.loads((BASE / "timeline.json").read_text(encoding="utf-8"))[platform]
    beats = tl["beats"]
    duration = tl["duration"]
    stages = smooth_stages([stage_for(b["text"], i, len(beats), story["rules"]) for i, b in enumerate(beats)])
    idx = {}
    for i, s in enumerate(stages):
        idx.setdefault(s, []).append(i)
    win_segs = build_window_segments(beats, stages, story)
    total = int(round(duration * fps))
    # 痛点段（hook+scatter）全局时间窗：让群聊气泡按整段进度单调递增，不随阶段切换倒退
    pain_idx = [i for i, s in enumerate(stages) if s in ("hook", "scatter")]
    pain_t0 = beats[pain_idx[0]]["start"] if pain_idx else 0.0
    pain_t1 = beats[pain_idx[-1]]["end"] if pain_idx else pain_t0 + 1.0
    pain_span = max(0.001, pain_t1 - pain_t0)

    voice = BASE / tl["voice"]
    full_audio = BASE / f"_{platform}_full.m4a"
    subprocess.run([FF, "-y", "-v", "error", "-i", str(voice), "-af", "apad=pad_dur=3",
                    "-t", f"{duration:.3f}", "-c:a", "aac", "-b:a", "128k", str(full_audio)], check=True)
    cmd = [FF, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
           "-r", str(fps), "-i", "pipe:0", "-i", str(full_audio), "-c:v", "libx264",
           "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-b:a", "128k", "-shortest", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    cols, cards, cc = story["cols"], story["cards"], story["colcolor"]
    hl = story["highlights"]
    cp = story["copy"]
    cw, ch, gapx, top, card_h, gap, hdr, x0 = board_geom(platform, W, H, cols, cards)
    pts = scattered_pos(W, H, cards)
    sub_y = int(H * (.775 if platform == "douyin" else .78))
    sub_maxw = int(W * .86)
    title_y = int(H * .045)
    done_col = cp.get("done_column", cols[-1])

    for fi in range(total):
        t = fi / fps
        i, local = beat_at(beats, t)
        st, p = stage_progress(stages, idx, i, local)
        q = ease(p)
        bt = beats[i]["text"]
        is_chapter = bt.startswith("【")

        im = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(im, "RGBA")
        for gx in range(0, W, P(46)):
            for gy in range(0, H, P(46)):
                d.ellipse((gx, gy, gx + P(2), gy + P(2)), fill=(*GOLD, 18))

        f0 = font(int(W * .024), True)
        label = bt.strip("【】") if is_chapter else story["label"]
        d.text((int(W * .05), title_y), label[:24], font=f0, fill=MUT)
        bar_y = title_y + f0.size + P(12)
        d.rounded_rectangle((int(W * .05), bar_y, int(W * .95), bar_y + P(5)), radius=P(3), fill=(*GOLD, 45))
        d.rounded_rectangle((int(W * .05), bar_y, int(W * .05) + int(W * .9 * (t / duration)), bar_y + P(5)),
                            radius=P(3), fill=(*RED, 230))
        # 干净底图：点阵/标题/进度条始终保留；手绘卡片可被整体淡化，保证与截图互斥
        base_im = im.copy()

        if st in ("hook", "scatter"):
            # 2026-11-24 起统一用「真实应用场景」画面（未读消息列表 / 群聊界面），
            # 不再画漂浮任务卡。场景由 pack 提供或从当日文案自动生成，内容同源。
            cs = story.get("chat_scene")
            msg_p = clamp01((t - pain_t0) / pain_span)
            draw_scene(d, W, H, cs, msg_p, p, st, cp)

        elif st in ("gather", "columns"):
            # 痛点段→看板 交叉溶解：截图淡入的同 1 秒里，把应用场景淡出叠上来，消除中间空白。
            # 中段交给真实截图窗口：不画手绘浮卡/列，避免截图淡入淡出时浮卡闪现。
            cs = story.get("chat_scene")
            if t < pain_t1 + 1.0:
                xfade = clamp01((pain_t1 + 1.0 - t) / 1.0)  # 1→0
                if xfade > 0.02:
                    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                    ld = ImageDraw.Draw(layer, "RGBA")
                    draw_scene(ld, W, H, cs, 1.0, 1.0, "scatter", cp)
                    layer.putalpha(layer.getchannel("A").point(lambda a: int(a * xfade)))
                    im = Image.alpha_composite(im.convert("RGBA"), layer).convert("RGB")
                    d = ImageDraw.Draw(im, "RGBA")

        elif st in ("annotate", "review"):
            # 看板→结果 交叉溶解：最后一段截图淡出前 0.5s 预叠结果大字，画面不留空白。
            # 细节与复盘一律靠当天真实截图窗口表达，不叠手绘任务卡。
            seg_end = win_segs[-1]["end"] if win_segs else 0
            if st == "review" and t > seg_end - 0.5:
                pre = clamp01((t - (seg_end - 0.5)) / 0.5)
                big = cp.get("result_big", "做 完 了")
                d.text((W / 2, H * .40), big, font=font(int(W * .085), True),
                       fill=(*RED, int(200 * pre)), anchor="mm")

        elif st == "result":
            big = cp.get("result_big", "做 完 了")
            d.text((W / 2, H * .40), big, font=font(int(W * .085), True),
                   fill=(*RED, int(255 * ease(clamp01(p * 3)))), anchor="mm")
            a = int(255 * ease(clamp01(p * 3)))
            d.ellipse((W * .5 - W * .09, H * .40 + W * .09, W * .5 + W * .09, H * .40 + W * .27),
                      outline=(*GREEN, max(a, 210)), width=P(9))
            d.line((W * .5 - W * .05, H * .40 + W * .18, W * .5 - W * .01, H * .40 + W * .22,
                    W * .5 + W * .06, H * .40 + W * .13), fill=(*GREEN, max(a, 210)), width=P(11))

        elif st == "method":
            a = int(240 * ease(clamp01(p * 1.6)))
            big = cp.get("method_big", "一张纸，也能做")
            d.text((W / 2, H * .35), big, font=font(int(W * .034), True), fill=(*INK, a), anchor="mm")
            nc = len(cols)
            pw, ph = W * .60, H * .20
            px, py = W * .5 - pw / 2, H * .43
            d.rounded_rectangle((px, py, px + pw, py + ph), radius=P(12),
                                 fill=(255, 255, 255, a), outline=(*GOLD, a), width=P(4))
            for k in range(1, nc):
                x = px + pw * k / nc
                d.line((x, py + P(8), x, py + ph - P(8)), fill=(*GOLD, a), width=P(3))
            f8 = font(int(W * .019), True)
            for k, name in enumerate(cols):
                d.text((px + pw * (k + .5) / nc, py + P(12)), name, font=f8, fill=(*cc[name], a), anchor="mt")
            line = cp.get("method_line", "管用的不是软件")
            if line:
                d.text((W / 2, H * .65), line, font=font(int(W * .026), True), fill=(*RED, a), anchor="mm")

        elif st == "cta":
            a = int(250 * ease(clamp01(p * 2.5)))
            bottom = draw_final_board(im, a, cp, story, platform, W, H, d)
            lh = int(W * (.045 if platform == "douyin" else .030))  # CTA 文案行距
            f10 = font(int(W * (.032 if platform == "douyin" else .024)), True)
            for k, ln in enumerate(cp.get("cta_lines", [])[:2]):
                d.text((W / 2, bottom + P(12) + k * lh), ln, font=f10,
                       fill=(*(RED if k else INK), a), anchor="mt")
            tail = cp.get("cta_tail", "")
            if tail:
                d.text((W / 2, bottom + P(12) + 2 * lh + P(2)), tail,
                       font=font(int(W * (.020 if platform == "douyin" else .016))), fill=(*MUT, a), anchor="mt")
            if platform == "douyin" and cp.get("cta_button"):
                by = bottom + P(12) + 2 * lh + int(W * .045)
                fb = font(int(W * .026), True)
                btw = d.textlength(cp["cta_button"], font=fb)
                bw2 = max(P(80), int(btw / 2) + P(24))  # 按钮宽度随文字自适应，防止长文案溢出
                d.rounded_rectangle((W * .5 - bw2, by, W * .5 + bw2, by + P(48)), radius=P(24), fill=(*RED, a))
                d.text((W / 2, by + P(11)), cp["cta_button"], font=fb,
                       fill=(255, 255, 255, a), anchor="mt")

        # 截图切换：开头淡入 1.0s（与群聊交叉溶解同步），结尾淡出 0.15s（几乎硬切到结果大字，不留空白空档）。
        ws = window_state(t, win_segs, fade_in=1.0, fade_out=0.15)
        raw_fa = ws[0] if ws else 0
        # 2026-11-24 起不再有手绘浮卡：场景层（收件箱/群聊）与截图窗口通过
        # 各阶段自己的交叉溶解衔接，删掉旧的「卡-窗互斥」抹除，避免中段留白。
        wa = int(255 * clamp01((raw_fa - 60) / 40))
        if ws:
            wkey, ckey, cp_ = ws[1], ws[2], ws[3]
            if platform == "douyin":
                # 看板是横版（约 1.47:1），贴图框也用横向宽条，contain 后 4 列完整且清晰，
                # 不再用竖版框导致整图被缩得很小、上下大片留白。
                bx0, bx1 = int(W * .05), int(W * .95)
                bwid = bx1 - bx0
                bhi = int(bwid / 1.47)
                cy = int(H * .43)
                sbox = (bx0, cy - bhi // 2, bx1, cy + bhi // 2)
            else:
                sbox = (int(W * .045), int(H * .205), int(W * .66), int(H * .755))
            draw_window(im, sbox, wa, wkey, ckey, cp_, story)

        if not is_chapter:
            sfs = int(W * (.040 if platform == "douyin" else .030))
            sf = font(sfs, True)
            lines = wrap(d, bt, sf, sub_maxw)
            box_h = len(lines) * (sfs + P(10)) + P(26)
            # 长句折行多时字幕框会超出画面底部被截断（如 B 站 100+ 字长句折 4 行）。
            # 把框整体上移，使底部始终留 P(14) 安全边距；顶部不小于 H*.30，
            # 避免极端长句顶到标题区。正常短句仍落在 sub_y 原位置、画面不变。
            sy0 = min(sub_y - P(6), H - box_h - P(14))
            sy0 = max(int(H * .30), sy0)
            d.rounded_rectangle((W * .07, sy0, W * .93, sy0 + box_h), radius=P(16), fill=(28, 30, 34, 205))
            yy = sy0 + P(13)
            for ln in lines:
                parts = segs(ln, hl)
                widths = [d.textlength(s, font=sf) for s, _ in parts]
                cx = W / 2 - sum(widths) / 2
                for (s, is_hl), ww in zip(parts, widths):
                    d.text((cx, yy), s, font=sf, fill=(255, 208, 90) if is_hl else (255, 255, 255))
                    cx += ww
                yy += sfs + P(10)
        else:
            fch = font(int(W * (.046 if platform == "douyin" else .036)), True)
            d.rounded_rectangle((W * .07, sub_y, W * .93, sub_y + P(74)), radius=P(14), fill=(*RED, 235))
            d.text((W / 2, sub_y + P(18)), bt.strip("【】"), font=fch, fill=(255, 255, 255), anchor="mt")

        proc.stdin.write(im.tobytes())
        if fi % 240 == 0:
            print(f"\r  {platform} {fi}/{total} ({fi / fps:.0f}s)", end="", flush=True)

    proc.stdin.close()
    err = proc.stderr.read().decode("utf-8", "ignore")
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg 失败: " + err[-800:])
    print(f"\r  ✓ {out.name}  {total / fps:.1f}s  {W}x{H}@{fps}fps")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--platform", choices=["both", "douyin", "bilibili"], default="both")
    a = ap.parse_args()
    pack = json.loads((ROOT / "heyban" / "output" / a.date / "pack.json").read_text(encoding="utf-8"))
    story = load_story(pack, a.date)
    BASE = ROOT / "heyban" / "output" / a.date / "video"
    BASE.mkdir(parents=True, exist_ok=True)
    if a.platform in ("both", "douyin"):
        render("douyin", 1080, 1920, 24, BASE / "douyin.mp4", a.date, story)
    if a.platform in ("both", "bilibili"):
        render("bilibili", 1920, 1080, 20, BASE / "bilibili.mp4", a.date, story)


if __name__ == "__main__":
    main()

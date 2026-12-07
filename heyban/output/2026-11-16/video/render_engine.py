#!/usr/bin/env python3
"""确定性视频渲染引擎：散落卡片 -> 四列轨道 -> 补一句依据 -> 完成清单。
字幕与 timeline.json 的 TTS 时间轴精确对齐；PIL 逐帧绘制，ffmpeg 流式编码。"""
import json, math, os, random, re, subprocess, sys
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg

BASE = "/Users/joey/WorkBuddy/Heyban推广/heyban/output/2026-11-16/video"
PROJ = "/Users/joey/WorkBuddy/Heyban推广"
FF = imageio_ffmpeg.get_ffmpeg_exe()

# ---- 真实页面截图（heyban.cn 生产环境），裁切坐标与今日配图 lists 焦点一致 ----
# (图片, crop=(x,y,w,h), 说明文字)
REAL_SHOTS = {
    "board": (os.path.join(PROJ, "heyban/assets/real/board.png"), (20, 350, 2260, 940),
              "真实页面 · 本周待办四列"),
    "board_mid": (os.path.join(PROJ, "heyban/assets/real/board.png"), (590, 350, 1140, 900),
                  "真实页面 · 正在做 / 等回复"),
    "board_done": (os.path.join(PROJ, "heyban/assets/real/board.png"), (1690, 330, 590, 580),
                   "真实页面 · 已完成这一列"),
    "detail": (os.path.join(PROJ, "heyban/assets/real/detail.png"), (320, 35, 1755, 1440),
               "真实页面 · 卡片详情"),
    "detail_desc": (os.path.join(PROJ, "heyban/assets/real/detail.png"), (330, 90, 1290, 810),
                    "真实页面 · 描述与清单"),
}
_shot_cache = {}
def shot_image(key):
    if key not in _shot_cache:
        path, (x, y, w, h), cap = REAL_SHOTS[key]
        _shot_cache[key] = (Image.open(path).convert("RGB").crop((x, y, x + w, y + h)), cap)
    return _shot_cache[key]
FP = "/System/Library/Fonts/PingFang.ttc"
FB = "/System/Library/Fonts/STHeiti Medium.ttc"
_fc = {}
def font(sz, bold=False):
    k = (sz, bold)
    if k not in _fc:
        _fc[k] = ImageFont.truetype(FB if bold else FP, sz, index=0)
    return _fc[k]

# 暖色系（浅色主题）
BG      = (250, 246, 237)
BG2     = (243, 236, 223)
INK     = (30, 33, 38)
MUT     = (130, 125, 117)
RED     = (226, 68, 44)
GOLD    = (214, 150, 38)
SHORT = {
    "改PPT第3版": "改PPT v3", "交季度复盘": "季度复盘", "回老李那个需求": "回老李需求",
    "报销打车费": "报销打车", "买猫粮": "买猫粮", "给妈打电话": "给妈电话",
    "看《认知觉醒》第4章": "看书 第4章", "交接文档": "交接文档",
}
COL = {
    "待办":   (140, 135, 127),
    "进行中": (222, 133, 44),
    "等回复": (58, 116, 170),
    "已完成": (40, 148, 96),
}
COLS = ["待办", "进行中", "等回复", "已完成"]
CARDS = [
    ("改PPT第3版", "进行中"), ("交季度复盘", "已完成"), ("回老李那个需求", "等回复"),
    ("报销打车费", "已完成"), ("买猫粮", "已完成"), ("给妈打电话", "已完成"),
    ("看《认知觉醒》第4章", "待办"), ("交接文档", "进行中"),
]
HL = ["凌晨", "3 年", "4 列", "依据", "清单", "20 分钟", "不用工具", "收藏", "离职"]

# ---------- 通用绘制 ----------
def lerp(a, b, p): return a + (b - a) * p
def ease(p):
    p = max(0.0, min(1.0, p))
    return p * p * (3 - 2 * p)
def clamp01(p): return max(0.0, min(1.0, p))

def rr(d, box, r, fill=None, outline=None, width=1):
    d.rounded_rectangle(box, radius=r, fill=fill, outline=outline, width=width)

def shadow(d, box, r, alpha=26, off=5):
    x0, y0, x1, y1 = box
    layer = Image.new("RGBA", (int(x1 + off + 10), int(y1 + off + 10)), (0, 0, 0, 0))
    dl = ImageDraw.Draw(layer)
    dl.rounded_rectangle((x0 + off, y0 + off, x1 + off, y1 + off), radius=r,
                         fill=(60, 45, 30, alpha))
    return layer

def segs(text):
    """把文本切成 (片段, 是否高亮) 列表"""
    if not HL:
        return [(text, False)]
    pat = "(" + "|".join(re.escape(k) for k in HL) + ")"
    out = []
    for part in re.split(pat, text):
        if part:
            out.append((part, part in HL))
    return out

def wrap(d, text, f, maxw):
    lines, cur = [], ""
    for ch in text:
        if ch == "\n":
            lines.append(cur); cur = ""; continue
        t = cur + ch
        if d.textlength(t, font=f) <= maxw or not cur:
            cur = t
        else:
            lines.append(cur); cur = ch
    if cur: lines.append(cur)
    return lines

def draw_text(d, xy, text, f, fill, maxw=None, spacing=6, hl=False, center=False):
    x, y = xy
    if maxw:
        lines = wrap(d, text, f, maxw)
    else:
        lines = [text]
    fh = f.size + spacing
    for li, line in enumerate(lines):
        if hl:
            parts = segs(line)
            widths = [d.textlength(s, font=f) for s, _ in parts]
            total = sum(widths)
            cx = x - total / 2 if center else x
            for (s, is_hl), w in zip(parts, widths):
                d.text((cx, y + li * fh), s, font=f, fill=RED if is_hl else fill)
                cx += w
        else:
            if center:
                w = d.textlength(line, font=f)
                d.text((x - w / 2, y + li * fh), line, font=f, fill=fill)
            else:
                d.text((x, y + li * fh), line, font=f, fill=fill)
    return len(lines) * fh

# ---------- 阶段映射 ----------
RULES = [
    # CTA 关键词优先：结尾句也可能复述"当初为什么"，先判 CTA 避免退回补依据画面
    ("cta",      ["今晚翻出", "评论区报", "评论区聊", "评论区点菜", "收藏", "三连"]),
    ("gather",   ["全挪进", "摆成 4 列", "摆成4列", "后来我只改", "把这一周的事", "先归集", "第一步", "全搬进来"]),
    ("columns",  ["往右挪", "一列", "做完就往右"]),
    ("annotate", ["补一句话", "当初为什么", "下次照", "买猫粮", "改PPT", "描述里", "卡在谁", "第二步", "依据写在哪", "一张卡"]),
    ("review",   ["周五", "20 分钟", "20分钟", "抄一张", "已完成那一列", "完成区", "第三步"]),
    ("result",   ["没再写到凌晨", "少问了几轮", "第一次说清", "不用重新推"]),
    ("method",   ["管用的不是", "一张纸折", "不用工具", "工具只是载体", "换工具", "边界", "纸笔", "纸更快", "小结："]),
    ("hook",     ["凌晨", "说不清", "干了 3 年", "从头讲", "先说结论", "交接文档写到"]),
    ("scatter",  ["不是活没干", "做完就散", "不是自律", "记性差", "只留下", "散在", "留下一句", "蒸发", "保存成本", "流水账"]),
]
def stage_for(text, i, n):
    for st, kws in RULES:
        if any(k in text for k in kws):
            return st
    # 兜底：按位置粗分
    r = i / max(1, n - 1)
    return "hook" if r < .18 else "scatter" if r < .36 else "gather" if r < .5 else \
           "annotate" if r < .66 else "review" if r < .78 else "method" if r < .9 else "cta"

def build_stages(beats):
    n = len(beats)
    stages = [stage_for(b["text"], i, n) for i, b in enumerate(beats)]
    idx = {}
    for i, s in enumerate(stages):
        idx.setdefault(s, []).append(i)
    return stages, idx

def beat_at(beats, t):
    for i, b in enumerate(beats):
        if t < b["end"] or i == len(beats) - 1:
            span = max(0.001, b["end"] - b["start"])
            return i, clamp01((t - b["start"]) / span)
    return len(beats) - 1, 1.0

def stage_p(idx, i, local):
    arr = idx.get(i if False else None)  # placeholder
    return 0.0

def stage_progress(stages, idx, i, local):
    s = stages[i]
    arr = idx[s]
    a, b = arr[0], arr[-1] + 1
    return s, clamp01((i + local - a) / max(1, b - a))

# ---------- 卡片宇宙 ----------
def scattered_pos(W, H):
    rng = random.Random(7)
    pts = []
    for _ in CARDS:
        pts.append((rng.uniform(0.10, 0.82) * W, rng.uniform(0.20, 0.72) * H,
                    rng.uniform(-0.16, 0.16)))
    return pts

def col_positions(W, H, cw, ch, top, gapx):
    total = 4 * (cw + gapx) - gapx
    x0 = (W - total) / 2
    return [x0 + k * (cw + gapx) for k in range(4)], top

def draw_card(d, x, y, w, h, title, colname, scale=1.0, alpha=255, detail=None, done=False):
    c = COL[colname]
    w, h = int(w * scale), int(h * scale)
    x, y = int(x - w / 2), int(y - h / 2)
    d.rounded_rectangle((x + 3, y + 4, x + w + 3, y + h + 4), radius=12 * scale,
                        fill=(210, 198, 180, min(90, alpha)))
    d.rounded_rectangle((x, y, x + w, y + h), radius=12 * scale,
                        fill=(255, 255, 255, alpha), outline=(*c, min(210, alpha)), width=max(1, int(2 * scale)))
    d.rounded_rectangle((x, y, x + w, y + max(5, 6 * scale)), radius=3 * scale, fill=(*c, alpha))
    title = SHORT.get(title, title)
    fs = max(9, min(int(w * .115), int(17 * scale)))
    f = font(fs, True)
    maxw = w - 12 * scale
    # 逐字压缩到一行放得下
    while d.textlength(title, font=f) > maxw and fs > 8:
        fs -= 1; f = font(fs, True)
    d.text((x + w / 2, y + h * .30), title, font=f, fill=(*INK, alpha), anchor="mm")
    if detail:
        f2 = font(max(9, int(12 * scale)))
        dy = y + h - (30 if not done else 34) * scale
        d.text((x + 8 * scale, dy), detail[:16], font=f2, fill=(*c, alpha))
    if done:
        d.ellipse((x + w - 26 * scale, y + h - 26 * scale, x + w - 8 * scale, y + h - 8 * scale),
                  fill=(*COL["已完成"], alpha))
        d.line((x + w - 22 * scale, y + h - 17 * scale, x + w - 19 * scale, y + h - 14 * scale,
                x + w - 13 * scale, y + h - 21 * scale), fill=(255, 255, 255, alpha), width=max(1, int(2 * scale)))

def draw_clock(d, cx, cy, r, hour, minute, label="01:00"):
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 255, 255, 255), outline=(*GOLD, 255), width=5)
    for k in range(12):
        a = math.pi * 2 * k / 12 - math.pi / 2
        d.line((cx + math.cos(a) * (r - 12), cy + math.sin(a) * (r - 12),
                cx + math.cos(a) * (r - 5), cy + math.sin(a) * (r - 5)), fill=(*MUT, 255), width=2)
    ah = math.pi * 2 * (hour % 12) / 12 - math.pi / 2
    am = math.pi * 2 * minute / 60 - math.pi / 2
    d.line((cx, cy, cx + math.cos(ah) * r * .5, cy + math.sin(ah) * r * .5), fill=(*INK, 255), width=6)
    d.line((cx, cy, cx + math.cos(am) * r * .74, cy + math.sin(am) * r * .74), fill=(*RED, 255), width=4)
    d.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=INK)
    f = font(max(12, int(r * .34)), True)
    d.text((cx - d.textlength(label, font=f) / 2, cy + r * .40), label, font=f, fill=RED)

def board_geom(platform, W, H):
    """按「最多卡片数 × 固定卡高」反推列高，保证每列的卡片都落在列框内。"""
    cw = int(W * (.205 if platform == "douyin" else .208))
    gapx = int(W * (.028 if platform == "douyin" else .03))
    card_h = 42 if platform == "douyin" else 36
    gap = 6 if platform == "douyin" else 5
    hdr = 38 if platform == "douyin" else 44
    pad = 10
    nmax = max(sum(1 for _, cn in CARDS if cn == c) for c in COLS)  # 已完成列 4 张
    ch = hdr + nmax * card_h + (nmax - 1) * gap + pad
    top = int(H * (.245 if platform == "douyin" else .24))
    return cw, ch, gapx, top, card_h, gap, hdr


def draw_columns(d, W, H, cw, ch, top, gapx, appear, hdr=44):
    xs, _ = col_positions(W, H, cw, ch, top, gapx)
    for k, name in enumerate(COLS):
        c = COL[name]
        x = xs[k]
        a = int(38 + 150 * appear)
        d.rounded_rectangle((x, top, x + cw, top + ch), radius=16,
                            fill=(255, 255, 255, int(150 * appear)),
                            outline=(*c, int(200 * appear)), width=3)
        d.rounded_rectangle((x, top, x + cw, top + hdr), radius=16, fill=(*c, a))
        d.rounded_rectangle((x, top + hdr - 16, x + cw, top + hdr), fill=(*c, a))
        f = font(20, True)
        d.text((x + cw / 2 - d.textlength(name, font=f) / 2, top + (hdr - f.size) / 2 - 2),
               name, font=f, fill=(255, 255, 255))
    return xs, top

# ---------- 真实页面「窗体贴图」绘制 ----------
# 设计：连续展示真实截图的 beats 合并为一个段落。段落内窗口框架恒定，
# 只在整段开头淡入、结尾淡出；段内切换截图用短交叉淡化，绝不逐 beat 闪烁。
WIN_STAGES = ("gather", "columns", "annotate", "review")

def build_window_segments(beats, stages):
    segs, cur = [], None
    for i, b in enumerate(beats):
        show = stages[i] in WIN_STAGES
        key = shot_for_text(b["text"]) if show else None
        if key is None:
            if cur:
                segs.append(cur); cur = None
            continue
        if cur is None:
            cur = {"start": b["start"], "end": b["end"], "beats": [(b["start"], b["end"], key)]}
        else:
            cur["end"] = b["end"]
            cur["beats"].append((b["start"], b["end"], key))
    if cur:
        segs.append(cur)
    return segs

def window_state(t, segs, fade=0.45, xfade=0.28):
    """返回 (frame_alpha 0-255, 当前 key, 交叉下一个 key 或 None, 交叉进度 0-1)；无窗体返回 None。"""
    for seg in segs:
        if t < seg["start"] - 0.001 or t > seg["end"] + 0.001:
            continue
        span = seg["end"] - seg["start"]
        a = 1.0
        fl = min(fade, span / 2)
        if t < seg["start"] + fl:
            a = clamp01((t - seg["start"]) / fl)
        elif t > seg["end"] - fl:
            a = clamp01((seg["end"] - t) / fl)
        cur_key, cur_idx = None, None
        for j, (s, e, k) in enumerate(seg["beats"]):
            if s - 0.001 <= t <= e + 0.001:
                cur_key, cur_idx = k, j
                break
        if cur_key is None:
            cur_key, cur_idx = seg["beats"][-1][2], len(seg["beats"]) - 1
        cross_key, cross_p = None, 0.0
        if cur_idx + 1 < len(seg["beats"]):
            nk = seg["beats"][cur_idx + 1][2]
            switch = seg["beats"][cur_idx + 1][0]
            if nk != cur_key and t > switch - xfade:
                cross_key = nk
                cross_p = clamp01((t - (switch - xfade)) / xfade)
        return (int(255 * a), cur_key, cross_key, cross_p)
    return None

_fitted = {}
def fitted_shot(key, bw, bh):
    """按内容框尺寸缓存缩放结果，避免逐帧 resize。"""
    ck = (key, bw, bh)
    if ck not in _fitted:
        src, cap = shot_image(key)
        iw, ih = src.size
        sc = max(bw / iw, bh / ih)
        rs = src.resize((int(iw * sc), int(ih * sc)), Image.LANCZOS)
        l = (rs.width - bw) // 2; tp = (rs.height - bh) // 2
        _fitted[ck] = (rs.crop((l, tp, l + bw, tp + bh)).convert("RGBA"), cap)
    return _fitted[ck]

def draw_window(im, box, fa, key, cross_key, cross_p):
    """把真实页面作为稳定的应用窗体贴图放到 box：macOS 风标题栏 + 圆角边框 + 投影。"""
    if fa <= 6:
        return
    d = ImageDraw.Draw(im, "RGBA")
    x0, y0, x1, y1 = [int(v) for v in box]
    bw, bh = x1 - x0, y1 - y0
    # 段落内恒定：淡入淡出只由 fa（段落包络）控制，与具体 beat 无关
    d.rectangle((0, int(im.height * .13), im.width, int(im.height * .77)), fill=(*BG, fa))
    bar, pad = 34, 10
    fx0, fy0, fx1, fy1 = x0 - pad, y0 - bar - pad, x1 + pad, y1 + pad
    d.rounded_rectangle((fx0 + 6, fy0 + 9, fx1 + 6, fy1 + 9), radius=18,
                        fill=(60, 45, 30, min(66, fa // 3)))
    d.rounded_rectangle((fx0, fy0, fx1, fy1), radius=16, fill=(252, 250, 245, fa),
                        outline=(*GOLD, fa), width=2)
    # 标题栏
    d.rounded_rectangle((fx0, fy0, fx1, fy0 + bar), radius=16, fill=(244, 239, 229, fa))
    d.rectangle((fx0, fy0 + bar - 16, fx1, fy0 + bar), fill=(244, 239, 229, fa))
    for k, c in enumerate([(232, 86, 80), (232, 186, 60), (96, 190, 110)]):
        cx, cy = fx0 + 20 + k * 20, fy0 + bar // 2
        d.ellipse((cx - 6, cy - 6, cx + 6, cy + 6), fill=(*c, fa))
    cap = fitted_shot(key, bw, bh)[1]
    tw = d.textlength(cap, font=font(15, True))
    d.text(((fx0 + fx1 - tw) / 2, fy0 + bar // 2 - 9), cap, font=font(15, True), fill=(*MUT, fa))
    # 内容区：段内切换用交叉淡化，窗口框架不动
    cur = fitted_shot(key, bw, bh)[0]
    if cross_key and cross_p > 0:
        content = Image.blend(cur, fitted_shot(cross_key, bw, bh)[0], cross_p)
    else:
        content = cur
    if fa < 250:
        content = content.copy()
        content.putalpha(content.getchannel("A").point(lambda a: a * fa // 255))
    im.paste(content, (x0, y0), content)

# 哪些 beat 展示真实截图：按文本关键词 -> 截图 key
SHOT_RULES = [
    ("detail", ["每张卡补一句话", "当初为什么这么定", "下次照哪 3 步", "下次照哪3步", "描述里补", "依据写在哪"]),
    ("detail_desc", ["补一句依据", "判断依据", "留一句", "补一句当初", "怎么把判断依据"]),
    ("board_done", ["周五只回看", "只回看做完", "已完成那一列", "只回看已完成", "抄一张", "20 分钟"]),
    ("board_mid", ["全挪进", "摆成 4 列", "摆成4列", "先归集", "往右挪", "这一周的事", "本周待办"]),
    ("board", ["一个看板", "四列", "混着放", "买猫粮", "改PPT", "回老李"]),
]
def shot_for_text(text):
    for key, kws in SHOT_RULES:
        if any(k in text for k in kws):
            return key
    return None

# ---------- 主渲染 ----------
def render(platform, W, H, fps, out):
    tl = json.load(open(os.path.join(BASE, "timeline.json"), encoding="utf-8"))[platform]
    beats = tl["beats"]
    duration = tl["duration"]
    stages, idx = build_stages(beats)
    win_segs = build_window_segments(beats, stages)
    total = int(round(duration * fps))

    voice = os.path.join(BASE, tl["voice"])
    full_audio = os.path.join(BASE, f"_{platform}_full.m4a")
    subprocess.run([FF, "-y", "-v", "error", "-i", voice, "-af",
                    f"apad=pad_dur=3", "-t", f"{duration:.3f}", "-c:a", "aac", "-b:a", "128k", full_audio],
                   check=True)

    cmd = [FF, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{W}x{H}", "-r", str(fps), "-i", "pipe:0", "-i", full_audio,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "128k", "-shortest", out]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    cw, ch, gapx, top, card_h, gap, hdr = board_geom(platform, W, H)
    pts = scattered_pos(W, H)
    sub_y = int(H * (.775 if platform == "douyin" else .78))
    sub_maxw = int(W * .86)
    title_y = int(H * .045)

    for fi in range(total):
        t = fi / fps
        i, local = beat_at(beats, t)
        st, p = stage_progress(stages, idx, i, local)
        q = ease(p)
        beat_text = beats[i]["text"]
        is_chapter = beat_text.startswith("【")

        im = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(im, "RGBA")
        # 背景纹理：细网点
        step = 46
        for gx in range(0, W, step):
            for gy in range(0, H, step):
                d.ellipse((gx, gy, gx + 2, gy + 2), fill=(*GOLD, 18))

        # 顶部章节/进度
        f0 = font(int(W * .024), True)
        label = beat_text.strip("【】") if is_chapter else platform.upper() + " · 职场生存"
        d.text((int(W * .05), title_y), label[:24], font=f0, fill=MUT)
        bar_y = title_y + f0.size + 12
        d.rounded_rectangle((int(W * .05), bar_y, int(W * .95), bar_y + 5), radius=3, fill=(*GOLD, 45))
        d.rounded_rectangle((int(W * .05), bar_y, int(W * .05) + int(W * .9 * (t / duration)), bar_y + 5),
                            radius=3, fill=(*RED, 230))

        # 视觉阶段
        if st in ("hook", "scatter"):
            appear = clamp01(p * 2.2)
            for n, ((title, cn), (sx, sy, rot)) in enumerate(zip(CARDS, pts)):
                if n / len(CARDS) > appear + .02:
                    continue
                j = math.sin(t * 2.4 + n * 1.3) * (7 if st == "scatter" else 3)
                draw_card(d, sx + j, sy + j * .4 + (p * 26 if st == "scatter" else 0),
                          cw * .92, card_h * 1.5, title, cn, 1.0, 235)
            if st == "hook" and p > .18:
                a = int(200 * clamp01((p - .18) * 3))
                cx, cy, r = int(W * .5), int(H * .53), int(W * .13)
                d.ellipse((cx - r - 8, cy - r - 8, cx + r + 8, cy + r + 8), fill=(255, 246, 228, a))
                d.ellipse((cx - r - 8, cy - r - 8, cx + r + 8, cy + r + 8), outline=(*GOLD, a), width=4)
                draw_clock(d, cx, cy, r, 1, 0, "01:00")
                d.text((cx, cy + r + 26), "交接文档 · 凌晨", font=font(int(W * .026), True),
                       fill=(*RED, a), anchor="mt")
            else:
                f1 = font(int(W * .052), True)
                txt = "做 完 就 散 了" if st == "scatter" else ""
                if txt:
                    d.text((W / 2, int(H * .50)), txt, font=f1, fill=(*INK, int(190 * q)), anchor="mm")

        elif st in ("gather", "columns"):
            xs, _ = draw_columns(d, W, H, cw, ch, top, gapx, clamp01(p * 1.6), hdr)
            colcnt = [0, 0, 0, 0]
            for n, ((title, cn), (sx, sy, _)) in enumerate(zip(CARDS, pts)):
                ci = COLS.index(cn)
                tx = xs[ci] + cw / 2
                ty = top + hdr + card_h / 2 + colcnt[ci] * (card_h + gap)
                colcnt[ci] += 1
                if st == "columns" and cn == "进行中" and n == 0:
                    tx = xs[3] + cw / 2
                pp = ease(clamp01(p * 1.35 - n * .015))
                x = lerp(sx, tx, pp); y = lerp(sy, ty, pp)
                draw_card(d, x, y, cw * .90, card_h, title, cn, 1.0, 245)
            if st == "columns":
                f2 = font(int(W * .030), True)
                d.text((W / 2, top + ch + 22), "做完 → 往右挪一列", font=f2, fill=(*RED, int(230 * q)), anchor="mt")

        elif st in ("annotate", "review"):
            xs, _ = draw_columns(d, W, H, cw, ch, top, gapx, 1.0, hdr)
            colcnt = [0, 0, 0, 0]
            for n, (title, cn) in enumerate(CARDS):
                ci = COLS.index(cn)
                x = xs[ci] + cw / 2
                y = top + hdr + card_h / 2 + colcnt[ci] * (card_h + gap)
                colcnt[ci] += 1
                dim = 70 if (st == "review" and ci != 3) else 240
                focus = (st == "annotate" and n == 0)
                if focus:
                    fx, fy = W * .5, H * .40
                    pp = ease(clamp01(p * 2))
                    x = lerp(x, fx, pp); y = lerp(y, fy, pp)
                    fh = card_h * 3.4
                    draw_card(d, x, y, cw * 1.25, fh, title, cn, 1.0, 255,
                              detail="当初为什么这么定" if p > .35 else None)
                    if p > .3:
                        f3 = font(int(W * .026), True)
                        d.rounded_rectangle((W * .5 - cw * .75, fy + fh * .50,
                                              W * .5 + cw * .75, fy + fh * .86), radius=10,
                                             fill=(255, 250, 235, 240), outline=(*GOLD, 240), width=2)
                        s = "下次照哪 3 步走"
                        d.text((W * .5, fy + fh * .56), s, font=f3, fill=(*RED, 255), anchor="lt")
                    for m in (4, 5):
                        cx2 = W * .5 + (m - 4) * (cw * 1.0) - cw * .4
                        cy2 = H * .53
                        draw_card(d, cx2, cy2, cw * .92, card_h * 1.5, CARDS[m][0], CARDS[m][1], .9, 235)
                else:
                    draw_card(d, x, y, cw * .90, card_h, title, cn, 1.0, dim,
                              done=(ci == 3 and p > .5))
            if st == "review":
                f4 = font(int(W * .028), True)
                d.text((W / 2, top + ch + 18), "周五 · 只回看已完成这一列", font=f4,
                       fill=(*RED, int(235 * q)), anchor="mt")
                lines = ["改PPT第3版 → 选版依据", "交季度复盘 → 3 步流程", "报销打车费 → 下次照做"]
                f5 = font(int(W * .022))
                for k, ln in enumerate(lines):
                    if p < .35 + k * .18:
                        continue
                    a = int(235 * clamp01((p - .35 - k * .18) * 6))
                    yy = int(H * (.60 + k * .052))
                    d.rounded_rectangle((W * .10, yy, W * .90, yy + 34), radius=8,
                                         fill=(255, 255, 255, a), outline=(*COL["已完成"], a), width=2)
                    d.text((W * .13, yy + 6), ln, font=f5, fill=(*INK, a))

        elif st == "result":
            f6 = font(int(W * .085), True)
            a = int(255 * ease(clamp01(p * 1.5)))
            d.text((W / 2, H * .40), "没 再 写 到 凌 晨", font=f6, fill=(*RED, a), anchor="mm")
            d.ellipse((W * .5 - W * .09, H * .40 + W * .09, W * .5 + W * .09, H * .40 + W * .27),
                      outline=(*COL["已完成"], max(a, 210)), width=9)
            d.line((W * .5 - W * .05, H * .40 + W * .18, W * .5 - W * .01, H * .40 + W * .22,
                    W * .5 + W * .06, H * .40 + W * .13), fill=(*COL["已完成"], max(a, 210)), width=11)

        elif st == "method":
            f7 = font(int(W * .034), True)
            a = int(240 * ease(clamp01(p * 1.6)))
            d.text((W / 2, H * .35), "一张纸折 4 栏，也能做", font=f7, fill=(*INK, a), anchor="mm")
            pw, ph = W * .60, H * .20
            px, py = W * .5 - pw / 2, H * .43
            d.rounded_rectangle((px, py, px + pw, py + ph), radius=12,
                                 fill=(255, 255, 255, a), outline=(*GOLD, a), width=4)
            for k in range(1, 4):
                x = px + pw * k / 4
                d.line((x, py + 8, x, py + ph - 8), fill=(*GOLD, a), width=3)
            for k, name in enumerate(COLS):
                f8 = font(int(W * .019), True)
                d.text((px + pw * (k + .5) / 4, py + 12), name, font=f8, fill=(*COL[name], a), anchor="mt")
            f9 = font(int(W * .026), True)
            d.text((W / 2, H * .65), "管用的不是软件，是留下的那句话", font=f9, fill=(*RED, a), anchor="mm")

        elif st == "cta":
            f10 = font(int(W * .038), True)
            a = int(250 * ease(clamp01(p * 1.5)))
            d.text((W / 2, H * .36), "今晚翻出刚做完的一件事", font=f10, fill=(*INK, a), anchor="mm")
            d.text((W / 2, H * .43), "补一句「当初为什么这么定」", font=f10, fill=(*RED, a), anchor="mm")
            f11 = font(int(W * .026))
            tail = "评论区报一下你最怕交接哪件" if platform == "douyin" else "评论区聊聊你怎么留依据"
            d.text((W / 2, H * .55), tail, font=f11, fill=(*MUT, a), anchor="mm")
            if platform == "douyin":
                d.rounded_rectangle((W * .5 - 80, H * .62, W * .5 + 80, H * .62 + 48), radius=24,
                                     fill=(*RED, a))
                d.text((W / 2, H * .62 + 11), "先 收 藏", font=font(int(W * .026), True),
                       fill=(255, 255, 255, a), anchor="mt")

        # ---- 真实页面窗体贴图（heyban.cn 生产环境，段落级稳定）----
        ws = window_state(t, win_segs)
        if ws:
            fa, wkey, ckey, cp = ws
            if platform == "douyin":
                sbox = (int(W * .075), int(H * .215), int(W * .925), int(H * .755))
            else:
                sbox = (int(W * .045), int(H * .205), int(W * .66), int(H * .755))
            draw_window(im, sbox, fa, wkey, ckey, cp)

        # 字幕（底部，避免遮挡视觉）
        if not is_chapter:
            sfs = int(W * (.040 if platform == "douyin" else .030))
            sf = font(sfs, True)
            lines = wrap(d, beat_text, sf, sub_maxw)
            box_h = len(lines) * (sfs + 10) + 26
            sy0 = sub_y - 6
            d.rounded_rectangle((W * .07, sy0, W * .93, sy0 + box_h), radius=16,
                                 fill=(28, 30, 34, 205))
            yy = sy0 + 13
            for ln in lines:
                parts = segs(ln)
                widths = [d.textlength(s, font=sf) for s, _ in parts]
                cx = W / 2 - sum(widths) / 2
                for (s, is_hl), ww in zip(parts, widths):
                    d.text((cx, yy), s, font=sf, fill=(255, 208, 90) if is_hl else (255, 255, 255))
                    cx += ww
                yy += sfs + 10
        else:
            fch = font(int(W * (.046 if platform == "douyin" else .036)), True)
            d.rounded_rectangle((W * .07, sub_y, W * .93, sub_y + 74), radius=14,
                                 fill=(*RED, 235))
            d.text((W / 2, sub_y + 18), beat_text.strip("【】"), font=fch,
                   fill=(255, 255, 255), anchor="mt")

        proc.stdin.write(im.tobytes())
        if fi % 240 == 0:
            print(f"\r{platform} {fi}/{total} ({fi/fps:.0f}s)", end="", flush=True)

    proc.stdin.close()
    err = proc.stderr.read().decode("utf-8", "ignore")
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError("ffmpeg 失败: " + err[-800:])
    print(f"\r✅ {out}  {total/fps:.1f}s  {W}x{H}@{fps}fps")

if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "douyin"
    if which == "douyin":
        render("douyin", 720, 1280, 24, os.path.join(BASE, "douyin.mp4"))
    else:
        render("bilibili", 1280, 720, 20, os.path.join(BASE, "bilibili.mp4"))

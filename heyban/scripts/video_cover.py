#!/usr/bin/env python3
"""生成抖音/B站视频封面（数据驱动，读 pack.json.video_story + main.title）。

抖音 1080x1920 竖版、B站 1920x1080 横版，与 11-16 验证过的封面风格一致：
顶部红线 + 三行大标题（第三行红字）+ 看板列预览 + 方法金句 + 底部 CTA 胶囊。

用法：
  python3 heyban/scripts/video_cover.py --date 2026-11-17
"""
import argparse
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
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
MUT = (120, 115, 108)
RED = (226, 68, 44)
GOLD = (214, 150, 38)
GREEN = (40, 148, 96)

# 全局像素缩放系数：由两个 render 函数按目标分辨率设置（设计基准 720 / 1280）。
# 封面所有坐标与字号都走 P()，放大到 1080P 时版式等比放大、不重排。
PX = 1.0


def P(v):
    return int(round(v * PX))


def wrap(d, text, f, maxw):
    out, cur = [], ""
    for ch in text:
        if d.textlength(cur + ch, font=f) <= maxw or not cur:
            cur += ch
        else:
            out.append(cur)
            cur = ch
    if cur:
        out.append(cur)
    return out


def col_blocks(d, W, cols, cards, x0, y0, bw, gap, cw, ch, color_for):
    for k, name in enumerate(cols):
        col = color_for[k]
        x = x0 + k * (cw + gap)
        c = tuple(col)
        d.rounded_rectangle((x, y0, x + cw, y0 + ch), radius=P(10), outline=c, width=P(3))
        d.rounded_rectangle((x, y0, x + cw, y0 + P(30)), radius=P(10), fill=c)
        d.rounded_rectangle((x, y0 + P(18), x + cw, y0 + P(30)), fill=c)
        f = font(P(15), True)
        d.text((x + cw / 2 - d.textlength(name, font=f) / 2, y0 + P(5)), name, font=f, fill=(255, 255, 255))
        sub = [c2 for c2 in cards if c2["column"] == name][:3]
        for j, c2 in enumerate(sub):
            cy = y0 + P(40) + j * P(38)
            d.rounded_rectangle((x + P(8), cy, x + cw - P(8), cy + P(30)), radius=P(5),
                                 fill=(255, 255, 255), outline=c, width=P(2))
            fs = P(12)
            f2 = font(fs, True)
            short = c2.get("short", c2["title"])
            while d.textlength(short, font=f2) > cw - P(24) and fs > P(8):
                fs -= 1
                f2 = font(fs, True)
            d.text((x + cw / 2, cy + P(8)), short, font=f2, fill=INK, anchor="mt")


def render_douyin(path, pack, story):
    global PX
    W, H = 1080, 1920
    PX = W / 720
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    for gx in range(0, W, P(40)):
        for gy in range(0, H, P(40)):
            d.ellipse((gx, gy, gx + P(2), gy + P(2)), fill=(*GOLD, 20))
    pc = (pack.get("platforms", {}).get("douyin", {}) or {}).get("cover") or pack["main"]["cover"]
    title = pc.get("headline") or pack["main"]["cover"]["headline"]
    sub = story["copy"]
    hl = pc.get("hl_index", 2)
    d.rounded_rectangle((P(40), P(84), W - P(40), P(90)), radius=P(3), fill=RED)
    y = P(118)
    f1 = font(P(52), True)
    for i, line in enumerate(title[:3]):
        color = RED if i == hl else INK
        d.text((P(46), y), line, font=f1, fill=color)
        y += P(66)
    badge = pc.get("badge")
    if badge:
        d.rounded_rectangle((P(46), y + P(4), P(46) + P(160), y + P(42)), radius=P(16), fill=RED)
        d.text((P(46) + P(80), y + P(23)), badge, font=font(P(18), True),
               fill=(255, 255, 255), anchor="mm")
    cols, cards = story["columns"], story["cards"]
    colors = story.get("colors") or [(140, 135, 127), (222, 133, 44), (58, 116, 170), (40, 148, 96)]
    n = len(cols)
    cw = P(172 if n >= 3 else 200)
    gap = P(14)
    total = n * cw + (n - 1) * gap
    col_blocks(d, W, cols, cards, (W - total) // 2, P(430), 0, gap, cw, P(218), colors[:n])
    f2 = font(P(26), True)
    method = pc.get("sub") or sub.get("method_big", "一张纸写3行，也能做")
    d.text((W / 2, P(700)), method, font=f2, fill=RED, anchor="mt")
    d.rounded_rectangle((P(40), P(752), W - P(40), P(852)), radius=P(14), outline=GOLD, width=P(3), fill=(255, 253, 246))
    d.text((W / 2, P(770)), sub.get("method_line", "管用的不是软件"), font=font(P(25), True), fill=INK, anchor="mt")
    d.text((W / 2, P(810)), "不用任何工具 · 今晚就能试", font=font(P(18)), fill=MUT, anchor="mt")
    d.rounded_rectangle((P(40), P(1080), W - P(40), P(1152)), radius=P(36), fill=RED)
    d.text((W / 2, P(1108)), sub.get("cta_button", "先 收 藏 · 评论区见"),
           font=font(P(28), True), fill=(255, 255, 255), anchor="mm")
    im.save(path)
    print(f"  ✓ {path.name} {W}x{H}")


# B站封面专属配色：深墨蓝底 + 青绿点缀，刻意区别于抖音的奶油底红字大字。
BILI_BG = (22, 30, 44)
BILI_PANEL = (32, 42, 60)
BILI_TEAL = (124, 224, 195)
BILI_PINK = (251, 114, 153)


def render_bilibili(path, pack, story):
    """B站横版封面：深底 · 左标题右章节目录的「详解/实测」栏日风。
    与抖音竖版大字冲击封面是两套设计，不用同一模板换尺寸。"""
    global PX
    # B站封面按 16:10 裁切（官方建议 ≥1146×717，推荐 1440×900 / 1920×1200）。
    # 旧版 1920×1080 是 16:9，上传后左右各被裁约 100px，边缘标题/目录会被切掉。
    W, H = 1920, 1200
    PX = W / 1280
    im = Image.new("RGB", (W, H), BILI_BG)
    d = ImageDraw.Draw(im)
    # 背景：右下斜向网格 + 两处柔光，克制不抢字
    for gx in range(0, W, P(48)):
        for gy in range(0, H, P(48)):
            d.ellipse((gx, gy, gx + P(2), gy + P(2)), fill=(*BILI_TEAL, 26))
    d.ellipse((W - P(360), -P(160), W + P(120), P(320)), fill=(40, 54, 76))
    # 顶部栏：分区 + 时长
    d.rounded_rectangle((P(56), P(48), P(56) + P(150), P(86)), radius=P(19), fill=BILI_PINK)
    d.text((P(56) + P(75), P(67)), "效率实测", font=font(P(20), True),
           fill=(255, 255, 255), anchor="mm")
    # 右上角是 B站角标预留位，时长改放在分区胶囊右侧，避免被角标压住
    d.text((P(232), P(67)), pack["platforms"]["bilibili"]["meta"].get("duration", "4-6 分钟"),
           font=font(P(20)), fill=BILI_TEAL, anchor="lm")
    d.line((P(56), P(102), W - P(56), P(102)), fill=(90, 104, 128), width=P(2))
    # 左半：主标题（换行交给 headline，字号按行宽自动收）
    pc = (pack.get("platforms", {}).get("bilibili", {}) or {}).get("cover") or pack["main"]["cover"]
    title = (pc.get("headline") or pack["main"]["cover"]["headline"])[:3]
    hl = pc.get("hl_index", 2)
    y = P(150)
    f1 = font(P(62), True)
    for i, line in enumerate(title):
        fs = P(62)
        f = f1
        while d.textlength(line, font=f) > P(560) and fs > P(34):
            fs -= 2
            f = font(fs, True)
        d.text((P(60), y), line, font=f, fill=BILI_TEAL if i == hl else (255, 255, 255))
        y += fs + P(16)
    sub = story["copy"]
    method = pc.get("sub") or sub.get("method_big", "一张纸写3行，也能做")
    d.text((P(60), y + P(10)), method, font=font(P(26), True), fill=BILI_PINK)
    d.text((P(60), H - P(120)), pc.get("kicker") or pack["main"]["cover"]["kicker"],
           font=font(P(22)), fill=(168, 180, 200))
    # 右半：章节目录卡（Part 1-3 对应看板的三步做法，不是功能清单）
    px0, py0, px1 = int(W * .56), P(150), W - P(56)
    d.rounded_rectangle((px0, py0, px1, H - P(120)), radius=P(18),
                        fill=BILI_PANEL, outline=(70, 88, 116), width=P(2))
    d.text((px0 + P(28), py0 + P(30)), "本期看点", font=font(P(24), True), fill=BILI_TEAL)
    steps = (pack.get("image_story", {}).get("board", {}) or {}).get("steps", [])[:3]
    labels = pc.get("steps") or [s.get("t", "") for s in steps] or ["先把事倒出来", "分列只留一件", "做完再开消息"]
    colc = story.get("colors") or [(222, 133, 44), (140, 135, 127), (96, 110, 124)]
    for k, name in enumerate(labels):
        cy = py0 + P(90) + k * P(150)
        c = tuple(colc[k % len(colc)])
        d.rounded_rectangle((px0 + P(28), cy, px0 + P(84), cy + P(56)), radius=P(12), fill=c)
        d.text((px0 + P(56), cy + P(28)), f"0{k + 1}", font=font(P(26), True),
               fill=(255, 255, 255), anchor="mm")
        f2 = font(P(26), True)
        while d.textlength(name, font=f2) > (px1 - px0 - P(150)) and f2.size > P(16):
            f2 = font(f2.size - 2, True)
        d.text((px0 + P(102), cy + P(6)), name, font=f2, fill=(238, 242, 248))
        if k < 2:
            d.line((px0 + P(102), cy + P(84), px1 - P(28), cy + P(84)),
                   fill=(70, 88, 116), width=P(1))
    # 底部约 120px 会被播放量/弹幕/时长遮挡，CTA 放到左半安全区、不压右侧目录卡
    cover_note = sub.get("cover_note") or "先给正事留个位置 · 评论区聊聊你的开机第一件事"
    d.text((P(60), H - P(165)), cover_note,
           font=font(P(20)), fill=(168, 180, 200))
    im.save(path)
    print(f"  ✓ {path.name} {W}x{H}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    a = ap.parse_args()
    BASE = ROOT / "heyban" / "output" / a.date / "video"
    BASE.mkdir(parents=True, exist_ok=True)
    pack = json.loads((ROOT / "heyban" / "output" / a.date / "pack.json").read_text(encoding="utf-8"))
    story = pack.get("video_story")
    if not story:
        sys.exit("pack.json 缺少 video_story，无法生成视频封面")
    render_douyin(BASE / "cover_douyin.png", pack, story)
    render_bilibili(BASE / "cover_bilibili.png", pack, story)


if __name__ == "__main__":
    main()

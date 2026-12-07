#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
按当天 pack.json 的 video_story 生成「文案专属」看板 / 卡片详情截图，
供视频阶段贴图与结尾完整看板图使用。

与 industry-boards.json 的固定行业模板不同：这里的数据 100% 来自当天正文的
columns / cards / copy，所以视频里贴出的看板内容与当天讲的是同一批任务。

用法:
    python3 heyban/scripts/daily_board_shots.py --date 2026-11-18
    python3 heyban/scripts/daily_board_shots.py --date 2026-11-18 --force

输出:
    heyban/output/<date>/video/shots/board.png   1440x980
    heyban/output/<date>/video/shots/detail.png  1200x900

不登录、不访问 heyban.cn、不改线上数据；用本机 Chrome 渲染模板（图内标注
「示例数据预览 · 非产品截图」，不冒充真实产品界面）。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_pack as bp          # noqa: E402  find_chrome / shoot
import industry_boards as ib     # noqa: E402  模板渲染

ROOT = HERE.parent               # heyban/
BOARD_SIZE = (1440, 980)
DETAIL_SIZE = (1200, 900)

# 文案里的关键词 -> 标签（只用 industry-boards.json 已存在的真实标签语义）
TAG_RULES = [
    (("读", "书", "认知", "学习", "课", "学"), "成长"),
    (("存", "钱", "万", "工资", "攒", "500"), "财务"),
    (("剪", "视频", "片子", "剪辑"), "技能"),
    (("健身", "旅行", "爸妈", "猫粮", "体检", "生活"), "生活"),
]


def guess_tag(title: str) -> str:
    for kws, tag in TAG_RULES:
        if any(k in title for k in kws):
            return tag
    return "目标"


def col_fields(col_name: str, idx: int, total: int) -> dict:
    """按列在文案里的语义给出克制的字段值（都是真实存在的功能字段）。"""
    if idx == 0:
        return {"due": "12月", "priority": "高"}
    if idx == total - 1:
        return {"due": "待定", "priority": "低"}
    if "做成" in col_name or "完成" in col_name:
        return {"due": "已完成", "priority": "低"}
    if "做" in col_name or "进行" in col_name:
        return {"due": "11月", "priority": "中"}
    return {"due": f"{12 - idx}月", "priority": "中"}


def pick_detail(vs: dict, team: bool = False) -> dict:
    """详情卡取聚焦列里与 annotate_detail 最相关的一张。"""
    copy = vs.get("copy", {})
    hint = str(copy.get("annotate_detail", ""))
    focus_col = copy.get("focus_col", "")
    columns = vs.get("columns", [])
    cards = vs.get("cards", [])

    # 用提示里的名词与卡片 short/title 做交集，取命中最多的卡
    def score(c):
        text = f"{c.get('title','')}{c.get('short','')}"
        return sum(1 for kw in ("读", "认知", "剪", "存", "页", "视频") if kw in hint and kw in text)

    pool = [c for c in cards if not focus_col or c.get("column") == focus_col] or cards
    if not pool:
        pool = cards
    card = max(pool, key=score) if pool else {"title": "今晚能动手的第一步", "short": "第一步", "column": focus_col or (columns[0] if columns else "")}

    col = card.get("column") or (columns[0] if columns else "")
    cf = col_fields(col, columns.index(col) if col in columns else 0, max(len(columns), 1))
    title = card.get("title", "")
    review = copy.get("review_lines", []) or ["把大词改成动词句", "每张补一个截止月份", "两周没动就挪到先放着"]

    # 优先用当天 pack.video_story.copy 里手写的详情描述，保证截图文案与当天成稿同源；
    # 老包没有该字段时才回退到通用构造。
    desc = str(copy.get("detail_description") or "").strip()
    if not desc:
        desc = f"不是「{_big_word(title)}」这种大词，是「{title}」——一个今晚就能动手的动词句。"
        if hint and hint not in desc:
            desc = f"{hint}。{desc}"
    return {
        "card_title": title,
        "list_name": col,
        "description": desc,
        "start": "11月13日 21:00",
        "due": cf["due"],
        "tags": [guess_tag(title)],
        "priority": cf["priority"],
        "member": "我" if not team else "林",
        "complexity": "1（约 10 分钟）",
        "attachments": 0,
        "follow": True,
        "checklist": [
            {"text": str(review[0]), "done": True},
            {"text": str(review[1]) if len(review) > 1 else "每张卡只补一个截止月份", "done": True},
            {"text": str(review[2]) if len(review) > 2 else "两周没动就挪到先放着", "done": False},
        ],
        "comments": (
            [{"who": "我", "text": str(t)} for t in copy.get("detail_comments", [])]
            if copy.get("detail_comments") else
            [
                {"who": "我", "text": "目标太大，大脑本能抗拒；写成动词句就不会一直拖。"},
                {"who": "我", "text": "先粗到月，不精确到天，回看时再往右挪。"},
            ]
        ),
        "activity": ["创建这张卡", "补充截止月份", "勾选清单：大词改成动词句"],
    }


def _big_word(title: str) -> str:
    """从动词句反推文案里对应的大词（只做展示，取前几个字即可）。"""
    for kw in ("读完", "学会", "存下", "读完", "剪出"):
        if title.startswith(kw):
            return title[len(kw):][:4] + ("书" if "读" in kw else "")
    if "读" in title:
        return "读24本书"
    if "剪" in title:
        return "学会剪辑"
    if "存" in title:
        return "存下2万"
    return title[:8]


TEAM_MEMBERS = ["我", "林", "周", "陈"]


def build_doc(pack: dict) -> dict:
    vs = pack["video_story"]
    columns = vs.get("columns") or []
    cards = vs.get("cards") or []
    copy = vs.get("copy", {})
    base = ib.load()
    team = (pack.get("industry") or "") not in ("", "personal")

    lists = []
    for idx, name in enumerate(columns):
        bucket = [c for c in cards if c.get("column") == name]
        cf = col_fields(name, idx, len(columns))
        rendered = []
        for ci, c in enumerate(bucket):
            title = c.get("title", "")
            rendered.append({
                "title": title,
                "tags": [guess_tag(title)],
                "due": cf["due"],
                "priority": cf["priority"],
                "member": TEAM_MEMBERS[ci % len(TEAM_MEMBERS)] if team else "我",
                "complexity": "",
                "attachments": 0,
                "comments": 0,
            })
        lists.append({"name": name, "cards": rendered})

    label = copy.get("clock", {}).get("label") or vs.get("label") or "今日看板"
    return {
        "tag_colors": base["tag_colors"],
        "view_ids": base["view_ids"],
        "industries": {
            "daily": {
                "name": label,
                "project": label.split("·")[-1].strip() or "我的目标",
                "board": copy.get("board_name") or "今日看板 · 一眼看清先做哪件",
                "board_sub": "按今日文案生成 · 示例数据",
                "views": [next(iter(base["view_ids"]))],
                "lists": lists,
                "detail": pick_detail(vs, team),
            }
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--force", action="store_true", help="已存在时也重新渲染")
    args = ap.parse_args()

    pack_path = ROOT / "output" / args.date / "pack.json"
    if not pack_path.exists():
        print(f"缺少 pack.json: {pack_path}", file=sys.stderr)
        return 2
    pack = json.loads(pack_path.read_text(encoding="utf-8"))

    out_dir = ROOT / "output" / args.date / "video" / "shots"
    board_png, detail_png = out_dir / "board.png", out_dir / "detail.png"
    if not args.force and board_png.exists() and detail_png.exists():
        print(f"当日截图已存在，跳过: {out_dir}")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    doc = build_doc(pack)
    board_html = ib.render_board_html(doc, "daily")
    detail_html = ib.render_detail_html(doc, "daily")
    chrome = bp.find_chrome()
    with tempfile.TemporaryDirectory(prefix="heyban_daily_") as td:
        tmp = Path(td)
        bp.shoot(board_html, out_dir / "board.png", BOARD_SIZE, chrome, tmp)
        bp.shoot(detail_html, out_dir / "detail.png", DETAIL_SIZE, chrome, tmp)

    # 打印摘要，便于核验与日志
    print(f"当日看板截图已生成: {out_dir}")
    for col in doc["industries"]["daily"]["lists"]:
        print(f"  [{col['name']}] {len(col['cards'])} 张: " + "、".join(c["title"] for c in col["cards"]))
    print(f"  详情卡: {doc['industries']['daily']['detail']['card_title']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

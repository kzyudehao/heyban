#!/usr/bin/env python3
"""把某日内容包导出为各平台「待发布包」目录：文案 + 配图 + 视频 + 发布说明。

只做本地文件整理，不登录任何平台、不发帖、不回复评论。
审核环节在工作台 dashboard.html 的「审核中心」完成；本脚本只按日期取已生成的成稿。

用法：
  python3 heyban/scripts/export_release.py --date 2026-11-20
  python3 heyban/scripts/export_release.py --date 2026-11-20 --check
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACK_DIR = ROOT / "heyban" / "output"

PLATFORMS = {
    "xhs": ("小红书", "15:00-16:00", ["01-cover.png", "02-board.png", "03-detail.png"], []),
    "bilibili": ("B站", "17:00-20:00", [], ["video/bilibili.mp4", "video/cover_bilibili.png"]),
    "douyin": ("抖音", "15:00", [], ["video/douyin.mp4", "video/cover_douyin.png"]),
    "zhihu": ("知乎", "16:00-18:00",
              ["zhihu-cover.png", "02-board.png", "03-detail.png"], []),
}


def read_pack(date: str) -> dict:
    p = PACK_DIR / date / "pack.json"
    if not p.exists():
        sys.exit(f"找不到内容包：{p}")
    return json.loads(p.read_text(encoding="utf-8"))


def post_text(pack: dict, key: str) -> str:
    main = pack.get("main") or {}
    pf = (pack.get("platforms") or {}).get(key) or {}
    if key == "xhs":
        title = main.get("title", "")
        body = main.get("body", "")
        tags = " ".join(main.get("tags") or [])
        discussion = main.get("discussion", "")
    else:
        title = pf.get("title", "")
        body = pf.get("body", "")
        tags = " ".join((pf.get("meta") or {}).get("topics") or [])
        discussion = ""
    meta = pf.get("meta") or {}
    head = [
        f"平台：{PLATFORMS[key][0]}",
        f"标题：{title}",
        f"建议发布窗口：{PLATFORMS[key][1]}",
        f"建议时长：{meta.get('duration', '按平台规则')}",
    ]
    if tags:
        head.append(f"话题：{tags}")
    parts = ["\n".join(head), "", body]
    if discussion:
        parts += ["", f"引导讨论：{discussion}"]
    if key == "zhihu":
        plan = pf.get("image_plan") or []
        if plan:
            parts += ["", "看板截图插入位置（手动插入，脚本不代插）："]
            for i, s in enumerate(plan, 1):
                anchor = s.get("after_text", "")
                fname = s.get("file", "")
                cap = s.get("caption", "")
                parts.append(f"{i}. 「{anchor}」之后插入 {fname}" + (f" — {cap}" if cap else ""))
    dp = pack.get("discussion_plan") or {}
    if dp.get("enabled"):
        pv = (dp.get("platforms") or {}).get(key) or {}
        parts += ["", "平台讨论参与（手动发，脚本不自动评论/私信）：",
                  "今日痛点：" + "、".join(dp.get("pain_points", [])),
                  "位置：" + pv.get("where", ""),
                  "搜索词：" + "、".join(pv.get("search") or []),
                  "话术结构：" + " → ".join(dp.get("reply_shape", [])),
                  "品牌放置：" + pv.get("brand_placement", "")]
        if dp.get("brand_day"):
            parts += [f"露出日：{dp.get('site', '')} / {dp.get('promo_code', '')} {dp.get('promo_text', '')}",
                      "小红书正文不写域名（实测违规）；官网与优惠码只放置顶评论/简介。",
                      f"置顶评论/简介：{dp.get('comment_line', '')}"]
        else:
            parts.append("非露出日：只讲方法，不提官网与优惠码。")
    parts += ["", "审核状态：未审核（在工作台确认后自行发布）"]
    return "\n".join(parts).rstrip() + "\n"


def check(pack: dict, date: str) -> list:
    problems = []
    main = pack.get("main") or {}
    if not main.get("title") or not main.get("body"):
        problems.append("小红书主稿缺失")
    for key in ("bilibili", "douyin", "zhihu"):
        body = ((pack.get("platforms") or {}).get(key) or {}).get("body")
        if not body:
            problems.append(f"{PLATFORMS[key][0]}成稿缺失")
        elif body.count("Heyban") != 1:
            problems.append(f"{PLATFORMS[key][0]}成稿 Heyban 出现 {body.count('Heyban')} 次（应为 1）")
    base = PACK_DIR / date
    for name in ("01-cover.png", "02-board.png", "03-detail.png"):
        if not (base / name).exists():
            problems.append(f"缺配图 {name}")
    if ((pack.get("platforms") or {}).get("zhihu") or {}).get("image_plan"):
        if not (base / "zhihu-cover.png").exists():
            problems.append("缺知乎封面 zhihu-cover.png")
    for name in ("video/douyin.mp4", "video/bilibili.mp4",
                 "video/cover_douyin.png", "video/cover_bilibili.png"):
        if not (base / name).exists():
            problems.append(f"缺视频文件 {name}")
    return problems


def build_readme(pack: dict, date: str) -> str:
    lines = [
        f"# {date} 待发布包",
        "",
        "本目录只是文案与素材的整理结果，**没有登录任何平台，也没有发布任何内容**。",
        "发布、评论回复与讨论引导请自行完成。",
        "",
        "## 审核清单（勾选后再发）",
        "",
    ]
    for key, (name, window, _, _) in PLATFORMS.items():
        lines.append(f"- [ ] {name}：文案已核对 · 素材齐全 · 发布时间 {window}")
    lines += [
        "",
        "## 各平台文件",
        "",
        "| 平台 | 文案 | 素材 | 建议窗口 |",
        "| --- | --- | --- | --- |",
    ]
    for key, (name, window, imgs, vids) in PLATFORMS.items():
        files = "、".join(
            [f"`{key}/{x}`" for x in imgs] + [f"`{key}/{Path(x).name}`" for x in vids]
        ) or "无（纯文案）"
        lines.append(f"| {name} | `{key}/post.txt` | {files} | {window} |")
    lines += [
        "",
        "> 知乎封面与看板截图只做素材准备；图片需在知乎编辑器按 `post.txt` 里的锚点手动插入，脚本不代插。",
        "",
        "## 平台讨论参与（手动）",
        "",
        "- 今日痛点：" + "、".join((pack.get("discussion_plan") or {}).get("pain_points", [])),
        "- 每平台 " + str(((pack.get("discussion_plan") or {}).get("quota") or {}).get("per_platform", 2))
          + " 条；话术在各平台 `post.txt` 末尾，脚本不自动评论、不回私信。",
        "- 品牌露出" + ("日：按各平台分级放官网与优惠码。" if (pack.get("discussion_plan") or {}).get("brand_day")
                    else "关闭：讨论里只讲方法，不提官网与优惠码。"),
        "",
        "## 发布后",
        "",
        "- 发布后黄金 1 小时内回复全部评论。",
        "- 用工作台里的引导话术置顶一条评论，带起讨论。",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="内容包日期，如 2026-11-20")
    ap.add_argument("--check", action="store_true", help="只检查，不写文件")
    ap.add_argument("--out", help="输出目录，默认 output/<date>/release")
    args = ap.parse_args()

    pack = read_pack(args.date)
    problems = check(pack, args.date)
    if problems:
        print("检查未通过：")
        for p in problems:
            print(" -", p)
        sys.exit(1)
    print("检查通过：四平台成稿齐备、配图与两条视频齐全")
    if args.check:
        return

    base = PACK_DIR / args.date
    out = Path(args.out) if args.out else base / "release"
    out.mkdir(parents=True, exist_ok=True)

    for key, (name, _, imgs, vids) in PLATFORMS.items():
        d = out / key
        d.mkdir(parents=True, exist_ok=True)
        (d / "post.txt").write_text(post_text(pack, key), encoding="utf-8")
        for rel in imgs:
            shutil.copy2(base / rel, d / rel)
        for rel in vids:
            shutil.copy2(base / rel, d / Path(rel).name)

    (out / "README.md").write_text(build_readme(pack, args.date), encoding="utf-8")
    meta = {
        "date": args.date,
        "generated_by": "export_release.py",
        "platforms": {k: {"name": v[0], "window": v[1]} for k, v in PLATFORMS.items()},
        "published": False,
        "note": "本地待发布包；未登录任何平台、未发帖、未回复评论",
    }
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已导出：{out}")
    for key in PLATFORMS:
        print(f"  {PLATFORMS[key][0]}：{out / key / 'post.txt'}")


if __name__ == "__main__":
    main()

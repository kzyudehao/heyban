#!/usr/bin/env python3
"""今日内容包 -> 抖音/B站视频 一键生成入口。

串联：video_timeline.py（配音+时间轴） -> video_cover.py（封面） -> video_render.py（成片）。
每一步失败即中止，不产出半成品。SKIP_TTS=1 可复用已有时间轴只重渲染画面。

用法：
  python3 heyban/scripts/make_video.py --date 2026-11-17
  SKIP_TTS=1 python3 heyban/scripts/make_video.py --date 2026-11-17 --platform douyin
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "heyban" / "scripts"


def run(args):
    print(">>>", " ".join(str(x) for x in args), flush=True)
    subprocess.run([sys.executable, *[str(x) for x in args]], check=True, cwd=ROOT)


def self_test(date):
    pack = json.loads((ROOT / "heyban" / "output" / date / "pack.json").read_text(encoding="utf-8"))
    vs = pack.get("video_story")
    assert vs, "缺少 video_story"
    cols = vs.get("columns") or []
    cards = vs.get("cards") or []
    assert 2 <= len(cols) <= 5, f"列数 {len(cols)} 不合理"
    assert len(cards) >= 4, f"卡片数 {len(cards)} 太少"
    assert all(c.get("column") in cols for c in cards), "有卡片归属的列不存在"
    assert len(set(c["title"] for c in cards)) == len(cards), "卡片标题重复"
    for pf in ("douyin", "bilibili"):
        body = pack["platforms"][pf]["body"]
        assert "Heyban" in body, f"{pf} 成稿缺 Heyban"
    for key in ("label", "copy"):
        assert vs.get(key), f"video_story 缺 {key}"
    print(f"自检通过：{len(cols)} 列 / {len(cards)} 卡 / 双平台成稿齐备")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--platform", choices=["both", "douyin", "bilibili"], default="both")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    self_test(a.date)
    if a.self_test:
        return
    # 先按当天文案生成专属看板/详情截图，视频阶段贴图与结尾完整图都会用它，
    # 保证画面里的列名/任务卡与正文讲的是同一批内容。失败则回退行业固定截图，不中断视频。
    shots_dir = ROOT / "heyban" / "output" / a.date / "video" / "shots"
    if not (shots_dir / "board.png").exists() or not (shots_dir / "detail.png").exists():
        print(">>> 生成当日文案专属看板截图")
        try:
            subprocess.run([sys.executable, str(SCRIPTS / "daily_board_shots.py"),
                            "--date", a.date], check=True, cwd=ROOT)
        except subprocess.CalledProcessError as e:
            print(f"! 当日截图生成失败（{e}），视频将回退行业固定截图", flush=True)
    else:
        print(">>> 当日看板截图已存在，复用")
    if os.environ.get("SKIP_TTS") != "1":
        run([SCRIPTS / "video_timeline.py", "--date", a.date])
    else:
        print("SKIP_TTS=1，复用已有 timeline.json")
    run([SCRIPTS / "video_cover.py", "--date", a.date])
    run([SCRIPTS / "video_render.py", "--date", a.date, "--platform", a.platform])
    BASE = ROOT / "heyban" / "output" / a.date / "video"
    for name in (("douyin.mp4", "cover_douyin.png") if a.platform == "douyin" else
                 ("bilibili.mp4", "cover_bilibili.png") if a.platform == "bilibili" else
                 ("douyin.mp4", "bilibili.mp4", "cover_douyin.png", "cover_bilibili.png")):
        p = BASE / name
        assert p.exists() and p.stat().st_size > 10000, f"交付物缺失或过小: {p}"
        print(f"  ✓ {name}  {p.stat().st_size // 1024}KB")
    print(f"视频生成完成：{BASE}")


if __name__ == "__main__":
    main()

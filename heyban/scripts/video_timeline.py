#!/usr/bin/env python3
"""为指定日期的内容包生成抖音/B站配音与精确时间轴。

成稿按句拆分 -> edge-tts 逐句配音 -> 实测时长 -> <date>/video/timeline.json。
音频按平台名区分文件名，避免两平台互相覆盖；抖音裁掉首尾静音以守住 30-45s。

用法：
  python3 heyban/scripts/video_timeline.py --date 2026-11-17
  python3 heyban/scripts/video_timeline.py --date 2026-11-17 --only douyin
"""
import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    import edge_tts
    import imageio_ffmpeg
except ImportError as e:
    sys.exit(f"缺少依赖，请先 pip install edge-tts imageio-ffmpeg：{e}")

ROOT = Path(__file__).resolve().parents[2]
FF = imageio_ffmpeg.get_ffmpeg_exe()
# 云希(Lively/Sunshine)偏年轻机械感；云扬(Professional/Reliable, 新闻主播风)真人感更强、吐字稳。
# 2026-11-23 用户反馈「配音 AI 感太强」→ 改用云扬；音色标记写进文件名，换音色自动失效旧缓存。
VOICE = "zh-CN-YunyangNeural"
# 语速按「接近真人聊天」校准（中文口语约 200-240 字/分）：
# 2026-11-23 用户反馈语速太快 → 抖音 +14%→+4%、B站 +12%→+2%。
# 2026-11-24 用户仍觉得人机 → 再降：抖音 0%、B站 -4%，并给每句加 ±1~2% 的
# 句级语速起伏（真人说话不会每句匀速），句间微停顿 0.02→0.04。
# 注意：抖音口播变慢后时长会增长，需守住 30-45s；若超 45s 再微调。
# 音频文件名带 rate + 音色标记，改任一都会重新配音，不复用旧缓存。
RATE_DOUYIN = "0%"
RATE_BILIBILI = "-4%"
SILENCE = ("silenceremove=start_periods=1:start_duration=0.03:start_threshold=-42dB:"
           "stop_periods=-1:stop_duration=0.12:stop_threshold=-42dB")


def rate_tag(rate: str) -> str:
    """把 '+14%' / '-8%' 变成文件名安全且可区分的标记。"""
    return rate.replace("%", "").replace("+", "p").replace("-", "m")


def beat_rate(base: str, i: int) -> str:
    """给每句在基准语速上叠一点起伏，避免逐句匀速的机械感。
    幅度控制在 ±2% 内，不改变整体语速档位；同一句恒定，缓存可复用。"""
    m = re.fullmatch(r"([+-]?)(\d+)%", base)
    if not m:
        return base
    v = int(m.group(2)) * (-1 if m.group(1) == "-" else 1)
    # 固定序列，尽量避开低于 -12% / 高于 +16% 的怪速
    wobble = (0, 1, -1, 2, 0, -2, 1, 0, 2, -1)[i % 10]
    v = max(-12, min(16, v + wobble))
    return f"{v:+d}%"


def voice_tag(voice: str) -> str:
    """音色短标记：换配音音色时让旧音频缓存失效。Yunxi -> yx, Yunyang -> yy。"""
    m = {"zh-CN-YunxiNeural": "yx", "zh-CN-YunyangNeural": "yy",
         "zh-CN-XiaoxiaoNeural": "xx", "zh-CN-YunjianNeural": "yj"}
    return m.get(voice, "v")


def split_douyin(text):
    out = []
    for raw in text.splitlines():
        s = raw.strip()
        if s:
            out.append({"text": s, "kind": "line"})
    return out


def split_bilibili(text):
    out = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith("【") and s.endswith("】"):
            out.append({"text": s, "kind": "chapter"})
            continue
        if s.startswith("（画面：") or s.startswith("(画面："):
            if out:
                out[-1].setdefault("visual", []).append(s.strip("（）()"))
            continue
        parts = re.split(r"(?<=[。！？；])", s)
        buf = ""
        for p in parts:
            if not p:
                continue
            if len(buf) + len(p) > 34 and buf:
                out.append({"text": buf.strip(), "kind": "line"})
                buf = p
            else:
                buf += p
        if buf.strip():
            out.append({"text": buf.strip(), "kind": "line"})
    return out


def dur(path):
    r = subprocess.run([FF, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", r.stderr)
    if not m:
        raise RuntimeError("无法读取时长: " + str(path) + "\n" + r.stderr[-600:])
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def silence_file(name: str, idx: int, sec: float) -> Path:
    """生成指定时长的静音 mp3：用于章节停顿占位，使时间轴与音频严格对齐。"""
    tag = f"{sec:.3f}".replace(".", "p")
    p = AUD / f"{name}_sil_{idx:04d}_{tag}.mp3"
    if not p.exists() or p.stat().st_size < 100:
        subprocess.run([FF, "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                        "-t", f"{sec:.3f}", "-c:a", "libmp3lame", "-q:a", "2", str(p)], check=True)
    return p


async def synth_one(name, i, item, rate, sem, trim=False, gap_after=0.0):
    async with sem:
        brate = beat_rate(rate, i)
        p = AUD / f"{name}_{voice_tag(VOICE)}_{rate_tag(brate)}_{i:04d}.mp3"
        if not p.exists() or p.stat().st_size < 1000:
            for attempt in range(3):
                try:
                    await edge_tts.Communicate(item["text"], VOICE, rate=brate).save(str(p))
                    if p.stat().st_size > 1000:
                        break
                except Exception:
                    if attempt == 2:
                        raise
                    await asyncio.sleep(1.5)
        if trim:
            t = p.with_name(p.stem + "_trim.mp3")
            if not t.exists():
                subprocess.run([FF, "-y", "-v", "error", "-i", str(p), "-af", SILENCE,
                                "-c:a", "libmp3lame", "-q:a", "2", str(t)], check=True)
            p = t
        # 句尾静音真正写进音频文件，时间轴的 start/end 直接取该文件时长，
        # 保证「字幕时间线 == 音频时间线」，不再出现越往后越不同步的累计偏差。
        if gap_after:
            pad = p.with_name(p.stem + f"_pad{gap_after:.3f}".replace(".", "p") + ".mp3")
            if not pad.exists():
                subprocess.run([FF, "-y", "-v", "error", "-i", str(p),
                                "-af", f"apad=pad_dur={gap_after}",
                                "-c:a", "libmp3lame", "-q:a", "2", str(pad)], check=True)
            p = pad
        return p


async def build(name, items, rate, gap_after, trim=False):
    sem = asyncio.Semaphore(4)
    paths = []
    for i, it in enumerate(items):
        if it["kind"] == "chapter":
            paths.append(silence_file(name, i, 1.1))
        else:
            paths.append(await synth_one(name, i, it, rate, sem, trim, gap_after))
    t = 0.0
    concat = []
    for i, it in enumerate(items):
        # 每句（含章节静音）都按音频文件真实时长推进，时间轴与拼接音频完全重合。
        d = dur(paths[i])
        it["audio"] = os.path.relpath(str(paths[i]), BASE)
        it["start"] = round(t, 3)
        it["end"] = round(t + d, 3)
        t += d
        concat.append(f"file '{paths[i]}'")
    tag = f"{voice_tag(VOICE)}_{rate_tag(rate)}"
    listf = AUD / f"{name}_{tag}_concat.txt"
    listf.write_text("\n".join(concat) + "\n", encoding="utf-8")
    out = AUD / f"{name}_{tag}_voice.mp3"
    subprocess.run([FF, "-y", "-f", "concat", "-safe", "0", "-i", str(listf),
                    "-c:a", "libmp3lame", "-q:a", "2", str(out)],
                   capture_output=True, check=True)
    print(f"  {name}: {len(items)} 句, {t:.1f}s, 音频 {out.stat().st_size // 1024}KB")
    return {"name": name, "duration": round(t, 3),
            "voice": os.path.relpath(str(out), BASE), "beats": items}


async def main_async(date, only):
    global BASE, AUD
    BASE = ROOT / "heyban" / "output" / date / "video"
    AUD = BASE / "05_audio"
    AUD.mkdir(parents=True, exist_ok=True)
    pack = json.loads((ROOT / "heyban" / "output" / date / "pack.json").read_text(encoding="utf-8"))
    result = {}
    if only in ("all", "douyin"):
        result["douyin"] = await build("douyin", split_douyin(pack["platforms"]["douyin"]["body"]),
                                       RATE_DOUYIN, 0.04, trim=True)
    if only in ("all", "bilibili"):
        result["bilibili"] = await build("bilibili", split_bilibili(pack["platforms"]["bilibili"]["body"]),
                                         RATE_BILIBILI, 0.18)
    # 保留已存在的平台，避免 --only 时丢数据
    tpath = BASE / "timeline.json"
    if tpath.exists() and only != "all":
        old = json.loads(tpath.read_text(encoding="utf-8"))
        old.update(result)
        result = old
    tpath.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"timeline.json 已写入 {tpath}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="内容包日期 YYYY-MM-DD")
    ap.add_argument("--only", choices=["all", "douyin", "bilibili"], default="all")
    a = ap.parse_args()
    asyncio.run(main_async(a.date, a.only))

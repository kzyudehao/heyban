#!/usr/bin/env python3
"""把 B站/抖音成稿拆句 -> edge-tts 旁白 -> 精确时间轴 timeline.json"""
import asyncio, json, os, re, subprocess, sys
import edge_tts, imageio_ffmpeg

ROOT = "/Users/joey/WorkBuddy/Heyban推广"
BASE = os.path.join(ROOT, "heyban/output/2026-11-16/video")
AUD = os.path.join(BASE, "05_audio")
FF = imageio_ffmpeg.get_ffmpeg_exe()
VOICE = "zh-CN-YunxiNeural"
os.makedirs(AUD, exist_ok=True)

pack = json.load(open(os.path.join(ROOT, "heyban/output/2026-11-16/pack.json"), encoding="utf-8"))


def split_douyin(text):
    out = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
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
        # 按中文句末标点拆句，过长再按逗号/分号拆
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
    r = subprocess.run([FF, "-hide_banner", "-i", path], capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", r.stderr)
    if not m:
        raise RuntimeError("no duration: " + path + "\n" + r.stderr[-600:])
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


SILENCE = ("silenceremove=start_periods=1:start_duration=0.03:start_threshold=-42dB:"
           "stop_periods=-1:stop_duration=0.12:stop_threshold=-42dB")


async def synth_one(name, i, item, rate, sem, trim=False):
    async with sem:
        p = os.path.join(AUD, f"{name}_{i:04d}.mp3")
        if not os.path.exists(p) or os.path.getsize(p) < 1000:
            for attempt in range(3):
                try:
                    await edge_tts.Communicate(item["text"], VOICE, rate=rate).save(p)
                    if os.path.getsize(p) > 1000:
                        break
                except Exception as e:
                    if attempt == 2:
                        raise
                    await asyncio.sleep(1.5)
        if trim:
            t = p.replace(".mp3", "_trim.mp3")
            if not os.path.exists(t):
                subprocess.run([FF, "-y", "-v", "error", "-i", p, "-af", SILENCE,
                                "-c:a", "libmp3lame", "-q:a", "2", t], check=True)
            p = t
        return p


async def build(name, items, rate, gap_after, trim=False):
    sem = asyncio.Semaphore(4)
    paths = []
    for i, it in enumerate(items):
        if it["kind"] == "chapter":
            # 章节卡留 1.1s 静默，不生成 TTS
            it["audio"] = None
            it["duration"] = 1.1
            paths.append(None)
        else:
            paths.append(await synth_one(name, i, it, rate, sem, trim))

    # 逐段测时长并累加（章节卡前后各留一点呼吸）
    t = 0.0
    concat_lines = []
    for i, it in enumerate(items):
        if it["kind"] == "chapter":
            it["start"] = round(t, 3)
            it["end"] = round(t + 1.1, 3)
            t += 1.1
            continue
        d = dur(paths[i])
        it["audio"] = os.path.relpath(paths[i], BASE)
        it["start"] = round(t, 3)
        it["end"] = round(t + d, 3)
        t += d
        concat_lines.append(f"file '{paths[i]}'")
        if gap_after:
            t += gap_after

    # 生成带静默的整条旁白（用 anullsrc 插静音较复杂，这里直接串接语音，静默体现在时间轴）
    listf = os.path.join(AUD, f"{name}_concat.txt")
    open(listf, "w", encoding="utf-8").write("\n".join(concat_lines) + "\n")
    out = os.path.join(AUD, f"{name}_voice.mp3")
    subprocess.run([FF, "-y", "-f", "concat", "-safe", "0", "-i", listf,
                    "-c:a", "libmp3lame", "-q:a", "2", out],
                   capture_output=True, check=True)
    print(f"{name}: {len(items)} beats, {t:.1f}s, voice={os.path.getsize(out)//1024}KB")
    return {"name": name, "duration": round(t, 3), "voice": os.path.relpath(out, BASE), "beats": items}


async def main():
    dy = split_douyin(pack["platforms"]["douyin"]["body"])
    bl = split_bilibili(pack["platforms"]["bilibili"]["body"])
    r1 = await build("douyin", dy, "+28%", 0.02, trim=True)
    r2 = await build("bilibili", bl, "-8%", 0.16)
    json.dump({"douyin": r1, "bilibili": r2}, open(os.path.join(BASE, "timeline.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("timeline.json 已写出")


if __name__ == "__main__":
    asyncio.run(main())

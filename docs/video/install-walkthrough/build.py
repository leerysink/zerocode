#!/usr/bin/env python3
"""ZeroCode 首次安装操作版装配线。

narration.md + plan.json → edge-tts 旁白与句级 VTT → 分段变速画面 → ASS 字幕与倍速角标 → 成片。
口径见 docs/adr/0074：音频是主时间轴，等待最高 3×，关键操作回原速，长等待用等待卡。

不直接调插件的 compose：它要求 PATH 上有 ffmpeg/ffprobe，且素材幕用冻帧补时长。
这里只复用插件的多音字词典（见 pronounce.mjs）。
"""
import json, os, re, subprocess, sys, shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "work"
AUDIO = ROOT / "audio"
OUT = ROOT / "out"
PLAN = json.loads((ROOT / "plan.json").read_text(encoding="utf-8"))
SRC = PLAN["source"]
FPS = PLAN["fps"]
W, H = PLAN["width"], PLAN["height"]
MAXSPEED = PLAN["maxSpeed"]
SEG_CRF = "16"
FINAL_CRF = str(PLAN["crf"])
FINAL_PRESET = PLAN.get("finalPreset", "fast")
FONTS = "C:/Windows/Fonts/"


def ffmpeg_exe():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


FF = ffmpeg_exe()


def run(args, cwd=None):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        sys.stderr.write((p.stderr or "")[-4000:] + "\n")
        raise SystemExit(f"命令失败: {' '.join(map(str, args))[:300]}")
    return p


def dur_of(path):
    """用解码后的 time= 取准确时长（-i 的 Duration 对 mp3 是按码率估的）。"""
    p = subprocess.run([FF, "-hide_banner", "-nostdin", "-i", str(path), "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    times = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", p.stderr or "")
    if not times:
        raise SystemExit(f"取不到时长: {path}")
    h, m, s = times[-1]
    return int(h) * 3600 + int(m) * 60 + float(s)


def mmss(sec):
    sec = int(round(sec))
    return f"{sec // 60}:{sec % 60:02d}"


# ---------------------------------------------------------------- 文稿

def parse_narration():
    acts, cur = {}, None
    for line in (ROOT / "narration.md").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^## ([A-Za-z0-9_-]+) · (.+?)（目标", line)
        if m:
            cur = {"id": m.group(1), "title": m.group(2).strip(), "lines": []}
            acts[cur["id"]] = cur
            continue
        if cur is not None and line.strip() and not line.startswith(("#", "素材", "口径", "数字", "时长")):
            cur["lines"].append(line.strip())
    return acts


def vtt_cues(path):
    txt = Path(path).read_text(encoding="utf-8-sig")
    out = []
    for block in re.split(r"\n\s*\n", txt):
        m = re.search(r"(\d\d):(\d\d):(\d\d)[.,](\d\d\d)\s*-->\s*(\d\d):(\d\d):(\d\d)[.,](\d\d\d)", block)
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
        end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
        body = " ".join(l.strip() for l in block.splitlines()
                        if "-->" not in l and not re.fullmatch(r"\d+", l.strip()))
        if body:
            out.append((start, end, body))
    return out


# ---------------------------------------------------------------- TTS

def do_tts():
    acts = parse_narration()
    order = [a["id"] for a in PLAN["acts"]]
    data = {"voice": PLAN["voice"], "acts": [{"id": i, "text": "\n".join(acts[i]["lines"])} for i in order]}
    WORK.mkdir(exist_ok=True)
    AUDIO.mkdir(exist_ok=True)
    acts_json = WORK / "acts.json"
    acts_json.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    run(["node", str(ROOT / "pronounce.mjs"), "apply", str(acts_json)])
    data = json.loads(acts_json.read_text(encoding="utf-8"))
    for a in data["acts"]:
        txt = WORK / f"{a['id']}.txt"
        txt.write_text(a["spoken"], encoding="utf-8")
        mp3, vtt = AUDIO / f"{a['id']}.mp3", AUDIO / f"{a['id']}.vtt"
        run([shutil.which("edge-tts") or "edge-tts", "--voice", data["voice"],
             f"--rate={PLAN.get('rate', '-8%')}", "--file", str(txt),
             "--write-media", str(mp3), "--write-subtitles", str(vtt)])
        print(f"tts {a['id']} {dur_of(mp3):7.1f}s  {len(a['text'])} 字")
    run(["node", str(ROOT / "pronounce.mjs"), "restore", str(acts_json)])
    durs = {a["id"]: round(dur_of(AUDIO / f"{a['id']}.mp3"), 3) for a in data["acts"]}
    (AUDIO / "durations.json").write_text(json.dumps(durs, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("总旁白时长", mmss(sum(durs.values())))


# ---------------------------------------------------------------- 时长求解

def solve_act(act, T):
    """按音频时长反推倍速：等待最高 3×，长等待可在指定片段后插入等待卡。"""
    clips = act.get("clips", [])
    if act.get("card"):
        return [{"kind": "card", "stage": act["card"], "len": T,
                 "chapter": act.get("chapter", ""),
                 "chapterTitle": act.get("chapterTitle", "")}], 1.0, 0.0
    fixed = sum((c["out"] - c["in"]) / c["speed"]
                for c in clips if isinstance(c["speed"], (int, float)))
    auto_src = sum(c["out"] - c["in"] for c in clips if c["speed"] == "auto")
    need = T - fixed
    f = 1.0 if auto_src <= 0 else (
        MAXSPEED if need <= 0 else min(MAXSPEED, max(1.0, auto_src / need))
    )
    items = []
    for c in clips:
        s = c["speed"] if isinstance(c["speed"], (int, float)) else f
        items.append({"kind": "clip", "in": c["in"], "out": c["out"],
                      "speed": s, "len": (c["out"] - c["in"]) / s})
    if "waitAfter" in act:
        wait_len = max(0.0, T - sum(i["len"] for i in items))
        if wait_len > 0.05:
            items.insert(min(act["waitAfter"] + 1, len(items)),
                         {"kind": "wait", "text": act.get("waitText", "请继续等待"), "len": wait_len})
        return items, f, wait_len
    gap = max(0.0, T - fixed - (auto_src / f if auto_src else 0.0))
    if gap > 0.6:
        card = {"kind": "gap", "text": act.get("gapText") or "继续下一步", "len": gap}
        if act.get("gapAt") == "end":
            items.append(card)
        else:
            items.insert(0, card)
    return items, f, gap


# ---------------------------------------------------------------- 画面元件

def card_png(path, heading, lines, revealed, kind="title"):
    from PIL import Image, ImageDraw, ImageFont
    bg = Image.new("RGB", (W, H))
    dr = ImageDraw.Draw(bg)
    for y in range(H):
        t = y / H
        dr.line([(0, y), (W, y)], fill=(int(10 + 9 * t), int(14 + 10 * t), int(20 + 15 * t)))
    dr.rectangle([0, 0, W, 6], fill=(58, 134, 255))
    head = ImageFont.truetype(FONTS + "msyhbd.ttc", 74)
    body = ImageFont.truetype(FONTS + "msyh.ttc", 44)
    small = ImageFont.truetype(FONTS + "msyh.ttc", 30)
    if kind == "title":
        dr.rectangle([150, 300, 162, 300 + 40 * min(revealed, 4)], fill=(58, 134, 255))
        dr.text((200, 286), heading, font=head, fill=(240, 244, 250))
        y = 424
        for i, ln in enumerate(lines):
            if i >= revealed:
                break
            dr.text((200, y), ln, font=body, fill=(158, 174, 194))
            y += 64
        dr.text((200, H - 120), "ZeroCode · 开源 AI 应用工厂 · 首次安装操作版", font=small, fill=(86, 100, 120))
    elif kind == "chapter":
        dr.rectangle([150, 300, 162, 300 + 40 * min(revealed, 2)], fill=(58, 134, 255))
        dr.text((200, 286), heading, font=head, fill=(240, 244, 250))
        y = 424
        for i, ln in enumerate(lines):
            if i >= revealed:
                break
            dr.text((200, y), ln, font=body, fill=(158, 174, 194))
            y += 64
        dr.text((200, H - 120), "ZeroCode · 首次安装操作版", font=small, fill=(86, 100, 120))
    else:
        dr.rectangle([150, 300, 162, 300 + 40 * min(revealed, 4)], fill=(255, 210, 74))
        dr.text((200, 286), heading, font=head, fill=(240, 244, 250))
        y = 424
        for i, ln in enumerate(lines):
            if i >= revealed:
                break
            dr.text((200, y), ln, font=body, fill=(158, 174, 194))
            y += 64
    bg.save(path)


def gap_png(path, lines):
    from PIL import Image, ImageDraw, ImageFont
    bg = Image.new("RGB", (W, H))
    dr = ImageDraw.Draw(bg)
    for y in range(H):
        t = y / H
        dr.line([(0, y), (W, y)], fill=(int(10 + 9 * t), int(14 + 10 * t), int(20 + 15 * t)))
    dr.rectangle([150, 470, 158, 640], fill=(255, 210, 74))
    head = ImageFont.truetype(FONTS + "msyhbd.ttc", 56)
    body = ImageFont.truetype(FONTS + "msyh.ttc", 40)
    y = 470
    for i, ln in enumerate(lines):
        dr.text((200, y), ln, font=head if i == 0 else body,
                fill=(240, 244, 250) if i == 0 else (255, 210, 74))
        y += 88 if i == 0 else 70
    bg.save(path)


def wait_png(path, lines):
    from PIL import Image, ImageDraw, ImageFont
    bg = Image.new("RGB", (W, H))
    dr = ImageDraw.Draw(bg)
    for y in range(H):
        t = y / H
        dr.line([(0, y), (W, y)], fill=(int(10 + 9 * t), int(14 + 10 * t), int(20 + 15 * t)))
    dr.rectangle([0, 0, W, 6], fill=(58, 134, 255))
    small = ImageFont.truetype(FONTS + "msyh.ttc", 30)
    head = ImageFont.truetype(FONTS + "msyhbd.ttc", 62)
    body = ImageFont.truetype(FONTS + "msyh.ttc", 38)
    dr.text((W // 2, 360), "安装进行中", font=small, fill=(104, 158, 255), anchor="mm")
    dr.text((W // 2, 470), "请勿关闭窗口", font=head, fill=(240, 244, 250), anchor="mm")
    dr.rectangle([W // 2 - 70, 535, W // 2 + 70, 539], fill=(58, 134, 255))
    for i, ln in enumerate(lines):
        dr.text((W // 2, 620 + i * 58), ln, font=body, fill=(158, 174, 194), anchor="mm")
    bg.save(path)


def cached(out, key, body):
    """分段产物缓存：参数没变就不重编，改字幕/改 ASS 时省掉十几分钟。"""
    marker = out.with_suffix(out.suffix + ".key")
    if out.exists() and marker.exists() and marker.read_text(encoding="utf-8") == key:
        return
    body()
    marker.write_text(key, encoding="utf-8")


def still_to_video(png, length, out):
    run([FF, "-y", "-hide_banner", "-loglevel", "error", "-loop", "1", "-i", str(png),
         "-t", f"{length:.3f}", "-r", str(FPS), "-vf", f"scale={W}:{H},setsar=1,format=yuv420p",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", SEG_CRF, "-an", str(out)])


def render_clip(in_s, out_s, speed, out):
    def body():
        vf = f"setpts=(PTS-STARTPTS)/{speed:.6f},fps={FPS},scale={W}:{H},setsar=1,format=yuv420p"
        run([FF, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{in_s:.3f}",
             "-to", f"{out_s:.3f}", "-i", SRC, "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
             "-crf", SEG_CRF, "-an", str(out)])
    cached(out, f"clip|{in_s}|{out_s}|{speed}|{FPS}|{SEG_CRF}", body)


def concat(files, out):
    lst = WORK / f"concat_{os.path.basename(out)}.txt"
    lst.write_text("".join(f"file '{Path(f).as_posix()}'\n" for f in files), encoding="utf-8")
    run([FF, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", str(lst), "-c", "copy", str(out)])


def build_audio(act_id, length, out):
    def body():
        run([FF, "-y", "-hide_banner", "-loglevel", "error", "-i", str(AUDIO / f"{act_id}.mp3"),
             "-af", "apad", "-t", f"{length:.3f}", "-ar", "48000", "-ac", "2",
             "-c:a", "aac", "-b:a", "160k", str(out)])
    cached(out, f"aud|{act_id}|{length}|{os.path.getmtime(AUDIO / (act_id + '.mp3'))}", body)


# ---------------------------------------------------------------- ASS

ASS_HEAD = """[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: 字幕,{sf},48,&H00FFFFFF,&H000000FF,&H00101010,&H00101010,-1,0,0,0,100,100,0,0,1,3,1,2,70,70,120,1
Style: 角标,{bf},30,&H004AD2FF,&H000000FF,&H00101010,&H00101010,-1,0,0,0,100,100,0,0,1,2,1,3,40,40,44,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def esc_ass(t):
    return t.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace(";", "\\;")


def ass_time(sec):
    cs = int(round(sec * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


# ---------------------------------------------------------------- 装配

def build_timeline():
    durs = json.loads((AUDIO / "durations.json").read_text(encoding="utf-8"))
    timeline, t0 = [], 0.0
    for a in PLAN["acts"]:
        T = durs[a["id"]]
        items, f, gap = solve_act(a, T)
        cursor = t0
        for it in items:
            it["start"] = cursor
            cursor += it["len"]
        length = max(cursor, T) - t0
        timeline.append({"id": a["id"], "plan": a, "items": items, "start": t0, "len": length,
                         "audio": T, "factor": f, "gap": gap})
        t0 += length
    return timeline


def print_report(timeline):
    print(f"{'幕':5s} {'画面':>7s} {'旁白':>7s} {'倍速':>6s} {'过渡卡':>6s}  明细")
    for r in timeline:
        det = " ".join(f"{i['len']:.0f}s@{i.get('speed', 1):.1f}" if i["kind"] == "clip"
                       else f"{i['kind']}{i['len']:.0f}s" for i in r["items"])
        print(f"{r['id']:5s} {r['len']:7.1f} {r['audio']:7.1f} {r['factor']:6.2f} {r['gap']:6.1f}  {det}")
    src = sum(i["out"] - i["in"] for r in timeline for i in r["items"] if i["kind"] == "clip")
    silent = sum(max(0.0, r["len"] - r["audio"]) for r in timeline)
    print(f"合计 {mmss(sum(r['len'] for r in timeline))}  源画面 {src}s  无人声快进 {silent:.0f}s")


def do_render():
    acts = parse_narration()
    WORK.mkdir(exist_ok=True)
    OUT.mkdir(exist_ok=True)
    timeline = build_timeline()
    print_report(timeline)
    if "--dry" in sys.argv:
        return
    segs, audio_segs = [], []
    events = [ASS_HEAD.format(w=W, h=H, sf=PLAN["subFont"], bf=PLAN["badgeFont"])]
    for r in timeline:
        cues = vtt_cues(AUDIO / f"{r['id']}.vtt")
        is_card = bool(r["plan"].get("card"))
        for s, e, body in cues:
            if is_card:
                continue  # 卡片画面本身带字，不再叠字幕
            abs_s = r["start"] + s
            item = next((i for i in r["items"] if i["start"] <= abs_s < i["start"] + i["len"]), None)
            if item and item["kind"] != "clip":
                continue
            events.append(f"Dialogue: 0,{ass_time(r['start'] + s)},{ass_time(r['start'] + e)},字幕,,0,0,0,,{esc_ass(body)}\n")
        for it in r["items"]:
            if it["kind"] == "clip" and it["speed"] > 1.05:
                txt = f"已加速 {it['speed']:.1f}× · 实际 {mmss(it['out'] - it['in'])}"
                events.append(f"Dialogue: 0,{ass_time(it['start'])},{ass_time(it['start'] + it['len'])},角标,,0,0,0,,{esc_ass(txt)}\n")
        for i, it in enumerate(r["items"]):
            out = WORK / f"{r['id']}_{i:02d}.mp4"
            if it["kind"] == "card":
                if it["stage"] == "chapter":
                    head = f"{it.get('chapter', '')} · {it.get('chapterTitle', '')}"
                else:
                    head = {"title": "ZeroCode 首次安装操作版", "outro": "装完了，还差三件事"}[it["stage"]]
                body = acts[r["id"]]["lines"]
                for k, (s, e, _b) in enumerate(cues):
                    png = WORK / f"{r['id']}_{i:02d}_{k}.png"
                    card_png(png, head, body, k + 1, kind=it["stage"])
                    seg = WORK / f"{r['id']}_{i:02d}_{k}.mp4"
                    cached(seg, f"still|{png}|{e - s:.3f}|{FPS}",
                           lambda seg=seg, png=png, d=e - s: still_to_video(png, d, seg))
                    segs.append(seg)
                if cues:
                    last = cues[-1][1]
                    if it["len"] - last > 0.15:
                        png = WORK / f"{r['id']}_{i:02d}_tail.png"
                        card_png(png, head, body, len(body), kind=it["stage"])
                        seg = WORK / f"{r['id']}_{i:02d}_tail.mp4"
                        cached(seg, f"still|{png}|{it['len'] - last:.3f}|{FPS}",
                               lambda seg=seg, png=png, d=it["len"] - last: still_to_video(png, d, seg))
                        segs.append(seg)
            elif it["kind"] == "wait":
                png = WORK / f"{r['id']}_{i:02d}.png"
                wait_png(png, it["text"].split("\n"))
                still_to_video(png, it["len"], out)
                segs.append(out)
            elif it["kind"] == "gap":
                png = WORK / f"{r['id']}_{i:02d}.png"
                gap_png(png, it["text"].split("\n"))
                still_to_video(png, it["len"], out)
                segs.append(out)
            else:
                render_clip(it["in"], it["out"], it["speed"], out)
                segs.append(out)
        au = WORK / f"{r['id']}_audio.m4a"
        build_audio(r["id"], r["len"], au)
        audio_segs.append(au)
    (WORK / "film.ass").write_text("".join(events), encoding="utf-8")
    concat(segs, WORK / "film_v.mp4")
    concat(audio_segs, WORK / "film_a.m4a")
    burn()


def burn():
    """终遍：字幕与角标烧录。分段产物已缓存，可单独重跑（python build.py burn）。"""
    final = OUT / "zerocode-install-walkthrough.mp4"
    run([FF, "-y", "-hide_banner", "-loglevel", "error", "-i", str(WORK / "film_v.mp4"),
         "-i", str(WORK / "film_a.m4a"), "-vf", "ass=film.ass", "-c:v", "libx264",
         "-preset", FINAL_PRESET, "-crf", FINAL_CRF, "-r", str(FPS), "-c:a", "copy",
         "-movflags", "+faststart", str(final)], cwd=str(WORK))
    print("成片", final, mmss(dur_of(final)), f"{os.path.getsize(final) / 1e6:.0f} MB")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    if cmd in ("tts", "all"):
        do_tts()
    if cmd == "burn":
        burn()
    elif cmd in ("render", "all", "report"):
        if cmd == "report":
            print_report(build_timeline())
        else:
            do_render()

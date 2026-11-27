#!/usr/bin/env python3
"""成片抽帧验收：python verify.py 12 45 90 ...  → work/verify.png（带时间戳标注）。"""
import subprocess, sys, os
from pathlib import Path
import imageio_ffmpeg
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
FF = imageio_ffmpeg.get_ffmpeg_exe()
SRC = ROOT / "out" / "zerocode-install-walkthrough.mp4"
WORK = ROOT / "work"
times = [float(x) for x in sys.argv[1:]] or [6, 16, 30, 55, 70, 95, 110, 130, 150, 200, 250, 300, 340, 360, 390, 420, 450, 480, 510, 540]
tw, th = 960, 540
cols = 2
rows = (len(times) + cols - 1) // cols
sheet = Image.new("RGB", (cols * tw, rows * (th + 26)), (12, 12, 16))
dr = ImageDraw.Draw(sheet)
for i, t in enumerate(times):
    png = WORK / f"vf_{i}.png"
    subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.2f}",
                    "-i", str(SRC), "-frames:v", "1", str(png)], check=True)
    im = Image.open(png).resize((tw, th))
    x, y = (i % cols) * tw, (i // cols) * (th + 26)
    sheet.paste(im, (x, y))
    dr.rectangle([x, y + th, x + tw, y + th + 26], fill=(0, 0, 0))
    dr.text((x + 8, y + th + 6), f"成片 t={int(t)//60}:{int(t)%60:02d}", fill=(255, 230, 90))
sheet.save(WORK / "verify.png")
print(WORK / "verify.png", sheet.size)

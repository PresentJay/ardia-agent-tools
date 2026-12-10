#!/usr/bin/env python3
"""Render the read-plan illustration. Optional docs tools: Pillow and FFmpeg."""
from pathlib import Path
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
W, H, FPS, FRAMES = 840, 406, 16, 78
BG, BORDER = "#131722", "#343d50"
INK, SOFT, GREEN = "#f2f3f8", "#b9c1d1", "#c2f278"

def font(size, bold=False, mono=False):
    candidates = (
        ["/System/Library/Fonts/Menlo.ttc", "DejaVuSansMono.ttf"] if mono else
        [f"/System/Library/Fonts/Supplemental/Arial{' Bold' if bold else ''}.ttf",
         f"DejaVuSans{'-Bold' if bold else ''}.ttf"]
    )
    for file in candidates:
        try:
            return ImageFont.truetype(file, size)
        except OSError:
            continue
    raise RuntimeError("Install Arial or DejaVu Sans/Mono to render the demo.")

F = {(size, mode): font(size, mode == "b", mode == "m")
     for size, mode in ((12,"m"), (14,"m"), (14,"r"), (15,"r"), (16,"b"),
                        (18,"b"), (22,"b"), (34,"b"))}

def frame(time):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    def text(x, y, msg, size=14, mode="r", color=SOFT, anchor="la"):
        d.text((x, y), msg, font=F[size,mode], fill=color, anchor=anchor)
    def box(x, y, w, h, fill, edge=None, radius=7):
        d.rounded_rectangle((x, y, x+w, y+h), radius, fill=fill, outline=edge)
    d.rounded_rectangle((0, 0, W-1, H-1), radius=17, outline=BORDER)
    for x in range(24, W-12, 24):
        for y in range(24, H-10, 24):
            d.point((x, y), fill="#293144")
    text(30, 20, "ARDIA TASK  /  HOW THE BATCH IS BUILT", 12, "m", GREEN)
    text(30, 42, "One request. Two parallel batches.", 34,"b",INK)
    text(30, 89, "Compare the heading and status on two preview pages.",15,"r")
    d.line((30,118,810,118), fill=BORDER)

    # Diagram time uses the measured ratio, but editing pauses are illustrative.
    phase = max(0, min(1.0, (time-.55)/2.7))
    scale = 455
    width = scale/8
    labels = ("open", "title", "state", "close")
    for y, headline, desc, metric, done, accent in [
        (129, "Serial CLI", "8 separate commands", "1,365 ms", phase >= 1, "#a1aec6"),
        (227, "Ardia Task", "1 plan → 2 native batches", "532 ms", phase >= .39, GREEN),
    ]:
        special = y > 200
        box(30,y,780,86,"#202921" if special else "#1b2130", "#516143" if special else BORDER,10)
        text(44,y+11,headline,18,"b",INK)
        text(44,y+43,desc,14,"r")
        text(794,y+32,metric,22,"b",accent,"ra")
        for row, tag in enumerate(("A","B")):
            yy=y+13+34*row
            text(207,yy+7,tag,14,"m",accent)
            for i,label in enumerate(labels):
                offset=(0 if special else row*4)+i
                step_width=(scale*(532.3/1364.7)/4 if special else width)
                x=235+offset*step_width
                w=step_width-3
                box(x,yy,w,27,"#282f40","#353f52",4)
                from_x=(x-235)/scale
                fraction=max(0,min(1,(phase-from_x)/(step_width/scale)))
                if fraction > 0:
                    box(x,yy,max(1,w*fraction),27,"#668748" if special else "#546783",radius=4)
                text(x+w/2,yy+7,label,12,"m",INK,"ma")
        if done:
            text(794,y+60,"done",12,"m",accent,"ra")
    d.line((30,329,810,329),fill=BORDER)
    text(30,344,"Hand-written parallel batches: 526 ms",16,"b",INK)
    text(30,371,"Local medians · 12 runs each · 2 pages / 4 fields · model time excluded",14,"r")
    return img

def main():
    from PIL import ImageSequence
    out = ROOT/"docs"
    images = [frame(n/FPS) for n in range(FRAMES)]
    with tempfile.TemporaryDirectory(prefix="ardia-frames-") as d:
        for n,img in enumerate(images):
            img.save(Path(d)/f"{n:03}.png")
        images[-1].save(out/"batch-demo.png", optimize=True)
        common=["ffmpeg","-hide_banner","-loglevel","error","-y",
                "-framerate",str(FPS),"-i",str(Path(d)/"%03d.png")]
        subprocess.run([*common,"-vf","split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=none",
                        "-loop","-1",str(out/"batch-demo.gif")],check=True)
        subprocess.run([*common,"-c:v","libx264","-pix_fmt","yuv420p","-crf","22",
                        "-movflags","+faststart","-an", str(out/"batch-demo.mp4")],check=True)
    with Image.open(out/"batch-demo.gif") as gif:
        duration = sum(f.info.get("duration",0) for f in ImageSequence.Iterator(gif))
        assert gif.n_frames > 20 and 4000 <= duration <= 5000
        assert gif.info.get("loop") is None  # Play once in README, then stop.

if __name__ == "__main__":
    main()

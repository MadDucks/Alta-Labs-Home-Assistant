# Renders the integration's inline brand folder (served by the HA Marketplace).
# Original mark: slate tile + thin indigo/cyan signal fan over an amber node.
# NOTE: deliberately no Alta Labs artwork or branding anywhere in these files.
import os

from PIL import Image, ImageDraw

OUT = "/opt/data/work/alta-main/custom_components/alta_control/brand"

BG = (16, 23, 38, 255)
ARC = (129, 140, 248, 255)
ARC_OUT = (56, 189, 248, 255)
NODE = (251, 191, 36, 255)


def draw_motif(draw: ImageDraw.ImageDraw, cx: int, cy: int, scale: float) -> None:
    for r_frac, w_frac, col in (
        (0.34, 0.055, ARC),
        (0.55, 0.048, ARC_OUT),
        (0.76, 0.040, ARC),
    ):
        rr = r_frac * scale
        draw.arc(
            (cx - rr, cy - rr, cx + rr, cy + rr),
            start=180,
            end=360,
            fill=col,
            width=max(2, int(w_frac * scale)),
        )
    dot_r = 0.09 * scale
    draw.ellipse(
        (cx - dot_r, cy - dot_r - 0.02 * scale, cx + dot_r, cy + dot_r - 0.02 * scale),
        fill=NODE,
    )


def icon(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = int(size * 0.04)
    draw.rounded_rectangle((pad, pad, size - pad, size - pad), radius=int(size * 0.18), fill=BG)
    draw_motif(draw, int(size * 0.5), int(size * 0.62), size * 0.30)
    return img


def lockup(width: int, dark: bool = False) -> Image.Image:
    size = int(width / 5.4)
    height = size
    img = Image.new("RGBA", (size + int(size * 4.8), height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw_motif(draw, int(size * 0.5), int(height * 0.5), size * 0.30)

    from PIL import ImageFont

    name = "Alta Control"
    name_f = ImageFont.truetype(
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", int(size * 0.40)
    )
    sub = "Home Assistant · unofficial"
    sub_f = ImageFont.truetype(
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", int(size * 0.16)
    )
    name_fill = (226, 232, 240, 255) if dark else (15, 23, 42, 255)
    sub_fill = (148, 163, 184, 255)
    x = int(size * 1.12)
    name_w = draw.textlength(name, font=name_f)
    sub_w = draw.textlength(sub, font=sub_f)
    block_w = max(name_w, sub_w)
    x = int(size * 1.12) + int((int(size * 4.8) - block_w) / 4)
    draw.text((x, int(height * 0.14)), name, font=name_f, fill=name_fill)
    draw.text((int(x + (name_w - sub_w) / 2), int(height * 0.60)), sub, font=sub_f, fill=sub_fill)
    return img


os.makedirs(OUT, exist_ok=True)
icon(256).save(os.path.join(OUT, "icon.png"), optimize=True)
icon(512).save(os.path.join(OUT, "icon@2x.png"), optimize=True)
icon(256).save(os.path.join(OUT, "dark_icon.png"), optimize=True)
icon(512).save(os.path.join(OUT, "dark_icon@2x.png"), optimize=True)
lockup(1024, dark=False).save(os.path.join(OUT, "logo.png"), optimize=True)
lockup(2048, dark=False).save(os.path.join(OUT, "logo@2x.png"), optimize=True)
lockup(1024, dark=True).save(os.path.join(OUT, "dark_logo.png"), optimize=True)
lockup(2048, dark=True).save(os.path.join(OUT, "dark_logo@2x.png"), optimize=True)
for f in sorted(os.listdir(OUT)):
    p = os.path.join(OUT, f)
    w, h = Image.open(p).size
    print(f"  brand/{f}: {w}x{h} {os.path.getsize(p)} B")

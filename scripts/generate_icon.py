# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow==11.3.0"]
# ///

from math import sqrt
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

CANVAS = 256
SCALE = 4
SIZE = CANVAS * SCALE
ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"


def s(value):
    return int(round(value * SCALE))


def rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[index:index + 2], 16) for index in (0, 2, 4))


def mix(first, second, amount):
    amount = max(0.0, min(1.0, amount))
    return tuple(round(a + (b - a) * amount) for a, b in zip(first, second))


def circle_box(cx, cy, radius):
    return [s(cx - radius), s(cy - radius), s(cx + radius), s(cy + radius)]


def rounded_rect(draw, box, radius, fill):
    draw.rounded_rectangle([s(box[0]), s(box[1]), s(box[2]), s(box[3])], radius=s(radius), fill=fill)


def make_background():
    top_left = rgb("#1a2c4a")
    bottom_right = rgb("#080c15")
    blue_glow = rgb("#377fd4")
    mint_glow = rgb("#2b9f8b")

    image = Image.new("RGBA", (SIZE, SIZE))
    pixels = image.load()
    for y in range(SIZE):
        v = y / (SIZE - 1)
        for x in range(SIZE):
            u = x / (SIZE - 1)
            diagonal = (u * 0.45 + v * 0.75) / 1.2
            color = mix(top_left, bottom_right, diagonal)

            dx = (u - 0.28) * 1.2
            dy = (v - 0.16) * 1.35
            glow = max(0.0, 1.0 - sqrt(dx * dx + dy * dy) / 0.72) ** 2
            color = mix(color, blue_glow, glow * 0.52)

            dx = (u - 0.84) * 1.55
            dy = (v - 0.88) * 1.2
            glow = max(0.0, 1.0 - sqrt(dx * dx + dy * dy) / 0.62) ** 2
            color = mix(color, mint_glow, glow * 0.2)

            pixels[x, y] = (*color, 255)

    mask = Image.new("L", (SIZE, SIZE), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle([s(12), s(12), s(244), s(244)], radius=s(54), fill=255)
    image.putalpha(mask)
    return image


def add_ring(image):
    cx, cy = 128, 120
    outer_radius = 78
    inner_radius = 52
    ring_width = 26

    shadow = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    shadow_draw.ellipse(circle_box(cx, cy + 5, outer_radius), fill=(0, 0, 0, 95))
    shadow = shadow.filter(ImageFilter.GaussianBlur(s(3)))
    image.alpha_composite(shadow)

    draw = ImageDraw.Draw(image)
    draw.ellipse(circle_box(cx, cy, outer_radius), fill=(*rgb("#346fbe"), 255))
    draw.ellipse(circle_box(cx, cy, inner_radius), fill=(*rgb("#0d1625"), 255))

    arc_box = circle_box(cx, cy, outer_radius - ring_width / 2)
    draw.arc(arc_box, start=180, end=350, fill=(*rgb("#6aa6ff"), 255), width=s(ring_width))
    draw.arc(arc_box, start=246, end=335, fill=(*rgb("#7ee0c3"), 255), width=s(ring_width))


def add_bars(image):
    bars = [
        ((90, 125, 110, 156), "#6aa6ff"),
        ((118, 106, 138, 156), "#7ee0c3"),
        ((146, 88, 166, 156), "#f5b35f"),
    ]

    layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for (x1, y1, x2, y2), color in bars:
        rounded_rect(draw, (x1, y1, x2, y2), 9, (*rgb(color), 255))
    image.alpha_composite(layer)


def add_finish(image):
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([s(13), s(13), s(243), s(243)], radius=s(53), outline=(255, 255, 255, 18), width=s(2))


def build_icon():
    image = make_background()
    add_ring(image)
    add_bars(image)
    add_finish(image)
    return image


def main():
    ASSETS.mkdir(parents=True, exist_ok=True)
    master = build_icon()
    icon_256 = master.resize((256, 256), Image.Resampling.LANCZOS)
    icon_256.save(ASSETS / "icon-256.png", format="PNG", optimize=True)
    icon_256.save(
        ASSETS / "icon.ico",
        format="ICO",
        sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"wrote {ASSETS / 'icon-256.png'}")
    print(f"wrote {ASSETS / 'icon.ico'}")


if __name__ == "__main__":
    main()

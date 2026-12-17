"""Draw the app icon (a chat bubble with a star) and save it as a multi-size .ico."""

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024  # draw large, then downsample for smooth edges


def star(cx, cy, r_out, r_in, points=5):
    pts = []
    for i in range(points * 2):
        r = r_out if i % 2 == 0 else r_in
        a = -math.pi / 2 + i * math.pi / points
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def draw() -> Image.Image:
    # Diagonal purple -> blue gradient tile.
    grad = Image.new("RGBA", (S, S))
    top, bottom = (124, 58, 237), (14, 165, 233)
    px = grad.load()
    for y in range(S):
        for x in range(0, S, 4):
            t = (x + y) / (2 * S)
            c = tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,)
            for dx in range(4):
                px[x + dx, y] = c
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, S - 1, S - 1), radius=220, fill=255)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)
    # Speech bubble with a tail.
    d.rounded_rectangle((150, 190, 874, 740), radius=150, fill=(255, 255, 255, 255))
    d.polygon([(300, 700), (260, 880), (470, 730)], fill=(255, 255, 255, 255))
    # Gold star inside.
    d.polygon(star(512, 465, 230, 100), fill=(250, 190, 40, 255))
    return img


def main(out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    big = draw()
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    big.resize((256, 256), Image.LANCZOS).save(out, sizes=[(s, s) for s in sizes])
    big.resize((256, 256), Image.LANCZOS).save(out.with_suffix(".png"))


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("archipelogger/assets/archipelogger.ico"))

#!/usr/bin/env python3
"""Generate the application icons (PNG / ICO / ICNS).

Run from the repository root:

    python3 scripts/make_icon.py

Outputs into ``assets/``:
    icon.png    1024x1024 master
    icon.ico    Windows (16-256 px)
    icon.icns   macOS (via iconutil, skipped on non-macOS)

The icons are committed, so this only needs to run when the design changes.

The mark is a frosted-white play glyph floating in an aurora sky: deep navy
to cobalt to violet, with a soft cyan light in the upper left and a small
four-point star in the upper right.  No outer ring and no equalizer bars, so
it stays legible at 16 px and reads as one shape rather than a badge.
"""
from __future__ import annotations

import math
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
SIZE = 1024
SUPERSAMPLE = 2
WORK = SIZE * SUPERSAMPLE

#: 图标主体在画布里的占比（四周留一圈透明的呼吸空间）。
INSET = 0.055
#: 超椭圆指数：比圆角矩形更接近 macOS 图标的 squircle。
SQUIRCLE_EXPONENT = 4.4


def _lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def _background(size: int) -> Image.Image:
    """Aurora sky: diagonal navy -> cobalt -> violet with soft light pools."""
    small = 192
    gradient = Image.new("RGB", (small, small))
    pixels = gradient.load()
    stops = (
        (0.00, (6, 17, 42)),
        (0.46, (11, 58, 142)),
        (0.78, (71, 40, 165)),
        (1.00, (112, 36, 176)),
    )
    for y in range(small):
        v = y / max(1, small - 1)
        for x in range(small):
            u = x / max(1, small - 1)
            t = 0.56 * v + 0.44 * (1.0 - u) * 0.35 + 0.25 * u * v
            colour = stops[-1][1]
            for index in range(len(stops) - 1):
                left, right = stops[index], stops[index + 1]
                if left[0] <= t <= right[0]:
                    span = max(1e-6, right[0] - left[0])
                    colour = _lerp(left[1], right[1], (t - left[0]) / span)
                    break
            pixels[x, y] = colour
    image = gradient.resize((size, size), Image.Resampling.BICUBIC).convert("RGBA")
    image = Image.alpha_composite(image, _radial_light(size, 0.22, 0.20, 0.64, (56, 189, 248), 95))
    image = Image.alpha_composite(image, _radial_light(size, 0.84, 0.82, 0.58, (139, 92, 246), 105))
    image = Image.alpha_composite(image, _radial_light(size, 0.78, 0.22, 0.42, (244, 114, 182), 55))
    return image


def _radial_light(size: int, cx: float, cy: float, radius: float,
                  colour: tuple[int, int, int], alpha: int) -> Image.Image:
    """Soft radial glow rendered small and upscaled; cheap and smooth."""
    small = 128
    layer = Image.new("RGBA", (small, small), (0, 0, 0, 0))
    pixels = layer.load()
    for y in range(small):
        dy = (y / max(1, small - 1) - cy) / radius
        for x in range(small):
            dx = (x / max(1, small - 1) - cx) / radius
            distance = math.sqrt(dx * dx + dy * dy)
            if distance >= 1.0:
                continue
            falloff = (1.0 - distance) ** 2.2
            pixels[x, y] = (*colour, int(round(alpha * falloff)))
    return layer.resize((size, size), Image.Resampling.BICUBIC)


def _squircle_points(size: int, inset: float, exponent: float, steps: int = 360) -> list[tuple[float, float]]:
    centre = size / 2.0
    radius = size / 2.0 * (1.0 - inset * 2.0)
    points: list[tuple[float, float]] = []
    for index in range(steps):
        angle = math.tau * index / steps
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        x = centre + radius * math.copysign(abs(cos_a) ** (2.0 / exponent), cos_a)
        y = centre + radius * math.copysign(abs(sin_a) ** (2.0 / exponent), sin_a)
        points.append((x, y))
    return points


def _squircle_mask(size: int, inset: float, exponent: float) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).polygon(_squircle_points(size, inset, exponent), fill=255)
    return mask


def _rounded_polygon(points: list[tuple[float, float]], radius: float,
                     steps: int = 18) -> list[tuple[float, float]]:
    """Round every corner of a convex polygon with circular arcs."""
    output: list[tuple[float, float]] = []
    count = len(points)
    for index in range(count):
        vertex = points[index]
        previous = points[(index - 1) % count]
        following = points[(index + 1) % count]
        vx, vy = vertex
        u1 = (previous[0] - vx, previous[1] - vy)
        u2 = (following[0] - vx, following[1] - vy)
        l1 = math.hypot(*u1)
        l2 = math.hypot(*u2)
        if l1 < 1e-6 or l2 < 1e-6:
            output.append(vertex)
            continue
        u1 = (u1[0] / l1, u1[1] / l1)
        u2 = (u2[0] / l2, u2[1] / l2)
        dot = max(-1.0, min(1.0, u1[0] * u2[0] + u1[1] * u2[1]))
        angle = math.acos(dot)
        if angle < 1e-4 or abs(math.pi - angle) < 1e-4:
            output.append(vertex)
            continue
        tangent_distance = radius / math.tan(angle / 2.0)
        tangent_distance = min(tangent_distance, l1 * 0.45, l2 * 0.45)
        effective_radius = tangent_distance * math.tan(angle / 2.0)
        start = (vx + u1[0] * tangent_distance, vy + u1[1] * tangent_distance)
        end = (vx + u2[0] * tangent_distance, vy + u2[1] * tangent_distance)
        bisector = (u1[0] + u2[0], u1[1] + u2[1])
        bisector_len = math.hypot(*bisector)
        if bisector_len < 1e-6:
            output.append(vertex)
            continue
        bisector = (bisector[0] / bisector_len, bisector[1] / bisector_len)
        center_distance = effective_radius / math.sin(angle / 2.0)
        cx = vx + bisector[0] * center_distance
        cy = vy + bisector[1] * center_distance
        angle_start = math.atan2(start[1] - cy, start[0] - cx)
        angle_end = math.atan2(end[1] - cy, end[0] - cx)
        delta = (angle_end - angle_start + math.pi) % math.tau - math.pi
        for step in range(steps + 1):
            theta = angle_start + delta * (step / steps)
            output.append((cx + math.cos(theta) * effective_radius,
                           cy + math.sin(theta) * effective_radius))
    return output


def _star_points(cx: float, cy: float, radius: float, steps: int = 96) -> list[tuple[float, float]]:
    """Four-point sparkle: an astroid (cos^3 / sin^3)."""
    points = []
    for index in range(steps):
        theta = math.tau * index / steps
        points.append((cx + radius * math.cos(theta) ** 3,
                       cy + radius * math.sin(theta) ** 3))
    return points


def _fill_gradient(size: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    small = 64
    image = Image.new("RGB", (small, small))
    pixels = image.load()
    for y in range(small):
        colour = _lerp(top, bottom, y / max(1, small - 1))
        for x in range(small):
            pixels[x, y] = colour
    return image.resize((size, size), Image.Resampling.BICUBIC).convert("RGBA")


def _composite_mask(canvas: Image.Image, layer: Image.Image, mask: Image.Image) -> None:
    canvas.paste(layer, (0, 0), ImageChops.multiply(mask, layer.getchannel("A")))


def build_master() -> Image.Image:
    w = WORK
    background = _background(w)

    # Glyph geometry: a rounded play triangle, optically centred slightly right.
    triangle = [
        (0.385 * w, 0.285 * w),
        (0.385 * w, 0.715 * w),
        (0.735 * w, 0.500 * w),
    ]
    triangle_shape = _rounded_polygon(triangle, 0.072 * w, steps=24)
    glyph_mask = Image.new("L", (w, w), 0)
    ImageDraw.Draw(glyph_mask).polygon(triangle_shape, fill=255)

    # Drop shadow under the play glyph.
    shadow_mask = glyph_mask.filter(ImageFilter.GaussianBlur(0.018 * w))
    shadow = Image.new("RGBA", (w, w), (3, 8, 30, 100))
    shadow.putalpha(ImageChops.multiply(shadow_mask, Image.new("L", (w, w), 100)))
    shadow = ImageChops.offset(shadow, 0, int(0.024 * w))
    background = Image.alpha_composite(background, shadow)

    # Frosted white-to-ice gradient inside the glyph.
    glyph = _fill_gradient(w, (255, 255, 255), (176, 229, 255))
    _composite_mask(background, glyph, glyph_mask)

    # A thin glass edge on the top-left of the triangle.
    edge = Image.new("RGBA", (w, w), (0, 0, 0, 0))
    ImageDraw.Draw(edge).line(triangle_shape + [triangle_shape[0]],
                              fill=(255, 255, 255, 135),
                              width=int(0.0055 * w), joint="curve")
    _composite_mask(background, edge, glyph_mask)

    # Sparkle: one star in the upper-right, balancing the play glyph.
    for cx, cy, radius, glow_alpha in (
        (0.705 * w, 0.292 * w, 0.060 * w, 74),
    ):
        star_shape = _star_points(cx, cy, radius)
        star_mask = Image.new("L", (w, w), 0)
        ImageDraw.Draw(star_mask).polygon(star_shape, fill=255)
        glow_mask = star_mask.filter(ImageFilter.GaussianBlur(0.018 * w))
        glow = Image.new("RGBA", (w, w), (186, 230, 255, glow_alpha))
        glow.putalpha(ImageChops.multiply(glow_mask, Image.new("L", (w, w), glow_alpha)))
        background = Image.alpha_composite(background, glow)
        star_layer = Image.new("RGBA", (w, w), (255, 255, 255, 245))
        _composite_mask(background, star_layer, star_mask)

    # Soft glass sheen from the upper-left, clipped to the squircle below.
    background = Image.alpha_composite(
        background, _radial_light(w, 0.28, 0.17, 0.58, (255, 255, 255), 44)
    )

    mask = _squircle_mask(w, INSET, SQUIRCLE_EXPONENT)
    rounded = Image.new("RGBA", (w, w), (0, 0, 0, 0))
    rounded.paste(background, (0, 0), mask)

    return rounded.resize((SIZE, SIZE), Image.Resampling.LANCZOS)


def main() -> int:
    ASSETS.mkdir(parents=True, exist_ok=True)
    master = build_master()
    png_path = ASSETS / "icon.png"
    master.save(png_path)
    print(f"wrote {png_path} ({master.size[0]}x{master.size[1]})")

    ico_path = ASSETS / "icon.ico"
    master.save(ico_path, sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    print(f"wrote {ico_path}")

    if sys.platform == "darwin":
        icns_path = ASSETS / "icon.icns"
        with tempfile.TemporaryDirectory() as tmp:
            iconset = Path(tmp) / "icon.iconset"
            iconset.mkdir()
            for size in (16, 32, 64, 128, 256, 512):
                master.resize((size, size), Image.Resampling.LANCZOS).save(iconset / f"icon_{size}x{size}.png")
                master.resize((size * 2, size * 2), Image.Resampling.LANCZOS).save(
                    iconset / f"icon_{size}x{size}@2x.png")
            subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns_path)], check=True)
        print(f"wrote {icns_path}")
    else:
        print("skipped .icns (only generated on macOS)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

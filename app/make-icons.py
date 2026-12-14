#!/usr/bin/env python3
"""Generate Deck Android launcher icons, adaptive icon resources, splash PNGs, and Play Store assets.

Zero-dependency pure Python stdlib renderer: parses the geometric shapes in
deck/static/icon.svg and deck/static/icon-maskable.svg and renders them with
analytical signed-distance anti-aliasing and linear-light alpha compositing.
"""

from __future__ import annotations

import argparse
import math
import re
import struct
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass
from pathlib import Path

BG_HEX = "#1b1b1c"
BG_RGB = (0x1B, 0x1B, 0x1C)

LAUNCHER_SIZES = {
    "mdpi": 48,
    "hdpi": 72,
    "xhdpi": 96,
    "xxhdpi": 144,
    "xxxhdpi": 192,
}

FOREGROUND_SIZES = {
    "mdpi": 108,
    "hdpi": 162,
    "xhdpi": 216,
    "xxhdpi": 324,
    "xxxhdpi": 432,
}

SPLASH_SIZES = {
    "drawable": (480, 320),
    "drawable-land-mdpi": (480, 320),
    "drawable-land-hdpi": (800, 480),
    "drawable-land-xhdpi": (1280, 720),
    "drawable-land-xxhdpi": (1600, 960),
    "drawable-land-xxxhdpi": (1920, 1280),
    "drawable-port-mdpi": (320, 480),
    "drawable-port-hdpi": (480, 800),
    "drawable-port-xhdpi": (720, 1280),
    "drawable-port-xxhdpi": (960, 1600),
    "drawable-port-xxxhdpi": (1280, 1920),
}

ADAPTIVE_XML = """<?xml version="1.0" encoding="utf-8"?>
<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">
    <background android:drawable="@color/ic_launcher_background"/>
    <foreground android:drawable="@mipmap/ic_launcher_foreground"/>
</adaptive-icon>
"""

BACKGROUND_XML = f"""<?xml version="1.0" encoding="utf-8"?>
<resources>
    <color name="ic_launcher_background">{BG_HEX}</color>
</resources>
"""


def _srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(c: float) -> int:
    c = 0.0 if c <= 0.0 else (1.0 if c >= 1.0 else c)
    s = c * 12.92 if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055
    return int(round(s * 255.0))


SRGB_TO_LIN = [_srgb_to_linear(i / 255.0) for i in range(256)]


def parse_hex_color(value: str) -> tuple[float, float, float]:
    h = value.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return (SRGB_TO_LIN[r], SRGB_TO_LIN[g], SRGB_TO_LIN[b])


@dataclass(frozen=True)
class RectShape:
    x: float
    y: float
    w: float
    h: float
    rx: float
    color: tuple[float, float, float]

    def bounds(self) -> tuple[float, float, float, float]:
        return (self.x, self.y, self.x + self.w, self.y + self.h)

    def sdf(self, px: float, py: float) -> float:
        hx = self.w * 0.5
        hy = self.h * 0.5
        r = min(self.rx, hx, hy)
        dx = abs(px - (self.x + hx)) - (hx - r)
        dy = abs(py - (self.y + hy)) - (hy - r)
        return math.hypot(max(dx, 0.0), max(dy, 0.0)) + min(max(dx, dy), 0.0) - r


@dataclass(frozen=True)
class CircleShape:
    cx: float
    cy: float
    r: float
    color: tuple[float, float, float]

    def bounds(self) -> tuple[float, float, float, float]:
        return (self.cx - self.r, self.cy - self.r, self.cx + self.r, self.cy + self.r)

    def sdf(self, px: float, py: float) -> float:
        return math.hypot(px - self.cx, py - self.cy) - self.r


Shape = RectShape | CircleShape


def _parse_transform(spec: str) -> tuple[float, float, float, float]:
    """Parse SVG translate/scale transform list into (sx, sy, tx, ty)."""
    sx, sy, tx, ty = 1.0, 1.0, 0.0, 0.0
    for fn, args_str in re.findall(r"(\w+)\s*\(([^)]*)\)", spec):
        nums = [float(v) for v in re.split(r"[\s,]+", args_str.strip()) if v]
        if fn == "translate":
            dx = nums[0]
            dy = nums[1] if len(nums) > 1 else 0.0
            tx += sx * dx
            ty += sy * dy
        elif fn == "scale":
            kx = nums[0]
            ky = nums[1] if len(nums) > 1 else kx
            sx *= kx
            sy *= ky
    return (sx, sy, tx, ty)


def _compose(outer: tuple[float, float, float, float], inner: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    osx, osy, otx, oty = outer
    isx, isy, itx, ity = inner
    return (osx * isx, osy * isy, otx + osx * itx, oty + osy * ity)


def parse_svg_shapes(svg_path: Path) -> tuple[float, float, list[Shape]]:
    root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
    vb = [float(v) for v in root.attrib.get("viewBox", "0 0 128 128").split()]
    vw, vh = vb[2], vb[3]
    shapes: list[Shape] = []

    def walk(elem: ET.Element, xform: tuple[float, float, float, float]) -> None:
        if "transform" in elem.attrib:
            xform = _compose(xform, _parse_transform(elem.attrib["transform"]))
        sx, sy, tx, ty = xform
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag == "rect":
            x = float(elem.attrib.get("x", 0.0)) * sx + tx
            y = float(elem.attrib.get("y", 0.0)) * sy + ty
            w = float(elem.attrib["width"]) * sx
            h = float(elem.attrib["height"]) * sy
            rx = float(elem.attrib.get("rx", 0.0)) * min(sx, sy)
            color = parse_hex_color(elem.attrib["fill"])
            shapes.append(RectShape(x, y, w, h, rx, color))
        elif tag == "circle":
            cx = float(elem.attrib["cx"]) * sx + tx
            cy = float(elem.attrib["cy"]) * sy + ty
            r = float(elem.attrib["r"]) * min(sx, sy)
            color = parse_hex_color(elem.attrib["fill"])
            shapes.append(CircleShape(cx, cy, r, color))
        for child in elem:
            walk(child, xform)

    walk(root, (1.0, 1.0, 0.0, 0.0))
    return vw, vh, shapes


def scale_shapes(shapes: list[Shape], factor: float, cx: float = 64.0, cy: float = 64.0) -> list[Shape]:
    out: list[Shape] = []
    for s in shapes:
        if isinstance(s, RectShape):
            out.append(RectShape(
                (s.x - cx) * factor + cx,
                (s.y - cy) * factor + cy,
                s.w * factor,
                s.h * factor,
                s.rx * factor,
                s.color,
            ))
        else:
            out.append(CircleShape(
                (s.cx - cx) * factor + cx,
                (s.cy - cy) * factor + cy,
                s.r * factor,
                s.color,
            ))
    return out


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag)
    crc = zlib.crc32(payload, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def write_png(path: Path, width: int, height: int, rows: list[bytes], rgba: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    color_type = 6 if rgba else 2
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    raw = b"".join(rows)
    idat = zlib.compress(raw, level=6)
    data = b"".join([
        b"\x89PNG\r\n\x1a\n",
        _png_chunk(b"IHDR", ihdr),
        _png_chunk(b"IDAT", idat),
        _png_chunk(b"IEND", b""),
    ])
    path.write_bytes(data)


def render_scene(
    width: int,
    height: int,
    shapes: list[Shape],
    view_size: float = 128.0,
    box_size: float | None = None,
    bg_rgb: tuple[int, int, int] | None = None,
    rgba: bool = True,
) -> list[bytes]:
    """Render shapes centered on canvas of (width, height).

    Only evaluates SDFs inside the combined shape bounding box; scanlines outside
    the bounding box reuse a single prebuilt background row.
    """
    side = float(min(width, height)) if box_size is None else box_size
    scale = side / view_size
    ox = (width - side) * 0.5
    oy = (height - side) * 0.5

    if bg_rgb is None:
        bg_lin = (0.0, 0.0, 0.0)
        bg_alpha = 0.0
        bg_pixel = bytes((0, 0, 0, 0))
    else:
        bg_lin = (SRGB_TO_LIN[bg_rgb[0]], SRGB_TO_LIN[bg_rgb[1]], SRGB_TO_LIN[bg_rgb[2]])
        bg_alpha = 1.0
        bg_pixel = bytes((*bg_rgb, 255)) if rgba else bytes(bg_rgb)

    bg_row = b"\x00" + bg_pixel * width

    if not shapes:
        return [bg_row] * height

    min_x = min(s.bounds()[0] for s in shapes)
    min_y = min(s.bounds()[1] for s in shapes)
    max_x = max(s.bounds()[2] for s in shapes)
    max_y = max(s.bounds()[3] for s in shapes)

    x0 = max(0, int(math.floor(ox + min_x * scale - 2.0)))
    y0 = max(0, int(math.floor(oy + min_y * scale - 2.0)))
    x1 = min(width, int(math.ceil(ox + max_x * scale + 2.0)))
    y1 = min(height, int(math.ceil(oy + max_y * scale + 2.0)))

    shape_boxes = []
    for s in shapes:
        bx0, by0, bx1, by1 = s.bounds()
        shape_boxes.append((
            s,
            ox + bx0 * scale - 1.5,
            oy + by0 * scale - 1.5,
            ox + bx1 * scale + 1.5,
            oy + by1 * scale + 1.5,
        ))

    left_pad = bg_pixel * x0
    right_pad = bg_pixel * (width - x1)
    inv_scale = 1.0 / scale
    rows: list[bytes] = []

    for py in range(height):
        if py < y0 or py >= y1:
            rows.append(bg_row)
            continue
        sy = (py + 0.5 - oy) * inv_scale
        active = [s for s, sx0, sy0, sx1, sy1 in shape_boxes if sy0 <= py + 0.5 <= sy1]
        if not active:
            rows.append(bg_row)
            continue
        buf = bytearray()
        buf.append(0)
        buf.extend(left_pad)
        for px in range(x0, x1):
            sx = (px + 0.5 - ox) * inv_scale
            pr, pg, pb = bg_lin[0] * bg_alpha, bg_lin[1] * bg_alpha, bg_lin[2] * bg_alpha
            pa = bg_alpha
            for s in active:
                cov = 0.5 - s.sdf(sx, sy) * scale
                if cov <= 0.0:
                    continue
                if cov > 1.0:
                    cov = 1.0
                sr, sg, sb = s.color
                inv = 1.0 - cov
                pr = sr * cov + pr * inv
                pg = sg * cov + pg * inv
                pb = sb * cov + pb * inv
                pa = cov + pa * inv
            if pa > 0.0 and pa < 1.0:
                inv_a = 1.0 / pa
                r = _linear_to_srgb(pr * inv_a)
                g = _linear_to_srgb(pg * inv_a)
                b = _linear_to_srgb(pb * inv_a)
            else:
                r = _linear_to_srgb(pr)
                g = _linear_to_srgb(pg)
                b = _linear_to_srgb(pb)
            buf.append(r)
            buf.append(g)
            buf.append(b)
            if rgba:
                buf.append(int(round(pa * 255.0)))
        buf.extend(right_pad)
        rows.append(bytes(buf))
    return rows


def generate(res_dir: Path, play_assets_dir: Path | None = None) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    static_dir = repo_root / "deck" / "static"
    vw, vh, icon_shapes = parse_svg_shapes(static_dir / "icon.svg")
    _, _, maskable_shapes = parse_svg_shapes(static_dir / "icon-maskable.svg")
    assert vw == vh == 128.0

    # First element in icon.svg is the rounded badge; remaining are the Stack cards + LED.
    stack_shapes = icon_shapes[1:]
    # Launcher legacy icon (subtle 4% inset so rounded corners stay crisp).
    launcher_shapes = scale_shapes(icon_shapes, 0.92)
    # Round legacy icon (circular #141414 background + maskable inner cards).
    round_bg = CircleShape(64.0, 64.0, 64.0 * 0.92, icon_shapes[0].color)
    round_shapes = [round_bg, *scale_shapes(maskable_shapes[1:], 0.92)]
    # Adaptive foreground (transparent background, cards scaled to 0.70 inside 66dp safe zone).
    foreground_shapes = scale_shapes(stack_shapes, 0.70)

    for density, size in LAUNCHER_SIZES.items():
        d = res_dir / f"mipmap-{density}"
        write_png(d / "ic_launcher.png", size, size, render_scene(size, size, launcher_shapes, rgba=True), rgba=True)
        write_png(d / "ic_launcher_round.png", size, size, render_scene(size, size, round_shapes, rgba=True), rgba=True)

    for density, size in FOREGROUND_SIZES.items():
        d = res_dir / f"mipmap-{density}"
        write_png(d / "ic_launcher_foreground.png", size, size, render_scene(size, size, foreground_shapes, rgba=True), rgba=True)

    anydpi = res_dir / "mipmap-anydpi-v26"
    anydpi.mkdir(parents=True, exist_ok=True)
    (anydpi / "ic_launcher.xml").write_text(ADAPTIVE_XML, encoding="utf-8")
    (anydpi / "ic_launcher_round.xml").write_text(ADAPTIVE_XML, encoding="utf-8")

    values = res_dir / "values"
    values.mkdir(parents=True, exist_ok=True)
    (values / "ic_launcher_background.xml").write_text(BACKGROUND_XML, encoding="utf-8")

    for folder, (w, h) in SPLASH_SIZES.items():
        mark_size = round(min(w, h) * 0.28)
        rows = render_scene(w, h, icon_shapes, box_size=float(mark_size), bg_rgb=BG_RGB, rgba=False)
        write_png(res_dir / folder / "splash.png", w, h, rows, rgba=False)

    if play_assets_dir is not None:
        play_assets_dir.mkdir(parents=True, exist_ok=True)
        icon512 = render_scene(512, 512, maskable_shapes, bg_rgb=(0x14, 0x14, 0x14), rgba=True)
        write_png(play_assets_dir / "play-icon-512.png", 512, 512, icon512, rgba=True)

        feat_rows = render_scene(1024, 500, icon_shapes, box_size=260.0, bg_rgb=BG_RGB, rgba=False)
        write_png(play_assets_dir / "play-feature-1024x500.png", 1024, 500, feat_rows, rgba=False)


def main() -> None:
    app_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Generate Deck Android icons, splash screens, and Play assets.")
    parser.add_argument("--res", type=Path, default=app_dir / "android" / "app" / "src" / "main" / "res",
                        help="Android res directory (default: app/android/app/src/main/res)")
    parser.add_argument("--play-assets", type=Path, default=None,
                        help="Optional output directory for Play Console 512x512 icon and 1024x500 feature graphic")
    args = parser.parse_args()
    generate(args.res, args.play_assets)


if __name__ == "__main__":
    main()

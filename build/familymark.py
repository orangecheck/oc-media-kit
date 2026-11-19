#!/usr/bin/env python3
"""
familymark.py: dist/orangecheck-mark/, orangecheck's own mark in the kit.

The check is drawn in @orangecheck/mark, never here. This takes the package
tarball pinned in build/familymark.lock.json (refused unless its integrity
matches), copies its SVGs, PNGs and favicon set as they are, and draws the
artwork a kit adds from the package's own geometry:

  - the pixel mark (the ochk.app design's: 32x20 cells) at whole pixels per cell,
    so no edge is ever a blend;
  - the smooth mark, supersampled from the package's polygons.

build.py runs it and indexes it in manifest.json under "family_mark".
Alone (no cairosvg needed):

    python3 build/familymark.py                  # the pinned version
    python3 build/familymark.py --tarball X.tgz  # a preview from `npm pack`;
                                                 # manifest.json is not touched
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw

REPO = Path(__file__).resolve().parent.parent
LOCK = Path(__file__).resolve().parent / "familymark.lock.json"
REGISTRY = "https://registry.npmjs.org/@orangecheck/mark/-/"
INK = (10, 10, 10)  # #0A0A0A
# Supersampling for the smooth mark: drawn this many times larger, then reduced.
SS = 8


def tarball(lock: dict) -> bytes:
    """The pinned package tarball, refused unless it is byte for byte the one the lock names."""
    url = lock["tarball"]
    if not url.startswith(REGISTRY):
        sys.exit(f"familymark: the lock's tarball must be on {REGISTRY}, not {url}")
    with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310 (checked above: the npm registry)
        data = r.read()
    algo, want = lock["integrity"].split("-", 1)
    got = base64.b64encode(hashlib.new(algo, data).digest()).decode()
    if got != want:
        sys.exit(f"familymark: {url} is not the pinned tarball ({algo} {got} != {want})")
    return data


def unpack(data: bytes) -> dict[str, bytes]:
    """The tarball's files under package/assets/, by their path below it. Nothing is written to disk."""
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile() or not m.name.startswith("package/assets/"):
                continue
            rel = m.name[len("package/assets/"):]
            if rel.startswith("/") or ".." in Path(rel).parts:
                sys.exit(f"familymark: refusing a path outside assets/: {m.name}")
            f = tf.extractfile(m)
            assert f is not None
            out[rel] = f.read()
    return out


FILL = re.compile(r'<g fill="(#[0-9A-Fa-f]{6})"(?: fill-opacity="[^"]*")?>(.*?)</g>', re.S)
RECT = re.compile(r'<rect x="(\d+)" y="(\d+)" width="(\d+)" height="1"/>')
POLY = re.compile(r'<polygon points="([^"]+)" fill="(#[0-9A-Fa-f]{6})"/>')
VIEWBOX = re.compile(r'viewBox="0 0 (\d+) (\d+)"')


def pixel_cells(svg: str) -> tuple[tuple[int, int], list[tuple[str, int, int, int]]]:
    """The pixel mark's grid size and its runs (fill, x, y, length), read from the package's SVG."""
    vb = VIEWBOX.search(svg)
    assert vb, "pixel SVG has no viewBox"
    runs = [(fill, int(x), int(y), int(w)) for fill, body in FILL.findall(svg) for x, y, w in RECT.findall(body)]
    assert runs, "pixel SVG has no cells"
    return (int(vb.group(1)), int(vb.group(2))), runs


def point(p: str) -> tuple[float, float]:
    x, y = p.split(",")
    return float(x), float(y)


def smooth_faces(svg: str) -> tuple[tuple[int, int], list[tuple[str, list[tuple[float, float]]]]]:
    """The smooth mark's box and its faces (fill, points), read from the package's SVG."""
    vb = VIEWBOX.search(svg)
    assert vb, "SVG has no viewBox"
    faces = [(fill, [point(p) for p in pts.split()]) for pts, fill in POLY.findall(svg)]
    assert len(faces) == 3, "smooth SVG should hold three faces"
    return (int(vb.group(1)), int(vb.group(2))), faces


def draw_pixel(size: tuple[int, int], grid: tuple[int, int], runs, scale: int) -> Image.Image:
    """The pixel mark at `scale` px per cell, centred on an ink canvas of `size` (a whole-pixel offset)."""
    w, h = size
    img = Image.new("RGB", size, INK)
    ox, oy = (w - grid[0] * scale) // 2, (h - grid[1] * scale) // 2
    d = ImageDraw.Draw(img)
    for fill, x, y, n in runs:
        d.rectangle([ox + x * scale, oy + y * scale, ox + (x + n) * scale - 1, oy + (y + 1) * scale - 1], fill=fill)
    return img


def draw_smooth(size: tuple[int, int], box: tuple[int, int], faces, mark_w: int) -> Image.Image:
    """The smooth mark `mark_w` px wide, centred on an ink canvas of `size`, supersampled."""
    w, h = size
    big = Image.new("RGB", (w * SS, h * SS), INK)
    k = mark_w * SS / box[0]
    ox, oy = (w * SS - box[0] * k) / 2, (h * SS - box[1] * k) / 2
    d = ImageDraw.Draw(big)
    for fill, pts in faces:
        d.polygon([(ox + x * k, oy + y * k) for x, y in pts], fill=fill)
    return big.resize(size, Image.Resampling.LANCZOS)


# The artwork a kit adds: (file, canvas, how, size). Pixel scales are whole px per cell, so every edge stays hard.
ARTWORK = [
    ("avatar-pixel-480x480.png", (480, 480), "pixel", 10),
    ("avatar-pixel-960x960.png", (960, 960), "pixel", 20),
    ("avatar-smooth-480x480.png", (480, 480), "smooth", 320),
    ("og-pixel-1200x630.png", (1200, 630), "pixel", 12),
    ("og-smooth-1200x630.png", (1200, 630), "smooth", 480),
    ("banner-pixel-1500x500.png", (1500, 500), "pixel", 9),
]


def build(out: Path, data: bytes, package: str) -> dict:
    """Writes out/ from the package tarball and returns its manifest entry."""
    files = unpack(data)
    if out.exists():
        shutil.rmtree(out)
    entry: dict = {
        "package": package,
        "source": "https://ochk.io/docs/integration/sign-in-button",
        "svg": {},
        "png": {},
        "favicon": {},
        "artwork": {},
    }
    for rel, blob in sorted(files.items()):
        top, _, name = rel.partition("/")
        if top not in ("svg", "png", "favicon") or not name:
            continue
        dest = out / top / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)
        entry[top][name] = str(dest.relative_to(REPO))

    grid, runs = pixel_cells(files["svg/orangecheck-mark-pixel-brand.svg"].decode())
    box, faces = smooth_faces(files["svg/orangecheck-mark-brand.svg"].decode())
    (out / "artwork").mkdir(parents=True, exist_ok=True)
    for name, size, how, n in ARTWORK:
        img = draw_pixel(size, grid, runs, n) if how == "pixel" else draw_smooth(size, box, faces, n)
        dest = out / "artwork" / name
        img.save(dest, optimize=True)
        entry["artwork"][name] = str(dest.relative_to(REPO))
    return entry


def build_pinned(out: Path) -> dict:
    """The kit's entry for the version the lock pins."""
    lock = json.loads(LOCK.read_text())
    return build(out, tarball(lock), f"{lock['package']}@{lock['version']}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tarball", type=Path, help="build a preview from a local `npm pack` file; manifest.json is not touched")
    args = ap.parse_args()
    out = REPO / "dist" / "orangecheck-mark"
    if args.tarball:
        entry = build(out, args.tarball.read_bytes(), f"preview of {args.tarball.name}")
    else:
        entry = build_pinned(out)
        manifest_path = REPO / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["family_mark"] = entry
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    n = sum(len(entry[k]) for k in ("svg", "png", "favicon", "artwork"))
    print(f"family mark: {entry['package']}, {n} files in dist/orangecheck-mark/")


if __name__ == "__main__":
    main()

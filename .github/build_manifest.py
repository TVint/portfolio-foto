#!/usr/bin/env python3
"""
NICOLA VIANELLO — FOLDER-DRIVEN PHOTOGRAPHY MANIFEST BUILDER
Lives cleanly inside .github/build_manifest.py to keep the project root clutter-free.
Reads FOTO/<CATEGORIA>/*, updates THUMBS/<CATEGORIA>/*, and writes ONLY photos-data.js.
"""
import os
import re
import sys
import json
import time
import shutil
import subprocess
from pathlib import Path
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

SCRIPT_DIR = Path(__file__).resolve().parent.parent
FOTO_DIR = SCRIPT_DIR / "FOTO"
THUMBS_DIR = SCRIPT_DIR / "THUMBS"
OUTPUT_JS = SCRIPT_DIR / "photos-data.js"
INDEX_HTML = SCRIPT_DIR / "index.html"

VALID_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
PREFERRED_CAT_ORDER = ["NATURA", "PARTY", "SOGGETTI", "ANIMALI", "ASTRATTO", "SPORT", "ARCHITETTURA"]

STOCKS = [
    "KODAK PORTRA 400 // 35MM",
    "ILFORD HP5 PLUS 400 // 35MM",
    "FUJIFILM PRO NEG. HI // 35MM EQ",
    "KODAK TRI-X 400 // 35MM",
    "CINESTILL 800T // 35MM",
]
LENSES = ["35MM F/1.4", "50MM F/1.2", "28MM F/2.0", "85MM F/1.8", "35MM F/2.0"]
SHUTTERS = ["1/500s", "1/250s", "1/1000s", "1/125s", "1/2000s"]
ISOS = ["ISO 400", "ISO 800", "ISO 1600", "ISO 160", "ISO 3200"]


def inspect_image(filepath: Path):
    try:
        from PIL import Image, ImageOps
        with Image.open(filepath) as im:
            im_t = ImageOps.exif_transpose(im)
            return im_t.size
    except Exception:
        pass

    if shutil.which("sips"):
        try:
            out = subprocess.check_output(
                ["sips", "-g", "pixelWidth", "-g", "pixelHeight", "-g", "orientation", str(filepath)],
                text=True,
                stderr=subprocess.DEVNULL,
            )
            w, h, orient = 1500, 1000, 1
            for line in out.splitlines():
                if "pixelWidth:" in line:
                    w = int(line.split(":")[1].strip())
                elif "pixelHeight:" in line:
                    h = int(line.split(":")[1].strip())
                elif "orientation:" in line:
                    try:
                        orient = int(line.split(":")[1].strip())
                    except ValueError:
                        orient = 1
            if orient in (5, 6, 7, 8):
                w, h = h, w
            return w, h
        except Exception:
            pass

    return 1500, 1000


def classify_orientation(w: int, h: int) -> str:
    if not h:
        return "landscape"
    ratio = w / h
    if ratio >= 1.85:
        return "panoramic"
    if ratio > 1.05:
        return "landscape"
    if ratio < 0.95:
        return "portrait"
    return "square"


def ensure_thumbnail(job):
    src_path, thumb_path, force = job
    thumb_path.parent.mkdir(parents=True, exist_ok=True)
    needs_build = (
        force
        or not thumb_path.exists()
        or src_path.stat().st_mtime > thumb_path.stat().st_mtime + 0.5
    )
    if not needs_build:
        return False

    try:
        from PIL import Image, ImageOps
        with Image.open(src_path) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            im.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
            im.save(thumb_path, format="JPEG", quality=82, optimize=True)
            return True
    except Exception:
        pass

    if shutil.which("sips"):
        subprocess.run(
            ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "82", "-Z", "1200", str(src_path), "--out", str(thumb_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return True

    shutil.copy2(src_path, thumb_path)
    return True


def load_existing_from_js():
    if not OUTPUT_JS.exists():
        return []
    try:
        raw = OUTPUT_JS.read_text(encoding="utf-8")
        m = re.search(r"window\.PHOTOS_MANIFEST\s*=\s*(\[.*\])\s*;", raw, re.DOTALL)
        if m:
            return json.loads(m.group(1))
    except Exception:
        pass
    return []


def scan_foto_tree():
    FOTO_DIR.mkdir(parents=True, exist_ok=True)
    for item in sorted(FOTO_DIR.iterdir()):
        if item.is_file() and not item.name.startswith(".") and item.suffix.lower() in VALID_EXTS:
            varie_dir = FOTO_DIR / "VARIE"
            varie_dir.mkdir(exist_ok=True)
            shutil.move(str(item), str(varie_dir / item.name))

    raw_cats = [d.name for d in FOTO_DIR.iterdir() if d.is_dir() and not d.name.startswith(".")]
    pref_map = {c.upper(): i for i, c in enumerate(PREFERRED_CAT_ORDER)}
    ordered_cats = sorted(
        raw_cats,
        key=lambda c: (0, pref_map[c.upper()]) if c.upper() in pref_map else (1, c.upper()),
    )

    discovered = []
    for cat in ordered_cats:
        cat_dir = FOTO_DIR / cat
        files = sorted(
            f.name for f in cat_dir.iterdir()
            if f.is_file() and not f.name.startswith(".") and f.suffix.lower() in VALID_EXTS
        )
        for fn in files:
            discovered.append((cat.upper(), fn, cat_dir / fn, cat))

    return [c.upper() for c in ordered_cats], discovered


def build_manifest():
    existing_photos = load_existing_from_js()
    prev_by_key = {(p.get("category", "").upper(), p.get("filename")): p for p in existing_photos if p.get("filename")}
    prev_by_fn = {p.get("filename"): p for p in existing_photos if p.get("filename")}
    prev_order_rank = {p.get("filename"): idx for idx, p in enumerate(existing_photos) if p.get("filename")}

    categories, discovered = scan_foto_tree()
    discovered_sorted = sorted(
        discovered,
        key=lambda item: (0, prev_order_rank[item[1]]) if item[1] in prev_order_rank else (1, item[0], item[1].lower()),
    )

    thumb_jobs = []
    valid_thumb_paths = set()
    entries = []

    for idx, (cat_upper, fn, src_path, raw_cat_folder) in enumerate(discovered_sorted, start=1):
        prev = prev_by_key.get((cat_upper, fn)) or prev_by_fn.get(fn) or {}
        w, h = inspect_image(src_path)
        ratio = round(w / h, 4) if h else 1.5
        orient = classify_orientation(w, h)
        dim_changed = (prev.get("width") != w or prev.get("height") != h or prev.get("orientation") != orient)

        thumb_abs = SCRIPT_DIR / "THUMBS" / raw_cat_folder / fn
        valid_thumb_paths.add(thumb_abs.resolve())
        thumb_jobs.append((src_path, thumb_abs, dim_changed))

        mtime_v = int(src_path.stat().st_mtime)
        h_seed = sum(ord(c) for c in fn) + idx
        entries.append({
            "index": idx,
            "id": f"#{idx:03d}",
            "frame": f"FRM // {idx:03d}",
            "filename": fn,
            "src": f"FOTO/{raw_cat_folder}/{fn}?v={mtime_v}",
            "thumb": f"THUMBS/{raw_cat_folder}/{fn}?v={mtime_v}",
            "width": w,
            "height": h,
            "aspectRatio": ratio,
            "orientation": orient,
            "category": cat_upper,
            "stock": prev.get("stock") or STOCKS[h_seed % len(STOCKS)],
            "lens": prev.get("lens") or LENSES[h_seed % len(LENSES)],
            "shutter": prev.get("shutter") or SHUTTERS[h_seed % len(SHUTTERS)],
            "iso": prev.get("iso") or ISOS[h_seed % len(ISOS)],
            "luminance": prev.get("luminance", 0.5),
            "title": prev.get("title", ""),
        })

    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=8) as ex:
        regen_flags = list(ex.map(ensure_thumbnail, thumb_jobs))
    regen_count = sum(1 for x in regen_flags if x)

    removed_thumbs = 0
    for root, _, files in os.walk(THUMBS_DIR, topdown=False):
        root_p = Path(root)
        for f in files:
            fp = (root_p / f).resolve()
            if fp not in valid_thumb_paths:
                try:
                    fp.unlink()
                    removed_thumbs += 1
                except Exception:
                    pass
        if root_p != THUMBS_DIR and not any(root_p.iterdir()):
            try:
                root_p.rmdir()
            except Exception:
                pass

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    js_content = (
        f"/**\n"
        f" * NICOLA VIANELLO — PHOTOGRAPHIC ARCHIVE MANIFEST (AUTO-GENERATED FROM FOTO/<CATEGORIA>/)\n"
        f" * Total Frames: {len(entries)} | Categories: {', '.join(categories)}\n"
        f" * Last Updated: {now_str}\n"
        f" */\n"
        f"window.PHOTOS_CATEGORIES = {json.dumps(categories, ensure_ascii=False)};\n"
        f"window.PHOTOS_MANIFEST = {json.dumps(entries, ensure_ascii=False, indent=2)};\n"
    )
    OUTPUT_JS.write_text(js_content, encoding="utf-8")

    # Auto-bust photos-data.js cache & update static frame count in index.html
    if INDEX_HTML.exists():
        html = INDEX_HTML.read_text(encoding="utf-8")
        ts = int(time.time())
        tot = len(entries)
        pad_tot = f"{tot:03d}"
        html = re.sub(r'src="photos-data\.js(?:\?v=[^"]*)?"', f'src="photos-data.js?v={ts}"', html)
        html = re.sub(r'ROLL_01—\d+', f'ROLL_01—{pad_tot}', html)
        INDEX_HTML.write_text(html, encoding="utf-8")

    print(f"[{now_str}] Sincronizzato: {len(entries)} foto in {len(categories)} cartelle | {regen_count} provini aggiornati, {removed_thumbs} rimossi.")


if __name__ == "__main__":
    build_manifest()

#!/usr/bin/env python3
"""
NICOLA VIANELLO — FOLDER-DRIVEN PHOTOGRAPHY MANIFEST BUILDER (ZERO-ADMIN)
Each subfolder inside FOTO/ represents a Category (e.g. FOTO/NATURA/, FOTO/ARCHITETTURA/).
- Adding/removing/renaming a folder inside FOTO/ automatically updates categories.
- Adding/moving/cropping/deleting photos inside FOTO/<CATEGORIA>/ automatically:
  1. Updates category assignment, real pixel dimensions & orientation
  2. Generates/updates 1200px web thumbnails in THUMBS/<CATEGORIA>/ (macOS sips or Pillow)
  3. Cleans up orphan thumbnails from moved/deleted photos
  4. Writes photos-data.js and photos-db.json with cache-busting timestamps

Usage:
  python3 build_manifest.py           # Run one-shot sync
  python3 build_manifest.py --watch   # Live folder watcher (auto-updates on Finder changes)
"""
import os
import sys
import json
import time
import shutil
import subprocess
from pathlib import Path
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

SCRIPT_DIR = Path(__file__).resolve().parent
FOTO_DIR = SCRIPT_DIR / "FOTO"
THUMBS_DIR = SCRIPT_DIR / "THUMBS"
DB_JSON = SCRIPT_DIR / "photos-db.json"
OUTPUT_JS = SCRIPT_DIR / "photos-data.js"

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
    """Read real oriented pixel dimensions via Pillow (Linux/macOS) or macOS sips."""
    try:
        from PIL import Image, ImageOps
        with Image.open(filepath) as im:
            im_t = ImageOps.exif_transpose(im)
            w, h = im_t.size
            return w, h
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
    """Generate/update web-optimized 1200px thumbnail via Pillow or macOS sips."""
    src_path, thumb_path, force = job
    thumb_path.parent.mkdir(parents=True, exist_ok=True)

    needs_build = (
        force
        or not thumb_path.exists()
        or src_path.stat().st_mtime > thumb_path.stat().st_mtime + 0.5
    )
    if not needs_build:
        return False

    # Try Pillow first (works on GitHub Actions Linux + macOS if installed)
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

    # Fallback to native macOS sips
    if shutil.which("sips"):
        subprocess.run(
            ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "82", "-Z", "1200", str(src_path), "--out", str(thumb_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return True

    # Last-resort copy
    shutil.copy2(src_path, thumb_path)
    return True


def scan_foto_tree():
    """Return (ordered_categories, list_of_(category, filename, Path))."""
    FOTO_DIR.mkdir(parents=True, exist_ok=True)

    # Also auto-rescue any loose photo dropped directly into FOTO/ root into FOTO/VARIE/
    for item in sorted(FOTO_DIR.iterdir()):
        if item.is_file() and not item.name.startswith(".") and item.suffix.lower() in VALID_EXTS:
            varie_dir = FOTO_DIR / "VARIE"
            varie_dir.mkdir(exist_ok=True)
            shutil.move(str(item), str(varie_dir / item.name))

    raw_cats = [
        d.name for d in FOTO_DIR.iterdir()
        if d.is_dir() and not d.name.startswith(".")
    ]

    # Sort keeping preferred order first, then any new folders alphabetically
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
    existing_photos = []
    if DB_JSON.exists():
        try:
            with open(DB_JSON, "r", encoding="utf-8") as f:
                db = json.load(f)
                existing_photos = db.get("photos", [])
        except Exception:
            existing_photos = []

    # Map existing metadata by filename (and category+filename) to preserve custom order & EXIF notes
    prev_by_key = {(p.get("category", "").upper(), p.get("filename")): p for p in existing_photos if p.get("filename")}
    prev_by_fn = {p.get("filename"): p for p in existing_photos if p.get("filename")}
    prev_order_rank = {p.get("filename"): idx for idx, p in enumerate(existing_photos) if p.get("filename")}

    categories, discovered = scan_foto_tree()

    # Keep previous curatorial sequence for existing files; append brand-new files at the end
    discovered_sorted = sorted(
        discovered,
        key=lambda item: (0, prev_order_rank[item[1]]) if item[1] in prev_order_rank else (1, item[0], item[1].lower()),
    )

    thumb_jobs = []
    valid_thumb_paths = set()
    entries_temp = []

    for idx, (cat_upper, fn, src_path, raw_cat_folder) in enumerate(discovered_sorted, start=1):
        prev = prev_by_key.get((cat_upper, fn)) or prev_by_fn.get(fn) or {}
        w, h = inspect_image(src_path)
        ratio = round(w / h, 4) if h else 1.5
        orient = classify_orientation(w, h)
        dim_changed = (prev.get("width") != w or prev.get("height") != h or prev.get("orientation") != orient)

        thumb_rel_File = Path("THUMBS") / raw_cat_folder / fn
        thumb_abs = SCRIPT_DIR / thumb_rel_File
        valid_thumb_paths.add(thumb_abs.resolve())
        thumb_jobs.append((src_path, thumb_abs, dim_changed))

        mtime_v = int(src_path.stat().st_mtime)
        src_rel = f"FOTO/{raw_cat_folder}/{fn}?v={mtime_v}"
        thumb_rel = f"THUMBS/{raw_cat_folder}/{fn}?v={mtime_v}"

        h_seed = sum(ord(c) for c in fn) + idx
        entries_temp.append({
            "index": idx,
            "id": f"#{idx:03d}",
            "frame": f"FRM // {idx:03d}",
            "filename": fn,
            "src": src_rel,
            "thumb": thumb_rel,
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

    # Generate/update thumbnails in parallel
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=8) as ex:
        regen_flags = list(ex.map(ensure_thumbnail, thumb_jobs))
    regen_count = sum(1 for x in regen_flags if x)

    # Clean up orphan thumbnails & empty removed category folders in THUMBS/
    removed_thumbs = 0
    for root, dirs, files in os.walk(THUMBS_DIR, topdown=False):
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
    payload = {
        "updatedAt": now_str,
        "categories": categories,
        "photos": entries_temp,
    }

    with open(DB_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    js_content = (
        f"/**\n"
        f" * NICOLA VIANELLO — PHOTOGRAPHIC ARCHIVE MANIFEST (AUTO-GENERATED FROM FOTO/<CATEGORIA>/)\n"
        f" * Total Frames: {len(entries_temp)} | Categories: {', '.join(categories)}\n"
        f" * Last Updated: {now_str}\n"
        f" */\n"
        f"window.PHOTOS_CATEGORIES = {json.dumps(categories, ensure_ascii=False)};\n"
        f"window.PHOTOS_MANIFEST = {json.dumps(entries_temp, ensure_ascii=False, indent=2)};\n"
    )
    with open(OUTPUT_JS, "w", encoding="utf-8") as f:
        f.write(js_content)

    print(
        f"[{now_str}] Sincronizzato: {len(entries_temp)} foto in {len(categories)} cartelle "
        f"({', '.join(categories)}) | {regen_count} provini rigenerati, {removed_thumbs} obsoleti rimossi."
    )
    return payload


def snapshot_tree_signature():
    """Fast filesystem signature of FOTO/ to detect any added/moved/edited/deleted photo or folder."""
    if not FOTO_DIR.exists():
        return ()
    sig = []
    for root, dirs, files in os.walk(FOTO_DIR):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        rel_root = os.path.relpath(root, FOTO_DIR)
        sig.append(("D", rel_root))
        for f in sorted(files):
            if f.startswith("."):
                continue
            fp = os.path.join(root, f)
            try:
                st = os.stat(fp)
                sig.append(("F", rel_root, f, int(st.st_mtime), st.st_size))
            except OSError:
                pass
    return tuple(sig)


def watch_loop(interval=2.0):
    print("=================================================================")
    print(" AUTO-WATCH ATTIVO SU FOTO/<CATEGORIA>/")
    print(" Aggiungi, sposta, ritaglia o elimina foto/cartelle nel Finder:")
    print(" il portfolio si aggiorna da solo in tempo reale! (Ctrl+C per uscire)")
    print("=================================================================")
    build_manifest()
    last_sig = snapshot_tree_signature()
    try:
        while True:
            time.sleep(interval)
            cur_sig = snapshot_tree_signature()
            if cur_sig != last_sig:
                last_sig = cur_sig
                build_manifest()
    except KeyboardInterrupt:
        print("\nWatcher terminato.")


if __name__ == "__main__":
    if "--watch" in sys.argv:
        watch_loop()
    else:
        build_manifest()

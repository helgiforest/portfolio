#!/usr/bin/env python3
"""
Готовит фото для главной (overview).

Как пользоваться:
  1. Кладёшь оригинал (экспорт из Lightroom в полном размере и максимальном качестве)
     в images/originals/overview/ — эта папка только у тебя на компьютере, на GitHub
     не попадает. Или сразу готовое фото в images/overview/full/.
  2. Запускаешь из корня сайта:  python3 tools/build_overview.py
  3. Скрипт сам:
     - параллельно пережимает каждое новое фото в AVIF (avifenc ≥ 1.4, 4:4:4, 10 бит, q70):
       images/overview/full/<имя>.avif — 2560px для лайтбокса,
       images/overview/thumb/<имя>.avif — 1400px для сетки главной;
       старые .webp/.jpg этого фото удаляет (если они не нужны другим страницам)
     - меняет адреса в index.html на .avif, новые фото добавляет в конец сетки,
       а удалённые — убирает из сетки и thumb/
     - помнит готовые в tools/optimized.json (с учётом настроек сжатия) и второй раз не трогает

Файлы, которые используют другие страницы (например фото на about), не трогает.
"""
import json
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_photos import AVIFENC, AVIF_Q, MANIFEST, ROOT, encode_avif, glob_escape, open_rgb, sha1  # noqa: E402
from PIL import Image  # noqa: E402

FULL_EDGE, GRID_EDGE = 2560, 1400
EXTS = {".avif", ".webp", ".jpg", ".jpeg", ".png"}
OVERVIEW = ROOT / "images" / "overview"
FULL_DIR, GRID_DIR = OVERVIEW / "full", OVERVIEW / "thumb"
ORIG_DIR = ROOT / "images" / "originals" / "overview"
INDEX = ROOT / "index.html"


def settings_sig():
    # если поменять размер или качество — фото из оригиналов пересоберутся сами
    return f"{FULL_EDGE}/{AVIF_Q}/{GRID_EDGE}"


def used_elsewhere():
    """Имена файлов главной, на которые ссылаются другие страницы."""
    names = set()
    for page in ROOT.rglob("*.html"):
        if page == INDEX or "research" in page.parts or "originals" in page.parts:
            continue
        for m in re.finditer(r"images/overview/(?:full|thumb)/([^\"'?#]+)", page.read_text(encoding="utf-8")):
            names.add(m.group(1))
    return names


def encode(im, edge, out):
    im = im.copy()
    im.thumbnail((edge, edge), Image.LANCZOS)
    with tempfile.TemporaryDirectory() as tmp:
        png = Path(tmp) / "p.png"
        im.save(png)
        encode_avif(png, out)
    return im.size


def main():
    if not AVIFENC:
        sys.exit("Нужен avifenc: brew install libavif")
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    done = manifest.setdefault("overview", {})
    keep = used_elsewhere()
    html = INDEX.read_text(encoding="utf-8")
    sig = settings_sig()

    stems = {}
    for f in sorted(FULL_DIR.iterdir()):
        if f.is_file() and f.suffix.lower() in EXTS and not f.name.startswith(".") and f.name not in keep:
            stems.setdefault(f.stem, []).append(f)
    if ORIG_DIR.exists():
        for f in sorted(ORIG_DIR.iterdir()):
            if f.is_file() and f.suffix.lower() in EXTS | {".tif", ".tiff"} and not f.name.startswith("."):
                stems.setdefault(f.stem, [])

    todo = []
    for stem, files in stems.items():
        avif = FULL_DIR / f"{stem}.avif"
        grid = GRID_DIR / f"{stem}.avif"
        orig = [
            p for p in ORIG_DIR.glob(f"{glob_escape(stem)}.*")
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in EXTS | {".tif", ".tiff"}
        ] if ORIG_DIR.exists() else []
        if not orig and avif.exists() and grid.exists() and done.get(stem) == sha1(avif):
            continue
        src = orig[0] if orig else next((p for p in files if p.suffix.lower() != ".avif"), files[0])
        if orig and avif.exists() and grid.exists() and done.get(stem) == sha1(avif) and done.get(stem + ":src") == f"{sha1(src)}|{sig}":
            continue
        todo.append((stem, files, orig[0] if orig else None, src))

    if todo:
        print(f"  пережимаю {len(todo)} фото...")

    def one(job):
        stem, files, orig, src = job
        avif = FULL_DIR / f"{stem}.avif"
        grid = GRID_DIR / f"{stem}.avif"
        try:
            im = open_rgb(src)
            w, h = encode(im, FULL_EDGE, avif.with_suffix(".tmp.avif"))
            encode(im, GRID_EDGE, grid)
            avif.with_suffix(".tmp.avif").replace(avif)
            for old in [*files, GRID_DIR / f"{stem}.webp", GRID_DIR / f"{stem}.jpg"]:
                if old.exists() and old != avif and old.name not in keep:
                    old.unlink()
            return job, (w, h), None
        except Exception as e:
            return job, None, e

    made = added = removed = failed = 0
    try:
        with ThreadPoolExecutor(4) as ex:
            for (stem, files, orig, src), dims, err in ex.map(one, todo):
                if err:
                    failed += 1
                    print(f"  ! не получилось пережать {src.name}: {err}")
                    continue
                w, h = dims
                avif = FULL_DIR / f"{stem}.avif"
                grid = GRID_DIR / f"{stem}.avif"
                done[stem] = sha1(avif)
                if orig:
                    done[stem + ":src"] = f"{sha1(src)}|{sig}"
                made += 1
                print(f"  ≈ {stem}.avif  {avif.stat().st_size // 1000} КБ, сетка {grid.stat().st_size // 1000} КБ")

                # index.html: старые адреса → .avif; нового фото нет — добавляем в конец сетки
                pat = re.compile(r'(images/overview/(?:thumb|full)/)' + re.escape(stem) + r'\.(?:webp|jpe?g|png|avif)')
                k = 1600 / max(w, h)
                if pat.search(html):
                    html = pat.sub(lambda m: f"{m.group(1)}{stem}.avif", html)
                    # пропорции могли поменяться (новая кадрировка) — обновляем width/height в сетке
                    line = re.compile(r'(<img data-src="images/overview/thumb/' + re.escape(stem) + r'\.avif"[^>]*?)width="\d+" height="\d+"')
                    html = line.sub(lambda m: f'{m.group(1)}width="{round(w * k)}" height="{round(h * k)}"', html)
                else:
                    item = (f'        <div class="m-item"><img data-src="images/overview/thumb/{stem}.avif" '
                            f'data-full="images/overview/full/{stem}.avif" alt="" width="{round(w * k)}" height="{round(h * k)}"></div>\n')
                    html = html.replace("    </main>", item + "    </main>", 1)
                    added += 1
                    print(f"  + в сетку главной: {stem}")

        # чистим удалённые фото из thumb/, index.html и tools/optimized.json
        active_stems = {
            f.stem for f in FULL_DIR.iterdir()
            if f.is_file() and f.suffix.lower() in EXTS and not f.name.startswith(".") and f.name not in keep
        }
        if GRID_DIR.exists():
            for f in GRID_DIR.iterdir():
                if f.is_file() and not f.name.startswith(".") and f.name not in keep and f.stem not in active_stems:
                    f.unlink()
                    removed += 1
        item_re = re.compile(r'^[ \t]*<div class="m-item"><img data-src="images/overview/thumb/([^"]+)\.(?:webp|jpe?g|png|avif)"[^\n]*</div>\r?\n?', re.MULTILINE)
        def keep_item(m):
            nonlocal removed
            if m.group(1) not in active_stems:
                removed += 1
                print(f"  - убрано из сетки главной: {m.group(1)}")
                return ""
            return m.group(0)
        html = item_re.sub(keep_item, html)
        for key in list(done):
            if key.split(":")[0] not in active_stems:
                del done[key]
    finally:
        INDEX.write_text(html, encoding="utf-8")
        MANIFEST.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")

    note = f"пережато {made}, добавлено в сетку {added}"
    if removed:
        note += f", удалено лишних {removed}"
    if failed:
        note += f", ошибок {failed}"
    print(f"overview: {note}")


if __name__ == "__main__":
    main()

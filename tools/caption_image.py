#!/usr/bin/env python3
"""Write the six feature captions into the blank caption strips of the feature figure,
and keep the README feature lists in step with docs/img/captions.json.

  python3 tools/caption_image.py render IMAGE --lang en|zh|de [--out FILE] [--font TTF]
      -> docs/img/boobook-features.<lang>.jpg by default
  python3 tools/caption_image.py sync-readme     # rewrite the feature block in the three READMEs
  python3 tools/caption_image.py check-readme    # exit 1 if a README block is out of date
  python3 tools/caption_image.py make-test IMAGE # draw a fake blank 2x3 figure for testing

The image is a 2-row x 3-column grid; under each panel is an empty cream strip. Strips are
found by scanning for cream-coloured row bands (no fixed pixel positions), so any size works.

Dependencies: Python standard library + Pillow (only for this script; not a runtime
dependency of boobook-watch). Font: an open font that covers the language - for zh a CJK
font such as Noto Sans SC / Noto Sans CJK / WenQuanYi; for en/de DejaVu Sans or Noto Sans.
Pass --font to choose one explicitly, or list extra font directories in
$CAPTION_FONT_DIRS (separated like PATH), e.g. the Windows font folder when running under WSL.
"""
import argparse
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAPTIONS = os.path.join(ROOT, "docs", "img", "captions.json")
READMES = {"en": "README.md", "zh": "README.zh-CN.md", "de": "README.de.md"}
START, END = "<!-- features:start (generated from docs/img/captions.json) -->", "<!-- features:end -->"
ROW_HEAD = {
    "en": ("**Core** (always on):", "**Optional** (each one a switch, off by default):"),
    "zh": ("**核心**（一直开着）：", "**可选**（各有一个开关，默认关）："),
    "de": ("**Kern** (immer an):", "**Optional** (je ein Schalter, standardmäßig aus):"),
}
FONT_DIRS = ["/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.fonts"),
             os.path.expanduser("~/.local/share/fonts"), "/Library/Fonts", "/System/Library/Fonts",
             ] + [d for d in os.environ.get("CAPTION_FONT_DIRS", "").split(os.pathsep) if d]
FONT_NAMES = {
    "zh": ["NotoSansSC", "NotoSansCJK", "SourceHanSans", "wqy-microhei", "wqy-zenhei", "NotoSerifSC"],
    "latin": ["NotoSans-", "NotoSans[", "DejaVuSans.ttf", "LiberationSans-Regular", "DejaVuSans"],
}
CREAM_MIN, CREAM_MAX_SPREAD = 200, 60  # bright, slightly warm (r >= g >= b), not white


def load(path=CAPTIONS):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------- README sync ----------

def feature_block(data, lang):
    t = data[lang]
    out = [START]
    for row, head in zip(("core", "optional"), ROW_HEAD[lang]):
        out.append("")
        out.append(head)
        out.append("")
        for p in data["panels"]:
            if p["row"] != row:
                continue
            links = " · ".join("[%s](%s)" % (d.split("#")[0].split("/")[-1], d) for d in p["docs"])
            out.append("- **%s** – %s. %s" % (t["title"][p["id"]], t["captions"][p["id"]], links))
    out.append("")
    out.append(END)
    return "\n".join(out)


def readme_status(data, write):
    stale = []
    for lang, name in READMES.items():
        path = os.path.join(ROOT, name)
        if not os.path.exists(path):
            stale.append(name + " (missing)")
            continue
        text = open(path, encoding="utf-8").read()
        m = re.search(re.escape(START) + ".*?" + re.escape(END), text, re.S)
        if not m:
            stale.append(name + " (no feature markers)")
            continue
        new = feature_block(data, lang)
        if m.group(0) != new:
            stale.append(name)
            if write:
                text = text[:m.start()] + new + text[m.end():]
                open(path, "w", encoding="utf-8").write(text)
    return stale


# ---------- image ----------

def find_font(lang):
    names = FONT_NAMES["zh"] if lang == "zh" else FONT_NAMES["latin"]
    found = []
    for d in FONT_DIRS:
        if not os.path.isdir(d):
            continue
        for dirpath, _, files in os.walk(d):
            for f in files:
                if f.lower().endswith((".ttf", ".otf", ".ttc")):
                    found.append(os.path.join(dirpath, f))
    for n in names:
        for path in found:
            if n.lower() in os.path.basename(path).lower() and "bold" not in path.lower() \
                    and "mono" not in path.lower():
                return path
    return None


def is_cream(px):
    r, g, b = px[:3]
    return min(r, g, b) >= CREAM_MIN - 40 and r >= g >= b and r - b >= 8 and r - b <= CREAM_MAX_SPREAD


def bands(flags, min_len):
    """Runs of True in a list -> [(start, end_exclusive)] with length >= min_len."""
    out, start = [], None
    for i, f in enumerate(flags + [False]):
        if f and start is None:
            start = i
        elif not f and start is not None:
            if i - start >= min_len:
                out.append((start, i))
            start = None
    return out


def find_strips(img):
    """Return six (x0, y0, x1, y1) boxes, row by row, left to right."""
    im = img.convert("RGB")
    w, h = im.size
    small = im.resize((max(1, w // 4), max(1, h // 4)))
    sw, sh = small.size
    px = small.load()
    # a row belongs to a strip band if a good share of it is cream
    row_cream = [sum(is_cream(px[x, y]) for x in range(sw)) / sw > 0.35 for y in range(sh)]
    ys = bands(row_cream, max(2, sh // 60))
    if len(ys) < 2:
        raise SystemExit("caption_image: found %d cream strip rows, need 2" % len(ys))
    ys = sorted(ys, key=lambda b: b[1] - b[0], reverse=True)[:2]
    ys.sort()
    boxes = []
    for y0, y1 in ys:
        mid = (y0 + y1) // 2
        col = [is_cream(px[x, mid]) for x in range(sw)]
        xs = bands(col, max(2, sw // 20))
        if len(xs) < 3:
            raise SystemExit("caption_image: found %d strips in a row, need 3" % len(xs))
        xs = sorted(sorted(xs, key=lambda b: b[1] - b[0], reverse=True)[:3])
        for x0, x1 in xs:
            boxes.append((x0 * 4, y0 * 4, x1 * 4, y1 * 4))
    return boxes


def fit_text(draw, text, font_path, box, ImageFont):
    x0, y0, x1, y1 = box
    bw, bh = (x1 - x0) * 0.9, (y1 - y0) * 0.8
    size = int(bh * 0.6)
    while size > 8:
        font = ImageFont.truetype(font_path, size)
        lines = wrap(draw, text, font, bw)
        lh = font.getbbox("Hg国")[3]
        if len(lines) * lh * 1.15 <= bh and len(lines) <= 2:
            return font, lines, lh
        size -= 1
    font = ImageFont.truetype(font_path, 8)
    return font, wrap(draw, text, font, bw), font.getbbox("Hg国")[3]


def wrap(draw, text, font, width):
    if draw.textlength(text, font=font) <= width:
        return [text]
    words = text.split(" ") if " " in text else list(text)
    sep = " " if " " in text else ""
    lines, cur = [], ""
    for wd in words:
        trial = cur + sep + wd if cur else wd
        if draw.textlength(trial, font=font) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = wd
    lines.append(cur)
    return lines


def render(image, lang, out=None, font=None, data=None):
    from PIL import Image, ImageDraw, ImageFont
    data = data or load()
    font_path = font or find_font(lang)
    if not font_path:
        raise SystemExit("caption_image: no font for %r found; pass --font (zh needs a CJK font, "
                         "e.g. Noto Sans SC)" % lang)
    img = Image.open(image).convert("RGB")
    draw = ImageDraw.Draw(img)
    boxes = find_strips(img)
    texts = [data[lang]["captions"][p["id"]] for p in data["panels"]]
    # one font size for all six strips: the smallest that any caption needs
    size = min(fit_text(draw, t, font_path, b, ImageFont)[0].size for t, b in zip(texts, boxes))
    f = ImageFont.truetype(font_path, size)
    lh = f.getbbox("Hg国")[3]
    for text, box in zip(texts, boxes):
        lines = wrap(draw, text, f, (box[2] - box[0]) * 0.9)
        total = len(lines) * lh * 1.15
        y = box[1] + ((box[3] - box[1]) - total) / 2
        for line in lines:
            tw = draw.textlength(line, font=f)
            draw.text((box[0] + ((box[2] - box[0]) - tw) / 2, y), line, font=f, fill=(60, 45, 30))
            y += lh * 1.15
    out = out or os.path.join(ROOT, "docs", "img", "boobook-features.%s.jpg" % lang)
    img.save(out, quality=92)
    return out, boxes, font_path


def make_test(path, w=1500, h=1100):
    """Fake blank figure: white background, 2x3 coloured panels, cream strip under each."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(img)
    g = w // 40
    pw = (w - 4 * g) // 3
    ph = (h - 3 * g) // 2
    strip = ph // 6
    colors = [(40, 60, 110), (70, 50, 90), (30, 80, 70), (90, 60, 40), (50, 50, 50), (110, 70, 40)]
    for r in range(2):
        for c in range(3):
            x = g + c * (pw + g)
            y = g + r * (ph + g)
            d.rectangle([x, y, x + pw, y + ph - strip], fill=colors[r * 3 + c])
            d.ellipse([x + pw // 3, y + ph // 6, x + pw // 2, y + ph // 3], fill=(120, 80, 40))
            d.rectangle([x, y + ph - strip, x + pw, y + ph], fill=(245, 235, 210))
    img.save(path, quality=92)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render")
    r.add_argument("image")
    r.add_argument("--lang", required=True, choices=["en", "zh", "de"])
    r.add_argument("--out")
    r.add_argument("--font")
    sub.add_parser("sync-readme")
    sub.add_parser("check-readme")
    t = sub.add_parser("make-test")
    t.add_argument("image")
    a = ap.parse_args(argv)
    if a.cmd == "render":
        out, _, font = render(a.image, a.lang, a.out, a.font)
        print("wrote %s (font %s)" % (out, font))
    elif a.cmd in ("sync-readme", "check-readme"):
        stale = readme_status(load(), write=a.cmd == "sync-readme")
        if a.cmd == "check-readme" and stale:
            print("out of date: " + ", ".join(stale) + "  -> python3 tools/caption_image.py sync-readme")
            return 1
        print("updated: " + (", ".join(stale) or "nothing") if a.cmd == "sync-readme" else "README feature lists match captions.json")
    else:
        print("wrote " + make_test(a.image))
    return 0


if __name__ == "__main__":
    sys.exit(main())

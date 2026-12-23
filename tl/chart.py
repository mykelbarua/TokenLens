"""Argos chart images — generated from cache data, cached on disk by hash.

PIL is already installed on this host (verified, nothing installed); if
import/draw ever fails, callers fall back to text-only rendering.

PNG files are cached under .cache/ keyed by a hash of the data, so status
regenerates pixels only when the numbers change.
"""
import base64
import hashlib
import os

try:
    from PIL import Image, ImageDraw, ImageFont
    HAVE_PIL = True
except ImportError:  # pragma: no cover - PIL verified present on this host
    HAVE_PIL = False

W, H = 680, 180          # rendered 2x (imageWidth=340 imageHeight=90)
ACCENT = (122, 162, 247)        # calm blue
ACCENT_BRIGHT = (255, 209, 102)  # today
LABEL = (138, 148, 168)

# breakdown segments (order = stacking order)
SEGMENT_COLORS = {
    "input": (122, 162, 247),      # fresh input
    "cache_read": (80, 158, 143),  # cache read
    "cache_write": (157, 124, 216),  # cache write
    "output": (158, 206, 106),     # output
}

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), ".cache")


def cached_png(kind, key, gen):
    """bytes via disk cache: regenerate only when `key` (data hash) changes.
    Returns (b64_or_None, from_cache)."""
    if not HAVE_PIL:
        return None, False
    os.makedirs(CACHE_DIR, exist_ok=True)
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    path = os.path.join(CACHE_DIR, f"{kind}-{digest}.png")
    if os.path.exists(path):
        with open(path, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii"), True
    data = gen()
    if not data:
        return None, False
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
    return base64.b64encode(data).decode("ascii"), False


def render_daily_chart(dates, totals, today):
    """30-day bar chart PNG, bars filling the full width, today
    highlighted, max-day label inside the PNG. Transparent background."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    vmax = max(totals) if totals else 0
    if vmax <= 0:
        return None
    n = len(dates)
    gap = 2
    bw = max(1, (W - gap * (n - 1)) // max(1, n))
    font = ImageFont.load_default()
    mi = totals.index(vmax)
    for idx, (d, v) in enumerate(zip(dates, totals)):
        x = idx * (bw + gap)
        bh = int(round((H - 18) * v / vmax)) if vmax else 0
        if v > 0 and bh < 2:
            bh = 2
        color = ACCENT_BRIGHT if d == today else ACCENT
        if bh:
            draw.rectangle([x, H - 2 - bh, x + bw, H - 2], fill=color)
        else:
            draw.rectangle([x, H - 3, x + bw, H - 2], fill=(60, 66, 88))
    label = f"{_short(vmax)} {_dateshort(dates[mi])}"
    lw = draw.textlength(label, font=font)
    draw.text((W - lw - 2, 2), label, fill=LABEL, font=font)
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_stacked(segments):
    """One horizontal stacked bar (input/cache/output). segments:
    [(label, value, rgb)] — only positive values drawn, in order."""
    total = sum(v for _, v, _ in segments)
    if total <= 0:
        return None
    h = 24
    img = Image.new("RGBA", (W, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    x = 0.0
    for _label, v, rgb in segments:
        if v <= 0:
            continue
        w = W * v / total
        draw.rectangle([int(x), 2, int(x + w) - 1, h - 3], fill=rgb)
        x += w
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _short(v):
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if v >= div:
            s = f"{v / div:.1f}".rstrip("0").rstrip(".")
            return f"{s}{suf}"
    return str(int(v))


def _dateshort(day):
    return day[5:].replace("-", " ")

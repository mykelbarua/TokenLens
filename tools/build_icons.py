#!/usr/bin/env python3
"""Build tl/icons.py — real agent logos found ON THIS PC, converted to 32x32
PNG with PIL (already installed; no installs, no downloads), embedded as
base64 constants for the Argos `image=` attribute.

Discovery order per agent (first hit wins; provenance recorded in the
generated module):
  1. Icon= entries in ~/.local/share/applications/*.desktop and
     /usr/share/applications/*.desktop, resolved through the icon themes
     (~/.local/share/icons, /usr/share/icons, ~/.icons), preferring 32x32.
  2. Agent install dirs (~/.hermes, ~/.opencode, ~/.zcode) for image files
     whose path contains the agent name.

An agent with no logo found gets a colored-dot emoji fallback in the
dropdown (rendered by tl/cli.py from AGENT_EMOJI_FALLBACK); this script
reports everywhere it looked.

Runtime contract: tl/cli.py imports the committed constants only — `status`
never reads icon files and never runs a converter.
"""
import base64
import glob
import io
import os
import sys

from PIL import Image

HOME = os.path.expanduser("~")
SIZE = 32
MAX_BYTES = 6000  # re-quantize above this so dropdown lines stay small

AGENTS = {
    "hermes": {"hints": ("hermes",), "emoji": "🔴"},
    "opencode": {"hints": ("opencode",), "emoji": "🟣"},
    "zcode": {"hints": ("zcode",), "emoji": "🔵"},
}

DESKTOP_DIRS = [
    os.path.join(HOME, ".local/share/applications"),
    "/usr/share/applications",
]
ICON_ROOTS = [
    os.path.join(HOME, ".local/share/icons"),
    "/usr/share/icons",
    os.path.join(HOME, ".icons"),
]
INSTALL_DIRS = {
    "hermes": os.path.join(HOME, ".hermes"),
    "opencode": os.path.join(HOME, ".opencode"),
    "zcode": os.path.join(HOME, ".zcode"),
}
SKIP_PARTS = {"node_modules", ".git", "cache", "pruned", "backups",
              "chromium-1208", "chromium-1248", "chromium-1254"}


def desktop_icons():
    """{icon_name: (desktop_file, name_line)} from .desktop files whose
    Name/Icon/filename hints at a known agent."""
    out = {}
    for d in DESKTOP_DIRS:
        for path in sorted(glob.glob(os.path.join(d, "*.desktop"))):
            try:
                text = open(path, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            low = (text + " " + os.path.basename(path)).lower()
            if not any(h in low for h in
                       sum((v["hints"] for v in AGENTS.values()), ())):
                continue
            icon = name = ""
            for line in text.splitlines():
                if line.startswith("Icon="):
                    icon = line[5:].strip()
                elif line.startswith("Name="):
                    name = line[5:].strip()
            if icon:
                out.setdefault(icon, (path, name))
    return out


def find_in_themes(icon_name):
    """Theme layout: <root>/<theme>/<size>/apps/<name>.<ext>. Prefer 32x32,
    then sizes nearest 32, then scalable. PNG over SVG for direct decode."""
    import re
    candidates = []
    for root in ICON_ROOTS:
        for mid in ("*/*", "*/"):
            for path in glob.glob(os.path.join(root, mid, "apps",
                                               icon_name + ".*")):
                if path.lower().endswith((".png", ".svg", ".ico")):
                    candidates.append(path)

    def size_rank(p):
        # walk up from the file, skipping the filename, to find the size dir
        for part in reversed(p.split(os.sep)[1:]):
            m = re.match(r"^(\d+)x(\d+)$", part)
            if m:
                px = int(m.group(1))
                return (0 if px == 32 else (1 if px >= 24 else 2),
                        abs(px - 32))
            if part == "scalable":
                return (1, 0)
        return (2, 0)

    candidates.sort(key=lambda p: (0 if p.lower().endswith(".png") else 1,
                                   size_rank(p)))
    return candidates[0] if candidates else None


def find_in_install_dirs(agent):
    root = INSTALL_DIRS.get(agent)
    if not root or not os.path.isdir(root):
        return None
    hits = []
    for dirpath, dirnames, filenames in os.walk(root):
        # never descend into content/session caches (they hold user images)
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_PARTS and d != "image-cache"
                       and not d.startswith("sess_")]
        if dirpath.count(os.sep) - root.count(os.sep) >= 4:
            dirnames[:] = []
            continue
        for fn in filenames:
            if fn.lower().endswith((".png", ".svg", ".ico", ".jpg",
                                    ".webp")) and agent in dirpath.lower():
                hits.append(os.path.join(dirpath, fn))
    hits.sort(key=lambda p: (0 if any(k in os.path.basename(p).lower()
                                      for k in ("icon", "logo")) else 1,
                             len(p)))
    return hits[0] if hits else None


def to_32_png(path):
    """Convert to 32x32 RGBA PNG bytes (PIL, already installed)."""
    img = Image.open(path)
    img.load()
    original = img.size
    if img.size != (SIZE, SIZE):
        img = img.resize((SIZE, SIZE), Image.LANCZOS)
    img = img.convert("RGBA")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    data = buf.getvalue()
    if len(data) > MAX_BYTES:  # quantize (palette) to stay line-friendly
        q = img.quantize(colors=256, method=Image.MEDIANCUT)
        buf = io.BytesIO()
        q.save(buf, format="PNG", optimize=True)
        data = buf.getvalue()
    return data, original


def main():
    desk = desktop_icons()
    print("desktop Icon= entries found:")
    for icon, (path, name) in sorted(desk.items()):
        print(f"  {icon:<16} Name={name!r:<20} from {path}")
    icons, provenance, looked = {}, {}, []
    for agent, cfg in AGENTS.items():
        src = via = None
        for icon_name, (dpath, _name) in desk.items():
            if any(h in icon_name.lower() for h in cfg["hints"]):
                found = find_in_themes(icon_name)
                if found:
                    src, via = found, f"Icon={icon_name} in {dpath}"
                    break
        if src is None:
            src = find_in_install_dirs(agent)
            if src:
                via = f"install-dir scan of {INSTALL_DIRS[agent]}"
        if src is None:
            looked.append(
                f"{agent}: looked in {DESKTOP_DIRS}, {ICON_ROOTS}, "
                f"{INSTALL_DIRS[agent]} — no logo; emoji fallback applies")
            continue
        data, original = to_32_png(src)
        icons[agent] = base64.b64encode(data).decode("ascii")
        provenance[agent] = (f"{src} ({original[0]}x{original[1]}, "
                             f"{os.path.getsize(src)} B) -> 32x32 PNG "
                             f"({len(data)} B) via {via}")
        print(f"  {agent}: {provenance[agent]}")
    for line in looked:
        print("  NOTE:", line)

    lines = [
        '"""Agent logo constants — GENERATED by tools/build_icons.py;',
        "do not edit by hand.",
        "",
        "Real logos found on this PC (provenance below), converted to 32x32",
        "PNG with PIL (already installed) and embedded as base64 for the",
        "Argos `image=` attribute. Runtime contract: tl/cli.py uses these",
        "constants only — `status` never reads icon files or converts.",
        "",
        "Provenance:",
    ]
    for agent in sorted(provenance):
        lines.append(f"  {agent}: {provenance[agent]}")
    for line in looked:
        lines.append(f"  {line}")
    lines += [
        '"""',
        "",
        "AGENT_ICONS = {",
    ]
    for agent in sorted(icons):
        lines.append(f'    "{agent}": "{icons[agent]}",')
    lines += [
        "}",
        "",
        "# Fallback when an agent has no logo: colored-dot emoji (rendered",
        "# in the agent's line text instead of an image attribute).",
        "AGENT_EMOJI_FALLBACK = {",
    ]
    for agent, cfg in AGENTS.items():
        lines.append(f'    "{agent}": "{cfg["emoji"]}",')
    lines += ["}", ""]
    out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "tl", "icons.py")
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"\nwrote {out} ({os.path.getsize(out)} B, {len(icons)} icons)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

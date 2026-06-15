#!/usr/bin/env python3
"""Generate OmniGraffle stencils from the modern AWS Architecture Icons asset packs.

Since the 2026 icon refresh, AWS ships icons as **SVG/PNG** (no more EPS) laid out
in four collections:

    Architecture-Service-Icons_*/Arch_<Category>/{16,32,48,64}/Arch_<Service>_<sz>.svg
    Resource-Icons_*/Res_<Category>/Res_<Service>_<Resource>_48.svg
        (Res_General-Icons additionally nests Res_48_Light/ and Res_48_Dark/)
    Architecture-Group-Icons_*/<Group>_32.svg            (some with a _Dark twin)
    Category-Icons_*/Arch-Category_<sz>/Arch-Category_<Name>_<sz>.svg

This replaces the old EPS pipeline (convert.sh, which used epstopdf + pdfinfo).
Each SVG is rendered to a vector PDF with `rsvg-convert` and embedded in an
OmniGraffle `.gstencil` (a directory of imageN.pdf files plus a gzipped data.plist).

Human-readable names are derived from the filenames automatically, so the large
hand-maintained meta.txt is no longer required.

Usage:
    ./convert.py aws-source-2026 26.04.30
    ./convert.py aws-source-2026 26.04.30 --combined       # + one big stencil with everything
    ./convert.py aws-source-2026 26.04.30 --only combined  # ONLY the big stencil
    ./convert.py aws-source-2026 26.04.30 --only service   # one collection
    ./convert.py aws-source-2026 26.04.30 --png            # embed PNG instead of vector PDF

Dependencies:
    rsvg-convert   (brew install librsvg)
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# --- naming -----------------------------------------------------------------

_PREFIXES = ("Arch-Category_", "Arch_", "Res_")
# trailing  _<size>  optionally followed by _Light / _Dark
_SIZE_SUFFIX = re.compile(r"_(?:16|32|48|64)(?:_(?:Light|Dark))?$", re.IGNORECASE)
_THEME_SUFFIX = re.compile(r"_(?:Light|Dark)$", re.IGNORECASE)
# collapse immediately-repeated words: "Service Service" -> "Service"
_DUP_WORDS = re.compile(r"\b(\w+)(?:\s+\1)+\b", re.IGNORECASE)
# targeted fixes for typos in AWS's own source filenames
_WORD_ALIASES = {
    "Aternate": "Alternate",   # several Aurora / RDS resource icons
    "Saas": "SaaS",            # EventBridge SaaS Partner Event
    "CopiIoT": "Copilot",      # ECS "Copilot" mangled to "CopiIoT" upstream
}
_PHRASE_ALIASES = {
    "Amazon OpenSearch Service OpenSearch": "Amazon OpenSearch",
}

_CATEGORY_ALIASES = {
    "Artificial Intelligence": "Machine Learning",
    "Blockchain": "Misc / Other",
    "Business Applications": "Misc / Other",
    "Cloud Financial Management": "Misc / Other",
    "Customer Enablement": "Misc / Other",
    "Databases": "Databases",
    "End User Computing": "End User Computing",
    "Front End Web Mobile": "Front-End Web & Mobile",
    "Games": "Misc / Other",
    "General Icons": "Misc / Other",
    "Internet Of Things": "IoT",
    "Internet of Things": "IoT",
    "Management Tools": "Management & Governance",
    "Management Governance": "Management & Governance",
    "Migration Modernization": "Migration & Transfer",
    "Networking Content Delivery": "Networking & Content Delivery",
    "Quantum Technologies": "Misc / Other",
    "Satellite": "Misc / Other",
    "Security Identity": "Security, Identity & Compliance",
}

# AWS architecture group/container styling, taken from the official AWS group
# spec (border colour, line style, and icon/label placement). Source of truth:
# awslabs/aws-icons-for-plantuml AWSGroupColoring definitions. Keyed by the
# normalised source filename stem (size/theme suffix stripped, lowercased).
# $AWS_FG_COLOR resolves to #232F3E (squid ink).
_GROUP_STYLE_DEFAULT = ("#232F3E", "solid", "left")
_GROUP_STYLES = {
    "auto-scaling-group":            ("#ED7100", "dashed", "center"),
    "aws-account":                   ("#E7157B", "solid",  "left"),
    "aws-cloud-logo":                ("#232F3E", "solid",  "left"),
    "aws-cloud":                     ("#232F3E", "solid",  "left"),
    "aws-iot-greengrass-deployment": ("#7AA116", "solid",  "left"),
    "corporate-data-center":         ("#7D8998", "solid",  "left"),
    "ec2-instance-contents":         ("#ED7100", "solid",  "left"),
    "private-subnet":                ("#00A4A6", "solid",  "left"),
    "public-subnet":                 ("#7AA116", "solid",  "left"),
    "region":                        ("#00A4A6", "dotted", "left"),
    "server-contents":               ("#7D8998", "solid",  "left"),
    "spot-fleet":                    ("#ED7100", "solid",  "left"),
    "virtual-private-cloud-vpc":     ("#8C4FFF", "solid",  "left"),
}


def group_style_key(stem: str) -> str:
    """Normalise a group icon filename stem to a _GROUP_STYLES lookup key."""
    key = _SIZE_SUFFIX.sub("", stem)
    key = _THEME_SUFFIX.sub("", key)
    return key.replace("_", "-").lower()


def group_style(stem: str) -> tuple[str, str, str]:
    """(border_hex, border_style, placement) for a group icon stem."""
    return _GROUP_STYLES.get(group_style_key(stem), _GROUP_STYLE_DEFAULT)


_LUCID_CATEGORY_ORDER = [
    "All Services",
    "General / Groups",
    "Compute",
    "Containers",
    "Storage",
    "Databases",
    "Networking & Content Delivery",
    "Security, Identity & Compliance",
    "Management & Governance",
    "Application Integration",
    "Analytics",
    "Machine Learning",
    "Developer Tools",
    "Migration & Transfer",
    "Front-End Web & Mobile",
    "End User Computing",
    "Media Services",
    "IoT",
    "Misc / Other",
]


def _spaced(segment: str) -> str:
    return segment.replace("-", " ").strip()


def derive_name(stem: str) -> str:
    """Turn an icon filename stem into a human-readable label.

    Arch_Amazon-Athena_64                 -> "Amazon Athena"
    Res_Amazon-EMR_Cluster_48             -> "Amazon EMR Cluster"
    Res_Amazon-MSK_Amazon-MSK-Connect_48  -> "Amazon MSK Connect"  (de-stuttered)
    Res_AWS-Lambda_Lambda-Function_48     -> "AWS Lambda Function"  (de-stuttered)
    Res_Alert_48_Light                    -> "Alert"
    Arch-Category_Front-End-Web-Mobile_64 -> "Front End Web Mobile"
    AWS-Cloud-logo_32                     -> "AWS Cloud logo"
    """
    name = stem
    for prefix in _PREFIXES:
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    name = _SIZE_SUFFIX.sub("", name)
    name = _THEME_SUFFIX.sub("", name)

    # The stem is <Service>[_<Resource>...]. AWS frequently repeats the service
    # name inside the resource segment ("Amazon-MSK_Amazon-MSK-Connect"); drop a
    # leading repeat so the label reads cleanly.
    parts = name.split("_")
    service = _spaced(parts[0])
    rest = " ".join(_spaced(p) for p in parts[1:]).strip()
    if rest and service and rest.lower().startswith(service.lower() + " "):
        rest = rest[len(service):].strip()
    name = f"{service} {rest}".strip() if rest else service

    name = _DUP_WORDS.sub(r"\1", name)        # "Container Service Service" -> "..."
    name = re.sub(r"\s+", " ", name).strip()

    # AWS source filenames drop the "and" from the canonical IAM service name
    name = re.sub(r"\bIdentity Access Management\b",
                  "Identity and Access Management", name)
    for wrong, right in _WORD_ALIASES.items():
        name = re.sub(rf"\b{re.escape(wrong)}\b", right, name)
    for wrong, right in _PHRASE_ALIASES.items():
        name = re.sub(rf"\b{re.escape(wrong)}\b", right, name)

    if not name or name.isdigit():            # degenerate fallback
        name = _spaced(stem.replace("_", " "))
    return re.sub(r"\s+", " ", name).strip()


def normalize_category(category: str) -> str:
    return _CATEGORY_ALIASES.get(category, category)


def service_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return re.sub(r"-+", "-", slug)


def stencil_filename(name: str) -> str:
    return re.sub(r"\s*/\s*", " - ", name)


def load_metadata(path: Path | None) -> dict[str, dict]:
    if path is None:
        path = Path(__file__).with_name("metadata") / "aws-services.json"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as file:
        entries = json.load(file)
    metadata: dict[str, dict] = {}
    for entry in entries:
        for key in {entry["officialName"], entry.get("displayName", "")}:
            if key:
                metadata[key.lower()] = entry
    return metadata


def searchable_name(name: str, metadata: dict[str, dict], category: str | None = None) -> str:
    entry = metadata.get(name.lower())
    if not entry:
        return name
    parts = [entry.get("displayName") or entry["officialName"]]
    parts.extend(alias for alias in entry.get("aliases", []) if alias not in parts)
    if category:
        parts.append(normalize_category(category))
    return " / ".join(dict.fromkeys(parts))


def is_dark(path: Path) -> bool:
    return "_dark" in path.stem.lower() or path.parent.name.lower().endswith("_dark")


# --- svg -> image -----------------------------------------------------------

_WH_RE = re.compile(r'\bwidth="([\d.]+)(?:px)?"\s+height="([\d.]+)(?:px)?"')
_VB_RE = re.compile(r'\bviewBox="[\d.]+\s+[\d.]+\s+([\d.]+)\s+([\d.]+)"')


def svg_size(svg: Path) -> tuple[float, float]:
    """Intrinsic (width, height) of an SVG in px, which equals the PDF point
    size rsvg-convert emits at 72 dpi. Falls back to viewBox, then 64x64."""
    head = svg.read_text(encoding="utf-8", errors="replace")[:1024]
    m = _WH_RE.search(head)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = _VB_RE.search(head)
    if m:
        return float(m.group(1)), float(m.group(2))
    return 64.0, 64.0


def fmt_num(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else f"{n:g}"


def render(svg: Path, dest: Path, as_png: bool) -> None:
    if as_png:
        cmd = ["rsvg-convert", "-f", "png", "-o", str(dest), str(svg)]
    else:
        # 72 dpi makes 1 svg px == 1 pdf point, so Bounds derived from the SVG
        # match the embedded artwork exactly (vector -> no quality loss).
        cmd = ["rsvg-convert", "--dpi-x", "72", "--dpi-y", "72",
               "-f", "pdf", "-o", str(dest), str(svg)]
    try:
        subprocess.run(cmd, check=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        detail = e.stderr.decode(errors="replace").strip() if e.stderr else ""
        raise RuntimeError(f"rsvg-convert failed for {svg}: {detail}") from e


# --- plist generation -------------------------------------------------------

def rtf_label(text: str) -> str:
    safe = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    return (
        "{\\rtf1\\ansi\\ansicpg1252\\cocoartf2512\n"
        "{\\fonttbl\\f0\\fswiss\\fcharset0 Helvetica;}\n"
        "{\\colortbl;\\red0\\green0\\blue0;}\n"
        "\\pard\\qc\\partightenfactor0\n\n"
        f"\\f0\\fs32 \\cf1 {safe}}}"
    )


_MAGNETS = (
    "{1, 1}", "{1, -1}", "{-1, -1}", "{-1, 1}",
    "{0, 1}", "{0, -1}", "{1, 0}", "{-1, 0}",
)


def _blank_style() -> dict:
    """The fill/shadow/stroke = 'don't draw' style shared by image and text
    graphics (the icon/label provide their own visuals)."""
    return {"fill": {"Draws": "NO"},
            "shadow": {"Draws": "NO"},
            "stroke": {"Draws": "NO"}}


def _image_graphic(gid: int, image_id: int, bounds: str, name: str,
                   *, notes: str | None = None, magnets: bool = False) -> dict:
    """A ShapedGraphic that just renders an embedded image (icon)."""
    d: dict = {"Bounds": bounds, "Class": "ShapedGraphic", "ID": gid,
               "ImageID": image_id, "ManualSizeImage": "NO"}
    if magnets:
        d["Magnets"] = list(_MAGNETS)
    d["Name"] = name
    if notes is not None:
        d["Notes"] = notes
    d["StretchImage"] = True
    d["Style"] = _blank_style()
    return d


def _label_graphic(gid: int, bounds: str, name: str, rtf: str, align: int,
                   size: float, *, fit_resize: bool = False,
                   glyph_anchor: bool = False) -> dict:
    """A ShapedGraphic holding a text label."""
    d: dict = {"Bounds": bounds, "Class": "ShapedGraphic"}
    if fit_resize:
        d["FitText"] = "Vertical"
        d["Flow"] = "Resize"
    d["FontInfo"] = {"Color": {"space": "gg22", "w": "0"},
                     "Font": "Helvetica", "Size": float(size)}
    d["ID"] = gid
    d["Name"] = name
    d["Style"] = _blank_style()
    text: dict = {"Align": align, "Pad": 0.0, "Text": rtf}
    if glyph_anchor:
        text["TextAlongPathGlyphAnchor"] = "center"
    text["VerticalPad"] = 0.0
    d["Text"] = text
    return d


def graphic_dict(idx: int, bounds: str, name: str, notes: str) -> dict:
    return _image_graphic(idx + 1, idx, bounds, name, notes=notes, magnets=True)


_BOUNDS_RE = re.compile(
    r"\{\{([\d.]+), ([\d.]+)\}, \{([\d.]+), ([\d.]+)\}\}"
)


def parse_bounds(bounds: str) -> tuple[float, float, float, float]:
    m = _BOUNDS_RE.fullmatch(bounds)
    if not m:
        raise ValueError(f"unexpected bounds format: {bounds}")
    return tuple(float(part) for part in m.groups())


def fmt_bounds(x: float, y: float, w: float, h: float) -> str:
    """OmniGraffle bounds string: '{{x, y}, {w, h}}'."""
    return (f"{{{{{fmt_num(x)}, {fmt_num(y)}}}, "
            f"{{{fmt_num(w)}, {fmt_num(h)}}}}}")


def labeled_graphic_dict(idx: int, image_id: int, bounds: str,
                         name: str, notes: str) -> dict:
    x, y, w, h = parse_bounds(bounds)
    label_h = 30.0
    gap = 2.0
    group_w = max(w, 160.0)
    image_x = x + ((group_w - w) / 2.0)
    group_id = (idx * 3) + 1
    icon = _image_graphic(group_id + 1, image_id,
                          fmt_bounds(image_x, y, w, h), name,
                          notes=notes, magnets=True)
    label = _label_graphic(group_id + 2,
                           fmt_bounds(x, y + h + gap, group_w, label_h),
                           name, rtf_label(name), align=1, size=17,
                           fit_resize=True, glyph_anchor=True)
    return {"Bounds": fmt_bounds(x, y, group_w, h + gap + label_h),
            "Class": "Group", "Graphics": [icon, label], "ID": group_id,
            "Magnets": list(_MAGNETS), "Name": name, "Notes": notes,
            "Style": _blank_style()}


# OmniGraffle stroke dash palette indices (Style/stroke/Pattern).
_DASH_PATTERN = {"solid": 0, "dashed": 1, "dotted": 2}


def hex_to_rgb(hex_color: str) -> tuple[str, str, str]:
    """'#ED7100' -> ('0.929412', '0.443137', '0') as OmniGraffle colour floats."""
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    return tuple(f"{c:g}" for c in (r, g, b))


def rtf_group_label(text: str, center: bool) -> str:
    safe = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    align = "\\qc" if center else "\\ql"
    return (
        "{\\rtf1\\ansi\\ansicpg1252\\cocoartf2512\n"
        "{\\fonttbl\\f0\\fswiss\\fcharset0 Helvetica;}\n"
        "{\\colortbl;\\red0\\green0\\blue0;}\n"
        f"\\pard{align}\\partightenfactor0\n\n"
        f"\\f0\\fs28 \\cf1 {safe}}}"
    )


def _box_style(hex_color: str, border: str) -> dict:
    """Container-rectangle style: coloured stroke (optional dash), no fill."""
    r, g, b = hex_to_rgb(hex_color)
    stroke: dict = {"Color": {"b": b, "g": g, "r": r}}
    pattern = _DASH_PATTERN.get(border, 0)
    if pattern:
        stroke["Pattern"] = pattern
    stroke["Width"] = 2.0
    return {"fill": {"Draws": "NO"}, "shadow": {"Draws": "NO"}, "stroke": stroke}


def container_graphic_dict(idx: int, image_id: int, item: dict) -> dict:
    """A resizable AWS group/container: styled rectangle + corner icon + label.

    Renders item['bounds'] as the container box, with the group icon and label
    positioned per item['placement'] ('left' = top-left corner, 'center' = top
    centre). Border colour/dash come from item['color']/item['border'].
    """
    x, y, w, h = parse_bounds(item["bounds"])
    iw, ih = item["icon_w"], item["icon_h"]
    name, notes = item["name"], item["notes"]
    color, border, placement = item["color"], item["border"], item["placement"]
    center = placement == "center"
    margin = 10.0

    if center:
        icon_x = x + (w - iw) / 2.0
        icon_y = y + margin
        label_x, label_y = x + margin, icon_y + ih + 4.0
        label_w, label_h = w - 2 * margin, 22.0
    else:
        icon_x, icon_y = x + margin, y + margin
        label_x = icon_x + iw + 8.0
        label_y = y + margin
        label_w = max(w - (iw + margin + 8.0) - margin, 40.0)
        label_h = ih

    group_id = (idx * 4) + 1
    box = {"Bounds": item["bounds"], "Class": "ShapedGraphic", "ID": group_id + 1,
           "Magnets": list(_MAGNETS), "Name": name, "Notes": notes,
           "Shape": "Rectangle", "Style": _box_style(color, border)}
    icon = _image_graphic(group_id + 2, image_id,
                          fmt_bounds(icon_x, icon_y, iw, ih), name)
    label = _label_graphic(group_id + 3,
                           fmt_bounds(label_x, label_y, label_w, label_h),
                           name, rtf_group_label(name, center),
                           align=1 if center else 0, size=14)
    return {"Bounds": item["bounds"], "Class": "Group",
            "Graphics": [box, icon, label], "ID": group_id,
            "Magnets": list(_MAGNETS), "Name": name, "Notes": notes,
            "Style": _blank_style()}


def build_plist(items: list[dict], image_ext: str,
                canvas_w: float, canvas_h: float,
                visible_labels: bool = False) -> bytes:
    """items: list of {bounds, name, notes} (or container items). Returns
    gzipped OmniGraffle plist bytes."""
    n = len(items)
    canvas = fmt_bounds(0, 0, canvas_w, canvas_h)
    size = f"{{{fmt_num(canvas_w)}, {fmt_num(canvas_h)}}}"

    def graphic(i: int, it: dict) -> dict:
        if it.get("kind") == "container":
            return container_graphic_dict(i, i + 1, it)
        if visible_labels:
            return labeled_graphic_dict(i, i + 1, it["bounds"], it["name"], it["notes"])
        return graphic_dict(i + 1, it["bounds"], it["name"], it["notes"])

    sheet = {
        "ActiveLayerIndex": 0,
        "AutoAdjust": 6,
        "AutosizingMargin": 1,
        "BackgroundGraphic": {
            "Bounds": canvas,
            "Class": "GraffleShapes.CanvasBackgroundGraphic",
            "ID": 0,
            "Style": {"shadow": {"Draws": "NO"}, "stroke": {"Draws": "NO"}},
        },
        "BaseZoom": 0,
        "CanvasDimensionsOrigin": "{0, 0}",
        "CanvasOrigin": "{0, 0}",
        "CanvasSize": size,
        "CanvasSizingMode": 1,
        "ColumnAlign": 0,
        "ColumnSpacing": 36.0,
        "DisplayScale": "1.0 pt = 1.0 px",
        "GraphicsList": [graphic(i, it) for i, it in enumerate(items)],
        "GridInfo": {"ShowsGrid": "YES", "SnapsToGrid": "YES"},
        "KeepToScale": False,
        "Layers": [{"Lock": False, "Name": "Layer 1", "Print": True, "View": True}],
        "Orientation": 2,
        "PrintOnePage": False,
        "RowAlign": 0,
        "RowSpacing": 36.0,
        "SheetTitle": "Canvas 1",
        "UniqueID": 1,
        "VPages": 1,
    }
    doc = {
        "ApplicationVersion": ["com.omnigroup.OmniGraffle7.MacAppStore", "192.21"],
        "GraphDocumentVersion": 16,
        "GuidesLocked": "NO",
        "GuidesVisible": "YES",
        "ImageCounter": n + 1,
        "ImageLinkBack": [{} for _ in range(n)],
        "ImageList": [f"image{i + 1}.{image_ext}" for i in range(n)],
        "LinksVisible": "NO",
        "MagnetsVisible": "NO",
        "MasterSheets": [],
        "ModificationDate": "2026-04-30 12:00:00 +0000",
        "Modifier": "AWS-OmniGraffle-Stencils",
        "MovementHandleVisible": "NO",
        "NotesVisible": "NO",
        "OriginVisible": "NO",
        "PageBreaks": "NO",
        "ReadOnly": "NO",
        "Sheets": [sheet],
        "SmartAlignmentGuidesActive": "NO",
        "SmartDistanceGuidesActive": "NO",
        "UseEntirePage": False,
        "useNotesKey": True,
    }
    return gzip.compress(plistlib.dumps(doc))


# --- stencil assembly -------------------------------------------------------

GRID_COLS = 10
GRID_GAP = 20.0


def _render_icons(svgs: list[Path], out_dir: Path, ext: str,
                  as_png: bool) -> list[tuple[float, float]]:
    """Render every svg into out_dir/imageN.<ext> (parallel; rsvg is
    single-threaded per call) and return each icon's (width, height).
    Drops stale images first so a shrunk icon set leaves no orphans."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("image*.*"):
        old.unlink()

    def work(arg):
        i, svg = arg
        render(svg, out_dir / f"image{i + 1}.{ext}", as_png)
        return svg_size(svg)

    with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
        return list(pool.map(work, enumerate(svgs)))


def build_stencil(svgs: list[Path], out_dir: Path, as_png: bool,
                  visible_labels: bool = False,
                  metadata: dict[str, dict] | None = None,
                  category: str | None = None) -> int:
    """Render every svg in `svgs` into a single .gstencil at out_dir."""
    if not svgs:
        return 0
    ext = "png" if as_png else "pdf"
    sizes = _render_icons(svgs, out_dir, ext, as_png)

    # uniform cell sized to the largest icon, so mixed sizes never overlap
    label_h = 36.0 if visible_labels else 0.0
    cell_w = max(max(w, 160.0) if visible_labels else w for w, h in sizes) + GRID_GAP
    cell_h = max(h for w, h in sizes) + GRID_GAP + label_h

    items = []
    max_right = max_bottom = 0.0
    for i, (svg, (w, h)) in enumerate(zip(svgs, sizes)):
        col, row = i % GRID_COLS, i // GRID_COLS
        x = col * cell_w
        y = row * cell_h
        max_right = max(max_right, x + w)
        max_bottom = max(max_bottom, y + h + label_h)
        official_name = derive_name(svg.stem)
        name = searchable_name(official_name, metadata or {}, category)
        items.append({"bounds": fmt_bounds(x, y, w, h), "name": name, "notes": name})

    (out_dir / "data.plist").write_bytes(
        build_plist(items, ext, max_right, max_bottom, visible_labels))
    return len(items)


GROUP_COLS = 4
GROUP_BOX_W = 200.0
GROUP_BOX_H = 160.0
GROUP_BOX_GAP = 30.0


def build_group_stencil(svgs: list[Path], out_dir: Path, as_png: bool,
                        metadata: dict[str, dict] | None = None,
                        category: str | None = None) -> int:
    """Render group icons as resizable AWS container shapes (border + corner
    icon + label) rather than plain labelled badges."""
    if not svgs:
        return 0
    ext = "png" if as_png else "pdf"
    sizes = _render_icons(svgs, out_dir, ext, as_png)

    cell_w = GROUP_BOX_W + GROUP_BOX_GAP
    cell_h = GROUP_BOX_H + GROUP_BOX_GAP

    items = []
    max_right = max_bottom = 0.0
    for i, (svg, (iw, ih)) in enumerate(zip(svgs, sizes)):
        col, row = i % GROUP_COLS, i // GROUP_COLS
        x, y = col * cell_w, row * cell_h
        max_right = max(max_right, x + GROUP_BOX_W)
        max_bottom = max(max_bottom, y + GROUP_BOX_H)
        bounds = fmt_bounds(x, y, GROUP_BOX_W, GROUP_BOX_H)
        color, border, placement = group_style(svg.stem)
        official_name = derive_name(svg.stem)
        name = searchable_name(official_name, metadata or {}, category)
        items.append({"bounds": bounds, "name": name, "notes": name,
                      "kind": "container", "icon_w": iw, "icon_h": ih,
                      "color": color, "border": border, "placement": placement})

    (out_dir / "data.plist").write_bytes(
        build_plist(items, ext, max_right, max_bottom))
    return len(items)


def sorted_svgs(paths) -> list[Path]:
    """Light icons only, sorted by derived name, deduped on (name)."""
    seen: dict[str, Path] = {}
    for p in sorted(paths):
        if is_dark(p):
            continue
        key = derive_name(p.stem)
        if key in seen:
            print(f"warning: name collision {key!r}: keeping {seen[key].name}, "
                  f"dropping {p.name}", file=sys.stderr)
            continue
        seen[key] = p  # first (alphabetical) wins
    return [seen[k] for k in sorted(seen, key=str.lower)]


def with_category_icons(groups: list[tuple[str, list[Path]]],
                        category_icons: list[Path]) -> list[tuple[str, list[Path]]]:
    icons_by_name = {normalize_category(derive_name(icon.stem)): icon for icon in category_icons}
    merged: list[tuple[str, list[Path]]] = []
    for label, svgs in groups:
        category = normalize_category(label)
        icon = icons_by_name.get(category)
        merged.append((label, ([icon] if icon else []) + svgs))
    return merged


def dedupe_svgs(svgs: list[Path]) -> list[Path]:
    """Deduplicate a mixed list by derived OmniGraffle name."""
    seen: dict[str, Path] = {}
    for svg in svgs:
        key = derive_name(svg.stem)
        if key in seen:
            continue
        seen[key] = svg
    return [seen[k] for k in sorted(seen, key=str.lower)]


# --- collection discovery ---------------------------------------------------

_DATE_RE = re.compile(r"_(\d{2})(\d{2})(\d{4})")  # AWS packs are dated MMDDYYYY


def _date_key(p: Path):
    m = _DATE_RE.search(p.name)
    if m:
        mm, dd, yyyy = m.groups()
        return (1, yyyy + mm + dd)  # chronological, sortable
    return (0, p.name)


def find_dir(root: Path, pattern: str) -> Path | None:
    matches = sorted(root.glob(pattern))
    if not matches:
        return None
    if len(matches) > 1:
        chosen = max(matches, key=_date_key)  # newest dated pack wins
        print(f"warning: {len(matches)} matches for {pattern!r}; using "
              f"{chosen.name}", file=sys.stderr)
        return chosen
    return matches[0]


# Each collector returns the icons it selected (light-only, deduped within the
# collection) so both the per-category build and the combined build share logic.

def collect_service(root: Path, size: str) -> list[tuple[str, list[Path]]]:
    base = find_dir(root, "Architecture-Service-Icons*")
    if not base:
        return []
    out = []
    for cat in sorted(p for p in base.iterdir() if p.is_dir()):
        size_dir = cat / size
        svgs = sorted_svgs(size_dir.glob("*.svg")) if size_dir.is_dir() else []
        if svgs:
            out.append((derive_name(cat.name) or cat.name, svgs))
    return out


def collect_resource(root: Path) -> list[tuple[str, list[Path]]]:
    base = find_dir(root, "Resource-Icons*")
    if not base:
        return []
    out = []
    for cat in sorted(p for p in base.iterdir() if p.is_dir()):
        svgs = sorted_svgs(cat.rglob("*.svg"))  # rglob handles General-Icons subdirs
        if svgs:
            out.append((derive_name(cat.name) or cat.name, svgs))
    return out


def collect_group(root: Path) -> list[Path]:
    base = find_dir(root, "Architecture-Group-Icons*")
    return sorted_svgs(base.glob("*.svg")) if base else []


def collect_category(root: Path, size: str) -> list[Path]:
    base = find_dir(root, "Category-Icons*")
    if not base:
        return []
    size_dir = find_dir(base, f"*_{size}") or find_dir(base, "*_64")
    if not size_dir or not size_dir.is_dir():
        return []
    return sorted_svgs(size_dir.glob("*.svg"))


def _do_collection(prefix: str, dest_name: str,
                   groups: list[tuple[str, list[Path]]], out: Path, as_png: bool,
                   visible_labels: bool, metadata: dict[str, dict]) -> list[str]:
    """Build one .gstencil per category group under out/<dest_name>."""
    dest = out / dest_name
    return [
        f"  {prefix}/{normalize_category(label)}: "
        f"{build_stencil(svgs, dest / f'{normalize_category(label)}.gstencil', as_png, visible_labels, metadata, label)}"
        for label, svgs in groups
    ]


def do_service(root: Path, out: Path, as_png: bool, size: str,
               visible_labels: bool, metadata: dict[str, dict]) -> list[str]:
    return _do_collection("Service", "Architecture Service Icons",
                          collect_service(root, size), out, as_png,
                          visible_labels, metadata)


def do_resource(root: Path, out: Path, as_png: bool,
                visible_labels: bool, metadata: dict[str, dict]) -> list[str]:
    return _do_collection("Resource", "Resource Icons",
                          collect_resource(root), out, as_png,
                          visible_labels, metadata)


def do_group(root: Path, out: Path, as_png: bool,
             visible_labels: bool) -> list[str]:
    svgs = collect_group(root)
    if not svgs:
        return []
    return [f"  Group Icons: {build_stencil(svgs, out / 'Group Icons.gstencil', as_png, visible_labels)}"]


def do_category(root: Path, out: Path, as_png: bool, size: str,
                visible_labels: bool) -> list[str]:
    svgs = collect_category(root, size)
    if not svgs:
        return []
    return [f"  Category Icons: {build_stencil(svgs, out / 'Category Icons.gstencil', as_png, visible_labels)}"]


def do_combined(root: Path, out: Path, as_png: bool,
                service_size: str, category_size: str,
                visible_labels: bool, metadata: dict[str, dict]) -> list[str]:
    """One big stencil holding every icon from all four collections."""
    svgs: list[Path] = []
    for _, group in collect_service(root, service_size):
        svgs += group
    for _, group in collect_resource(root):
        svgs += group
    svgs += collect_group(root)
    svgs += collect_category(root, category_size)
    if not svgs:
        return []
    n = build_stencil(svgs, out / "AWS All Icons.gstencil", as_png,
                      visible_labels, metadata, "All Services")
    return [f"  AWS All Icons: {n}"]


def lucid_groups(root: Path, service_size: str,
                 category_size: str) -> list[tuple[str, list[Path]]]:
    """Return Lucid-style AWS category groups.

    The source AWS pack splits services, resources, group icons, and category
    badges into separate folders. This folds them into one category vocabulary
    so OmniGraffle's stencil sidebar behaves more like Lucidchart's AWS picker.
    """
    grouped: dict[str, list[Path]] = {category: [] for category in _LUCID_CATEGORY_ORDER}
    grouped["General / Groups"] = collect_group(root)

    for label, svgs in collect_service(root, service_size):
        grouped.setdefault(normalize_category(label), []).extend(svgs)
    for label, svgs in collect_resource(root):
        grouped.setdefault(normalize_category(label), []).extend(svgs)

    category_icons = collect_category(root, category_size)
    groups = [(category, dedupe_svgs(svgs)) for category, svgs in grouped.items() if svgs]
    return with_category_icons(groups, category_icons)


def do_lucid(root: Path, out: Path, as_png: bool,
             service_size: str, category_size: str,
             metadata: dict[str, dict]) -> list[str]:
    groups = lucid_groups(root, service_size, category_size)
    log: list[str] = []
    all_svgs: list[Path] = []
    group_svgs = collect_group(root)
    for category, svgs in groups:
        path = out / f"AWS - {stencil_filename(category)}.gstencil"
        if category == "General / Groups":
            # Render as real resizable AWS containers, not labelled badges.
            n = build_group_stencil(group_svgs, path, as_png, metadata, category)
        else:
            n = build_stencil(svgs, path, as_png,
                              visible_labels=True, metadata=metadata, category=category)
        log.append(f"  AWS - {category}: {n}")
        all_svgs.extend(svgs)

    all_svgs = dedupe_svgs(all_svgs)
    n = build_stencil(all_svgs, out / "AWS - All Services.gstencil", as_png,
                      visible_labels=True, metadata=metadata, category="All Services")
    return [f"  AWS - All Services: {n}"] + log


# --- main -------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path, help="root of the AWS icon download")
    ap.add_argument("output", type=Path, help="output directory for the .gstencil set")
    ap.add_argument("--only",
                    choices=["service", "resource", "group", "category", "combined"],
                    action="append", help="limit to one or more collections (repeatable)")
    ap.add_argument("--combined", action="store_true",
                    help="also build one big 'AWS All Icons.gstencil' with every icon")
    ap.add_argument("--service-size", default="64", choices=["16", "32", "48", "64"],
                    help="which service-icon size to embed (default 64)")
    ap.add_argument("--category-size", default="64", choices=["16", "32", "48", "64"],
                    help="which category-icon size to embed (default 64)")
    ap.add_argument("--png", action="store_true",
                    help="embed raster PNG instead of vector PDF")
    ap.add_argument("--visible-labels", action="store_true",
                    help="drop each stencil item as an icon with a visible label below it")
    ap.add_argument("--lucid", action="store_true",
                    help="generate Lucid-style AWS stencils with aliases and category badges folded into category stencils")
    ap.add_argument("--metadata", type=Path,
                    help="metadata JSON file with official names and aliases")
    ap.add_argument("--clean", action="store_true",
                    help="remove the output directory before generating")
    args = ap.parse_args()

    if not shutil.which("rsvg-convert"):
        print("error: rsvg-convert not found. Install it with 'brew install librsvg'",
              file=sys.stderr)
        return 1
    if not args.source.is_dir():
        print(f"error: {args.source} is not a directory", file=sys.stderr)
        return 1

    metadata = load_metadata(args.metadata)

    if args.lucid:
        if args.clean and args.output.exists():
            shutil.rmtree(args.output)
        args.output.mkdir(parents=True, exist_ok=True)
        print("Building Lucid-style AWS stencils ...")
        log = do_lucid(args.source, args.output, args.png, args.service_size,
                       args.category_size, metadata)
        print("\n".join(log))
        total = sum(int(line.rsplit(": ", 1)[1]) for line in log)
        print(f"\nDone: {len(log)} stencils, {total} icons -> {args.output}")
        return 0

    want = set(args.only) if args.only else {"service", "resource", "group", "category"}
    if args.combined:
        want.add("combined")

    # each collection writes to a distinct, separable target under output
    targets = {
        "service": args.output / "Architecture Service Icons",
        "resource": args.output / "Resource Icons",
        "group": args.output / "Group Icons.gstencil",
        "category": args.output / "Category Icons.gstencil",
        "combined": args.output / "AWS All Icons.gstencil",
    }
    if args.clean:
        if args.only:  # scope the clean to just what we're (re)building
            for c in want:
                if targets[c].exists():
                    shutil.rmtree(targets[c])
        elif args.output.exists():
            shutil.rmtree(args.output)
    args.output.mkdir(parents=True, exist_ok=True)
    log: list[str] = []
    if "service" in want:
        print("Building service icons ...")
        log += do_service(args.source, args.output, args.png, args.service_size,
                          args.visible_labels, metadata)
    if "resource" in want:
        print("Building resource icons ...")
        log += do_resource(args.source, args.output, args.png, args.visible_labels,
                           metadata)
    if "group" in want:
        print("Building group icons ...")
        log += do_group(args.source, args.output, args.png, args.visible_labels)
    if "category" in want:
        print("Building category icons ...")
        log += do_category(args.source, args.output, args.png, args.category_size,
                           args.visible_labels)
    if "combined" in want:
        print("Building combined stencil ...")
        log += do_combined(args.source, args.output, args.png,
                           args.service_size, args.category_size,
                           args.visible_labels, metadata)

    print("\n".join(log))
    total = sum(int(line.rsplit(": ", 1)[1]) for line in log)
    print(f"\nDone: {len(log)} stencils, {total} icons -> {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

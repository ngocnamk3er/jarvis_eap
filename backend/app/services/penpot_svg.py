"""Draw a screen in Penpot from SVG, for the BA agent's `penpot_draw_svg` tool.

A small model writes SVG well but guesses Penpot's plugin API badly (read-only width, font weights, what may take
children...). So the model writes SVG, and this module turns it into Penpot layers with code that is known to work:
the SVG is read and its values checked here (colours, numbers, font weights, empty texts), and one fixed script
(RUNTIME) draws the result, each element in a try of its own, so one bad element is reported, not the whole screen.

- rect, circle, ellipse: Penpot shapes; text: editable Penpot text in Penpot's default font (Source Sans Pro);
  <g> with an id: a named group; an element's id becomes its layer name; <image> with a data: URI: a rectangle
  filled with the image (Penpot's import cannot take images: it gives a group it cannot read back).
- Anything else drawable (path, line, polygon, polyline, a gradient fill, a transform other than translate) goes
  through Penpot's own SVG import, on its own, so Penpot turns it into paths.
- Penpot's own import is not used for the whole SVG: it makes texts uneditable (svg-raw) and drops the ids.
- What goes to Penpot's import is checked first and rebuilt from what passed (clean()): a malformed path
  ("M0 0 z34A") makes it loop until its tab crashes (Penpot 2.18), losing what the tab had not saved yet. So path
  data, points and transforms must follow their grammar, numbers be finite, images be data: URIs, and styles are
  written out as attributes (no <style>, no filters).
- A drawing is sent in parts of at most PART_BYTES: Penpot's MCP server refuses a request over ~100 kB (413).
"""
from __future__ import annotations

import base64
import copy
import json
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

SVG_NS = "http://www.w3.org/2000/svg"
WEIGHTS = (200, 300, 400, 600, 700, 900)  # Penpot's default font has these only (checked on Penpot 2.18)
# Where a text's top is, from its SVG y and font size (Penpot places a text by its top; measured on Penpot 2.18
# against Chromium drawing the same SVG in the same font, within 2 px at 16 and 32 px): alphabetic baseline,
# middle, central, hanging; and how much a larger tspan on the first line lowers it (per px of extra size).
BASELINE = 0.9
MIDDLE = 0.77
CENTRAL = 0.58
HANGING = 0.12
LARGER_FIRST_LINE = 0.62
MAX_SIDE = 20_000
MAX_LAYERS = 1500
NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
INHERITED = ("fill", "fill-opacity", "stroke", "stroke-width", "stroke-opacity", "font-size", "font-weight",
             "text-anchor", "dominant-baseline", "visibility")
OWN = ("opacity", "display", "transform", "alignment-baseline")
DEFS = {"defs", "linearGradient", "radialGradient", "style", "symbol", "pattern", "clipPath", "mask", "filter",
        "marker"}
IMPORTED_DEFS = {"linearGradient", "radialGradient", "symbol", "pattern", "clipPath", "mask", "marker"}
SKIPPED = DEFS | {"title", "desc", "metadata", "script"}
RAW = {"path", "line", "polygon", "polyline", "use"}
NAMED = {
    "black": "#000000", "white": "#FFFFFF", "red": "#FF0000", "green": "#008000", "blue": "#0000FF",
    "yellow": "#FFFF00", "orange": "#FFA500", "purple": "#800080", "gray": "#808080", "grey": "#808080",
    "silver": "#C0C0C0", "navy": "#000080", "teal": "#008080", "maroon": "#800000", "olive": "#808000",
    "lime": "#00FF00", "aqua": "#00FFFF", "cyan": "#00FFFF", "fuchsia": "#FF00FF", "magenta": "#FF00FF",
    "pink": "#FFC0CB", "brown": "#A52A2A", "gold": "#FFD700", "indigo": "#4B0082", "violet": "#EE82EE",
    "lightgray": "#D3D3D3", "lightgrey": "#D3D3D3", "darkgray": "#A9A9A9", "darkgrey": "#A9A9A9",
    "whitesmoke": "#F5F5F5", "gainsboro": "#DCDCDC", "transparent": None, "none": None,
}


PART_BYTES = 60_000  # JSON-escaped size of one part's operations (Vietnamese text escapes to several bytes a letter)
PART_LAYERS = 250  # ~10 s of drawing on Penpot 2.18; its MCP server gives up on a call after 120 s
MAX_RAW_BYTES = 50_000  # one element for Penpot's import
MAX_COORD = 1e6
NUMBER_RE = re.compile(NUMBER)
PATH_ARGS = {"m": 2, "l": 2, "t": 2, "h": 1, "v": 1, "c": 6, "s": 4, "q": 4, "a": 7, "z": 0}
TRANSFORM_ARGS = {"matrix": (6,), "translate": (1, 2), "scale": (1, 2), "rotate": (1, 3), "skewX": (1,),
                  "skewY": (1,)}
RAW_TAGS = {"g", "path", "line", "polygon", "polyline", "rect", "circle", "ellipse", "text", "tspan", "use",
            "svg", "a", "defs", "linearGradient", "radialGradient", "stop", "symbol", "clipPath", "mask", "pattern",
            "marker"}
NUMERIC = {"x", "y", "width", "height", "cx", "cy", "r", "rx", "ry", "x1", "y1", "x2", "y2", "fx", "fy", "dx", "dy",
           "offset", "stroke-width", "opacity", "fill-opacity", "stroke-opacity", "stop-opacity", "font-size",
           "stroke-miterlimit", "refX", "refY", "markerWidth", "markerHeight"}
PAINTS = {"fill", "stroke", "stop-color", "color"}
KEYWORDS = {"stroke-linecap": {"butt", "round", "square"}, "stroke-linejoin": {"miter", "round", "bevel"},
            "fill-rule": {"nonzero", "evenodd"}, "clip-rule": {"nonzero", "evenodd"},
            "text-anchor": {"start", "middle", "end"}, "font-weight": None, "stroke-dasharray": None,
            "visibility": None, "display": None}
WRITTEN_OUT = ("fill", "stroke", "stroke-width", "fill-opacity", "stroke-opacity", "opacity", "font-size",
               "font-weight", "text-anchor", "stroke-linecap", "stroke-linejoin", "fill-rule", "stop-color",
               "stop-opacity", "stroke-dasharray")


def _path_ok(d: str) -> bool:
    """d follows the SVG path grammar: it starts with a moveto, every command has whole sets of finite arguments,
    arc flags are 0 or 1. Penpot 2.18 loops forever on some broken ones."""
    n = len(d)
    if n > 40_000:
        return False
    i, cmd, segments, drawn = 0, "", 0, False

    def sep(i: int) -> int:
        while i < n and d[i] in " \t\r\n,":
            i += 1
        return i

    while True:
        i = sep(i)
        if i >= n:
            return drawn  # "M10 10" alone draws nothing, and Penpot gives an empty group it cannot read back
        c = d[i]
        if c.isalpha():
            if c.lower() not in PATH_ARGS or (not cmd and c.lower() != "m"):
                return False
            new, cmd, i = True, c.lower(), i + 1
            if cmd == "z":
                drawn = drawn or segments > 0
                continue
        elif not cmd or cmd == "z":
            return False
        else:
            new = False
        for j in range(PATH_ARGS[cmd]):
            i = sep(i)
            if cmd == "a" and j in (3, 4):
                if i < n and d[i] in "01":
                    i += 1
                    continue
                return False
            m = NUMBER_RE.match(d, i)
            v = _float(m.group(0)) if m else None
            if v is None or abs(v) > MAX_COORD:
                return False
            i = m.end()
        segments += 1
        drawn = drawn or cmd != "m" or not new  # a moveto's extra pairs are linetos
        if segments > 10_000:
            return False


def _points_ok(points: str) -> bool:
    if re.sub(rf"{NUMBER}|[\s,]", "", points):
        return False
    nums = [_float(v) for v in NUMBER_RE.findall(points)]
    return 4 <= len(nums) <= 20_000 and len(nums) % 2 == 0 and all(v is not None and abs(v) <= MAX_COORD for v in nums)


def _transform_ok(transform: str) -> bool:
    rest = transform.strip()
    if not rest:
        return True
    while rest:
        m = re.match(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^()]*)\)[\s,]*", rest)
        if not m:
            return False
        args = m.group(2).strip()
        if re.sub(rf"{NUMBER}|[\s,]", "", args):
            return False
        nums = [_float(v) for v in NUMBER_RE.findall(args)]
        if len(nums) not in TRANSFORM_ARGS[m.group(1)] or any(v is None or abs(v) > MAX_COORD for v in nums):
            return False
        rest = rest[m.end():]
    return True


class SvgError(ValueError):
    """The SVG cannot be drawn at all (not SVG, no size): said to the model so it can write it again."""


@dataclass
class Drawing:
    width: float
    height: float
    ops: list[dict[str, Any]]
    notes: list[str] = field(default_factory=list)  # what was not drawn as asked, for the model


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _float(text: str) -> float | None:
    try:
        n = float(text)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and abs(n) < 1e7 else None


def _num(value: Any, default: float | None = 0.0, of: float | None = None) -> float | None:
    """'24', '24px', '24.5', '1.5em', '50%' (of `of`) as a number, the first one of a list ('10 20'); default when
    missing or not a number."""
    if value is None:
        return default
    m = re.match(rf"\s*({NUMBER})\s*(px|%|pt|em|rem)?(?:[\s,]|$)", str(value), re.I)
    n = _float(m.group(1)) if m else None
    if n is None:
        return default
    unit = (m.group(2) or "").lower()
    if unit == "%":
        return n / 100 * of if of is not None else default
    return n * {"pt": 4 / 3, "em": 16.0, "rem": 16.0}.get(unit, 1.0)


def _color(value: str | None) -> tuple[str | None, float, bool]:
    """(hex '#RRGGBB' or None for no paint, opacity, understood)."""
    if value is None:
        return None, 1.0, True
    v = value.strip().lower().replace("!important", "").strip()
    if v in NAMED:
        return NAMED[v], 1.0, True
    m = re.fullmatch(r"#([0-9a-f]{3,8})", v)
    if m and len(m.group(1)) in (3, 4, 6, 8):
        h = m.group(1)
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        alpha = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
        return "#" + h[:6].upper(), round(alpha, 3), True
    m = re.fullmatch(r"rgba?\(([^)]*)\)", v)
    if m:
        parts = [p for p in re.split(r"[,\s/]+", m.group(1).strip()) if p]
        nums = [(_float(p[:-1]) if p.endswith("%") else _float(p)) for p in parts]
        if len(parts) in (3, 4) and None not in nums:
            rgb = [round(n * 2.55) if p.endswith("%") else round(n) for p, n in zip(parts[:3], nums[:3])]
            alpha = (nums[3] / 100 if parts[3].endswith("%") else nums[3]) if len(parts) == 4 else 1.0
            return ("#" + "".join(f"{max(0, min(255, c)):02X}" for c in rgb), round(max(0.0, min(1.0, alpha)), 3),
                    True)
    return None, 1.0, False


def _declarations(text: str) -> dict[str, str]:
    out = {}
    for decl in text.split(";"):
        if ":" in decl:
            k, v = decl.split(":", 1)
            if k.strip() and v.strip():
                out[k.strip().lower()] = v.strip()
    return out


def _css_rules(root: ET.Element) -> list[tuple[str | None, frozenset[str], str | None, dict[str, str]]]:
    """Rules of the SVG's <style> blocks with simple selectors (tag, .class, #id and their mix); others are left."""
    rules = []
    for el in root.iter():
        if _local(el.tag) != "style":
            continue
        css = re.sub(r"/\*.*?\*/", "", "".join(el.itertext()), flags=re.S)
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            decls = _declarations(body)
            for sel in selectors.split(","):
                m = re.fullmatch(r"\s*([a-zA-Z][\w-]*)?((?:[.#][\w-]+)*)\s*", sel)
                if not m or not sel.strip():
                    continue
                parts = re.findall(r"([.#])([\w-]+)", m.group(2))
                rules.append((m.group(1), frozenset(c for k, c in parts if k == "."),
                              next((c for k, c in parts if k == "#"), None), decls))
    return rules


def _weight(value: str | None) -> int:
    v = (value or "400").strip().lower()
    n = {"normal": 400, "bold": 700, "bolder": 700, "lighter": 300, "medium": 600, "semibold": 600,
         "light": 300, "thin": 200, "black": 900, "heavy": 900}.get(v)
    if n is None:
        n = _num(v, 400.0) or 400.0
    return min(WEIGHTS, key=lambda w: (abs(w - n), -w))  # 500 → 600: medium reads as semi-bold, not regular


def _translate(transform: str | None) -> tuple[float, float] | None:
    """(dx, dy) when the transform is only translate()s (or missing); None for anything else."""
    if not transform or not transform.strip():
        return 0.0, 0.0
    dx = dy = 0.0
    pattern = rf"translate\(\s*({NUMBER})(?:\s*,?\s*({NUMBER}))?\s*\)"
    for m in re.finditer(pattern, transform):
        x, y = _float(m.group(1)), _float(m.group(2) or "0")
        if x is None or y is None:
            return None
        dx, dy = dx + x, dy + y
    rest = re.sub(pattern, "", transform)
    return (dx, dy) if not rest.strip(" ,") else None


def _defs(el: ET.Element) -> list[ET.Element]:
    """Gradients, symbols, clips... an imported element may refer to, each once (the content of a <defs>, not the
    <defs> itself; no <style> or <filter>)."""
    found = []
    for child in el:
        tag = _local(child.tag)
        if tag in IMPORTED_DEFS:
            found.append(child)
        elif tag not in ("style", "filter", "script"):
            found += _defs(child)
    return found


class _Reader:
    def __init__(self, root: ET.Element, sx: float, sy: float, ox: float, oy: float, w: float, h: float):
        self.root, self.sx, self.sy, self.ox, self.oy, self.w, self.h = root, sx, sy, ox, oy, w, h
        self.notes: list[str] = []
        self.count = 0
        self.layers = 0
        self.rules = _css_rules(root)
        self.def_ids: set[str] = set()
        self.defs: list[ET.Element] = []
        for d in _defs(root):
            self.def_ids |= {e.get("id") for e in d.iter() if e.get("id")}
        for d in _defs(root):
            clean = self.clean(d, {}, [])
            if clean is not None:
                self.defs.append(clean)

    def style(self, el: ET.Element, inherited: dict[str, str]) -> dict[str, str]:
        """The element's presentation values: inherited ones, then its attributes, then <style> rules that match
        it, then its style="..."."""
        st = {k: v for k, v in inherited.items() if k in INHERITED}
        for k in (*INHERITED, *OWN, "font-family"):
            if el.get(k) is not None:
                st[k] = el.get(k)
        classes = set((el.get("class") or "").split())
        tag = _local(el.tag)
        for r_tag, r_classes, r_id, decls in self.rules:
            if (r_tag in (None, tag)) and r_classes <= classes and (r_id in (None, el.get("id"))) \
                    and (r_tag or r_classes or r_id):
                st.update(decls)
        st.update(_declarations(el.get("style") or ""))
        return st

    def name(self, el: ET.Element, fallback: str) -> str:
        self.count += 1
        n = re.sub(r"\s+", " ", el.get("id") or el.get("data-name") or el.get("aria-label") or "").strip()
        return n[:120] or f"{fallback}-{self.count}"

    def px(self, x: float, dx: float) -> float:
        return round((x + dx - self.ox) * self.sx, 2)

    def py(self, y: float, dy: float) -> float:
        return round((y + dy - self.oy) * self.sy, 2)

    def paint(self, st: dict[str, str], what: str, default: str | None, name: str) -> list[dict[str, Any]] | None:
        """[fill] / [stroke] / [] (no paint); None when the paint needs Penpot's own import (a gradient)."""
        value = st.get(what, default)
        if value is not None and value.strip().startswith("url("):
            return None
        color, alpha, ok = _color(value)
        if not ok:
            self.notes.append(f"{name}: {what} '{value}' is not a colour I know; left without {what}")
        if not color:
            return []
        opacity = alpha * (_num(st.get(f"{what}-opacity"), 1.0) or 0.0)
        if what == "fill":
            return [{"fillColor": color, "fillOpacity": round(max(0.0, min(1.0, opacity)), 3)}]
        width = (_num(st.get("stroke-width"), 1.0) or 0.0) * self.sx
        if width <= 0:
            return []
        return [{"strokeColor": color, "strokeOpacity": round(max(0.0, min(1.0, opacity)), 3),
                 "strokeWidth": round(min(width, 1000.0), 2), "strokeStyle": "solid", "strokeAlignment": "center"}]

    def clean(self, el: ET.Element, inherited: dict[str, str], why: list[str]) -> ET.Element | None:
        """A copy of el for Penpot's import with only what is known to be safe: drawing tags, finite numbers, path data
        and transforms that follow their grammar, colours it can read, url(#id) to defs that exist, data: images.
        Styles (inherited, from <style>, style="...") are written out as attributes. None when el cannot be imported;
        why says what was wrong."""
        tag = _local(el.tag)
        if tag not in RAW_TAGS:
            if tag == "image":
                why.append("an image inside a rotated or scaled group is not drawn; put it outside the group")
            return None
        st = self.style(el, inherited)
        if st.get("display", "").strip().lower() == "none" or \
                st.get("visibility", "").strip().lower() in ("hidden", "collapse"):
            return None
        out = ET.Element(f"{{{SVG_NS}}}{tag}")
        for k, v in el.attrib.items():
            key = k.rsplit("}", 1)[-1]
            v = v.strip()
            if key in ("style", "class", "filter") or key.startswith("on") or key in PAINTS | set(KEYWORDS):
                continue  # written out below from the computed style, or dropped
            if key == "id":
                out.set("id", re.sub(r"[^\w.:-]", "-", v)[:120])
            elif key in NUMERIC:
                n = _num(v, None, of=100.0)
                if n is not None and abs(n) <= MAX_COORD:
                    out.set(key, v if re.fullmatch(rf"{NUMBER}(%|px)?", v) else f"{n:g}")
            elif key in ("transform", "gradientTransform", "patternTransform"):
                if not _transform_ok(v):
                    if key == "transform":
                        why.append(f"transform '{v[:60]}' is not valid")
                        return None
                    continue
                out.set(key, v)
            elif key == "d":
                if not _path_ok(v):
                    why.append("its path data (d) is not valid SVG")
                    return None
                out.set("d", v)
            elif key == "points":
                if not _points_ok(v):
                    why.append("its points are not pairs of numbers")
                    return None
                out.set("points", v)
            elif key == "href":
                if tag != "use" or not re.fullmatch(r"#[\w.:-]+", v) or v[1:] not in self.def_ids:
                    why.append(f"<{tag}> refers to '{v[:60]}', which is not a symbol of this SVG")
                    return None
                out.set("href", v)
            elif key == "viewBox":
                nums = [_float(x) for x in NUMBER_RE.findall(v)]
                if len(nums) == 4 and None not in nums and nums[2] > 0 and nums[3] > 0:
                    out.set("viewBox", " ".join(f"{x:g}" for x in nums))
            elif key in ("gradientUnits", "spreadMethod", "patternUnits", "preserveAspectRatio", "clip-path", "mask",
                         "marker-start", "marker-mid", "marker-end", "orient", "markerUnits", "clipPathUnits"):
                if key in ("clip-path", "mask") or key.startswith("marker-"):
                    m = re.fullmatch(r"url\(\s*#([\w.:-]+)\s*\)", v)
                    if m and m.group(1) in self.def_ids:
                        out.set(key, v)
                elif re.fullmatch(r"[\w\s.-]{1,40}", v):
                    out.set(key, v)
        for k in WRITTEN_OUT:
            v = (st.get(k) or el.get(k)) if k in ("stop-color", "stop-opacity") else st.get(k)
            if v is None:
                continue
            v = v.strip()
            if k in PAINTS:
                m = re.fullmatch(r"url\(\s*#([\w.:-]+)\s*\)", v)
                if m:
                    out.set(k, v if m.group(1) in self.def_ids else "none")
                    continue
                color, alpha, ok = _color(v)
                if ok:
                    out.set(k, color or "none")
                    if color and alpha < 1:
                        out.set(f"{k}-opacity" if k != "stop-color" else "stop-opacity", f"{alpha:g}")
            elif k in NUMERIC:
                n = _num(v, None, of=100.0)
                if n is not None and abs(n) <= MAX_COORD:
                    out.set(k, f"{n:g}")
            elif k == "font-weight":
                out.set(k, str(_weight(v)))
            elif k == "stroke-dasharray":
                nums = [_float(x) for x in NUMBER_RE.findall(v)]
                if nums and None not in nums and not re.sub(rf"{NUMBER}|[\s,]|px", "", v) \
                        and all(0 <= x <= MAX_COORD for x in nums):
                    out.set(k, " ".join(f"{x:g}" for x in nums[:50]))
            elif KEYWORDS.get(k) and v in KEYWORDS[k]:
                out.set(k, v)
        if el.text and el.text.strip() and tag in ("text", "tspan"):
            out.text = el.text[:5000]
        for child in el:
            c = self.clean(child, st, why)
            if c is not None:
                c.tail = (child.tail or "")[:5000] if tag in ("text", "tspan") else None
                out.append(c)
        return out

    def raw(self, el: ET.Element, st: dict[str, str], dx: float, dy: float, name: str) -> dict[str, Any]:
        """The element on its own, for Penpot's SVG import: cleaned (clean()), in an SVG of the drawing's size, with
        the defs it may use, so it lands where it was. Penpot's import ignores a viewBox's scale, so the viewBox is
        applied as a transform instead."""
        why: list[str] = []
        clean = self.clean(el, st, why)
        if clean is None:
            self.notes.append(f"{name}: not drawn: {why[0] if why else 'nothing in it can be drawn'}")
            return {"t": "none"}
        svg = ET.Element(f"{{{SVG_NS}}}svg", {"width": f"{self.w:g}", "height": f"{self.h:g}",
                                              "viewBox": f"0 0 {self.w:g} {self.h:g}"})
        if self.defs:
            defs = ET.SubElement(svg, f"{{{SVG_NS}}}defs")
            defs.extend(copy.deepcopy(d) for d in self.defs)
        g = ET.SubElement(svg, f"{{{SVG_NS}}}g")
        moves = []
        if self.sx != 1 or self.sy != 1:
            moves.append(f"scale({self.sx:g} {self.sy:g})")
        if dx - self.ox or dy - self.oy:
            moves.append(f"translate({dx - self.ox:g} {dy - self.oy:g})")
        if moves:
            g.set("transform", " ".join(moves))
        g.append(clean)
        ET.register_namespace("", SVG_NS)
        text = ET.tostring(svg, encoding="unicode")
        if len(text.encode()) > MAX_RAW_BYTES:
            self.notes.append(f"{name}: not drawn: too large for one element ({len(text.encode()) // 1000} kB)")
            return {"t": "none"}
        if why:
            self.notes.append(f"{name}: {'; '.join(dict.fromkeys(why))}")
        self.layers += 1
        return {"t": "svg", "name": name, "svg": text}

    def walk(self, parent: ET.Element, inherited: dict[str, str], dx: float, dy: float) -> list[dict[str, Any]]:
        ops: list[dict[str, Any]] = []
        for el in parent:
            tag = _local(el.tag)
            if not tag or tag in SKIPPED:
                continue
            if self.layers >= MAX_LAYERS:
                self.notes.append(f"More than {MAX_LAYERS} elements: the rest is not drawn. Draw fewer per screen.")
                break
            st = self.style(el, inherited)
            if st.get("display", "").strip().lower() == "none" or \
                    st.get("visibility", "").strip().lower() in ("hidden", "collapse"):
                continue
            move = _translate(st.get("transform"))
            if tag in ("g", "a", "svg", "switch"):
                name = self.name(el, "group") if el.get("id") else ""
                if move is None or (tag == "svg" and el.get("viewBox")):  # a rotation or a scale: Penpot's import
                    ops.append(self.raw(el, inherited, dx, dy, name or self.name(el, "group")))
                    continue
                nx, ny = dx + move[0], dy + move[1]
                if tag == "svg":  # a nested svg: its x, y move its content
                    nx += _num(el.get("x"), 0.0) or 0.0
                    ny += _num(el.get("y"), 0.0) or 0.0
                children = [op for op in self.walk(el, st, nx, ny) if op.get("t") != "none"]
                if name and children:
                    ops.append({"t": "group", "name": name, "children": children})
                else:
                    ops += children
                continue
            if tag == "text":
                ops += self.text(el, st, dx, dy, move)
            elif tag in ("rect", "circle", "ellipse"):
                ops.append(self.shape(tag, el, st, dx, dy, move))
            elif tag == "image":
                ops.append(self.image(el, st, dx, dy, move))
            elif tag in RAW:
                ops.append(self.raw(el, inherited, dx, dy, self.name(el, tag)))
            elif tag == "foreignObject":
                self.notes.append(f"{el.get('id') or 'foreignObject'}: foreignObject (HTML inside SVG) is not drawn; "
                                  "use rect and text")
            else:
                self.notes.append(f"<{tag}> is not drawn (not a drawing element)")
        return [op for op in ops if op.get("t") != "none"]

    def shape(self, tag: str, el: ET.Element, st: dict[str, str], dx: float, dy: float,
              move: tuple[float, float] | None) -> dict[str, Any]:
        name = self.name(el, tag)
        fills, strokes = self.paint(st, "fill", "#000000", name), self.paint(st, "stroke", None, name)
        if move is None or fills is None or strokes is None:
            return self.raw(el, {k: v for k, v in st.items() if k in INHERITED}, dx, dy, name)
        dx, dy = dx + move[0], dy + move[1]
        vw, vh = self.w / self.sx, self.h / self.sy  # the viewBox's size, for percentages
        if tag == "rect":
            w = _num(el.get("width"), 0.0, of=vw) or 0.0
            h = _num(el.get("height"), 0.0, of=vh) or 0.0
            x, y = _num(el.get("x"), 0.0, of=vw) or 0.0, _num(el.get("y"), 0.0, of=vh) or 0.0
            r = _num(el.get("rx"), None, of=vw)
            r = _num(el.get("ry"), 0.0, of=vh) if r is None else r
            op = {"t": "rect", "x": self.px(x, dx), "y": self.py(y, dy), "w": round(w * self.sx, 2),
                  "h": round(h * self.sy, 2), "r": round(max(0.0, min(r or 0.0, w / 2, h / 2)) * self.sx, 2)}
        else:
            cx, cy = _num(el.get("cx"), 0.0, of=vw) or 0.0, _num(el.get("cy"), 0.0, of=vh) or 0.0
            rx = _num(el.get("r") if tag == "circle" else el.get("rx"), 0.0, of=vw) or 0.0
            ry = rx if tag == "circle" else (_num(el.get("ry"), 0.0, of=vh) or 0.0)
            op = {"t": "ellipse", "x": self.px(cx - rx, dx), "y": self.py(cy - ry, dy),
                  "w": round(2 * rx * self.sx, 2), "h": round(2 * ry * self.sy, 2)}
        op.update(name=name, fills=fills, strokes=strokes, opacity=self.opacity(st))
        if op["w"] <= 0 or op["h"] <= 0:
            self.notes.append(f"{name}: no width or height, not drawn")
            return {"t": "none"}
        op["w"], op["h"] = min(op["w"], MAX_SIDE), min(op["h"], MAX_SIDE)
        self.layers += 1
        return op

    def image(self, el: ET.Element, st: dict[str, str], dx: float, dy: float,
              move: tuple[float, float] | None) -> dict[str, Any]:
        name = self.name(el, "image")
        href = (el.get("href") or el.get("{http://www.w3.org/1999/xlink}href") or "").strip()
        m = re.fullmatch(r"data:image/(png|jpe?g|gif|webp);base64,([A-Za-z0-9+/=\s]+)", href)
        if not m:
            self.notes.append(f"{name}: not drawn: an image must be a data:image/png (jpeg, gif, webp);base64 URI, "
                              "not a link; for a picture to come, draw a grey rect with an id saying what it is")
            return {"t": "none"}
        data = re.sub(r"\s+", "", m.group(2))
        try:
            base64.b64decode(data, validate=True)
        except ValueError:
            self.notes.append(f"{name}: not drawn: its base64 data is broken")
            return {"t": "none"}
        if len(data) > MAX_RAW_BYTES:
            self.notes.append(f"{name}: not drawn: the image is over {MAX_RAW_BYTES // 1000} kB; draw a grey rect "
                              "in its place")
            return {"t": "none"}
        if move is None:
            self.notes.append(f"{name}: drawn without its transform (only translate is kept for images)")
            move = (0.0, 0.0)
        dx, dy = dx + move[0], dy + move[1]
        vw, vh = self.w / self.sx, self.h / self.sy
        w, h = _num(el.get("width"), 0.0, of=vw) or 0.0, _num(el.get("height"), 0.0, of=vh) or 0.0
        if w <= 0 or h <= 0:
            self.notes.append(f"{name}: no width or height, not drawn")
            return {"t": "none"}
        mime = "image/jpeg" if m.group(1) in ("jpg", "jpeg") else f"image/{m.group(1)}"
        self.layers += 1
        return {"t": "image", "name": name, "x": self.px(_num(el.get("x"), 0.0, of=vw) or 0.0, dx),
                "y": self.py(_num(el.get("y"), 0.0, of=vh) or 0.0, dy), "w": round(min(w * self.sx, MAX_SIDE), 2),
                "h": round(min(h * self.sy, MAX_SIDE), 2), "mime": mime, "data": data, "opacity": self.opacity(st)}

    def opacity(self, st: dict[str, str]) -> float:
        return round(max(0.0, min(1.0, _num(st.get("opacity"), 1.0) or 0.0)), 3)

    def text(self, el: ET.Element, st: dict[str, str], dx: float, dy: float,
             move: tuple[float, float] | None) -> list[dict[str, Any]]:
        name = self.name(el, "text")
        if move is None:
            return [self.raw(el, {k: v for k, v in st.items() if k in INHERITED}, dx, dy, name)]
        dx, dy = dx + move[0], dy + move[1]
        spans = [t for t in el if _local(t.tag) == "tspan"]
        if spans and not (el.text or "").strip():  # the text starts in its first tspan: its style is the base
            st = self.style(spans[0], st)
        text, ranges, line_dy = self.text_content(el, st)
        if not text:
            return []  # Penpot's createText("") gives null
        vw, vh = self.w / self.sx, self.h / self.sy
        size = self.font_size(st)
        fills = self.paint(st, "fill", "#000000", name)
        first = lambda attr: el.get(attr) if el.get(attr) is not None else next(  # noqa: E731
            (t.get(attr) for t in spans if t.get(attr) is not None), None)
        x = _num(first("x"), 0.0, of=vw) or 0.0
        y = (_num(first("y"), 0.0, of=vh) or 0.0) + (_num(el.get("dy"), 0.0) or 0.0)
        if el.get("y") is None and spans and spans[0].get("y") is None:
            y += _num(spans[0].get("dy"), 0.0) or 0.0
        base = (st.get("dominant-baseline") or st.get("alignment-baseline") or "").strip().lower()
        lift = {"middle": MIDDLE, "central": CENTRAL, "hanging": HANGING, "text-before-edge": HANGING,
                "text-top": HANGING}.get(base, BASELINE)
        line_height = round(max(0.8, min(3.0, line_dy / size)), 3) if line_dy else None
        if line_height:  # a taller line puts the first baseline lower in Penpot's box
            lift += (line_height - 1.2) / 2
        first_line = len(text.split("\n", 1)[0])
        larger = max([self.font_size(rst) for a, _, rst in ranges if a < first_line] + [size]) - size
        anchor = (st.get("text-anchor") or "start").strip().lower()
        px, top = self.px(x, dx), self.py(y - lift * size - LARGER_FIRST_LINE * larger, dy)
        op: dict[str, Any] = {"t": "text", "name": name, "text": text, "x": px, "y": top,
                              "size": round(max(1.0, size * self.sy), 2), "weight": _weight(st.get("font-weight")),
                              "fills": fills if fills else [{"fillColor": "#000000", "fillOpacity": 1}],
                              "opacity": self.opacity(st), "align": "left", "w": None}
        if line_height and abs(line_height - 1.2) > 0.02:
            op["lineHeight"] = line_height
        styled = []
        for start, end, rst in ranges:  # tspans styled unlike the text: Penpot styles a range of characters
            r: dict[str, Any] = {"start": start, "end": end}
            f = self.paint(rst, "fill", "#000000", name)
            if f and f != op["fills"]:
                r["fills"] = f
            w = _weight(rst.get("font-weight"))
            if w != op["weight"]:
                r["weight"] = w
            fs = round(max(1.0, self.font_size(rst) * self.sy), 2)
            if fs != op["size"]:
                r["size"] = fs
            if len(r) > 2:
                styled.append(r)
        if styled:
            op["ranges"] = styled[:200]
        if anchor in ("middle", "end"):
            # Penpot cannot anchor a text at its middle or end; a box of known width aligned inside can.
            room = min(px, self.w - px) * 2 if anchor == "middle" else px
            if room >= op["size"]:
                op.update(align="center" if anchor == "middle" else "right", w=round(room, 2),
                          x=round(px - room / 2 if anchor == "middle" else 0.0, 2))
        self.layers += 1
        return [op]

    def font_size(self, st: dict[str, str]) -> float:
        return max(1.0, min(_num(st.get("font-size"), 16.0, of=16.0) or 16.0, 1000.0))

    def text_content(self, el: ET.Element, st: dict[str, str]) -> tuple[str, list[tuple[int, int, dict[str, str]]], float]:
        """The text as Penpot takes it (one line per tspan with dy or y; spaces collapsed), the character ranges
        of its tspans with their styles (offsets in UTF-16 units, as Penpot's getRange counts them), and the dy
        between lines (0 when not given)."""
        lines: list[list[tuple[str, dict[str, str] | None]]] = [[(el.text or "", None)]]
        line_dy = 0.0
        for t in el:
            if _local(t.tag) != "tspan":
                lines[-1].append(("".join(t.itertext()), None))
            else:
                if (t.get("dy") is not None or t.get("y") is not None) and "".join(p for p, _ in lines[-1]).strip():
                    lines.append([])
                    line_dy = line_dy or max(0.0, _num(t.get("dy"), 0.0) or 0.0)
                lines[-1].append(("".join(t.itertext()), self.style(t, st)))
            lines[-1].append((t.tail or "", None))
        out, ranges = "", []
        u16 = lambda text: len(text.encode("utf-16-le")) // 2  # noqa: E731
        for pieces in lines:
            pieces = [(re.sub(r"\s+", " ", p), sty) for p, sty in pieces]
            joined = "".join(p for p, _ in pieces)
            kept = joined.strip()
            if not kept:
                continue
            if out:
                out += "\n"
            lead, end = len(joined) - len(joined.lstrip()), len(joined.rstrip())
            pos = 0
            for piece, sty in pieces:
                a, b = max(pos, lead), min(pos + len(piece), end)
                if sty is not None and b > a:
                    start = u16(out) + u16(joined[lead:a])
                    ranges.append((start, start + u16(joined[a:b]), sty))
                pos += len(piece)
            out += kept
        if len(out) > 5000:
            out = out[:5000]
            ranges = [(a, min(b, u16(out)), sty) for a, b, sty in ranges if a < u16(out)]
        return out, ranges, line_dy


def read_svg(svg: str) -> Drawing:
    """The SVG as Penpot operations, or SvgError saying what is wrong with it."""
    text = (svg or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```\w*\s*|\s*```$", "", text)
    if "<!ENTITY" in text:
        raise SvgError("The SVG declares entities; write plain SVG.")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise SvgError(f"Not valid SVG/XML: {exc}. Check that every tag is closed and & is written &amp;.") from exc
    if _local(root.tag) != "svg":
        raise SvgError(f"The root element is <{_local(root.tag)}>; it must be <svg>.")
    try:
        return _read(root)
    except SvgError:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever an SVG holds, the model gets a reason, not a crash
        raise SvgError(f"Could not read this SVG ({type(exc).__name__}: {str(exc)[:200]}). Write it more simply: "
                       "rect, circle, text, g and path with plain attributes.") from exc


def _read(root: ET.Element) -> Drawing:
    vb = [_float(v) for v in re.findall(NUMBER, root.get("viewBox") or "")]
    if len(vb) != 4 or None in vb or vb[2] <= 0 or vb[3] <= 0:
        vb = []
    w = _num(root.get("width"), None) or (vb[2] if vb else None)
    h = _num(root.get("height"), None) or (vb[3] if vb else None)
    if not w or not h or w <= 0 or h <= 0:
        raise SvgError("The SVG has no size: give <svg> width and height (e.g. 390 and 844 for mobile, 1440 and 900 "
                       "for desktop).")
    w, h = min(w, MAX_SIDE), min(h, MAX_SIDE)
    ox, oy, sx, sy = (vb[0], vb[1], w / vb[2], h / vb[3]) if vb else (0.0, 0.0, 1.0, 1.0)
    reader = _Reader(root, sx, sy, ox, oy, w, h)
    st = reader.style(root, {})
    ops = reader.walk(root, {k: v for k, v in st.items() if k in INHERITED}, 0.0, 0.0)
    if not ops:
        reader.notes.append("The SVG has nothing to draw.")
    return Drawing(round(w, 2), round(h, 2), ops, reader.notes)


# Draws one Drawing (SPEC) as a new board right of the others. Returns plain data only: a Penpot object in the
# result cannot be sent back ("could not be cloned").
RUNTIME = r"""
const spec = __SPEC__;
const notes = [];
let layers = 0;
let same = [];
let b;
if (spec.board) {  // a later part of the same drawing
  b = penpotUtils.findShapeById(spec.board);
  if (!b) return { error: "the board of the earlier part is gone" };
} else {
  same = penpot.root.children.filter(s => s.type === "board" && s.name === spec.name).map(s => s.id);
  const right = penpot.root.children.filter(s => s.type === "board").reduce((m, s) => Math.max(m, s.x + s.width + 100), 0);
  b = penpot.createBoard();
  b.name = spec.name;
  b.resize(spec.w, spec.h);
  b.x = right;
  b.y = 0;
}
const at = (s, x, y) => { b.appendChild(s); s.x = b.x + x; s.y = b.y + y; };
const paint = (s, op) => {
  s.fills = op.fills || [];
  if (op.strokes) s.strokes = op.strokes;
  if (op.opacity !== undefined && op.opacity < 1) s.opacity = op.opacity;
};
async function draw(op) {
  if (op.t === "rect" || op.t === "ellipse") {
    const s = op.t === "rect" ? penpot.createRectangle() : penpot.createEllipse();
    try {
      s.name = op.name;
      s.resize(op.w, op.h);
      at(s, op.x, op.y);
      paint(s, op);
      if (op.r) s.borderRadius = op.r;
    } catch (e) { try { s.remove(); } catch (_) {} throw e; }
    return [s];
  }
  if (op.t === "text") {
    const s = penpot.createText(op.text);
    if (!s) throw new Error("Penpot made no text from it");
    try {
      s.name = op.name;
      s.fontSize = String(op.size);
      s.fontWeight = String(op.weight);
      paint(s, op);
      b.appendChild(s);
      if (op.lineHeight) s.lineHeight = String(op.lineHeight);
      for (const r of op.ranges || []) {  // a tspan styled unlike its text
        try {
          const rg = s.getRange(r.start, r.end);
          if (r.fills) rg.fills = r.fills;
          if (r.weight) rg.fontWeight = String(r.weight);
          if (r.size) rg.fontSize = String(r.size);
        } catch (e) { notes.push(op.name + ": a part kept the text's style (" + String(e && e.message || e).slice(0, 120) + ")"); }
      }
      if (op.w) {
        s.resize(op.w, s.height);
        s.growType = "auto-height";
        s.align = op.align;
      } else {
        s.growType = "auto-width";
      }
      s.x = b.x + op.x;
      s.y = b.y + op.y;
    } catch (e) { try { s.remove(); } catch (_) {} throw e; }
    return [s];
  }
  if (op.t === "image") {
    const bin = atob(op.data);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const img = await penpot.uploadMediaData(op.name, bytes, op.mime);
    const s = penpot.createRectangle();
    try {
      s.name = op.name;
      s.resize(op.w, op.h);
      at(s, op.x, op.y);
      s.fills = [{ fillOpacity: 1, fillImage: img }];
      if (op.opacity !== undefined && op.opacity < 1) s.opacity = op.opacity;
    } catch (e) { try { s.remove(); } catch (_) {} throw e; }
    return [s];
  }
  if (op.t === "svg") {
    const g = penpot.createShapeFromSvg(op.svg);
    if (!g) throw new Error("Penpot could not import it");
    try {
      b.appendChild(g);
      g.x = b.x;
      g.y = b.y;
      if (g.type === "group") {
        let kids = null;
        try { kids = g.children; } catch (_) {}  // an import that drew nothing gives a group it cannot read back
        const drawn = (kids || []).filter(c => c.name !== "base-background");
        if (!drawn.length) throw new Error("Penpot imported nothing from it");
        for (const c of kids) if (c.name === "base-background") c.remove();
      }
      g.name = op.name;
    } catch (e) { try { g.remove(); } catch (_) {} throw e; }
    return [g];
  }
  if (op.t === "group") {
    const kids = [];
    for (const c of op.children) kids.push(...(await drawSafe(c)));
    if (!kids.length) return [];
    try {
      const g = penpot.group(kids);
      g.name = op.name;
      return [g];
    } catch (e) {
      notes.push(op.name + ": drawn, but not grouped (" + String(e && e.message || e) + ")");
      return kids;
    }
  }
  return [];
}
async function drawSafe(op) {
  try {
    const made = await draw(op);
    layers += made.length;
    return made;
  } catch (e) {
    notes.push((op.name || op.t) + ": " + String(e && e.message || e).slice(0, 200));
    return [];
  }
}
for (const op of spec.ops) await drawSafe(op);
return { board: b.id, name: b.name, width: b.width, height: b.height, x: b.x, y: b.y, layers, notes, same };
"""


def parts(drawing: Drawing) -> list[list[dict[str, Any]]]:
    """The drawing's operations in parts small enough for one request each, in drawing order."""
    out: list[list[dict[str, Any]]] = [[]]
    size = count = 0

    def layers(op: dict[str, Any]) -> int:
        return 1 + sum(layers(c) for c in op.get("children", []))

    for op in drawing.ops:
        n, k = len(json.dumps(op)), layers(op)  # as the request carries it: non-ASCII escaped
        if out[-1] and (size + n > PART_BYTES or count + k > PART_LAYERS):
            out.append([])
            size = count = 0
        out[-1].append(op)
        size, count = size + n, count + k
    return out


def script(board_name: str, drawing: Drawing, ops: list[dict[str, Any]] | None = None,
           board_id: str | None = None) -> str:
    """The script drawing `ops` (default: all of the drawing): on a new board, or on board_id for a later part."""
    spec = {"name": board_name, "w": drawing.width, "h": drawing.height,
            "ops": drawing.ops if ops is None else ops, "board": board_id}
    return RUNTIME.replace("__SPEC__", json.dumps(spec, ensure_ascii=False))

"""penpot_draw_svg: SVG read and checked in Python, drawn in Penpot by one fixed script (services/penpot_svg.py).
The script itself was run on Penpot 2.18 (2026-12-30) with these kinds of SVG; here it is checked for syntax."""
import asyncio
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET

import pytest

from app.services import agent_runner, penpot_svg
from app.services.agent_runner import TurnContext
from app.services.penpot_svg import SvgError, read_svg

LOGIN = """<svg xmlns="http://www.w3.org/2000/svg" width="390" height="844">
  <rect id="bg" width="390" height="844" fill="#fff"/>
  <text id="title" x="24" y="72" font-family="Inter" font-size="28" font-weight="bold" fill="#111827">Đăng nhập</text>
  <rect id="input-email" x="24" y="140" width="342" height="48" rx="8" fill="#F3F4F6" stroke="#D1D5DB"/>
  <g id="button-continue">
    <rect x="24" y="220" width="342" height="48" rx="8" style="fill: rgba(37, 99, 235, 0.5)"/>
    <text x="195" y="250" text-anchor="middle" font-size="16" font-weight="500" fill="white">Tiếp tục</text>
  </g>
  <text id="empty" x="1" y="1">  </text>
  <circle id="avatar" cx="195" cy="400" r="40" fill="#E5E7EB"/>
</svg>"""


def by_name(ops, name):
    for op in ops:
        if op.get("name") == name:
            return op
        found = by_name(op.get("children", []), name)
        if found:
            return found
    return None


def test_shapes_and_texts_become_penpot_layers_named_by_their_ids():
    d = read_svg(LOGIN)
    assert (d.width, d.height, d.notes) == (390, 844, [])
    assert [op["t"] for op in d.ops] == ["rect", "text", "rect", "group", "ellipse"]  # the empty text is left out
    assert by_name(d.ops, "bg")["fills"] == [{"fillColor": "#FFFFFF", "fillOpacity": 1.0}]
    email = by_name(d.ops, "input-email")
    assert (email["x"], email["y"], email["w"], email["h"], email["r"]) == (24, 140, 342, 48, 8)
    assert email["strokes"][0]["strokeColor"] == "#D1D5DB" and email["strokes"][0]["strokeWidth"] == 1
    title = by_name(d.ops, "title")
    assert title["weight"] == 700 and title["size"] == 28 and title["text"] == "Đăng nhập"
    assert title["y"] == pytest.approx(72 - penpot_svg.BASELINE * 28)  # SVG's y is the baseline, Penpot's the top
    button = by_name(d.ops, "button-continue")
    assert button["t"] == "group" and button["children"][0]["fills"] == [{"fillColor": "#2563EB", "fillOpacity": 0.5}]
    label = button["children"][1]
    assert label["weight"] == 600  # 500 is not in Penpot's default font: the nearest, rounding up
    assert (label["align"], label["x"], label["w"]) == ("center", 0, 390)  # a box centred on x=195
    assert label["fills"][0]["fillColor"] == "#FFFFFF"
    avatar = by_name(d.ops, "avatar")
    assert (avatar["x"], avatar["y"], avatar["w"], avatar["h"]) == (155, 360, 80, 80)


@pytest.mark.parametrize("value,expected", [
    ("400", 400), ("normal", 400), ("bold", 700), ("500", 600), ("550", 600), ("800", 900), ("100", 200),
    ("semibold", 600), ("nonsense", 400), (None, 400)])
def test_font_weights_become_ones_penpots_font_has(value, expected):
    assert penpot_svg._weight(value) == expected


def test_a_viewbox_scales_everything_and_imported_parts_land_where_they_were():
    d = read_svg("""<svg xmlns="http://www.w3.org/2000/svg" width="720" height="450" viewBox="0 0 1440 900">
      <defs><linearGradient id="grad"><stop offset="0" stop-color="#2563EB"/></linearGradient></defs>
      <rect id="header" width="1440" height="80" fill="url(#grad)"/>
      <g id="card" transform="translate(40 120)"><rect width="400" height="200"/>
        <path id="icon" d="M350 40 l20 -20 l20 20 z" fill="#16A34A"/></g>
      <rect id="tilted" x="600" y="200" width="200" height="100" transform="rotate(10)"/>
      <text id="note" x="1400" y="860" text-anchor="end" font-size="18">Cập nhật</text>
    </svg>""")
    card = by_name(d.ops, "card")["children"]
    assert (card[0]["x"], card[0]["y"], card[0]["w"], card[0]["h"]) == (20, 60, 200, 100)
    note = by_name(d.ops, "note")
    assert (note["size"], note["align"], note["x"], note["w"]) == (9, "right", 0, 700)
    for name, what in (("header", "rect"), ("icon", "path"), ("tilted", "rect")):
        op = by_name(d.ops, name)
        assert op["t"] == "svg", name  # a gradient, a path, a rotation: Penpot's own import
        svg = ET.fromstring(op["svg"])
        assert svg.get("viewBox") == "0 0 720 450"  # Penpot ignores a viewBox's scale: it is a transform instead
        g = svg.find(f"{{{penpot_svg.SVG_NS}}}g")
        assert g.get("transform").startswith("scale(0.5 0.5)")
        assert g.find(f"{{{penpot_svg.SVG_NS}}}{what}") is not None
    assert "translate(40 120)" in by_name(d.ops, "icon")["svg"]  # the group's move goes with it
    assert "linearGradient" in by_name(d.ops, "header")["svg"]  # with the defs it uses


def test_lines_of_a_text_and_entities_are_kept():
    d = read_svg("""<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200">
      <text id="total" x="24" y="48">Tổng chi &amp; ngân sách<tspan x="24" dy="32">12.500.000 ₫</tspan></text>
    </svg>""")
    assert by_name(d.ops, "total")["text"] == "Tổng chi & ngân sách\n12.500.000 ₫"


def test_what_cannot_be_drawn_is_said():
    d = read_svg("""<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200">
      <rect id="brand" width="10" height="10" fill="var(--brand)"/>
      <rect id="zero" width="0" height="10"/>
      <foreignObject width="10" height="10"><div xmlns="http://www.w3.org/1999/xhtml">x</div></foreignObject>
    </svg>""")
    assert by_name(d.ops, "brand")["fills"] == []
    assert len(d.ops) == 1 and len(d.notes) == 3
    assert "var(--brand)" in d.notes[0] and "zero" in d.notes[1] and "foreignObject" in d.notes[2]


@pytest.mark.parametrize("svg,says", [
    ("<svg><rect></svg>", "Not valid SVG/XML"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>', "no size"),
    ("<html/>", "must be <svg>"),
    ('<!DOCTYPE svg [<!ENTITY a "aaaa">]><svg width="1" height="1">&a;</svg>', "entities"),
    ("", "Not valid SVG/XML"),
])
def test_an_svg_that_cannot_be_read_is_refused_before_penpot(svg, says):
    with pytest.raises(SvgError, match=says):
        read_svg(svg)


def test_a_fenced_svg_is_read():
    assert read_svg("```svg\n" + LOGIN + "\n```").width == 390


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_drawing_script_is_valid_javascript(tmp_path):
    js = penpot_svg.script('QD-1 "Login"', read_svg(LOGIN))
    f = tmp_path / "draw.js"
    f.write_text(f"async function run() {{\n{js}\n}}\n")  # execute_code runs it as a function's body
    res = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


# ---------------------------------------------------------------------------------------------------- the tool

PENPOT = {"name": "Penpot MCP", "url": "http://127.0.0.1:4401/mcp", "tool_schemas": [
    {"name": n, "description": n, "inputSchema": {"type": "object", "properties": {}}}
    for n in ("high_level_overview", "execute_code", "export_shape")]}


def _draw(monkeypatch, args, reply, mcps=(PENPOT,)):
    calls = []

    async def fake_call(mcp, tool_name, a, limit=6000):
        calls.append((tool_name, a))
        return True, reply, []

    monkeypatch.setattr(agent_runner, "call_mcp_tool_full", fake_call)
    ctx = TurnContext(jira=None, jira_key="QD", server=None, role="BA", enabled_mcps=list(mcps), issue_key="QD-1")
    return asyncio.run(agent_runner._execute_tool("penpot_draw_svg", args, ctx)), calls


def test_the_tool_draws_a_board_named_for_the_ticket_and_says_what_was_not_drawn(monkeypatch):
    reply = json.dumps({"result": {"board": "b-1", "name": "QD-1 Login", "width": 390, "height": 844, "x": 0, "y": 0,
                                   "layers": 5, "notes": ["avatar: something Penpot refused"], "same": []}})
    (ok, summary, out), calls = _draw(monkeypatch, {"board": "Login", "svg": LOGIN.replace('"#fff"', '"var(--x)"')},
                                      reply)
    assert ok and calls[0][0] == "execute_code" and 'QD-1 Login' in calls[0][1]["code"]
    assert "Drew board 'QD-1 Login'" in out and "shapeId b-1" in out
    assert "var(--x)" in out and "avatar: something Penpot refused" in out  # from the reading and from Penpot
    assert summary == "Penpot → draw QD-1 Login (2 not drawn as written)"


def test_an_unreadable_svg_never_reaches_penpot(monkeypatch):
    (ok, _, out), calls = _draw(monkeypatch, {"board": "QD-1 Login", "svg": "<svg>"}, "")
    assert not ok and calls == [] and "Nothing was drawn" in out


def test_a_failed_drawing_says_why_with_a_hint(monkeypatch):
    (ok, _, out), _ = _draw(monkeypatch, {"board": "QD-1 Login", "svg": LOGIN},
                            "Tool execution failed: Error: No Penpot sessions are connected.")
    assert not ok and "Nothing was drawn" in out and "Hint: Penpot's bridge is not connected" in out


def test_the_tool_is_offered_only_with_penpot_and_its_execute_code(monkeypatch):
    names = lambda mcps: [s["function"]["name"] for s in agent_runner._openai_tool_specs(mcps, role="BA")]  # noqa: E731
    assert "penpot_draw_svg" in names([PENPOT]) and "penpot_draw_svg" not in names([])
    limited = {**PENPOT, "allowed_tools": ["high_level_overview"]}
    (ok, _, out), calls = _draw(monkeypatch, {"board": "x", "svg": LOGIN}, "", mcps=(limited,))
    assert not ok and calls == [] and "not allowed" in out


# ------------------------------------------------------------------- what goes to Penpot's own import is checked
# Found by drawing fuzzed SVG on Penpot 2.18: "M350 40 l20 -20 l20 20 z34A" made its import loop until the tab
# crashed, losing the boards it had not saved yet.

@pytest.mark.parametrize("d,ok", [
    ("M350 40 l20 -20 l20 20 z", True), ("M350 40 l20 -20 l20 20 z34A", False), ("M0 0 A1 1 0 2 1 5 5", False),
    ("M10 10", False), ("M10 10 20 20", True), ("M10 10 z", True), ("m1 1 2 2", True), ("M.5.5L-1-1", True),
    ("M0 0 a1 1 0 01 1 1", True), ("M0 0 C1 2", False), ("L1 1", False), ("", False), ("M0 0 L1e999 0", False),
    ("M0 0 L1 1 #", False), ("M0 0 h10 v10 H0 V0 Z", True)])
def test_path_data_must_follow_its_grammar(d, ok):
    assert penpot_svg._path_ok(d) is ok


@pytest.mark.parametrize("points,ok", [("1,1 50,1 25,40", True), ("1 1 50", False), ("1 1 x 2", False), ("", False),
                                       ("1 1 2 1e999", False)])
def test_points_must_be_pairs_of_numbers(points, ok):
    assert penpot_svg._points_ok(points) is ok


@pytest.mark.parametrize("t,ok", [("rotate(10 700 300)", True), ("rotate(", False), ("rotate(1,2)", False),
                                  ("matrix(1 0 0 1 5 5)", True), ("matrix(1 2)", False), ("scale(2) translate(1,2)", True),
                                  ("foo(1)", False), ("skewX()", False), ("scale(1e999)", False), ("rgb(1,2,3)", False)])
def test_transforms_must_follow_their_grammar(t, ok):
    assert penpot_svg._transform_ok(t) is ok


def test_what_penpot_imports_is_rebuilt_from_what_passed_the_checks():
    png = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJR"
           "U5ErkJggg==")
    d = read_svg(f"""<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300">
      <defs><style>.ico {{ fill: #16A34A; }}</style><filter id="f"><feGaussianBlur stdDeviation="9"/></filter>
        <linearGradient id="g"><stop offset="0" style="stop-color:#2563EB"/></linearGradient>
        <symbol id="s" viewBox="0 0 10 10"><path d="M0 0 L10 10 Z"/></symbol></defs>
      <path id="broken" d="M350 40 l20 -20 l20 20 z34A" fill="red"/>
      <path id="ok" class="ico" d="M0 0 L5 5 Z" filter="url(#f)" style="stroke: rgba(0,0,0,.5)" onclick="x()"/>
      <rect id="tilted" x="1" y="1" width="5" height="5" transform="rotate(" fill="url(#g)"/>
      <polygon id="odd" points="1 1 2"/>
      <use id="icon" href="#s" x="1" y="1" width="10" height="10"/>
      <use id="ghost" href="#nothing"/>
      <image id="logo" x="5" y="6" width="30" height="20" href="{png}"/>
      <image id="remote" x="5" y="5" width="30" height="30" href="http://example.invalid/a.png"/>
      <g id="turned" transform="rotate(5)"><image width="5" height="5" href="{png}"/><rect width="5" height="5"/></g>
    </svg>""")
    names = [op["name"] for op in d.ops]
    assert names == ["ok", "icon", "logo", "turned"]  # broken, tilted (bad transform), odd, ghost, remote left out
    notes = " | ".join(d.notes)
    for said in ("broken: not drawn: its path data", "tilted: not drawn: transform 'rotate(' is not valid",
                 "odd: not drawn: its points", "ghost: not drawn: <use> refers to '#nothing'",
                 "remote: not drawn: an image must be a data:image", "turned: an image inside a rotated"):
        assert said in notes, said
    ok = ET.fromstring(by_name(d.ops, "ok")["svg"])
    assert not [e for e in ok.iter() if penpot_svg._local(e.tag) in ("style", "filter")]  # neither goes to Penpot
    path = next(e for e in ok.iter() if e.get("id") == "ok")
    assert path.get("fill") == "#16A34A" and path.get("stroke") == "#000000" and path.get("stroke-opacity") == "0.5"
    assert path.get("filter") is None and path.get("onclick") is None and path.get("class") is None
    stops = [e for e in ok.iter() if penpot_svg._local(e.tag) == "stop"]
    assert len(stops) == 1 and stops[0].get("stop-color") == "#2563EB"  # each def once, its style written out
    logo = by_name(d.ops, "logo")
    assert (logo["t"], logo["mime"], logo["x"], logo["y"], logo["w"], logo["h"]) == ("image", "image/png", 5, 6, 30, 20)


def test_styles_from_a_style_block_and_percentages_and_baselines_are_read():
    d = read_svg("""<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200">
      <style>.muted { fill: #6B7280; } text.big, #title { font-size: 2em; font-weight: 700 }</style>
      <text id="title" x="50%" y="40" text-anchor="middle" dominant-baseline="middle">Tiêu đề</text>
      <text id="note" class="muted" x="10" y="80" dominant-baseline="hanging">ghi chú</text>
      <circle id="dot" cx="50%" cy="50%" r="10" display="none"/>
    </svg>""")
    title, note = by_name(d.ops, "title"), by_name(d.ops, "note")
    assert (title["size"], title["weight"], title["align"], title["w"]) == (32, 700, "center", 400)
    assert title["y"] == pytest.approx(40 - penpot_svg.MIDDLE * 32)
    assert note["fills"][0]["fillColor"] == "#6B7280" and note["y"] == pytest.approx(80 - penpot_svg.HANGING * 16)
    assert by_name(d.ops, "dot") is None  # display="none"


def test_tspans_keep_their_own_style_and_lines_their_spacing():
    d = read_svg("""<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200">
      <text id="label" x="10" y="20" font-size="14">Số tiền 😀 <tspan fill="#DC2626" font-weight="bold">*</tspan></text>
      <text id="hint" x="10" y="60" font-size="15"><tspan x="10" dy="0">Nhập ghi chú,</tspan><tspan x="10"
        dy="22">tối đa 200 ký tự</tspan></text>
    </svg>""")
    label = by_name(d.ops, "label")
    assert label["text"] == "Số tiền 😀 *"
    # Penpot counts UTF-16 units: the emoji is two, so "*" is at 11, not 10
    assert label["ranges"] == [{"start": 11, "end": 12, "fills": [{"fillColor": "#DC2626", "fillOpacity": 1.0}],
                                "weight": 700}]
    hint = by_name(d.ops, "hint")
    assert hint["text"] == "Nhập ghi chú,\ntối đa 200 ký tự" and hint["lineHeight"] == pytest.approx(22 / 15, abs=0.01)
    assert "ranges" not in hint  # its tspans are styled as the text


def test_a_large_drawing_is_sent_in_parts_each_small_enough():
    rows = "".join(f'<g id="row-{i}"><rect x="0" y="{i * 50}" width="300" height="40"/>'
                   f'<text x="8" y="{i * 50 + 25}">Dòng số {i} có dấu tiếng Việt</text></g>' for i in range(400))
    d = read_svg(f'<svg xmlns="http://www.w3.org/2000/svg" width="400" height="20000">{rows}</svg>')
    parts = penpot_svg.parts(d)
    assert len(parts) > 1 and sum(len(p) for p in parts) == 400
    assert all(len(json.dumps(p)) <= penpot_svg.PART_BYTES for p in parts)
    assert all(sum(1 + len(op.get("children", [])) for op in p) <= penpot_svg.PART_LAYERS for p in parts)
    later = penpot_svg.script("QD-1 List", d, parts[1], "board-1")
    assert '"board": "board-1"' in later and "penpotUtils.findShapeById(spec.board)" in later


def test_fuzzed_svg_is_drawn_or_refused_with_a_reason():
    import random

    values = ["NaN", "1e999", "-5", "", "abc", "50%", "1,2", "1em", "#GG", "rgb(300,-5)", "url(#x)", "rotate(",
              "matrix(1 2)", "M0 0 z34A", "1 1 2", "inherit", "bold", "middle"]
    attrs = ["x", "y", "width", "height", "r", "fill", "stroke-width", "font-size", "transform", "viewBox", "d",
             "points", "style", "dy", "font-weight", "text-anchor", "dominant-baseline"]
    source = LOGIN.replace("</svg>", '<path id="p" d="M1 1 L5 5 Z"/><polygon points="1 1 5 1 3 4"/></svg>')
    r = random.Random(1)
    for _ in range(400):
        svg = source
        for _ in range(r.randint(1, 6)):
            svg = svg.replace(f'{r.choice(attrs)}="', f'{r.choice(attrs)}="{r.choice(values)}" x-old="', 1)
        try:
            d = read_svg(svg)
        except SvgError:
            continue
        json.dumps(d.ops, allow_nan=False)  # every number sent to Penpot is finite


def test_mcp_errors_do_not_carry_the_token_in_the_url(monkeypatch):
    from app.services import mcp_client

    async def boom(*a, **k):
        raise RuntimeError("Client error '413 Payload Too Large' for url 'http://127.0.0.1:4401/mcp?userToken=SECRET1'")

    monkeypatch.setattr(mcp_client, "_tools_call", boom)
    ok, out, _ = asyncio.run(mcp_client.call_mcp_tool_full({"name": "Penpot", "url": "http://x/mcp"}, "execute_code"))
    assert not ok and "SECRET1" not in out and "http://127.0.0.1:4401/mcp?…" in out


def test_a_drawing_in_parts_reports_a_part_that_failed(monkeypatch):
    rows = "".join(f'<rect id="r{i}" x="0" y="{i * 10}" width="300" height="8"/>' for i in range(600))
    replies = iter([json.dumps({"result": {"board": "b-9", "name": "QD-1 Long", "width": 400, "height": 6000, "x": 0,
                                           "y": 0, "layers": 250, "notes": [], "same": []}}),
                    "Tool execution failed: Error: Task timed out after 120 seconds"])
    calls = []

    async def fake_call(mcp, tool_name, a, limit=6000):
        calls.append(a["code"])
        return True, next(replies), []

    monkeypatch.setattr(agent_runner, "call_mcp_tool_full", fake_call)
    ctx = TurnContext(jira=None, jira_key="QD", server=None, role="BA", enabled_mcps=[PENPOT], issue_key="QD-1")
    ok, _, out = asyncio.run(agent_runner._execute_tool(
        "penpot_draw_svg", {"board": "Long", "svg": f'<svg xmlns="http://www.w3.org/2000/svg" width="400" height="6000">{rows}</svg>'}, ctx))
    assert ok and len(calls) == 2 and '"board": "b-9"' in calls[1]  # the second part goes on the first one's board
    assert "part 2 of 3 was not drawn" in out and "timed out" in out

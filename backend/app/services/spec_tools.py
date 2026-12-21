"""Spec diagrams: the Mermaid MCP (render to an image to check a diagram) and the draw.io MCP (editable .drawio files).

The platform adapts the two servers to agents that work in a repository workspace:
- Mermaid always renders to PNG, so the image reaches the agent (and the thread) and nothing goes to a public renderer.
- draw.io's create_diagram gets a `save_as` argument: the platform writes the returned diagram to that .drawio file
  in the agent's workspace, instead of passing kilobytes of XML through the model (tool output is cut at 4 KB).
"""
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

MERMAID_SLUG = "mermaid"
DRAWIO_SLUG = "draw_io"
MERMAID_TOOLS = ["generate_mermaid_diagram"]
DRAWIO_TOOLS = ["create_diagram", "search_shapes", "get_drawio_reference"]

SAVE_AS = {
    "type": "string",
    "description": "Path of the .drawio file to write in your workspace, relative to its root (for example "
                   "docs/spec/diagrams/refund-flow.drawio). The platform saves the diagram there and does not "
                   "return its XML to you. Commit the file with git like any other change.",
}


def adapt_schema(slug: str, tool: dict[str, Any]) -> dict[str, Any]:
    """The input schema an agent sees for this MCP tool."""
    params = tool.get("inputSchema") or {"type": "object", "properties": {}}
    if slug == DRAWIO_SLUG and tool["name"] == "create_diagram":
        params = {**params, "properties": {**params.get("properties", {}), "save_as": SAVE_AS}}
    if slug == MERMAID_SLUG and tool["name"] == "generate_mermaid_diagram":
        props = {k: v for k, v in params.get("properties", {}).items() if k != "outputType"}
        params = {**params, "properties": props}
    return params


def prepare(slug: str, tool_name: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """(arguments to send to the server, save_as path or "")."""
    if slug == MERMAID_SLUG and tool_name == "generate_mermaid_diagram":
        return {**{k: v for k, v in args.items() if k != "outputType"}, "outputType": "png"}, ""
    if slug == DRAWIO_SLUG and tool_name == "create_diagram":
        save_as = str(args.get("save_as") or "").strip()
        return {k: v for k, v in args.items() if k != "save_as"}, save_as
    return args, ""


def _check(server: dict[str, Any] | None, rel: str) -> None:
    if not server or server.get("exec_mode") not in ("local", "sandbox"):
        raise ValueError("save_as needs a workspace (a local server or a sandbox); this agent's server is neither")
    if not rel.endswith(".drawio"):
        raise ValueError("save_as must end with .drawio")
    if rel.startswith("/") or ".." in Path(rel).parts:
        raise ValueError("save_as must be a path inside your workspace, relative to its root")


def _target(server: dict[str, Any], rel: str) -> Path:
    root = Path(server["work_dir"]).expanduser().resolve()
    path = (root / rel).resolve()
    if rel.startswith("/") or root not in path.parents:
        raise ValueError("save_as must be a path inside your workspace, relative to its root")
    return path


def drawio_file(model_xml: str, name: str) -> str:
    """Wrap an <mxGraphModel> in the <mxfile> document draw.io opens; a whole <mxfile> is kept as it is."""
    if re.match(r"\s*(<\?xml[^>]*\?>\s*)?<mxfile[\s>]", model_xml):
        return model_xml.strip() + "\n"
    title = re.sub(r"[\"<>&]", "", name) or "Page-1"
    return (f'<mxfile host="jarvis-platform">\n  <diagram id="{uuid.uuid4().hex[:20]}" name="{title}">\n'
            f"{model_xml.strip()}\n  </diagram>\n</mxfile>\n")


async def finish(slug: str, tool_name: str, ok: bool, out: str, save_as: str,
                 server: dict[str, Any] | None) -> tuple[bool, str]:
    """Rewrite a draw.io result: save the diagram to save_as and keep only the short notes for the model."""
    if not (slug == DRAWIO_SLUG and tool_name == "create_diagram") or not ok:
        return ok, out
    first, _, rest = out.partition("\n")
    try:
        xml = json.loads(first)["xml"]
    except (ValueError, KeyError, TypeError):
        return ok, out
    notes = [p.replace("; the XML above is the diagram", "").replace(", pass this XML as `xml` instead",
                                                                          ", send draw.io XML as `xml` instead")
             for p in rest.split("\n") if p.strip() and "app.diagrams.net" not in p
             and not p.startswith(("If this client doesn't show", "The user sees the diagram"))]
    cells = xml.count("vertex=\"1\""), xml.count("edge=\"1\"")
    if not save_as:
        return ok, ("Diagram created but NOT saved: call create_diagram again with save_as=<path>.drawio to write it "
                    f"to your workspace ({cells[0]} shapes, {cells[1]} connectors).\n" + "\n".join(notes))
    try:
        _check(server, save_as)
        assert server is not None
        text = drawio_file(xml, Path(save_as).stem)
        if server["exec_mode"] == "sandbox":
            from app.services import sandbox

            await sandbox.write_file(server, save_as, text.encode("utf-8"))
        else:
            path = _target(server, save_as)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    except ValueError as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - a sandbox that cannot be written is reported to the agent
        return False, f"Could not save {save_as}: {exc}"
    return True, (f"Saved {save_as} ({cells[0]} shapes, {cells[1]} connectors). It is not committed yet.\n"
                  + "\n".join(notes))

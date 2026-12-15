"""A knodule's files, on the machine of the agent that names them (docs/capabilities/SHARE.md).

The tapestry_knodule tool takes and gives what a knodule holds, because the mind it runs in may be
on another machine. A host whose agent has files of its own offers SCHEMAS, where a knodule is
named by its path, and makes its calls through `call`, wherever the mind is.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from tapestry import tools
from tapestry.knodule import Invalid, Knodule

_NAME = "tapestry_knodule"
_PATHS = {
    "path": {"type": "string", "description": "For publish: where to write the knodule. For "
             "mount: the knodule file to mount, or a newer version of one mounted already."},
    "follows": {"type": "string", "description": "For publish: the file of the version this "
                "one follows, so its memories keep their identities and replacements are named."}}


def _with_paths(schema: dict) -> dict:
    held = {k: v for k, v in schema["parameters"]["properties"].items() if k not in tools.KNODULE_CONTENT}
    return {**schema, "parameters": {**schema["parameters"], "properties": {**held, **_PATHS}}}


SCHEMAS = [_with_paths(t) if t["name"] == _NAME else t for t in tools.SCHEMAS]


def call(tool: Callable[[str, dict], str], name: str, args: dict[str, Any] | None) -> str:
    """One tool call, with any knodule file it names read or written here."""
    args = dict(args or {})
    if name != _NAME:
        return tool(name, args)
    path, follows = (str(args.pop(a, None) or "").strip() for a in _PATHS)
    publishing = args.get("action") == "publish"
    try:
        if follows:
            args["follows_knodule"] = Knodule.load(follows).as_dict()
        if path and not publishing:
            args["knodule"] = Knodule.load(path).as_dict()
    except Invalid as e:
        return json.dumps({"error": f"{e}; nothing was changed"})
    text = tool(name, args)
    if not (publishing and path):
        return text
    out = json.loads(text)
    if "knodule" not in out:
        return text
    try:
        Knodule.parse(out.pop("knodule")).dump(path)
    except (Invalid, OSError) as e:
        return json.dumps({"error": f"the knodule couldn't be written to {path} ({e}); nothing was published"})
    return json.dumps({**out, "path": path})

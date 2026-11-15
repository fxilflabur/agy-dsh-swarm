"""Tool definitions and the shared argument gate for pt-swarm.

``TOOLS`` is built from ``pt_swarm/tool_schemas/*.json`` -- so the
schema files are the single source of truth, and ``validate_tool_arguments`` is the gate
every tool call passes through before dispatch (the plugin bridge included).
"""

import json
from pathlib import Path
from typing import Any, Dict, List

_SCHEMAS_DIR = Path(__file__).parent / "tool_schemas"

_DESCRIPTIONS: Dict[str, str] = {
    "swarm": "Manage the swarm of agents working on the shared message board.",
    "post_message": "Post a message to the shared swarm message board.",
    "read_board": "Read posts from the shared swarm board or retrieve member states.",
    "swarm_wait": "Sleep until a new board message wakes the caller (zero tokens while waiting).",
}


def _load_tools() -> List[Dict[str, Any]]:
    tools = []
    for name, description in _DESCRIPTIONS.items():
        schema = json.loads((_SCHEMAS_DIR / f"{name}.json").read_text(encoding="utf-8"))
        tools.append(
            {
                "name": name,
                "title": name,
                "description": description,
                "inputSchema": schema,
            }
        )
    return tools


TOOLS = _load_tools()


def validate_tool_arguments(tool_name: Any, args: Dict[str, Any]) -> bool:
    tool = next((item for item in TOOLS if item["name"] == tool_name), None)
    if tool is None:
        return True
    schema = tool["inputSchema"]
    if set(args) - set(schema["properties"]):
        return False
    if any(key not in args for key in schema.get("required", [])):
        return False
    for key, value in args.items():
        prop = schema["properties"][key]
        expected = prop.get("type")
        if expected == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
            return False
        if expected == "string" and not isinstance(value, str):
            return False
        if expected == "boolean" and not isinstance(value, bool):
            return False
        if expected == "array":
            item_type = prop.get("items", {}).get("type")
            if not isinstance(value, list):
                return False
            if item_type == "string" and any(not isinstance(item, str) for item in value):
                return False
            if item_type == "integer" and any(isinstance(item, bool) or not isinstance(item, int) for item in value):
                return False
        if "enum" in prop and value not in prop["enum"]:
            return False
        if "minimum" in prop and isinstance(value, int) and value < prop["minimum"]:
            return False
    if tool_name == "swarm":
        action = args.get("action")
        action_fields = {
            "add": {"name", "brief", "mode", "model", "workspace", "fork", "n", "tasks", "channels"},
            "bind": {"name", "job_id", "state"},
            "model": {"name", "model"},
            "kill": {"name"},
            "title": {"title"},
            "channel": {"name", "channel", "op", "topic"},
            "models": {"all"},
            "status": set(),
        }
        if action not in action_fields or (set(args) - {"action", "caller"}) - action_fields[action]:
            return False
        if action == "title" and (not isinstance(args.get("title"), str) or "title" not in args):
            return False
        if action == "model" and (not isinstance(args.get("model"), str) or "model" not in args):
            return False
        if action == "add" and "tasks" in args and not isinstance(args["tasks"], list):
            return False
        if action == "add" and "n" in args and (args["n"] < 1 or args["n"] > 100):
            return False
        if action == "add" and "tasks" in args and len(args["tasks"]) > 100:
            return False
        if action == "add" and "tasks" in args and "n" in args and args["n"] != len(args["tasks"]):
            return False
    if tool_name == "swarm_wait":
        if args["since"] < 0 or args.get("timeout_seconds", 300) < 0:
            return False
    if tool_name == "read_board" and args.get("since", 0) < 0:
        return False
    return True

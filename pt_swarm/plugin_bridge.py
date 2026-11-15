"""Bridge CLI between the Polytoken plugin tool layer and the swarm engine.

The plugin's WASM tools cannot run the board engine (file locking, worker
supervision) in-process, so each plugin tool shells out to this module:

    python3 -m pt_swarm.plugin_bridge <tool> [--args-base64 <b64>]

``argv[1]`` is one of ``swarm | post_message | read_board | swarm_wait``. Tool
arguments are a JSON object, delivered either base64-encoded on the command
line (the plugin path: the host shell contract has no stdin field) or as the
raw JSON object on stdin (used by tests and manual invocation). An optional
``--swarm-dir <dir>`` overrides the swarm directory (the plugin path instead
exports ``POLYTOKEN_SWARM_DIR`` from its config). stdout carries exactly one
JSON line with the result; diagnostics go to stderr only -- stdout is the wire
between the plugin shim and this process.

The swarm directory resolves exactly as in :mod:`pt_swarm.model_hook`
(``--swarm-dir``/``POLYTOKEN_SWARM_DIR``/``$POLYTOKEN_PROJECT_DIR/.swarm/default``),
and the ``caller`` argument keeps board identity working: plugin tool calls
arrive without a persistent server process, so every call must carry the
caller explicitly or default to ``POLYTOKEN_AGENT_NAME`` / the coordinator.
"""

import base64
import json
import os
import sys
from typing import Any, Dict, Optional

from .board_manager import BoardManager
from .mcp_server import _validate_tool_arguments
from .model_hook import resolve_swarm_dir
from .swarm_tools import SwarmToolHandlers
from .worker_runner import WorkerProcessManager

_BRIDGE_TOOLS = ("swarm", "post_message", "read_board", "swarm_wait")


def _error(message: str) -> Dict[str, Any]:
    return {"ok": False, "error": message}


def create_bridge_runtime(swarm_dir: Optional[str] = None) -> SwarmToolHandlers:
    """Build the handler stack the same way the MCP server does."""
    resolved = resolve_swarm_dir(swarm_dir)
    worker_runner = WorkerProcessManager(swarm_dir=resolved)

    bm_holder: Dict[str, BoardManager] = {}

    def _on_member_mentioned(target_name: str, entry: Dict[str, Any]):
        # Same wake-on-mention behavior as the MCP server's runtime: spawn or
        # wake the mentioned worker unless it is coordinator/delegated/killed.
        if target_name == "coordinator" or entry.get("kind") == "brief":
            return
        bm_inst = bm_holder.get("bm")
        if not bm_inst:
            return
        m_info = bm_inst.read_members().get("members", {}).get(target_name, {})
        if m_info.get("killed") or m_info.get("execution_mode") in {"delegated", "bound"}:
            return
        if not worker_runner.is_running(target_name):
            last_read = m_info.get("last_read_seq", 0)
            wake_prompt = (
                f"[swarm] new board message #{entry['seq']} (you have read up to #{last_read}). "
                f"Read anything you have missed, complete any required follow-up, then exit."
            )
            worker_runner.spawn_or_wake(
                name=target_name,
                prompt_text=wake_prompt,
                brief_seq=0,
                model=m_info.get("model"),
                workspace_mode=m_info.get("workspace_mode", "inherit"),
                role=m_info.get("role", "worker"),
            )

    bm = BoardManager(resolved, on_member_mentioned=_on_member_mentioned)
    bm_holder["bm"] = bm
    caller_agent = os.environ.get("POLYTOKEN_AGENT_NAME", "coordinator")
    return SwarmToolHandlers(bm, caller_agent_name=caller_agent, worker_runner=worker_runner)


def _read_args(args_b64: Optional[str]) -> Any:
    """Tool arguments: base64 argv payload first, then stdin."""
    if args_b64 is not None:
        try:
            return json.loads(base64.b64decode(args_b64).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid --args-base64 payload: {exc}") from exc
    return json.load(sys.stdin)


def _dispatch(handlers: SwarmToolHandlers, tool: str, args: Dict[str, Any]) -> Any:
    if tool == "swarm":
        return handlers.handle_swarm(**args)
    if tool == "post_message":
        return handlers.handle_post_message(**args)
    if tool == "read_board":
        return handlers.handle_read_board(**args)
    if tool == "swarm_wait":
        return handlers.handle_swarm_wait(**args)
    raise KeyError(tool)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args_b64: Optional[str] = None
    swarm_dir: Optional[str] = None
    i = 0
    positional: list = []
    while i < len(argv):
        arg = argv[i]
        if arg == "--args-base64":
            if i + 1 >= len(argv):
                print(json.dumps(_error("--args-base64 requires a value")))
                return 1
            if args_b64 is not None:
                print(json.dumps(_error("--args-base64 given more than once")))
                return 1
            args_b64 = argv[i + 1]
            i += 2
        elif arg == "--swarm-dir":
            if i + 1 >= len(argv):
                print(json.dumps(_error("--swarm-dir requires a value")))
                return 1
            if swarm_dir is not None:
                print(json.dumps(_error("--swarm-dir given more than once")))
                return 1
            swarm_dir = argv[i + 1]
            i += 2
        else:
            positional.append(arg)
            i += 1

    if not positional or positional[0] not in _BRIDGE_TOOLS:
        print(
            json.dumps(
                _error(
                    f"Unknown tool {positional[0]!r}" if positional else "Missing tool name"
                )
            )
        )
        return 1
    tool = positional[0]
    try:
        args = _read_args(args_b64)
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        print(json.dumps(_error(f"Invalid JSON tool arguments: {exc}")))
        return 1
    if not isinstance(args, dict):
        print(json.dumps(_error("Tool arguments must be a JSON object")))
        return 1

    try:
        # Same argument gate the MCP server applies before dispatch, so the
        # plugin path rejects malformed calls by construction rather than by
        # whatever each handler happens to check.
        if not _validate_tool_arguments(tool, args):
            print(json.dumps(_error(f"Invalid arguments for tool {tool!r}")))
            return 1
        handlers = create_bridge_runtime(swarm_dir)
        result = _dispatch(handlers, tool, args)
    except Exception as exc:  # never leave the plugin without a JSON answer
        print(json.dumps(_error(f"{type(exc).__name__}: {exc}")))
        return 1

    if isinstance(result, dict) and "error" in result:
        print(json.dumps({"ok": False, **result}))
        return 1
    if isinstance(result, str) and result.startswith("Error:"):
        # swarm_tools reports some validation failures as "Error: ..." strings.
        print(json.dumps({"ok": False, "error": result}))
        return 1
    print(json.dumps({"ok": True, "result": result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

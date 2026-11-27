"""Stdio Model Context Protocol (MCP) server for Antigravity + DSH Swarm.

Exposes the 4 swarm board tools without colliding with Antigravity's built-in `swarm`:
- `dswarm`      (status, models, add, bind, model, kill, title, channel; + optional `cwd`/`reset`)
- `dswarm_post` (post a message to the shared board)
- `dswarm_read` (read messages or member states)
- `dswarm_wait` (zero-token blocking wait until woken; coordinator mode only)
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .board_manager import BoardManager
from .dsh_backend import list_dsh_models
from .swarm_tools import SwarmToolHandlers
from .tool_defs import TOOLS, validate_tool_arguments
from .worker_runner import WorkerProcessManager

SERVER_NAME = "agy-dsh-swarm"
SERVER_VERSION = "0.1.0"
DEFAULT_MAX_WORKER_HOPS = 16

TOOL_MAP = {
    "dswarm": "swarm",
    "dswarm_post": "post_message",
    "dswarm_read": "read_board",
    "dswarm_wait": "swarm_wait",
}


def default_active_state_file() -> Path:
    explicit = (os.environ.get("DSH_SWARM_STATE_FILE") or "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    return (
        Path.home()
        / ".gemini"
        / "antigravity"
        / "plugin_data"
        / "agy-dsh-swarm"
        / "active_swarm.json"
    )


def default_fallback_workspace() -> Path:
    scratch = Path.home() / ".gemini" / "antigravity" / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    return scratch.resolve()


def read_active_swarm_pointer(state_file: Optional[Path] = None) -> Optional[Dict[str, str]]:
    sf = state_file or default_active_state_file()
    if not sf.is_file():
        return None
    try:
        data = json.loads(sf.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("swarm_dir") and data.get("workspace_root"):
            return {
                "swarm_dir": str(data["swarm_dir"]),
                "workspace_root": str(data["workspace_root"]),
            }
    except Exception:
        pass
    return None


def write_active_swarm_pointer(
    swarm_dir: Path, workspace_root: Path, state_file: Optional[Path] = None
) -> None:
    sf = state_file or default_active_state_file()
    sf.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "swarm_dir": str(swarm_dir.resolve()),
        "workspace_root": str(workspace_root.resolve()),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    tmp = sf.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, sf)


def resolve_runtime_paths(
    explicit_swarm_dir: Optional[str] = None,
    requested_cwd: Optional[str] = None,
    state_file: Optional[Path] = None,
) -> Tuple[Path, Path]:
    """Return `(swarm_dir, workspace_root)`."""
    if explicit_swarm_dir:
        sdir = Path(explicit_swarm_dir).resolve()
        # Infer workspace_root from `<workspace>/.swarm/default` when applicable
        if sdir.parent.name == ".swarm":
            wroot = sdir.parent.parent.resolve()
        else:
            ptr = read_active_swarm_pointer(state_file)
            wroot = Path(ptr["workspace_root"]).resolve() if ptr else sdir.parent.resolve()
        return sdir, wroot

    if requested_cwd:
        wroot = Path(requested_cwd).expanduser().resolve()
        if not wroot.is_dir():
            raise ValueError(f"cwd directory does not exist: {wroot}")
        sdir = wroot / ".swarm" / "default"
        write_active_swarm_pointer(sdir, wroot, state_file)
        return sdir, wroot

    env_sdir = (os.environ.get("DSH_SWARM_DIR") or os.environ.get("POLYTOKEN_SWARM_DIR") or "").strip()
    if env_sdir:
        sdir = Path(env_sdir).expanduser().resolve()
        wroot = sdir.parent.parent.resolve() if sdir.parent.name == ".swarm" else default_fallback_workspace()
        return sdir, wroot

    ptr = read_active_swarm_pointer(state_file)
    if ptr and Path(ptr["workspace_root"]).is_dir():
        return Path(ptr["swarm_dir"]).resolve(), Path(ptr["workspace_root"]).resolve()

    cwd = Path.cwd().resolve()
    # Avoid creating `.swarm` inside `.gemini/config/plugins/...` when no workspace is open
    if ".gemini" in cwd.parts and "plugins" in cwd.parts:
        wroot = default_fallback_workspace()
    else:
        wroot = cwd
    sdir = wroot / ".swarm" / "default"
    write_active_swarm_pointer(sdir, wroot, state_file)
    return sdir, wroot


def reset_swarm_directory(swarm_dir: Path, workspace_root: Path) -> None:
    """Kill active workers and archive previous board state so a fresh swarm starts at #1."""
    if not swarm_dir.exists():
        return
    os.environ["DSH_SWARM_ENABLED"] = "1"
    runner = WorkerProcessManager(swarm_dir=swarm_dir, workspace_root=workspace_root)
    runner.kill_all()

    board_file = swarm_dir / "board.jsonl"
    has_posts = board_file.is_file() and board_file.stat().st_size > 0
    if has_posts:
        archive_dir = swarm_dir.parent / "archive" / time.strftime("%Y%m%d-%H%M%S")
        archive_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("board.jsonl", "members.json", ".board.seq", "dsh_sessions.json", "view.json", "view.html"):
            src = swarm_dir / fname
            if src.is_file():
                shutil.move(str(src), str(archive_dir / fname))
    else:
        for fname in ("board.jsonl", "members.json", ".board.seq", "dsh_sessions.json", "view.json", "view.html"):
            (swarm_dir / fname).unlink(missing_ok=True)


def _consecutive_worker_hops(bm: BoardManager) -> int:
    msgs = bm.read_raw_messages()
    hops = 0
    for m in reversed(msgs):
        agent = m.get("agent", "")
        text = m.get("text", "")
        if agent == "coordinator" or "[circuit-breaker]" in text:
            break
        hops += 1
    return hops


def build_mention_wakeup_callback(
    swarm_dir: Path, workspace_root: Path
) -> Callable[[str, Dict[str, Any]], None]:
    max_hops = max(
        4, int(os.environ.get("DSH_SWARM_MAX_HOPS", str(DEFAULT_MAX_WORKER_HOPS)) or DEFAULT_MAX_WORKER_HOPS)
    )
    os.environ["DSH_SWARM_ENABLED"] = "1"
    worker_runner = WorkerProcessManager(swarm_dir=swarm_dir, workspace_root=workspace_root)
    guard_lock = threading.Lock()
    in_guard = {"tripped": False}

    def _on_member_mentioned(target_name: str, entry: Dict[str, Any]) -> None:
        if target_name == "coordinator" or entry.get("kind") == "brief":
            return
        if "[circuit-breaker]" in (entry.get("text") or ""):
            return

        bm = BoardManager(swarm_dir)
        m_info = bm.read_members().get("members", {}).get(target_name, {})
        if not m_info or m_info.get("killed") or m_info.get("execution_mode") in {"delegated", "bound"}:
            return

        if _consecutive_worker_hops(bm) > max_hops:
            with guard_lock:
                if not in_guard["tripped"]:
                    in_guard["tripped"] = True
                    bm.post_message(
                        agent="coordinator",
                        text=(
                            f"@coordinator [circuit-breaker] Paused auto-wake of @{target_name} after "
                            f"{max_hops} consecutive worker-to-worker posts without coordinator input."
                        ),
                    )
            return

        if not worker_runner.is_running(target_name):
            last_read = m_info.get("last_read_seq", 0)
            wake_prompt = (
                f"[swarm] new board message #{entry['seq']} (you have read up to #{last_read}). "
                f"Read missed posts, complete required follow-up, post your reply via dswarm_post, and finish."
            )
            worker_runner.spawn_or_wake(
                name=target_name,
                prompt_text=wake_prompt,
                brief_seq=0,
                model=m_info.get("model"),
                workspace_mode=m_info.get("workspace_mode", "inherit"),
                role=m_info.get("role", "worker"),
            )

    return _on_member_mentioned


def create_agy_handlers(
    swarm_dir: Path, workspace_root: Path, caller: str = "coordinator"
) -> SwarmToolHandlers:
    os.environ["DSH_SWARM_ENABLED"] = "1"
    worker_runner = WorkerProcessManager(swarm_dir=swarm_dir, workspace_root=workspace_root)
    bm = BoardManager(
        swarm_dir,
        on_member_mentioned=build_mention_wakeup_callback(swarm_dir, workspace_root),
    )
    return SwarmToolHandlers(
        bm,
        caller_agent_name=caller,
        worker_runner=worker_runner,
        model_lister=list_dsh_models,
    )


def build_mcp_tools(worker_mode: bool = False) -> List[Dict[str, Any]]:
    mcp_tools: List[Dict[str, Any]] = []
    for agy_name, orig_name in TOOL_MAP.items():
        if worker_mode and agy_name == "dswarm_wait":
            continue
        orig = next(t for t in TOOLS if t["name"] == orig_name)
        schema = copy.deepcopy(orig["inputSchema"])
        schema["title"] = agy_name

        if agy_name == "dswarm":
            desc = (
                "Manage the DSH multi-agent swarm on the shared message board "
                "(powered by local DeepSeek Harness and opencode-go / DSH providers). "
                "Actions: status, models, add, model, kill, title, channel."
            )
            if not worker_mode:
                schema["properties"]["cwd"] = {
                    "type": "string",
                    "description": (
                        "Optional absolute project/workspace directory for this swarm "
                        "(recommended on the first `title` or `add` call)."
                    ),
                }
                schema["properties"]["reset"] = {
                    "type": "boolean",
                    "description": (
                        "When true (e.g. with action='title' when starting a brand-new swarm), "
                        "stops old workers and archives any previous board in that workspace."
                    ),
                }
            schema["properties"]["model"]["description"] = (
                "DSH model or alias for this worker: 'flash'/'mini' (deepseek-v4.1-flash), "
                "'nano'/'glm-flash' (glm-5.3-flash), 'full'/'glm' (glm-5.3), "
                "'code' (kimi-k2.7-code), 'haiku' (claude-haiku-5-5), 'pro' (deepseek-v4-pro), "
                "or any '<provider>/<model>' listed by action='models'."
            )
        elif agy_name == "dswarm_post":
            desc = (
                "Post a message to the DSH Swarm board. Use @<name> to wake a specific worker, "
                "@all to broadcast, or @#channel to wake a channel."
            )
        elif agy_name == "dswarm_read":
            desc = "Read messages from the DSH Swarm board (since sequence N, specific seqs, or status=true)."
        else:
            desc = (
                "Park and wait until a new DSH Swarm board message wakes you "
                "(zero tokens while waiting; wakes immediately on @coordinator or @all)."
            )

        mcp_tools.append({"name": agy_name, "description": desc, "inputSchema": schema})
    return mcp_tools


def execute_agy_tool(
    tool_name: str,
    raw_args: Dict[str, Any],
    fixed_swarm_dir: Optional[str] = None,
    default_caller: str = "coordinator",
    worker_mode: bool = False,
    state_file: Optional[Path] = None,
) -> Any:
    if tool_name not in TOOL_MAP or (worker_mode and tool_name == "dswarm_wait"):
        raise ValueError(f"Unknown tool: {tool_name}")

    args = dict(raw_args or {})
    requested_cwd = None
    do_reset = False

    if tool_name == "dswarm" and not worker_mode:
        if "cwd" in args:
            requested_cwd = args.pop("cwd")
            if requested_cwd is not None and not isinstance(requested_cwd, str):
                raise ValueError("'cwd' must be a string path")
        if "reset" in args:
            do_reset = args.pop("reset")
            if not isinstance(do_reset, bool):
                raise ValueError("'reset' must be a boolean")

    orig_name = TOOL_MAP[tool_name]
    if not validate_tool_arguments(orig_name, args):
        raise ValueError(f"Invalid arguments for {tool_name}: {json.dumps(args, ensure_ascii=False)}")

    swarm_dir, workspace_root = resolve_runtime_paths(
        explicit_swarm_dir=fixed_swarm_dir,
        requested_cwd=requested_cwd,
        state_file=state_file,
    )
    if do_reset:
        reset_swarm_directory(swarm_dir, workspace_root)

    handlers = create_agy_handlers(swarm_dir=swarm_dir, workspace_root=workspace_root, caller=default_caller)
    if orig_name == "swarm":
        res = handlers.handle_swarm(**args)
        if isinstance(res, dict) and args.get("action") == "models":
            res["selection"] = {
                "backend": "DeepSeek Harness (dsh --profile acp-opencode)",
                "aliases": {
                    "default / flash / mini": "opencode-go/deepseek-v4.1-flash (low)",
                    "nano / glm-flash": "opencode-go/glm-5.3-flash (low)",
                    "full / glm": "opencode-go/glm-5.3",
                    "code / kimi": "opencode-go/kimi-k2.7-code",
                    "haiku": "opencode-go-anthropic/claude-haiku-5-5",
                    "pro": "opencode-go/deepseek-v4-pro",
                },
                "pass_through": "Any '<provider>/<model>' or '<provider>/<model>(effort)' configured in dsh cordis.patch.yml",
            }
            res.pop("note", None)
        if isinstance(res, dict) and args.get("action") in ("status", "add", "title"):
            res["swarm_dir"] = str(swarm_dir)
            res["workspace_root"] = str(workspace_root)
        return res
    if orig_name == "post_message":
        return handlers.handle_post_message(**args)
    if orig_name == "read_board":
        return handlers.handle_read_board(**args)
    return handlers.handle_swarm_wait(**args)


class StdioMcpServer:
    def __init__(
        self,
        fixed_swarm_dir: Optional[str] = None,
        caller: str = "coordinator",
        worker_mode: bool = False,
    ):
        self.fixed_swarm_dir = fixed_swarm_dir
        self.caller = caller
        self.worker_mode = worker_mode
        self.tools = build_mcp_tools(worker_mode=worker_mode)
        self._write_lock = threading.Lock()

    def send(self, payload: Dict[str, Any]) -> None:
        with self._write_lock:
            sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def handle_call_tool(self, req_id: Any, params: Dict[str, Any]) -> None:
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            out = execute_agy_tool(
                tool_name=str(name),
                raw_args=arguments,
                fixed_swarm_dir=self.fixed_swarm_dir,
                default_caller=self.caller,
                worker_mode=self.worker_mode,
            )
            is_err = (isinstance(out, dict) and "error" in out) or (
                isinstance(out, str) and out.startswith("Error:")
            )
            text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=2)
            self.send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        **({"isError": True} if is_err else {}),
                        "content": [{"type": "text", "text": text}],
                    },
                }
            )
        except Exception as exc:
            self.send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                    },
                }
            )

    def serve_forever(self) -> int:
        for line in sys.stdin:
            stripped = line.strip()
            if not stripped or stripped.startswith("Content-Length:"):
                continue
            try:
                msg = json.loads(stripped)
            except ValueError:
                continue
            if not isinstance(msg, dict) or "id" not in msg:
                continue

            req_id = msg["id"]
            method = msg.get("method")
            params = msg.get("params") or {}

            if method == "initialize":
                self.send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                        },
                    }
                )
            elif method == "ping":
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "tools/list":
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.tools}})
            elif method == "resources/list":
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}})
            elif method == "prompts/list":
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}})
            elif method == "tools/call":
                threading.Thread(
                    target=self.handle_call_tool, args=(req_id, params), daemon=True
                ).start()
            else:
                self.send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Method not found: {method}"},
                    }
                )
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pt_swarm.agy_server")
    parser.add_argument("--swarm-dir", default=None)
    parser.add_argument("--caller", default="coordinator")
    parser.add_argument("--worker-mode", action="store_true")
    args = parser.parse_args(argv)

    os.environ["DSH_SWARM_ENABLED"] = "1"
    server = StdioMcpServer(
        fixed_swarm_dir=args.swarm_dir,
        caller=args.caller,
        worker_mode=args.worker_mode,
    )
    return server.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())

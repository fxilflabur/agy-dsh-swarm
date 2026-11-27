"""Unified DeepSeek Harness (dsh) ACP execution backend for pt-swarm.

Drives persistent DSH sessions over Agent Client Protocol (ACP) stdio:
- Reads all configured LLM providers & models from `~/.dsh/profiles/<profile>/cordis.patch.yml`
  (including `opencode-go`, `opencode-go-anthropic`, and any custom OpenAI/Anthropic endpoints).
- Dynamically attaches the swarm board MCP server (`pt_swarm.agy_server --worker-mode`)
  to every spawned/resumed DSH worker session.
- Persists `<worker_name> -> <dsh_session_id>` in `<swarm_dir>/dsh_sessions.json` so
  woken workers resume full conversation context via `session/resume` while consuming
  0 MB RAM when idle (`waiting`).
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .board_manager import BoardManager, _CrossProcessLock
from .model_selection import FULL_SELECTOR, MINI_SELECTOR, NANO_SELECTOR

DEFAULT_DSH_PROFILE = "acp-opencode"
MAX_CONSECUTIVE_TURNS = 6
PROMPT_TIMEOUT_SECONDS = 600.0

MODEL_ALIASES: Dict[str, Tuple[str, str, Optional[str]]] = {
    "default": ("opencode-go", "deepseek-v4.1-flash", "low"),
    "auto": ("opencode-go", "deepseek-v4.1-flash", "low"),
    "flash": ("opencode-go", "deepseek-v4.1-flash", "low"),
    "mini": ("opencode-go", "deepseek-v4.1-flash", "low"),
    MINI_SELECTOR.lower(): ("opencode-go", "deepseek-v4.1-flash", "low"),
    "nano": ("opencode-go", "glm-5.3-flash", "low"),
    "glm-flash": ("opencode-go", "glm-5.3-flash", "low"),
    NANO_SELECTOR.lower(): ("opencode-go", "glm-5.3-flash", "low"),
    "full": ("opencode-go", "glm-5.3", None),
    "glm": ("opencode-go", "glm-5.3", None),
    FULL_SELECTOR.lower(): ("opencode-go", "glm-5.3", None),
    "code": ("opencode-go", "kimi-k2.7-code", None),
    "kimi": ("opencode-go", "kimi-k2.7-code", None),
    "haiku": ("opencode-go-anthropic", "claude-haiku-5-5", None),
    "qwen-flash": ("opencode-go-anthropic", "qwen3.8-flash", None),
    "qwen-max": ("opencode-go-anthropic", "qwen4-max", None),
    "pro": ("opencode-go", "deepseek-v4-pro", None),
}

_EFFORT_SUFFIX_RE = re.compile(r"^(.+)\(([a-zA-Z0-9_-]+)\)$")


def discover_dsh_home() -> Path:
    env_home = (os.environ.get("DSH_HOME") or "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".dsh").resolve()


def discover_dsh_profile() -> str:
    env_prof = (os.environ.get("DSH_PROFILE") or "").strip()
    if env_prof:
        return env_prof
    dsh_home = discover_dsh_home()
    if (dsh_home / "profiles" / DEFAULT_DSH_PROFILE).is_dir():
        return DEFAULT_DSH_PROFILE
    return "acp"


def discover_dsh_command(profile: Optional[str] = None) -> Optional[Tuple[List[str], Dict[str, str]]]:
    """Return `(argv, extra_env)` to boot `dsh --profile <profile>` over stdio."""
    prof = profile or discover_dsh_profile()

    env_exe = (os.environ.get("DSH_EXECUTABLE") or "").strip()
    env_cli_js = (os.environ.get("DSH_CLI_JS") or "").strip()

    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        default_dir = Path(local_app) / "Programs" / "DeepSeek Harness"
        exe_path = Path(env_exe) if env_exe else default_dir / "DeepSeek Harness.exe"
        cli_js_path = (
            Path(env_cli_js)
            if env_cli_js
            else default_dir
            / "resources"
            / "app.asar"
            / "dsh"
            / "node_modules"
            / "@deepseek-ai"
            / "dsh-desktop-host"
            / "lib"
            / "cli.js"
        )
        if exe_path.is_file():
            return (
                [str(exe_path), "--expose-internals", str(cli_js_path), "--profile", prof],
                {"ELECTRON_RUN_AS_NODE": "1"},
            )

    dsh_bin = env_exe or shutil.which("dsh")
    if dsh_bin:
        return ([dsh_bin, "--profile", prof], {})
    return None


def default_dsh_worker_cmd() -> Optional[List[str]]:
    if discover_dsh_command() is None:
        return None
    return [
        sys.executable,
        "-m",
        "pt_swarm.dsh_backend",
        "--swarm-dir",
        "{swarm_dir}",
        "--name",
        "{name}",
        "--role",
        "{role}",
        "--workspace",
        "{workspace}",
        "--workspace-mode",
        "{workspace_mode}",
        "--brief-seq",
        "{brief_seq}",
        "--model",
        "{model}",
        "--prompt",
        "{prompt}",
    ]


def parse_cordis_patch_models(patch_file: Path) -> List[Dict[str, Any]]:
    """Lightweight dependency-free parser for `llm-pi-ai` providers in `cordis.patch.yml`."""
    if not patch_file.is_file():
        return []
    try:
        lines = patch_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []

    results: List[Dict[str, Any]] = []
    in_providers = False
    providers_indent = -1
    current_provider: Optional[str] = None
    provider_indent = -1
    provider_display = ""
    in_models = False
    models_indent = -1
    current_model: Optional[Dict[str, Any]] = None
    in_efforts = False
    efforts_indent = -1

    def flush_model():
        nonlocal current_model
        if current_provider and current_model and current_model.get("id"):
            mid = current_model["id"]
            mname = current_model.get("name") or mid
            desc = f"{provider_display or current_provider}: {mname}"
            efforts = current_model.get("efforts") or []
            full_name = f"{current_provider}/{mid}"
            results.append(
                {
                    "name": full_name,
                    "description": desc,
                    "selectable": [f"{full_name}({e})" for e in efforts],
                }
            )
        current_model = None

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if stripped.startswith("- id:") and indent == 0:
            flush_model()
            in_providers = False
            current_provider = None
            in_models = False
            in_efforts = False
            continue

        if stripped == "providers:":
            in_providers = True
            providers_indent = indent
            current_provider = None
            in_models = False
            continue

        if not in_providers:
            continue

        if indent <= providers_indent:
            flush_model()
            in_providers = False
            continue

        # Provider block header (e.g. `opencode-go:`)
        if (
            (provider_indent == -1 or indent == provider_indent)
            and stripped.endswith(":")
            and not stripped.startswith("-")
            and ":" not in stripped[:-1]
        ):
            flush_model()
            provider_indent = indent
            current_provider = stripped[:-1].strip()
            provider_display = current_provider
            in_models = False
            in_efforts = False
            continue

        if current_provider is None:
            continue

        if not in_models and stripped.startswith("displayName:"):
            provider_display = stripped.split(":", 1)[1].strip().strip("'\"")
            continue

        if stripped == "models:" and indent > provider_indent:
            flush_model()
            in_models = True
            models_indent = indent
            in_efforts = False
            continue

        if in_models:
            if indent <= models_indent and stripped != "models:":
                flush_model()
                in_models = False
                in_efforts = False
                continue

            if stripped.startswith("- id:"):
                flush_model()
                mid = stripped.split(":", 1)[1].strip().strip("'\"")
                current_model = {"id": mid, "name": mid, "efforts": []}
                in_efforts = False
                continue

            if current_model is not None:
                if in_efforts:
                    if indent <= efforts_indent:
                        in_efforts = False
                    else:
                        if ":" in stripped and not stripped.startswith("-"):
                            ekey, eval_part = stripped.split(":", 1)
                            ekey = ekey.strip()
                            eval_part = eval_part.strip()
                            if eval_part and eval_part != "false":
                                current_model["efforts"].append(ekey)
                        continue

                if stripped.startswith("name:"):
                    current_model["name"] = stripped.split(":", 1)[1].strip().strip("'\"")
                elif stripped.startswith("reasoningEfforts:"):
                    rest = stripped.split(":", 1)[1].strip()
                    if rest and rest != "false":
                        pass
                    elif rest == "":
                        in_efforts = True
                        efforts_indent = indent

    flush_model()
    return results


def list_dsh_models(profile: Optional[str] = None) -> List[Dict[str, Any]]:
    prof = profile or discover_dsh_profile()
    patch_path = discover_dsh_home() / "profiles" / prof / "cordis.patch.yml"
    models = parse_cordis_patch_models(patch_path)
    if not models and prof != "desktop":
        desktop_patch = discover_dsh_home() / "profiles" / "desktop" / "cordis.patch.yml"
        models = parse_cordis_patch_models(desktop_patch)
    return models


def resolve_dsh_route(
    selector: Optional[str], config_options: Optional[List[Dict[str, Any]]] = None
) -> Tuple[Optional[str], Optional[str]]:
    """Map a swarm model selector into `(acp_model_option_json, reasoning_effort)`."""
    raw = (selector or "").strip()
    effort: Optional[str] = None

    m = _EFFORT_SUFFIX_RE.match(raw)
    if m:
        raw = m.group(1).strip()
        effort = m.group(2).strip()

    lower = raw.lower()
    if not lower:
        lower = "default"

    env_override = None
    if lower in ("full", FULL_SELECTOR.lower()):
        env_override = (os.environ.get("DSH_SWARM_MODEL_FULL") or "").strip()
    elif lower in ("mini", "flash", "default", "auto", MINI_SELECTOR.lower()):
        env_override = (os.environ.get("DSH_SWARM_MODEL_MINI") or "").strip()
    elif lower in ("nano", NANO_SELECTOR.lower()):
        env_override = (os.environ.get("DSH_SWARM_MODEL_NANO") or "").strip()

    if env_override and "/" in env_override:
        prov, mod = env_override.split("/", 1)
        return json.dumps([prov.strip(), mod.strip()]), effort

    if lower in MODEL_ALIASES:
        prov, mod, default_effort = MODEL_ALIASES[lower]
        return json.dumps([prov, mod]), (effort or default_effort)

    if "/" in raw:
        prov, mod = raw.split("/", 1)
        return json.dumps([prov.strip(), mod.strip()]), effort

    # Match bare model ID against live `configOptions` catalog from DSH
    model_opt = next((o for o in (config_options or []) if o.get("id") == "model"), None)
    if model_opt:
        preferred = None
        fallback = None
        for group in model_opt.get("options") or []:
            entries = group.get("options") if isinstance(group, dict) and "options" in group else [group]
            for entry in entries or []:
                val = entry.get("value")
                if not isinstance(val, str):
                    continue
                try:
                    prov, mod = json.loads(val)
                except Exception:
                    continue
                if str(mod).lower() == lower:
                    if str(prov).startswith("opencode-go"):
                        preferred = val
                        break
                    fallback = fallback or val
            if preferred:
                break
        if preferred or fallback:
            return (preferred or fallback), effort

    return json.dumps(["opencode-go", raw]), effort


class _AcpClient:
    """Minimal thread-safe JSON-RPC 2.0 stdio client for `dsh --profile acp-opencode`."""

    def __init__(self, cmd: List[str], extra_env: Dict[str, str], cwd: Path):
        env = os.environ.copy()
        env.update(extra_env)
        popen_kwargs: Dict[str, Any] = {}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        self.proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **popen_kwargs,
        )
        self._write_lock = threading.Lock()
        self._next_id = 1
        self._pending: Dict[int, "queue.Queue[Dict[str, Any]]"] = {}
        self._pending_lock = threading.Lock()
        self.text_chunks: List[str] = []
        self.stderr_tail: List[str] = []
        self._closed = False

        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            if len(self.stderr_tail) >= 30:
                self.stderr_tail.pop(0)
            self.stderr_tail.append(line.rstrip("\r\n"))

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except ValueError:
                continue
            self._handle_message(msg)
        self._closed = True
        with self._pending_lock:
            for q in self._pending.values():
                q.put({"error": {"code": -32000, "message": "ACP stdout closed"}})

    def _send(self, payload: Dict[str, Any]) -> None:
        with self._write_lock:
            if self.proc.stdin is None or self.proc.poll() is not None:
                raise RuntimeError("DSH ACP process is not running")
            self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def _handle_message(self, msg: Dict[str, Any]) -> None:
        if "id" in msg and "method" not in msg:
            with self._pending_lock:
                q = self._pending.get(msg["id"])
            if q is not None:
                q.put(msg)
            return

        if "id" in msg and isinstance(msg.get("method"), str):
            method = msg["method"]
            if method == "session/request_permission":
                options = (msg.get("params") or {}).get("options") or []
                allow = next(
                    (
                        o
                        for o in options
                        if o.get("kind") == "allow_once" or o.get("optionId") == "allow-once"
                    ),
                    options[0] if options else None,
                )
                outcome = (
                    {"outcome": "selected", "optionId": allow["optionId"]}
                    if allow
                    else {"outcome": "cancelled"}
                )
                try:
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})
                except Exception:
                    pass
                return
            try:
                self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
                    }
                )
            except Exception:
                pass
            return

        if msg.get("method") == "session/update":
            update = (msg.get("params") or {}).get("update") or {}
            if update.get("sessionUpdate") == "agent_message_chunk":
                content = update.get("content") or {}
                if content.get("type") == "text" and content.get("text"):
                    self.text_chunks.append(content["text"])

    def request(self, method: str, params: Dict[str, Any], timeout: float = 60.0) -> Dict[str, Any]:
        with self._pending_lock:
            req_id = self._next_id
            self._next_id += 1
            q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=1)
            self._pending[req_id] = q
        try:
            self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            try:
                resp = q.get(timeout=timeout)
            except queue.Empty as exc:
                raise TimeoutError(f"ACP request {method!r} timed out after {timeout}s") from exc
            if "error" in resp:
                err = resp["error"]
                tail = "\n".join(self.stderr_tail[-8:])
                raise RuntimeError(
                    f"ACP error on {method!r} ({err.get('code')}): {err.get('message')}"
                    + (f"\n{tail}" if tail else "")
                )
            return resp.get("result") or {}
        finally:
            with self._pending_lock:
                self._pending.pop(req_id, None)

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            try:
                self.proc.kill()
            except Exception:
                pass


def _read_dsh_sessions(swarm_dir: Path) -> Dict[str, Any]:
    path = swarm_dir / "dsh_sessions.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_dsh_session(swarm_dir: Path, worker_name: str, session_id: str, cwd: str) -> None:
    lock = _CrossProcessLock(swarm_dir / ".dsh_sessions.lock")
    path = swarm_dir / "dsh_sessions.json"
    with lock:
        data = _read_dsh_sessions(swarm_dir)
        data[worker_name] = {
            "session_id": session_id,
            "cwd": cwd,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)


def _build_turn_prompt(
    name: str,
    role: str,
    workspace: Path,
    workspace_mode: str,
    is_fresh_session: bool,
    initial_prompt: str,
    unread_messages: List[Dict[str, Any]],
    prev_read_seq: int,
) -> str:
    if is_fresh_session:
        header = (
            f"You are swarm member `{name}` (role: `{role}`) collaborating on a shared message board.\n"
            f"Workspace path: `{workspace}` (isolation mode: `{workspace_mode}`).\n\n"
            f"Board MCP tools (already bound to your identity `{name}` — no `caller` argument needed):\n"
            f"- `dswarm_read` (`mcp__dsh_swarm__dswarm_read`): Read board posts (`since`, `seqs`, `channel`, or `status=true`).\n"
            f"- `dswarm_post` (`mcp__dsh_swarm__dswarm_post`): Post to the board. Tag `@<peer>` to hand off work, "
            f"or `@coordinator [done] <concise summary>` when your task is complete (or `@coordinator [blocked] <reason>`).\n"
            f"- `dswarm` (`mcp__dsh_swarm__dswarm`): Inspect `action=\"status\"` or spawn helpers if needed.\n\n"
            f"Operating rules:\n"
            f"1. Complete your work inside `{workspace}` using your file/search/shell tools.\n"
            f"2. Reference earlier posts by `#<seq>` rather than repeating long text.\n"
            f"3. Always publish your result or handoff via `dswarm_post` before finishing. "
            f"Do NOT loop or poll after posting — ending your turn parks `{name}` at zero cost, "
            f"and this exact session will automatically resume whenever someone `@mentions` `{name}` again.\n\n"
            f"---\n{initial_prompt}"
        )
        if unread_messages:
            extra = "\n".join(
                f"#{m['seq']} [{m.get('time', '')}] {m.get('agent', '?')}: {m.get('text', '')}"
                for m in unread_messages
            )
            return f"{header}\n\nRecent board context:\n{extra}"
        return header

    if unread_messages:
        formatted = "\n\n".join(
            f"#{m['seq']} [{m.get('time', '')}] {m.get('agent', '?')} (channel: {m.get('channel', 'main')}):\n{m.get('text', '')}"
            for m in unread_messages
        )
        return (
            f"[Swarm Wakeup for @{name}] New board message(s) since #{prev_read_seq}:\n\n"
            f"{formatted}\n\n"
            f"Handle the requested follow-up in `{workspace}`, publish your reply or `[done]` update "
            f"with `dswarm_post`, and finish your turn."
        )
    return initial_prompt


def _unread_mentions_for_worker(bm: BoardManager, name: str) -> Tuple[int, List[Dict[str, Any]]]:
    """Check under board lock if unread messages directly mentioning `@name` or `@all` exist."""
    with bm.lock:
        members = bm.read_members().get("members", {})
        m_info = members.get(name) or {}
        if m_info.get("killed"):
            return 0, []
        last_read = int(m_info.get("last_read_seq", 0))
        all_msgs = bm.read_raw_messages()
        newer = [m for m in all_msgs if int(m.get("seq", 0)) > last_read and m.get("agent") != name]
        if not newer:
            return last_read, []
        triggered = False
        for msg in newer:
            mentioned, is_all, _ = bm.parse_mentions(msg.get("text", ""), [name])
            if is_all or name in mentioned:
                triggered = True
                break
        if not triggered:
            return last_read, []
        fetched = bm.read_messages(since=last_read, limit=50, reader=name)
        return last_read, fetched.get("messages", [])


def run_dsh_worker(
    swarm_dir: Path,
    name: str,
    role: str,
    workspace: Path,
    workspace_mode: str,
    model_selector: str,
    initial_prompt: str,
    brief_seq: int = 0,
) -> int:
    dsh_cmd_info = discover_dsh_command()
    if dsh_cmd_info is None:
        print("Error: DeepSeek Harness executable not found.", file=sys.stderr)
        return 2

    from .agy_server import build_mention_wakeup_callback

    bm = BoardManager(swarm_dir, on_member_mentioned=build_mention_wakeup_callback(swarm_dir, workspace))
    members = bm.read_members().get("members", {})
    if members.get(name, {}).get("killed"):
        return 0

    bm.set_member_wake_mode(name, "working")

    cmd, extra_env = dsh_cmd_info
    repo_root = str(Path(__file__).resolve().parent.parent)
    mcp_servers = [
        {
            "name": "dsh_swarm",
            "command": os.path.abspath(sys.executable),
            "args": [
                "-m",
                "pt_swarm.agy_server",
                "--swarm-dir",
                str(swarm_dir.resolve()),
                "--caller",
                name,
                "--worker-mode",
            ],
            "env": [
                {"name": "PYTHONPATH", "value": repo_root},
                {"name": "DSH_SWARM_ENABLED", "value": "1"},
            ],
        }
    ]

    acp = _AcpClient(cmd, extra_env, cwd=workspace)
    session_id: Optional[str] = None
    try:
        acp.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, timeout=45.0)

        saved = _read_dsh_sessions(swarm_dir).get(name)
        is_fresh = True
        config_options: List[Dict[str, Any]] = []

        if isinstance(saved, dict) and saved.get("session_id"):
            candidate_sid = str(saved["session_id"])
            try:
                resumed = acp.request(
                    "session/resume",
                    {
                        "sessionId": candidate_sid,
                        "cwd": str(workspace.resolve()),
                        "mcpServers": mcp_servers,
                    },
                    timeout=30.0,
                )
                session_id = candidate_sid
                config_options = resumed.get("configOptions") or []
                is_fresh = False
            except Exception as exc:
                print(f"[dsh_backend] session/resume fallback to new for {name}: {exc}", file=sys.stderr)

        if session_id is None:
            created = acp.request(
                "session/new",
                {"cwd": str(workspace.resolve()), "mcpServers": mcp_servers},
                timeout=30.0,
            )
            session_id = str(created["sessionId"])
            config_options = created.get("configOptions") or []
            _save_dsh_session(swarm_dir, name, session_id, str(workspace.resolve()))

        # Select requested model + optional reasoning effort
        desired_val, desired_effort = resolve_dsh_route(model_selector, config_options)
        current_model_opt = next((o for o in config_options if o.get("id") == "model"), None)
        if desired_val and (not current_model_opt or current_model_opt.get("currentValue") != desired_val):
            try:
                updated = acp.request(
                    "session/set_config_option",
                    {"sessionId": session_id, "configId": "model", "value": desired_val},
                    timeout=20.0,
                )
                config_options = updated.get("configOptions") or config_options
            except Exception as exc:
                print(f"[dsh_backend] model selection warning ({desired_val}): {exc}", file=sys.stderr)

        if desired_effort:
            effort_opt = next((o for o in config_options if o.get("id") == "reasoning_effort"), None)
            valid_efforts = [o.get("value") for o in (effort_opt.get("options") or [])] if effort_opt else []
            if effort_opt and desired_effort in valid_efforts and effort_opt.get("currentValue") != desired_effort:
                try:
                    acp.request(
                        "session/set_config_option",
                        {"sessionId": session_id, "configId": "reasoning_effort", "value": desired_effort},
                        timeout=15.0,
                    )
                except Exception:
                    pass

        # Prepare first turn unread snapshot & advance read cursor past delivered brief/mentions
        m_state = bm.read_members().get("members", {}).get(name, {})
        prev_read = int(m_state.get("last_read_seq", 0))
        unread_res = bm.read_messages(since=prev_read, limit=50, reader=name)
        unread_msgs = unread_res.get("messages", [])

        turn_prompt = _build_turn_prompt(
            name=name,
            role=role,
            workspace=workspace,
            workspace_mode=workspace_mode,
            is_fresh_session=is_fresh,
            initial_prompt=initial_prompt,
            unread_messages=[] if brief_seq > 0 else unread_msgs,
            prev_read_seq=prev_read,
        )

        for turn_idx in range(MAX_CONSECUTIVE_TURNS):
            if bm.read_members().get("members", {}).get(name, {}).get("killed"):
                break

            pre_turn_head = bm._board_high_water()
            acp.text_chunks.clear()
            acp.request(
                "session/prompt",
                {"sessionId": session_id, "prompt": [{"type": "text", "text": turn_prompt}]},
                timeout=PROMPT_TIMEOUT_SECONDS,
            )
            assistant_text = "".join(acp.text_chunks).strip()

            # Safety fallback: if worker forgot to call dswarm_post, publish its output to @coordinator
            raw_after = bm.read_raw_messages()
            posted_this_turn = any(
                int(m.get("seq", 0)) > pre_turn_head and m.get("agent") == name for m in raw_after
            )
            if not posted_this_turn and assistant_text and role not in ("narrator", "monitor"):
                bm.post_message(
                    agent=name,
                    text=f"@coordinator [done] {assistant_text}",
                )

            # Check if new @mentions arrived while we were busy
            if turn_idx + 1 >= MAX_CONSECUTIVE_TURNS:
                break
            catchup_since, catchup_msgs = _unread_mentions_for_worker(bm, name)
            if not catchup_msgs:
                break
            turn_prompt = _build_turn_prompt(
                name=name,
                role=role,
                workspace=workspace,
                workspace_mode=workspace_mode,
                is_fresh_session=False,
                initial_prompt="",
                unread_messages=catchup_msgs,
                prev_read_seq=catchup_since,
            )

        try:
            acp.request("session/close", {"sessionId": session_id}, timeout=15.0)
        except Exception:
            pass
        return 0
    finally:
        head_now = bm._board_high_water()
        if not bm.read_members().get("members", {}).get(name, {}).get("killed"):
            bm.set_member_wake_mode(name, "mentions", wait_since=head_now)
        acp.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pt_swarm.dsh_backend")
    parser.add_argument("--swarm-dir", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--role", default="worker")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--workspace-mode", default="inherit")
    parser.add_argument("--brief-seq", type=int, default=0)
    parser.add_argument("--model", default="default")
    parser.add_argument("--prompt", required=True)
    args = parser.parse_args(argv)

    return run_dsh_worker(
        swarm_dir=Path(args.swarm_dir).resolve(),
        name=args.name,
        role=args.role,
        workspace=Path(args.workspace).resolve(),
        workspace_mode=args.workspace_mode,
        model_selector=args.model,
        initial_prompt=args.prompt,
        brief_seq=args.brief_seq,
    )


if __name__ == "__main__":
    raise SystemExit(main())

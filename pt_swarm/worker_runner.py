"""
Worker Process Supervisor for pt-swarm.

Spawns, tracks, wakes, and terminates background worker processes (or in-process
threads) when `swarm(action="add")` or an `@mention` targets a worker.
"""

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:  # ctypes ships with CPython, but never let an import failure break the server.
    import ctypes
    import ctypes.util
except Exception:  # pragma: no cover - defensive
    ctypes = None  # type: ignore[assignment]

from .model_selection import read_session_model, resolve_model
from .workspace_manager import WorkspaceManager
from .board_manager import _CrossProcessLock

# `proc_pidinfo(pid, PROC_PIDTBSDINFO, ...)` fills a `struct proc_bsdinfo`.
# The layout below is the 136-byte macOS definition; the start time is the
# process's boot-relative creation stamp, so a recycled PID cannot match it.
_PROC_PIDTBSDINFO = 3

if ctypes is not None:

    class _ProcBsdInfo(ctypes.Structure):
        _fields_ = [
            ("pbi_flags", ctypes.c_uint32),
            ("pbi_status", ctypes.c_uint32),
            ("pbi_xstatus", ctypes.c_uint32),
            ("pbi_pid", ctypes.c_uint32),
            ("pbi_ppid", ctypes.c_uint32),
            ("pbi_uid", ctypes.c_uint32),
            ("pbi_gid", ctypes.c_uint32),
            ("pbi_ruid", ctypes.c_uint32),
            ("pbi_rgid", ctypes.c_uint32),
            ("pbi_svuid", ctypes.c_uint32),
            ("pbi_svgid", ctypes.c_uint32),
            ("rfu_1", ctypes.c_uint32),
            ("pbi_comm", ctypes.c_char * 16),
            ("pbi_name", ctypes.c_char * 32),
            ("pbi_nfiles", ctypes.c_uint32),
            ("pbi_pgid", ctypes.c_uint32),
            ("pbi_pjobc", ctypes.c_uint32),
            ("e_tdev", ctypes.c_uint32),
            ("e_tpgid", ctypes.c_uint32),
            ("pbi_nice", ctypes.c_int32),
            ("pbi_start_tvsec", ctypes.c_uint64),
            ("pbi_start_tvusec", ctypes.c_uint64),
        ]

    _PROC_BSDINFO_SIZE = ctypes.sizeof(_ProcBsdInfo)
else:  # pragma: no cover - defensive
    _ProcBsdInfo = None  # type: ignore[assignment]
    _PROC_BSDINFO_SIZE = 0

_libproc: Any = None
_libproc_resolved = False


def _load_libproc() -> Any:
    """Load macOS libproc once; return None when it is unavailable."""
    global _libproc, _libproc_resolved
    if _libproc_resolved:
        return _libproc
    _libproc_resolved = True
    if ctypes is None:
        return None
    candidates = []
    try:
        candidates.append(ctypes.util.find_library("proc"))
    except Exception:  # pragma: no cover - defensive
        pass
    candidates.append("/usr/lib/libproc.dylib")
    for candidate in candidates:
        if not candidate:
            continue
        try:
            lib = ctypes.CDLL(candidate)
        except OSError:
            continue
        try:
            lib.proc_pidinfo.restype = ctypes.c_int
            lib.proc_pidinfo.argtypes = [
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint64,
                ctypes.c_void_p,
                ctypes.c_int,
            ]
        except AttributeError:  # pragma: no cover - defensive
            continue
        _libproc = lib
        break
    return _libproc


def _darwin_start_marker(pid: int) -> Optional[str]:
    lib = _load_libproc()
    if lib is None or _ProcBsdInfo is None:
        return None
    info = _ProcBsdInfo()
    try:
        written = lib.proc_pidinfo(
            pid, _PROC_PIDTBSDINFO, 0, ctypes.byref(info), _PROC_BSDINFO_SIZE
        )
    except Exception:  # pragma: no cover - defensive
        return None
    # A short (or zero) result means the kernel has no BSD info for this pid:
    # it is gone, a zombie, or not visible to us. Never guess a marker.
    if written != _PROC_BSDINFO_SIZE:
        return None
    return f"{info.pbi_start_tvsec}.{info.pbi_start_tvusec}"


def _windows_start_marker(pid: int) -> Optional[str]:
    import ctypes as _ctypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = _ctypes.windll.kernel32
    # A HANDLE is pointer-sized, so declare the signatures instead of letting
    # ctypes default to c_int and truncate the handle on 64-bit Windows.
    kernel32.OpenProcess.restype = _ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [_ctypes.c_uint32, _ctypes.c_int, _ctypes.c_uint32]
    kernel32.GetProcessTimes.restype = _ctypes.c_int
    kernel32.GetProcessTimes.argtypes = [
        _ctypes.c_void_p,
        _ctypes.c_void_p,
        _ctypes.c_void_p,
        _ctypes.c_void_p,
        _ctypes.c_void_p,
    ]
    kernel32.CloseHandle.restype = _ctypes.c_int
    kernel32.CloseHandle.argtypes = [_ctypes.c_void_p]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        # FILETIME is two DWORDs; a 64-bit value has the same layout and the
        # creation stamp is all we need, so read it as one integer.
        creation = _ctypes.c_uint64()
        exited = _ctypes.c_uint64()
        kernel_time = _ctypes.c_uint64()
        user_time = _ctypes.c_uint64()
        ok = kernel32.GetProcessTimes(
            handle,
            _ctypes.byref(creation),
            _ctypes.byref(exited),
            _ctypes.byref(kernel_time),
            _ctypes.byref(user_time),
        )
        if not ok:
            return None
        return str(creation.value)
    finally:
        kernel32.CloseHandle(handle)


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        SYNCHRONIZE = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid
        )
        if not handle:
            return False
        try:
            WAIT_TIMEOUT = 0x00000102
            res = ctypes.windll.kernel32.WaitForSingleObject(handle, 0)
            return res == WAIT_TIMEOUT
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        # EPERM: the process exists but belongs to another user. It is alive,
        # just not ours to probe -- reporting it dead would let a caller treat
        # an unrelated process as a confirmed kill.
        return True
    except OSError:
        return False


def _process_start_marker(pid: int) -> Optional[str]:
    """Return a per-boot process start marker, so recycled PIDs are not mistaken for workers."""
    if pid <= 0:
        return None
    if sys.platform.startswith("linux"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        # `comm` can contain spaces and parens, so parse the fields after the last ')'.
        fields = stat.rsplit(")", 1)[-1].split()
        # Overall field 22 is the process start time; the first field after ')'
        # is overall field 3 (state).
        return fields[19] if len(fields) >= 20 else None
    if sys.platform == "darwin":
        return _darwin_start_marker(pid)
    if sys.platform == "win32":
        try:
            return _windows_start_marker(pid)
        except Exception:  # pragma: no cover - defensive
            return None
    return None


def _process_state(pid: int) -> Optional[str]:
    """Return process state, including zombie state, where the platform exposes it."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    fields = stat.rsplit(")", 1)[-1].split()
    return fields[0] if fields else None


def _is_zombie(pid: int) -> bool:
    """Report a process that has exited but has not been reaped by its parent.

    A zombie still answers `os.kill(pid, 0)`, so without this check a terminated
    child would never look dead to its supervisor. Linux exposes the state in
    /proc; on macOS the kernel stops serving BSD info for the process.
    """
    state = _process_state(pid)
    if state is not None:
        return state == "Z"
    if sys.platform == "darwin":
        return _darwin_start_marker(pid) is None
    return False


class WorkerProcessManager:
    def __init__(
        self,
        swarm_dir: Path,
        workspace_root: Optional[Path] = None,
        worker_cmd_template: Optional[List[str]] = None,
        in_process_spawner: Optional[Callable[[Dict[str, Any]], Any]] = None,
        spawn_grace_seconds: float = 0.25,
    ):
        self.swarm_dir = Path(swarm_dir).resolve()
        self.logs_dir = self.swarm_dir / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.pids_dir = self.swarm_dir / "pids"
        self.pids_dir.mkdir(parents=True, exist_ok=True)
        self.workspace_root = (
            Path(workspace_root).resolve() if workspace_root else Path.cwd().resolve()
        )
        self.workspace_manager = WorkspaceManager(
            self.workspace_root, worktrees_dir=self.swarm_dir / "workspaces"
        )
        self.worker_cmd_template = worker_cmd_template or self._resolve_default_cmd()
        self.in_process_spawner = in_process_spawner
        self.spawn_grace_seconds = spawn_grace_seconds
        self._processes: Dict[str, subprocess.Popen] = {}
        self._log_handles: Dict[str, Any] = {}
        self._workspace_modes: Dict[str, str] = {}
        self._lock = threading.RLock()
        self._spawn_lock = threading.Lock()

    def _spawn_reservation(self, name: str) -> _CrossProcessLock:
        """Serialize a worker name across server processes."""
        return _CrossProcessLock(self.pids_dir / f".{name}.spawn.lock")

    def _workspace_mode(self, name: str) -> str:
        entry = self._read_pid(name)
        if entry is not None and len(entry) > 2 and entry[2] in ("inherit", "share", "branch"):
            return entry[2]
        return self._workspace_modes.get(name, "inherit")

    @staticmethod
    def _resolve_default_cmd() -> Optional[List[str]]:
        env_cmd = os.environ.get("POLYTOKEN_WORKER_CMD")
        if env_cmd:
            tokens = shlex.split(env_cmd, posix=(os.name != "nt"))
            if os.name == "nt":
                tokens = [
                    t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ('"', "'") else t
                    for t in tokens
                ]
            return tokens
        polytoken_bin = os.environ.get("POLYTOKEN_BIN") or shutil.which("polytoken")
        if polytoken_bin:
            # A bare `polytoken` starts the TUI, which needs a TTY and exits
            # immediately when spawned as a worker. `exec` is the headless mode.
            return [polytoken_bin, "exec", "--model", "{model}", "{prompt}"]
        if os.environ.get("DSH_SWARM_ENABLED") == "1":
            from .dsh_backend import default_dsh_worker_cmd

            return default_dsh_worker_cmd()
        return None

    @property
    def has_spawner(self) -> bool:
        return self.in_process_spawner is not None or bool(self.worker_cmd_template)

    @staticmethod
    def initial_input(name: str, prompt_text: str, brief_seq: int = 0) -> str:
        identity_hint = (
            f'You are `{name}` on the swarm board. Pass caller="{name}" on every '
            f"swarm tool call so your posts, reads, and wake-ups are attributed to you.\n\n"
        )
        body = (
            f"You have just started. Your assignment (recorded on the board as #{brief_seq} for @{name}):\n\n"
            f"{prompt_text}"
            if brief_seq > 0
            else prompt_text
        )
        return identity_hint + body

    @staticmethod
    def _expand_cmd(template: List[str], values: Dict[str, str]) -> List[str]:
        """Substitute placeholders, dropping the model flag when none resolved.

        `polytoken exec --model` rejects the roster's `default` sentinel, so a member
        with no resolved model must start without the flag at all. A `{model}` token
        is removed together with the `--model`/`-m` flag directly before it, which
        leaves a bare `polytoken exec <prompt>`.
        """
        cmd: List[str] = []
        for token in template:
            if "{model}" in token and not values.get("model"):
                if cmd and cmd[-1] in ("--model", "-m"):
                    cmd.pop()
                continue
            cmd.append(token.format(**values))
        return cmd

    def _pid_file(self, name: str) -> Path:
        return self.pids_dir / f"{name}.pid"

    def _read_pid(self, name: str) -> Optional[tuple]:
        pf = self._pid_file(name)
        if not pf.exists():
            return None
        try:
            raw = pf.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            try:
                return int(data["pid"]), data.get("start"), data.get("workspace_mode")
            except (KeyError, TypeError, ValueError):
                return None
        try:
            return int(raw), None
        except ValueError:
            return None

    def _write_pid(self, name: str, pid: int, workspace_mode: str = "inherit") -> None:
        payload = {
            "pid": pid,
            "start": _process_start_marker(pid),
            "workspace_mode": workspace_mode,
        }
        # Publish a complete record in one filesystem operation so concurrent
        # managers never observe a truncated PID entry.
        target = self._pid_file(name)
        temporary = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            temporary.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    def is_running(self, name: str) -> bool:
        with self._lock:
            proc = self._processes.get(name)
            if proc is not None:
                if proc.poll() is None:
                    return True
                self._processes.pop(name, None)
            entry = self._read_pid(name)
            if entry is not None:
                pid, recorded_start = entry[:2]
                if _is_pid_alive(pid):
                    # Identity must be positively re-verified: a PID whose start
                    # marker is missing on either side, or no longer matches, is
                    # a recycled PID or an unreadable one, not our worker.
                    if (
                        recorded_start is not None
                        and _process_start_marker(pid) == recorded_start
                        and not _is_zombie(pid)
                    ):
                        return True
                # A liveness probe is observational only: another process may
                # have atomically replaced this entry with a new worker's PID.
            return False

    def spawn_or_wake(
        self,
        name: str,
        prompt_text: str,
        brief_seq: int = 0,
        model: Optional[str] = None,
        workspace_mode: str = "inherit",
        role: str = "worker",
    ) -> Dict[str, Any]:
        with self._spawn_lock, self._spawn_reservation(name):
            return self._spawn_or_wake_reserved(
                name, prompt_text, brief_seq, model, workspace_mode, role
            )

    def _spawn_or_wake_reserved(
        self,
        name: str,
        prompt_text: str,
        brief_seq: int,
        model: Optional[str],
        workspace_mode: str,
        role: str,
    ) -> Dict[str, Any]:
        with self._lock:
            if self.is_running(name):
                return {"spawned": False, "status": "already_running", "name": name}
        try:
            work_dir = self.workspace_manager.provision_workspace(name, mode=workspace_mode)
        except (OSError, subprocess.SubprocessError) as exc:
            return {"spawned": False, "mode": "workspace_error", "name": name, "error": str(exc)}
        with self._lock:
            self._workspace_modes[name] = workspace_mode
        initial_input = self.initial_input(name, prompt_text, brief_seq)

        # The roster's model field is a request, not a selector: `default` is the
        # sentinel for "use this role's tier" and `session` means the model this
        # Polytoken session is running. Resolve it once, here, so every spawn path
        # (`add`, an @mention wake, a restart) launches with the same selector.
        desired_model, applied_model = resolve_model(
            model, role, read_session_model(self.swarm_dir)
        )

        spec = {
            "name": name,
            "role": role,
            "model": applied_model,
            "desired_model": desired_model,
            "workspace_mode": workspace_mode,
            "workspace_path": str(work_dir),
            "swarm_dir": str(self.swarm_dir),
            "initial_input": initial_input,
            "brief_seq": brief_seq,
        }

        if self.in_process_spawner is not None:
            self.in_process_spawner(spec)
            return {"spawned": True, "mode": "in_process", "name": name, "workspace": str(work_dir)}

        if not self.worker_cmd_template:
            return {
                "spawned": False,
                "mode": "unconfigured",
                "name": name,
                "workspace": str(work_dir),
                "note": (
                    "Set POLYTOKEN_WORKER_CMD or POLYTOKEN_BIN to auto-launch CLI worker "
                    "processes, or make sure `polytoken` is on this daemon's PATH."
                ),
            }

        env = os.environ.copy()
        env["POLYTOKEN_AGENT_NAME"] = name
        env["POLYTOKEN_AGENT_ROLE"] = role
        env["POLYTOKEN_SWARM_DIR"] = str(self.swarm_dir)
        repo_root = str(Path(__file__).resolve().parent.parent)
        existing_py = env.get("PYTHONPATH", "")
        if repo_root not in existing_py.split(os.pathsep):
            env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_py}" if existing_py else repo_root

        # The model travels on the command line: `polytoken` has no POLYTOKEN_MODEL
        # variable, and `exec --model` is the only way to pin a worker's model.
        cmd = self._expand_cmd(
            self.worker_cmd_template,
            {
                "name": name,
                "role": role,
                "brief_seq": str(brief_seq),
                "model": applied_model,
                "workspace": str(work_dir),
                "workspace_mode": workspace_mode,
                "swarm_dir": str(self.swarm_dir),
                "prompt": initial_input,
            },
        )

        log_path = self.logs_dir / f"{name}.log"
        log_fh = open(log_path, "a", encoding="utf-8")
        popen_kwargs: Dict[str, Any] = {}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(work_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )
            with self._lock:
                self._processes[name] = proc
                self._log_handles[name] = log_fh
                self._write_pid(name, proc.pid, workspace_mode)
            if self.spawn_grace_seconds > 0:
                deadline = time.monotonic() + self.spawn_grace_seconds
                while time.monotonic() < deadline and proc.poll() is None:
                    time.sleep(min(0.05, deadline - time.monotonic()))
            if proc.poll() is not None:
                with self._lock:
                    self._processes.pop(name, None)
                    self._log_handles.pop(name, None)
                    self._pid_file(name).unlink(missing_ok=True)
                try:
                    log_fh.flush()
                    with open(log_path, "rb") as log_tail:
                        log_tail.seek(0, os.SEEK_END)
                        size = log_tail.tell()
                        log_tail.seek(max(0, size - 800))
                        output = log_tail.read().decode("utf-8", errors="replace")
                except OSError:
                    output = ""
                hint = ""
                if "config load failed" in output or "is not set" in output:
                    hint = (
                        "The worker's `polytoken` could not load its config: the env vars "
                        "its config references must be present in this daemon's environment."
                    )
                return {
                    "spawned": False,
                    "mode": "exited",
                    "name": name,
                    "workspace": str(work_dir),
                    "exit_code": proc.returncode,
                    "log": str(log_path),
                    "error": f"worker process exited immediately with code {proc.returncode}",
                    "output": output,
                    **({"hint": hint} if hint else {}),
                }
            return {
                "spawned": True,
                "mode": "subprocess",
                "pid": proc.pid,
                "name": name,
                "workspace": str(work_dir),
                "log": str(log_path),
            }
        except Exception as e:
            return {"spawned": False, "error": str(e), "name": name}
        finally:
            log_fh.close()
            with self._lock:
                if self._log_handles.get(name) is log_fh:
                    self._log_handles.pop(name, None)

    def kill_worker(self, name: str, workspace_mode: str = "inherit") -> bool:
        with self._spawn_lock, self._spawn_reservation(name), self._lock:
            pid_entry = self._read_pid(name)
            if pid_entry is not None and len(pid_entry) > 2 and pid_entry[2] in ("inherit", "share", "branch"):
                workspace_mode = pid_entry[2]
            proc = self._processes.get(name)
            confirmed = proc is not None and proc.poll() is not None
            try:
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2.0)
                    confirmed = proc.poll() is not None
                elif pid_entry is not None:
                    pid = pid_entry[0]
                    alive = _is_pid_alive(pid)
                    current_start = _process_start_marker(pid)
                    # Signal only a positively verified identity. A recorded
                    # marker that cannot be re-verified, or a platform that
                    # cannot produce one, must fail closed: the PID may belong
                    # to an unrelated process that reused a dead worker's PID.
                    valid_identity = pid_entry[1] is not None and current_start == pid_entry[1]
                    if not alive:
                        confirmed = True
                    elif valid_identity and not _is_zombie(pid):
                        try:
                            os.kill(pid, signal.SIGTERM)
                        except OSError:
                            pass
                        deadline = time.monotonic() + 3.0
                        while time.monotonic() < deadline and _is_pid_alive(pid):
                            if _is_zombie(pid):
                                break
                            time.sleep(0.05)
                        confirmed = not _is_pid_alive(pid) or _is_zombie(pid)
            except (OSError, subprocess.SubprocessError):
                confirmed = False
            if confirmed:
                self._processes.pop(name, None)
                self._log_handles.pop(name, None)
                self._pid_file(name).unlink(missing_ok=True)
                self.workspace_manager.cleanup_workspace(name, mode=workspace_mode)
            return confirmed

    def kill_all(self):
        with self._lock:
            names = list(self._processes.keys())
            for pf in self.pids_dir.glob("*.pid"):
                if pf.stem not in names:
                    names.append(pf.stem)
        for name in names:
            self.kill_worker(name, workspace_mode=self._workspace_modes.get(name, "inherit"))

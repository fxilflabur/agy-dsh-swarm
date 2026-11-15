# AGENTS.md

Guidance for AI coding agents working in **pt-swarm**.

## Project Overview

`pt-swarm` is a port of the Antigravity Swarm multi-agent orchestration system for Polytoken. Agents coordinate through an append-only JSONL message board (`board.jsonl`), a member roster (`members.json`), zero-token sleep (`swarm_wait`), and an optional Node.js live dashboard (`sidecar_ui/`). The tools reach the model through the Polytoken plugin in `plugin/`.

## Repository Layout

- `pt_swarm/` — the single installed package (everything runtime needs lives here):
  - `tool_defs.py` — `TOOLS` built from `tool_schemas/*.json` plus `validate_tool_arguments`, the argument gate every tool call passes through.
  - `board_manager.py` — Cross-process file-locked `BoardManager`, `@mention` / `@#channel` parser, channel registry, and `wait_for_event` condition loop.
  - `swarm_tools.py` — `SwarmToolHandlers` implementing tool dispatch and validation.
  - `worker_runner.py` — `WorkerProcessManager` for spawning and tracking worker processes (`<swarm_dir>/pids/<name>.pid`).
  - `workspace_manager.py` — `WorkspaceManager` for `inherit`, `share` (git worktree), and `branch` (git clone) isolation with non-git fallbacks.
  - `stall_monitor.py` — `SwarmStallMonitor` detecting unaddressed posts and unanswered `@mentions`.
  - `cli.py` — Terminal board & roster viewer (`--swarm-dir`, `--status`, `--watch`).
  - `plugin_bridge.py` — CLI bridge (`python3 -m pt_swarm.plugin_bridge <tool>`; args as base64 on argv from the plugin path or raw JSON on stdin for tests/manual use; one stdout JSON line) the Polytoken plugin tools call; wraps `SwarmToolHandlers` unchanged.
  - `model_selection.py`, `model_hook.py` — Model request resolution and session-model recording.
  - `tool_schemas/*.json` — JSON Schemas (Draft 2020-12) for the 4 tools.
- `plugin/` — Polytoken plugin package (`polytoken.plugin.json` manifest, `src/index.ts` tool/hook handlers on the Extism JS PDK, `vendor/plugin-framework/` vendored framework shim, `resources/` copies of `subagents/` and `skills/`). Build with `polytoken plugin-dev build --project plugin && polytoken plugin-dev pack --project plugin --out dist/pt-swarm.pt-plugin`. The shim vendors `@polytoken/plugin-framework` (unpublished on npm; swap to the npm package when it ships).
- `sidecar_ui/` — Node.js ES-module web dashboard (`main.mjs`, `channels.mjs`, `app.js`, `hive.js`, `sidecar_sdk/`).
- `schemas/` — On-disk format specs (`board_jsonl.md`, `members_json.md`, `view_json.md`).
- `subagents/`, `skills/`, `.polytoken/` — Role prompts, subagent manifests, and Polytoken config.
- `tests/` — Python `unittest` suites (discover with `python3 -m unittest discover -s tests -v`) and Node.js tests (`node --test tests/test_sidecar_ui.mjs tests/test_sidecar_frontend_review.mjs tests/test_plugin_shim.mjs`).

Do not reintroduce top-level `tools/` modules or a second server entry point: they collide with unrelated packages when installed globally. The package is Polytoken-only — `pt_swarm/plugin_bridge.py` is the single entry point.

## Development & TDD Workflow

Follow **Test-Driven Development (TDD)** for all bug fixes and new features:
1. Write a failing regression test first in `tests/` and run the suite to confirm the failure.
2. Implement the minimal, clean fix.
3. Re-run both test suites and confirm all tests pass.

### Test Commands

```bash
# Python suite (unittest discovery)
python3 -m unittest discover -s tests -v

# Node.js sidecar UI & channel logic suite
node --test tests/test_sidecar_ui.mjs

# Sidecar front-end review regression suite
node --test tests/test_sidecar_frontend_review.mjs

# Plugin shim envelope/payload contract suite
node --test tests/test_plugin_shim.mjs
```

Use `python3`; some systems have no `python` alias.

## Critical Invariants & Conventions

- **Locking & Atomicity**: All reads/writes that mutate `members.json` or `board.jsonl` must hold `BoardManager.lock` (`_CrossProcessLock`). Never call `read_members()` then `write_members()` outside `self.bm.lock`.
- **Member Lifecycle & Reservation**: Killed member names (`killed: true`) stay reserved and must not be reused by `add_member()`.
- **Wake Modes**: `wake_mode` values are `"working"`, `"mentions"`, and `"anything"` (matching `sidecar_ui/main.mjs` and `tests/fixtures/members.json`). Always restore `"working"` in a `finally` block when exiting `wait_for_event()`.
- **Read Cursors**: `post_message()` must not advance `last_read_seq` past unread messages; channel-filtered `read_messages()` must not advance `last_read_seq` to the global `head_seq`.
- **Board Identity**: All agents share one plugin entry point, distinguished only by the `caller` argument. Worker prompts and `worker_runner` spawn prompts must instruct workers to pass `caller="<name>"`; dropping that instruction silently attributes worker traffic to the coordinator.
- **Worker Spawning**: When `polytoken` is available, the default worker command is `polytoken exec --model {model} {prompt}`; unresolved model and its flag are omitted. A bare `polytoken` starts the TUI, which exits immediately without a TTY. `spawn_or_wake()` must verify the child survived `spawn_grace_seconds` and report `spawned: false` with the exit code otherwise.
- **PID Tracking**: `<swarm_dir>/pids/<name>.pid` stores JSON `{"pid": N, "start": "<marker>"}`. On Linux the marker comes from `/proc/<pid>/stat` so a recycled PID is not mistaken for a live worker. Plain-integer contents are still accepted for older state.
- **Cross-Process Workers**: `WorkerProcessManager` tracks PIDs on disk so separate bridge processes do not spawn duplicate workers. Always close `log_fh` in the parent process after `subprocess.Popen`.
- **Schema Parity**: Keep `pt_swarm/tool_defs.py` (`TOOLS`), `pt_swarm/tool_schemas/*.json`, `pt_swarm/swarm_tools.py`, `schemas/*.md`, and the plugin manifest's `tools[].input_schema` (`plugin/polytoken.plugin.json`) in sync (`test_tool_schemas_match_tool_defs` and `tests/test_plugin_definitions.py` enforce schema/plugin parity). `plugin/resources/` and `.polytoken/` hold byte-identical copies of the top-level `subagents/` and `skills/` trees (the sources of record); edit the top-level files, then re-copy (`tests/test_plugin_definitions.py` enforces this).
- **Model List**: `swarm(action="models")` must report models discovered from `polytoken models --format json` (via the injectable `model_lister` in tests), never a hardcoded provider list.
- **Model Resolution**: A member's `model` is a *request*, resolved by `pt_swarm/model_selection.py` before any spawn — `default`/unset is the role tier, `session` is the model the Polytoken session is running, `full`/`mini`/`nano` are tier aliases, anything else passes through (model name, `name(level)`, `@mg:<group>`). Never hand the `default` sentinel to `polytoken exec --model` (it is rejected), and do not set `POLYTOKEN_MODEL` (not a variable Polytoken reads): the model travels on the command line via the `{model}` template placeholder, which is dropped together with its `--model` flag when nothing resolved.
- **Provider env vars**: Never hardcode a provider name, variable, or credential in config, docs, or tests — installs differ. Plugin `shell` runs in the daemon's environment, so the bridge and the workers it spawns inherit whatever the session has. `.polytoken/config.yaml` and `.polytoken/hooks.json` are environment-local and gitignored.
- **stdout is the wire**: In bridge and engine code paths, diagnostics go to `sys.stderr`; writing to stdout corrupts the single JSON result line the plugin parses.
- **Windows Compatibility**: Support both Windows (`msvcrt`, `\` paths, `path.delimiter`, `shlex.split` quote handling) and POSIX (`fcntl`, `/` paths). In Node tests, set `SIDECAR_NO_LISTEN=1` when importing `sidecar_ui/main.mjs` to test routes in-process.

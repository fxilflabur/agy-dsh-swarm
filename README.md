# pt-swarm: Multi-Agent Parallel Collaboration System

This package is a complete port of the **Antigravity Swarm** architecture, packaged and adapted for the **Polytoken** harness (and general multi-agent runtimes).

> **Unaffiliated project.** This is an independent, unofficial port. It is not affiliated with, endorsed by, sponsored by, or supported by Polytoken, Google Antigravity, or their maintainers. Product names are used only to describe interoperability and provenance.

> **Third-party assets.** Files adapted from Antigravity — `sidecar_ui/`, `skills/`, `plugin.json`, and `assets/logo.svg` — are included for interoperability and may be subject to separate upstream terms. The MIT license in this repository covers the code authored for this port, not those upstream assets. See [NOTICE](./NOTICE) for the file-by-file breakdown.

It enables multiple autonomous AI agents to work in parallel on separated tasks, synchronized via an append-only shared message board with @mentions, channels, zero-token sleep parking, and stall monitoring.

---

## Package Contents

```
pt-swarm/
├── README.md                      # Architecture guide & integration instructions
├── AGENTS.md                      # AI agent guidance, invariants, and TDD commands
├── docs/                          # Provenance, specs, and review history
│   ├── PORTING_MANIFEST.md        # Detailed provenance (rebuilt vs adapted breakdown)
│   ├── SPEC_NATIVE_SUBAGENTS.md   # Native-subagent design spec
│   ├── REVIEW_FINDINGS.md         # Code review findings ledger
│   ├── REVIEW_REMEDIATION.md      # Findings disposition ledger
│   └── POLYTOKEN_SIGKILL_BUG_REPORT.md  # polytoken 0.9.8 macOS plugin-runtime crash report
├── .gitignore
├── LICENSE                        # MIT
├── NOTICE                         # Third-party provenance and terms
├── MANIFEST.in                    # Source distribution contents
├── package.json                   # npm manifest (dashboard binary)
├── pyproject.toml                 # Python package & CLI entrypoints
├── plugin.json                    # Antigravity upstream plugin descriptor (legacy/attribution only — the live Polytoken manifest is plugin/polytoken.plugin.json)
├── assets/
│   └── logo.svg
├── pt_swarm/               # The single installed package
│   ├── __init__.py
│   ├── mcp_server.py              # JSON-RPC 2.0 stdio MCP server
│   ├── board_manager.py           # File-locked board, @mention parser, wait loop
│   ├── swarm_tools.py             # Tool dispatch and validation
│   ├── worker_runner.py           # Cross-process worker supervisor
│   ├── workspace_manager.py       # Git worktree / clone isolation
│   ├── stall_monitor.py           # Deadlock and unaddressed-post detection
│   ├── harness_adapter.py         # Glue between a harness agent loop and the board
│   ├── cli.py                     # Terminal board & roster viewer
│   ├── env_vars.py                # Config-derived environment variable helper
│   ├── model_selection.py         # Model request resolution
│   ├── model_hook.py              # Session model hook
│   ├── plugin_bridge.py           # CLI bridge used by the Polytoken plugin tools
│   ├── agent_definitions/         # Role prompts (coordinator, worker, monitor, narrator)
│   └── tool_schemas/              # JSON Schemas for function calling
├── plugin/                        # Polytoken plugin package (tools, hooks, resources)
│   ├── polytoken.plugin.json      # Plugin manifest (capabilities, tools, config schema)
│   ├── src/index.ts               # Tool + hook handlers (Extism JS PDK)
│   ├── vendor/plugin-framework/   # Vendored framework shim (unpublished npm package)
│   └── resources/                 # Copies of subagents/ and skills/ shipped as plugin resources
├── skills/                        # Skill runbooks (source of record)
│   ├── native_swarm/SKILL.md
│   ├── swarm_monitor/SKILL.md
│   └── swarm_narrator/SKILL.md
├── subagents/                     # Polytoken subagent manifests
├── .polytoken/                    # Project-local Polytoken config (auto-discovered)
│   ├── config.yaml
│   ├── subagents/*.md
│   └── skills/*/SKILL.md
├── schemas/                       # On-disk format specs (documentation)
│   ├── board_jsonl.md
│   ├── members_json.md
│   └── view_json.md
├── sidecar_ui/                    # Real-time Web dashboard (Node.js + HTML)
│   ├── main.mjs, channels.mjs, app.js, hive.js, index.html
│   └── sidecar_sdk/index.mjs      # Standalone shim for the host sidecar SDK
├── tests/                         # Python unittest & Node.js test suites
    ├── test_board.py
    ├── test_adapter.py
    ├── test_cli_and_schemas.py
    ├── test_plugin_bridge.py
    ├── test_plugin_definitions.py
    ├── test_tool_protocol.py
    ├── test_env_vars.py
    ├── test_model_selection.py
    ├── test_worker_review.py
    ├── test_plugin_shim.mjs
    └── test_sidecar_ui.mjs
```

Everything the runtime needs is inside `pt_swarm/`, so an installed copy is self-contained. `plugin/resources/` holds byte-identical copies of the top-level `subagents/` and `skills/` trees (the sources of record) so the plugin package ships them; a test fails if the copies drift. `.polytoken/` holds the project-local copies Polytoken auto-discovers from this repo root; they carry the same content and are covered by the same parity tests.

---

## Porting Provenance (Rebuilt vs. Adapted)

See [**PORTING_MANIFEST.md**](./docs/PORTING_MANIFEST.md) for full technical rationale and architecture mapping.

* **Adapted Verbatim from Antigravity**:
  * Skill runbooks: `skills/native_swarm/SKILL.md`, `skills/swarm_monitor/SKILL.md`, `skills/swarm_narrator/SKILL.md`
  * Live UI dashboard: `sidecar_ui/*`
  * Metadata and icons: `plugin.json`, `assets/logo.svg`
* **Rebuilt / Reverse-Engineered for Polytoken**:
  * **Tool Schemas** (`pt_swarm/tool_schemas/*.json`): formalized from internal RPC definitions.
  * **Board & Tool Engine** (`pt_swarm/board_manager.py`, `swarm_tools.py`): replaces Antigravity's compiled Go backend.
  * **Agent Prompts** (`pt_swarm/agent_definitions/*.md`): standalone role prompts.
  * **Harness Glue** (`pt_swarm/harness_adapter.py`, `worker_runner.py`, `workspace_manager.py`, `stall_monitor.py`).

---

## How It Works in Polytoken

### 1. The Coordinator Loop
1. The user talks to the **Coordinator**.
2. For a multi-faceted task, the Coordinator splits the work into independent chunks.
3. The Coordinator calls `swarm(action="add", name="<worker>", brief="...")`.
4. The brief is posted to the board as `@<worker> <brief>`. With no process spawner configured, `swarm` returns a `swarm-worker` delegation and the coordinator starts it as a native subagent; configured external spawners continue to launch workers themselves.

### 2. The Worker Loop
1. Workers run in separate sessions with their own tools. Native workers are started by the coordinator; external workers can be spawned by `worker_runner.py` when configured.
2. When finished or handing off, the worker posts to the board with `@<next_peer>`.
3. The worker calls `swarm_wait(since=LAST_SEEN)` to sleep with zero token consumption until pinged.

### 3. The Monitor (`swarm-monitor`)
On a timer, it detects unaddressed posts and unanswered `@mentions`, then tags the responsible agent (e.g. `@coordinator [stall] #14 unaddressed`).

### 4. Real-time UI (`sidecar_ui`)
The dashboard visualizes the live board feed, the member roster and states, the @mention graph, and narrator overview cards from `view.json`.

### Board identity (important)
All agents in a workspace share one swarm entry point, so every tool call accepts a `caller` roster name. On the plugin path there is no persistent server process — each tool call carries its `caller` explicitly and the bridge defaults to `POLYTOKEN_AGENT_NAME` or `coordinator`. On the MCP path the caller defaults to the server's own `POLYTOKEN_AGENT_NAME`. The worker prompt and the spawn prompt both instruct workers to pass `caller="<name>"`; without it, a worker's posts and read cursors are attributed to the coordinator.

---

## Model selection

A member's `model` is a **request**, not a literal selector. `swarm(action="add", model=...)`
records it on the roster, and `WorkerProcessManager` resolves it once per spawn into a value
`polytoken exec --model` accepts:

| Request | Runs on |
|---|---|
| unset, `default`, `auto` | the member's role tier: `@mg:polytoken:default_model_full` for workers and verifiers, `@mg:polytoken:default_model_mini` for the monitor and narrator |
| `full`, `mini`, `nano` | that reserved Polytoken tier group |
| `session` | the model this Polytoken session is running, as recorded by the hook below; the role tier when nothing is recorded |
| anything else | passed through unchanged: a model name, a `name(level)` reasoning variant, or a `@mg:<group>` group reference |

The roster keeps both halves: `model`/`desired_model` is the request and `applied_model`
is the selector the process launches with. `polytoken exec` rejects the `default` sentinel
("model 'default' is not configured"), so a member with no resolved model starts without
`--model` at all. `swarm(action="models")` lists the models this install can run and
repeats these rules under `selection`.

MCP stdio children start with a cleared environment, so the MCP swarm server cannot see which
model the session is running. The plugin path records it instead: the plugin's
`session_start` and `pre_user_prompt` hooks (exports `polytoken_hook_session_start` /
`polytoken_hook_pre_user_prompt`) run `python3 -m pt_swarm.model_hook`, which writes
`POLYTOKEN_MODEL_NAME` into `<swarm_dir>/session_model.json`.

> **Note (polytoken 0.9.8):** whether the plugin hook's shell environment carries
> `POLYTOKEN_MODEL_NAME` could not be verified live — the plugin runtime crashes the
> polytoken daemon on macOS (see `docs/POLYTOKEN_SIGKILL_BUG_REPORT.md`). If the variable is
> absent, the hook is a harmless no-op and `session` falls back to the role tier.

On the MCP path (non-Polytoken harnesses aside, Polytoken sessions served over MCP), the
hook must be wired manually: `hooks.json` is environment-local (gitignored), so add the
block to `.polytoken/hooks.json` in the project or to `~/.config/polytoken/hooks.json`
for a global install:

```json
[
  {
    "name": "swarm-session-model",
    "event": "session_start",
    "handler": { "bash": "python3 -m pt_swarm.model_hook; echo '{\"outcome\":\"allow\"}'" }
  },
  {
    "name": "swarm-session-model-switch",
    "event": "pre_user_prompt",
    "handler": { "bash": "python3 -m pt_swarm.model_hook; echo '{\"outcome\":\"accept\"}'" }
  }
]
```

Without the hook everything still works — `session` just falls back to the role tier.

---

## Quickstart Integration Example (Python)

```python
from pt_swarm.harness_adapter import PolytokenSwarmAdapter

# 1. Initialize the adapter with your workspace path
adapter = PolytokenSwarmAdapter(workspace_path="./my_project", swarm_id="swarm_01")

# 2. Provide the coordinator agent with swarm tools
coordinator_tools = adapter.get_agent_tools("coordinator")
coordinator_prompt = adapter.load_system_prompt("coordinator")

# 3. Mount coordinator_tools into your agent loop.
# When the coordinator calls swarm(action="add", name="parser", brief="..."),
# adapter.on_worker_spawn_requested() provisions the workspace and configuration.
```

---

## Installation & Setup (Polytoken plugin path)

The Polytoken integration ships as a single installable plugin package, `plugin/`, which
provides the four swarm tools as plugin tools (`plugin__pt-swarm__swarm`, `…__post_message`,
`…__read_board`, `…__swarm_wait`), records the session model via plugin hooks, and ships the
subagent manifests and skills as plugin resources. No `mcp_servers:` block and no manual
copying are needed.

### Plugin architecture

```
model ──▶ plugin tool (WASM, plugin/src/index.ts)
             │  serializes input JSON, base64-encodes it on the bridge command line
             ▼
         host shell capability (polytoken_plugin_shell_exec)
             │  python3 -m pt_swarm.plugin_bridge <tool> --args-base64 <b64>
             ▼
         pt_swarm.plugin_bridge ──▶ SwarmToolHandlers ──▶ BoardManager
             │  one JSON line on stdout
             ▼
         plugin tool parses and returns ok/err envelope to the model
```

All board logic (file locking, cursors, wake modes, worker supervision) stays in the
tested Python engine; the WASM layer is a thin bridge. The bridge also accepts raw JSON
arguments on stdin (used by tests and manual invocation). Because plugin `shell` runs in
the daemon's environment, the cleared-environment/`pass_env` plumbing the MCP path needs
does not apply here.

### 1. Build toolchain (one-time)

```bash
polytoken plugin-dev doctor        # lists missing tools
npm install -g esbuild@0.25.11     # JS PDK bundler
brew install binaryen              # wasm-opt / wasm-merge
# extism-js: pinned download from https://github.com/extism/js-pdk/releases (v1.7.0)
polytoken plugin-dev doctor        # must exit 0 (version warnings are fine)
```

### 2. Build, pack, verify, install

```bash
cd plugin
polytoken plugin-dev build --project .
polytoken plugin-dev pack --project . --out dist/pt-swarm.pt-plugin
polytoken plugin-dev verify dist/pt-swarm.pt-plugin
polytoken plugin-dev install dist/pt-swarm.pt-plugin
```

The package is unsigned (built locally), so `plugin_trust.allow_unsigned_local = true` in
`~/.config/polytoken/config.toml` is required, and the plugin's capabilities (`shell`,
`emit_message`) are approved interactively on first load. `polytoken plugin list` shows
the installed package and its resource counts; `/reload` picks up a rebuilt package.

### 3. Per-project setup

The plugin resolves the swarm directory the same way the MCP path does:
`plugins.pt-swarm.swarm_dir` in the plugin config (optional) → `POLYTOKEN_SWARM_DIR` →
`<project>/.swarm/default`. A session creates the directory lazily on first use, so no
config file is required. Set `plugins.pt-swarm.python` if the bridge must run under a
specific interpreter (default `python3`).

`pt_swarm` must be importable by that interpreter — `pip install --user .` (see the MCP
path below) or `pip install -e .` from a checkout.

### 4. Subagents & skills

The plugin ships `subagents/` and `skills/` as plugin resources (referenced via
`plugin+pt-swarm://<path>`). Whether Polytoken auto-loads plugin resources as session
subagents/skills is not yet verified live (blocked by the polytoken 0.9.8 plugin-runtime
crash, see `docs/POLYTOKEN_SIGKILL_BUG_REPORT.md`), so this repository also keeps the
project-local `.polytoken/subagents/` and `.polytoken/skills/` copies, which Polytoken
auto-discovers from the repo root and which carry `plugin__pt-swarm__*` tool references.
A parity test keeps both copies byte-identical to the top-level sources.

### 5. Uninstall

```bash
polytoken plugin-dev remove pt-swarm        # or delete the .pt-plugin from the project's plugins dir, then /reload
pip uninstall pt-swarm                       # if the Python engine was installed for the bridge
```

---

## Installation & Setup (MCP path — for non-Polytoken harnesses)

The MCP stdio server remains for harnesses that speak MCP but have no plugin system.

1. **In this repository (Polytoken, MCP fallback)**: copy the example config first — `cp .polytoken/config.example.yaml .polytoken/config.yaml`. That file is environment-local and gitignored, because its env values differ per install. Polytoken then auto-discovers `.polytoken/config.yaml`, `.polytoken/subagents/`, and `.polytoken/skills/` out of the box, and the server runs as `python3 -m pt_swarm.mcp_server`.
2. **In another project**: Install the package (`pip install /path/to/pt-swarm`) and copy this repository's `.polytoken/` into that project's root, renaming `config.example.yaml` to `config.yaml` and updating `command`/`args` to `pt-swarm-mcp` (or keep `python3 -m pt_swarm.mcp_server` with the package installed).

### Global Installation (Available in Any Project)

1. **Install the Python package & CLI entrypoints**:
   ```bash
   pip install --user .
   # Homebrew and most distro Pythons are PEP 668 "externally managed" and
   # reject a bare `pip install .`:
   #   pip install --user --break-system-packages .
   # `--user` keeps the install in ~/.local and leaves the interpreter's own
   # site-packages untouched.
   ```
   This registers `pt-swarm-mcp` (`pt_swarm.mcp_server:main`), `pt-swarm-cli` (`pt_swarm.cli:main`), and `pt-swarm-plugin-bridge` (`pt_swarm.plugin_bridge:main`) on your `PATH`, and installs the role prompts and tool schemas inside the package.

2. **Add the MCP server to your global Polytoken config** (`~/.config/polytoken/config.yaml`):
   ```yaml
   mcp_servers:
     swarm:
       transport: stdio
       command: pt-swarm-mcp
       env:
         POLYTOKEN_SWARM_DIR: "./.swarm/default"
         POLYTOKEN_AGENT_NAME: "coordinator"
       # The env vars your polytoken config references (provider keys and the
       # like) -- stdio children start with a cleared environment, and a declared
       # pass_env REPLACES the default HOME/PATH/LANG/TMPDIR set. See step 3 for
       # the block to paste here.
       # pass_env:
       #   - HOME
       #   - PATH
       #   - LANG
       #   - TMPDIR
       #   - YOUR_PROVIDER_API_KEY
   ```
   Polytoken launches stdio MCP servers with the **project directory as the working directory**, so `./.swarm/default` isolates each workspace's board to that project.

   Because this entry sits in the *global* config, every project now gets a swarm: a session creates `.swarm/default/` lazily on first use. To enable it in selected projects only, put the same block in that project's `.polytoken/config.yaml` instead.

3. **Environment variables must be declared**: MCP stdio children start with a *cleared* environment. Only `HOME`, `PATH`, `LANG`, and `TMPDIR` are passed by default; anything else (for example `POLYTOKEN_WORKER_CMD` or `POLYTOKEN_BIN`) must appear under `env:` or `pass_env:` for that server. Variables exported in your shell are not visible to the server.

   This includes credentials `polytoken` itself reads: its config references them by name (`api_key: $SOME_API_KEY`), so a child without them cannot load that config at all — and since workers inherit the child's environment, every `polytoken exec` spawn then dies at startup with `config load failed`. Which names are needed differs per install, so nothing here lists a provider; ask for them instead:
   ```bash
   python3 -m pt_swarm.env_vars          # paste-ready pass_env block for your machine
   python3 -m pt_swarm.env_vars --names  # just the names
   ```
   It reads the config files Polytoken would read (`$POLYTOKEN_CONFIG`, then `$XDG_CONFIG_HOME/polytoken/config.yaml`, then `./.polytoken/config.yaml`) and prints every `$VAR`/`${VAR}` they reference. **A declared `pass_env:` replaces the default set rather than extending it**, so the block starts with `HOME`, `PATH`, `LANG`, and `TMPDIR` — dropping `PATH` leaves the child unable to find `polytoken` at all, which shows up as an empty model list and `spawned: false` with `mode: unconfigured`. A spawn that fails this way reports the exit code, the log tail, and a hint naming the variables it derived.

4. **Install the subagents & skills globally** (manual copy — the MCP path has no installer):

   Polytoken discovers global definitions in `$XDG_CONFIG_HOME/polytoken/subagents/` and `$XDG_CONFIG_HOME/polytoken/skills/` (usually `~/.config/polytoken/...`). If the harness is Polytoken, prefer the plugin path at the top — it ships these as plugin resources with no copying. The manifests' `polytoken.tools` lists reference the plugin tool names (`plugin__pt-swarm__*`), which resolve when the plugin is installed; the MCP tool names live in `pt_swarm/mcp_server.py` and `pt_swarm/tool_schemas/` and are unaffected:
   ```bash
   mkdir -p ~/.config/polytoken/subagents ~/.config/polytoken/skills
   cp subagents/*.md ~/.config/polytoken/subagents/
   cp -r skills/* ~/.config/polytoken/skills/
   ```

5. **Install the Web UI globally** (optional):
   ```bash
   npm pack
   npm install -g --prefix ~/.local ./pt-swarm-1.0.0.tgz
   rm -f pt-swarm-1.0.0.tgz
   # run it with:
   POLYTOKEN_SWARM_DIR=./.swarm/default pt-swarm-ui
   ```
   The dashboard binds `127.0.0.1:5388` by default; override with `HOST` and `PORT`.

   Two packaging details matter: installing from the folder (`npm install -g .`) creates a *symlink* back to this checkout, so the global command breaks if the checkout moves — install the packed tarball for a self-contained copy. And when npm's default prefix is not writable (common with Homebrew or distro Node), pass `--prefix ~/.local`; its `bin/` directory must be on `PATH`.

6. **Worker process spawning**:
   `WorkerProcessManager` launches workers with `polytoken exec "<prompt>"`, which needs `polytoken` on `PATH` (passed through by default). To override the default command (which includes `exec --model {model}`), set `POLYTOKEN_WORKER_CMD` in the MCP server's `env:`, for example:
   ```yaml
   env:
     POLYTOKEN_WORKER_CMD: "polytoken exec {prompt}"
   ```
   Supported placeholders: `{prompt}`, `{name}`, `{model}`, `{workspace}`, `{swarm_dir}`.
   `{model}` is the member's resolved selector (see *Model selection*). When a template puts
   `{model}` after a `--model`/`-m` flag and nothing resolved, both tokens are dropped, so
   `polytoken exec --model {model} {prompt}` degrades to `polytoken exec <prompt>` instead of
   failing on an invalid model name.
   A worker that exits during startup is reported as a failed spawn (`spawned: false` with its exit code and log tail) rather than a running agent.

7. **Uninstall**:
   ```bash
   # plugin path: remove the installed package, then /reload
   rm -f ~/.config/polytoken/plugins/pt-swarm.pt-plugin   # or the project's plugins dir
   # MCP path:
   pip uninstall pt-swarm
   npm uninstall -g --prefix ~/.local pt-swarm
   rm -rf ~/.config/polytoken/skills/{native_swarm,swarm_monitor,swarm_narrator}
   rm -f ~/.config/polytoken/subagents/swarm-{coordinator,monitor,narrator,worker}.md
   # finally, remove the `mcp_servers.swarm` block from the global config
   ```

---

## Running the MCP Server, UI & Tests

```bash
# Start the MCP stdio server (configured automatically by .polytoken/config.yaml)
POLYTOKEN_SWARM_DIR=./.swarm/default POLYTOKEN_AGENT_NAME=coordinator \
  python3 -m pt_swarm.mcp_server

# Watch the board in a terminal
python3 -m pt_swarm.cli --swarm-dir ./.swarm/default --watch

# Launch the live web dashboard (http://127.0.0.1:5388/)
POLYTOKEN_SWARM_DIR=./.swarm/default node sidecar_ui/main.mjs

# Run all tests (Python unittest discovery and Node.js test runner).
# The Python packaging regression builds an sdist; install its build requirement first:
python3 -m pip install 'setuptools>=77.0'
python3 -m unittest discover -s tests -v
node --test tests/test_sidecar_ui.mjs tests/test_sidecar_frontend_review.mjs tests/test_plugin_shim.mjs
```

Notes:
- Use `python3`; many systems do not provide a `python` alias.
- The dashboard accepts `POLYTOKEN_SWARM_DIR` (direct board directory), `SWARM_CONVERSATION_ID`, `HOST`, and `PORT`. Without `POLYTOKEN_SWARM_DIR` it falls back to `./.swarm/default`.
- `.polytoken/hooks.json` and `.polytoken/context.py`, if present in a checkout, are environment-local session hooks; they are git-ignored and are not part of the distributable package.

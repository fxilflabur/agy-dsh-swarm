// pt-swarm plugin tools. Each tool serializes its input JSON, shells out to the
// Python bridge (`python3 -m pt_swarm.plugin_bridge <tool> --args-base64 <b64>`),
// and returns the bridge's JSON wrapped in the framework's ok/err envelope.
//
// The board engine (file locking, worker supervision, PID tracking) cannot run
// in WASM; the bridge wraps the existing SwarmToolHandlers unchanged, so all
// board invariants keep their tested implementation. Tool arguments travel
// standard-base64-encoded on the bridge's command line (single-quoted, so the
// +/ and = characters are shell-inert); the bridge also accepts raw JSON on
// stdin for tests and manual invocation.
"use strict";

const fw = require("@polytoken/plugin-framework");

const DEFAULT_PYTHON = "python3";

function readConfigValue(key) {
  // The manifest config_schema and README document plugins.pt-swarm.<key>; try
  // that documented namespace first so a bare pt-swarm.<key> fallback cannot
  // silently shadow it on hosts that expose both.
  try {
    const v = Config.get(`plugins.pt-swarm.${key}`);
    if (v !== null && v !== undefined) return String(v);
  } catch (e) {
    // Config may be unavailable in some host versions; fall back to defaults.
  }
  try {
    const v = Config.get(`pt-swarm.${key}`);
    if (v !== null && v !== undefined) return String(v);
  } catch (e) {
    // ignore
  }
  return null;
}

function shellQuote(value) {
  return "'" + String(value).replace(/'/g, "'\\''") + "'";
}

function bridgeCommand(toolName) {
  const python = shellQuote(readConfigValue("python") || DEFAULT_PYTHON);
  return `${python} -m pt_swarm.plugin_bridge ${toolName}`;
}

function buildBridgeEnv() {
  const swarmDir = readConfigValue("swarm_dir");
  return swarmDir ? `POLYTOKEN_SWARM_DIR=${shellQuote(swarmDir)} ` : "";
}

/**
 * Run the bridge and return the parsed result envelope.
 * @param {string} toolName
 * @returns {{ok: boolean, data?: unknown, error?: unknown}}
 */
function runBridge(toolName) {
  let inputText = "{}";
  try {
    inputText = JSON.stringify(fw.inputJson() ?? {});
  } catch (e) {
    return fw.err("failed to read tool input: " + String(e));
  }

  const argsB64 = shellQuote(fw.base64EncodeUtf8(inputText));
  const command = `${buildBridgeEnv()}${bridgeCommand(toolName)} --args-base64 ${argsB64}`;
  // swarm_wait long-polls up to its own timeout_seconds; give the shell a
  // margin on top of the requested wait so the wake message is delivered
  // rather than the shell being killed at the host timeout.
  const timeoutSeconds = toolName === "swarm_wait" ? 900 : 600;
  const result = fw.shellExec(command, timeoutSeconds);

  // Parse the bridge's stdout envelope regardless of exit code: the bridge
  // exits 1 for handler errors while still writing a valid error envelope.
  let bridgeEnvelope = null;
  if (result.stdout && result.stdout.trim()) {
    try {
      bridgeEnvelope = JSON.parse(result.stdout.trim());
    } catch (e) {
      bridgeEnvelope = null;
    }
  }

  if (
    !bridgeEnvelope ||
    typeof bridgeEnvelope !== "object" ||
    typeof bridgeEnvelope.ok !== "boolean"
  ) {
    const detail =
      result.error ||
      (result.stderr ? result.stderr.slice(0, 400) : `exit ${result.exit_code}`);
    return fw.err(`bridge produced no result envelope: ${detail}`);
  }
  if (bridgeEnvelope.ok === false) {
    // The framework's err() carries the error payload only; structured detail
    // beyond `error` is not representable in the ok/err envelope shape.
    return fw.err(bridgeEnvelope.error ?? "bridge reported an error");
  }
  return fw.ok(bridgeEnvelope.result);
}

export function swarm() {
  fw.outputJson(runBridge("swarm"));
  return 0;
}

export function post_message() {
  fw.outputJson(runBridge("post_message"));
  return 0;
}

export function read_board() {
  fw.outputJson(runBridge("read_board"));
  return 0;
}

export function swarm_wait() {
  fw.outputJson(runBridge("swarm_wait"));
  return 0;
}

// session_start: record the session model so model="session" resolves. The
// bridge-side model_hook reads POLYTOKEN_MODEL_NAME from the hook's shell env;
// if the host does not propagate it there, the hook is a no-op (exit 0) and
// model="session" falls back to the role tier — the documented fallback.
export function polytoken_hook_session_start() {
  const python = shellQuote(readConfigValue("python") || DEFAULT_PYTHON);
  fw.shellExec(`${buildBridgeEnv()}${python} -m pt_swarm.model_hook`, 30);
  fw.outputJson(fw.allowHook());
  return 0;
}

export function polytoken_hook_pre_user_prompt() {
  const python = shellQuote(readConfigValue("python") || DEFAULT_PYTHON);
  fw.shellExec(`${buildBridgeEnv()}${python} -m pt_swarm.model_hook`, 30);
  fw.outputJson(fw.acceptHook());
  return 0;
}

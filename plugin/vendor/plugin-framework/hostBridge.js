// The ONLY module allowed to touch `extism:host`. Kept thin so the pure logic
// in envelope.js / payloads.js / marshalling.js stays testable under plain node.
"use strict";

const { ok, err } = require("./envelope.js");
const {
  shellExecRequest,
  normalizeShellExecResponse,
  emitCardRequest,
  allowHook,
  acceptHook,
  rejectHook,
} = require("./payloads.js");
const { inputJsonWith, outputJsonWith } = require("./marshalling.js");

/**
 * Run a shell command through the host's `shell` capability.
 * @param {string} command
 * @param {number|null} [timeoutSeconds]
 * @returns {{ok: boolean, exit_code: (number|null), stdout: string, stderr: string, error?: string}}
 */
function shellExec(command, timeoutSeconds) {
  const fns = Host.getFunctions();
  const shellFn = fns.polytoken_plugin_shell_exec;
  if (typeof shellFn !== "function") {
    return { ok: false, exit_code: null, stdout: "", stderr: "", error: "polytoken_plugin_shell_exec host function unavailable (shell capability not approved?)" };
  }
  const requestPtr = Memory.fromString(JSON.stringify(shellExecRequest(command, timeoutSeconds))).offset;
  const responsePtr = shellFn(requestPtr);
  const handle = Memory.find(responsePtr);
  const raw = handle ? handle.readString() : "";
  let parsed = null;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return { ok: false, exit_code: null, stdout: "", stderr: raw, error: "shell_exec returned non-JSON" };
  }
  return normalizeShellExecResponse(parsed);
}

/**
 * Emit a card. Returns {ok, error?}.
 * @param {string} markdown
 * @param {boolean} durable
 */
function emitCard(markdown, durable) {
  const fns = Host.getFunctions();
  const emitFn = fns.polytoken_plugin_emit_card;
  if (typeof emitFn !== "function") {
    return { ok: false, error: "polytoken_plugin_emit_card host function unavailable (emit_message capability not approved?)" };
  }
  const ptr = Memory.fromString(JSON.stringify(emitCardRequest(markdown, durable))).offset;
  const responsePtr = emitFn(ptr);
  const handle = Memory.find(responsePtr);
  const raw = handle ? handle.readString() : "";
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object" && parsed.ok === false) {
      return { ok: false, error: String(parsed.error ?? "emit_card failed") };
    }
    return { ok: true };
  } catch {
    return { ok: true };
  }
}

/** Read tool/hook input as parsed JSON. */
function inputJson() {
  return inputJsonWith(() => Host.inputString());
}

/** Write the envelope out through host memory. */
function outputJson(envelope) {
  Host.outputString(Memory.fromString(outputJsonWith(envelope)).offset);
}

module.exports = {
  ok,
  err,
  shellExec,
  emitCard,
  inputJson,
  outputJson,
  allowHook,
  acceptHook,
  rejectHook,
};

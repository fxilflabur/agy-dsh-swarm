// Pure payload builders for the polytoken host functions. Every function here
// takes the host functions (or nothing) as explicit parameters so tests can pass
// fakes; only hostBridge.js touches `extism:host`.
"use strict";

/**
 * shell_exec request payload. Contract per probe: {"command": string, "timeout_seconds"?: number}
 * @param {string} command
 * @param {number|null} [timeoutSeconds]
 * @returns {Record<string, unknown>}
 */
function shellExecRequest(command, timeoutSeconds) {
  const payload = { command };
  if (timeoutSeconds !== null && timeoutSeconds !== undefined) {
    payload.timeout_seconds = timeoutSeconds;
  }
  return payload;
}

/**
 * Normalize a shell_exec host response into {ok, exit_code, stdout, stderr, error?}.
 * The host may return the result object directly or wrapped in an envelope.
 * @param {unknown} raw
 * @returns {{ok: boolean, exit_code: (number|null), stdout: string, stderr: string, error?: string}}
 */
function normalizeShellExecResponse(raw) {
  let body = raw;
  if (body && typeof body === "object" && "data" in body && typeof body.ok === "boolean") {
    if (!body.ok) {
      return { ok: false, exit_code: null, stdout: "", stderr: "", error: String(body.error ?? "shell_exec failed") };
    }
    body = body.data;
  }
  if (body && typeof body === "object" && body.ok === false) {
    return { ok: false, exit_code: null, stdout: "", stderr: "", error: String(body.error ?? "shell_exec failed") };
  }
  if (body === null || typeof body !== "object") {
    return { ok: false, exit_code: null, stdout: "", stderr: "", error: "shell_exec returned no object" };
  }
  const exitCode = typeof body.exit_code === "number" ? body.exit_code : null;
  return {
    ok: exitCode === 0,
    exit_code: exitCode,
    stdout: typeof body.stdout === "string" ? body.stdout : "",
    stderr: typeof body.stderr === "string" ? body.stderr : "",
  };
}

/**
 * emit_card payload: {"markdown": string, "durable": boolean}
 * @param {string} markdown
 * @param {boolean} durable
 */
function emitCardRequest(markdown, durable) {
  return { markdown, durable };
}

/** session_start hook outcome: {"outcome": "allow"} */
function allowHook() {
  return { outcome: "allow" };
}

/** pre_user_prompt hook outcome: {"outcome": "accept"} */
function acceptHook() {
  return { outcome: "accept" };
}

/** pre_user_prompt rejection: {"outcome": "reject", "reason": string} */
function rejectHook(reason) {
  return { outcome: "reject", reason };
}

module.exports = {
  shellExecRequest,
  normalizeShellExecResponse,
  emitCardRequest,
  allowHook,
  acceptHook,
  rejectHook,
};

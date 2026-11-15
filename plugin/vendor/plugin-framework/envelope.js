// Envelope helpers — pure, no host imports. Testable under plain `node`.
"use strict";

/**
 * Success envelope: {"ok": true, "data": ...}
 * @param {unknown} data
 * @returns {{ok: true, data: unknown}}
 */
function ok(data) {
  return { ok: true, data };
}

/**
 * Failure envelope: {"ok": false, "error": ...}
 * @param {unknown} error
 * @returns {{ok: false, error: unknown}}
 */
function err(error) {
  return { ok: false, error };
}

module.exports = { ok, err };

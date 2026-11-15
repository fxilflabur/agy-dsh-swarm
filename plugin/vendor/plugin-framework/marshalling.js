// Pure input/output marshalling over injected host primitives. The host bridge
// passes Host.inputString / Memory.fromString (or fakes in tests).
"use strict";

/**
 * Read the current input as a parsed JSON value.
 * @param {() => string} inputString host primitive returning the input as a string
 * @returns {unknown} parsed JSON, or null when absent/malformed
 */
function inputJsonWith(inputString) {
  const raw = inputString();
  if (typeof raw !== "string" || raw.length === 0) return null;
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

/**
 * Serialize an envelope to the output string. Returns the string; the caller
 * (host bridge) hands it to Memory.fromString + Host.outputString.
 * @param {unknown} envelope
 * @returns {string}
 */
function outputJsonWith(envelope) {
  return JSON.stringify(envelope);
}

module.exports = { inputJsonWith, outputJsonWith };

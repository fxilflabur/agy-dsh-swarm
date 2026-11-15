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
const { base64EncodeUtf8 } = require("./encoding.js");
const hostBridge = require("./hostBridge.js");

module.exports = {
  ok,
  err,
  shellExecRequest,
  normalizeShellExecResponse,
  emitCardRequest,
  allowHook,
  acceptHook,
  rejectHook,
  inputJsonWith,
  outputJsonWith,
  base64EncodeUtf8,
  ...hostBridge,
};

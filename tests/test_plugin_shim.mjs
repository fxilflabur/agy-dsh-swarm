// Contract tests for the vendored @polytoken/plugin-framework shim.
// The pure helpers are exercised directly; host-contact paths are exercised
// through injected fakes (the real host imports only resolve inside Extism).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const fw = require("../plugin/vendor/plugin-framework/index.js");
const envelope = require("../plugin/vendor/plugin-framework/envelope.js");
const payloads = require("../plugin/vendor/plugin-framework/payloads.js");
const marshalling = require("../plugin/vendor/plugin-framework/marshalling.js");

test("ok() produces the documented success envelope", () => {
  assert.deepEqual(envelope.ok("example-plugin-marker"), {
    ok: true,
    data: "example-plugin-marker",
  });
});

test("err() produces the documented failure envelope", () => {
  const e = envelope.err("boom");
  assert.equal(e.ok, false);
  assert.equal(e.error, "boom");
});

test("shellExecRequest emits {command, timeout_seconds?} only when set", () => {
  assert.deepEqual(payloads.shellExecRequest("echo hi"), { command: "echo hi" });
  assert.deepEqual(payloads.shellExecRequest("echo hi", 30), {
    command: "echo hi",
    timeout_seconds: 30,
  });
  assert.deepEqual(payloads.shellExecRequest("echo hi", null), { command: "echo hi" });
});

test("normalizeShellExecResponse accepts a bare result object", () => {
  const n = payloads.normalizeShellExecResponse({
    exit_code: 0,
    stdout: "hi\n",
    stderr: "",
  });
  assert.equal(n.ok, true);
  assert.equal(n.exit_code, 0);
  assert.equal(n.stdout, "hi\n");
});

test("normalizeShellExecResponse accepts a wrapped ok envelope", () => {
  const n = payloads.normalizeShellExecResponse({
    ok: true,
    data: { exit_code: 3, stdout: "", stderr: "nope" },
  });
  assert.equal(n.ok, false);
  assert.equal(n.exit_code, 3);
  assert.equal(n.stderr, "nope");
});

test("normalizeShellExecResponse propagates a wrapped error envelope", () => {
  const n = payloads.normalizeShellExecResponse({ ok: false, error: "denied" });
  assert.equal(n.ok, false);
  assert.equal(n.error, "denied");
  assert.equal(n.exit_code, null);
});

test("normalizeShellExecResponse rejects non-object results", () => {
  const n = payloads.normalizeShellExecResponse("garbage");
  assert.equal(n.ok, false);
  assert.match(n.error, /no object/);
});

test("emitCardRequest has markdown and durable", () => {
  assert.deepEqual(payloads.emitCardRequest("# hi", true), {
    markdown: "# hi",
    durable: true,
  });
});

test("hook outcomes match the documented shapes", () => {
  assert.deepEqual(payloads.allowHook(), { outcome: "allow" });
  assert.deepEqual(payloads.acceptHook(), { outcome: "accept" });
  assert.deepEqual(payloads.rejectHook("no"), { outcome: "reject", reason: "no" });
});

// The plugin↔bridge wire format: tool arguments travel base64-encoded on the
// bridge command line (the host shell contract has no stdin field). This test
// round-trips the SHIM'S OWN encoder — the exact function index.ts calls —
// through the Python bridge, with a payload whose base64 contains '+', '/',
// and '=' so a broken alphabet substitution cannot hide.
test("args-base64 wire: shim encoder round-trips through the python bridge", async () => {
  const { execFileSync } = await import("node:child_process");
  const path = await import("node:path");
  const repoRoot = path.resolve(import.meta.dirname, "..");
  const args = {
    action: "title",
    title: "check src/a.py? then run ~/bin/x and a+b=c/d paths",
  };
  const b64 = fw.base64EncodeUtf8(JSON.stringify(args));
  assert.match(b64, /[+/=]/, "payload must exercise the full base64 alphabet");
  const swarmDir = fs.mkdtempSync(path.join(os.tmpdir(), "pt-swarm-shim-"));
  const stdout = execFileSync(
    "python3",
    ["-m", "pt_swarm.plugin_bridge", "swarm", "--args-base64", b64],
    { cwd: repoRoot, env: { ...process.env, POLYTOKEN_SWARM_DIR: swarmDir } }
  ).toString();
  const envelope = JSON.parse(stdout.trim());
  assert.equal(envelope.ok, true, `bridge rejected the payload: ${stdout.trim()}`);
  assert.equal(envelope.result.status, "titled");
});

test("shim base64 encoder matches node's Buffer base64 across alphabets and UTF-8", () => {
  const samples = [
    '{"action":"status"}',
    '{"text":"a+b/c=d"}',
    '{"brief":"emoji 🐝 and ünïcødé"}',
    "",
    "~~~?????",
  ];
  for (const s of samples) {
    assert.equal(fw.base64EncodeUtf8(s), Buffer.from(s, "utf-8").toString("base64"), s);
  }
});

test("inputJsonWith parses the input string", () => {
  assert.deepEqual(marshalling.inputJsonWith(() => '{"a":1}'), { a: 1 });
  assert.equal(marshalling.inputJsonWith(() => ""), null);
  assert.equal(marshalling.inputJsonWith(() => "not json"), null);
});

test("outputJsonWith serializes the envelope as one JSON line", () => {
  const line = marshalling.outputJsonWith(envelope.ok([1, 2]));
  assert.equal(line, '{"ok":true,"data":[1,2]}');
});
// Host-contact smoke test with fakes standing in for Host/Memory globals.
test("hostBridge.input/output round trip through fake host primitives", async () => {
  const savedHost = globalThis.Host;
  const savedMemory = globalThis.Memory;
  let lastFromString = null;
  try {
    let inputStr = '{"x":42}';
    let outputStr = null;
    globalThis.Host = {
      inputString: () => inputStr,
      outputString: (s) => {
        outputStr = s;
        return true;
      },
      getFunctions: () => ({}),
    };
    globalThis.Memory = {
      fromString: (str) => ({ offset: 1, str }),
      find: (offset) => null,
    };
    // The bridge reads Host.outputString(ptr) — but our fake outputString takes
    // the string directly. The real bridge passes a pointer; emulate the bridge
    // contract by having fromString stash the string and outputString receive it.
    globalThis.Memory.fromString = (str) => {
      lastFromString = str;
      return { offset: 1, len: str.length };
    };
    globalThis.Host.outputString = (ptr) => {
      outputStr = lastFromString;
      return true;
    };
    // Re-require to pick up the fakes? No — the bridge reads globals at call time.
    delete require.cache[require.resolve("../plugin/vendor/plugin-framework/hostBridge.js")];
    const bridge = require("../plugin/vendor/plugin-framework/hostBridge.js");
    assert.deepEqual(bridge.inputJson(), { x: 42 });
    bridge.outputJson(envelope.ok("done"));
    assert.equal(outputStr, '{"ok":true,"data":"done"}');
  } finally {
    if (savedHost === undefined) delete globalThis.Host;
    else globalThis.Host = savedHost;
    if (savedMemory === undefined) delete globalThis.Memory;
    else globalThis.Memory = savedMemory;
    delete require.cache[require.resolve("../plugin/vendor/plugin-framework/hostBridge.js")];
  }
});

test("hostBridge.shellExec reports a missing host function without throwing", async () => {
  const savedHost = globalThis.Host;
  const savedMemory = globalThis.Memory;
  try {
    globalThis.Host = { getFunctions: () => ({}), inputString: () => "", outputString: () => true };
    globalThis.Memory = { fromString: (str) => ({ offset: 1, str }), find: () => null };
    delete require.cache[require.resolve("../plugin/vendor/plugin-framework/hostBridge.js")];
    const bridge = require("../plugin/vendor/plugin-framework/hostBridge.js");
    const r = bridge.shellExec("echo hi");
    assert.equal(r.ok, false);
    assert.match(r.error, /unavailable/);
  } finally {
    if (savedHost === undefined) delete globalThis.Host;
    else globalThis.Host = savedHost;
    if (savedMemory === undefined) delete globalThis.Memory;
    else globalThis.Memory = savedMemory;
    delete require.cache[require.resolve("../plugin/vendor/plugin-framework/hostBridge.js")];
  }
});

test("the framework package resolves under its published name", () => {
  // package.json maps "@polytoken/plugin-framework" -> file:./vendor/plugin-framework
  assert.equal(typeof fw.ok, "function");
  assert.equal(typeof fw.err, "function");
  assert.equal(typeof fw.shellExec, "function");
  assert.equal(typeof fw.emitCard, "function");
  assert.equal(typeof fw.inputJson, "function");
  assert.equal(typeof fw.outputJson, "function");
  assert.equal(typeof fw.allowHook, "function");
  assert.equal(typeof fw.acceptHook, "function");
  assert.equal(typeof fw.rejectHook, "function");
});

# Bug report draft: plugin runtime crashes polytoken on macOS (SIGKILL, Code Signature Invalid)

## Summary

On macOS, executing any plugin tool or plugin hook kills the entire polytoken
daemon with `SIGKILL (Code Signature Invalid)`. The TUI then loses its SSE
connection to the daemon and shows an SSE stream error. Nothing in the plugin
is at fault; the shipped binary cannot run the plugin runtime on macOS at all.

## Environment

- polytoken 0.9.8, `~/.local/bin/polytoken`, arm64 (Apple Silicon, macOS)
- Binary is validly signed, hardened runtime, **no entitlements**:
  `codesign -dv --entitlements -` shows `flags=0x10000(runtime)` and an empty
  entitlements payload.
- Plugin runtime: wasmtime (JIT via Cranelift).

## Reproduction

1. Install any plugin that registers a tool (e.g. a probe plugin with a
   `probe` tool). `polytoken doctor` passes; the plugin only loads at startup,
   which does not JIT-compile.
2. Invoke the plugin tool:
   ```
   polytoken exec "Call the tool plugin__<plugin>__<tool> ..."
   ```
3. The exec daemon dies immediately with exit 137, zero output. `polytoken exec
   "Reply with ok"` (no plugin tool call) works fine in the same project.

Crash report (`~/Library/Logs/DiagnosticReports/polytoken-*.ips`):

```
termination: {"namespace": "CODESIGNING", "indicator": "Invalid Page"}
exception:   {"type": "EXC_BAD_ACCESS", "signal": "SIGKILL (Code Signature Invalid)"}
```

Faulting thread is inside the polytoken image at the wasmtime JIT entry path.

## Cause

wasmtime maps JIT-compiled, executable pages when a plugin tool/hook first
executes. Under the hardened runtime, mapping executable memory without the
`com.apple.security.cs.allow-jit` entitlement causes macOS to kill the process
on the invalid page. The plugin feature therefore only ever works if the
binary is launched without the hardened runtime or carries the entitlement.

## Suggested fix

Ship the macOS binary with `com.apple.security.cs.allow-jit` (and if the
engine needs it, `com.apple.security.cs.allow-unsigned-executable-memory`) in
its entitlements, or document that the plugin runtime requires an
entitlement-fixed build. Additionally, a graceful failure (plugin runtime
disabled with a diagnostic) would be far better than a whole-daemon kill.

## Local cleanup note

A scratch probe plugin (`pt-swarm-probe`) was installed under
`~/.config/polytoken/projects/<hash>/plugins/` while investigating; removing
it (and its approval record in the project's `.polytoken/plugins/approvals.json`)
restores normal operation until the entitlement fix ships.

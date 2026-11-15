"""Tests for the plugin bridge CLI (`python3 -m pt_swarm.plugin_bridge`).

The Polytoken plugin tool layer shells out to this module: argv[1] is the tool
name, stdin carries the tool arguments as a JSON object, and stdout must carry
exactly one JSON line with the result. Diagnostics go to stderr only -- stdout
is the wire.
"""

import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from pt_swarm import plugin_bridge


def _run_bridge(tool_name, stdin_text):
    """Run plugin_bridge.main() with redirected stdio; return (code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    stdin = io.StringIO(stdin_text)
    with mock.patch.object(sys, "argv", ["plugin_bridge", tool_name]):
        with redirect_stdout(out), redirect_stderr(err), redirect_stdin(stdin):
            code = plugin_bridge.main()
    return code, out.getvalue(), err.getvalue()


class _StdinRedirector:
    def __init__(self, stream):
        self._stream = stream

    def __enter__(self):
        self._orig = sys.stdin
        sys.stdin = self._stream
        return self._stream

    def __exit__(self, *exc):
        sys.stdin = self._orig
        return False


redirect_stdin = _StdinRedirector


class TestPluginBridgeRoundTrip(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.swarm_dir = Path(self._tmp.name) / ".swarm" / "default"
        self._env_patcher = mock.patch.dict(
            "os.environ",
            {"POLYTOKEN_SWARM_DIR": str(self.swarm_dir), "POLYTOKEN_AGENT_NAME": "coordinator"},
            clear=False,
        )
        self._env_patcher.start()
        self.addCleanup(self._env_patcher.stop)

    def test_swarm_status_returns_ok_roster(self):
        code, out, err = _run_bridge("swarm", json.dumps({"action": "status"}))
        self.assertEqual(code, 0, err)
        envelope = json.loads(out)
        self.assertTrue(envelope["ok"])
        result = envelope["result"]
        self.assertEqual(result["status"], "ok")
        self.assertIn("roster", result)

    def test_post_then_read_round_trip_attributes_caller(self):
        code, out, _ = _run_bridge(
            "post_message", json.dumps({"text": "hello board", "caller": "worker-1"})
        )
        self.assertEqual(code, 0)
        posted = json.loads(out)
        self.assertEqual(posted["result"].get("status"), "posted")

        code, out, _ = _run_bridge("read_board", json.dumps({"since": 0, "caller": "worker-1"}))
        self.assertEqual(code, 0)
        read = json.loads(out)
        messages = read["result"].get("messages") or read["result"].get("msgs") or []
        self.assertTrue(messages)
        self.assertEqual(messages[-1].get("agent"), "worker-1")
        self.assertEqual(messages[-1].get("text"), "hello board")

    def test_post_without_caller_uses_coordinator_default(self):
        code, out, _ = _run_bridge("post_message", json.dumps({"text": "coord post"}))
        self.assertEqual(code, 0)
        _code, out, _ = _run_bridge("read_board", json.dumps({"since": 0}))
        messages = json.loads(out)["result"].get("messages") or []
        self.assertEqual(messages[-1].get("agent"), "coordinator")

    def test_swarm_wait_timeout_returns_message_not_error(self):
        code, out, _ = _run_bridge(
            "swarm_wait", json.dumps({"since": 0, "timeout_seconds": 0, "caller": "worker-1"})
        )
        self.assertEqual(code, 0)
        result = json.loads(out)
        # swarm_wait returns a human-readable string, wrapped as {"result": ...}.
        self.assertTrue(result["ok"])
        self.assertIsInstance(result["result"], str)

    def test_swarm_wait_invalid_since_reports_error_envelope(self):
        # Negative/bool 'since' is rejected by the shared argument gate before
        # any handler runs; the bridge surfaces that as an ok:false envelope.
        code, out, _ = _run_bridge(
            "swarm_wait", json.dumps({"since": -1, "timeout_seconds": 0, "caller": "worker-1"})
        )
        self.assertEqual(code, 1)
        result = json.loads(out)
        self.assertFalse(result["ok"])
        self.assertIn("Invalid arguments", result["error"])

    def test_swarm_wait_woken_by_mention_reports_wake_message(self):
        # @all matches without roster setup (parse_mentions treats @all as a
        # broadcast regardless of known member names).
        _code, out, _ = _run_bridge(
            "post_message", json.dumps({"text": "@all ping", "caller": "worker-1"})
        )
        code, out, _ = _run_bridge(
            "swarm_wait", json.dumps({"since": 0, "timeout_seconds": 5, "caller": "coordinator"})
        )
        self.assertEqual(code, 0)
        result = json.loads(out)
        self.assertTrue(result["ok"])
        self.assertIn("Woken by new board message", result["result"])

    def test_non_object_args_rejected(self):
        code, out, _ = _run_bridge("swarm", "[1,2,3]")
        self.assertEqual(code, 1)
        result = json.loads(out)
        self.assertFalse(result["ok"])
        self.assertIn("JSON object", result["error"])

    def test_stderr_stays_clean_on_happy_path(self):
        code, out, err = _run_bridge("swarm", json.dumps({"action": "status"}))
        self.assertEqual(code, 0)
        self.assertEqual(err, "")

    def test_args_via_base64_argv(self):
        import base64 as b64

        payload = b64.b64encode(json.dumps({"action": "status"}).encode()).decode()
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO("")
        with mock.patch.object(
            sys, "argv", ["plugin_bridge", "swarm", "--args-base64", payload]
        ):
            with redirect_stdout(out), redirect_stderr(err), redirect_stdin(stdin):
                code = plugin_bridge.main()
        self.assertEqual(code, 0)
        result = json.loads(out.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"]["status"], "ok")

    def test_args_base64_with_invalid_payload_rejected(self):
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO("")
        with mock.patch.object(
            sys, "argv", ["plugin_bridge", "swarm", "--args-base64", "!!!notb64!!!"]
        ):
            with redirect_stdout(out), redirect_stderr(err), redirect_stdin(stdin):
                code = plugin_bridge.main()
        self.assertEqual(code, 1)
        result = json.loads(out.getvalue())
        self.assertFalse(result["ok"])

    def test_swarm_dir_flag_overrides_env(self):
        # --swarm-dir must take precedence over POLYTOKEN_SWARM_DIR (most
        # specific source wins, matching the documented resolution order).
        other_dir = Path(self._tmp.name) / "other-swarm"
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO(json.dumps({"action": "status"}))
        with mock.patch.object(
            sys, "argv", ["plugin_bridge", "swarm", "--swarm-dir", str(other_dir)]
        ):
            with redirect_stdout(out), redirect_stderr(err), redirect_stdin(stdin):
                code = plugin_bridge.main()
        self.assertEqual(code, 0)
        self.assertTrue((other_dir / "members.json").exists(), "board created in --swarm-dir")

    def test_repeated_args_base64_flag_rejected(self):
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO("")
        with mock.patch.object(
            sys,
            "argv",
            ["plugin_bridge", "swarm", "--args-base64", "e30=", "--args-base64", "e30="],
        ):
            with redirect_stdout(out), redirect_stderr(err), redirect_stdin(stdin):
                code = plugin_bridge.main()
        self.assertEqual(code, 1)
        result = json.loads(out.getvalue())
        self.assertFalse(result["ok"])
        self.assertIn("more than once", result["error"])

    def test_args_base64_flag_without_value_rejected(self):
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO("")
        with mock.patch.object(sys, "argv", ["plugin_bridge", "swarm", "--args-base64"]):
            with redirect_stdout(out), redirect_stderr(err), redirect_stdin(stdin):
                code = plugin_bridge.main()
        self.assertEqual(code, 1)
        result = json.loads(out.getvalue())
        self.assertFalse(result["ok"])

    def test_args_base64_with_plus_and_slash_payload_round_trips(self):
        # The plugin path sends free-form prose (briefs, messages) whose base64
        # contains '+', '/', and '='; the bridge must decode them intact.
        import base64 as b64

        payload = {"action": "title", "title": "a+b/c=d ~ ? paths"}
        encoded = b64.b64encode(json.dumps(payload).encode()).decode()
        self.assertIn("+", encoded)
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO("")
        with mock.patch.object(
            sys, "argv", ["plugin_bridge", "swarm", "--args-base64", encoded]
        ):
            with redirect_stdout(out), redirect_stderr(err), redirect_stdin(stdin):
                code = plugin_bridge.main()
        self.assertEqual(code, 0, out.getvalue())
        result = json.loads(out.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"]["title"], payload["title"])

    def test_schema_invalid_arguments_rejected_before_dispatch(self):
        # The bridge applies the argument gate from tool_defs: wrong-typed or
        # unknown args are rejected by construction, not left to handlers.
        for bad_args in (
            {"action": "status", "bogus": 1},  # unknown key
            {"action": "bogus_action"},  # enum violation
            {"action": "add", "n": "two"},  # type violation
        ):
            out, err = io.StringIO(), io.StringIO()
            stdin = io.StringIO(json.dumps(bad_args))
            with mock.patch.object(sys, "argv", ["plugin_bridge", "swarm"]):
                with redirect_stdout(out), redirect_stderr(err), redirect_stdin(stdin):
                    code = plugin_bridge.main()
            self.assertEqual(code, 1, bad_args)
            result = json.loads(out.getvalue())
            self.assertFalse(result["ok"], bad_args)

    def test_read_board_limit_type_enforced_by_validation_gate(self):
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO(json.dumps({"since": 0, "limit": "5"}))
        with mock.patch.object(sys, "argv", ["plugin_bridge", "read_board"]):
            with redirect_stdout(out), redirect_stderr(err), redirect_stdin(stdin):
                code = plugin_bridge.main()
        self.assertEqual(code, 1)
        result = json.loads(out.getvalue())
        self.assertFalse(result["ok"])


class TestBridgeMentionExecutionIsolation(unittest.TestCase):
    """A mention must not spawn a member that another executor already owns.

    ``create_bridge_runtime`` binds the wake-on-mention callback to the
    ``WorkerProcessManager`` it constructs, and the callback closes over that
    local rather than reading ``handlers.worker_runner``. The manager is
    therefore patched before the runtime exists -- replacing it afterwards
    would leave the callback holding the real one and the assertions below
    would pass no matter what the callback did.
    """

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.swarm_dir = Path(self._tmp.name) / "swarm"

    def _runtime(self):
        runner = mock.Mock()
        runner.is_running.return_value = False
        with mock.patch.object(plugin_bridge, "WorkerProcessManager", return_value=runner):
            handlers = plugin_bridge.create_bridge_runtime(str(self.swarm_dir))
        return handlers, runner

    def test_delegated_member_is_not_spawned_on_mention(self):
        handlers, runner = self._runtime()
        handlers.bm.add_member("del1", role="worker", phase="delegated")

        handlers.bm.post_message("coordinator", "@del1 please check")

        runner.spawn_or_wake.assert_not_called()

    def test_bound_member_is_not_spawned_on_mention(self):
        handlers, runner = self._runtime()
        handlers.bm.add_member("alive", role="worker")
        self.assertTrue(handlers.bm.bind_member("alive", "job-1", "running"))

        handlers.bm.post_message("coordinator", "@alive please check")

        runner.spawn_or_wake.assert_not_called()

    def test_working_member_is_spawned_on_mention(self):
        # add_member defaults to phase="delegated", so a member the bridge is
        # expected to wake must be added explicitly as "working".
        handlers, runner = self._runtime()
        handlers.bm.add_member("spawnme", role="worker", phase="working")

        handlers.bm.post_message("coordinator", "@spawnme hi")

        runner.spawn_or_wake.assert_called_once()
        self.assertEqual(runner.spawn_or_wake.call_args.kwargs["name"], "spawnme")


class TestPluginBridgeErrors(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._env_patcher = mock.patch.dict(
            "os.environ",
            {"POLYTOKEN_SWARM_DIR": str(Path(self._tmp.name) / "swarm")},
            clear=False,
        )
        self._env_patcher.start()
        self.addCleanup(self._env_patcher.stop)

    def test_unknown_tool_error_envelope_exit_1(self):
        code, out, _ = _run_bridge("not_a_tool", "{}")
        self.assertEqual(code, 1)
        result = json.loads(out)
        self.assertFalse(result.get("ok", True))
        self.assertIn("error", result)

    def test_invalid_json_error_envelope_exit_1(self):
        code, out, _ = _run_bridge("swarm", "{not json")
        self.assertEqual(code, 1)
        result = json.loads(out)
        self.assertFalse(result.get("ok", True))
        self.assertIn("error", result)

    def test_missing_tool_argument_error_envelope_exit_1(self):
        code, out, _ = _run_bridge("", "{}")
        self.assertEqual(code, 1)
        result = json.loads(out)
        self.assertFalse(result.get("ok", True))

    def test_stdout_is_single_json_line(self):
        code, out, _ = _run_bridge("swarm", json.dumps({"action": "status"}))
        self.assertEqual(code, 0)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        json.loads(lines[0])  # must parse


if __name__ == "__main__":
    unittest.main()

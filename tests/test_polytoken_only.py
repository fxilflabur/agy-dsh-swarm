"""Guards that keep pt-swarm a Polytoken-only package.

The package used to ship a JSON-RPC stdio server, a harness adapter, an
environment-variable helper, and vendored agent definitions. Those are gone:
the Polytoken plugin in ``plugin/`` calls ``pt_swarm/plugin_bridge.py``, which
wraps ``SwarmToolHandlers`` directly. These tests fail if any of the removed
surface, its packaging entries, or its documentation comes back.
"""

import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

REMOVED_MODULES = ("pt_swarm.mcp_server", "pt_swarm.env_vars", "pt_swarm.harness_adapter")
REMOVED_PATHS = (
    ("pt_swarm", "agent_definitions"),
    ("tests", "test_tool_protocol.py"),
    ("tests", "test_env_vars.py"),
    (".polytoken", "config.example.yaml"),
)

# Wording that describes the removed server path. `non-Polytoken harnesses` is
# listed separately because it is a phrase, not a bare acronym.
FORBIDDEN_DOC_STRINGS = (
    "mcp_servers:",
    "pt-swarm-mcp",
    "pt_swarm.mcp_server",
    "pt_swarm.env_vars",
    "harness_adapter",
    "agent_definitions",
    "non-Polytoken harnesses",
)
DOC_FILES = ("README.md", "AGENTS.md")


class _StdinRedirector:
    """Swap sys.stdin for a StringIO for the duration of a block."""

    def __init__(self, stream):
        self._stream = stream

    def __enter__(self):
        self._orig = sys.stdin
        sys.stdin = self._stream
        return self._stream

    def __exit__(self, *exc):
        sys.stdin = self._orig
        return False


class TestRemovedSurfaceIsGone(unittest.TestCase):
    def test_removed_modules_are_not_importable(self):
        for name in REMOVED_MODULES:
            with self.subTest(module=name):
                self.assertIsNone(
                    importlib.util.find_spec(name),
                    f"{name} is importable again; the package is Polytoken-only",
                )

    def test_removed_files_and_directories_are_absent(self):
        for parts in REMOVED_PATHS:
            with self.subTest(path="/".join(parts)):
                self.assertFalse(
                    (ROOT.joinpath(*parts)).exists(),
                    f"{'/'.join(parts)} still exists; it was removed with the server path",
                )


class TestPackagingDropsTheServerPath(unittest.TestCase):
    def setUp(self):
        self.pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")

    def test_pyproject_has_no_server_script(self):
        self.assertNotIn("pt-swarm-mcp", self.pyproject)

    def test_pyproject_has_no_mcp_keyword(self):
        for line in self.pyproject.splitlines():
            if line.strip().startswith("keywords"):
                self.assertNotIn('"mcp"', line, "pyproject keywords still list mcp")
                break
        else:
            self.fail("pyproject.toml has no keywords line")

    def test_pyproject_has_no_agent_definitions_package_data(self):
        self.assertNotIn("agent_definitions", self.pyproject)

    def test_manifest_in_has_no_config_example(self):
        for line in self.manifest.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            self.assertNotIn(
                "config.example", stripped, "MANIFEST.in still ships config.example.yaml"
            )

    def test_package_json_description_does_not_mention_mcp(self):
        pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertNotIn("mcp", pkg["description"].lower())


class TestBridgeIsPolytokenOnly(unittest.TestCase):
    def test_plugin_bridge_does_not_reference_the_removed_server(self):
        source = (ROOT / "pt_swarm" / "plugin_bridge.py").read_text(encoding="utf-8")
        self.assertNotIn("mcp_server", source)


class TestDocsDescribeThePluginPathOnly(unittest.TestCase):
    def test_docs_contain_no_server_path_wording(self):
        for name in DOC_FILES:
            path = ROOT / name
            self.assertTrue(path.is_file(), f"Missing {name}")
            text = path.read_text(encoding="utf-8")
            lowered = text.lower()
            for needle in FORBIDDEN_DOC_STRINGS:
                with self.subTest(file=name, needle=needle):
                    self.assertNotIn(
                        needle.lower(),
                        lowered,
                        f"{name} still mentions {needle!r}; the package is Polytoken-only",
                    )
            with self.subTest(file=name, needle="MCP"):
                self.assertNotIn(
                    "mcp",
                    lowered,
                    f"{name} still mentions MCP; the package is Polytoken-only",
                )


class TestBridgeSmoke(unittest.TestCase):
    """The plugin bridge still answers a status call end to end."""

    def setUp(self):
        self.swarm_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.swarm_dir, ignore_errors=True)
        patcher = mock.patch.dict(
            os.environ,
            {"POLYTOKEN_SWARM_DIR": str(self.swarm_dir), "POLYTOKEN_AGENT_NAME": "coordinator"},
            clear=False,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_status_call_returns_ok_envelope_with_coordinator(self):
        from pt_swarm import plugin_bridge

        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO(json.dumps({"action": "status"}))
        with mock.patch.object(sys, "argv", ["plugin_bridge", "swarm"]):
            with redirect_stdout(out), redirect_stderr(err), _StdinRedirector(stdin):
                code = plugin_bridge.main()
        self.assertEqual(code, 0, err.getvalue())

        lines = [line for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, f"stdout must be one JSON line, got {lines!r}")
        envelope = json.loads(lines[0])
        self.assertTrue(envelope["ok"], envelope)
        self.assertIn("coordinator", envelope["result"]["roster"])


if __name__ == "__main__":
    unittest.main()

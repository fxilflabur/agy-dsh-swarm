"""Parity tests between the plugin/ tree and the repo's sources of record.

The plugin ships copies of the top-level ``subagents/`` and ``skills/`` trees as
plugin resources, and its manifest declares tool input schemas that must match
``pt_swarm/tool_schemas/*.json``. These tests keep the copies and the manifest
honest, the same way the old vendored-definitions tests did for the package
copies.
"""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
MANIFEST = PLUGIN / "polytoken.plugin.json"

EXPECTED_SUBAGENTS = [
    "swarm-coordinator.md",
    "swarm-monitor.md",
    "swarm-narrator.md",
    "swarm-worker.md",
]
EXPECTED_SKILLS = ["native_swarm", "swarm_monitor", "swarm_narrator"]

PLUGIN_TOOLS = ("swarm", "post_message", "read_board", "swarm_wait")


def _files(base: Path):
    return {
        path.relative_to(base).as_posix(): path
        for path in sorted(base.rglob("*"))
        if path.is_file()
    }


class TestPluginResourceParity(unittest.TestCase):
    """Plugin resources must byte-match the top-level sources of record."""

    def test_plugin_resource_trees_match_top_level_sources(self):
        for tree in ("subagents", "skills"):
            source = ROOT / tree
            resources = PLUGIN / "resources" / tree
            self.assertTrue(resources.is_dir(), f"Missing plugin resource tree {resources}")
            self.assertEqual(
                sorted(_files(resources)),
                sorted(_files(source)),
                f"plugin/resources/{tree}/ file set drifted from the top-level {tree}/ tree. "
                "Re-copy the top-level files into plugin/resources/.",
            )
            for rel, source_path in _files(source).items():
                self.assertEqual(
                    (resources / rel).read_bytes(),
                    source_path.read_bytes(),
                    f"plugin/resources/{tree}/{rel} differs from the top-level original. "
                    "Edit the top-level file, then re-copy it into plugin/resources/.",
                )

    def test_plugin_resources_have_expected_subagents_and_skills(self):
        subagents = PLUGIN / "resources" / "subagents"
        self.assertEqual(
            sorted(p.name for p in subagents.glob("*.md")), EXPECTED_SUBAGENTS
        )
        skills = PLUGIN / "resources" / "skills"
        self.assertEqual(
            sorted(p.name for p in skills.iterdir() if p.is_dir()), EXPECTED_SKILLS
        )
        for name in EXPECTED_SKILLS:
            self.assertTrue((skills / name / "SKILL.md").is_file(), f"{name} has no SKILL.md")
        self.assertTrue((skills / "native_swarm" / "logo.svg").is_file())


class TestPluginManifest(unittest.TestCase):
    """The manifest's tool schemas must match pt_swarm/tool_schemas/*.json."""

    def setUp(self):
        self.assertTrue(MANIFEST.is_file(), f"Missing {MANIFEST}")
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_manifest_identity_and_capabilities(self):
        self.assertEqual(self.manifest["name"], "pt-swarm")
        self.assertEqual(self.manifest["version"], self._pyproject_version())
        self.assertIn("shell", self.manifest["capabilities"])
        self.assertIn("emit_message", self.manifest["capabilities"])

    def test_manifest_declares_exactly_the_four_tools(self):
        self.assertEqual(
            [tool["name"] for tool in self.manifest["tools"]], list(PLUGIN_TOOLS)
        )

    def test_manifest_tool_schemas_match_tool_schemas_files(self):
        for tool in self.manifest["tools"]:
            schema_file = ROOT / "pt_swarm" / "tool_schemas" / f"{tool['name']}.json"
            self.assertTrue(schema_file.is_file(), f"Missing schema file {schema_file}")
            expected = json.loads(schema_file.read_text(encoding="utf-8"))
            self.assertEqual(
                tool.get("input_schema"),
                expected,
                f"Manifest input_schema for {tool['name']} drifted from {schema_file.name}.",
            )

    def test_manifest_declares_session_hooks_via_export_convention(self):
        # Hooks are not a manifest field: they are declared through the WASM
        # module's exports under the `polytoken_hook_<event>` naming convention.
        dts = (PLUGIN / "src" / "index.d.ts").read_text(encoding="utf-8")
        self.assertIn("polytoken_hook_session_start", dts)
        self.assertIn("polytoken_hook_pre_user_prompt", dts)

    def _pyproject_version(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
        self.assertIsNotNone(match, "pyproject.toml has no version line")
        return match.group(1)


class TestNoLegacyServerToolNameReferences(unittest.TestCase):
    """Shipped definitions must use plugin tool names, not the retired server-prefixed names."""

    def test_no_legacy_tool_names_in_top_level_definitions(self):
        for tree in ("subagents", "skills"):
            for path in sorted((ROOT / tree).rglob("*")):
                if not path.is_file():
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn(
                    "mcp__swarm__",
                    text,
                    f"{path.relative_to(ROOT)} still references mcp__swarm__ tool names",
                )

    def test_no_legacy_tool_names_in_polytoken_copies(self):
        local = ROOT / ".polytoken"
        for tree in ("subagents", "skills"):
            for path in sorted((local / tree).rglob("*")):
                if not path.is_file():
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn(
                    "mcp__swarm__",
                    text,
                    f"{path.relative_to(ROOT)} still references mcp__swarm__ tool names",
                )


class TestPolytokenLocalCopies(unittest.TestCase):
    """.polytoken/ is what Polytoken auto-discovers from this repo root; the
    fallback load path keeps it in sync with the top-level sources."""

    def test_polytoken_config_tree_matches_top_level_sources(self):
        for tree in ("subagents", "skills"):
            source = ROOT / tree
            local = ROOT / ".polytoken" / tree
            self.assertTrue(local.is_dir(), f"Missing .polytoken tree {local}")
            self.assertEqual(
                sorted(_files(local)),
                sorted(_files(source)),
                f".polytoken/{tree}/ file set drifted from the top-level {tree}/ tree.",
            )
            for rel, source_path in _files(source).items():
                self.assertEqual(
                    (local / rel).read_bytes(),
                    source_path.read_bytes(),
                    f".polytoken/{tree}/{rel} differs from the top-level original. "
                    "Edit the top-level file, then re-copy it into .polytoken/.",
                )

    def test_worker_manifest_carries_the_work_tools(self):
        # .polytoken/subagents/swarm-worker.md was once stale and lacked these.
        text = (ROOT / ".polytoken" / "subagents" / "swarm-worker.md").read_text(
            encoding="utf-8"
        )
        for tool in ("file_read", "file_write", "file_edit_search_replace", "grep", "glob", "shell_exec"):
            self.assertIn(tool, text, f"swarm-worker.md is missing {tool}")
        for tool in PLUGIN_TOOLS:
            self.assertIn(f"plugin__pt-swarm__{tool}", text)


if __name__ == "__main__":
    unittest.main()

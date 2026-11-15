"""Tests for pt-swarm tool definitions and the shared argument gate.

``pt_swarm.tool_defs`` builds the four tool definitions from
``pt_swarm/tool_schemas/*.json`` (the single source of truth) and hosts
``validate_tool_arguments``, the gate every tool call passes through before
dispatch (plugin bridge included).
"""

import json
import unittest
from pathlib import Path

from pt_swarm import tool_defs
from pt_swarm.tool_defs import TOOLS, validate_tool_arguments

ROOT = Path(__file__).resolve().parent.parent
SCHEMAS_DIR = ROOT / "pt_swarm" / "tool_schemas"

EXPECTED_TOOLS = ("swarm", "post_message", "read_board", "swarm_wait")


class TestToolDefsParity(unittest.TestCase):
    def test_tools_match_schema_files(self):
        self.assertEqual([t["name"] for t in TOOLS], list(EXPECTED_TOOLS))
        for tool in TOOLS:
            name = tool["name"]
            schema_file = SCHEMAS_DIR / f"{name}.json"
            self.assertTrue(schema_file.exists(), f"Missing schema file {schema_file}")
            schema_data = json.loads(schema_file.read_text(encoding="utf-8"))
            self.assertEqual(
                {"title": name, **schema_data},
                tool["inputSchema"],
                f"{name} definition drifted from {schema_file.name}",
            )
            self.assertEqual(tool["title"], name)
            self.assertTrue(tool.get("description"))

    def test_schemas_forbid_unknown_properties(self):
        for tool in TOOLS:
            self.assertFalse(tool["inputSchema"].get("additionalProperties", True))


class TestValidateToolArguments(unittest.TestCase):
    def test_accepts_valid_args(self):
        self.assertTrue(validate_tool_arguments("swarm", {"action": "status"}))
        self.assertTrue(validate_tool_arguments("post_message", {"text": "hello"}))
        self.assertTrue(validate_tool_arguments("read_board", {"since": 0}))
        self.assertTrue(
            validate_tool_arguments("swarm_wait", {"since": 4, "timeout_seconds": 10})
        )

    def test_unknown_tool_is_accepted(self):
        # Unknown tools are not gated here; dispatch reports them.
        self.assertTrue(validate_tool_arguments("no_such_tool", {}))

    def test_rejects_unknown_args(self):
        self.assertFalse(
            validate_tool_arguments("post_message", {"text": "hi", "unexpected": 1})
        )

    def test_rejects_missing_required(self):
        self.assertFalse(validate_tool_arguments("post_message", {}))
        self.assertFalse(validate_tool_arguments("swarm_wait", {}))

    def test_rejects_wrong_types(self):
        self.assertFalse(validate_tool_arguments("post_message", {"text": 5}))
        self.assertFalse(validate_tool_arguments("read_board", {"since": "0"}))
        self.assertFalse(validate_tool_arguments("read_board", {"limit": 0}))
        self.assertFalse(validate_tool_arguments("swarm_wait", {"mentions_only": "yes"}))

    def test_rejects_bad_enum(self):
        self.assertFalse(validate_tool_arguments("swarm", {"action": "invalid"}))
        self.assertFalse(
            validate_tool_arguments("swarm", {"action": "channel", "op": "destroy"})
        )

    def test_rejects_below_minimum(self):
        self.assertFalse(validate_tool_arguments("read_board", {"limit": 0}))
        self.assertFalse(validate_tool_arguments("read_board", {"since": -1}))

    def test_rejects_bad_array_items(self):
        self.assertFalse(
            validate_tool_arguments("swarm", {"action": "add", "channels": [1]})
        )
        self.assertFalse(
            validate_tool_arguments("read_board", {"seqs": ["1"]})
        )

    def test_swarm_action_field_violations(self):
        # Fields that do not belong to the action are rejected.
        self.assertFalse(validate_tool_arguments("swarm", {"action": "status", "name": "x"}))
        self.assertFalse(validate_tool_arguments("swarm", {"action": "kill", "brief": "b"}))
        self.assertFalse(validate_tool_arguments("swarm", {"action": "models", "name": "x"}))
        self.assertFalse(
            validate_tool_arguments("swarm", {"action": "channel", "all": True})
        )
        # bind fields must belong to the action's allowed set (the handler
        # enforces which are required); partial sets pass the gate.
        self.assertTrue(
            validate_tool_arguments(
                "swarm", {"action": "bind", "name": "w", "job_id": "j", "state": "running"}
            )
        )
        self.assertTrue(validate_tool_arguments("swarm", {"action": "bind", "name": "w"}))
        self.assertFalse(
            validate_tool_arguments("swarm", {"action": "bind", "name": "w", "brief": "b"})
        )

    def test_title_and_model_actions_require_values(self):
        self.assertFalse(validate_tool_arguments("swarm", {"action": "title"}))
        self.assertFalse(validate_tool_arguments("swarm", {"action": "title", "title": None}))
        self.assertFalse(validate_tool_arguments("swarm", {"action": "model", "name": "w"}))
        self.assertTrue(
            validate_tool_arguments("swarm", {"action": "model", "name": "w", "model": "m"})
        )

    def test_add_n_and_tasks_must_agree_and_be_bounded(self):
        self.assertFalse(validate_tool_arguments("swarm", {"action": "add", "name": "g", "n": 0}))
        self.assertFalse(
            validate_tool_arguments("swarm", {"action": "add", "name": "g", "n": 101})
        )
        self.assertFalse(
            validate_tool_arguments(
                "swarm", {"action": "add", "name": "g", "tasks": ["a", "b"], "n": 5}
            )
        )
        self.assertFalse(
            validate_tool_arguments(
                "swarm", {"action": "add", "name": "g", "tasks": "not-a-list"}
            )
        )
        self.assertTrue(
            validate_tool_arguments(
                "swarm", {"action": "add", "name": "g", "tasks": ["a"], "n": 1}
            )
        )

    def test_swarm_wait_bounds(self):
        self.assertFalse(validate_tool_arguments("swarm_wait", {"since": -1}))
        self.assertFalse(
            validate_tool_arguments("swarm_wait", {"since": 0, "timeout_seconds": -5})
        )
        self.assertTrue(validate_tool_arguments("swarm_wait", {"since": 0, "timeout_seconds": 0}))


if __name__ == "__main__":
    unittest.main()

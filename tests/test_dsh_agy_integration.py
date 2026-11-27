"""Integration tests for DSH unified execution backend and Antigravity MCP server."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pt_swarm.agy_server import (
    StdioMcpServer,
    build_mcp_tools,
    execute_agy_tool,
    reset_swarm_directory,
    resolve_runtime_paths,
)
from pt_swarm.dsh_backend import parse_cordis_patch_models, resolve_dsh_route
from pt_swarm.model_selection import FULL_SELECTOR, MINI_SELECTOR


SAMPLE_PATCH_YML = """\
- id: llm-pi-ai
  config:
    providers:
      opencode-go:
        displayName: OpenCode Go
        apiKeyEnv: OPENCODE_GO_API_KEY
        api: openai-completions
        baseURL: https://opencode.ai/inference/go/openai/v1
        models:
          - id: deepseek-v4.1-flash
            name: DeepSeek V4.1 Flash
            reasoningEfforts:
              low: low
              high: high
          - id: kimi-k2.7-code
            name: Kimi K2.7 Code
            reasoningEfforts: false
      custom-openai:
        displayName: Custom Gateway
        models:
          - id: my-coder-v1
            name: My Coder V1
"""


class TestDshModelDiscoveryAndRouting(unittest.TestCase):
    def test_parses_multiple_providers_from_cordis_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            patch_file = Path(tmp) / "cordis.patch.yml"
            patch_file.write_text(SAMPLE_PATCH_YML, encoding="utf-8")
            models = parse_cordis_patch_models(patch_file)

        names = [m["name"] for m in models]
        self.assertEqual(
            names,
            [
                "opencode-go/deepseek-v4.1-flash",
                "opencode-go/kimi-k2.7-code",
                "custom-openai/my-coder-v1",
            ],
        )
        self.assertEqual(
            models[0]["selectable"],
            [
                "opencode-go/deepseek-v4.1-flash(low)",
                "opencode-go/deepseek-v4.1-flash(high)",
            ],
        )
        self.assertEqual(models[1]["selectable"], [])

    def test_resolves_aliases_and_explicit_routes(self):
        val, eff = resolve_dsh_route("flash")
        self.assertEqual(json.loads(val), ["opencode-go", "deepseek-v4.1-flash"])
        self.assertEqual(eff, "low")

        val_full, eff_full = resolve_dsh_route(FULL_SELECTOR)
        self.assertEqual(json.loads(val_full), ["opencode-go", "glm-5.3"])
        self.assertIsNone(eff_full)

        val_mini, eff_mini = resolve_dsh_route(MINI_SELECTOR)
        self.assertEqual(json.loads(val_mini), ["opencode-go", "deepseek-v4.1-flash"])
        self.assertEqual(eff_mini, "low")

        val_custom, eff_custom = resolve_dsh_route("custom-openai/my-coder-v1(high)")
        self.assertEqual(json.loads(val_custom), ["custom-openai", "my-coder-v1"])
        self.assertEqual(eff_custom, "high")

    def test_matches_bare_model_against_live_acp_catalog(self):
        catalog = [
            {
                "id": "model",
                "options": [
                    {
                        "group": "opencode-go-anthropic",
                        "options": [
                            {"value": '["opencode-go-anthropic","qwen3.8-max"]', "name": "Qwen3.8 Max"}
                        ],
                    }
                ],
            }
        ]
        val, eff = resolve_dsh_route("qwen3.8-max", catalog)
        self.assertEqual(json.loads(val), ["opencode-go-anthropic", "qwen3.8-max"])
        self.assertIsNone(eff)


class TestAntigravityMcpServerSurface(unittest.TestCase):
    def test_coordinator_vs_worker_mode_tools(self):
        coord_tools = [t["name"] for t in build_mcp_tools(worker_mode=False)]
        worker_tools = [t["name"] for t in build_mcp_tools(worker_mode=True)]
        self.assertEqual(coord_tools, ["dswarm", "dswarm_post", "dswarm_read", "dswarm_wait"])
        self.assertEqual(worker_tools, ["dswarm", "dswarm_post", "dswarm_read"])

    def test_workspace_pointer_and_reset_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "proj"
            project_dir.mkdir()
            state_file = Path(tmp) / "active_swarm.json"

            with patch("pt_swarm.agy_server.WorkerProcessManager.kill_all", return_value=None):
                res_title = execute_agy_tool(
                    "dswarm",
                    {"action": "title", "title": "First Run", "cwd": str(project_dir), "reset": True},
                    state_file=state_file,
                )
                self.assertEqual(res_title["status"], "titled")
                self.assertTrue(state_file.is_file())

                post_res = execute_agy_tool(
                    "dswarm_post",
                    {"text": "@all initial broadcast"},
                    state_file=state_file,
                )
                self.assertEqual(post_res["seq"], 1)

                # Reset archives old board and restarts sequence from #1
                execute_agy_tool(
                    "dswarm",
                    {"action": "title", "title": "Second Run", "reset": True},
                    state_file=state_file,
                )
                post_after_reset = execute_agy_tool(
                    "dswarm_post",
                    {"text": "@all fresh start"},
                    state_file=state_file,
                )
                self.assertEqual(post_after_reset["seq"], 1)
                archives = list((project_dir / ".swarm" / "archive").glob("*"))
                self.assertEqual(len(archives), 1)

    def test_stdio_mcp_initialize_and_tools_list(self):
        srv = StdioMcpServer(caller="coordinator", worker_mode=False)
        out = io.StringIO()
        inp = io.StringIO(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            + "\n"
        )
        with patch("sys.stdin", inp), patch("sys.stdout", out):
            srv.serve_forever()

        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "agy-dsh-swarm")
        self.assertEqual(len(lines[1]["result"]["tools"]), 4)


if __name__ == "__main__":
    unittest.main()

import ast
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
tree = ast.parse((ROOT / "feishu-bot.py").read_text(encoding="utf-8"))
function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "proxy_status")
namespace = {"os": os, "CC_CONFIG_PATH": None, "clash_manager": Mock(), "ClashError": RuntimeError,
             "proxy_helper": lambda: "/fixture/helper", "run_shell": Mock()}
exec(compile(ast.Module(body=[function], type_ignores=[]), "feishu-bot.py", "exec"), namespace)
bot = SimpleNamespace(**namespace)


class StatusTests(unittest.TestCase):
    def test_counts_structured_agents_without_shell_output(self):
        config = '''[[projects]]
name="codex"
[projects.agent]
type="codex"
[projects.agent.options.env]
HTTP_PROXY="http://127.0.0.1:7890"
HTTPS_PROXY="http://127.0.0.1:7890"
ALL_PROXY="socks5://127.0.0.1:7891"
NO_PROXY="localhost"
[[projects]]
name="claude"
[projects.agent]
type="claudecode"
[[projects]]
name="ignored"
[projects.agent]
type="other"
'''
        path = Mock()
        path.read_text.return_value = config
        namespace["CC_CONFIG_PATH"] = path
        with patch.object(bot, "CC_CONFIG_PATH", path), patch.object(bot, "run_shell") as shell, \
             patch.object(bot.clash_manager, "api", return_value={}), patch.object(bot.os.path, "isfile", return_value=True):
            state = bot.proxy_status()
        self.assertEqual((state["attached"], state["total"]), (1, 2))
        self.assertTrue(state["mihomo_running"])
        self.assertEqual(state["error"], "")
        shell.assert_not_called()

    def test_unreadable_config_is_an_error_not_zero_agents(self):
        path = Mock()
        path.read_text.side_effect = OSError("private-detail")
        namespace["CC_CONFIG_PATH"] = path
        with patch.object(bot, "CC_CONFIG_PATH", path), patch.object(bot.clash_manager, "api", return_value={}), \
             patch.object(bot.os.path, "isfile", return_value=True):
            state = bot.proxy_status()
        self.assertTrue(state["error"])
        self.assertFalse(state["enabled"])
        self.assertNotIn("private-detail", state["error"])


if __name__ == "__main__":
    unittest.main()

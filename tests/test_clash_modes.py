from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
if (ROOT / "deploy/clash_manager.py").is_file():
    sys.path.insert(0, str(ROOT / "deploy"))
elif (ROOT / "clash_manager.py").is_file():
    sys.path.insert(0, str(ROOT))

from clash_cards import ClashConsole, home_card  # noqa: E402
from clash_manager import ApiUnavailable, ClashError, ClashManager  # noqa: E402


class ModeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.manager = ClashManager(Path(self.directory.name).resolve())
        self.manager.api = Mock()

    def test_mode_allowlist_is_checked_before_api_or_files(self):
        for value in (None, [], "GLOBAL", "rule;reboot", ""):
            with self.subTest(value=value), self.assertRaises(ClashError):
                self.manager.set_mode(value)
        self.manager.api.assert_not_called()
        self.assertFalse(self.manager.state_dir.exists())

    def test_mode_switch_verifies_the_core_readback(self):
        self.manager.api.side_effect = [{"mode": "rule"}, {}, {"mode": "global"}]
        self.assertEqual(self.manager.set_mode("global"), "global")
        self.assertEqual(self.manager.api.call_args_list[1].args, ("/configs", "PATCH", {"mode": "global"}))
        self.manager.api.side_effect = [{"mode": "global"}, {}, {"mode": "global"}]
        with self.assertRaisesRegex(ClashError, "尚未确认"):
            self.manager.set_mode("direct")

    def test_offline_mode_switch_does_not_start_or_patch_core(self):
        self.manager.api.side_effect = ApiUnavailable("offline")
        with self.assertRaisesRegex(ClashError, "先开启"):
            self.manager.set_mode("rule")
        self.manager.api.assert_called_once_with("/configs", timeout=2)

    def test_invalid_mode_readback_is_never_assumed_rule(self):
        for response in ({}, [], {"mode": None}, {"mode": "unexpected"}):
            self.manager.api.return_value = response
            with self.assertRaises(ClashError):
                self.manager.mode()

    def test_reload_preserves_global_in_one_reload_request(self):
        path = self.manager.root / "effective.yaml"
        path.write_text("mode: rule\nrules: []\n", encoding="utf-8")
        self.manager.api.side_effect = [{"mode": "global"}, {}]
        self.manager._reload(path)
        self.assertEqual(len(self.manager.api.call_args_list), 2)
        args = self.manager.api.call_args.args
        self.assertEqual(args[:2], ("/configs?force=true", "PUT"))
        self.assertEqual(yaml.safe_load(args[2]["payload"])["mode"], "global")
        self.assertEqual(yaml.safe_load(path.read_bytes())["mode"], "rule")

    def test_global_selector_uses_the_same_membership_and_readback_checks(self):
        proxies = {"GLOBAL": {"type": "Selector", "all": ["DIRECT", "Node"], "now": "DIRECT"}}
        updated = {"GLOBAL": dict(proxies["GLOBAL"], now="Node")}
        with patch.object(self.manager, "proxies", side_effect=[proxies, updated]):
            self.manager.select("GLOBAL", "Node")
        self.manager.api.assert_called_once_with("/proxies/GLOBAL", "PUT", {"name": "Node"})
        with patch.object(self.manager, "proxies", return_value=proxies), self.assertRaises(ClashError):
            self.manager.select("GLOBAL", "missing")

    def test_mode_text_and_callbacks_share_the_verified_path(self):
        self.manager.set_mode = Mock(return_value="direct")
        home = Mock(return_value={"card": True})
        console = ClashConsole(self.manager, home, Mock())
        self.assertEqual(console.text_action(["mode", "direct"]), {"a": "clash:mode", "s": "direct"})
        self.assertEqual(console.text_action(["模式", "直连"]), {"a": "clash:mode", "s": "direct"})
        self.assertEqual(console.text_action(["mode", "direct", "extra"]), {"a": "clash:help"})
        console.render({"a": "clash:mode", "s": "direct"})
        self.manager.set_mode.assert_called_once_with("direct")
        self.assertIn("已回读确认", home.call_args.args[0])

    def test_failed_mode_action_does_not_render_a_success_card(self):
        self.manager.set_mode = Mock(side_effect=ClashError("unconfirmed"))
        home = Mock()
        console = ClashConsole(self.manager, home, Mock())
        with self.assertRaises(ClashError):
            console.render({"a": "clash:mode", "s": "global"})
        home.assert_not_called()

    def test_on_in_direct_mode_does_not_claim_proxy_routing(self):
        self.manager.reconcile = Mock()
        self.manager.mode = Mock(return_value="direct")
        home = Mock()
        console = ClashConsole(self.manager, home, Mock(return_value=(True, "代理已开启")))
        console.render({"a": "clash:proxy", "s": "on"})
        self.assertIn("请求全部直连", home.call_args.args[0])
        self.assertNotIn("代理已开启", home.call_args.args[0])

    def test_failed_proxy_action_does_not_reconcile_or_claim_success(self):
        self.manager.reconcile = Mock()
        home = Mock()
        console = ClashConsole(self.manager, home, Mock(return_value=(False, "failed")))
        with self.assertRaises(ClashError):
            console.render({"a": "clash:proxy", "s": "on"})
        self.manager.reconcile.assert_not_called()
        home.assert_not_called()

    def test_home_cannot_claim_enabled_when_mode_read_fails_or_agents_partial(self):
        manager = Mock(last_sync_error="")
        manager.mode.side_effect = ClashError("unavailable")
        state = {"mihomo_running": True, "attached": 13, "total": 13}
        view = home_card(manager, state, "fixture")
        text = view["body"]["elements"][0]["content"]
        self.assertNotIn("代理已开启", text)
        self.assertIn("读取失败", text)
        manager.mode.side_effect = None
        manager.mode.return_value = "rule"
        manager.proxies.return_value = {}
        view = home_card(manager, dict(state, attached=12), "fixture")
        self.assertIn("部分接入", view["body"]["elements"][0]["content"])

    def test_readonly_and_stopped_home_disable_mode_actions(self):
        manager = Mock(last_sync_error="")
        state = {"mihomo_running": False, "attached": 0, "total": 13}
        view = home_card(manager, state, "fixture")
        manager.mode.assert_not_called()
        manager.proxies.assert_not_called()
        self.assertIn("已关闭", json.dumps(view, ensure_ascii=False))

        def buttons(value):
            if isinstance(value, dict):
                if value.get("tag") == "button":
                    yield value
                for item in value.values():
                    yield from buttons(item)
            elif isinstance(value, list):
                for item in value:
                    yield from buttons(item)

        modes = [item for item in buttons(view) if item["behaviors"][0]["value"]["a"] == "clash:mode"]
        self.assertEqual(len(modes), 3)
        self.assertTrue(all(item.get("disabled") for item in modes))
        manager.mode.return_value = "direct"
        manager.proxies.return_value = {}
        view = home_card(manager, {"mihomo_running": True}, "local", local=True, allow_control=False)
        self.assertNotIn("agent 接入", json.dumps(view, ensure_ascii=False))
        for item in buttons(view):
            if item["behaviors"][0]["value"]["a"] in {"clash:mode", "clash:proxy"}:
                self.assertTrue(item.get("disabled"))


if __name__ == "__main__":
    unittest.main()

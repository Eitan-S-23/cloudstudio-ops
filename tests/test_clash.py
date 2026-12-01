"""Offline checks. Run with python -B tests/test_clash.py; all artifacts stay in .cache."""

import copy
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml
from clash_manager import ApiUnavailable, ClashError, ClashManager, StaleState, domain_value
from clash_cards import ClashConsole


BASE = {
    "mixed-port": 17890, "external-controller": "127.0.0.1:19090", "secret": "fixture-secret",
    "mode": "rule", "profile": {"store-fake-ip": True},
    "proxies": [{"name": "Node A", "type": "ss", "server": "192.0.2.1", "port": 443,
                 "cipher": "aes-128-gcm", "password": "fixture-password"}],
    "proxy-groups": [{"name": "Proxy", "type": "select", "proxies": ["Node A", "DIRECT"],
                      "filter": ".*", "icon": "https://example.invalid/icon.png"}],
    "rules": ["DOMAIN,original.example,DIRECT", "MATCH,Proxy"],
}


class TestManager(ClashManager):
    def __init__(self, root, api="http://127.0.0.1:9090"):
        super().__init__(root, api)
        self.online = True
        self.fail_validate = False
        self.fail_reload = 0
        self.reloads = []
        self.identity = (("123", "99"),)

    def _engine_identity(self):
        return self.identity

    def _running(self):
        return self.online

    def _validate_file(self, path):
        yaml.safe_load(path.read_bytes())
        if self.fail_validate:
            raise ClashError("validation fixture failure")

    def _reload(self, path):
        self.reloads.append((path, path.read_bytes()))
        if self.fail_reload:
            self.fail_reload -= 1
            raise ClashError("reload fixture failure")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / ".cache" / "clash-tests")
        self.root = Path(self.temp.name)
        self.source = self.root / "config.yaml"
        self.source.write_text(yaml.safe_dump(BASE, allow_unicode=True), encoding="utf-8")
        self.manager = TestManager(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def change(self, action, payload=None):
        return self.manager.change(action, payload or {}, self.manager.snapshot()["revision"])

    def add_rule(self, value="example.com", target="DIRECT", kind="DOMAIN-SUFFIX"):
        return self.change("rule-save", {"kind": kind, "value": value, "target": target})

    def effective(self):
        return yaml.safe_load(self.manager.effective.read_bytes())


class CoreTests(Fixture):
    def test_connections_accepts_null_from_older_core(self):
        with patch.object(self.manager, "api", return_value={"connections": None}):
            self.assertEqual(self.manager.connections(), [])
        with patch.object(self.manager, "api", return_value={"connections": [{"metadata": None, "chains": None}]}):
            self.assertEqual(self.manager.connections(), [{"host": "", "rule": "", "payload": "", "chains": []}])

    def test_rule_precedence_source_preservation_and_restart(self):
        original = self.source.read_bytes()
        self.add_rule("Example.COM.")
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(self.effective()["rules"], ["DOMAIN-SUFFIX,example.com,DIRECT", *BASE["rules"]])
        self.assertEqual(self.effective()["secret"], "fixture-secret")
        self.assertEqual(self.effective()["profile"], {"store-fake-ip": True, "store-selected": True})
        restored = TestManager(self.root)
        self.assertEqual(restored.snapshot()["state"]["policy"]["rules"][0]["value"], "example.com")
        restored.reconcile()
        self.assertEqual(len(restored.reloads), 1)

    def test_edit_order_delete_and_undo(self):
        self.add_rule("first.example")
        first = self.manager.snapshot()["state"]["policy"]["rules"][0]["id"]
        self.add_rule("second.example")
        self.change("rule-move", {"id": first, "direction": -1})
        self.change("rule-save", {"id": first, "kind": "DOMAIN-KEYWORD", "value": "key", "target": "Proxy"})
        self.assertEqual(self.effective()["rules"][0], "DOMAIN-KEYWORD,key,Proxy")
        self.change("rule-delete", {"id": first})
        self.change("rollback")
        self.assertEqual(self.effective()["rules"][0], "DOMAIN-KEYWORD,key,Proxy")

    def test_stale_revision_rejected_and_history_bounded(self):
        revision = self.manager.snapshot()["revision"]
        for i in range(12):
            self.add_rule(f"r{i}.example")
        self.assertEqual(len(self.manager.snapshot()["state"]["history"]), 10)
        with self.assertRaises(StaleState):
            self.manager.change("rollback", {}, revision)

    def test_validation_failure_leaves_files_and_runtime(self):
        self.add_rule()
        previous = (self.manager.state_file.read_bytes(), self.manager.effective.read_bytes())
        count = len(self.manager.reloads)
        self.manager.fail_validate = True
        with self.assertRaises(ClashError):
            self.add_rule("bad.example")
        self.assertEqual(previous, (self.manager.state_file.read_bytes(), self.manager.effective.read_bytes()))
        self.assertEqual(len(self.manager.reloads), count)
        self.assertFalse((self.manager.state_dir / "candidate.yaml").exists())

    def test_reload_failure_restores_effective_and_state(self):
        self.add_rule()
        previous = (self.manager.state_file.read_bytes(), self.manager.effective.read_bytes())
        self.manager.fail_reload = 1
        with self.assertRaisesRegex(ClashError, "已恢复"):
            self.add_rule("bad.example")
        self.assertEqual(previous, (self.manager.state_file.read_bytes(), self.manager.effective.read_bytes()))
        self.assertEqual(self.manager.reloads[-1][1], previous[1])

    def test_first_reload_failure_restores_base(self):
        self.manager.fail_reload = 1
        with self.assertRaises(ClashError):
            self.add_rule()
        self.assertFalse(self.manager.state_file.exists())
        self.assertFalse(self.manager.effective.exists())
        self.assertEqual(self.manager.reloads[-1][0], self.source)

    def test_state_commit_failure_restores_runtime(self):
        self.add_rule()
        previous = self.manager.state_file.read_bytes()
        write = self.manager._write

        def fail_state(path, data):
            if path == self.manager.state_file:
                raise OSError("fixture disk full")
            return write(path, data)

        with patch.object(self.manager, "_write", side_effect=fail_state), self.assertRaises(ClashError):
            self.add_rule("bad.example")
        self.assertEqual(self.manager.state_file.read_bytes(), previous)
        self.assertNotIn(b"bad.example", self.manager.reloads[-1][1])

    def test_failed_rollback_reports_unconfirmed_runtime(self):
        self.add_rule()
        self.manager.fail_reload = 2
        with self.assertRaisesRegex(ClashError, "回滚未确认"):
            self.add_rule("bad.example")

    def test_subscription_updates_and_engine_restart_reconcile(self):
        self.add_rule()
        count = len(self.manager.reloads)
        self.manager.reconcile()
        self.assertEqual(count, len(self.manager.reloads))
        base = copy.deepcopy(BASE)
        base["rules"].insert(0, "DOMAIN,new.example,DIRECT")
        self.source.write_text(yaml.safe_dump(base), encoding="utf-8")
        self.manager.reconcile()
        self.assertEqual(self.effective()["rules"][:2], ["DOMAIN-SUFFIX,example.com,DIRECT", "DOMAIN,new.example,DIRECT"])
        self.manager.identity = (("124", "101"),)
        self.manager.reconcile()
        self.assertEqual(len(self.manager.reloads), count + 2)

    def test_offline_save_applies_on_start(self):
        self.manager.online = False
        self.assertIn("启动后", self.add_rule())
        self.assertFalse(self.manager.reloads)
        self.manager.online = True
        self.manager.reconcile()
        self.assertEqual(len(self.manager.reloads), 1)

    def test_unresponsive_live_engine_is_not_offline(self):
        with patch.object(self.manager, "api", side_effect=ApiUnavailable("timeout")):
            with self.assertRaisesRegex(ClashError, "仍在运行"):
                ClashManager._running(self.manager)
            self.manager.identity = ()
            self.assertFalse(ClashManager._running(self.manager))
        with patch.object(self.manager, "api", side_effect=ClashError("认证失败")), self.assertRaises(ClashError):
            ClashManager._running(self.manager)

    def test_group_creation_preserves_options_and_cycles_rejected(self):
        self.change("group-save", {"name": "Proxy", "original": "Proxy", "type": "url-test", "proxies": ["Node A", "DIRECT"]})
        group = self.effective()["proxy-groups"][0]
        self.assertEqual(group["filter"], ".*")
        self.assertEqual(group["icon"], BASE["proxy-groups"][0]["icon"])
        self.assertEqual(group["interval"], 300)
        self.change("group-save", {"name": "Custom", "type": "select", "proxies": ["Proxy"]})
        with self.assertRaisesRegex(ClashError, "循环"):
            self.change("group-save", {"name": "Proxy", "original": "Proxy", "type": "select", "proxies": ["Custom"]})
        self.add_rule(target="Custom")
        with self.assertRaisesRegex(ClashError, "目标不存在"):
            self.change("group-delete", {"name": "Custom"})
        self.change("group-delete", {"name": "Proxy"})
        self.assertEqual(self.effective()["proxy-groups"][0], BASE["proxy-groups"][0])

    def test_domain_and_member_validation(self):
        self.assertEqual(domain_value("DOMAIN", "例子.中国"), "xn--fsqu00a.xn--fiqs8s")
        for domain in ("https://example.com", "*.example.com", "a,b", "example.com/path", "-bad.example", ""):
            with self.subTest(domain=domain), self.assertRaises(ClashError):
                self.add_rule(domain)
        with self.assertRaises(ClashError):
            self.change("group-save", {"name": "DIRECT", "type": "select", "proxies": ["Proxy"]})
        with self.assertRaises(ClashError):
            self.change("group-save", {"name": "Invalid", "type": "select", "proxies": ["missing"]})

    def test_corrupt_state_fails_closed(self):
        self.manager.state_dir.mkdir()
        self.manager.state_file.write_text('{"version":1,"policy":{},"history":[]}', encoding="utf-8")
        with self.assertRaises(ClashError):
            self.manager.snapshot()

    def test_source_change_during_validation_rejected(self):
        def replace_source(path):
            self.source.write_bytes(self.source.read_bytes() + b"\n# external change\n")
        with patch.object(self.manager, "_validate_file", side_effect=replace_source), self.assertRaises(StaleState):
            self.add_rule()
        self.assertFalse(self.manager.reloads)

    def test_paths_cannot_escape(self):
        with self.assertRaises(ClashError):
            self.manager._path(self.root.parent / "escape.json")
        target = self.root / "target.yaml"
        target.write_text("{}", encoding="utf-8")
        link = self.root / "link.yaml"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("OS does not permit test symlinks")
        with self.assertRaises(ClashError):
            self.manager._path(link)


class CardTests(Fixture):
    def setUp(self):
        super().setUp()
        self.console = ClashConsole(self.manager, lambda note="": {"home": note}, lambda action: (True, action))

    def test_form_submit_roundtrip_and_member_modes(self):
        view = self.console.rule_form()
        form = next(e for e in view["body"]["elements"] if e["tag"] == "form")
        button = form["elements"][-1]
        self.assertEqual(button["form_action_type"], "submit")
        value = button["behaviors"][0]["value"]
        self.console.render(value, {"kind": "DOMAIN", "value": "test.example", "target": "Proxy"})
        self.assertEqual(self.effective()["rules"][0], "DOMAIN,test.example,Proxy")
        with self.assertRaises(StaleState):
            self.console.render(value, {"kind": "DOMAIN", "value": "other.example", "target": "Proxy"})
        self.console.render({"a": "clash:group-save", "g": "Proxy", "rev": self.manager.snapshot()["revision"]},
                            {"name": "Proxy", "type": "select", "mode": "remove", "proxies": "Node A", "use": ""})
        self.assertEqual(self.effective()["proxy-groups"][0]["proxies"], ["DIRECT"])

    def test_pagination_escapes_labels_and_no_repeated_probes(self):
        proxies = {"Proxy": {"all": [f"node{i}" for i in range(29)], "now": "node0", "type": "Selector"}}
        proxies.update({f"node{i}": {"history": [{"delay": i + 1, "time": "fixture"}]} for i in range(29)})
        with patch.object(self.manager, "proxies", return_value=proxies) as calls:
            view = self.console.nodes("Proxy", 2)
        self.assertEqual(calls.call_count, 1)
        self.assertIn("2/3", view["header"]["subtitle"]["content"])
        raw = json.dumps(view, ensure_ascii=False)
        self.assertIn("node12", raw)
        self.assertNotIn('"node0"', raw)
        self.assertNotIn("fixture-secret", raw)
        self.assertNotIn("fixture-password", raw)

    def test_background_ack_is_fast_busy_and_deduplicated(self):
        entered, release, replied = threading.Event(), threading.Event(), threading.Event()
        calls = []
        def render(value, fields):
            calls.append(value)
            entered.set()
            release.wait(2)
            return {"ok": True}
        with patch.object(self.console, "render", side_effect=render):
            start = time.monotonic()
            self.console.start({"a": "clash:rules"}, {}, lambda card: replied.set(), "event1")
            self.assertLess(time.monotonic() - start, 0.5)
            self.assertTrue(entered.wait(1))
            self.assertIn("已接收", self.console.start({}, {}, lambda c: None, "event1"))
            self.assertIn("进行中", self.console.start({}, {}, lambda c: None, "event2"))
            release.set()
            self.assertTrue(replied.wait(1))
            self.assertEqual(len(calls), 1)

    def test_confirmation_has_no_write_until_submission(self):
        self.add_rule()
        revision = self.manager.snapshot()["revision"]
        view = self.console.render({"a": "clash:confirm-rollback"})
        self.assertEqual(self.manager.snapshot()["revision"], revision)
        self.assertIn("clash:rollback", json.dumps(view))

    def test_rule_form_can_repair_removed_subscription_target(self):
        self.add_rule(target="Proxy")
        rule_id = self.manager.snapshot()["state"]["policy"]["rules"][0]["id"]
        base = copy.deepcopy(BASE)
        base["proxy-groups"] = []
        base["rules"] = ["MATCH,DIRECT"]
        self.source.write_text(yaml.safe_dump(base), encoding="utf-8")
        view = self.console.rule_form(rule_id)
        form = next(e for e in view["body"]["elements"] if e["tag"] == "form")
        target = next(e for e in form["elements"] if e.get("name") == "target")
        self.assertEqual(target["initial_option"], "DIRECT")
        self.assertIn("已不存在", json.dumps(view, ensure_ascii=False))


class HttpTests(Fixture):
    def test_authenticated_api_selection_and_bounded_delay(self):
        records, active = [], [0, 0]
        selected = ["DIRECT"]
        lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.handle_request()

            def do_PUT(self):
                self.handle_request()

            def handle_request(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
                records.append((self.path, self.headers.get("Authorization"), body))
                if self.headers.get("Authorization") != "Bearer fixture-secret":
                    self.send_response(401)
                    self.end_headers()
                    return
                payload = {}
                if self.path == "/proxies":
                    proxies = {f"node{i}": {"type": "Shadowsocks"} for i in range(13)}
                    proxies["Proxy"] = {"type": "Selector", "now": selected[0], "all": ["node0", "DIRECT"]}
                    payload = {"proxies": proxies}
                elif self.path == "/proxies/Proxy":
                    selected[0] = body["name"]
                elif "/delay?" in self.path:
                    with lock:
                        active[0] += 1
                        active[1] = max(active)
                    time.sleep(0.02)
                    with lock:
                        active[0] -= 1
                    payload = {"delay": 42}
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            manager = ClashManager(self.root, f"http://127.0.0.1:{server.server_port}")
            with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
                manager.select("Proxy", "node0")
                result = manager.measure([f"node{i}" for i in range(12)])
            self.assertEqual(selected[0], "node0")
            self.assertEqual(len(result), 12)
            self.assertEqual(result["node0"]["delay"], 42)
            self.assertLessEqual(active[1], 3)
            self.assertTrue(all(record[1] == "Bearer fixture-secret" for record in records))
            with self.assertRaises(ClashError):
                manager.measure([f"node{i}" for i in range(13)])
            with self.assertRaises(ClashError):
                manager.select("Proxy", "missing")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


class BotIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("butler", ROOT / "feishu-bot.py")
        cls.bot = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.bot)

    @classmethod
    def tearDownClass(cls):
        # The installed SDK creates a global event loop at import time.
        import lark_oapi.ws.client
        lark_oapi.ws.client.loop.close()

    def event(self, owner="owner", action="clash:rule-save"):
        return self.bot.P2CardActionTrigger({"schema": "2.0", "header": {"event_id": "fixture-event"}, "event": {
            "operator": {"open_id": owner}, "context": {"open_message_id": "fixture-message"},
            "action": {"value": {"a": action, "rev": "fixture-revision"}, "tag": "button",
                       "option": "DIRECT", "form_value": {"kind": "DOMAIN", "value": "example.com", "target": "DIRECT"}}}})

    def test_owner_before_dispatch_and_form_before_dropdown(self):
        handler = self.bot.make_card_action_handler({"owner_open_id": "owner"}, object())
        with patch.object(self.bot.clash_console, "start", return_value="accepted") as start:
            response = handler(self.event(owner="intruder"))
            self.assertEqual(response.toast.type, "error")
            start.assert_not_called()
            response = handler(self.event())
            self.assertEqual(response.toast.content, "accepted")
            self.assertEqual(start.call_args.args[1]["value"], "example.com")
            self.assertEqual(start.call_args.args[3], "fixture-event")

    def test_legacy_clash_callbacks_use_background_path(self):
        handler = self.bot.make_card_action_handler({"owner_open_id": "owner"}, object())
        for action in ("b", "g", "p", "n", "x"):
            with patch.object(self.bot.clash_console, "start", return_value="accepted") as start:
                handler(self.event(action=action))
                self.assertTrue(start.call_args.args[0]["a"].startswith("clash:"))

    def test_clash_unknown_subcommands_never_reach_shell(self):
        for command in ("clash rules", "/clash groups", "clash rm -rf /", "proxy status", "节点 test"):
            self.assertEqual(self.bot.route_command(command)[0], "clash")
        self.assertEqual(self.bot.route_command("/provider list")[0], "cc")
        self.assertEqual(self.bot.route_command("/model list")[0], "cc")


if __name__ == "__main__":
    # Preflight the only test output root before mkdir/tempfile writes.
    cache = ROOT / ".cache" / "clash-tests"
    if ROOT.resolve() != ROOT or not cache.resolve().is_relative_to(ROOT):
        raise RuntimeError("test output path escapes repository")
    for path in (ROOT / ".cache", cache):
        if path.exists() and (path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 1024):
            raise RuntimeError("test output path is a reparse point")
    cache.mkdir(parents=True, exist_ok=True)
    for name in ("TMP", "TEMP", "TMPDIR"):
        os.environ[name] = str(cache)
    tempfile.tempdir = str(cache)
    unittest.main(verbosity=2)

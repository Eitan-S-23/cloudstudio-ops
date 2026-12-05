import importlib.util
import json
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("transfer_bot", ROOT / "feishu-bot.py")
bot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bot)


class TransferAdapterTests(unittest.TestCase):
    def test_clash_callback_patches_original_and_failed_patch_does_not_reply(self):
        client = Mock()
        client.im.v1.message.patch.return_value.success.return_value = True
        handler = bot.make_card_action_handler({"owner_open_id": "ou_owner"}, client)
        data = NS(header=NS(event_id="evt_update"), event=NS(
            operator=NS(open_id="ou_owner"), context=NS(open_message_id="om_card", open_chat_id="oc_private"),
            action=NS(value={"a": "clash:measure", "g": "Group", "p": 2}, form_value={}, option=""),
        ))
        with patch.object(bot.clash_console, "start", return_value="accepted") as start:
            response = handler(data)
            self.assertIsNone(response.card)
            deliver = start.call_args.args[2]
            deliver({"body": {"elements": []}})
            request = client.im.v1.message.patch.call_args.args[0]
            self.assertEqual(request.message_id, "om_card")
            self.assertEqual(json.loads(request.request_body.content), {"body": {"elements": []}})
            client.im.v1.message.patch.return_value.success.return_value = False
            client.im.v1.message.patch.return_value.code = 230002
            deliver({"body": {"elements": []}})
            client.im.v1.message.patch.side_effect = TimeoutError()
            deliver({"body": {"elements": []}})
        self.assertEqual(client.im.v1.message.patch.call_count, 3)
        client.im.v1.message.reply.assert_not_called()

    def test_text_command_preserves_private_context(self):
        with patch.object(bot.clash_console, "start", return_value="已接收，完成后会在此回复。") as start:
            bot.handle_clash_text_command(Mock(), "om_msg", ["import"], "ou_owner", "oc_private")
        self.assertEqual(start.call_args.args[0]["a"], "clash:transfer-import")
        self.assertEqual(start.call_args.kwargs["owner"], ("ou_owner", "oc_private"))
        self.assertTrue(callable(start.call_args.kwargs["send_file"]))

    def test_card_owner_gate_and_context_survive_form_routing(self):
        handler = bot.make_card_action_handler({"owner_open_id": "ou_owner"}, Mock())
        data = NS(header=NS(event_id="evt"), event=NS(
            operator=NS(open_id="ou_other"), context=NS(open_message_id="om_msg", open_chat_id="oc_private"),
            action=NS(value={"a": "clash:transfer-paste"}, form_value={"content": "rules: []"}, option=""),
        ))
        with patch.object(bot.clash_console, "start", return_value="accepted") as start:
            handler(data)
            start.assert_not_called()
            data.event.operator.open_id = "ou_owner"
            handler(data)
        self.assertEqual(start.call_args.kwargs["owner"], ("ou_owner", "oc_private"))
        self.assertEqual(start.call_args.args[1], {"content": "rules: []"})

    def message_handler(self):
        registry = Mock()
        registry.register_p2_im_message_receive_v1.return_value = registry
        registry.register_p2_card_action_trigger.return_value = registry
        config = {"app_id": "cli_test", "app_secret": "fixture", "owner_open_id": "ou_owner"}
        with patch.object(bot, "load_config", return_value=config), \
                patch.object(bot.lark.Client, "builder"), patch.object(bot.lark.ws, "Client"), \
                patch.object(bot.lark.EventDispatcherHandler, "builder", return_value=registry), \
                patch.object(bot.clash_manager, "start_reconcile"), patch.object(bot, "install_card_frame_patch"), \
                patch.object(bot.threading, "Thread"), patch("builtins.print"):
            bot.main()
        return registry.register_p2_im_message_receive_v1.call_args.args[0]

    def test_file_events_require_owner_and_private_chat_before_download(self):
        callback = self.message_handler()
        bot.seen_events.clear()
        message = NS(message_type="file", message_id="om_file", chat_id="oc_private", chat_type="p2p",
                     create_time=str(int(time.time() * 1000)),
                     content=json.dumps({"file_name": "rules.yaml", "file_key": "file_one"}))
        data = NS(header=None, event=NS(message=message,
                  sender=NS(sender_type="user", sender_id=NS(open_id="ou_other"))))
        with patch.object(bot, "handle_clash_file") as receive, patch.object(bot, "save_config") as save:
            callback(data)
            receive.assert_not_called()
            data.event.sender.sender_id.open_id = "ou_owner"
            message.chat_type = "group"
            callback(data)
            receive.assert_not_called()
            message.chat_type = "p2p"
            callback(data)
            self.assertEqual(receive.call_args.args[2], ("ou_owner", "oc_private"))
            save.assert_not_called()

    def test_attachment_is_sent_as_file_and_failure_is_visible(self):
        with patch.object(bot, "RuleFiles") as files, patch.object(bot, "_reply", return_value=False) as reply:
            files.return_value.upload.return_value = "file_uploaded"
            _, send, _ = bot.clash_delivery(Mock(), "om_msg")
            self.assertFalse(send("clash-domain-rules.yaml", b"rules: []"))
            reply.assert_called_once()
            self.assertEqual(reply.call_args.args[2:], ({"file_key": "file_uploaded"}, "file"))


if __name__ == "__main__":
    unittest.main()

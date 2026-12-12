import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import qq_chat as chat


class DesktopReplyTests(unittest.TestCase):
    def test_first_message_in_empty_chat_and_repeated_greeting(self):
        changes = chat.IncomingChanges()
        for frame, expected in [
            ((), ()),
            (("hi",), ()), (("hi",), ("hi",)),
            (("hi", "hi"), ()), (("hi", "hi"), ("hi",)),
            (("hi", "hi"), ()),
        ]:
            self.assertEqual(changes.observe(frame), expected)

    def test_background_generation_and_late_send(self):
        now = 0
        generation = MagicMock()
        generation.done.side_effect = lambda: now >= 10
        generation.result.return_value = "嗨，我在呢。"
        worker = MagicMock()
        worker.submit.return_value = generation
        attempts = []

        def frames():
            nonlocal now
            for now, foreground, idle, messages in [
                (0, False, 100, ["旧消息"]),
                (2, False, 100, ["旧消息", "hi"]),
                (4, False, 100, ["旧消息", "hi"]),
                (10, False, 100, ["旧消息", "hi"]),
                (95, False, 9000, ["旧消息", "hi"]),
                (96, True, 100, ["旧消息", "hi"]),
                (98, True, 900, ["旧消息", "hi"]),
                (102, True, 900, ["旧消息", "hi"]),
                (105, True, 900, ["旧消息", "hi"]),
            ]:
                yield json.dumps(dict(status="ok", pid=1, handle=2, width=900, height=700,
                                      divider=500, foreground=foreground, idle_ms=idle, messages=messages))

        def send(command, frame, reply):
            attempts.append((now, frame["foreground"], reply))
            return {95: "focus", 98: "draft", 102: "sent"}[now]

        reader = MagicMock()
        reader.stdout = frames()
        with (
            patch.object(chat, "ThreadPoolExecutor") as executor,
            patch.object(chat.subprocess, "Popen") as popen,
            patch.object(chat.time, "monotonic", side_effect=lambda: now),
            patch.object(chat, "send_desktop_reply", side_effect=send),
        ):
            executor.return_value.__enter__.return_value = worker
            popen.return_value.__enter__.return_value = reader
            with self.assertRaisesRegex(ValueError, "文字识别已退出"):
                chat.watch_chat(Path("."), "测试会话", None, send=True)

        worker.submit.assert_called_once_with(chat.generate_desktop_reply, None, (), "hi")
        self.assertEqual(attempts, [(95, False, "嗨，我在呢。"), (98, True, "嗨，我在呢。"), (102, True, "嗨，我在呢。")])

    def test_transient_model_failure_retries_once(self):
        with patch.object(chat, "generate_reply", side_effect=[chat.TemporaryAIError("超时"), "回复"]) as model:
            with patch.object(chat.time, "sleep"):
                self.assertEqual(chat.generate_desktop_reply(None, (), "什么时候"), "回复")
            self.assertEqual(model.call_count, 2)
        with patch.object(chat, "generate_reply", side_effect=chat.ChatError("密钥错误")) as model:
            with self.assertRaisesRegex(chat.ChatError, "密钥错误"):
                chat.generate_desktop_reply(None, (), "什么时候")
            model.assert_called_once()

import argparse
import asyncio
import base64
import json
import logging
import msvcrt
import re
import subprocess
import time
import tomllib
import unicodedata
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

ROOT = Path(__file__).resolve().parent
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
MESSAGE_LIFETIME = 90
LEGACY_REPLY_PREFIX = "【AI自动回复】"
LOG = logging.getLogger("qq_chat")


@dataclass(frozen=True)
class AISettings:
    base_url: str
    model: str
    api_key: str
    style: str

    def validate(self):
        url = urlsplit(self.base_url)
        if not url.hostname or url.scheme not in {"http", "https"}:
            raise ValueError("ai.base_url 需填写有效的 HTTP 或 HTTPS 地址")
        if url.scheme == "http" and url.hostname not in LOCAL_HOSTS:
            raise ValueError("远程 AI 服务需使用 HTTPS")
        if url.username or url.password or url.query or url.fragment:
            raise ValueError("ai.base_url 只需填写服务基础地址")
        if not self.model.strip():
            raise ValueError("请填写 ai.model")
        if url.hostname in {"api.deepseek.com", "api.siliconflow.cn"} and not self.api_key.strip():
            raise ValueError("请在 config.toml 的 ai.api_key 中填写模型服务的 API Key")


@dataclass(frozen=True)
class QQSettings:
    ws_url: str
    token: str
    account: str
    friends: list[str]
    preview: bool

    def validate(self, check_only):
        url = urlsplit(self.ws_url)
        if url.scheme not in {"ws", "wss"} or url.hostname not in LOCAL_HOSTS or url.port is None:
            raise ValueError("qq.ws_url 需指向本机 OneBot WebSocket 的地址和端口")
        if url.username or url.password or url.query or url.fragment:
            raise ValueError("请将 OneBot 令牌单独填写在 qq.token")
        if not self.token.strip() or any(ord(char) < 33 or ord(char) > 126 for char in self.token):
            raise ValueError("qq.token 需填入在 OneBot WebSocket 服务端设置的令牌")
        if not isinstance(self.account, str) or not re.fullmatch(r"[1-9][0-9]{4,11}", self.account):
            raise ValueError('请在 qq.account 中填写自己的 QQ 号，保留引号')
        if not isinstance(self.friends, list) or any(
            not isinstance(friend, str) or not re.fullmatch(r"[1-9][0-9]{4,11}", friend)
            for friend in self.friends
        ):
            raise ValueError('qq.friends 需填写带引号的好友 QQ 号，例如 ["123456789"]')
        if self.account in self.friends or (not check_only and not self.friends):
            raise ValueError("请在 qq.friends 中填入至少一个对方的 QQ 号")
        if type(self.preview) is not bool:
            raise ValueError("qq.preview 需填写 true 或 false")


class ChatError(Exception):
    pass


class TemporaryAIError(ChatError):
    pass


def generate_reply(settings, history, incoming):
    instruction = (
        "你是 QQ 上的 AI 自动回复助手。用对方的语言简短、自然地聊天。"
        "只输出要发给对方的正文，不要冒充账号主人，也不要编造主人的近况或替主人承诺。"
        "涉及本人决定、隐私或付款时，请让对方等本人回复。"
        "正文直接从回复内容开始，省略自动回复标签。\n"
        f"聊天风格：{settings.style}"
    )
    body = {
        "model": settings.model,
        "messages": [
            {"role": "system", "content": instruction},
            *history,
            {"role": "user", "content": incoming[:1500]},
        ],
        "max_tokens": 256,
        "stream": False,
    }
    host = urlsplit(settings.base_url).hostname
    if host == "api.deepseek.com":
        body["thinking"] = {"type": "disabled"}
    elif host == "api.siliconflow.cn" and settings.model == "Qwen/Qwen3.5-4B":
        body["enable_thinking"] = False
    headers = {"Content-Type": "application/json"}
    if settings.api_key:
        headers["Authorization"] = f"Bearer {settings.api_key}"
    request = Request(
        settings.base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
    )
    try:
        with urlopen(request, timeout=20) as response:
            payload = json.loads(response.read(1024 * 1024))
        reply = payload["choices"][0]["message"]["content"]
    except HTTPError as error:
        if error.code == 401:
            raise ChatError("AI 服务认证失败（HTTP 401），请确认 api_key 有效且与 base_url 属于同一服务商") from error
        if error.code in {408, 429, 500, 502, 503, 504}:
            raise TemporaryAIError(f"AI 服务暂时不可用（HTTP {error.code}）") from error
        raise ChatError(f"AI 服务返回 HTTP {error.code}，请检查模型、密钥和账户额度") from error
    except (OSError, HTTPException) as error:
        raise TemporaryAIError("AI 服务连接失败或超时，请检查地址与网络") from error
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise ChatError("AI 服务未返回有效的对话结果") from error

    if not isinstance(reply, str) or not reply.strip():
        raise ChatError("AI 返回了空回复")
    reply = reply.strip()
    while reply.startswith(LEGACY_REPLY_PREFIX):
        reply = reply.removeprefix(LEGACY_REPLY_PREFIX).lstrip()
    if not reply:
        raise ChatError("AI 返回了空回复")
    return reply[:240]


@dataclass(frozen=True)
class PrivateMessage:
    sender: str
    message_id: int
    timestamp: int
    text: str


def private_message(event, settings, friends, started_at):
    if (event.get("post_type"), event.get("message_type"), event.get("sub_type")) != (
        "message", "private", "friend"
    ):
        return None
    sender = str(event.get("user_id"))
    if str(event.get("self_id")) != settings.account or sender not in friends:
        return None
    timestamp = event.get("time")
    message_id = event.get("message_id")
    now = time.time()
    oldest_timestamp = max(started_at, now - MESSAGE_LIFETIME)
    if type(timestamp) is not int or not oldest_timestamp <= timestamp <= now + 5:
        return None
    segments = event.get("message")
    if type(message_id) is not int or not isinstance(segments, list):
        return None
    parts = []
    for segment in segments:
        if not isinstance(segment, dict) or segment.get("type") != "text":
            return None
        data = segment.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            return None
        parts.append(data["text"])
    text = "".join(parts).strip()[:1500]
    if text and not text.startswith(LEGACY_REPLY_PREFIX):
        return PrivateMessage(sender, message_id, timestamp, text)
    return None


class OneBot:
    def __init__(self, socket):
        self.socket = socket
        self.pending = {}

    async def call(self, action, **params):
        echo = uuid4().hex
        result = asyncio.get_running_loop().create_future()
        self.pending[echo] = result
        try:
            await self.socket.send(json.dumps({"action": action, "params": params, "echo": echo}))
            response = await asyncio.wait_for(result, timeout=8)
        finally:
            self.pending.pop(echo, None)
        if response.get("status") != "ok" or response.get("retcode") != 0:
            raise ChatError(f"OneBot 操作 {action} 失败")
        return response.get("data")

    async def listen(self, on_event):
        async for raw in self.socket:
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            echo = event.get("echo")
            if isinstance(echo, str) and echo in self.pending:
                future = self.pending[echo]
                if not future.done():
                    future.set_result(event)
            else:
                on_event(event)


async def qq_session(qq, ai, check_only, histories, seen):
    queue = asyncio.Queue(maxsize=20)
    friends = set(qq.friends)
    started_at = int(time.time())

    def enqueue(event):
        if check_only:
            return
        message = private_message(event, qq, friends, started_at)
        if message is None or queue.full():
            return
        key = (message.sender, message.message_id)
        if key in seen:
            return
        seen[key] = None
        if len(seen) > 2048:
            seen.popitem(last=False)
        queue.put_nowait(message)

    async def reply_loop(bot):
        identity = await bot.call("get_login_info")
        if not isinstance(identity, dict) or str(identity.get("user_id")) != qq.account:
            raise ChatError("OneBot 登录的账号与 qq.account 不一致，请检查配置")
        if check_only:
            LOG.info("OneBot 连接成功，QQ 账号匹配。")
            return
        LOG.info("已连接 QQ，%s，监听 %d 位好友。", "预览模式" if qq.preview else "自动发送已开启", len(friends))
        while True:
            message = await queue.get()
            if time.time() - message.timestamp > MESSAGE_LIFETIME:
                continue
            history = histories.setdefault(message.sender, deque(maxlen=8))
            try:
                reply = await asyncio.to_thread(generate_reply, ai, tuple(history), message.text)
            except ChatError as error:
                LOG.warning("%s", error)
                continue
            if time.time() - message.timestamp > MESSAGE_LIFETIME:
                continue
            if qq.preview:
                LOG.info("好友 %s 的回复预览 %r", message.sender, reply)
                continue
            try:
                await bot.call(
                    "send_private_msg",
                    user_id=int(message.sender),
                    message=[{"type": "text", "data": {"text": reply}}],
                )
            except (ChatError, TimeoutError):
                LOG.warning("好友 %s 的回复未收到成功确认，已跳过。", message.sender)
                continue
            history.append({"role": "user", "content": message.text})
            history.append({"role": "assistant", "content": reply})
            LOG.info("已回复好友 %s。", message.sender)

    async with connect(
        qq.ws_url,
        additional_headers={"Authorization": f"Bearer {qq.token}"},
        proxy=None,
        open_timeout=5,
        close_timeout=2,
    ) as socket:
        bot = OneBot(socket)
        reader = asyncio.create_task(bot.listen(enqueue))
        worker = asyncio.create_task(reply_loop(bot))
        try:
            finished, _ = await asyncio.wait((reader, worker), return_when=asyncio.FIRST_COMPLETED)
            for task in finished:
                task.result()
            if check_only and worker not in finished:
                raise ChatError("OneBot 在账号校验完成前断开了连接")
        finally:
            reader.cancel()
            worker.cancel()
            await asyncio.gather(reader, worker, return_exceptions=True)


async def run(qq, ai, check_only):
    histories = {}
    seen = OrderedDict()
    while True:
        try:
            await qq_session(qq, ai, check_only, histories, seen)
            if check_only:
                return
        except InvalidStatus as error:
            raise ChatError(f"OneBot 握手失败（HTTP {error.response.status_code}），请核对地址和 WS 令牌") from error
        except InvalidHandshake as error:
            raise ChatError("OneBot 握手失败，请确认连接的是 WebSocket 服务端") from error
        except (OSError, ConnectionClosed) as error:
            if check_only:
                raise ChatError("无法连接 OneBot，请确认已登录 QQ 并启用了本机 WebSocket 服务端") from error
        LOG.warning("OneBot 未连接，5 秒后重试。按 Ctrl+C 停止。")
        await asyncio.sleep(5)


class IncomingChanges:
    """Detect an append beyond the visible history anchor."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.previous = None
        self.candidate = ()

    def observe(self, messages):
        keys = tuple(ocr_key(text) for text in messages)
        if self.previous is None:
            self.previous = self.candidate = keys
            return ()
        if not keys:
            self.candidate = ()
            return ()
        if keys != self.candidate:
            self.candidate = keys
            return ()
        if keys == self.previous:
            return ()

        before = self.previous
        self.previous = keys
        if not before:
            return messages
        for length in range(min(len(before), len(keys)), 0, -1):
            if all(same_ocr_line(a, b) for a, b in zip(before[-length:], keys[:length])):
                return messages[length:]
        return ()


def ocr_key(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def same_ocr_line(before, after):
    return before == after or (
        min(len(before), len(after)) >= 5 and SequenceMatcher(None, before, after).ratio() >= 0.84
    )


@lru_cache(maxsize=1)
def bubble_recognizer():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)


@lru_cache(maxsize=128)
def read_short_bubble(image):
    lines, _ = bubble_recognizer()(base64.b64decode(image), use_det=False, use_cls=False, use_rec=True)
    return " ".join(text.strip() for text, confidence in (lines or ()) if confidence >= 0.75)


def desktop_messages(frame):
    messages = (item if isinstance(item, str) else read_short_bubble(item["image"]) for item in frame["messages"])
    return tuple(text for text in messages if ocr_key(text))


def generate_desktop_reply(ai, history, incoming):
    greetings = {"hi", "hello", "hey", "你好", "嗨", "哈喽"}
    lines = incoming.splitlines()
    if lines and all(ocr_key(line) in greetings for line in lines):
        return "嗨，我在呢。" if history else "嗨～你想聊点什么？"
    try:
        return generate_reply(ai, history, incoming)
    except TemporaryAIError as error:
        LOG.warning("%s，3 秒后重试一次。", error)
        time.sleep(3)
        return generate_reply(ai, history, incoming)


def send_desktop_reply(command, frame, reply):
    request = {key: frame[key] for key in ("pid", "handle", "width", "height", "divider")}
    request["reply"] = " ".join(reply.split())
    try:
        response = subprocess.run(
            [*command, "-Send"], input=json.dumps(request), capture_output=True, text=True,
            encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW, timeout=12, check=True,
        )
        result = json.loads(response.stdout)
    except (subprocess.SubprocessError, ValueError) as error:
        raise ChatError("QQ 发送助手未返回确认，自动发送已停止，请查看 QQ 输入框和聊天记录。") from error

    if result["status"] == "sent":
        LOG.info("已在指定 QQ 窗口提交回复。")
        if "clipboard_restore_failed" in response.stderr:
            LOG.warning("回复已提交，但 Windows 未能恢复原剪贴板内容。")
        return "sent"
    if result["status"] == "draft_unconfirmed":
        raise ChatError("输入框里的回复未通过核对，自动发送已停止，请查看 QQ 输入框。")
    if result["status"] == "send_unconfirmed":
        raise ChatError("QQ 未确认清空输入框，自动发送已停止，请查看聊天记录。")

    if result.get("reason") in {"focus", "busy", "window", "draft", "layout"}:
        return result["reason"]
    if result.get("reason") == "signature":
        raise ChatError("QQ 客户端签名未通过检查，自动发送已停止。")
    raise ChatError("QQ 发送助手拒绝了本条回复，请检查回复和窗口状态。")


@dataclass
class PendingDesktopReply:
    incoming: str
    reply: str | None = None


def watch_chat(root, title, ai, check_only=False, send=False):
    if not isinstance(title, str) or not title.strip():
        raise ValueError("请在 config.toml 的 desktop.chat_title 中填写独立 QQ 私聊窗口的标题")
    command = [
        "powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-File",
        str(root / "qq_desktop_ocr.ps1"), "-Title", title.strip(),
    ]
    if check_only:
        command.append("-Once")

    changes = IncomingChanges()
    history = deque(maxlen=8)
    pending = deque()
    last_status = None
    last_window = None
    generation = None
    next_attempt = 0
    waiting_for = None
    armed_window = None
    with ThreadPoolExecutor(max_workers=1) as worker, subprocess.Popen(
        command, stdout=subprocess.PIPE, text=True, encoding="utf-8",
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as reader:
        try:
            for line in reader.stdout:
                frame = json.loads(line)
                status = frame["status"]
                if status != "ok":
                    if not send:
                        changes.reset()
                    hint = {
                        "window": "请打开指定的独立 QQ 私聊窗口并保持窗口非最小化。",
                        "layout": "暂时无法定位聊天记录区域，请保持当前聊天布局和窗口尺寸。",
                    }[status]
                    if check_only:
                        raise ValueError(hint)
                    if status != last_status:
                        LOG.info("%s", hint)
                    last_status = status
                    continue
                if check_only:
                    LOG.info("已识别 %d 条好友文字。", len(desktop_messages(frame)))
                    LOG.info(
                        "发送按钮%s，输入框%s。",
                        "已定位" if frame["send_button"] else "未定位",
                        "为空" if frame["composer_empty"] else "有内容或无法确认",
                    )
                    return
                window = tuple(frame[key] for key in ("pid", "handle", "width", "height", "divider"))
                if send:
                    if armed_window is not None and window[:2] != armed_window:
                        raise ChatError("指定 QQ 窗口已更换，重新启动才能绑定新窗口。")
                    armed_window = window[:2]
                if window != last_window:
                    changes.reset()
                    last_window = window
                foreground = frame["foreground"]
                if send and not foreground:
                    status = "foreground"
                if status != last_status:
                    if status == "foreground":
                        LOG.info("QQ 窗口在后台，继续识别新消息。")
                    else:
                        LOG.info("已连接指定 QQ 窗口，%s。", "等待新消息并自动发送" if send else "桌面预览开始")
                        next_attempt = 0
                last_status = status

                first_anchor = changes.previous is None
                additions = changes.observe(desktop_messages(frame))
                if first_anchor:
                    LOG.info("已记录当前聊天内容，等待新消息。")
                fresh = tuple(text for text in additions if not ocr_key(text).startswith("ai自动回复"))
                if fresh:
                    pending.append(PendingDesktopReply("\n".join(fresh)))
                    LOG.info("已收到 %d 条新消息。", len(fresh))
                if not pending:
                    continue

                item = pending[0]
                if item.reply is None:
                    if generation is None:
                        LOG.info("正在生成回复。")
                        generation = worker.submit(generate_desktop_reply, ai, tuple(history), item.incoming)
                    if not generation.done():
                        continue
                    try:
                        item.reply = generation.result()
                    except ChatError as error:
                        LOG.warning("这条消息未能生成回复：%s", error)
                        pending.popleft()
                        continue
                    finally:
                        generation = None
                    LOG.info("回复已生成。")
                if not send:
                    LOG.info("回复预览 %r", item.reply)
                    pending.popleft()
                    continue

                idle = frame["idle_ms"]
                if idle < (800 if foreground else 8000):
                    reason = "busy" if foreground else "focus"
                elif time.monotonic() < next_attempt:
                    continue
                else:
                    reason = send_desktop_reply(command, frame, item.reply)
                    next_attempt = time.monotonic() + (15 if reason == "focus" else 3)
                if reason == "sent":
                    pending.popleft()
                    history.append({"role": "user", "content": item.incoming[:1500]})
                    history.append({"role": "assistant", "content": item.reply})
                    waiting_for = None
                    next_attempt = 0
                elif reason != waiting_for:
                    hint = {
                        "busy": "等待鼠标键盘空闲",
                        "focus": "等待目标 QQ 窗口到前台，切回该私聊即可发送",
                        "draft": "等待你处理 QQ 输入框内的草稿",
                        "layout": "等待能定位到 QQ 发送按钮",
                        "window": "等待目标 QQ 窗口恢复",
                    }[reason]
                    LOG.info("回复已保留，%s。", hint)
                    waiting_for = reason
            raise ValueError("Windows 文字识别已退出，请检查上方输出")
        finally:
            if reader.poll() is None:
                reader.terminate()


def main():
    parser = argparse.ArgumentParser(description="个人 QQ 好友私聊自动回复")
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--check", action="store_true", help="检查 OneBot 连接和 QQ 账号")
    commands.add_argument("--test", metavar="消息", help="用一条测试文字试跑 AI")
    commands.add_argument("--desktop", action="store_true", help="预览指定 QQ 窗口的新消息回复")
    commands.add_argument("--desktop-send", action="store_true", help="通过指定的前台 QQ 窗口自动发送回复")
    commands.add_argument("--desktop-check", action="store_true", help="检查指定 QQ 窗口的文字识别")
    commands.add_argument("--onebot", action="store_true", help="通过 OneBot 运行")
    parser.add_argument("--config", type=Path, default=ROOT / "config.toml")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    try:
        config = tomllib.loads(args.config.read_text(encoding="utf-8-sig"))
        desktop = config.get("desktop", {})
        if not (args.check or args.test is not None or args.desktop or args.desktop_check or args.onebot):
            args.desktop_send = args.desktop_send or desktop.get("auto_send_on_start") is True
        check_only = args.check or args.desktop_check
        ai = None if check_only else AISettings(**config["ai"])
        if ai is not None:
            ai.validate()
        if args.test is not None:
            if not args.test.strip():
                raise ValueError("请提供一句测试消息")
            print(generate_reply(ai, (), args.test.strip()))
            return 0
        if args.desktop or args.desktop_check or args.desktop_send:
            title = desktop.get("chat_title", "")

            def start():
                watch_chat(ROOT, title, ai, check_only=check_only, send=args.desktop_send)
        else:
            qq = QQSettings(**config["qq"])
            qq.validate(check_only)

            def start():
                asyncio.run(run(qq, ai, check_only))

        if check_only:
            start()
        else:
            with (ROOT / ".qq-chat.lock").open("a+b") as lock:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as error:
                    raise ChatError("已有一个陪聊窗口在运行，请先关闭它") from error
                start()
    except KeyboardInterrupt:
        LOG.info("已停止。")
    except (ChatError, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        LOG.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

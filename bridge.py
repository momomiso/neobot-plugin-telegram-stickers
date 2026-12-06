"""telegram 3.2.0 的兼容入口。仅接入已加载实例的回调，停用时撤销。"""

from __future__ import annotations

import asyncio
import sys

from .sticker_media import StickerMedia
from .tg_sticker_commands import StickerCommands
from .tg_sticker_reply import chat_with_stickers


def attach(ctx, config):
    # 3.2.0 尚未导出事件订阅能力。用前置插件实例的身份选择模块，避免绑定旧加载代。
    handle = ctx.require_plugin("telegram", "==3.2.0")
    record = handle._record()
    for module in tuple(sys.modules.values()):
        namespace = getattr(module, "__dict__", {})
        if namespace.get("plugin") is record.plugin:
            upstream = namespace.get("_RUNTIME")
            if upstream is not None and upstream.ctx is record.context:
                return Binding(upstream, namespace["decode_update"], config)
    raise RuntimeError("telegram 3.2.0 尚未加载运行实例，请先启用前置插件。")


class Binding:
    def __init__(self, upstream, decode, config):
        self.upstream = upstream
        self.decode = decode
        self.config = config
        self.commands = StickerCommands(self)
        self._service = upstream._service
        self._safe_send = upstream._safe_send
        self.log = upstream.log
        self.original = upstream.handle_updates
        self.had_override = "handle_updates" in vars(upstream)
        self.hook = self.handle_updates
        self.active = True
        poller = upstream.poller
        if poller is not None and poller.on_updates != self.original:
            raise RuntimeError("Telegram 轮询回调已被其他扩展接管，无法安全挂接。")
        upstream.handle_updates = self.hook
        if poller is not None:
            poller.on_updates = self.hook

    @property
    def api(self):
        return StickerMedia(self.upstream.api) if self.upstream.api is not None else None

    @property
    def bot_username(self):
        return self.upstream.bot_username

    async def close(self):
        self.active = False
        upstream = self.upstream
        if upstream.handle_updates is self.hook:
            if self.had_override:
                upstream.handle_updates = self.original
            else:
                del upstream.handle_updates
        poller = upstream.poller
        if poller is not None and poller.on_updates is self.hook:
            poller.on_updates = self.original
        await self.commands.close()

    async def handle_updates(self, updates):
        for update in updates:
            raw = update.get("message") if isinstance(update, dict) else None
            if self.active and isinstance(raw, dict) and self.api is not None:
                try:
                    event = self.decode(update)
                except (TypeError, ValueError, AttributeError):
                    event = None
                if event is not None and not (event.user_is_bot and self.upstream.config.ignore_telegram_bots):
                    reply = raw.get("reply_to_message")
                    event.sticker = raw.get("sticker")
                    event.replied_sticker = reply.get("sticker") if isinstance(reply, dict) else None
                    event.is_reply = bool(reply or raw.get("external_reply"))
                    event.thread_id = raw.get("message_thread_id") or 0
                    if await self.commands.handle(event) or await self.chat(event):
                        self.upstream.counters["updates"] += 1
                        self.upstream.counters["messages"] += 1
                        continue
            await self.original([update])

    async def chat(self, event):
        upstream = self.upstream
        if not event.text or (upstream.config.reply_mode == "agent" and upstream.agent_ready()):
            return False
        library = self._service("emoji_service")
        if library is None or upstream.provider is None:
            return False
        try:
            has_entries = bool(library.list_entries())
        except Exception as exc:
            self.log("warning", "系统表情包库暂不可用", error_type=type(exc).__name__)
            return False
        if not has_entries:
            return False
        chat_id = str(event.chat_id)
        lock = upstream._locks.setdefault(chat_id, asyncio.Lock())
        async with lock:
            prompt = upstream.build_system_prompt()
            # 仅替换上游 chat 模式内建的无工具规则，保留用户配置的人格及其余对话规则。
            prompt = prompt.replace(
                "- 不要调用任何工具，也不要写 send_reply / cancel 之类的名字；",
                "- 仅在适合用表情回应时调用本次提供的贴纸工具，其他情况直接回复文字；",
            )
            history = upstream.history_for(chat_id)
            messages = [dict(role="system", content=prompt)] if prompt else []
            messages.extend(history)
            messages.append(dict(role="user", content=event.body))
            try:
                text = await asyncio.wait_for(
                    chat_with_stickers(upstream.provider, messages, library, self.api, chat_id, event.message_id),
                    timeout=float(upstream.config.ai_timeout),
                )
            except Exception as exc:
                upstream.counters["errors"] += 1
                self.log("warning", "Telegram 表情回复失败", error_type=type(exc).__name__)
                text = ""
            if text != "" and upstream.config.history_limit > 0:
                history.extend([messages[-1], dict(role="assistant", content=text or "[已发送表情包]")])
                del history[: -2 * upstream.config.history_limit]
        if text == "":
            upstream.counters["failures"] += 1
            text = upstream.config.ai_error_reply
        else:
            upstream.counters["replies"] += 1
        if text:
            await self._safe_send(chat_id, text, reply_to=event.message_id)
        return True

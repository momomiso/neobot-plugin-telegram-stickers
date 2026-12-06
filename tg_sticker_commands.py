"""Telegram 侧的贴纸命令与整包导入生命周期。"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import suppress

if __package__:
    from .tg_sticker_import import import_sticker
    from .tg_sticker_reply import find_entries
else:
    from tg_sticker_import import import_sticker
    from tg_sticker_reply import find_entries


HELP = (
    "回复一张贴纸，或先发贴纸再发命令：\n"
    "/savesticker [描述]  保存一张\n"
    "/saveset  保存所在的整套贴纸\n"
    "/findsticker 描述  搜索系统表情包库\n"
    "/sendsticker 编号或描述  发送匹配的表情包\n"
    "/stickerdesc 编号 新描述  修改库中描述"
)
COMMANDS = {"stickerhelp", "savesticker", "saveset", "findsticker", "sendsticker", "stickerdesc"}


class StickerCommands:
    def __init__(self, runtime):
        self.runtime = runtime
        self.recent = OrderedDict()
        self.job = None

    async def close(self):
        if self.job is not None:
            self.job.cancel()
            with suppress(asyncio.CancelledError):
                await self.job
            self.job = None
        self.recent.clear()

    async def say(self, event, text):
        await self.runtime._safe_send(event.chat_id, text, reply_to=event.message_id)

    async def handle(self, event):
        key = (event.chat_id, event.thread_id, event.user_id)
        if event.sticker and event.user_id:
            self.recent[key] = event.sticker
            self.recent.move_to_end(key)
            if len(self.recent) > 512:
                self.recent.popitem(last=False)
        parts = event.text.strip().split(maxsplit=1)
        if not parts or not parts[0].startswith("/"):
            return False
        command, _, target = parts[0][1:].lower().partition("@")
        if command not in COMMANDS:
            return False
        if target and target != self.runtime.bot_username.lower():
            return True
        arg = parts[1].strip() if len(parts) > 1 else ""
        if command == "stickerhelp":
            await self.say(event, HELP)
            return True
        library = self.runtime._service("emoji_service")
        if library is None:
            await self.say(event, "宿主的系统表情包库未就绪，请检查 NeoBot 表情包服务。")
            return True
        if command in {"findsticker", "sendsticker"}:
            await self.lookup(event, library, command, arg)
            return True
        allowed = self.runtime.config.sticker_import_users
        if not event.user_id or (allowed and event.user_id not in {str(uid) for uid in allowed}):
            await self.say(event, "此账号没有写入系统表情包库的权限。")
            return True
        if command == "stickerdesc":
            number, _, description = arg.partition(" ")
            if (
                not number.isascii()
                or not number.isdigit()
                or len(number) > 10
                or not 0 < len(description.strip()) <= 500
            ):
                await self.say(event, "用法：/stickerdesc 编号 新描述（最多 500 字）")
                return True
            try:
                await library.update_entry_description(int(number), description.strip())
            except (LookupError, FileNotFoundError):
                await self.say(event, "该编号的表情包不存在。")
            else:
                await self.say(event, f"已更新 #{number} 的描述。")
            return True
        sticker = event.replied_sticker if event.is_reply else self.recent.get(key)
        if not sticker:
            await self.say(event, "请回复要保存的贴纸，或在当前会话先发一张贴纸。")
        elif command == "saveset" and not sticker.get("set_name"):
            await self.say(event, "这张贴纸没有可下载的贴纸包，可用 /savesticker 单独保存。")
        elif (command == "saveset" and arg) or len(arg) > 500:
            await self.say(event, "用法：/saveset 或 /savesticker [最多 500 字的描述]")
        elif self.job is not None and not self.job.done():
            await self.say(event, "已有贴纸正在导入，请在导入结束后重试。")
        else:
            self.job = asyncio.create_task(self.save(event, library, sticker, command == "saveset", arg))
        return True

    async def lookup(self, event, library, command, arg):
        if not arg:
            await self.say(event, f"用法：/{command} 编号或描述")
            return
        matches = find_entries(library, arg, limit=8)
        if not matches:
            await self.say(event, "没有匹配的表情包。")
            return
        if command == "findsticker":
            lines = [f"#{number} {entry.analysis_text[:100]}" for number, entry in matches]
            await self.say(event, "\n".join(lines))
            return
        _, entry = matches[0]
        try:
            await self.runtime.api.send_sticker_file(event.chat_id, entry.file_path, reply_to=event.message_id)
        except Exception:
            await self.say(event, "发送失败，请稍后重试。")

    async def save(self, event, library, sticker, whole_set, description):
        api = self.runtime.api
        saved = duplicate = failed = 0
        try:
            stickers = [sticker]
            if whole_set:
                pack = await api.call("getStickerSet", {"name": sticker["set_name"]})
                stickers = pack["stickers"]
                await self.say(
                    event, f"正在导入「{pack.get('title') or sticker['set_name']}」，共 {len(stickers)} 张。"
                )
            vision = self.runtime._service("vision_provider")
            for item in stickers:
                try:
                    status, caption = await import_sticker(api, library, item, description, vision_provider=vision)
                except Exception as exc:
                    self.runtime.log("warning", "贴纸入库失败", error_type=type(exc).__name__)
                    failed += 1
                    continue
                if status == "duplicate":
                    duplicate += 1
                else:
                    saved += 1
                if not whole_set:
                    prefix = "已在库中" if duplicate else "已保存"
                    await self.say(event, f"{prefix}：{caption}")
                    return
            await self.say(event, f"已保存 {saved} 张，已有 {duplicate} 张，失败 {failed} 张。")
        except Exception as exc:
            self.runtime.log("warning", "贴纸导入中断", error_type=type(exc).__name__)
            await self.say(event, f"导入中断，已保存 {saved} 张。请检查 Telegram 连接后重试。")

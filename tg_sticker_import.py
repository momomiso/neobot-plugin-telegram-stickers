"""下载 Telegram 贴纸、生成描述，并通过宿主服务导入系统表情库。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from typing import Any, Literal
from weakref import WeakValueDictionary

from PIL import Image

if __package__:
    from .tg_sticker_animation import MAX_INPUT, MAX_OUTPUT, to_gif
else:
    from tg_sticker_animation import MAX_INPUT, MAX_OUTPUT, to_gif

_MAX_SIDE = 1024
_FORMATS = {"WEBP": ("webp", "image/webp"), "PNG": ("png", "image/png"), "JPEG": ("jpg", "image/jpeg")}
_LIBRARY_LOCKS: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, int], asyncio.Lock] = WeakValueDictionary()
_EMOJI_HINTS = {
    "😂": "笑出眼泪",
    "🤣": "笑翻了",
    "😄": "开心大笑",
    "😀": "开心",
    "😊": "微笑",
    "🥰": "喜爱",
    "😍": "喜欢",
    "❤": "爱心",
    "😘": "飞吻",
    "😭": "大哭",
    "🥲": "含泪微笑",
    "😢": "难过",
    "😡": "生气",
    "👍": "赞同",
    "👎": "不赞同",
    "🙏": "感谢或拜托",
    "🎉": "庆祝",
}


def _fallback_description(sticker: dict[str, Any]) -> str:
    emoji = str(sticker.get("emoji") or "").strip()
    if not emoji:
        pack = sticker.get("set_name")
        return f"Telegram 贴纸（{pack}）" if pack else "Telegram 贴纸"
    hint = _EMOJI_HINTS.get(emoji.replace("\ufe0f", ""))
    if not hint:
        # 保留组合 emoji，并为不在常用中文词表里的符号提供可检索的 Unicode 名称。
        hint = " + ".join(
            name.lower()
            for char in emoji
            if unicodedata.category(char) == "So" and (name := unicodedata.name(char, ""))
        )
    return f"{emoji} {hint}".strip()


@dataclass(frozen=True)
class _Picture:
    data: bytes
    suffix: str
    preview: bytes
    mime: str


def _prepare_picture(data: bytes, animated: bool, video: bool) -> _Picture:
    if not data or len(data) > MAX_INPUT:
        raise ValueError("贴纸图片为空或超过 4 MiB")
    try:
        if animated or video:
            gif = to_gif(data, video=video)
            if len(gif) > MAX_OUTPUT:
                raise ValueError("转换后的 GIF 超过 12 MiB")
            with Image.open(BytesIO(gif), formats=["GIF"]) as image:
                if max(image.size) > _MAX_SIDE:
                    raise ValueError("贴纸图片边长超过 1024 像素")
                image.seek(image.n_frames // 2)
                preview = BytesIO()
                image.convert("RGBA").save(preview, format="PNG")
            return _Picture(gif, "gif", preview.getvalue(), "image/png")

        with Image.open(BytesIO(data), formats=list(_FORMATS)) as image:
            if max(image.size) > _MAX_SIDE:
                raise ValueError("贴纸图片边长超过 1024 像素")
            if getattr(image, "is_animated", False):
                raise ValueError("静态贴纸包含多帧图片")
            suffix, mime = _FORMATS[image.format]
            image.verify()
        # verify 检查容器，load 还会实际解码像素并检出截断的 WebP / JPEG。
        with Image.open(BytesIO(data), formats=list(_FORMATS)) as image:
            image.load()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("无法解码贴纸图片") from exc
    return _Picture(data, suffix, data, mime)


async def _describe(vision_provider: Any, data: bytes, mime: str, fallback: str) -> str:
    chat = getattr(vision_provider, "chat", None)
    if not callable(chat):
        return fallback
    url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "请用中文简述这张表情包中的人物、文字、动作和情绪，最多 50 个字。"},
                {"type": "image_url", "image_url": {"url": url}},
            ],
        }
    ]
    try:
        response = await asyncio.wait_for(chat(messages), timeout=60)
    except Exception:
        # 没有可用视觉模型（含超时）时仍可按 Telegram 的 emoji 搜索此贴纸。
        return fallback
    content = response.get("content") if isinstance(response, dict) else None
    return content.strip() if isinstance(content, str) and content.strip() else fallback


async def import_sticker(
    api: Any,
    library: Any,
    sticker: dict[str, Any],
    description: str = "",
    *,
    vision_provider: Any = None,
) -> tuple[Literal["saved", "duplicate"], str]:
    """以表情文件内容去重，动态 / 视频贴纸转换为 GIF，返回入库描述。"""
    file_id = sticker.get("file_id")
    if not isinstance(file_id, str) or not file_id.strip():
        raise ValueError("贴纸缺少文件 ID")
    if isinstance(sticker.get("file_size"), int) and sticker["file_size"] > MAX_INPUT:
        raise ValueError("贴纸图片超过 4 MiB")
    add = getattr(library, "add_image_bytes", None)
    if not callable(add):
        raise RuntimeError("宿主未提供表情库导入服务")

    data = await api.download_file(file_id)
    picture = await asyncio.to_thread(
        _prepare_picture, data, bool(sticker.get("is_animated")), bool(sticker.get("is_video"))
    )
    digest = hashlib.sha256(picture.data).hexdigest()
    fallback = _fallback_description(sticker)
    # 宿主的查重、写文件、刷新索引分多步；同一宿主内的并发导入依序完成。
    key = (asyncio.get_running_loop(), id(library))
    async with _LIBRARY_LOCKS.setdefault(key, asyncio.Lock()):
        text = description.strip()
        find_number = getattr(library, "find_number_by_hash", None)
        get_entry = getattr(library, "get_entry", None)
        if not text and callable(find_number) and callable(get_entry):
            # 快速索引也包含刚落盘、尚未入库的文件。仅复用描述，让宿主在写入时确认哈希是否已入库。
            number = find_number(digest)
            existing = get_entry(number) if number is not None else None
            if existing is not None:
                text = existing.analysis_text

        text = text or await _describe(vision_provider, picture.preview, picture.mime, fallback)
        source = "Telegram 贴纸"
        if pack := sticker.get("set_name"):
            source += f"（{pack}）"
        try:
            result = await add(
                picture.data, file_name=f"tg_{digest}.{picture.suffix}", analysis_text=text, image_source=source
            )
        except ValueError as exc:
            # 兼容插件独立加载，按宿主的专用异常及其字段识别；其他存储异常继续抛出。
            if type(exc).__name__ != "EmojiDuplicateError" or not hasattr(exc, "analysis_text"):
                raise
            return "duplicate", exc.analysis_text or fallback
        return "saved", result.entry.analysis_text

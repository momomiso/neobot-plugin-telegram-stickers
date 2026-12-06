"""贴纸插件借用 Telegram 平台插件的活动 httpx 客户端发送和下载媒体。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import httpx

MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
_MAX_METADATA_BYTES = 4 * 1024 * 1024
_UPLOAD_FORMATS = {
    ".png": ("sendPhoto", "photo", "image/png"),
    ".jpg": ("sendPhoto", "photo", "image/jpeg"),
    ".jpeg": ("sendPhoto", "photo", "image/jpeg"),
    ".gif": ("sendAnimation", "animation", "image/gif"),
    ".webp": ("sendSticker", "sticker", "image/webp"),
    ".bmp": ("sendDocument", "document", "image/bmp"),
}
_FORMAT_REJECTIONS = (
    "sticker_png",
    "sticker_webp",
    "sticker_file_invalid",
    "wrong file type",
    "sticker format",
    "sticker_format",
    "image_process",
    "image_invalid",
    "sticker_too_big",
    "wrong sticker file",
    "can't parse sticker",
)


class StickerMediaError(RuntimeError):
    """提供可显示的错误，不携带请求 URL、响应内容或代理凭据。"""


class _StickerFormatError(StickerMediaError):
    pass


@contextmanager
def _private_http_logs():
    # httpx 在 INFO 记录完整 URL，httpcore 的调试日志也可能含有请求或响应头。
    active = ContextVar("telegram_sticker_request", default=False)
    token = active.set(True)

    def allow_other_requests(_record):
        return not active.get()

    loggers = [
        logging.getLogger(name)
        for name in (
            "httpx",
            "httpcore.http11",
            "httpcore.http2",
            "httpcore.connection",
            "httpcore.proxy",
            "httpcore.socks",
        )
    ]
    for logger in loggers:
        logger.addFilter(allow_other_requests)
    try:
        yield
    finally:
        active.reset(token)
        for logger in loggers:
            logger.removeFilter(allow_other_requests)


async def _read_bounded(response, limit):
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise StickerMediaError("服务器返回了不支持的内容编码")
    length = response.headers.get("content-length", "")
    if length.isdecimal() and (len(length) > 20 or int(length) > limit):
        raise StickerMediaError("超过下载大小限制")
    data = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
        if len(data) + len(chunk) > limit:
            raise StickerMediaError("超过下载大小限制")
        data.extend(chunk)
    return bytes(data)


class StickerMedia:
    def __init__(self, upstream_api):
        self._api = upstream_api

    async def _request(self, method, url, *, data=None, files=None):
        # 平台插件创建 client 时已设置网络代理；显式复用 Worker 的自定义请求头。
        headers = {**self._api._headers, "Accept-Encoding": "identity"}
        download = method == "downloadFile"
        attempts = self._api.max_retries + 1
        for attempt in range(attempts):
            delay = min(30, 2 ** min(attempt, 5))
            if files:
                for _, stream, _ in files.values():
                    stream.seek(0)
            try:
                with _private_http_logs():
                    async with self._api.client.stream(
                        "GET" if download else "POST",
                        url,
                        headers=headers,
                        data=data,
                        files=files,
                        follow_redirects=False,
                    ) as response:
                        status = response.status_code
                        if download and response.is_success:
                            return await _read_bounded(response, MAX_DOWNLOAD_BYTES)
                        body = {}
                        if not download and status < 500 and not response.is_redirect:
                            raw = await _read_bounded(response, _MAX_METADATA_BYTES)
                            try:
                                parsed = json.loads(raw)
                            except (ValueError, UnicodeError):
                                parsed = None
                            if isinstance(parsed, dict):
                                body = parsed
                        if response.is_success and body.get("ok") is True:
                            return body.get("result")
                        if (
                            method == "sendSticker"
                            and status == 400
                            and body.get("ok") is False
                            and any(word in str(body.get("description", "")).lower() for word in _FORMAT_REJECTIONS)
                        ):
                            raise _StickerFormatError("Telegram 拒绝了贴纸格式")
                        if status == 429:
                            params = body.get("parameters")
                            wait = params.get("retry_after") if isinstance(params, dict) else None
                            if isinstance(wait, int) and wait > 0:
                                delay = wait
                        elif files or status not in {408, 500, 502, 503, 504}:
                            raise StickerMediaError(f"{method} 失败（HTTP {status}）")
                        if attempt + 1 == attempts:
                            raise StickerMediaError(f"{method} 失败（HTTP {status}）")
            except httpx.RequestError as exc:
                before_upload = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
                if attempt + 1 == attempts or (files and not before_upload):
                    raise StickerMediaError(f"{method} 连接失败（{type(exc).__name__}）") from None
            await asyncio.sleep(delay)

    async def call(self, method, params=None):
        if method not in {"getStickerSet", "getFile"}:
            raise ValueError("不支持的贴纸查询方法")
        return await self._request(method, self._api._url(method), data=params)

    async def download_file(self, file_id: str) -> bytes:
        info = await self.call("getFile", {"file_id": file_id})
        path = info.get("file_path") if isinstance(info, dict) else None
        if not isinstance(path, str) or not all(
            re.fullmatch(r"[A-Za-z0-9_.-]+", part) and part not in {".", ".."} for part in path.split("/")
        ):
            raise StickerMediaError("缺少有效的文件相对路径")
        if isinstance(info.get("file_size"), int) and info["file_size"] > MAX_DOWNLOAD_BYTES:
            raise StickerMediaError("超过下载大小限制")
        return await self._request("downloadFile", f"{self._api.endpoint}/file/bot{self._api.token}/{path}")

    async def send_sticker_file(self, chat_id: int | str, path: str | Path, *, reply_to: int = 0):
        path = Path(path)
        media = _UPLOAD_FORMATS.get(path.suffix.lower())
        if media is None:
            raise ValueError("不支持的表情包文件类型")
        method, field, mime = media
        data = {"chat_id": str(chat_id)}
        if reply_to:
            data["reply_parameters"] = json.dumps({"message_id": reply_to, "allow_sending_without_reply": True})
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            if (method == "sendPhoto" and size > 10 * 1024 * 1024) or (method == "sendSticker" and size > 512 * 1024):
                method, field = "sendDocument", "document"
            upload = (path.name, stream, mime)
            try:
                return await self._request(method, self._api._url(method), data=data, files={field: upload})
            except _StickerFormatError:
                return await self._request(
                    "sendDocument", self._api._url("sendDocument"), data=data, files={"document": upload}
                )

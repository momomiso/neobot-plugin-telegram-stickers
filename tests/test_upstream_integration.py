"""以两个独立 ZIP 安装插件。TELEGRAM_PLUGIN_PATH 指向未修改的 telegram 3.2.0。"""

import asyncio
import io
import os
import sys
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from neobot_contracts.ports.plugin import PluginState
from neobot_modloader.installer import PluginInstaller
from neobot_modloader.runtime import PluginRuntime
from neobot_modloader.sdk.tooling.archive import build_package
from neobot_modloader.sdk.tooling.smoke import _Adapter, _close_runtime, _LoggerFactory
from neobot_modloader.state import PluginStateStore
from PIL import Image


def test_companion_with_original_telegram(tmp_path):
    upstream = os.environ.get("TELEGRAM_PLUGIN_PATH")
    if not upstream:
        pytest.skip("设置 TELEGRAM_PLUGIN_PATH 以运行原版共存测试")
    root = Path(__file__).resolve().parents[1]
    packages = {}
    for name, src in [("telegram", Path(upstream)), ("telegram_stickers", root)]:
        output = tmp_path / f"{name}.zip"
        report = build_package(src, output)
        assert report.ok, report.errors
        packages[name] = output.read_bytes()

    async def run():
        selected = None

        async def fetch(_):
            return packages[selected]

        folder = tmp_path / "plugins"
        installer = PluginInstaller(plugin_dir=folder, fetcher=fetch)
        state = PluginStateStore(tmp_path / "state.json")
        for selected in packages:
            result = await installer.install(f"offline/{selected}")
            assert result.ok, result.error
            state.set_enabled(result.name, True)
        runtime = PluginRuntime(
            plugin_dir=folder,
            data_dir=tmp_path / "data",
            installer=installer,
            state_store=state,
            adapter=_Adapter(),
            logger_factory=_LoggerFactory(),
            host_version=version("neobot-modloader"),
        )
        source = io.BytesIO()
        Image.new("RGB", (10, 10), "green").save(source, "WEBP")
        captured = []

        async def transport(req):
            method = req.url.path.rsplit("/", 1)[-1]
            captured.append((method, await req.aread()))
            if method == "getFile":
                data = {"file_path": "stickers/test.webp"}
            elif method == "getStickerSet":
                data = {"title": "Test pack", "stickers": [{"file_id": "a"}, {"file_id": "b"}]}
            elif method == "test.webp":
                return httpx.Response(200, content=source.getvalue())
            else:
                data = {"message_id": 12}
            return httpx.Response(200, json={"ok": True, "result": data})

        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            try:
                runtime.load_all()
                await runtime.load_registered()
                record = runtime.manager.get_record("telegram")
                mod = next(
                    m
                    for m in tuple(sys.modules.values())
                    if getattr(m, "__dict__", {}).get("plugin") is record.plugin and hasattr(m, "_RUNTIME")
                )
                tg = mod._RUNTIME
                original = tg.handle_updates
                poller = SimpleNamespace(on_updates=original, stop=AsyncMock())
                tg.poller = poller
                await runtime.start_all()
                companion = runtime.manager.get_record("telegram_stickers")
                assert companion.state is PluginState.RUNNING, companion.error
                assert tg.handle_updates is poller.on_updates
                assert tg.handle_updates != original
                tg.api = mod.TelegramAPI("123456:local", client=client)
                img_path = tmp_path / "saved.webp"
                entry = SimpleNamespace(file_path=img_path, analysis_text="开心")

                async def add(data, **meta):
                    img_path.write_bytes(data)
                    entry.analysis_text = meta["analysis_text"]
                    return SimpleNamespace(entry=entry)

                library = SimpleNamespace(
                    add_image_bytes=add, list_entries=lambda: [(1, entry)] if img_path.exists() else []
                )
                model = SimpleNamespace(
                    chat=AsyncMock(
                        return_value={
                            "tool_calls": [{"function": {"name": "send_sticker", "arguments": '{"number":1}'}}]
                        }
                    )
                )
                old_service = tg._service
                tg._service = lambda name: {"emoji_service": library, "provider": model}.get(name) or old_service(name)
                # 新一代绑定捕获当前服务注册表，同时验证加载后重载。
                assert (await runtime.reload_plugin_result("telegram_stickers")).ok

                async def deliver(chat, text, **fields):
                    await poller.on_updates(
                        [
                            {
                                "message": {
                                    "chat": {"id": chat, "type": "group" if chat < 0 else "private"},
                                    "from": {"id": 7},
                                    "message_id": 12,
                                    "text": text,
                                    **fields,
                                }
                            }
                        ]
                    )

                await deliver(-10, "/savesticker 开心", reply_to_message={"sticker": {"file_id": "file"}})
                for _ in range(100):
                    if any(method == "sendMessage" for method, _ in captured):
                        break
                    await asyncio.sleep(0.01)
                assert img_path.read_bytes() == source.getvalue()
                for chat in (7, -10):
                    await deliver(chat, "好开心")
                    assert captured[-1][0] == "sendSticker"
                    assert str(chat).encode() in captured[-1][1]
                assert model.chat.await_count == 2
                first_count = len(captured)
                await deliver(-10, "/saveset", reply_to_message={"sticker": {"set_name": "sample", "file_id": "a"}})
                for _ in range(200):
                    if sum(m == "sendMessage" for m, _ in captured[first_count:]) >= 2:
                        break
                    await asyncio.sleep(0.01)
                assert sum(m == "getFile" for m, _ in captured[first_count:]) == 2
                assert sum(m == "getStickerSet" for m, _ in captured[first_count:]) == 1
                assert sum(m == "sendMessage" for m, _ in captured[first_count:]) == 2
                await deliver(7, "/findsticker 开心")
                assert captured[-1][0] == "sendMessage"
                assert not any(method == "getUpdates" for method, _ in captured)
                assert (await runtime.stop_plugin("telegram_stickers")).ok
                assert poller.on_updates == original and tg.handle_updates == original
                model.chat.return_value = {"content": "普通回复"}
                await deliver(7, "还在吗")
                assert model.chat.await_count == 3 and captured[-1][0] == "sendMessage"
                assert (await runtime.start_plugin("telegram_stickers")).ok
                assert poller.on_updates != original
            finally:
                await _close_runtime(runtime)

    asyncio.run(run())

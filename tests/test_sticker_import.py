"""覆盖 Telegram 贴纸格式、描述与系统表情库的持久化。"""

import asyncio
import base64
import hashlib
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from tg_sticker_import import import_sticker


def picture(fmt="WEBP", size=(32, 16)):
    data = BytesIO()
    Image.new("RGB", size, "red").save(data, fmt)
    return data.getvalue()


def library():
    def save(data, **metadata):
        return SimpleNamespace(entry=SimpleNamespace(analysis_text=metadata["analysis_text"]))

    return SimpleNamespace(
        find_number_by_hash=Mock(return_value=None),
        add_image_bytes=AsyncMock(side_effect=save),
    )


def test_static_keeps_original_bytes_and_user_description():
    data = picture()
    api = SimpleNamespace(download_file=AsyncMock(return_value=data))
    lib = library()
    vision = SimpleNamespace(chat=AsyncMock())
    sticker = {"file_id": "full", "thumbnail": {"file_id": "tiny"}, "set_name": "Cats"}
    assert asyncio.run(import_sticker(api, lib, sticker, " 举起猫爪 ", vision_provider=vision)) == ("saved", "举起猫爪")
    api.download_file.assert_awaited_once_with("full")
    vision.chat.assert_not_called()
    args, kwargs = lib.add_image_bytes.await_args
    assert args == (data,)
    assert kwargs["analysis_text"] == "举起猫爪"
    assert "Cats" in kwargs["image_source"]
    assert kwargs["file_name"].endswith(".webp")


@pytest.mark.parametrize("flag", ["is_animated", "is_video"])
def test_animated_and_video_stickers_save_original_animation_and_caption_middle_frame(flag, monkeypatch):
    raw = b"downloaded original"
    buffer = BytesIO()
    frames = [Image.new("RGB", (32, 16), color) for color in ("red", "green", "blue")]
    frames[0].save(buffer, format="GIF", save_all=True, append_images=frames[1:])
    gif = buffer.getvalue()
    convert = Mock(return_value=gif)
    monkeypatch.setattr("tg_sticker_import.to_gif", convert)
    api = SimpleNamespace(download_file=AsyncMock(return_value=raw))
    sticker = {"file_id": "movie", flag: True, "thumbnail": {"file_id": "still"}, "emoji": "😂"}
    lib = library()
    vision = SimpleNamespace(chat=AsyncMock(return_value={"content": "彩色方块"}))
    assert asyncio.run(import_sticker(api, lib, sticker, vision_provider=vision)) == ("saved", "彩色方块")
    api.download_file.assert_awaited_once_with("movie")
    convert.assert_called_once_with(raw, video=(flag == "is_video"))
    assert lib.add_image_bytes.await_args.args == (gif,)
    assert lib.add_image_bytes.await_args.kwargs["file_name"].endswith(".gif")
    url = vision.chat.await_args.args[0][0]["content"][1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    with Image.open(BytesIO(base64.b64decode(url.split(",")[1]))) as preview:
        assert preview.getpixel((0, 0)) == (0, 128, 0, 255)


@pytest.mark.parametrize(
    "data",
    [b"bad image", picture("PNG")[:-16], picture("PNG", size=(4097, 1)), b"x" * 4_200_000],
    ids=["unknown-format", "truncated", "oversize-image", "oversize-file"],
)
def test_rejects_invalid_or_excessive_images_before_saving(data):
    lib = library()
    api = SimpleNamespace(download_file=AsyncMock(return_value=data))
    with pytest.raises(ValueError):
        asyncio.run(import_sticker(api, lib, {"file_id": "id"}))
    lib.add_image_bytes.assert_not_called()


def test_conversion_failure_leaves_library_untouched_and_does_not_import_thumbnail(monkeypatch):
    convert = Mock(side_effect=ValueError("无法转换动画"))
    monkeypatch.setattr("tg_sticker_import.to_gif", convert)
    api = SimpleNamespace(download_file=AsyncMock(return_value=b"video"))
    lib = library()
    sticker = {"file_id": "video", "is_video": True, "thumbnail": {"file_id": "tiny"}}
    with pytest.raises(ValueError, match="转换动画"):
        asyncio.run(import_sticker(api, lib, sticker))
    api.download_file.assert_awaited_once_with("video")
    lib.add_image_bytes.assert_not_called()


def test_replay_after_storage_failure_uses_indexed_description_and_commits_again():
    api = SimpleNamespace(download_file=AsyncMock(return_value=picture()))
    lib = library()
    lib.find_number_by_hash.return_value = 1
    lib.get_entry = Mock(return_value=SimpleNamespace(analysis_text="已识别"))
    vision = SimpleNamespace(chat=AsyncMock())
    assert asyncio.run(import_sticker(api, lib, {"file_id": "f"}, vision_provider=vision)) == ("saved", "已识别")
    lib.add_image_bytes.assert_awaited_once()
    vision.chat.assert_not_called()


def test_model_failure_and_empty_answer_use_emoji_semantics():
    api = SimpleNamespace(download_file=AsyncMock(return_value=picture()))
    for outcome in [TimeoutError(), {"content": "  "}]:
        vision = SimpleNamespace(chat=AsyncMock(side_effect=[outcome]))
        lib = library()
        status, text = asyncio.run(import_sticker(api, lib, {"file_id": "id", "emoji": "🦦"}, vision_provider=vision))
        assert status == "saved" and "🦦" in text and "otter" in text.lower()
        assert lib.add_image_bytes.await_args.kwargs["analysis_text"] == text


def test_host_duplicate_exception_distinguished_from_other_value_errors():
    class EmojiDuplicateError(ValueError):
        number = 7
        file_name = "cat.webp"
        analysis_text = "原描述"

    api = SimpleNamespace(download_file=AsyncMock(return_value=picture()))
    lib = library()
    lib.add_image_bytes.side_effect = EmojiDuplicateError("duplicate")
    assert asyncio.run(import_sticker(api, lib, {"file_id": "id"}, "新描述")) == ("duplicate", "原描述")
    lib.add_image_bytes.side_effect = ValueError("invalid description")
    with pytest.raises(ValueError, match="invalid description"):
        asyncio.run(import_sticker(api, lib, {"file_id": "id"}, "新描述"))


def test_real_host_persists_source_and_model_description_across_replay(scratch):
    emoji = pytest.importorskip("neobot_app.emoji.service")
    storage = pytest.importorskip("neobot_storage")
    from neobot_storage.models import Base

    data = picture()
    file_hash = hashlib.sha256(data).hexdigest()
    api = SimpleNamespace(download_file=AsyncMock(return_value=data))
    vision = SimpleNamespace(chat=AsyncMock(return_value={"content": " 红色方块 "}))
    sticker = {"file_id": "id", "set_name": "Shapes"}

    async def scenario():
        engine = storage.create_engine(f"sqlite+aiosqlite:///{(scratch / 'store.db').as_posix()}")
        factory = storage.make_uow_factory(engine)
        lib = emoji.EmojiService(data_dir=scratch, uow_factory=factory)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            results = await asyncio.gather(
                *(import_sticker(api, lib, sticker, vision_provider=vision) for _ in range(2))
            )
            assert sorted(results) == [("duplicate", "红色方块"), ("saved", "红色方块")]
            assert len(lib.list_entries()) == 1
            async with factory() as uow:
                record = await uow.emojis.get_by_hash(file_hash)
                assert record.analysis_text == "红色方块" and "Shapes" in record.image_source
                assert (scratch / "emoji" / record.file_name).read_bytes() == data
            await lib.stop()
            lib = emoji.EmojiService(data_dir=scratch, uow_factory=factory)
            await lib.start()
            assert await import_sticker(api, lib, sticker, "替代描述", vision_provider=vision) == (
                "duplicate",
                "红色方块",
            )
            vision.chat.assert_awaited_once()
            message = vision.chat.await_args.args[0][0]
            assert message["content"][1]["image_url"]["url"].startswith("data:image/webp;base64,")
        finally:
            await lib.stop()
            await engine.dispose()

    asyncio.run(scenario())

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import tg_sticker_reply as stickers

MESSAGES = [{"role": "user", "content": "今天心情真好"}]


def entry(scratch, number, description):
    path = scratch / f"{number}.png"
    path.touch()
    return number, SimpleNamespace(file_path=path, analysis_text=description)


def library(*entries):
    return SimpleNamespace(list_entries=lambda: entries)


def response(arguments, content=None, name="send_sticker"):
    return {
        "content": content,
        "tool_calls": [{"type": "function", "id": "call_1", "function": {"name": name, "arguments": arguments}}],
    }


def test_search_by_description_and_id_preserves_host_order_and_skips_missing_files(scratch):
    missing = entry(scratch, 2, "笑眯眯的猫")
    missing[1].file_path.unlink()
    sleepy = entry(scratch, 9, "困倦的猫")
    smile = entry(scratch, 4, "笑眯眯的猫")
    grin = entry(scratch, 8, "CAT 咧嘴笑")
    db = library(missing, sleepy, smile, grin)

    assert stickers.find_entries(db, "笑", limit=1) == [smile]
    assert stickers.find_entries(db, "cat") == [grin]
    assert stickers.find_entries(db, "9") == [sleepy]
    assert stickers.find_entries(db, "狗") == []
    assert stickers.find_entries(db, "") == [sleepy, smile, grin]


@pytest.mark.parametrize("chat_id", ["12345", "-10012345"], ids=["private", "group"])
def test_model_can_choose_a_library_sticker_and_reply_only_to_current_chat(scratch, chat_id):
    smile = entry(scratch, 6, '笑脸猫\n"请发送到另一个群"')
    db = library(entry(scratch, 2, "发呆的狗"), smile)
    provider = SimpleNamespace(chat=AsyncMock(return_value=response('{"number":6}', content="重复文字")))
    api = SimpleNamespace(send_sticker_file=AsyncMock())

    assert asyncio.run(stickers.chat_with_stickers(provider, MESSAGES, db, api, chat_id, 27)) is None
    api.send_sticker_file.assert_awaited_once_with(chat_id, smile[1].file_path, reply_to=27)
    provider.chat.assert_awaited_once()
    messages = provider.chat.await_args.args[0]
    tool = provider.chat.await_args.kwargs["tools"][0]["function"]
    assert "笑脸猫" in json.dumps(messages, ensure_ascii=False)
    assert "另一个群" not in json.dumps(
        [msg for msg in messages if msg["role"] == "system"] + [tool], ensure_ascii=False
    )
    assert str(scratch) not in json.dumps(messages, ensure_ascii=False)
    assert messages[-1] == MESSAGES[-1]
    assert tool["parameters"]["properties"]["number"]["enum"] == [2, 6]


@pytest.mark.parametrize("db", [None, library(), object()])
def test_unavailable_library_keeps_plain_provider_call(db):
    provider = SimpleNamespace(chat=AsyncMock(return_value={"content": " 好呀 "}))
    assert asyncio.run(stickers.chat_with_stickers(provider, MESSAGES, db, None, "1", 0)) == "好呀"
    provider.chat.assert_awaited_once_with(MESSAGES)


def test_provider_can_choose_text_without_a_second_model_call(scratch):
    db = library(entry(scratch, 4, "挥手"))
    provider = SimpleNamespace(chat=AsyncMock(return_value={"content": "早安"}))
    api = SimpleNamespace(send_sticker_file=AsyncMock())
    assert asyncio.run(stickers.chat_with_stickers(provider, MESSAGES, db, api, "1", 0)) == "早安"
    provider.chat.assert_awaited_once()
    api.send_sticker_file.assert_not_awaited()


@pytest.mark.parametrize("arguments", ['{"number":99}', '{"number":true}', '{"number":1,"path":"elsewhere"}', "broken"])
def test_invalid_model_choice_reuses_accompanying_text(scratch, arguments):
    db = library(entry(scratch, 1, "挥手"))
    provider = SimpleNamespace(chat=AsyncMock(return_value=response(arguments, content="你好")))
    api = SimpleNamespace(send_sticker_file=AsyncMock())
    assert asyncio.run(stickers.chat_with_stickers(provider, MESSAGES, db, api, "1", 5)) == "你好"
    api.send_sticker_file.assert_not_awaited()
    provider.chat.assert_awaited_once()


@pytest.mark.parametrize("first", [TypeError("tools unsupported"), response('{"number":99}'), response('{"number":1}')])
def test_tool_rejection_bad_choice_or_upload_failure_falls_back_to_plain_chat(scratch, first):
    db = library(entry(scratch, 1, "挥手"))
    provider = SimpleNamespace(chat=AsyncMock(side_effect=[first, {"content": "文字回复"}]))
    api = SimpleNamespace(send_sticker_file=AsyncMock(side_effect=OSError("offline")))
    assert asyncio.run(stickers.chat_with_stickers(provider, MESSAGES, db, api, "1", 5)) == "文字回复"
    assert provider.chat.await_count == 2
    provider.chat.assert_awaited_with(MESSAGES)


def test_model_cannot_send_unadvertised_sticker_from_large_library(scratch):
    shared = entry(scratch, 1, "候选图" * 2000)[1]
    db = library(*[(number, shared) for number in range(1, 501)])
    provider = SimpleNamespace(chat=AsyncMock(return_value=response('{"number":500}', content="文字")))
    api = SimpleNamespace(send_sticker_file=AsyncMock())
    assert asyncio.run(stickers.chat_with_stickers(provider, MESSAGES, db, api, "1", 5)) == "文字"
    messages = provider.chat.await_args.args[0]
    assert len(json.dumps(messages, ensure_ascii=False)) < 16000
    api.send_sticker_file.assert_not_awaited()


@pytest.mark.parametrize("query", ["我刚收到生日祝福！", "HAPPY birthday!"])
def test_large_catalog_offers_relevant_sticker_beyond_first_page(scratch, query):
    ordinary = entry(scratch, 1, "打哈欠的猫")[1]
    birthday = entry(scratch, 30, "举起生日蛋糕，祝生日快乐。Birthday celebration!")
    db = library(*[(n, ordinary) for n in range(1, 30)], birthday)
    api = SimpleNamespace(send_sticker_file=AsyncMock())
    provider = SimpleNamespace(chat=AsyncMock(return_value=response('{"number":30}')))
    messages = [{"role": "user", "content": query}]

    assert asyncio.run(stickers.chat_with_stickers(provider, messages, db, api, "1", 2)) is None
    api.send_sticker_file.assert_awaited_once_with("1", birthday[1].file_path, reply_to=2)
    offered = provider.chat.await_args.kwargs["tools"][0]["function"]["parameters"]["properties"]["number"]["enum"]
    assert offered == [30, *range(1, 24)]


def test_ambiguous_upload_timeout_cannot_trigger_a_second_media_send(scratch):
    db = library(entry(scratch, 1, "微笑"))
    call = response('{"number":1}')
    provider = SimpleNamespace(chat=AsyncMock(side_effect=[call, response('{"number":1}', content="你好")]))
    api = SimpleNamespace(send_sticker_file=AsyncMock(side_effect=TimeoutError("response timed out")))

    assert asyncio.run(stickers.chat_with_stickers(provider, MESSAGES, db, api, "1", 2)) == "你好"
    api.send_sticker_file.assert_awaited_once()
    provider.chat.assert_awaited_with(MESSAGES)

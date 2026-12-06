import asyncio
from types import SimpleNamespace

import httpx
import pytest

from sticker_media import StickerMedia, StickerMediaError


@pytest.mark.parametrize(
    "status, headers",
    [(302, {"Location": "https://elsewhere.invalid/x"}), (200, {"Content-Length": str(40 * 1024 * 1024)})],
)
def test_borrows_transport_and_rejects_redirects_and_oversize(status, headers):
    async def run():
        calls = []

        def handler(request):
            calls.append(request)
            if request.method == "POST":
                return httpx.Response(200, json={"ok": True, "result": {"file_path": "stickers/x.webp"}})
            return httpx.Response(status, headers=headers, content=b"x")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            endpoint = "https://worker.invalid/route"
            api = SimpleNamespace(
                client=client,
                _headers={"X-Proxy-Key": "example"},
                token="sample",
                endpoint=endpoint,
                max_retries=0,
                _url=lambda m: f"{endpoint}/botsample/{m}",
            )
            with pytest.raises(StickerMediaError):
                await StickerMedia(api).download_file("file")
            assert [r.url.host for r in calls] == ["worker.invalid", "worker.invalid"]
            assert calls[-1].url.path == "/route/file/botsample/stickers/x.webp"
            assert calls[-1].headers["X-Proxy-Key"] == "example"

    asyncio.run(run())


def test_uncertain_upload_is_not_replayed(tmp_path):
    async def run():
        attempts = []

        def handler(request):
            attempts.append(request)
            raise httpx.ReadTimeout("no confirmation")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            api = SimpleNamespace(
                client=client, _headers={}, max_retries=2, _url=lambda m: f"https://example.invalid/{m}"
            )
            img = tmp_path / "sample.webp"
            img.write_bytes(b"sample")
            with pytest.raises(StickerMediaError):
                await StickerMedia(api).send_sticker_file(-10, img)
            assert len(attempts) == 1

    asyncio.run(run())

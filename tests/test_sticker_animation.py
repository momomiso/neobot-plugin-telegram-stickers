import gzip
import io
import json
import subprocess

import pytest
from imageio_ffmpeg import get_ffmpeg_exe
from PIL import Image

from tg_sticker_animation import to_gif


def test_tgs_preserves_motion():
    layer = {
        "ty": 1,
        "ind": 1,
        "sw": 6,
        "sh": 6,
        "sc": "#ff0000",
        "ip": 0,
        "op": 12,
        "st": 0,
        "sr": 1,
        "ks": {
            "o": {"a": 0, "k": 100},
            "r": {"a": 0, "k": 0},
            "s": {"a": 0, "k": [100, 100]},
            "a": {"a": 0, "k": [0, 0]},
            "p": {
                "a": 1,
                "k": [
                    {"t": 0, "s": [0, 1], "e": [10, 1], "h": 1},
                    {"t": 6, "s": [10, 1], "h": 1},
                    {"t": 12, "s": [10, 1]},
                ],
            },
        },
    }
    scene = {"v": "5.5.2", "w": 24, "h": 24, "fr": 12, "ip": 0, "op": 12, "layers": [layer]}
    payload = gzip.compress(json.dumps(scene).encode())
    with Image.open(io.BytesIO(to_gif(payload, video=False))) as img:
        assert img.format == "GIF" and img.n_frames >= 2
        assert img.size == (24, 24)


def test_vp9_preserves_motion():
    encoded = subprocess.check_output(
        [
            get_ffmpeg_exe(),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x64:duration=0.5:rate=10",
            "-c:v",
            "libvpx-vp9",
            "-f",
            "webm",
            "pipe:1",
        ]
    )
    with Image.open(io.BytesIO(to_gif(encoded, video=True))) as img:
        assert img.format == "GIF" and img.n_frames >= 2


@pytest.mark.parametrize("video", [False, True])
def test_malformed_animation_rejected(video):
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        to_gif(b"invalid", video=video)

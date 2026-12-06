"""把 Telegram 原始 TGS / WebM 转成宿主可索引、可发送的动图。"""

from __future__ import annotations

import gzip
import io
import json
import math
import subprocess
import sys
from pathlib import Path

MAX_INPUT = 4 * 1024 * 1024
MAX_OUTPUT = 12 * 1024 * 1024


def _lottie_gif(payload: bytes) -> bytes:
    from rlottie_python import LottieAnimation

    with gzip.GzipFile(fileobj=io.BytesIO(payload)) as stream:
        raw = stream.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise ValueError("TGS 内容过大")
    scene = json.loads(raw)
    if any(not 0 < scene[key] <= 512 for key in ("w", "h")):
        raise ValueError("无效的贴纸尺寸")
    if any("p" in asset or "u" in asset for asset in scene.get("assets", [])):
        raise ValueError("贴纸含外部图像")
    with LottieAnimation.from_data(data=raw.decode("utf-8")) as animation:
        count = animation.lottie_animation_get_totalframe()
        rate = animation.lottie_animation_get_framerate()
        if not 0 < count <= 240 or not 0 < rate <= 120 or count / rate > 4:
            raise ValueError("无效的动画时长")
        step = max(1, math.ceil(rate / 15))
        frames = [animation.render_pillow_frame(frame_num=i) for i in range(0, count, step)]
        result = io.BytesIO()
        frames[0].save(
            result,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=round(1000 * step / rate),
            loop=0,
            disposal=2,
        )
        return result.getvalue()


def to_gif(data: bytes, *, video: bool) -> bytes:
    if not data or len(data) > MAX_INPUT:
        raise ValueError("无效的贴纸文件大小")
    if video:
        from imageio_ffmpeg import get_ffmpeg_exe

        # Telegram 视频贴纸采用 VP9；libvpx 解码器保留透明通道。
        filters = (
            "fps=15,scale=512:512:force_original_aspect_ratio=decrease,split[a][b];"
            "[a]palettegen=reserve_transparent=1[p];[b][p]paletteuse"
        )
        args = [
            get_ffmpeg_exe(),
            "-v",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "pipe",
            "-max_pixels",
            "262144",
            "-f",
            "matroska",
            "-c:v",
            "libvpx-vp9",
            "-i",
            "pipe:0",
            "-t",
            "4",
            "-frames:v",
            "60",
            "-an",
            "-filter_complex",
            filters,
            "-loop",
            "0",
            "-fs",
            str(MAX_OUTPUT),
            "-f",
            "gif",
            "pipe:1",
        ]
    else:
        # 独立进程为原生渲染器限定时间，并隔离无法解码的动画。
        args = [sys.executable, str(Path(__file__).resolve())]
    result = subprocess.run(args, input=data, capture_output=True, timeout=25, check=True)
    if not result.stdout.startswith(b"GIF") or len(result.stdout) > MAX_OUTPUT or not result.stdout.endswith(b";"):
        raise ValueError("未能生成完整动图")
    return result.stdout


if __name__ == "__main__":
    sys.stdout.buffer.write(_lottie_gif(sys.stdin.buffer.read(MAX_INPUT + 1)))

"""Telegram 贴纸收藏。使用前置插件持有的连接和宿主表情包服务。"""

from neobot_modloader import Plugin
from pydantic import BaseModel, Field


class Config(BaseModel):
    sticker_import_users: list[int] = Field(
        default_factory=list,
        description="允许导入贴纸和修改描述的 Telegram 数字用户 ID；空数组允许所有用户。",
    )


plugin = Plugin(
    "telegram_stickers",
    version="1.0.0",
    description="收藏 Telegram 贴纸到系统表情包库，在私聊和群聊中按描述发送。",
    usage="在 Telegram 回复贴纸发送 /savesticker 或 /saveset，发送 /stickerhelp 查看命令。",
    author="momomiso",
    dependencies=["telegram==3.2.0"],
    config=Config,
    config_hot_reload=False,
)

_binding = None


@plugin.on_startup
async def start(ctx):
    global _binding
    if _binding is None:
        if __package__:
            from .bridge import attach
        else:
            from bridge import attach
        config = Config.model_validate(dict(ctx.config or {}))
        _binding = attach(ctx, config)


@plugin.on_shutdown
async def stop(ctx):
    global _binding
    if _binding is not None:
        await _binding.close()
        _binding = None

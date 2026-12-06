# Telegram 贴纸收藏 · NeoBot 插件

把 Telegram 贴纸收藏到 NeoBot 的系统表情包库。在 Telegram 私聊和群聊中，Bot 可以根据对话和图片描述选图回复。宿主原有的表情包功能也可以使用这些图片。

## 安装

1. 安装并启用前置插件 [gujin111/neobot-plugin-telegram 3.2.0](https://github.com/gujin111/neobot-plugin-telegram/tree/d299af2)，在前置插件中配置 Bot token，并确认 Bot 能正常回复。
2. 从本项目的 [Releases](https://github.com/momomiso/neobot-plugin-telegram-stickers/releases) 下载 `telegram_stickers-1.0.0.zip`，通过 NeoBot 插件管理安装并启用。面板里会同时显示 `telegram` 和 `telegram_stickers`。
3. 在 Telegram 发 `/stickerhelp`。如需自动生成图片内容描述，在 NeoBot 中配置视觉模型。

本插件复用前置插件的 Bot 连接和代理。前置插件 3.2.0 没有公开原始贴纸事件订阅接口，兼容代码在运行期间接入该版本的消息回调，停用时恢复。插件清单固定依赖 `telegram==3.2.0`。

## 使用

在 Telegram 中**回复一张贴纸**并发送命令。例如，回复猫咪贴纸发送 `/savesticker 猫咪鼓掌，适合祝贺`，随后可通过 `/findsticker 鼓掌` 找到它。在同一会话、同一话题里，也可以先发贴纸再发保存命令。机器人开启群隐私模式时，建议直接回复目标贴纸并使用 `/savesticker@机器人用户名`。

| 命令 | 效果 |
| --- | --- |
| `/savesticker [描述]` | 保存单张。填写描述时直接采用；省略时调用宿主视觉模型，识别不可用时使用贴纸的 emoji、包名等元数据 |
| `/saveset` | 后台导入当前贴纸所在的整套，完成后报告新增、重复和失败数 |
| `/findsticker 鼓掌` | 按描述搜索系统库，返回编号和描述 |
| `/sendsticker 鼓掌` 或 `/sendsticker 6` | 在当前私聊或群聊发送匹配的图片 |
| `/stickerdesc 6 猫咪鼓掌庆祝` | 更新系统库中该编号的描述 |
| `/stickerhelp` | 查看贴纸命令 |

静态贴纸保留原图。TGS 动画和 WebM 视频贴纸从原始文件转换为 GIF，取中间帧用于视觉识别。重复导入保留库中的已有描述。整包可重发命令补导，已入库的内容会去重。

Telegram 的自动选图适用于前置插件的 `chat` 模式。模型可选图也可回复文字。前置插件的 `agent` 模式沿用其工作区回复流程，两种模式均可使用贴纸命令。

## 写入权限

在面板的 `telegram_stickers` 配置中设置 `sticker_import_users`，或编辑 `data/plugins_data/telegram_stickers/config.toml` 并重载插件。数组内填写允许导入贴纸及修改描述的 **Telegram 数字用户 ID**。默认空数组允许所有能联系这个 Bot 的用户写入共享库。

```toml
sticker_import_users = [123456789]
```

## 开发验证

在已安装 NeoBot 和本插件 Python 依赖的环境中执行 `python -m pytest tests`。将环境变量 `TELEGRAM_PLUGIN_PATH` 指向原版 Telegram 插件 3.2.0 的源码目录，即可同时运行双插件的安装、消息路由、停用与重载测试。测试使用模拟 Telegram 网络连接。

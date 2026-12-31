"""Amrita SSH 插件。

能力边界：

- 只能访问映射表里预定义的服务器，alias 必须匹配 ``[A-Z][A-Z0-9_]*``；
- 权限节点为 ``<prefix><ALIAS>``，三态求值、deny-overrides、按节点精确匹配；
- 隔离域是 ``session_id|user_id``，每个域一套独立实例与独立 shell；
- 工具常加载，执行侧查表；未持有与不存在对外同构，统一回答 host 不存在。
"""

from __future__ import annotations

from nonebot import get_driver, require
from nonebot.plugin import PluginMetadata

require("amrita.plugins.chat")
require("amrita.plugins.perm")

from . import prompt, subjects, tools  # noqa: E402
from .pool import (  # noqa: E402
    reset_pool,
    start_maintenance,
    start_prompt_clean,
    stop_maintenance,
    stop_prompt_clean,
)

__plugin_meta__ = PluginMetadata(
    name="Amrita SSH 工具",
    description="按权限节点隔离的预定义服务器访问能力",
    usage=(
        "配置 mappings_file 指向映射 JSON；用 lp 为用户或群授予 "
        "amrita_ssh.<ALIAS> 即可使用 ssh_exec 等工具。"
    ),
    type="application",
)

_driver = get_driver()
_driver.on_startup(start_maintenance)
_driver.on_startup(start_prompt_clean)
_driver.on_shutdown(stop_prompt_clean)
_driver.on_shutdown(stop_maintenance)
_driver.on_shutdown(reset_pool)

__all__ = ["prompt", "subjects", "tools"]

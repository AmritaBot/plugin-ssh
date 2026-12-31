"""SSH 插件配置。

映射表独立于配置：它是一份 alias -> 真实连接 的声明，改动等于改
白名单，所以只从独立 JSON 文件读取，由超管维护（lp 命令本身也只有超管
可用）。配置项只描述行为，凭据留在映射表。
"""

from __future__ import annotations

from nonebot_plugin_uniconf import BaseDataManager
from pydantic import BaseModel, Field


class Config(BaseModel):
    enable: bool = Field(default=True, description="是否启用 SSH 插件")

    mappings_file: str = Field(
        default="",
        description=(
            "预定义服务器映射 JSON 文件路径。留空表示没有任何可用服务器，"
            "此时所有 SSH 工具统一回答 host 不存在。"
        ),
    )
    permission_prefix: str = Field(
        default="amrita_ssh.",
        description="权限节点前缀，完整节点为 <prefix><ALIAS>",
    )

    max_scopes: int = Field(
        default=64, description="同时保留的隔离域数量上限（按 LRU 淘汰）"
    )
    idle_ttl: float = Field(
        default=900.0, description="隔离域空闲多少秒后回收"
    )
    max_workers_per_service: int = Field(
        default=4, description="每个隔离域的执行线程数"
    )
    max_sessions_per_service: int = Field(
        default=8, description="每个隔离域内允许同时存在的 SSH 会话数"
    )

    default_timeout: int = Field(default=30, description="命令默认超时（秒）")
    max_timeout: int = Field(default=300, description="命令最大超时（秒）")
    max_output_chars: int = Field(
        default=8000, description="返回给模型的最大字符数，超出截断"
    )
    maintenance_interval: float = Field(
        default=60.0, description="后台回收任务的扫描间隔（秒）"
    )
    prompt_clean_interval: float = Field(
        default=300.0, description="提示符自愈扫描间隔（秒）"
    )
    prompt_clean_threshold: float = Field(
        default=30.0,
        description="提示符检测置信度低于该值时自动重置（0~100，越低越保守）",
    )


class DataManager(BaseDataManager[Config]):
    config: Config
    config_class: type[Config]
    _owner_name: str = "ssh"

"""映射表加载与按隔离域的实例池。

映射表是唯一的地址来源：alias 进，真实地址/端口/凭据从映射里出。调用方
递来的字符串永远不会成为 hostname，``~/.ssh/config`` 与 ``OVRD_*`` 也不参与
解析（mcp-ssh-reloaded 1.0.0 的 ServerMapping 语义）。

池按隔离域持有独立的 SSHService，所以两个域连同一台机器也不会共享会话。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from mcp_ssh_reloaded import ServerMapping, SSHServicePool
from mcp_ssh_reloaded.models import DeviceFamily, ServerConfig
from nonebot import logger

from .config import DataManager

__all__ = [
    "build_scope",
    "get_mappings",
    "get_pool",
    "load_mappings",
    "reset_pool",
    "start_maintenance",
    "stop_maintenance",
]

_pool: SSHServicePool | None = None
_pool_key: tuple[Any, ...] | None = None
_current_mappings: dict[str, ServerMapping] = {}
_maintenance: asyncio.Task[None] | None = None
_stop_event: asyncio.Event | None = None


def load_mappings(path: str) -> dict[str, ServerMapping]:
    """从 JSON 读取预定义服务器。

    支持两种形状：``{"ALIAS": {...}}`` 与 ``[{"alias": "ALIAS", ...}]``。
    alias 非法、端口越界、缺 hostname 都会在构造时抛，不会等到拨号才炸。
    """
    if not path:
        return {}

    with open(path, encoding="utf-8") as f:
        raw = json.load(f)

    if isinstance(raw, dict):
        specs = []
        for alias, spec in raw.items():
            entry = dict(spec)
            entry.setdefault("alias", alias)
            specs.append(entry)
    elif isinstance(raw, list):
        specs = [dict(spec) for spec in raw]
    else:
        raise ValueError(
            f"mappings file must hold an object or a list, got {type(raw).__name__}"
        )

    mappings: dict[str, ServerMapping] = {}
    for spec in specs:
        family = spec.get("device_family")
        if isinstance(family, str):
            try:
                spec["device_family"] = DeviceFamily[family.upper()]
            except KeyError as exc:
                raise ValueError(
                    f"unknown device_family {family!r} for {spec.get('alias')!r}"
                ) from exc
        mapping = ServerMapping(**spec)
        mappings[mapping.alias] = mapping
    return mappings


def build_scope(session_id: str, user_id: str) -> str:
    """隔离域：会话 + 发言人。

    只用 session_id 不行：群里的 session_id 是群维度，不含发言人，整个群会
    共用一个 shell，A 的 cd / sudo / export 全留给 B，而权限是按发言人分别
    判定的。加上 user_id 正好把每个人隔开。
    """
    return f"{session_id}|{user_id}"


def _make_config(cfg) -> ServerConfig:
    return ServerConfig(
        default_timeout=cfg.default_timeout,
        max_timeout=cfg.max_timeout,
        max_workers=cfg.max_workers_per_service,
        max_sessions=cfg.max_sessions_per_service,
        # 只允许映射表里的 alias；未声明的一律报 host 不存在。
        mappings_only=True,
        strict_alias=True,
    )


def get_mappings() -> dict[str, ServerMapping]:
    """最近一次加载的映射表快照。

    池本身不暴露映射表（它只负责实例生命周期），所以插件自己留一份，供
    工具做 alias 存在性检查与提示词渲染。返回副本，避免调用方改到内部表。
    """
    return dict(_current_mappings)


async def get_pool() -> SSHServicePool:
    """当前配置对应的池；映射表或池参数变化时自动重建。"""
    global _pool, _pool_key, _current_mappings

    cfg = DataManager().config
    mappings = load_mappings(cfg.mappings_file)
    key = (
        cfg.mappings_file,
        tuple(sorted(mappings)),
        cfg.max_scopes,
        cfg.idle_ttl,
        cfg.max_workers_per_service,
        cfg.max_sessions_per_service,
    )

    if _pool is not None and _pool_key == key:
        return _pool

    if _pool is not None:
        await _pool.close_all()

    _pool = SSHServicePool(
        config=_make_config(cfg),
        mappings=mappings,
        max_scopes=cfg.max_scopes,
        idle_ttl=cfg.idle_ttl,
        max_workers_per_service=cfg.max_workers_per_service,
        max_sessions_per_service=cfg.max_sessions_per_service,
    )
    _pool_key = key
    _current_mappings = dict(mappings)
    logger.info(
        f"[ssh] pool ready: {len(mappings)} mapping(s), max_scopes={cfg.max_scopes}"
    )
    return _pool


async def reset_pool() -> None:
    """关闭并丢弃当前池（配置热更新或插件卸载时用）。"""
    global _pool, _pool_key, _current_mappings
    if _pool is not None:
        await _pool.close_all()
    _pool = None
    _pool_key = None
    _current_mappings = {}


async def start_maintenance() -> None:
    """启动空闲回收任务。没有它，idle_ttl 只是个摆设。"""
    global _maintenance, _stop_event

    if _maintenance is not None and not _maintenance.done():
        return

    cfg = DataManager().config
    _stop_event = asyncio.Event()
    pool = await get_pool()
    _maintenance = asyncio.create_task(
        pool.run_maintenance(cfg.maintenance_interval, _stop_event),
        name="amrita-ssh-pool-maintenance",
    )
    logger.info("[ssh] pool maintenance started")


async def stop_maintenance() -> None:
    global _maintenance, _stop_event

    if _stop_event is not None:
        _stop_event.set()
    if _maintenance is not None:
        try:
            await asyncio.wait_for(_maintenance, timeout=5)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _maintenance.cancel()
        _maintenance = None
    _stop_event = None

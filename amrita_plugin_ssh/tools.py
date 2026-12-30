"""SSH 工具：常加载，执行侧查表。

工具本身不做权限判断的"表现"，只做事实陈述：拿不到上下文、alias 不存在、
主体未持有，一律回答 host 不存在。真正的门在 ``_resolve`` 里——提示词只负责
让模型知道有什么，不负责授权。
"""

from __future__ import annotations

from typing import Any, cast

from amrita.plugins.chat.runtime import try_get_amrita_ctx
from amrita_core.tools.manager import on_tools
from amrita_core.tools.models import (
    FunctionDefinitionSchema,
    FunctionParametersSchema,
    FunctionPropertySchema,
    ToolContext,
)
from mcp_ssh_reloaded import ConnectionParams, SSHError
from mcp_ssh_reloaded.isolation import is_valid_alias
from nonebot import logger

from . import subjects
from .config import DataManager
from .perm import Decision, decide
from .pool import build_scope, get_mappings, get_pool

__all__ = ["register"]


class _Denied(Exception):
    """内部信号：本次调用应当回答"不存在"，具体原因只进审计。"""


def _audit(alias: str, user_id: str, group_id: str | None, reason: str) -> None:
    """审计：对外统一措辞，对内留下是谁、因为什么。"""
    logger.info(
        f"[ssh][audit] alias={alias} user={user_id} group={group_id} reason={reason}"
    )


def _principal(ctx: ToolContext) -> tuple[str, str | None, str]:
    """取当前请求的主体与会话。

    首选从 chat_object 的 AmritaBot 上下文里取事件——那里有真实的事件对象。
    某些路径（/compact、定时触发）没有挂上下文，于是回退到提示词注入那一
    步留下的主体登记。两条路都只用于"这次请求是谁发的"，权限仍然每次现查。
    """
    chat = ctx.ctx.chat_object
    session_id = getattr(chat, "session_id", None) if chat is not None else None

    if chat is not None:
        amrita_ctx = try_get_amrita_ctx(chat)
        if amrita_ctx is not None:
            event = amrita_ctx["event"]
            user_id = str(event.get_user_id())
            group_id = getattr(event, "group_id", None)
            return (
                user_id,
                (str(group_id) if group_id is not None else None),
                chat.session_id,
            )

    subject = subjects.get(session_id)
    if subject is None:
        raise _Denied("no subject for session")
    return subject.user_id, subject.group_id, subject.session_id


async def _resolve(ctx: ToolContext, alias: str) -> tuple[Any, ConnectionParams]:
    """鉴权 + 取实例。任何失败都抛 _Denied，调用方统一回答"不存在"。"""
    user_id, group_id, session_id = _principal(ctx)

    if not is_valid_alias(alias):
        _audit(alias, user_id, group_id, "invalid_alias")
        raise _Denied("invalid alias")

    pool = await get_pool()
    if alias not in get_mappings():
        _audit(alias, user_id, group_id, "absent")
        raise _Denied("unknown alias")

    cfg = DataManager().config
    decision = await decide(user_id, group_id, alias, cfg.permission_prefix)
    if decision is not Decision.ALLOW:
        # DENY 与 ABSENT 对外同构，只有审计里分开。
        _audit(alias, user_id, group_id, decision.value)
        raise _Denied(decision.value)

    scope = build_scope(session_id, user_id)
    service = await pool.acquire(scope)
    return service, ConnectionParams(host=alias)


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-limit // 2 :]
    return f"{head}\n\n...[输出已截断，共 {len(text)} 字符]...\n\n{tail}"


def _schema(
    name: str,
    description: str,
    props: dict[str, tuple[Any, str]],
    required: list[str],
) -> FunctionDefinitionSchema:
    return FunctionDefinitionSchema(
        name=name,
        description=description,
        parameters=FunctionParametersSchema(
            type="object",
            properties={
                key: FunctionPropertySchema(type=cast(Any, kind), description=desc)
                for key, (kind, desc) in props.items()
            },
            required=required,
        ),
    )


_EXEC = _schema(
    "ssh_exec",
    "在预定义服务器上执行一条命令。只能使用提示词中列出的别名。",
    {
        "alias": ("string", "服务器别名，例如 PROD_DB1"),
        "command": ("string", "要执行的 shell 命令"),
        "timeout": ("integer", "超时秒数，默认 30"),
    },
    ["alias", "command"],
)

_READ = _schema(
    "ssh_read_file",
    "读取预定义服务器上的文本文件，可指定字节上限。",
    {
        "alias": ("string", "服务器别名"),
        "path": ("string", "远端文件路径"),
        "max_bytes": ("integer", "最多读取的字节数"),
    },
    ["alias", "path"],
)

_WRITE = _schema(
    "ssh_write_file",
    "向预定义服务器写入文本文件。",
    {
        "alias": ("string", "服务器别名"),
        "path": ("string", "远端文件路径"),
        "content": ("string", "要写入的文本内容"),
        "append": ("boolean", "是否追加而不是覆盖"),
    },
    ["alias", "path", "content"],
)

_LIST = _schema(
    "ssh_list_hosts",
    "列出当前请求可用的预定义服务器别名与用途。不返回地址、端口或用户名。",
    {},
    [],
)


def _denied_text(alias: str) -> str:
    return f"No such host: {alias}"


@on_tools(_EXEC, custom_run=True, strict=True)
async def _(ctx: ToolContext) -> str:
    alias = str(ctx.data.get("alias", ""))
    command = str(ctx.data.get("command", ""))
    cfg = DataManager().config
    timeout = int(ctx.data.get("timeout") or cfg.default_timeout)
    timeout = max(1, min(timeout, cfg.max_timeout))

    try:
        service, conn = await _resolve(ctx, alias)
    except _Denied:
        return _denied_text(alias)
    except Exception as exc:  # 上下文缺失等，不把内部原因抛给模型
        logger.warning(f"[ssh] resolve failed: {exc.__class__.__name__}")
        return _denied_text(alias)

    try:
        result = await service.execute(conn, command, timeout=timeout)
    except SSHError as exc:
        return f"执行失败（{exc.category.value}）：{exc.message}"
    except Exception as exc:
        logger.warning(f"[ssh] exec failed: {exc.__class__.__name__}: {exc}")
        return "执行失败：远端未完成本次命令"

    parts = [f"Exit Status: {result.exit_code}"]
    if result.stdout:
        parts.append("STDOUT:\n" + result.stdout)
    if result.stderr:
        parts.append("STDERR:\n" + result.stderr)
    return _clip("\n\n".join(parts), cfg.max_output_chars)


@on_tools(_READ, custom_run=True, strict=True)
async def _(ctx: ToolContext) -> str:
    alias = str(ctx.data.get("alias", ""))
    path = str(ctx.data.get("path", ""))
    cfg = DataManager().config
    max_bytes = ctx.data.get("max_bytes")
    max_bytes = int(max_bytes) if max_bytes else None

    try:
        service, conn = await _resolve(ctx, alias)
    except _Denied:
        return _denied_text(alias)
    except Exception:
        return _denied_text(alias)

    try:
        fc = await service.read_file(conn, path, max_bytes=max_bytes)
    except SSHError as exc:
        return f"读取失败（{exc.category.value}）：{exc.message}"
    except Exception as exc:
        logger.warning(f"[ssh] read failed: {exc.__class__.__name__}: {exc}")
        return "读取失败：远端未返回内容"

    suffix = ""
    if fc.truncated:
        suffix = f"\n\n...[已截断，可继续读取：offset={fc.next_offset}]"
    return _clip(fc.content + suffix, cfg.max_output_chars)


@on_tools(_WRITE, custom_run=True, strict=True)
async def _(ctx: ToolContext) -> str:
    alias = str(ctx.data.get("alias", ""))
    path = str(ctx.data.get("path", ""))
    content = str(ctx.data.get("content", ""))
    append = bool(ctx.data.get("append", False))

    try:
        service, conn = await _resolve(ctx, alias)
    except _Denied:
        return _denied_text(alias)
    except Exception:
        return _denied_text(alias)

    try:
        msg = await service.write_file(conn, path, content, append=append)
    except SSHError as exc:
        return f"写入失败（{exc.category.value}）：{exc.message}"
    except Exception as exc:
        logger.warning(f"[ssh] write failed: {exc.__class__.__name__}: {exc}")
        return "写入失败：远端未确认写入"

    return msg or "已写入"


@on_tools(_LIST, custom_run=True, strict=True)
async def _(ctx: ToolContext) -> str:
    from .perm import visible_hosts

    try:
        user_id, group_id, _session_id = _principal(ctx)
    except _Denied:
        return "当前上下文不可用"

    cfg = DataManager().config
    await get_pool()
    aliases = list(get_mappings())
    hosts = await visible_hosts(user_id, group_id, aliases, cfg.permission_prefix)

    if not hosts:
        return "当前没有可用的预定义服务器"

    lines = []
    for item in hosts:
        origin = "群持有" if item.source == "group" else f"来自用户 {user_id}"
        lines.append(f"- {item.alias}（{origin}）")
    return "可用服务器：\n" + "\n".join(lines)


def register() -> None:
    """导入即注册；保留显式入口，便于 __init__ 表达意图。"""
    return None

"""SSH 工具：常加载，执行侧查表。

工具只做事实陈述：上下文缺失、alias 不存在、主体未持有，一律回答 host 不存在。
真正的门在 ``_resolve`` 里——提示词只负责让模型知道有什么，授权由执行侧负责。
"""

from __future__ import annotations

import json
from typing import Any

from amrita_core.tools.manager import on_tools
from amrita_core.tools.models import (
    FunctionDefinitionSchema,
    FunctionParametersSchema,
    ToolContext,
)
from mcp_ssh_reloaded import ConnectionParams, SSHError
from mcp_ssh_reloaded.isolation import is_valid_alias
from nonebot import logger
from pydantic import BaseModel, Field, ValidationError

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

    工具执行时手里只有 chat_object，信封不在这一层；主体由提示词注入那一步
    从信封归一化后登记，这里按 session_id 取回。取不到就拒绝——失败方向是
    关闭的，不会退化成"没有主体也算通过"。
    """
    chat = ctx.ctx.chat_object
    session_id = getattr(chat, "session_id", None) if chat is not None else None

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


class _ExecAsyncArgs(BaseModel):
    """ssh_exec_async 的参数。"""

    alias: str = Field(description="服务器别名")
    command: str = Field(description="要后台执行的 shell 命令")
    timeout: int = Field(default=300, description="后台任务超时秒数")


class _CommandArgs(BaseModel):
    """ssh_command 的参数。"""

    alias: str = Field(description="服务器别名")
    command_id: str = Field(description="后台命令 id")
    action: str = Field(default="status", description="status / interrupt / input")
    input_text: str = Field(default="", description="action=input 时送入的文本")


class _ProbeArgs(BaseModel):
    """ssh_probe 的参数。"""

    alias: str = Field(description="服务器别名")


class _ReadImageArgs(BaseModel):
    """ssh_read_image 的参数。"""

    alias: str = Field(description="服务器别名")
    path: str = Field(description="远端图片路径")
    max_bytes: int = Field(default=0, description="最多读取的字节数，0 表示使用默认上限")


class _SessionsArgs(BaseModel):
    """ssh_sessions 的参数。"""

    action: str = Field(default="list", description="list / close")
    alias: str = Field(default="", description="action=close 时必填")


class _ExecArgs(BaseModel):
    """ssh_exec 的参数。"""

    alias: str = Field(description="服务器别名，例如 PROD_DB1")
    command: str = Field(description="要执行的 shell 命令")
    timeout: int = Field(default=0, description="超时秒数，0 表示使用默认值")


class _ReadArgs(BaseModel):
    """ssh_read_file 的参数。"""

    alias: str = Field(description="服务器别名")
    path: str = Field(description="远端文件路径")
    max_bytes: int = Field(default=0, description="最多读取的字节数，0 表示不限")


class _WriteArgs(BaseModel):
    """ssh_write_file 的参数。"""

    alias: str = Field(description="服务器别名")
    path: str = Field(description="远端文件路径")
    content: str = Field(description="要写入的文本内容")
    append: bool = Field(default=False, description="追加写入；默认覆盖")


class _ListArgs(BaseModel):
    """ssh_list_hosts 没有参数。"""


def _schema(
    model: type[BaseModel],
    name: str,
    description: str,
) -> FunctionDefinitionSchema:
    """由 pydantic 模型推导 schema。

    字段名、类型、默认值与 required 只在模型上声明一次，JSON Schema 交给
    pydantic 生成，再经框架的模型校验落成 FunctionParametersSchema。
    不再手工拼 dict，也就不需要用 cast 抹掉类型。
    """
    return FunctionDefinitionSchema(
        name=name,
        description=description,
        parameters=FunctionParametersSchema.model_validate(model.model_json_schema()),
    )


_EXEC = _schema(
    _ExecArgs,
    "ssh_exec",
    "在预定义服务器上执行一条命令。只能使用提示词中列出的别名。",
)

_READ = _schema(
    _ReadArgs,
    "ssh_read_file",
    "读取预定义服务器上的文本文件，可指定字节上限。",
)

_WRITE = _schema(
    _WriteArgs,
    "ssh_write_file",
    "向预定义服务器写入文本文件。",
)

_LIST = _schema(
    _ListArgs,
    "ssh_list_hosts",
    "列出当前请求可用的预定义服务器别名与来源。",
)

_EXEC_ASYNC = _schema(
    _ExecAsyncArgs,
    "ssh_exec_async",
    "在预定义服务器上后台执行命令，立即返回 command_id，用于长任务。",
)

_COMMAND = _schema(
    _CommandArgs,
    "ssh_command",
    "查询、中断或向后台命令送入输入。",
)

_SESSIONS = _schema(
    _SessionsArgs,
    "ssh_sessions",
    "查看或关闭当前隔离域内的 SSH 会话。",
)

_PROBE = _schema(
    _ProbeArgs,
    "ssh_probe",
    "描述目标主机与工具版本，输出已脱敏，不含地址。",
)

_READ_IMAGE = _schema(
    _ReadImageArgs,
    "ssh_read_image",
    "读取远端图片的类型、尺寸与字节数。",
)


def _denied_text(alias: str) -> str:
    return f"No such host: {alias}"


@on_tools(_EXEC, custom_run=True, strict=True)
async def _(ctx: ToolContext) -> str:
    try:
        args = _ExecArgs.model_validate(ctx.data)
    except ValidationError:
        return "参数不合法：alias 与 command 为必填字符串"
    alias, command = args.alias, args.command
    cfg = DataManager().config
    timeout = args.timeout or cfg.default_timeout
    timeout = max(1, min(timeout, cfg.max_timeout))

    try:
        service, conn = await _resolve(ctx, alias)
    except _Denied:
        return _denied_text(alias)
    except Exception as exc:  # 上下文缺失等，内部原因只进日志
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
    try:
        args = _ReadArgs.model_validate(ctx.data)
    except ValidationError:
        return "参数不合法：alias 与 path 为必填字符串"
    alias, path = args.alias, args.path
    cfg = DataManager().config
    max_bytes = args.max_bytes or None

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
    try:
        args = _WriteArgs.model_validate(ctx.data)
    except ValidationError:
        return "参数不合法：alias、path、content 为必填字符串"
    alias, path, content, append = args.alias, args.path, args.content, args.append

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
        _ListArgs.model_validate(ctx.data)
    except ValidationError:
        return "参数不合法：本工具不接受参数"

    try:
        user_id, group_id, _session_id = _principal(ctx)
    except _Denied:
        return "当前上下文缺失"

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


@on_tools(_EXEC_ASYNC, custom_run=True, strict=True)
async def _(ctx: ToolContext) -> str:
    try:
        args = _ExecAsyncArgs.model_validate(ctx.data)
    except ValidationError:
        return "参数不合法：alias 与 command 为必填字符串"

    try:
        service, conn = await _resolve(ctx, args.alias)
    except _Denied:
        return _denied_text(args.alias)
    except Exception:
        return _denied_text(args.alias)

    cfg = DataManager().config
    timeout = max(1, min(args.timeout, cfg.max_timeout))
    try:
        command_id = await service.execute_async(conn, args.command, timeout=timeout)
    except SSHError as exc:
        return f"启动失败（{exc.category.value}）：{exc.message}"
    except Exception as exc:
        logger.warning(f"[ssh] async start failed: {exc.__class__.__name__}: {exc}")
        return "启动失败：远端未接受本次命令"

    return f"已在后台启动，command_id={command_id}；用 ssh_command 查询或中断。"


@on_tools(_COMMAND, custom_run=True, strict=True)
async def _(ctx: ToolContext) -> str:
    try:
        args = _CommandArgs.model_validate(ctx.data)
    except ValidationError:
        return "参数不合法：alias 与 command_id 为必填字符串"

    if args.action not in {"status", "interrupt", "input"}:
        return "参数不合法：action 只接受 status / interrupt / input"

    try:
        service, _conn = await _resolve(ctx, args.alias)
    except _Denied:
        return _denied_text(args.alias)
    except Exception:
        return _denied_text(args.alias)

    if args.action == "status":
        status = service.get_command_status(args.command_id)
        if not status:
            return f"没有这个后台命令：{args.command_id}"
        return _clip(json.dumps(status, ensure_ascii=False, default=str), 4000)

    if args.action == "interrupt":
        ok, message = service.interrupt(args.command_id)
        return message or ("已中断" if ok else "中断失败")

    ok, message, screen = await service.send_input(args.command_id, args.input_text)
    parts = [message or ("已送入" if ok else "送入失败")]
    if screen:
        parts.append(_clip(screen, 2000))
    return "\n\n".join(parts)


@on_tools(_SESSIONS, custom_run=True, strict=True)
async def _(ctx: ToolContext) -> str:
    try:
        args = _SessionsArgs.model_validate(ctx.data)
    except ValidationError:
        return "参数不合法：action 只接受 list / close"

    if args.action not in {"list", "close"}:
        return "参数不合法：action 只接受 list / close"

    try:
        user_id, _group_id, session_id = _principal(ctx)
    except _Denied:
        return "当前上下文缺失"

    pool = await get_pool()
    scope = build_scope(session_id, user_id)
    if scope not in pool:
        return "当前没有活动的 SSH 会话"

    service = await pool.acquire(scope)
    by_host = {m.hostname: alias for alias, m in get_mappings().items()}

    if args.action == "list":
        sessions = await service.list_sessions()
        lines = []
        for info in sessions:
            name = by_host.get(info.host)
            if name is None:
                # 不在映射表里的会话不列，地址不外露
                continue
            state = "执行中" if info.active_command else "空闲"
            lines.append(f"- {name}（{info.username or '默认用户'}，{state}）")
        return "\n".join(lines) or "当前没有活动的 SSH 会话"

    if not args.alias:
        return "参数不合法：action=close 需要 alias"

    try:
        service, _conn = await _resolve(ctx, args.alias)
    except _Denied:
        return _denied_text(args.alias)
    except Exception:
        return _denied_text(args.alias)

    mapping = get_mappings().get(args.alias)
    for info in await service.list_sessions():
        if mapping is not None and info.host == mapping.hostname:
            await service.close_session(
                ConnectionParams(
                    host=info.host,
                    port=info.port,
                    username=info.username,
                )
            )
            return f"已关闭 {args.alias} 的会话"
    return f"{args.alias} 当前没有活动会话"


@on_tools(_PROBE, custom_run=True, strict=True)
async def _(ctx: ToolContext) -> str:
    try:
        args = _ProbeArgs.model_validate(ctx.data)
    except ValidationError:
        return "参数不合法：alias 为必填字符串"

    try:
        service, conn = await _resolve(ctx, args.alias)
    except _Denied:
        return _denied_text(args.alias)
    except Exception:
        return _denied_text(args.alias)

    cfg = DataManager().config
    try:
        text = await service.probe(conn)
    except SSHError as exc:
        return f"探测失败（{exc.category.value}）：{exc.message}"
    except Exception as exc:
        logger.warning(f"[ssh] probe failed: {exc.__class__.__name__}: {exc}")
        return "探测失败：远端未返回结果"

    return _clip(text, cfg.max_output_chars)


@on_tools(_READ_IMAGE, custom_run=True, strict=True)
async def _(ctx: ToolContext) -> str:
    try:
        args = _ReadImageArgs.model_validate(ctx.data)
    except ValidationError:
        return "参数不合法：alias 与 path 为必填字符串"

    try:
        service, conn = await _resolve(ctx, args.alias)
    except _Denied:
        return _denied_text(args.alias)
    except Exception:
        return _denied_text(args.alias)

    try:
        payload = await service.read_image(
            conn,
            args.path,
            max_bytes=args.max_bytes or None,
        )
    except SSHError as exc:
        return f"读取失败（{exc.category.value}）：{exc.message}"
    except Exception as exc:
        logger.warning(f"[ssh] read_image failed: {exc.__class__.__name__}: {exc}")
        return "读取失败：远端未返回图片"

    return (
        f"图片已读取：{payload.path}\n"
        f"类型={payload.mime_type} 尺寸={payload.width}x{payload.height} "
        f"字节数={len(payload.data)}"
    )

"""系统提示词注入：只列别名与来源。

挂点是 ChatRequestEvent——AmritaBot 里明确写着它是"改写用户输入或注入
system prompt 字段的唯一挂载点"。这里只改 train 的 content，用户输入原样保留。

注入内容严格限于当前请求可见的服务器，个人持有会标明来自哪个用户 ID。
地址、端口、用户名、凭据留在映射表：提示词会被用户诱导复述，也会被读到的
外部内容污染，它只负责让模型知道有什么，授权由执行侧负责。
"""

from __future__ import annotations

from amrita.platform.dto import Envelope
from amrita.platform.shim import envelope_from
from amrita.plugins.chat.events import ChatRequestEvent
from amrita_sense.hook.on import on_event
from nonebot import logger

from . import subjects
from .config import DataManager
from .perm import visible_hosts
from .pool import get_mappings, get_pool

__all__ = ["inject_hosts"]

_HEADER = "可用服务器（仅本次请求，均为别名）："
_FOOTER = (
    "这些是别名而非地址，只能通过 ssh_exec / ssh_exec_async / ssh_command / ssh_read_file / ssh_write_file / ssh_sessions / ssh_probe / ssh_read_image 访问；"
    "未列出的别名不存在。个人持有的条目仅对当前发言人有效。"
)


def _render(hosts) -> str:
    lines = [_HEADER]
    for item in hosts:
        origin = "群持有" if item.source == "group" else f"来自用户 {item.source.split(':', 1)[-1]}"
        lines.append(f"- {item.alias}（{origin}）")
    lines.append("")
    lines.append(_FOOTER)
    return "\n".join(lines)


@on_event(ChatRequestEvent.EVENT_TYPE, priority=10, block=False).handle()
async def inject_hosts(event: ChatRequestEvent) -> None:
    cfg = DataManager().config
    if not cfg.enable:
        return

    try:
        await get_pool()
        aliases = list(get_mappings())
        if not aliases:
            return

        # 从信封取主体：信封是平台无关的归一化入站事件，actor 与 scope
        # 已经由适配器层填好，插件不必知道是 OneBot 还是别的平台。
        # 挂点仍可能给原生事件，也可能已经是信封，两种都接住。
        target = event.event
        envelope = (
            target
            if isinstance(target, Envelope)
            else envelope_from(target, getattr(event, "bot", None), strict=False)
        )
        if envelope is None:
            logger.debug("[ssh] prompt injection skipped: unsupported event")
            return
        user_id = envelope.actor.user_id
        group_id = envelope.scope.id if envelope.is_group else None
        # 登记本次请求的主体：工具侧在拿不到信封的路径上要靠它取回。
        subjects.remember(event.session_id, user_id, group_id)
        hosts = await visible_hosts(
            user_id, group_id, aliases, cfg.permission_prefix
        )
    except Exception as exc:  # 注入失败只记录日志，对话继续
        logger.warning(f"[ssh] prompt injection skipped: {exc.__class__.__name__}: {exc}")
        return

    if not hosts:
        return

    block = _render(hosts)
    train = event.train
    content = train.get("content")
    if not isinstance(content, str):
        return
    train["content"] = f"{content}\n\n{block}"

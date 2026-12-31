"""权限求值：三态、deny-overrides、按节点精确匹配。

为什么只读成员自身的权限字典：

1. 它逐段向上求值，``amrita``、``amrita_ssh``、``amrita_ssh.*`` 任意一级为
   true 就返回 true，于是持有 ``amrita_ssh.*`` 等于持有全部服务器；
2. 它返回 bool，"没配"与"配了 false"在返回值上相同，而"显式 false 必须拒绝"依赖
   这个区分；
3. ``perm/API/rules.py`` 的检查还会先展开权限组并追加 ``default`` /
   ``default_group`` 兜底组，只要有人往 default 组塞了 ``amrita_ssh.*``，
   全员立刻都持有。

所以这里只读成员自身的 ``permissions`` 字典，按三态自己算。求值只走成员字典
——组是运维组织方式，放行通道只有成员字典。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from amrita.plugins.perm.models import PermissionStorage

__all__ = [
    "Decision",
    "Visibility",
    "decide",
    "node_for",
    "state_of",
    "visible_hosts",
]


class Decision(Enum):
    """一台服务器对某个主体的判定结果。"""

    ALLOW = "allow"
    ABSENT = "absent"  # 从未配置
    DENY = "deny"  # 显式 false


@dataclass(frozen=True)
class Visibility:
    """一台对当前主体可见的服务器，附带来源标注。"""

    alias: str
    source: str  # "group" 或 "user:<id>"


def node_for(alias: str, prefix: str = "amrita_ssh.") -> str:
    """权限节点全路径。alias 由 ServerMapping 保证点安全，路径保持单层。"""
    return f"{prefix}{alias}"


def state_of(permissions: dict[str, Any] | None, node: str) -> bool | None:
    """三态读取：True / False / None（未配置）。

    只做精确匹配；前缀展开等于继承，继承正是这个方案要绕开的东西。
    """
    if not permissions:
        return None
    if node not in permissions:
        return None
    return bool(permissions[node])


def combine(group_state: bool | None, user_state: bool | None) -> Decision:
    """deny-overrides：任何一方显式 false 就拒绝，任何一方 true 就允许。

    群先用户后只影响求值顺序与审计记录的顺序，判定结果一致。
    """
    if group_state is False or user_state is False:
        return Decision.DENY
    if group_state is True or user_state is True:
        return Decision.ALLOW
    return Decision.ABSENT


async def _member_permissions(member_id: str, kind: str) -> dict[str, Any]:
    """读取成员自身的权限字典（只读成员字典，组不参与）。"""
    store = PermissionStorage()
    data = await store.get_member_permission(str(member_id), kind)  # type: ignore[arg-type]
    return dict(data.permissions or {})


async def decide(
    user_id: str,
    group_id: str | None,
    alias: str,
    prefix: str = "amrita_ssh.",
) -> Decision:
    """判定某个主体能否访问某台预定义服务器。"""
    node = node_for(alias, prefix)
    user_state = state_of(await _member_permissions(user_id, "user"), node)
    group_state = (
        state_of(await _member_permissions(group_id, "group"), node)
        if group_id
        else None
    )
    return combine(group_state, user_state)


async def visible_hosts(
    user_id: str,
    group_id: str | None,
    aliases: Iterable[str],
    prefix: str = "amrita_ssh.",
) -> list[Visibility]:
    """当前主体可见的服务器列表，带来源标注。

    来源只用于提示词展示与审计：``group`` 表示群持有，``user:<id>`` 表示
    来自该用户的个人持有。个人持有在群里只在"当前请求"里出现，作用范围就是
    这一次请求——执行侧仍按当前发言人重新判定。
    """
    user_perms = await _member_permissions(user_id, "user")
    group_perms = (
        await _member_permissions(group_id, "group") if group_id else {}
    )

    result: list[Visibility] = []
    for alias in aliases:
        node = node_for(alias, prefix)
        group_state = state_of(group_perms, node)
        user_state = state_of(user_perms, node)
        if combine(group_state, user_state) is not Decision.ALLOW:
            continue
        if group_state is True:
            result.append(Visibility(alias=alias, source="group"))
        else:
            result.append(Visibility(alias=alias, source=f"user:{user_id}"))
    return result

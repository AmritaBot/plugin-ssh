"""请求主体登记：session_id -> (user_id, group_id)。

工具执行时能拿到的只有 chat_object.session_id，信封在那一层不可得。
而权限必须按"发起本次请求的人"判，所以由提示词注入那一步把信封里的
actor 与 scope 记下来，工具侧按 session_id 取回。

这里只做一次请求的上下文传递。权限每次都现查，避免"当时
有权限、现在没有"的陈旧判断。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

#: 登记条目的存活时间。比一轮对话长得多，同时避免无限堆积。
TTL_SECONDS = 3600.0


@dataclass
class Subject:
    """一次请求的主体。"""

    session_id: str
    user_id: str
    group_id: str | None
    updated_at: float


_SUBJECTS: dict[str, Subject] = {}


def remember(session_id: str, user_id: str, group_id: str | None) -> Subject:
    """登记（或覆盖）当前会话的主体。"""
    subject = Subject(
        session_id=session_id,
        user_id=user_id,
        group_id=group_id,
        updated_at=time.monotonic(),
    )
    _SUBJECTS[session_id] = subject
    return subject


def get(session_id: str | None) -> Subject | None:
    """取回主体；过期视为不存在。"""
    if not session_id:
        return None
    subject = _SUBJECTS.get(session_id)
    if subject is None:
        return None
    if time.monotonic() - subject.updated_at > TTL_SECONDS:
        _SUBJECTS.pop(session_id, None)
        return None
    return subject


def forget(session_id: str) -> None:
    _SUBJECTS.pop(session_id, None)


def sweep() -> int:
    """清理过期条目，返回清理数量。"""
    now = time.monotonic()
    stale = [
        key
        for key, subject in _SUBJECTS.items()
        if now - subject.updated_at > TTL_SECONDS
    ]
    for key in stale:
        _SUBJECTS.pop(key, None)
    return len(stale)


def size() -> int:
    return len(_SUBJECTS)

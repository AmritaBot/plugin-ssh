"""权限求值、节点命名与主体登记的单元测试。

不启动 nonebot、不连 SSH：测的是这套插件里最容易出错的那部分——三态判定
与继承边界。
"""

from __future__ import annotations

import asyncio

import pytest


def test_node_for_uses_configured_prefix(modules):
    perm, _ = modules
    assert perm.node_for("PROD_DB1") == "amrita_ssh.PROD_DB1"
    assert perm.node_for("PROD_DB1", "custom.") == "custom.PROD_DB1"


def test_state_of_is_three_state(modules):
    perm, _ = modules
    perms = {"amrita_ssh.PROD_DB1": True, "amrita_ssh.GPU_NODE_2": False}

    assert perm.state_of(perms, "amrita_ssh.PROD_DB1") is True
    assert perm.state_of(perms, "amrita_ssh.GPU_NODE_2") is False
    assert perm.state_of(perms, "amrita_ssh.OTHER") is None
    assert perm.state_of({}, "amrita_ssh.PROD_DB1") is None
    assert perm.state_of(None, "amrita_ssh.PROD_DB1") is None


def test_wildcards_do_not_grant_concrete_servers(modules):
    perm, _ = modules
    inherited = {
        "amrita_ssh.*": True,
        "amrita_ssh": True,
        "amrita": True,
        "*": True,
    }
    # 继承是这套方案刻意绕开的东西：通配不能顺带放行具体服务器。
    assert perm.state_of(inherited, "amrita_ssh.PROD_DB1") is None


@pytest.mark.parametrize(
    ("group", "user", "expected"),
    [
        (True, None, "allow"),
        (None, True, "allow"),
        (True, True, "allow"),
        (None, None, "absent"),
        (False, True, "deny"),
        (True, False, "deny"),
        (False, None, "deny"),
    ],
)
def test_deny_overrides(modules, group, user, expected):
    perm, _ = modules
    assert perm.combine(group, user).value == expected


def test_decide_private_allow(modules, store):
    perm, _ = modules
    store[("111", "user")] = {"amrita_ssh.PROD_DB1": True}
    assert asyncio.run(perm.decide("111", None, "PROD_DB1")).value == "allow"


def test_decide_private_explicit_deny(modules, store):
    perm, _ = modules
    store[("222", "user")] = {"amrita_ssh.PROD_DB1": False}
    assert asyncio.run(perm.decide("222", None, "PROD_DB1")).value == "deny"


def test_decide_absent(modules, store):
    perm, _ = modules
    assert asyncio.run(perm.decide("333", None, "PROD_DB1")).value == "absent"


def test_group_grant_reaches_member_without_personal_grant(modules, store):
    perm, _ = modules
    store[("999", "group")] = {"amrita_ssh.PROD_DB1": True}
    assert asyncio.run(perm.decide("333", "999", "PROD_DB1")).value == "allow"


def test_personal_false_beats_group_true(modules, store):
    perm, _ = modules
    store[("999", "group")] = {"amrita_ssh.PROD_DB1": True}
    store[("222", "user")] = {"amrita_ssh.PROD_DB1": False}
    assert asyncio.run(perm.decide("222", "999", "PROD_DB1")).value == "deny"


def test_group_false_beats_personal_true(modules, store):
    perm, _ = modules
    store[("999", "group")] = {"amrita_ssh.PROD_DB1": False}
    store[("111", "user")] = {"amrita_ssh.PROD_DB1": True}
    assert asyncio.run(perm.decide("111", "999", "PROD_DB1")).value == "deny"


def test_visible_hosts_marks_group_origin(modules, store):
    perm, _ = modules
    store[("999", "group")] = {"amrita_ssh.PROD_DB1": True}
    store[("111", "user")] = {"amrita_ssh.PROD_DB1": True}

    hosts = asyncio.run(
        perm.visible_hosts("111", "999", ["PROD_DB1", "GPU_NODE_2"])
    )
    assert len(hosts) == 1
    assert hosts[0].alias == "PROD_DB1"
    assert hosts[0].source == "group"


def test_visible_hosts_marks_personal_origin(modules, store):
    perm, _ = modules
    store[("111", "user")] = {"amrita_ssh.GPU_NODE_2": True}

    hosts = asyncio.run(perm.visible_hosts("111", None, ["GPU_NODE_2"]))
    assert hosts[0].source == "user:111"


def test_visible_hosts_excludes_denied(modules, store):
    perm, _ = modules
    store[("999", "group")] = {"amrita_ssh.PROD_DB1": True}
    store[("222", "user")] = {"amrita_ssh.PROD_DB1": False}

    hosts = asyncio.run(perm.visible_hosts("222", "999", ["PROD_DB1"]))
    assert hosts == []


def test_subject_registry_roundtrip(modules):
    _, subjects = modules
    subjects._SUBJECTS.clear()

    subjects.remember("S1", "111", "999")
    got = subjects.get("S1")
    assert got is not None
    assert got.user_id == "111"
    assert got.group_id == "999"

    assert subjects.get("MISSING") is None
    assert subjects.get(None) is None

    subjects.forget("S1")
    assert subjects.get("S1") is None


def test_subject_sweep_keeps_fresh(modules):
    _, subjects = modules
    subjects._SUBJECTS.clear()
    subjects.remember("S1", "111", None)
    assert subjects.sweep() == 0
    assert subjects.size() == 1

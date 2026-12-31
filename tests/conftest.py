"""Shared fixtures: load the plugin's pure-logic modules without booting nonebot.

Importing ``amrita_plugin_ssh`` normally runs ``require("amrita.plugins.chat")``,
which needs a live nonebot driver.  The permission and subject logic does not
need any of that, so the two modules are loaded directly with a stub for
``amrita.plugins.perm.models``.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.path.join(ROOT, "amrita_plugin_ssh")

# --- stub the perm models module ------------------------------------------

perm_models = types.ModuleType("amrita.plugins.perm.models")


class _Data:
    def __init__(self, permissions: dict | None) -> None:
        self.permissions = permissions


STORE: dict[tuple[str, str], dict] = {}


class PermissionStorage:
    async def get_member_permission(self, member_id, kind):
        return _Data(STORE.get((str(member_id), kind), {}))


setattr(perm_models, "PermissionStorage", PermissionStorage)
sys.modules["amrita.plugins.perm.models"] = perm_models

_perm_pkg = types.ModuleType("amrita.plugins.perm")
setattr(_perm_pkg, "models", perm_models)
sys.modules["amrita.plugins.perm"] = _perm_pkg

# --- load the modules under a synthetic package ---------------------------

_pkg = types.ModuleType("plugin_ssh")
_pkg.__path__ = [BASE]
sys.modules["plugin_ssh"] = _pkg


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"plugin_ssh.{name}", os.path.join(BASE, f"{name}.py")
    )
    assert spec is not None, f"no spec for {name}"
    assert spec.loader is not None, f"no loader for {name}"
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"plugin_ssh.{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


subjects = _load("subjects")
perm = _load("perm")


@pytest.fixture
def store():
    """Empty the fake permission store around each test."""
    STORE.clear()
    yield STORE
    STORE.clear()


@pytest.fixture
def modules():
    """The two modules under test."""
    return perm, subjects

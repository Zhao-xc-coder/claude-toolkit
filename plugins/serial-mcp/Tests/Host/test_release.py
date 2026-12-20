"""06 仅在隔离副本中演练切换和回退。"""

import json
from hashlib import sha256

import pytest
from test_contract import NAMES
from test_service import invoke, start

from serial_mcp.release import activate, check_package
from serial_mcp.runtime import Refusal
from serial_mcp.service import Service
from serial_mcp.storage import Store, atom


def test_release_06_09():
    """清单同批约束。"""
    v = dict.fromkeys(["entry", "client", "manager", "service"], "1")
    m = {
        "product": "1",
        "components": v,
        "source": "id",
        "dependencies": ["pkg"],
        "migration": "copy",
        "tools": ["serial_" + n for n in NAMES],
        "checksum": sha256(b"bytes").hexdigest(),
    }
    check_package(m, b"bytes")
    for change in [
        {"components": v | {"entry": "2"}},
        {"checksum": None},
        {"migration": None},
        {"tools": m["tools"][:-1] + ["serial_info"]},
        {"source": None},
    ]:
        with pytest.raises(Refusal):
            check_package(m | change, b"bytes")


def test_activate_06_05_06(tmp_path):
    """有任务、迁移失败、验证失败和正常切换。"""
    s = Service(Store(tmp_path))
    folder = tmp_path / "versions" / "new"
    folder.mkdir(parents=True)
    pointer = tmp_path / "current.json"
    atom(pointer, {"version": "old"})

    def yes(folder):
        return True

    def no(folder):
        return False

    task = start(s)
    with pytest.raises(Refusal, match="active"):
        activate(s, tmp_path, "new", yes, yes, yes)
    invoke(s, task, "release")
    for steps in [(no, yes, yes), (yes, no, yes), (yes, yes, no)]:
        with pytest.raises(Refusal):
            activate(s, tmp_path, "new", *steps)
        assert s.enabled and json.loads(pointer.read_text())["version"] == "old"
    activate(s, tmp_path, "new", yes, lambda p: {"profile": "sim"}, yes)
    assert json.loads(pointer.read_text())["version"] == "new"
    assert json.loads((tmp_path / "previous.json").read_text())["version"] == "old"

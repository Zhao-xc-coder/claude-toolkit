"""P1 主机契约，使用独立清单校验工具集合。"""

import pytest

from serial_mcp.contract import compatible, definitions, info

NAMES = [
    "info",
    "list",
    "status",
    "bind",
    "acquire",
    "release",
    "cancel",
    "tasks",
    "observe",
    "resume",
    "mark",
    "read",
    "wait",
    "send",
    "exchange",
    "capture",
    "export",
    "storage_status",
    "storage_cleanup",
]


def test_discovery_06_08():
    """TC-SM-06-08。检查发现结果与能力声明。"""
    names = [x["name"] for x in definitions()]
    assert sorted(names) == sorted("serial_" + x for x in NAMES)
    assert len(names) == len(set(names)) == 19
    assert info("A", ["physical"])["ok"] and info("A", ["simulated"])["missing"] == ["simulated"]
    assert info("A", names)["ok"]


@pytest.mark.parametrize(
    "peer,need,ok",
    [
        ({}, ["serial_read"], True),
        ({"extra": 1}, ["serial_wait"], True),
        ({"protocol": 0}, [], False),
        ({"api": 2}, [], False),
        ({"capabilities": ["serial_info"]}, ["serial_info"], True),
        ({"capabilities": []}, ["capture"], False),
    ],
)
def test_negotiation_06_03(peer, need, ok):
    """TC-SM-06-03。模拟新旧声明，缺项只阻断依赖方。"""
    assert compatible(info("A") | peer, need) == ok

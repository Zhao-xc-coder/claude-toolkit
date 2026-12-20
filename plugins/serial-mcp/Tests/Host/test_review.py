"""用例版本和执行阶段均参与证据定位。所有样本均为合成数据。"""

from dataclasses import replace

import pytest

from serial_mcp.review import ManualStep, Reference, continuity, resolve_range, result
from serial_mcp.runtime import Refusal


def test_locate_04_11():
    """故意重用行号，缺项和重复不得回退。"""
    k = Reference("P", "dev", "001", "TC", "v1", "A", "02", "E", "rx")
    entries = [(k, 0, b"ab"), (k, 2, b"cd"), (replace(k, build="B"), 0, b"XXXX")]
    assert resolve_range(entries, k, 1, 4) == b"bcd"
    for rows, ref in [
        (entries, replace(k, stage="test")),
        (entries, replace(k, build="")),
        (entries + entries, k),
        (entries[:1], k),
    ]:
        with pytest.raises(Refusal):
            resolve_range(rows, ref, 1, 4)


def test_results_04_03():
    """期望拒绝时必须核对实际副作用。"""
    for received, changed, expected in [("ERR ARGS", False, "通过"), ("ERR ARGS", True, "失败")]:
        assert result(deviation=received != "ERR ARGS" or changed) == expected
    assert result(started=False) == "未执行"
    assert result(complete=False) == "受阻"
    assert result(required=False) == "不适用"
    assert result(deviation=True, complete=False) == "失败"


def test_continuity_04_14():
    """对照独立序列和两个有效区间。"""
    source = list(enumerate("abcdef", 1))

    def evaluate(data):
        return continuity(source, data, [(0, 4), (6, 9)])

    record = evaluate(source)
    assert record["total"] == 7 and record["longest"] == 4 and not record["missing"]
    assert evaluate(source[:2] + source[3:])["missing"] == [3]
    assert evaluate(source[:4] + source[3:])["repeated"] == [4]
    assert evaluate(source[:4] + source[4:][::-1])["disorder"] == [5]
    assert evaluate(source[:5] + [(6, "a")])["changed"] == [6]
    assert continuity(source, source, [(0, 4)])["total"] == 4


def test_pause_05_07():
    """读数、旧启动、过期及重复反馈。"""
    for value in [0, 15, 5]:
        row = ManualStep("new", 7, 100)
        assert row.assess(90, "new", 8, value, value) == "通过"
        with pytest.raises(Refusal):
            row.assess(90, "new", 8, value, value)
    for args in [(99, "new", 8, None), (99, "old", 8, 5), (100, "new", 8, 5), (90, "new", 1, 5)]:
        assert ManualStep("new", 7, 100).assess(*args, 5) == "受阻"
    assert ManualStep("new", 7, 100).assess(91, "new", 8, 4, 5) == "失败"


@pytest.mark.parametrize("target", [(1, 0), (0, 1)])
def test_lights_05_11(target):
    """实物观察由独立样本提供，未选灯也必须检查。"""
    for actual in [(0, 0), (0, 1), (1, 0), (1, 1), None]:
        got = ManualStep("e", 0, 5).assess(1, "e", 1, actual, target)
        assert got == ("受阻" if actual is None else "通过" if actual == target else "失败")
    assert ManualStep("e", 0, 5).assess(1, "e", 1, target, target, False) == "失败"
    assert ManualStep("e", 0, 5).assess(1, "e", 1, target, target, True, False) == "受阻"

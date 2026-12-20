"""不导入板端工程，仅使用本机响应样本。"""

import pytest
from lcm_fixture import heartbeat, startup, switches, version

from serial_mcp.runtime import Refusal


def test_start_05_02():
    """预检、最终复位及回调错序。"""
    samples = [(2, "LCM BOOT"), (3, "login:"), (8, "LCM BOOT"), (9, "login:")]
    assert startup(0, 1, 7, 12, samples, True, True)
    for events in [samples[:2], [(9, "login:")], samples + [(13, "LCM BOOT")]]:
        assert not startup(0, 1, 7, 12, events, True, True)
    for ready, verified, continuity in [(1, True, True), (0, False, True), (0, True, False)]:
        assert not startup(ready, 1, 7, 12, samples, verified, continuity)


def test_version_05_03():
    """不接受错误版本、默认标识及矛盾字段。"""
    good = "board=AFP-LCM-V10 fw=B42 hw=V1.0\r\nOK\r\nlcm> "
    assert version(good, "B42") == "通过"
    for field in ["AFP-LCM-V10", "B42", "V1.0"]:
        assert version(good.replace(field, "different"), "B42") == "失败"
    for text in [good.replace("B42", "development"), good.replace("B42", "B41 fw=B42"), good[:-10]]:
        assert version(text, "B42") == "受阻"
    assert version(good, None) == "受阻"


@pytest.mark.parametrize("dt,low,high", [(800, 6, 10), (1000, 8, 12), (1200, 10, 14), (1500, 13, 17)])
def test_heartbeat_05_04(dt, low, high):
    """独立固定向量与跨轮反例。"""
    for delta in [low - 1, low, high, high + 1]:
        assert heartbeat(100, 100 + delta, (0, 0), (dt, dt)) == (delta, low <= delta <= high)
    assert heartbeat(4294967290, 4, (0, 20), (1020, 1050)) == (10, True)
    assert heartbeat(4294967295, 9, (0, 0), (1000, 1000)) == (10, True)
    assert heartbeat(4294967295, 0, (0, 0), (1000, 1000)) == (1, False)
    assert heartbeat(100, 99, (0, 0), (1000, 1000)) == (4294967295, False)
    assert heartbeat(100, 110, (0, 20), (700, 1800)) is None
    assert heartbeat(100, 110, (0, 20), (1020, 1050), continuous=False) is None


def test_switches_05_06():
    """预期表取自 SW-00～15，不复用转换逻辑。"""
    rows = "0000 1000 0100 1100 0010 1010 0110 1110 0001 1001 0101 1101 0011 1011 0111 1111"
    for expected, raw in enumerate(rows.split()):
        assert switches(raw) == expected
    for raw in ["100", "10001", "M001"]:
        with pytest.raises(Refusal):
            switches(raw)

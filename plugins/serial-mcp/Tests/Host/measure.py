"""开发自测专用统计。只选择单元项，按文件及函数保留未命中分支和行。"""

import json
import sys
from pathlib import Path

import coverage
import pytest

# 按当前评审表的测试类型归类，故障注入集成项和 Windows IPC 另跑。
UNITS = {
    "test_batch": "passive scope confirm privilege interrupted dirty",
    "test_direct": "names local guards listing access",
    "test_windows": "deadline pattern timing",
    "test_segments": "hidden rotation preview budget",
    "test_install": "release installer package",
    "test_unit": "service pipe archive wire login manager release contract approval guard startup",
    "test_rules": "role source switch template",
    "test_scenarios": "build lookup review",
    "test_runtime": "identity lease deadline readers policy origin mask",
    "test_stream": "split binary text scope boundary",
    "test_service": "isolation",
    "test_review": "locate results continuity lights",
    "test_storage": "directories protect reader",
    "test_contract": "discovery negotiation",
    "test_lcm": "version heartbeat switches",
    "test_lifecycle": "idle rollback matrix",
    "test_release": "release",
    "test_textlog": "lines rotate textwriter",
    "test_vectors": "split lines recheck",
    "test_physical": "metadata grant",
    "test_matrix": "clock cross result volume manifest",
    "test_platform": "native",
    "test_additional": "duration diagnosis matching indicators history approval",
}


class UnitSelection:
    """限定纳入覆盖计算的运行项，保留可独立复核的节点清单。"""

    def pytest_collection_modifyitems(self, items):
        """按测试文件及函数前缀精确选取，新增检查须先核对归属。"""
        chosen = []
        for item in items:
            module = Path(item.path).stem
            for label in UNITS.get(module, "").split():
                if item.name.startswith("test_" + label + "_"):
                    chosen.append(item)
                    break
        items[:] = chosen
        self.nodes = [item.nodeid for item in chosen]


def main(out):
    """只输出覆盖原始计数。工具的可执行行不直接充当语句达标证明。"""
    out.mkdir(parents=True, exist_ok=True)
    selection = UnitSelection()
    sys.path.insert(0, str(Path.cwd()))
    if "--statements" in sys.argv:
        from probes import Statements

        marks = Statements()
        sys.meta_path.insert(0, marks)
        rc = pytest.main(["-q", "Tests/Host", "--ignore=Tests/Host/test_pipe.py"], plugins=[selection])
        if rc:
            raise SystemExit(rc)
        assert selection.nodes == json.loads((out / "unit-nodes.json").read_text(encoding="utf8"))
        (out / "statements.json").write_text(
            json.dumps(marks.report(), indent=1) + "\n", encoding="utf8", newline="\n"
        )
        return
    meter = coverage.Coverage(data_file=None, branch=True, source=["src/serial_mcp", "tools"])
    meter.start()
    try:
        rc = pytest.main(["-q", "Tests/Host", "--ignore=Tests/Host/test_pipe.py"], plugins=[selection])
    finally:
        meter.stop()
    if rc:
        raise SystemExit(rc)
    meter.json_report(outfile=str(out / "unit-coverage.json"))
    (out / "unit-nodes.json").write_text(
        json.dumps(selection.nodes, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    meter.report()


if __name__ == "__main__":
    main(Path(sys.argv[1]))

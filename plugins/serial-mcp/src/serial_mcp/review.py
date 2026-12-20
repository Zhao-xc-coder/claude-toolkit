"""开发运行器的证据索引和采集质量核对。只读已脱敏的运行材料，不向设备发令。"""

from dataclasses import dataclass
from itertools import pairwise

from .runtime import ensure


@dataclass(frozen=True)
class Reference:
    project: str
    stage: str
    run: str
    case: str
    revision: str
    build: str
    row: str
    epoch: str
    direction: str


def resolve_range(files, key, start, end):
    """@brief 按完整运行键读取跨段证据。重叠或缺段不能猜测。@param files 已授权的事件序列。"""
    ensure(all(vars(key).values()) and 0 <= start < end, "reference")
    # 段边界在原始坐标系内比较，不能按时间最近原则代选。
    parts = sorted(
        (offset, data)
        for ref, offset, data in files
        if ref == key and offset < end and offset + len(data) > start
    )
    cursor = start
    out = bytearray()
    for i, (offset, data) in enumerate(parts):
        ensure(offset == cursor or (i == 0 and offset < cursor), "missing_or_duplicate")
        stop = min(end, offset + len(data))
        out.extend(data[cursor - offset : stop - offset])
        cursor = stop
    ensure(cursor == end, "incomplete")
    return bytes(out)


def result(*, required=True, started=True, complete=True, deviation=False):
    """@brief 汇总明确偏差和证据状态，不根据 ERR 或 OK 字样判定。"""
    # 先保留已确认失败，未跑数据行不能把它覆盖。
    if deviation:
        return "失败"
    if not required:
        return "不适用"
    if not started:
        return "未执行"
    if not complete:
        return "受阻"
    return "通过"


def continuity(expected, observed, intervals):
    """@brief 逐帧核实源与实收记录。@param intervals 独立有效区间，不允许跨中断拼接。"""
    from collections import Counter

    source = dict(expected)
    ensure(len(source) == len(expected), "ambiguous_source")
    counts = Counter(n for n, _ in observed)
    seq = [n for n, _ in observed]
    spans = []
    last = None
    for a, b in intervals:
        ensure(b >= a and (last is None or a >= last), "interval")
        spans.append(b - a)
        last = b
    return {
        "missing": sorted(source.keys() - counts.keys()),
        "extra": sorted(counts.keys() - source.keys()),
        "repeated": sorted(n for n, v in counts.items() if v > 1),
        "disorder": [y for x, y in pairwise(seq) if y < x],
        "changed": [n for n, payload in observed if n in source and payload != source[n]],
        "total": sum(spans),
        "longest": max(spans, default=0),
    }


class ManualStep:
    """单个人工步骤的反馈、读回与恢复。反馈不能替代设备采样。"""

    def __init__(self, epoch, position, deadline):
        """@brief 在提示人工操作前固定启动轮次、位置及期限。"""
        self.epoch = epoch
        self.position = position
        self.deadline = deadline
        self.done = False

    def assess(self, now, epoch, position, observed, expected, ack=True, restored=True):
        """@brief 比对独立观察值，保留命令失败和未确认恢复。"""
        ensure(not self.done, "duplicate_feedback")
        self.done = True
        if now >= self.deadline or epoch != self.epoch or position < self.position:
            return "受阻"
        if observed is None:
            return "受阻"
        return result(deviation=not ack or observed != expected, complete=restored)


def recovery(expected, received, archive, payload_bytes, added_bytes):
    """@brief 仅允许原件按同编号、同内容补缺。放大比按实际新增文件与有效载荷计算。"""
    ensure(payload_bytes > 0 and added_bytes >= 0, "volume")
    before = continuity(expected, received, [])
    originals = dict(expected)
    restored = []
    for number in before["missing"]:
        matches = [value for key, value in archive if key == number]
        if matches == [originals[number]]:
            restored.append(number)
    return {
        "recovered": restored,
        "unresolved": sorted(set(before["missing"]) - set(restored)),
        "amplification": added_bytes / payload_bytes,
    }

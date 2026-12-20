"""字节位置为半开区间。连续接收只有一个写入者，各个调用者持有自己的游标。"""

import base64
from dataclasses import dataclass

import regex

from .runtime import Refusal, ensure

MAX_WINDOW = 65536


def encode(data, fmt="text", encoding="utf-8", ending=""):
    """@brief 编码完整动作。@param fmt 文本、十六进制或 Base64，二进制不加结束符。"""
    # 客户端与服务端都只能选择有限字符集，编码错误不得产生部分写入。
    ensure(encoding in ("utf-8", "ascii", "gbk"), "encoding")
    ensure(isinstance(data, str) and len(data) <= MAX_WINDOW, "payload_size")
    if fmt == "text":
        ensure(ending in ("", "\r", "\n", "\r\n", "~"), "ending")
        return (data + ending).encode(encoding)
    ensure(not ending, "binary_ending")
    if fmt == "hex":
        return bytes.fromhex(data)
    ensure(fmt == "base64", "format")
    return base64.b64decode(data, validate=True)


class Ring:
    """跨调用的接收视图。覆盖时绝对坐标单调增加，不以零填补空洞。"""

    def __init__(self, size=8_000_000):
        """@brief 分配有界缓存，按需增长。"""
        # 每个打开轮次创建一个实例。
        ensure(size > 0, "capacity")
        self.size = size
        self.start = 0
        self._buffer = bytearray()
        self.masks = []

    @property
    def data(self):
        """@brief 调试视图只显示公开内容，匹配与导出必须使用原坐标。"""
        pos = self.start
        result = bytearray()
        for lo, hi in self.masks:
            result.extend(self.slice(pos, lo)[0])
            pos = hi
        result.extend(self.slice(pos, self.tail)[0])
        return result

    def hidden(self, start, end):
        """@brief 判断遮蔽区间的交集。"""
        return [(max(start, a), min(end, b)) for a, b in self.masks if a < end and b > start]

    def hide(self, count):
        """@brief 有长度的业务遮蔽保留原坐标，受保护认证整段只占一个逻辑标记，绝不复制秘密。"""
        ensure(0 < count <= self.size, "mask_length")
        a, b = self.append(bytes(count))
        if self.masks and self.masks[-1][1] == a:
            a0, _ = self.masks.pop()
            self.masks.append((a0, b))
        else:
            self.masks.append((a, b))
        return a, b

    @property
    def tail(self):
        """@brief 下一字节的绝对位置。"""
        # 相对索引不对调用者暴露。
        return self.start + len(self._buffer)

    def append(self, chunk):
        """@brief 追加不可变的接收事件并返回原始范围。"""
        # 先采样位置再轮转，保留最近 size 字节。
        a = self.tail
        self._buffer.extend(chunk)
        excess = len(self._buffer) - self.size
        if excess > 0:
            del self._buffer[:excess]
            self.start += excess
            self.masks = [(max(a, self.start), b) for a, b in self.masks if b > self.start]
        return a, self.tail

    def slice(self, a, b):
        """@brief 读取可用部分和缺失前缀，不推进任何读者。"""
        # 调用者据此选择补读文件或报告缺口。
        ensure(0 <= a <= b <= self.tail, "range")
        return bytes(self._buffer[max(a - self.start, 0) : max(b - self.start, 0)]), (
            [a, min(b, self.start)] if a < self.start else []
        )


@dataclass(frozen=True)
class Hit:
    start: int
    end: int
    progress: int
    branch: int = -1
    parts: tuple = ()


def check_rule(rule, enc="utf-8", depth=0):
    """@brief 写入之前验证整棵匹配树。@param depth 限制嵌套，控制检索成本。"""
    # 即使某个候选永远不会被选中也要先验证，防止发完命令才发现参数错误。
    ensure(enc in {"utf-8", "ascii", "gbk"} and isinstance(rule, dict) and depth <= 3, "match")
    kind = rule.get("kind")
    value = rule.get("value")
    ensure(set(rule) <= {"kind", "value", "prefix", "items", "ignore", "insensitive", "until"}, "match")
    for key in ["prefix", "ignore", "until"]:
        if key in rule:
            ensure(isinstance(rule[key], str) and 0 < len(rule[key].encode(enc)) <= 256, "match")
    ensure("insensitive" not in rule or type(rule["insensitive"]) is bool, "match")
    if "prefix" in rule or "ignore" in rule:
        ensure(kind in ("contains", "regex", "line", "prompt", "exact"), "scope")
    if kind in ("any", "sequence", "all"):
        items = rule.get("items")
        ensure(isinstance(items, list) and 1 <= len(items) <= 8, "match")
        for item in items:
            check_rule(item, enc, depth + 1)
    elif kind == "length":
        ensure(type(value) is int and 0 < value <= MAX_WINDOW, "length")
    else:
        ensure(isinstance(value, str) and 0 < len(value) <= 512, "match")
        ensure(kind in ("hex", "until", "contains", "exact", "line", "prompt", "regex"), "match")
        if kind in ("hex", "until"):
            ensure(bytes.fromhex(value), "match")
        elif kind == "regex":
            # 受限单行模式，禁止分组、反向引用及任意量级的重复展开。
            ensure(len(value) <= 96 and not any(ch in value for ch in "(){}\\\n\r"), "regex")
            try:
                ensure(regex.compile(value).match("") is None, "regex")
            except regex.error:
                raise Refusal("regex") from None
        else:
            value.encode(enc)


def text_hit(data, rule, enc):
    """@brief 只解码完整字符并将匹配位置映射回原始字节。"""
    import codecs

    # 截断尾部留给下一次，非法中间字节明确报错。
    text = codecs.getincrementaldecoder(enc)(errors="strict").decode(data, final=False)
    value = rule["value"]
    kind = rule["kind"]
    flags = regex.I if rule.get("insensitive") else 0
    pat = regex.escape(value)
    if kind == "line":
        pat = "(?m)^" + pat + r"(?:\r\n|\n)"
    elif kind == "exact":
        pat = r"\A" + pat + r"\Z"
    elif kind == "prompt":
        pat = r"(?:\A|(?<=\n))" + pat + r"\Z"
    elif kind == "regex":
        pat = value
    try:
        found = regex.search(pat, text, flags, partial=True, timeout=0.02)
    except TimeoutError:
        raise Refusal("search_limit") from None
    if not found:
        return Hit(-1, -1, 0)
    a = len(text[: found.start()].encode(enc))
    b = len(text[: found.end()].encode(enc))
    if found.partial:
        return Hit(-1, -1, b if b > a else 0)
    return Hit(a, b, b)


def match(data, rule, enc="utf-8", root=True):
    """@brief 在当前有效区间判断命中、匹配进展及最小结束位置。@param root 入口已限制最大窗口。"""
    # 单条响应中忽略的日志仍保留在原始证据中，不能跨过它拼出虚假的字段。
    ensure(len(data) <= MAX_WINDOW, "search_limit")
    kind = rule["kind"]
    v = rule.get("value")
    if "ignore" in rule or "prefix" in rule:
        return scoped_hit(data, rule, enc)
    if kind == "length":
        return Hit(0, v, v) if len(data) >= v else Hit(-1, -1, len(data))
    if kind in ("hex", "until"):
        needle = bytes.fromhex(v)
        start = data.find(needle)
        if start >= 0:
            end = start + len(needle)
            return Hit(start if kind == "hex" else 0, end, end)
        partial = any(data.endswith(needle[:i]) for i in range(1, len(needle)))
        return Hit(-1, -1, len(data) if partial or kind == "until" else 0)
    if kind in ("sequence", "all", "any"):
        return combine(data, rule, enc)
    return text_hit(data, rule, enc)


def combine(data, rule, enc):
    """@brief ANY 取最早结束，顺序匹配消费最小片段，ALL 仅在一个消息内成立。"""
    kind = rule["kind"]
    if kind == "all":
        # 默认使用一行，允许项目显式提供单条消息结束符。
        delim = rule.get("until", "\n").encode(enc)
        pos = 0
        while True:
            end = data.find(delim, pos)
            pending = end < 0
            stop = len(data) if pending else end + len(delim)
            hits = [match(data[pos:stop], r, enc, False) for r in rule["items"]]
            if pending:
                progress = max(h.progress for h in hits)
                return Hit(-1, -1, pos + progress if progress else 0)
            if all(h.end >= 0 for h in hits):
                return Hit(pos, stop, stop, parts=tuple((pos + h.start, pos + h.end) for h in hits))
            pos = stop
    if kind == "any":
        hits = [match(data, r, enc, False) for r in rule["items"]]
        done = [(h.end, i, h) for i, h in enumerate(hits) if h.end >= 0]
        if not done:
            return Hit(-1, -1, max(h.progress for h in hits))
        end, i, h = min(done)
        ensure(sum(x[0] == end for x in done) == 1, "ambiguous_match")
        return Hit(h.start, end, end, i)
    parts = []
    cursor = 0
    for item in rule["items"]:
        h = match(data[cursor:], item, enc, False)
        if h.end < 0:
            return Hit(-1, -1, cursor + h.progress, parts=tuple(parts))
        parts.append((cursor + h.start, cursor + h.end))
        cursor += h.end
    return Hit(parts[0][0], cursor, cursor, parts=tuple(parts))


class Budget:
    """按实际截止时刻而非线程唤醒顺序仲裁。总预算不随进展滚动。"""

    def __init__(self, now, options):
        """@brief 受理时建立总期限。@param options 各段候选毫秒或本次显式值。"""
        # 排队时还没有驱动写入，只有总时钟生效。
        self.started = now
        self.limits = {
            k: options.get(k + "_ms", v)
            for k, v in {"total": 5000, "write": 1000, "first": 2000, "gap": 500}.items()
        }
        ensure(
            all(type(n) is int and 0 < n <= 3_600_000 for n in self.limits.values()), "timeout_config"
        )
        self.total = now + self.limits["total"]
        self.phase = None
        self.deadline = self.total
        self.events = {"accepted": now}

    def enter(self, phase, now):
        """@brief 调用前已按原期限检验本次事件，只有真实推进才进入新间隔。"""
        # 提前收到的有效数据保留，其间隔从发送返回开始。
        self.phase = phase
        self.deadline = now + self.limits[phase]
        self.events[phase] = now

    def expired(self, now):
        """@brief 返回主因及同刻的次因，取消必须在检查后裁决。"""
        # 只报告最早截止，避免晚调度时把多个历史超时都报成原因。
        cutoff = min(self.deadline, self.total)
        if now < cutoff:
            return ()
        causes = []
        if cutoff == self.total:
            causes.append("total_timeout")
        if self.phase and cutoff == self.deadline:
            causes.append(self.phase + "_timeout")
        return tuple(causes)


def scoped_hit(data, rule, enc):
    """@brief 按项目指定的行首区分目标与异步输出，保留字节位置，不跨行补齐字段。"""
    base = {k: v for k, v in rule.items() if k not in {"prefix", "ignore"}}
    prefix = rule.get("prefix", "").encode(enc)
    ignore = rule.get("ignore", "").encode(enc)
    offset = 0
    progress = 0
    # 不把已忽略行计入有效进展。未确认前缀不能延后首响应期限。
    for row in data.splitlines(keepends=True):
        if not (ignore and row.startswith(ignore)) and row.startswith(prefix):
            result = text_hit(row, base, enc)
            if result.end >= 0 and (base["kind"] != "prompt" or offset + len(row) == len(data)):
                return Hit(offset + result.start, offset + result.end, offset + result.end)
            if prefix or result.progress:
                progress = offset + len(row)
        offset += len(row)
    return Hit(-1, -1, progress)

"""只解析已取回的日志行。保留原始位置，不把工具执行时间或用户描述补成业务事件。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re


_ALIASES = {
    "ts": "timestamp", "time": "timestamp", "@timestamp": "timestamp",
    "env": "environment", "requestId": "request_id", "traceId": "trace_id",
    "deploymentId": "deployment_id", "releaseId": "release_id",
    "commit_sha": "sha", "git_sha": "sha", "deployed_sha": "sha", "deployment_sha": "sha",
    "deploy_sha": "sha", "previousSha": "previous_sha", "prev_sha": "previous_sha",
    "status_code": "http_status", "http.status_code": "http_status",
}
_FIELDS = {
    "timestamp", "event", "level", "service", "environment", "region", "cluster",
    "namespace", "component", "route", "request_id", "trace_id", "deployment_id",
    "release_id", "sha", "previous_sha", "status", "http_status", "result",
}
_DATE = r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:[0-5]\d)?"
_PREFIX = re.compile(rf"^({_DATE})\s+")
_LEVEL = re.compile(r"^(DEBUG|INFO|WARN|WARNING|ERROR|FATAL|CRITICAL)\s+")
_LOGGER = re.compile(r"^([\w.-]+)(?:\s+|$)")
_PAIR = re.compile(r"""([\w.@:-]+)=("[^"\\]*(?:\\.[^"\\]*)*"|'[^']*'|[^\s"'\\]*)(?:\s+|$)""")
_SOURCE_HEADER = re.compile(
    r"\[来源 ID: (S-[0-9a-f]{32}) \| 文件: .+ \| SHA-256: [0-9a-f]{64} \| "
    r"(?:时间窗: .* \| 命中关键词: \d+/\d+ \| )?总行数: (\d{1,6})\]"
)
_DEPLOY_EVENTS = {"deploy", "deployment", "rollout", "rollback"}
_DEPLOY_SUCCESS = {"deployed", "deployment_succeeded", "deploy_success", "deploy_succeeded",
                   "deployment_success", "rollout_succeeded", "rollback_succeeded", "rollback_success"}
_SUCCESS = {"ok", "succeeded", "success", "successful", "deployed"}
_ERROR = {"error", "failed", "failure", "timeout", "timed_out", "rejected"}


def full_sha(value: object) -> str:
    """短 SHA 在不同仓库可能指向不同对象，不能用前缀把运行版本绑定到补丁。"""
    if isinstance(value, str) and value != "0" * 40 and re.fullmatch("[a-fA-F0-9]{40}", value):
        return value.lower()
    return ""


@dataclass(frozen=True)
class LogEvent:
    at: datetime
    data: dict[str, str]
    evidence_id: str
    line: int | None
    linked_by: str | None = None

    @property
    def references(self) -> tuple[str, ...]:
        return (self.evidence_id, self.linked_by) if self.linked_by else (self.evidence_id,)

    @property
    def scope(self) -> tuple[str, ...]:
        return tuple(self.data.get(key, "") for key in ("service", "environment", "region", "cluster", "namespace"))

    @property
    def deployment(self) -> bool:
        name = self.data.get("event", "").lower()
        return name in _DEPLOY_SUCCESS or name.partition("_")[0] in _DEPLOY_EVENTS

    @property
    def deployed(self) -> bool:
        name = self.data.get("event", "").lower()
        if name not in _DEPLOY_EVENTS | _DEPLOY_SUCCESS or self.error:
            return False
        outcomes = {self.data[key].lower() for key in ("status", "result") if key in self.data}
        return outcomes <= _SUCCESS if outcomes else name in _DEPLOY_SUCCESS

    @property
    def error(self) -> bool:
        if self.data.get("level", "").upper() in {"ERROR", "FATAL", "CRITICAL"}:
            return True
        if self.data.get("event", "").lower() in _ERROR | {"request_failed", "request_timeout"}:
            return True
        return any(value.lower() in _ERROR or re.fullmatch("[45][0-9]{2}", value)
                   for key, value in self.data.items() if key in {"status", "http_status", "result"})

    @property
    def time(self) -> str:
        if self.at.tzinfo is None:
            return self.at.isoformat(" ") + "（时区未知）"
        return self.at.isoformat().replace("+00:00", "Z")

    @property
    def position(self) -> str:
        return f" · 原文件第 {self.line} 行" if self.line else " · 靶场日志"


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        key = _ALIASES.get(key, key)
        if key in result:
            raise ValueError("同一日志行含有重复字段")
        result[key] = value
    return result


def _fields(line: str) -> dict:
    if line.startswith("{"):
        return json.loads(line, object_pairs_hook=_unique)
    pairs = []
    stamp = _PREFIX.match(line)
    if stamp:
        pairs.append(("timestamp", stamp[1]))
        line = line[stamp.end():]
    level = _LEVEL.match(line)
    if level:
        pairs.append(("level", level[1]))
        line = line[level.end():]
    logger = _LOGGER.match(line) if stamp and level else None
    if logger:
        pairs.append(("component", logger[1]))
        line = line[logger.end():]
    # 从当前位置连续读取完整字段。不能从 message 中挖出 ID，或按 shell 语法把 r\1 变成 r1。
    offset = 0
    fields = []
    while offset < len(line):
        match = _PAIR.match(line, offset)
        if not match:
            if logger:
                # 靶场自然语言日志只采信时间、级别和 logger。
                return _unique(pairs)
            raise ValueError("非结构化日志")
        value = match[2]
        if value.startswith('"'):
            value = json.loads(value)
        elif value.startswith("'"):
            value = value[1:-1]
        fields.append((match[1], value))
        offset = match.end()
    pairs.extend(fields)
    return _unique(pairs)


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(_DATE, value) or value.endswith("-00:00"):
        raise ValueError("时间戳格式无效")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _window_bound(value: str) -> datetime | None:
    if not value:
        return None
    if re.fullmatch(r"(?:\d{4}-\d\d-\d\d[ T])?\d\d:\d\d(?::\d\d)?", value):
        # 旧版的短时间按原文时钟做前缀比较，不能擅自套用主机时区。
        datetime.fromisoformat(value if len(value) > 8 else f"2000-01-01T{value}")
        return None
    return _timestamp(value)


def _wall_clock_matches(at: datetime, start: str, end: str) -> bool:
    wall = at.replace(tzinfo=None).isoformat(" ", timespec="microseconds")

    def prefix(value: str) -> str:
        return (wall[11:] if len(value) <= 8 else wall)[:len(value)]

    return ((not start or prefix(start) >= start.replace("T", " "))
            and (not end or prefix(end) <= end.replace("T", " ")))


def filter_log_lines(lines: list[str], start: str, end: str, request_id: str, trace_id: str) -> list[tuple[int, str]]:
    """在关键词、上下文和截断之前按业务时间和完整 ID 筛选，保留原文件位置。"""
    if not (start or end or request_id or trace_id):
        return list(enumerate(lines, 1))
    lower, upper = _window_bound(start), _window_bound(end)
    zoned = any(bound and bound.tzinfo for bound in (lower, upper))
    if zoned and any(value and (not bound or not bound.tzinfo)
                     for value, bound in ((start, lower), (end, upper))):
        raise ValueError("时间窗不能混用带时区时间和本地时间")
    if lower and upper and lower > upper:
        raise ValueError("时间窗起点晚于终点")
    if start and end and not zoned and (len(start) <= 8) == (len(end) <= 8):
        size = min(len(start), len(end))
        if start[:size].replace("T", " ") > end[:size].replace("T", " "):
            raise ValueError("时间窗起点晚于终点")
    selected = []
    for number, line in enumerate(lines, 1):
        raw = {}
        text = line.strip()
        prefix = _PREFIX.match(text)
        if request_id or trace_id or not prefix:
            try:
                raw = _fields(text)
            except (ValueError, RecursionError):
                pass
        if any(expected and (type(raw.get(key)) not in (str, int) or str(raw[key]) != expected)
               for key, expected in (("request_id", request_id), ("trace_id", trace_id))):
            continue
        if start or end:
            try:
                at = _timestamp(prefix[1] if prefix else raw.get("timestamp"))
            except (ValueError, OverflowError):
                if zoned:
                    continue
                # 保留旧格式本地时间检索的无时间戳上下文；归因时仍会排除。
            else:
                if zoned:
                    if not at.tzinfo or (lower and at < lower) or (upper and at > upper):
                        continue
                elif not _wall_clock_matches(at, start, end):
                    continue
        selected.append((number, line))
    return selected


def _parse(line: str, evidence_id: str, number: int | None) -> LogEvent | None:
    try:
        raw = _fields(line.strip())
        if "success" in raw:
            if str(raw["success"]).lower() in {"false", "0"}:
                raw["result"] = "failed"
            elif str(raw["success"]).lower() in {"true", "1"}:
                raw.setdefault("result", "success")
            else:
                return None
        data = {}
        for key, value in raw.items():
            if key not in _FIELDS or value is None:
                continue
            if type(value) not in (str, int) or (key in {"sha", "previous_sha"} and not isinstance(value, str)):
                return None
            value = str(value)
            if len(value) > 200 or not value.isprintable() or value.strip() != value:
                return None
            if value and value.lower() not in {"unknown", "null", "none", "-"}:
                data[key] = value.lower() if key in {"sha", "previous_sha"} else value
        # 构建或校验失败不属于业务异常，也不能作为部署成功记录。
        if data.get("event", "").lower().partition("_")[0] in {"build", "ci", "commit", "pipeline"}:
            return None
        at = _timestamp(data.pop("timestamp", ""))
        if at.tzinfo is not None:
            at = at.astimezone(timezone.utc)
        if not any(key in data for key in ("event", "level", "request_id", "trace_id", "status", "http_status", "result")):
            return None
        return LogEvent(at, data, evidence_id, number)
    except (ValueError, OverflowError, RecursionError):
        return None


def log_events(rows: list[dict]) -> tuple[list[LogEvent], bool, bool]:
    """重叠检索按来源和行号去重；字符截断前的最后一行可能只剩半个 ID。"""
    events = []
    seen = set()
    truncated = skipped = False
    for row in rows:
        text = row["observation"]
        if text.lstrip().startswith(("[错误]", "[无日志", "[未命中]")):
            continue
        lines = text.splitlines()
        if not lines:
            continue
        authorized = row["tool"] == "read_authorized_log"
        if authorized:
            header = _SOURCE_HEADER.fullmatch(lines[0])
            if not header or not isinstance(row["args"], dict) or header[1] != row["args"].get("source_id"):
                skipped = True
                continue
            source, total = header[1], int(header[2])
            lines = lines[1:]
        else:
            source = lines.pop(0).split(" | ")[0] if lines[0].startswith("[来源: ") else "靶场"
        if lines and lines[-1].startswith("[其他命中文件:"):
            lines.pop()
        while lines and lines[-1].startswith("... [已截断"):
            truncated = True
            if " 字符" in lines.pop() and lines:
                lines.pop()
        for line in lines:
            number = None
            if authorized:
                match = re.fullmatch(r"\s*([1-9]\d{0,5}): (.*)", line)
                if not match or int(match[1]) > total:
                    skipped = True
                    continue
                number, line = int(match[1]), match[2]
            key = (source, number or line)
            if not line.strip() or key in seen:
                continue
            event = _parse(line, row["evidence_id"], number)
            if event is not None:
                seen.add(key)
                events.append(event)
            else:
                skipped = True
    return events, truncated, skipped

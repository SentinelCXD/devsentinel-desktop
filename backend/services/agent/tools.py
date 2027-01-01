"""工具函数：纯程序实现，不调用模型。

这是工作流和 Agent 共用的"手"——查日志、搜代码这类确定的活。
后面给 Agent 用时，这些函数会包上 JSON Schema 变成 tools。
"""
from pathlib import Path

from services.agent.log_events import filter_log_lines, full_sha
from services.agent.source_store import get_source, has_authorized_sources

# 故障靶场目录
LAB_DIR = Path(__file__).parent.parent.parent / "fault_lab"
LOG_DIR = LAB_DIR / "logs"
CODE_DIR = LAB_DIR / "order-service" / "src"   # 靶场服务源码

MAX_LINES = 50       # 输出截断：日志可能几千行，全塞给模型会爆上下文
MAX_CHARS = 4000     # 字符数兜底：行数没超但单行超长（如整段 JSON）时生效
CONTEXT_LINES = 2    # 命中行前后带几行上下文


def _truncate(lines: list[str], max_lines: int) -> str:
    """统一截断：行数 + 字符数双上限。所有给模型的返回都走这里，格式一致。"""
    text = "\n".join(lines[:max_lines])
    if len(lines) > max_lines:
        text += f"\n... [已截断，共 {len(lines)} 行，只显示前 {max_lines} 行]"
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS] + f"\n... [已截断，共 {len(text)} 字符，只显示前 {MAX_CHARS} 字符]"
    return text


def _meta(name: str, score: int, kw_count: int, start: str, end: str, total: int) -> str:
    """统一的结果头部：来源 + 可选时间窗 + 命中情况。read_log / grep_logs 共用。"""
    parts = [f"来源: {name}"]
    if start or end:
        parts.append(f"时间窗: {start or '-∞'}~{end or '+∞'}")
    if kw_count:
        parts.append(f"命中关键词 {score}/{kw_count}")
    elif total:
        parts.append(f"共 {total} 行")
    return "[" + " | ".join(parts) + "]"


def _search(lines: list[str], kw: list[str], max_lines: int) -> tuple[str, int] | None:
    """在一组日志行里搜关键词。

    返回 (命中片段, 命中的不同关键词数)；无命中返回 None。
    分数 = 不同关键词数（不是命中行数）——防止单个泛词刷屏抢占结果。
    """
    hit: set[int] = set()
    matched: set[str] = set()
    for i, line in enumerate(lines):
        low = line.lower()
        line_kws = [k for k in kw if k in low]
        if line_kws:
            matched.update(line_kws)
            for j in range(max(0, i - CONTEXT_LINES), min(len(lines), i + CONTEXT_LINES + 1)):
                hit.add(j)
    if not hit:
        return None
    ordered = sorted(hit)
    return _truncate([lines[i] for i in ordered], max_lines), len(matched)


def _search_numbered(
    indexed_lines: list[tuple[int, str]], kw: list[str]
) -> tuple[list[tuple[int, str]], int] | None:
    """在保留原始行号的日志片段中检索。"""

    hit: set[int] = set()
    matched: set[str] = set()
    for index, (_, line) in enumerate(indexed_lines):
        low = line.lower()
        line_kws = [item for item in kw if item in low]
        if line_kws:
            matched.update(line_kws)
            for current in range(
                max(0, index - CONTEXT_LINES),
                min(len(indexed_lines), index + CONTEXT_LINES + 1),
            ):
                hit.add(current)
    if not hit:
        return None
    return [indexed_lines[index] for index in sorted(hit)], len(matched)


def grep_logs(service: str, keywords: list[str], max_lines: int = MAX_LINES) -> str:
    """按服务名 + 关键词过滤日志。

    返回：得分最高的命中片段（截断后，标注来源文件和命中关键词数）。
    设计要点：
    - 遍历所有日志文件评分（命中关键词数），选分数最高的；
      service 文件优先做平局 tie-break。
    - 防止单个泛词（如 "order"）在无关文件里刷屏抢占结果。
    - 返回值是给模型看的，要做截断和格式化，不是原样转发。
    """
    kw = [k.lower() for k in keywords]
    primary = LOG_DIR / f"{service}.log"

    candidates = [primary] if primary.exists() else []
    candidates += [p for p in sorted(LOG_DIR.glob("*.log")) if p != primary]
    if not candidates:
        return f"[无日志文件] {LOG_DIR}"

    best: tuple[str, int, int] | None = None  # (片段, 分数, 是否主文件)
    for i, path in enumerate(candidates):
        lines = path.read_text(encoding="utf-8").splitlines()
        result = _search(lines, kw, max_lines)
        if result is None:
            continue
        snippet, score = result
        is_primary = 1 if i == 0 else 0
        if best is None or (score, is_primary) > (best[1], best[2]):
            best = (f"{_meta(path.name, score, len(kw), '', '', 0)}\n{snippet}", score, is_primary)

    if best is None:
        return f"[日志中未命中关键词: {', '.join(keywords)}]"
    return best[0]

def _in_window(line: str, start: str, end: str) -> bool:
    """时间窗过滤：行前缀时间戳与 start/end 做字符串前缀比较。

    兼容 "15:00" 和 "2026-11-08 15:00" 两种粒度：
    短前缀按"尾部对齐"比（取行时间戳的最后 len(start) 个字符），
    长前缀按"头部对齐"比。不起作用的行（无时间戳前缀）默认放行。
    """
    ts = line[:19]  # "YYYY-MM-DD HH:MM:SS" 刚好 19 字符
    if not ts or not ts[0].isdigit():
        return True
    tod = ts[11:]  # "HH:MM:SS" 部分
    if start:
        # 短前缀（如 "15:00"）比时分秒；长前缀（含日期）比完整时间戳
        field = tod if len(start) <= 8 else ts
        if field[:len(start)] < start:
            return False
    if end:
        field = tod if len(end) <= 8 else ts
        if field[:len(end)] > end:
            return False
    return True


def read_log(service: str = "",
             keywords: list[str] = [],
             start: str = "",
             end: str = "",
             max_lines: int = MAX_LINES) -> str:
    """按 服务 → 时间窗 → 关键词 三层过滤读取日志。

    返回：命中片段（标注来源/时间窗/命中数），给模型做证据。
    跨文件搜索时附带其他命中文件列表——模型才知道还有哪些日志可查。
    所有参数可缺省：service 空 = 全目录搜索，keywords 空 = 时间窗内全部行。
    """
    if has_authorized_sources():
        return (
            "[错误] 当前调查已绑定授权日志来源，请使用 read_authorized_log 并传入 "
            "source_id；不能从未授权目录读取日志"
        )
    # ① 服务过滤：选候选文件
    primary = LOG_DIR / f"{service}.log" if service else None
    if primary and primary.exists():
        files = [primary]
    elif service:
        return f"[无日志文件] {LOG_DIR / (service + '.log')}，可省略 service 搜全部"
    else:
        files = sorted(LOG_DIR.glob("*.log"))
    if not files:
        return f"[无日志文件] {LOG_DIR}"

    kw = [k.lower() for k in keywords]
    scored: list[dict] = []   # 每个文件的命中：name / score / primary / text

    for i, path in enumerate(files):
        lines = path.read_text(encoding="utf-8").splitlines()
        total = len(lines)

        # ② 时间过滤
        if start or end:
            lines = [l for l in lines if _in_window(l, start, end)]
            if not lines:
                continue

        # ③ 关键词过滤（空关键词 = 全量返回时间窗内行）
        if kw:
            result = _search(lines, kw, max_lines)
            if result is None:
                continue
            snippet, score = result
        else:
            snippet, score = _truncate(lines, max_lines), 0

        scored.append({
            "name": path.name,
            "score": score,
            "primary": 1 if i == 0 else 0,
            "text": f"{_meta(path.name, score, len(kw), start, end, total)}\n{snippet}",
        })

    if not scored:
        if kw:
            return f"[未命中] 关键词 {keywords} 在指定范围内无结果，可换关键词或扩大时间窗"
        return f"[无日志] 时间窗 {start}~{end} 内无日志行"

    best_i = max(range(len(scored)), key=lambda i: (scored[i]["score"], scored[i]["primary"]))
    out = scored[best_i]["text"]

    # 跨文件搜索时列出其他命中文件（按得分排序），模型可据此换查
    if kw and len(files) > 1:
        others = sorted(
            (r for i, r in enumerate(scored) if i != best_i and r["score"] > 0),
            key=lambda r: -r["score"],
        )
        if others:
            names = ", ".join(f"{r['name']} ({r['score']}/{len(kw)})" for r in others)
            out += f"\n[其他命中文件: {names}]"
    return out


def read_authorized_log(
    source_id: str,
    keywords: list[str] | None = None,
    start: str = "",
    end: str = "",
    max_lines: int = MAX_LINES,
    request_id: str = "",
    trace_id: str = "",
) -> str:
    """只读取当前调查明确授权的来源，并保留原文件行号。

    source_id 由服务端注册用户选择的文件后生成。工具不接受路径，结果包含
    来源 ID、文件名、SHA-256 和 ``文件行号: 原文``，便于前端和报告回查。
    """

    try:
        if type(max_lines) is not int or not 1 <= max_lines <= 200:
            return "[错误] max_lines 必须为 1 到 200 的整数"
        if any(not isinstance(value, str) or (value and (
            not value.isprintable() or value.strip() != value or len(value) > 200
        )) for value in (start, end, request_id, trace_id)):
            return "[错误] 时间窗和关联 ID 须为最长 200 字符的单行文本"
        source = get_source(source_id)
        if source is None:
            return "[错误] source_id 不存在、未授权或格式无效，不能读取该来源"
        indexed = filter_log_lines(source["content"].splitlines(), start, end, request_id, trace_id)
        if not indexed and (request_id or trace_id):
            return f"[未命中] 来源 ID: {source_id} 在指定范围内无精确匹配，请分别核对请求与 Trace ID 或扩大时间窗"
        kw = [item.lower() for item in (keywords or []) if isinstance(item, str)]
        if kw:
            result = _search_numbered(indexed, kw)
            if result is None:
                return _truncate([
                    f"[未命中] 来源 ID: {source_id}（{source['name']}）在指定范围内"
                    f"未命中关键词 {keywords}，可换关键词或扩大时间窗"
                ], 1)
            indexed, score = result
        else:
            if not indexed:
                return _truncate([
                    f"[无日志] 来源 ID: {source_id}（{source['name']}）"
                    f"在时间窗 {start}~{end} 内无日志行"
                ], 1)
            score = 0
        header = (
            f"[来源 ID: {source_id} | 文件: {source['name']} | "
            f"SHA-256: {source['sha256']} | 时间窗: {start or '-∞'}~{end or '+∞'} | "
            f"命中关键词: {score}/{len(kw)} | 总行数: {source['lines']}]"
        )
        return _truncate([header, *(f"{index:>6}: {line}" for index, line in indexed)], max_lines + 1)
    except Exception as exc:
        return f"[错误] 授权日志读取失败: {type(exc).__name__}: {str(exc)[:300]}"

CODE_CONTEXT_LINES = 3  # 代码命中行前后各带 3 行（比日志多，代码要上下文才能看懂）


def search_code(query: str, max_lines: int = 30) -> str:
    """在靶场服务源码里做子串搜索，返回 文件:行号 + 上下文片段。

    返回格式：
        src/db.py:14: POOL_MAX = 1
        （命中行带行号，前后各 CODE_CONTEXT_LINES 行上下文，文件间分隔）
    给 Agent 用：模型拿到"文件:行号"才能指认证据位置。
    """
    if not CODE_DIR.exists():
        return f"[无代码目录] {CODE_DIR}"

    q = query.lower()
    hits: list[str] = []
    hit_count = 0

    for path in sorted(CODE_DIR.glob("*.py")):
        lines = path.read_text(encoding="utf-8").splitlines()
        rel = path.relative_to(CODE_DIR.parent)  # src/db.py

        # 收集命中行号（含上下文）
        hit_idx: set[int] = set()
        for i, line in enumerate(lines):
            if q in line.lower():
                hit_count += 1
                for j in range(max(0, i - CODE_CONTEXT_LINES), min(len(lines), i + CODE_CONTEXT_LINES + 1)):
                    hit_idx.add(j)

        if not hit_idx:
            continue

        # 输出 文件:行号: 内容，上下文块间用 -- 分隔
        ordered = sorted(hit_idx)
        block = [f"--- {rel} ---"]
        prev = -2
        for idx in ordered:
            if idx != prev + 1:
                block.append("  ...")
            block.append(f"{idx + 1:>4}: {lines[idx]}")
            prev = idx
        hits.append("\n".join(block))

    if not hits:
        return f"[代码中未命中: {query}] 可尝试更短的关键词或搜函数名/变量名"

    body = "\n\n".join(hits)
    body = _truncate(body.splitlines(), max_lines)
    return f"[代码搜索: {query} | {hit_count} 处命中]\n{body}"


REPO_DIR = LAB_DIR / "order-service"   # 靶场 git 仓库
GIT_CONTEXT_LINES = 2


def _git(args: list[str]) -> str:
    """在靶场仓库执行 git 命令，输出统一截断。不允许任意参数——白名单子命令。"""
    import subprocess
    try:
        if not (REPO_DIR / ".git").exists():
            # Git 会向上寻找仓库，缺少独立靶场时不能误把桌面项目当成业务代码。
            return "[错误] 未找到独立的 order-service 靶场仓库"
        out = subprocess.run(
            ["git", "-C", str(REPO_DIR), *args],
            capture_output=True, text=True, timeout=10,
        )
    except subprocess.TimeoutExpired:
        return "[错误] git 命令超时"
    except (OSError, UnicodeError) as exc:
        return f"[错误] git 读取失败: {type(exc).__name__}"
    if out.returncode != 0:
        return f"[错误] git {' '.join(args)}: {out.stderr.strip()[:300]}"
    return out.stdout.strip()


def git_log(max_count: int = 10) -> str:
    """查看最近提交历史：每条一行 hash + 信息。

    排查"最近改了什么"的第一步——对应 git log --oneline。
    """
    out = _git(["log", "--oneline", f"-{min(max_count, 30)}"])
    if out.startswith("[错误]"):
        return out
    return f"[git log 最近 {max_count} 条]\n{out or '(空仓库)'}"


def git_show(commit: str, max_lines: int = 80, previous_sha: str | None = None) -> str:
    """有上版部署记录时比较两个提交的树，支持跨提交发布和反向回滚。"""
    if (not isinstance(commit, str) or not 4 <= len(commit) <= 40
            or not all(c in "0123456789abcdef" for c in commit.lower())):
        return "[错误] 非法 commit，应为 4~40 位 hex（如 783f100）"
    if type(max_lines) is not int or max_lines < 1:
        return "[错误] max_lines 必须为正整数"
    flags = ["--no-ext-diff", "--no-textconv", "--no-color", "--stat", "--patch",
             f"--unified={GIT_CONTEXT_LINES}"]
    if previous_sha is not None:
        previous, target = full_sha(previous_sha), full_sha(commit)
        if not previous or not target:
            return "[错误] 对比发布需要 previous_sha 和 commit 均为完整的 40 位提交 SHA"
        # 拒绝标签、树对象或无法解析的对象；返回头只能使用 Git 解析出的提交身份。
        resolved = _git(["rev-parse", f"{previous}^{{commit}}", f"{target}^{{commit}}"])
        if resolved.startswith("[错误]"):
            return resolved
        if resolved.splitlines() != [previous, target]:
            return "[错误] 发布基线或目标与实际提交不一致，请核对部署仓库和完整 SHA"
        diff = _git(["diff", *flags, previous, target, "--"])
        if diff.startswith("[错误]"):
            return diff
        if not diff:
            return f"[未命中] {previous} → {target} 之间无文件差异，请核对配置和运行环境"
        return _truncate([f"[git diff {previous}..{target}]", f"commit {target}",
                          f"previous {previous}", *diff.splitlines()], max_lines + 1)
    diff = _git([
        "show", "--no-notes", *flags,
        "--format=commit %H%nparents %P%ncommitted %cI%nsubject %s",
        f"{commit.lower()}^{{commit}}", "--",
    ])
    if diff.startswith("[错误]"):
        return diff
    if not diff.startswith(f"commit {commit.lower()}"):
        return "[错误] 返回的 Git 提交与指定 SHA 不一致，请用 git_log 核对"
    return _truncate([f"[git show {commit}]", *diff.splitlines()], max_lines + 1)


TICKET_DIR = LAB_DIR / "tickets"   # 工单草稿落盘目录（write 级工具的副作用）


def draft_ticket(title: str, severity: str, root_cause: str, suggested_fix: str) -> str:
    """起草故障工单：把根因结论整理成 markdown 落盘到 tickets/ 目录。

    write 级工具（有副作用：写文件），Agent 循环会先请求人工审批再执行。
    返回文件路径 + 工单全文，模型可把路径告诉用户。
    """
    from datetime import datetime
    import re as _re

    try:
        TICKET_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        # 标题转文件名：非安全字符替换成 _，限长防路径爆炸
        slug = _re.sub(r"[^\w-]+", "_", title).strip("_")[:30] or "ticket"
        path = TICKET_DIR / f"{ts}_{slug}.md"
        content = (
            f"# {title}\n\n"
            f"- 严重程度: {severity}\n"
            f"- 创建时间: {datetime.now():%Y-%m-%d %H:%M:%S}\n"
            f"- 来源: DevSentinel Agent\n\n"
            f"## 根因分析\n\n{root_cause}\n\n"
            f"## 修复建议\n\n{suggested_fix}\n"
        )
        path.write_text(content, encoding="utf-8")
    except OSError as e:
        return f"[错误] 工单写入失败: {e}"
    return f"[工单已创建] {path.name}（目录 {TICKET_DIR}）\n\n{content}"

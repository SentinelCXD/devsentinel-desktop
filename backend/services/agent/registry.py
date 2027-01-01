"""工具注册表：把 Python 函数变成"模型可调用的工具"。

三件套：
1. 参数模型（Pydantic）：既是入参校验器，又自动生成 JSON Schema
2. TOOL_REGISTRY：工具名 → {函数, 参数模型, 描述}
3. call_tool：按名字分发调用，把"模型给的 JSON"翻译成 Python 调用

模型侧只看到 tool_schemas() 输出的说明书；执行侧只调 call_tool()。
新增工具 = 写一个函数 + 一个 Args 模型 + 注册一行。
"""
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

import re

from .doc_search import search_docs
from .skills import load_skill
from .tools import read_log, read_authorized_log, search_code, git_log, git_show, draft_ticket

# ---------- 参数模型：描述就是给模型看的工具说明 ----------

class ReadLogArgs(BaseModel):
    """read_log 的入参：按服务/时间窗/关键词过滤日志。"""
    service: str = Field(
        default="",
        description=(
            "目标服务名，对应日志文件名（如 'order-service' 对应 order-service.log）。"
            "【重要限制】一旦填入就只搜索这一个文件，其他日志完全不搜索；"
            "只有用户明确指定日志所属服务时才填，故障发生在某个接口不等于日志只在该文件中。"
            "无法确定、需要全局排查或未找到证据时，留空搜索全部日志文件。"
        )
    )
    keywords: list[str] = Field(
        default_factory=list,
        description=(
            "日志关键词（如 timeout、total=、ERROR），采用不区分大小写的子串匹配，不支持正则。"
            "多个关键词之间是 OR 关系，无需同时出现；按命中的不同关键词数选择最佳文件。"
            "建议传 1 至 4 个核心英文术语或错误片段。留空返回时间窗内全部行。"
        )
    )
    start: str = Field(
        default="",
        description="时间窗起点，如 '15:00' 或 '2026-11-08 15:00:11'。留空不限，没有时间戳的行不会被过滤掉",
    )
    end: str = Field(
        default="",
        description="时间窗终点，格式同 start。留空不限，没有时间戳的行不会被过滤掉",
    )
    max_lines: int = Field(
        default=50,
        description=(
            "单次最多返回的行数限制（默认 50 行），用于防止超长输出爆上下文。"
            "【防截断机制】若返回结果带有截断提示且未看全，可适当调大此值；"
            "若内容过于冗杂，应考虑收窄检索范围或更换精准工具，切勿盲目无限放大。"
        )
    )


class ReadAuthorizedLogArgs(BaseModel):
    """只读取当前调查已授权的单个日志来源。"""

    source_id: str = Field(
        min_length=34,
        max_length=34,
        description=(
            "服务端为用户明确选择的文件生成的完整来源 ID，格式为 S- 加 32 位小写十六进制字符。"
            "只能使用系统提供的 ID，不能传本机路径、文件名或猜测的 ID。"
        ),
    )
    keywords: list[str] = Field(
        default_factory=list,
        description=(
            "日志关键词，大小写不敏感的子串 OR 匹配；留空返回时间窗内的行。"
            "未命中时换短关键词或扩大时间窗。"
        ),
    )
    start: str = Field(
        default="",
        description="含起点。优先传带时区 ISO 时间如 2026-11-08T15:00:11Z，仅匹配带时区记录。15:00 或 2026-11-08 15:00:11 按原文时钟筛选。查窗口前部署时留空。",
    )
    end: str = Field(
        default="",
        description="含终点；格式与 start 一致，不混用有无时区的时间。留空不限。",
    )
    request_id: str = Field(
        default="", max_length=200,
        description="精确匹配 JSONL 或 key=value 的 request_id/requestId，区分大小写，不搜消息正文。未命中可留空改查 Trace。",
    )
    trace_id: str = Field(
        default="", max_length=200,
        description="精确匹配 trace_id/traceId。与 request_id 同时传入时要求同一行命中两者；补查上下游时只传一个 ID。",
    )
    max_lines: int = Field(
        default=50,
        ge=1,
        le=200,
        description="最多返回的原文行数；结果保留原文件行号，超出时会显式标记截断。",
    )


class SearchDocsArgs(BaseModel):
    """限制单次检索规模，避免空白查询与过量候选占用上下文。"""
    query: str = Field(
        min_length=1,
        description=(
            "要检索的故障问题，可包含服务名、故障现象、报错或配置项。"
            "用于查找参考资料；未找到有效证据时可针对缺口改写问题。"
            "也可填写返回的完整 doc#chunk（如 zero-price-orders#H2.p2）精确补查正文。"
        ),
    )
    top_k: int = Field(
        default=3,
        ge=1,
        le=5,
        description=(
            "最多返回的候选片段数量，默认 3，允许 1 至 5。"
            "返回的片段不保证相关，也不代表当前故障根因已确认。"
        ),
    )

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query 不能只包含空白字符")
        return value


class SearchCodeArgs(BaseModel):
    """search_code 的入参：在服务源码里搜字符串。"""
    query: str = Field(
        description=(
            "代码搜索词：支持函数名、变量名、常量名或核心代码片段（如 POOL_MAX、dec_stock、timeout）。"
            "【匹配规则】采用纯子串匹配（不支持正则表达式），不区分大小写。"
            "【排查建议】若首次搜索无结果，切勿盲目加长表达式，应主动**缩短或精简关键词**（例如将复杂的长函数名拆为核心名词或动作词）后再次尝试。"
        )
    )
    max_lines: int = Field(
        default=30,
        description=(
            "单次最多返回的代码行数（默认 30 行）。"
            "若结果带有 '已截断' 标记且关键代码未看全，可适当调大；"
            "若结果噪音太大，应精简 query 缩小搜索范围，不要盲目放大此参数。"
        )
    )


class GitLogArgs(BaseModel):
    """git_log 的入参：看最近提交历史。"""
    max_count: int = Field(
        default=10,
        description=(
            "最多查看的提交历史条数限制（默认 10 条，上限为 30 条）。"
            "【防超载机制】用于控制 git_log 的返回广度，即使传入大于 30 的值也强制截断为 30 条。"
            "未找到相关提交可适当调大，仍未命中就补查部署日志。历史列表不证明上线，也不能排除其他发布。"
        )
    )

class GitShowArgs(BaseModel):
    """单次提交或部署前后两个版本的差异。"""

    commit: str = Field(
        description=(
            "目标 commit 的 hash 值（必须是 4 到 40 位的十六进制字符串，如 783f100），"
            "使用靶场 git_log 中的 hash 或同一服务部署日志中的完整 SHA；不支持 HEAD~1、分支名或路径。"
            "未命中时核对服务、仓库和版本，不要改用最近一次提交代替部署版本。"
        )
    )

    previous_sha: str | None = Field(
        default=None,
        pattern=r"^[a-fA-F0-9]{40}$",
        description=(
            "对比整次发布或回滚时，填同一部署记录中明确给出的上版 previous_sha，"
            "此时 commit 也必须是完整的 40 位目标 SHA。未知时省略，仅查看单次提交，"
            "不要推测上版；未命中时核对仓库和两个部署版本。"
        ),
    )
    max_lines: int = Field(
        default=80,
        ge=1,
        description=(
            "单次最多返回的 diff 代码行数限制（默认 80 行）。"
            "【防截断机制】若返回结果包含 '已截断' 提示且关键改动未看全，可适当调大此值；"
            "若单次改动范围过大导致噪音淹没核心逻辑，建议结合 git_log 寻找更小的单点提交，切勿盲目无限放大此参数。"
        )
    )

    @field_validator("commit")
    @classmethod
    def validate_commit_hash(cls, v: str) -> str:
        # 校验是否为 4~40 位的十六进制字符
        if not re.fullmatch(r"^[0-9a-fA-F]{4,40}$", v):
            raise ValueError(
                f"非法的 commit 格式: '{v}'。"
                "git_show 仅接受 4~40 位十六进制 commit hash（严禁使用 HEAD~1 等相对写法），请先通过 git_log 获取合法的 hash。"
            )
        return v


class DraftTicketArgs(BaseModel):
    """draft_ticket 的入参：把诊断结论整理成故障工单。"""
    title: str = Field(
        description=(
            "工单标题：一句话概括故障（如 '订单服务 503：连接池耗尽'）。"
            "标题会作为文件名的一部分，请控制在 30 字以内并避免特殊字符。"
        )
    )
    severity: Literal["low", "medium", "high", "critical"] = Field(
        description=(
            "严重程度：low（轻微）/ medium（一般）/ high（严重）/ critical（致命）。"
            "依据故障影响面和证据的置信度综合判断。"
        )
    )
    root_cause: str = Field(
        description=(
            "根因分析正文：必须引用具体证据（日志行、文件:行号、commit hash），"
            "不要凭空猜测。这是工单的核心内容。"
        )
    )
    suggested_fix: str = Field(
        description="修复建议：具体可执行的改法（改哪个文件/配置/代码），可含验证步骤。"
    )


class LoadSkillArgs(BaseModel):
    """load_skill 的入参：取一本排查手册的全文。"""
    name: str = Field(
        description=(
            "手册名称，必须从系统提示的「可用排查手册」清单中原样选择"
            "（如 'mysql-troubleshooting'），不支持模糊匹配。"
            "清单里没有与故障相关的手册时不要调用本工具。"
        )
    )


# ---------- 注册表 ----------

TOOL_REGISTRY: dict[str, dict] = {
    "read_log": {
        "level": "read",
        "func": read_log,
        "args_model": ReadLogArgs,
        "description": (
            "按服务名、时间窗和关键词过滤业务日志，返回命中片段及来源文件标注。"
            "【输出限制】每次仅返回命中不同关键词数量最多的 1 个日志文件，避免上下文过载。"
            "【未命中或无有效证据时的排查调整策略】请按以下顺序换方式再查："
            "1) 放宽范围：若指定了 service，将其置空改为全局跨服务搜索；"
            "2) 精简/替换关键词：因底层采用不区分大小写的纯子串 OR 匹配（不支持正则），切勿堆砌长词，应缩短或精简为 1~2 个更通用的英文错误词（如 ERROR、timeout、fail）；"
            "3) 扩大时间窗：放宽 start 或 end 时间限制；"
            "4) 切换工具：若上述调整后仍无果，停止死磕日志，转而调用代码检索或 Git 变更工具（git_log）排查。"
        )
    },
    "read_authorized_log": {
        "level": "read",
        "func": read_authorized_log,
        "args_model": ReadAuthorizedLogArgs,
        "description": (
            "读取本次调查中用户明确授权的单个日志文件，返回稳定来源 ID、文件名、"
            "SHA-256、原文件行号和受限原文。文件授权存在时必须优先使用本工具；"
            "不能把路径或文件名当作 source_id，也不能跨调查读取来源。"
            "未命中、时间窗为空或来源失效时保留错误状态并调整查询，不猜测其他文件。"
        ),
    },
    "search_code": {
        "level": "read",
        "func": search_code,
        "args_model": SearchCodeArgs,
        "description": (
            "在服务源码的 src/ 目录下搜索指定的字符串或代码片段（仅匹配 .py 文件），"
            "返回 '文件:行号 + 上下文片段' 样式的真实输出。"
            "【使用时机】当你通过日志或 Git 提交历史锁定了可疑模块，需要定位具体代码根因时使用。"
            "【未命中降级策略】若未搜索到目标代码：1) 检查关键词是否拼写过细或带了动态变量；"
            "2) 尝试精简或拆分搜索词（如将长函数名拆为核心关键字）；"
            "3) 若代码中确实没有，请转而检查配置文件或通过 git_log 排查近期变更。"
        )
    },
    "git_log": {
        "level": "read",
        "func": git_log,
        "args_model": GitLogArgs,
        "description": (
            "查看靶场仓库最近的提交历史（返回 hash + 提交信息）。"
            "【触发时机】当日志与源码检索无法解释故障、怀疑是最近代码变更引入时使用。"
            "【后续与筛选策略】获取历史后，切忌只看最显眼的第一条；应仔细比对 Commit Message，若发现与故障现象高度相关的提交（如涉及重构、配置或底层调整），下一步必须立即调用 git_show 查看其详细改动明细。"
        )
    },
    "git_show": {
        "level": "read",
        "func": git_show,
        "args_model": GitShowArgs,
        "description": (
            "查看 order-service 靶场的提交与受限 diff。核对发布时优先查部署记录中的 SHA。"
            "已知上版时应比较上版到目标的差异，否则检查父提交。"
            "单个提交不能代表跨多次提交的发布差异，提交时间不能代替部署时间。"
        )
    },
    "load_skill": {
        "level": "read",
        "func": load_skill,
        "args_model": LoadSkillArgs,
        "description": (
            "获取指定排查手册的全文。系统提示里只列了手册名称和一句话描述，"
            "需要系统性排查步骤/命令参考时用本工具加载对应手册。"
            "【使用时机】故障症状与某本手册的描述相关（如数据库连接池、K8s Pod 异常），"
            "或常规排查卡壳需要方法论时。"
            "【注意】手册是参考资料，最终结论仍必须引用日志/代码证据，不能只凭手册下判断。"
        )
    },
    "draft_ticket": {
        "level": "write",   # 写文件副作用：执行前必须人工审批（HITL）
        "func": draft_ticket,
        "args_model": DraftTicketArgs,
        "description": (
            "起草故障工单：把诊断结论整理成 markdown 工单并保存到 tickets/ 目录。"
            "【使用时机】根因分析完成、证据充分后调用，作为排查的最终产出。"
            "【注意】此工具为 write 级，执行前需要用户审批；根因分析必须引用具体证据，"
            "证据不足时先继续排查（read_log / search_code / git_log），不要提前开单。"
        )
    },
    "search_docs": {
        "level": "read",
        "func": search_docs,
        "args_model": SearchDocsArgs,
        "description": (
            "检索故障复盘和参考资料，返回带 doc#chunk 引用的候选片段。"
            "当需要相关排查经验或证据线索时使用。"
            "融合向量与关键词检索；返回内容可能包含合成干扰案例或待审阅草稿。"
            "资料只能提供排查线索，最终根因仍需当前日志、代码或变更证据支持。"
            "未返回有效资料时可改写查询；执行失败不代表知识库没有相关资料。"
            "Related 仅列出同小节分片名称；若证据被截断或需要其他分片，"
            "把目标 doc#chunk 填入 query 补查，拿到正文后才能引用。"
        ),
    },
}


def tool_schemas() -> list[dict]:
    """生成 OpenAI tools 参数格式的 schema 列表，直接喂给 chat.completions 的 tools=。"""
    schemas = []
    for name, spec in TOOL_REGISTRY.items():
        params = spec["args_model"].model_json_schema()
        # model_json_schema 会带 $defs/title 等，OpenAI 只要 properties/required
        schemas.append({
            "type": "function",
            "function": {
                "name": name,
                "description": spec["description"],
                "parameters": params,
            },
        })
    return schemas


def call_tool(name: str, arguments: dict) -> str:
    """按名字分发调用工具。

    返回值永远是字符串——成功是结果，失败是给模型的错误提示。
    不抛异常：错误要喂回模型让它修正参数重试，异常会中断 Agent 循环。
    """
    spec = TOOL_REGISTRY.get(name)
    if spec is None:
        return f"[错误] 未知工具: {name}。可用工具: {', '.join(TOOL_REGISTRY)}"

    if not isinstance(arguments, dict):
        return f"[错误] arguments 必须是 JSON 对象，收到: {type(arguments).__name__}"

    try:
        args = spec["args_model"].model_validate(arguments)
    except ValidationError as e:
        # 把校验错误压缩成模型能看懂的一行提示
        problems = "; ".join(
            f"{'.'.join(str(l) for l in err['loc'])}: {err['msg']}" for err in e.errors()
        )
        return f"[错误] 参数校验失败: {problems}。请修正后重试"

    try:
        return spec["func"](**args.model_dump())
    except Exception as e:
        return f"[错误] 工具执行异常: {type(e).__name__}: {e}"


def tool_level(name: str) -> str:
    """本地工具的权限级别：read / write / danger。

    未知工具返回 'write'（fail-closed：不确定就当有副作用，走审批）。
    """
    spec = TOOL_REGISTRY.get(name)
    return spec.get("level", "write") if spec else "write"

"""隔离实验的工单结构，独立于生产工具的参数契约。"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


NonEmptyText = Annotated[str, Field(min_length=1)]


class TicketDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: NonEmptyText = Field(description="工单标题")
    root_cause: NonEmptyText = Field(description="本次证据支持的根因说明")
    suggested_fix: NonEmptyText = Field(description="修复建议与后续验证步骤")
    evidence: list[NonEmptyText] = Field(
        min_length=1,
        description="引用独立证据表中的 ID；此字段的结构校验不判断证据是否支持根因",
    )

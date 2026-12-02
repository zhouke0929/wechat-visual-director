"""Explicit host decisions for themed foundation blocks (not component slots)."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .brief_errors import BriefDecisionError
from .parser import ParsedArticle


class BasicRoleAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    block_id: str = Field(pattern=r"^block-\d{3,}$")
    role: Literal["lead", "conclusion", "key_points", "action_checklist", "case_points"]


def bind_basic_roles(assignments: list[BasicRoleAssignment], parsed: ParsedArticle,
                     reserved: set[str]) -> dict[str, str]:
    blocks = {block.id: block for block in parsed.blocks}
    bound: dict[str, str] = {}
    has_opening = False
    for i, choice in enumerate(assignments):
        path = f"basic_roles[{i}]"
        block = blocks.get(choice.block_id)
        if block is None or choice.block_id in reserved or choice.block_id in bound:
            raise BriefDecisionError(path + ".block_id", "请选择存在且未被其他角色或明确普通正文占用的原文块")
        opening = choice.role in {"lead", "conclusion"}
        expected = "paragraph" if opening else "unordered_list"
        if block.type != expected:
            raise BriefDecisionError(path + ".role", f"{choice.role} 只能绑定 {expected} 类型原文")
        if opening and has_opening:
            raise BriefDecisionError(path + ".role", "一篇文章最多指定一处开篇导读或开篇结论")
        has_opening |= opening
        bound[block.id] = choice.role
    return bound

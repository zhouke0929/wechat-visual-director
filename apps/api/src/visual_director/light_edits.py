"""Bounded, reversible edits to an imported manuscript's plain paragraphs."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from itertools import combinations
from typing import Any

from .parser import (
    DECORATIVE_BULLET_RE,
    HORIZONTAL_RULE_RE,
    ORDERED_RE,
    SOURCE_PREFIX_RE,
    UNORDERED_RE,
    ParsedArticle,
)

MAX_LIGHT_EDITS = 5
MAX_LIGHT_EDIT_CHARS = 180

# Check the whole paragraph, not just the proposed substring. A quote, link,
# inline annotation or number can start outside the supplied original.
_PROTECTED = re.compile(
    r"""[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff"'“”‘’「」『』《》【】#*_`~|<>\[\]\\@]"""
    r"|[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]|://|www\.", re.I,
)
_CHINESE_DIGITS = "零〇一二两三四五六七八九十百千万亿"
_CREDIT = re.compile(
    rf"^(?:图(?:片|表)?(?:\s*[\d{_CHINESE_DIGITS}]+)?|图注|图源|参考文献|参考资料|"
    r"(?:本文|原文|图片?|图表|内容|文字|图文)来源)\s*[:：.．、｜]"
)

# A lexical check, deliberately limited to the quantity and its adjacent
# qualifiers. More distant conditions and meaning still need editorial judgment.
_LIMIT = (
    r"(?:不得|不能|不可|不应|不|未)?(?:超过|高于|低于|大于|小于|少于|多于|等于|达到|满|足)"
    r"|仅限|只限|限|至少|至多|最多|最少|仅有|只有|约|[≤≥≈]"
)
_UNIT = (
    r"(?:[a-zA-Zμµ％%‰℃℉°²³]+|个百分点|个?(?:小时|星期|月|人)|分钟|人民币|美元|欧元|"
    r"(?:摄氏|华氏)?度|(?:平方)?[公英海]里|英[尺寸]|"
    r"(?:平方|立方)?[微毫厘分千公]?(?:米|升|克|瓦|秒)|"
    r"[年周日天时分倍元斤吨岁成份张次名位个件台本条只辆套杯瓶袋盒遍])"
)
_UNLISTED_UNIT = re.compile(r"\s*([\u3400-\u9fff]{0,2})")
_QUANTITY = re.compile(
    rf"(?:(?P<limit>{_LIMIT})\s*)?"
    rf"(?P<value>[¥￥$€£]?[-+−]?(?:\d+(?:[.:：,/-]\d+)*(?:\s*[万亿])?|[{_CHINESE_DIGITS}半]+))"
    rf"(?:\s*(?P<unit>{_UNIT}(?:\s*[/／]\s*{_UNIT})?))?"
    r"(?P<tail>(?:及?以[上下内外]|左右))?"
)


def _quantities(text: str) -> list[str]:
    result = []
    for m in _QUANTITY.finditer(text):
        # 一 can be grammatical (一起、要做的一件事情). Only skip indefinite
        # uses in running prose; explicit limits and terminal counts still bind.
        following = text[m.end():m.end() + 1]
        if (m["value"] == "一" and not m["limit"] and not m["tail"] and
                (not m["unit"] or (m["unit"] in {"个", "件"} and following.isalpha()))):
            continue
        token = m.group()
        if not m["unit"] and not m["tail"]:
            # Look past unit spacing without advancing the quantity scanner.
            token += _UNLISTED_UNIT.match(text, m.end()).group(1)
        result.append(token)
    return result


def _plain(text: str) -> bool:
    return (
        0 < len(text) <= 6000 and text == text.strip() and not _PROTECTED.search(text)
        and not any(rule.match(text) for rule in (
            ORDERED_RE, UNORDERED_RE, DECORATIVE_BULLET_RE, HORIZONTAL_RULE_RE, SOURCE_PREFIX_RE, _CREDIT,
        ))
    )


def _valid_span(text: Any) -> bool:
    return (
        isinstance(text, str) and 0 < len(text) <= MAX_LIGHT_EDIT_CHARS and text == text.strip()
        and any(unicodedata.category(c)[0] in "LNPS" for c in text)
    )


def _unique_at(text: str, phrase: str, start: int) -> bool:
    # str.count misses overlapping occurrences.
    return start >= 0 and text.find(phrase) == start == text.rfind(phrase)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _checked_variant(source: str, siblings: list[dict], candidate: dict) -> str | None:
    # Every partial restore must work too. At most 5 edits per article, so
    # introducing the fifth requires checking at most 16 combinations.
    numbers = _quantities(source)
    for size in range(len(siblings) + 1):
        for group in combinations(siblings, size):
            edits = (*group, candidate)
            text = source
            for r in sorted(edits, key=lambda row: row["offset"], reverse=True):
                start = r["offset"]
                text = text[:start] + r["replacement"] + text[start + len(r["original"]):]
            if not _plain(text) or _quantities(text) != numbers:
                return None
            if any(text.find(r["replacement"]) != text.rfind(r["replacement"]) for r in edits):
                return None
    return text  # last group includes all siblings


def prepare_light_edits(
    parsed: ParsedArticle, suggestions: Any, *, protected: set[str] | None = None,
) -> tuple[dict[str, str], list[dict]]:
    """Match against untouched blocks only. Bad suggestions do not veto other edits."""
    changes: dict[str, str] = {}
    records: list[dict] = []
    if not isinstance(suggestions, list) or not suggestions:
        return changes, records
    paragraphs = {
        b.id: b.content for b in parsed.blocks
        if b.type == "paragraph" and not (protected and b.id in protected) and _plain(b.content)
    }
    for item in suggestions:
        if not isinstance(item, dict) or item.keys() != {"block_id", "original", "replacement"}:
            continue
        block_id, old, new = (item.get(key) for key in ("block_id", "original", "replacement"))
        if not isinstance(block_id, str) or block_id not in paragraphs:
            continue
        if not _valid_span(old) or not _valid_span(new) or old == new:
            continue
        # A punctuation correction is fine; replacing prose with only punctuation
        # or invisible characters would effectively delete the author's sentence.
        if (any(c.isalnum() for c in old)
                and not any(c.isalnum() or unicodedata.category(c).startswith("S") for c in new)):
            continue
        source = paragraphs[block_id]
        start = source.find(old)
        if not _unique_at(source, old, start):
            continue
        siblings = [r for r in records if r["block_id"] == block_id]
        if any(start < r["offset"] + len(r["original"]) and r["offset"] < start + len(old)
               for r in siblings):
            continue
        candidate = {
            "id": f"light-{len(records) + 1}", "block_id": block_id, "original": old, "replacement": new,
            "status": "active", "offset": start,
        }
        after = _checked_variant(source, siblings, candidate)
        if after is None:
            continue
        changes[block_id] = after
        records.append(candidate)
        if len(records) == MAX_LIGHT_EDITS:
            break
    for r in records:
        text = changes[r["block_id"]]
        r.update(offset=text.index(r["replacement"]), digest=_digest(text))
    return changes, records


def _aligned(record: dict, text: Any) -> bool:
    return (
        isinstance(text, str) and record["digest"] == _digest(text)
        and _unique_at(text, record["replacement"], record["offset"])
    )


def reconcile_manual(records: list[dict], block_id: str, before: Any, after: Any) -> list[dict]:
    """Require a unique match anchored in an unchanged prefix or suffix.

    A match somewhere else could be a move, or text the author typed. Once
    detached, an edit never becomes restorable again, even if retyped verbatim.
    """
    updated = [r.copy() for r in records]
    for r in updated:
        if r["block_id"] != block_id or r["status"] != "active":
            continue
        phrase, start = r["replacement"], r["offset"]
        if isinstance(after, str) and _aligned(r, before):
            pos = after.find(phrase)
            if _unique_at(after, phrase, pos) and (
                before[:start] == after[:pos] or before[start:] == after[pos:]
            ):
                r.update(offset=pos, digest=_digest(after))
                continue
        r["status"] = "manual"
    return updated


def restore_light_edits(
    records: list[dict], blocks: dict[str, Any], ids: list[str],
) -> tuple[dict[str, str], list[dict]]:
    """Restore the requested active spans as one operation, keeping sibling offsets current."""
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
        raise ValueError("请选择要恢复的改句。")
    selected = set(ids)
    active = [r for r in records if r["status"] == "active" and r["id"] in selected]
    if len(selected) != len(ids) or {r["id"] for r in active} != selected:
        raise ValueError("改句已变化，请刷新后重新选择。")

    updated = [r.copy() for r in records]
    changes: dict[str, str] = {}
    for block_id in {r["block_id"] for r in active}:
        text = blocks.get(block_id)
        siblings = [r for r in updated if r["block_id"] == block_id and r["status"] == "active"]
        if not all(_aligned(r, text) for r in siblings):
            raise ValueError("正文已变化，请刷新后再恢复。")
        shift = 0
        for r in sorted(siblings, key=lambda entry: entry["offset"]):
            r["offset"] += shift
            if r["id"] in selected:
                start = r["offset"]
                old, new = r["original"], r["replacement"]
                text = text[:start] + old + text[start + len(new):]
                r["status"] = "restored"
                shift += len(old) - len(new)
        changes[block_id] = text
        for r in siblings:
            r["digest"] = _digest(text)
            # A manual insertion next to a restored span may now form a second
            # occurrence of another edit, even though the input was unambiguous.
            if r["status"] == "active" and not _unique_at(text, r["replacement"], r["offset"]):
                r["status"] = "manual"
    return changes, updated

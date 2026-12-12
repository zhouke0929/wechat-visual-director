"""Article-bound cover generation and historical host request identity."""
from __future__ import annotations

from typing import Any

from .cover_concept import TITLE_THEME_FALLBACK
from .cover_geometry import COVER_MASTER_RATIO, HEADLINE_SIZE_LABEL, MASTER_SIZE_LABEL
from .image_intent import image_source_fingerprint, scene_source_changed
from .image_provider import ImageProviderError, build_cover_prompt
from .parser import ParsedArticle
from .publication import hash_json, sha256_text
from .visual_dna import resolve_article_image_direction


def title_theme_cover_brief(task: dict, plan: dict) -> dict[str, Any]:
    """A fresh allowlist: no stale scene, evidence, body slot, or editorial narrative."""
    theme = plan.get("visual_system") or plan.get("style_mode")
    return {
        "cover_generation_basis": TITLE_THEME_FALLBACK,
        "title": task["title"],
        "article_type": task["article_type"],
        "visual_system": theme,
        "image_art_direction": plan.get("image_art_direction") or resolve_article_image_direction(
            visual_system=theme, article_type=task["article_type"],
        ),
    }


def build_cover_brief(task: dict, plan: dict, *, reuse_sources: list[dict],
                      parsed: ParsedArticle | None = None) -> dict[str, Any]:
    metadata = plan.get("editorial_brief_metadata") or {}
    concept = plan.get("cover_concept")
    if concept:
        # Source quotes establish identity locally. Only the scene is a drawing instruction.
        scene = concept["scene"]
    else:
        subjects = []
        for slot in plan.get("image_slots") or []:
            # A cover without its own concept may borrow a scene, but never
            # one whose body generation is blocked by a changed source.
            if slot.get("purpose") == "atmosphere" and slot.get("source_fingerprint"):
                if parsed is None or scene_source_changed(slot, image_source_fingerprint(parsed, slot)):
                    continue
            subjects.append((slot.get("purpose"), str((slot.get("visual_intent") or {}).get("subject") or "").strip()))
        scene = (next((s for p, s in subjects if s and p == "atmosphere"), "")
                 or next((s for p, s in subjects if s and p != "structured_infographic"), ""))
    stamp = int(plan.get("cover_concept_revision") or (1 if concept else 0))
    return {
        "title": task["title"],
        "article_type": task["article_type"],
        "audience": metadata.get("audience") or [],
        "reader_task": metadata.get("reader_task") or "帮助读者快速理解文章核心价值",
        "narrative": plan.get("editorial_narrative") or plan.get("summary") or "提炼文章核心判断与行动方向",
        "scene_anchor": scene or task["title"],
        **({"cover_concept_sha256": hash_json(concept)} if concept else {}),
        **({"cover_concept_revision": stamp} if stamp else {}),
        "visual_system": plan.get("visual_system") or plan.get("style_mode"),
        "image_art_direction": plan.get("image_art_direction"),
        "output_size": f"{MASTER_SIZE_LABEL} master / {HEADLINE_SIZE_LABEL} headline",
        "text_policy": "image_only",
        "recommended_source": "reuse_body_image" if reuse_sources else "ai_generated",
    }


def same_cover_semantics(original: dict, current: dict) -> bool:
    if original.get("cover_concept_revision") != current.get("cover_concept_revision"):
        return False
    if original.get("cover_concept_sha256") or current.get("cover_concept_sha256"):
        return original.get("cover_concept_sha256") == current.get("cover_concept_sha256")
    fields = ("title", "article_type", "reader_task", "narrative", "scene_anchor")
    return all(original.get(key) == current.get(key) for key in fields)


def concept_receipt(brief: dict) -> dict:
    return {k: brief[k] for k in ("cover_concept_sha256", "cover_concept_revision") if k in brief}


def build_host_cover_request(task_id: str, plan_id: str, revision: int, brief: dict, count: int, *,
                             legacy_framing: bool = False) -> dict:
    prompt = build_cover_prompt(brief, prompt_profile="generic", candidate_index=count + 1, legacy_framing=legacy_framing)
    prompt_sha256 = sha256_text(prompt)
    identity = [task_id, plan_id, "cover", str(revision), str(count), prompt_sha256]
    # Preserve existing issued requests for plans that never declared a cover concept.
    if concept_receipt(brief):
        identity.append(hash_json(concept_receipt(brief)))
    request_id = sha256_text("|".join(identity))[:24]
    return {
        "asset_type": "cover", "request_id": request_id, "purpose": "article_cover",
        "aspect_ratio": COVER_MASTER_RATIO, "reason": "按当前封面构思与主题生成一张无字封面候选",
        "prompt": prompt, "prompt_sha256": prompt_sha256, "locked_copy": [],
        **concept_receipt(brief),
        "expected_plan_revision": revision, "expected_cover_candidate_count": count,
        "existing_candidate_count": count, "suggested_output_filename": f"host-cover-{request_id}.png",
    }


def match_host_cover_request(task_id: str, plan_id: str, revision: int, brief: dict, count: int,
                             request_id: str) -> dict | None:
    """Only replay a known prompt whose full revision/concept/count-bound ID matches."""
    for legacy in (False, True):
        try:
            request = build_host_cover_request(task_id, plan_id, revision, brief, count, legacy_framing=legacy)
        except ImageProviderError:
            # A framing variant that fails prompt validation could not have been issued.
            continue
        if request["request_id"] == request_id:
            return request
    return None

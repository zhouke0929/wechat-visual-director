from __future__ import annotations

import os
import copy
import html
import hashlib
import json
import re
import uuid
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, Header, Query, Request, UploadFile
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field, StrictBool, ValidationError
from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError
from starlette.concurrency import run_in_threadpool

from .component_catalog import (
    COMPONENT_CATALOG,
    RENDERER_VERSION,
    VISUAL_SYSTEM_ORDER,
    allowed_variants,
    component_options,
    registered_visual_system_catalog,
    registered_visual_system_order,
    theme_group_metadata,
)
from .content_editor import (
    EDITABLE_BLOCK_TYPES,
    apply_content_edits,
    content_editor_document,
    validate_content_for_block,
)
from .cover_generation import (
    build_cover_brief, build_host_cover_request, concept_receipt, match_host_cover_request,
    same_cover_semantics, title_theme_cover_brief,
)
from .light_edits import prepare_light_edits, reconcile_manual, restore_light_edits
from .cover_geometry import (
    COVER_FIT_LABEL, HEADLINE_RATIO, HEADLINE_SIZE_LABEL, MASTER_SIZE_LABEL, WECHAT_COVER_MASTER_SIZE, WECHAT_HEADLINE_COVER_SIZE,
)
from .backup_catalog import check_backup, list_backups, preview_backups
from .brand import brand_asset_path, load_brand_profile, public_brand_profile
from .blind_review import BLIND_REVIEW_DIMENSIONS, BlindReviewDataset, load_blind_review_dataset
from .parser import SOURCE_PARSER_VERSION, ParsedArticle, classify_article, legacy_notes_affect_output, parse_markdown
from .preflight import PREFLIGHT_RULESET_VERSION, PREFLIGHT_SCHEMA_VERSION, blocks_draft, blocks_planning, run_preflight
from .image_import import ImageImportError, inspect_upload
from .image_provider import (
    DEFAULT_AGNES_ENDPOINT,
    DEFAULT_AGNES_MODEL,
    DEFAULT_IMAGES_API_ENDPOINT,
    DEFAULT_IMAGES_API_MODEL,
    IMAGE_PROVIDER_SETTINGS_SCHEMA_VERSION,
    IMAGE_PROMPT_VERSION,
    ImageProvider,
    ImageProviderError,
    build_cover_prompt,
    build_provider_prompt,
    build_theme_fallback_cover,
    generate_cover_image,
    create_image_provider_from_env,
    ManualImageProvider,
    image_prompt_profile,
    resolve_images_api_adapter,
)
from .plan_envelope import structural_difference_count
from .brief_compiler import (
    EditorialBriefCompileError,
    apply_visual_system,
    compile_editorial_brief_recommended,
    structure_fingerprint,
)
from .editorial_brief import EDITORIAL_BRIEF_NORMALIZER_VERSION, EDITORIAL_BRIEF_SCHEMA_VERSION
from .brief_errors import BriefDecisionError
from .cover_concept import TITLE_THEME_FALLBACK, CoverConcept, validate_cover_concept
from .text_planner import (
    HOST_AGENT_PROMPT_VERSION,
    TextPlannerRequest,
    adopt_host_agent_editorial_brief,
    build_host_agent_planner_context,
)
from .infographic_overlay import (
    InfographicOverlayError,
    current_list_copy,
    resolve_overlay_copy,
)
from .ocr_verifier import verify_locked_copy, verify_no_text
from .image_intent import (
    apply_theme_to_image_slot,
    build_art_direction_snapshot,
    image_source_fingerprint,
    readable_node_copy,
    infographic_reading_goal,
    rebind_visual_grammar,
    evaluate_theme_compatibility,
    resolve_display_copy,
    scene_source_changed,
)
from .plan_schema import rebind_component_lists, validate_plan_for_article
from .renderer import render_preview
from .image_occurrences import images_match_article
from .image_selection import adopted_candidate, body_images, is_adopted, slot_decision
from .markdown_images import contains_unbound_image
from .delivery_markup import preserve_wechat_decorative_nodes
from .theme_gallery import THEME_GALLERY_SCHEMA_VERSION, build_theme_gallery
from .theme_history import undo_theme_appearance
from .theme_specimens import ThemeCardVariant, build_theme_card_specimens
from .theme_packs import (
    THEME_PACK_SCHEMA_VERSION,
    THEME_PACK_MAX_BYTES,
    ThemePackError,
    configure_theme_packs,
    delete_theme_pack,
    export_theme_pack,
    install_theme_pack_bytes,
    installed_theme_packs,
    theme_pack_undo_token,
    undo_theme_pack_replace,
    validate_theme_pack_delivery_bytes,
)
from .task_handoff import task_handoff
from .theme_assets import referenced_theme_assets, theme_asset_metadata, theme_asset_path
from .theme_delivery import compiled_decoration_assets
from .publication import (
    PUBLICATION_SCHEMA_VERSION,
    canonical_json,
    check_frozen_html,
    describe_html_compatibility_blockers,
    hash_json,
    materialize_document_images,
    render_frozen_asset_urls,
    replace_asset_urls,
    strip_workbench_editor_attributes,
    sha256_text,
)
from .publication_freeze import FreezeRequest, PublicationBlocked, freeze_publication
from .settings import load_runtime_settings, read_env_file, update_env_file
from .onboarding import (
    CAPABILITY_SETTINGS_SCHEMA_VERSION,
    PublicIpProbe,
    WechatConnectionProbe,
    acknowledge_workbench_onboarding,
    read_setup_preferences,
    read_workbench_onboarding,
    write_probe_status,
    write_setup_preferences,
)
from .delivery import (
    build_clipboard_payload,
    ClipboardPreparationError,
    BundleAssetError,
    build_delivery_files,
    build_delivery_zip,
    extract_delivery_body,
)
from .wechat_publisher import WechatDraftPublisher
from .draft_recovery import recover_interrupted_drafts, run_wechat_draft
from .repository import (
    MetadataConflictError, NotFoundError, PlanAlreadyExistsError, PublicationLockedError, Repository, VersionConflictError,
)
from .software_update import SoftwareUpdate
from .version import TASK_WORKFLOW_CONTRACT_VERSION, application_version, runtime_identity


SCENE_SOURCE_CHANGED = "配图构思引用的正文已变化。可恢复原文、上传新图或跳过；已有图片仍可自行选择。"


class IgnoreSoftwareUpdateRequest(BaseModel):
    version: str = Field(min_length=1, max_length=64)


class GeneratePlansRequest(BaseModel):
    mode: str = Field(pattern="^(start|retry)$")
    expected_task_version: int = Field(ge=1)
    planner: Literal["host_agent"] = "host_agent"
    editorial_brief: dict[str, Any]
    host_model: str = Field(default="host_managed", max_length=120)


class ImageProviderSettingsRequest(BaseModel):
    mode: str = Field(pattern="^(manual|mock|images_api)$")
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False
    endpoint: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=160)
    resolution: str | None = Field(default=None, pattern="^(1K|2K)$")


class SetupPreferencesRequest(BaseModel):
    target_mode: str = Field(pattern="^(typeset_only|images|full_delivery)$")


class BatchDeleteTasksRequest(BaseModel):
    task_ids: list[str] = Field(min_length=1, max_length=100)


class WechatPublisherSettingsRequest(BaseModel):
    app_id: str | None = Field(default=None, min_length=1, max_length=128)
    app_secret: str | None = Field(default=None, min_length=1, max_length=512)
    clear_credentials: bool = False


class SelectPlanRequest(BaseModel):
    plan_id: str
    expected_task_version: int = Field(ge=1)


class UpdateSlotRequest(BaseModel):
    variant: str
    expected_plan_revision: int = Field(ge=1)
    reason: str = Field(default="operator_manual_switch", pattern="^(operator_manual_switch|product_review|compatibility_fallback)$")


class UpdateThemeRequest(BaseModel):
    visual_system: str = Field(pattern="^[a-z][a-z0-9_]{2,47}$")
    expected_plan_revision: int = Field(ge=1)
    refresh_current: bool = False
    reason: str = Field(default="operator_theme_switch", pattern="^(operator_theme_switch|history_rotation|product_review)$")


class RestoreRevisionRequest(BaseModel):
    expected_plan_revision: int = Field(ge=1)


class UndoPlanRequest(BaseModel):
    expected_plan_revision: int = Field(ge=1)


class GenerateImageRequest(BaseModel):
    mode: str = Field(pattern="^(start|regenerate)$")
    expected_image_revision: int = Field(ge=1)
    reuse_scene_for_source: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class GenerateCoverRequest(BaseModel):
    expected_task_version: int = Field(ge=1)


class ReviseCoverConceptRequest(BaseModel):
    expected_plan_revision: int = Field(ge=1)
    cover_concept: CoverConcept


class ReuseCoverRequest(BaseModel):
    expected_task_version: int = Field(ge=1)
    source_type: str = Field(pattern="^(accepted_body_image|controlled_source_image)$")
    source_id: str


class SelectCoverRequest(BaseModel):
    expected_task_version: int = Field(ge=1)


class CropCoverRequest(BaseModel):
    expected_task_version: int = Field(ge=1)
    scale: float = Field(ge=1.0, le=3.0)
    offset_x: float = Field(ge=-1.0, le=1.0)
    offset_y: float = Field(ge=-1.0, le=1.0)


class ImageDecisionRequest(BaseModel):
    expected_image_revision: int = Field(ge=1)
    text_verified: bool = False


class AcknowledgePreflightFindingRequest(BaseModel):
    expected_task_version: int = Field(ge=1)
    block_id: str | None = None


class PublicationMetadataRequest(BaseModel):
    author: str = Field(default="", max_length=8)
    digest: str = Field(default="", max_length=120)
    content_source_url: str = Field(default="", max_length=500)
    show_cover_pic: bool = True


class SavePublicationMetadataRequest(PublicationMetadataRequest):
    # Optional for older callers. Do not include the baseline in frozen metadata.
    expected_metadata: PublicationMetadataRequest | None = None


class DeliveryGuard(BaseModel):
    task_id: str
    plan_id: str
    plan_revision: int
    content_revision: int
    body_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    cover_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ContentEditRequest(BaseModel):
    expected_revision: int = Field(ge=0)
    expected_delivery_guard: DeliveryGuard | None = None
    target: str = Field(pattern="^(title|block)$")
    block_id: str | None = Field(default=None, pattern=r"^block-\d{3}$")
    content: Any


class RestoreLightEditsRequest(BaseModel, extra="forbid"):
    expected_revision: int = Field(ge=0)
    expected_delivery_guard: DeliveryGuard
    ids: list[str] = Field(min_length=1)
    confirm: StrictBool


class FreezePublicationRequest(BaseModel):
    expected_task_version: int = Field(ge=1)
    expected_content_revision: int | None = Field(default=None, ge=0)
    expected_delivery_guard: DeliveryGuard | None = None
    metadata: PublicationMetadataRequest = Field(default_factory=PublicationMetadataRequest)


class ContinueEditingRequest(BaseModel):
    expected_task_version: int = Field(ge=1)


class CreateMockDraftRequest(BaseModel):
    expected_task_version: int = Field(ge=1)
    draft_slot: str = Field(pattern=r"^(primary|draft-(?:[2-9]|[1-9][0-9]+))$")
    simulation_mode: str = Field(default="success", pattern="^(success|fail_once|unknown)$")


class CreateWechatDraftRequest(BaseModel):
    expected_task_version: int = Field(ge=1)
    draft_slot: str = Field(pattern=r"^(primary|draft-(?:[2-9]|[1-9][0-9]+))$")


class RetryMockDraftRequest(BaseModel):
    expected_task_version: int = Field(ge=1)
    expected_operation_version: int = Field(ge=1)


class ResolveUnknownDraftRequest(BaseModel):
    expected_task_version: int = Field(ge=1)
    expected_operation_version: int = Field(ge=1)
    outcome: str = Field(pattern="^(confirmed_succeeded|confirmed_not_created)$")
    evidence: str = Field(min_length=8, max_length=500)


class BlindDimensionRating(BaseModel):
    left: int = Field(ge=1, le=5)
    right: int = Field(ge=1, le=5)
    reason: str = Field(min_length=2, max_length=240)


class BlindReviewScores(BaseModel):
    article_understanding: BlindDimensionRating
    component_planning: BlindDimensionRating
    image_planning: BlindDimensionRating
    style_direction: BlindDimensionRating
    history_freshness: BlindDimensionRating
    direct_adoption: BlindDimensionRating


class BlindReviewSubmissionRequest(BaseModel):
    reviewer_id: str = Field(pattern="^(product_owner|operator)$")
    assignment_token: str = Field(pattern=r"^[a-f0-9]{64}$")
    scores: BlindReviewScores
    preferred_candidate: str = Field(pattern="^(left|right|tie)$")
    preference_reason: str = Field(min_length=2, max_length=300)


def _public_task(task: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in task.items()
        if key
        not in {
            "markdown",
            "source_hash",
            "normalized_markdown",
            "normalized_hash",
            "progress",
            "input_summary",
            "last_error",
            "selection_change_count",
            "content_edits",
            "light_edits",
        }
    } | {"publication_mode": "local"}


def _fit_cover(content: bytes) -> bytes:
    try:
        with Image.open(BytesIO(content)) as source:
            converted = source.convert("RGB")
            target_size = WECHAT_COVER_MASTER_SIZE
            # Reused article images are commonly 16:9 while WeChat cover assets
            # use a 5:4 canvas. Keep the full source visible instead of silently
            # deleting the left/right information with a center crop. A softened
            # backdrop fills the remaining bands so the result still reads as a
            # deliberate cover rather than a letterboxed screenshot.
            backdrop = ImageOps.fit(
                converted,
                target_size,
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.5),
            ).filter(ImageFilter.GaussianBlur(radius=28))
            backdrop = Image.blend(
                backdrop,
                Image.new("RGB", target_size, "#F7F5EF"),
                0.34,
            )
            fitted = ImageOps.contain(
                converted,
                target_size,
                method=Image.Resampling.LANCZOS,
            )
            offset = (
                (target_size[0] - fitted.width) // 2,
                (target_size[1] - fitted.height) // 2,
            )
            backdrop.paste(fitted, offset)
            output = BytesIO()
            backdrop.save(output, format="PNG", optimize=True)
            return output.getvalue()
    except (UnidentifiedImageError, OSError) as error:
        raise ValueError("封面来源不是有效图片") from error


def _crop_cover(content: bytes, *, scale: float, offset_x: float, offset_y: float) -> bytes:
    """Render a movable 2.35:1 headline display area from the untouched 5:4 master."""
    try:
        with Image.open(BytesIO(content)) as source:
            converted = source.convert("RGB")
            master_width, master_height = WECHAT_COVER_MASTER_SIZE
            target_width, target_height = WECHAT_HEADLINE_COVER_SIZE
            master = ImageOps.fit(
                converted,
                (master_width, master_height),
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.5),
            )
            crop_width = max(1, round(master_width / scale))
            crop_height = max(1, round(crop_width * target_height / target_width))
            crop_height = min(master_height, crop_height)
            max_x = max(0.0, (master_width - crop_width) / (2 * master_width))
            max_y = max(0.0, (master_height - crop_height) / (2 * master_height))
            safe_offset_x = max(-max_x, min(max_x, offset_x))
            safe_offset_y = max(-max_y, min(max_y, offset_y))
            center_x = master_width / 2 + safe_offset_x * master_width
            center_y = master_height / 2 + safe_offset_y * master_height
            left = round(center_x - crop_width / 2)
            top = round(center_y - crop_height / 2)
            left = max(0, min(master_width - crop_width, left))
            top = max(0, min(master_height - crop_height, top))
            cropped = master.crop((left, top, left + crop_width, top + crop_height))
            cropped = cropped.resize((target_width, target_height), Image.Resampling.LANCZOS)
            output = BytesIO()
            cropped.save(output, format="PNG", optimize=True)
            return output.getvalue()
    except (UnidentifiedImageError, OSError) as error:
        raise ValueError("封面来源不是有效图片") from error


def _cover_display_transform(candidate: dict[str, Any]) -> dict[str, float]:
    stored = (candidate.get("machine_checks") or {}).get("crop_transform") or {}
    scale = max(1.0, min(3.0, float(stored.get("scale") or 1.0)))
    return {
        "scale": scale,
        "offset_x": float(stored.get("offset_x") or 0.0),
        "offset_y": float(stored.get("offset_y") or 0.0),
    }


def _cover_display_checks(
    candidate: dict[str, Any],
    *,
    transform: dict[str, float],
    content: bytes,
    increment_revision: bool,
) -> dict[str, Any]:
    previous_revision = int((candidate.get("machine_checks") or {}).get("crop_revision") or 0)
    return {
        "presentation_adjustment": "operator_cover_display_area",
        "crop_revision": previous_revision + (1 if increment_revision else 0),
        "crop_transform": transform,
        "cover_display_aspect_ratio": HEADLINE_RATIO,
        "cover_display_size": HEADLINE_SIZE_LABEL,
        "cover_display_output_sha256": hashlib.sha256(content).hexdigest(),
    }


def _cover_candidate_text_absence(candidate: dict[str, Any]) -> dict[str, Any]:
    existing = (candidate.get("machine_checks") or {}).get("text_absence") or {}
    if existing.get("status"):
        return existing
    if candidate.get("source_type") not in {"ai_generated", "custom_crop"}:
        return {
            "status": "passed",
            "engine": "controlled_source",
            "detected_character_count": 0,
            "human_confirmation_required": False,
            "reason": None,
        }
    return {
        "status": "human_required",
        "engine": "unavailable",
        "detected_character_count": 0,
        "human_confirmation_required": True,
        "reason": "source_cover_text_check_unavailable",
    }


def _working_video_posters(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Match 配图审核 numbering, including ordinary or not-yet-imported originals."""
    originals = (
        finding for finding in report.get("findings", [])
        if finding.get("resolution_policy") == "REPLACE_ASSET" and finding.get("block_id")
    )
    return [
        {
            "block_id": finding["block_id"],
            "source_index": index,
            "caption": finding["details"]["video_poster_caption"],
            "content_url": (finding.get("resolution_evidence") or {}).get("content_url"),
        }
        for index, finding in enumerate(originals, start=1)
        if "video_poster_caption" in (finding.get("details") or {})
    ]


def _public_publication_revision(revision: dict[str, Any], *, suggested_draft_slot: str) -> dict[str, Any]:
    manifest = revision["asset_manifest"]
    roles = [item["asset_role"] for item in manifest.get("items", [])]
    originals = (item for item in manifest.get("items", []) if item["asset_role"] == "source_body_image")
    posters = [
        {
            "block_id": item["block_id"],
            "source_index": index,
            "caption": item["video_poster_caption"],
            "content_url": f'/api/v1/publication-assets/{item["id"]}/content',
        }
        for index, item in enumerate(originals, start=1) if "video_poster_caption" in item
    ]
    preflight_status = revision["compatibility_report"].get("preflight_status", "PASS")
    return {
        key: value
        for key, value in revision.items()
        if key not in {"frozen_html", "visual_plan", "asset_manifest"}
    } | {
        "title": revision["metadata"]["title"],
        **({"video_posters": posters} if posters else {}),
        "preflight_status": preflight_status,
        "compatibility_status": revision["compatibility_report"]["status"],
        "asset_summary": {
            "cover_count": roles.count("cover"),
            "source_image_count": roles.count("source_body_image"),
            "planned_image_count": roles.count("planned_image"),
            "body_gif_count": sum(
                item["asset_role"] in {"source_body_image", "planned_image"} and item.get("content_type") == "image/gif"
                for item in manifest.get("items", [])
            ),
            "brand_asset_count": roles.count("brand_cta"),
        },
        "preview_url": f'/api/v1/publication-revisions/{revision["id"]}/content',
        "is_mock": False,
        "suggested_draft_slot": suggested_draft_slot,
    }


def _host_source_binding(task: dict[str, Any], parsed: ParsedArticle) -> str:
    # Not an authorization token. Bind the host's reading to this task and its
    # effective text, including saved edits that don't change the Markdown hash.
    digest = hash_json([task["id"], task["article_type"], parsed.source_hash, parsed.title,
                        [[b.id, b.type, b.level, b.content] for b in parsed.blocks]])
    return "source-v1:" + digest[:32]


def _source_image_inventory(parsed: ParsedArticle, report: dict[str, Any]) -> list[dict[str, Any]]:
    """One entry per occurrence, never a path for the server or CLI to open."""
    by_block = {
        f["block_id"]: f for f in report.get("findings", [])
        if f.get("code") in {"source_image_requires_import", "placeholder_image"}
        and f.get("block_id") and f.get("resolution_policy") == "REPLACE_ASSET"
    }
    items = []
    for block in parsed.blocks:
        if block.type != "image_reference" or block.id not in by_block:
            continue
        items.append({
            "block_id": block.id, "finding_code": by_block[block.id]["code"],
            **({"video_poster": True} if block.content.get("video_poster") else {}),
        })
    return items


def _brief_error(task_id: str, expected_version: int | None, issues: list[dict[str, str]]) -> JSONResponse:
    return _error(422, "host_brief_invalid", "首轮规划未保存：请根据 issues 修订原规划并提交到同一任务。",
                  details={"task_id": task_id, "expected_task_version": expected_version,
                           "next_action": "revise_editorial_brief", "issues": issues})


def _error(
    status: int,
    code: str,
    message: str,
    *,
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "message": message,
                "retryable": retryable,
                "stage": None,
                "task_id": None,
                "field_errors": [],
                "request_id": str(uuid.uuid4()),
                "details": details,
            }
        },
    )


def _local_settings_request(request: Request, intent: str | None) -> bool:
    client_host = request.client.host if request.client else ""
    if client_host not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        return False
    if intent != "local-operator":
        return False
    origin = request.headers.get("origin")
    if not origin:
        return True
    parsed = urlparse(origin)
    return parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1", "localhost"}


def _local_cleanup_request(request: Request) -> bool:
    # Settings reads allow other local ports. A browser issuing a destructive
    # request must be on the workbench itself, including its port.
    hosts = request.headers.getlist("host")
    intents = request.headers.getlist("x-settings-intent")
    if len(hosts) != 1 or len(intents) != 1:
        return False
    host = hosts[0]
    if not re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", host):
        if not (request.client and request.client.host == "testclient" and host == "testserver"):
            return False
    origins = request.headers.getlist("origin")
    if origins and origins != [f"http://{host}"]:
        return False
    return _local_settings_request(request, intents[0])


def _cleanup_failure(status: int, code: str, message: str) -> JSONResponse:
    response = _error(status, code, message)
    response.headers["Cache-Control"] = "no-store"
    return response


async def _confirmation_json(request: Request) -> dict:
    def unique_fields(fields: list[tuple[str, Any]]) -> dict:
        # Reject duplicate JSON keys, especially contradictory confirmations.
        result = dict(fields)
        if len(result) != len(fields):
            raise ValueError
        return result

    types = request.headers.getlist("content-type")
    if request.query_params or len(types) != 1 or types[0].partition(";")[0].strip().lower() != "application/json":
        raise ValueError
    payload = json.loads(await request.body(), object_pairs_hook=unique_fields)
    if not isinstance(payload, dict):
        raise ValueError
    return payload


async def _cleanup_confirmation(request: Request, *, unfinished: bool = False) -> dict:
    payload = await _confirmation_json(request)
    keys = {"preview_token", "confirm", "task_ids"} if unfinished else {"preview_token", "confirm"}
    if payload.keys() != keys or payload["confirm"] is not True:
        raise ValueError
    token = payload["preview_token"]
    if not isinstance(token, str) or not re.fullmatch("[a-f0-9]{64}", token):
        raise ValueError
    return payload


def create_app(
    database_path: str | None = None,
    image_provider: ImageProvider | None = None,
    blind_review_manifest_path: str | None = None,
    wechat_publisher: WechatDraftPublisher | None = None,
    wechat_connection_probe: WechatConnectionProbe | None = None,
    public_ip_probe: PublicIpProbe | None = None,
) -> FastAPI:
    configured_root = os.environ.get("VISUAL_DIRECTOR_PROJECT_ROOT")
    root = (
        Path(configured_root).expanduser().resolve()
        if configured_root
        else Path(__file__).resolve().parents[4]
    )
    runtime_settings, runtime_env_path = load_runtime_settings(root)
    db_path = database_path or os.environ.get("VISUAL_DIRECTOR_DB", str(root / "apps" / "api" / "data" / "visual-director.db"))
    repository = Repository(db_path)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        recover_interrupted_drafts(repository)
        repository.retry_asset_cleanup()
        yield

    app = FastAPI(title="公众号视觉主编 API", version="0.1.0", lifespan=lifespan)
    app.state.repository = repository
    app.state.runtime_identity = runtime_identity(
        project_root=root,
        database_path=db_path,
    )
    # Mock is for explicit test runtimes, not for old user profiles whose
    # settings still select the former default placeholder mode.
    allow_mock_generation = (
        (image_provider is not None and image_provider.provider == "mock")
        or os.environ.get("VISUAL_DIRECTOR_IMAGE_PROVIDER", "").strip().lower() == "mock"
    )

    def workbench_image_provider(settings: dict[str, str]) -> ImageProvider:
        if not allow_mock_generation and settings.get("VISUAL_DIRECTOR_IMAGE_PROVIDER", "").strip().lower() == "mock":
            settings = {**settings, "VISUAL_DIRECTOR_IMAGE_PROVIDER": "manual"}
        return create_image_provider_from_env(settings)

    app.state.image_provider_config_invalid = False
    try:
        app.state.image_provider = image_provider or workbench_image_provider(runtime_settings)
    except ValueError:
        app.state.image_provider = ManualImageProvider()
        app.state.image_provider_config_invalid = True

    def real_image_generation_available() -> bool:
        provider = app.state.image_provider
        return provider.provider in {"images_api", "gemini"} and provider.configured

    def image_generation_unavailable() -> JSONResponse | None:
        if real_image_generation_available() or (
            allow_mock_generation and app.state.image_provider.provider == "mock"
        ):
            return None
        if app.state.image_provider_config_invalid:
            return _error(422, "image_settings_invalid", "旧版生图配置无效。请在本地设置重新保存图片模型连接，或使用 Agent 生图、手动上传。")
        return _error(
            422,
            "image_api_not_configured",
            "工作台未连接图片模型，不能在这里生图。可回到 Agent 对话继续生成，或上传图片。",
            retryable=False,
        )
    configured_env_path = os.environ.get("VISUAL_DIRECTOR_ENV_FILE")
    app.state.runtime_env_path = runtime_env_path or (
        Path(configured_env_path).expanduser().resolve()
        if configured_env_path
        else root / ".env.local"
    )
    app.state.runtime_settings = runtime_settings
    app.state.root = root
    app.state.brand_profile = load_brand_profile(root)
    app.state.brand_asset_path = brand_asset_path(root, app.state.brand_profile)
    app.state.wechat_publisher = wechat_publisher or WechatDraftPublisher(
        root,
        env_file=app.state.runtime_env_path,
        token_endpoint=runtime_settings.get("VISUAL_DIRECTOR_WECHAT_TOKEN_ENDPOINT"),
        api_base=runtime_settings.get("VISUAL_DIRECTOR_WECHAT_API_BASE"),
        image_cache_get=repository.get_wechat_image_upload,
        image_cache_set=repository.save_wechat_image_upload,
    )
    app.state.wechat_connection_probe = wechat_connection_probe or WechatConnectionProbe(
        endpoint=runtime_settings.get(
            "VISUAL_DIRECTOR_WECHAT_TOKEN_ENDPOINT",
            "https://api.weixin.qq.com/cgi-bin/token",
        )
    )
    app.state.public_ip_probe = public_ip_probe or PublicIpProbe()
    app.state.software_update = SoftwareUpdate(app.state.runtime_env_path.parent, application_version())
    app.state.setup_preferences_path = app.state.runtime_env_path.parent / "setup-preferences.json"
    app.state.onboarding_path = app.state.runtime_env_path.parent / "workbench-onboarding.json"
    app.state.provider_status_path = app.state.runtime_env_path.parent / "provider-status.json"
    configured_theme_pack_dir = runtime_settings.get("VISUAL_DIRECTOR_THEME_PACK_DIR")
    app.state.theme_pack_dir = (
        Path(configured_theme_pack_dir).expanduser().resolve()
        if configured_theme_pack_dir
        else Path(db_path).expanduser().resolve().parent / "theme-packs"
    )
    configure_theme_packs(
        app.state.theme_pack_dir,
        reserved_ids=VISUAL_SYSTEM_ORDER,
    )
    manifest_setting = blind_review_manifest_path or os.environ.get("VISUAL_DIRECTOR_BLIND_REVIEW_MANIFEST")
    blind_manifest = Path(manifest_setting) if manifest_setting else None
    # Never run the historical rule planner merely because this is a source checkout.
    app.state.blind_review_dataset = (
        load_blind_review_dataset(str(root), str(blind_manifest))
        if blind_manifest is not None and blind_manifest.is_file()
        else None
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:3100",
            "http://127.0.0.1:3100",
        ],
        allow_origin_regex=r"^http://(?:localhost|127\.0\.0\.1):\d+$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def source_version(task: dict[str, Any]) -> int:
        return task["input_summary"].get("source_parser_version", 1)

    def source_article(task: dict[str, Any]):
        return parse_markdown(task["normalized_markdown"], task["title"], source_parser_version=source_version(task))

    def parsed_task_article(task: dict[str, Any]):
        parsed = source_article(task)
        return apply_content_edits(parsed, task.get("content_edits"))

    def rebind_edited_plan(plan: dict[str, Any], parsed: Any, *, previous_article: Any = None,
                           current_plan: dict[str, Any] | None = None) -> dict[str, Any]:
        """Retain exactly the source selected by this plan after an operator edits it."""
        rebound = copy.deepcopy(plan)
        rebind_component_lists(rebound, parsed)
        blocks = {block.id: block for block in parsed.blocks}
        previous_blocks = {b.id: b for b in previous_article.blocks} if previous_article is not None else {}

        def resolve_reference(reference: str | None, source: dict) -> str | None:
            if not reference:
                return None
            match = re.fullmatch(r"(block-\d{3})(?::item:(\d+))?", reference)
            if not match:
                return None
            block = source.get(match.group(1))
            if block is None:
                return None
            item_index = match.group(2)
            if item_index is None:
                return str(block.content).strip() if isinstance(block.content, str) else None
            if not isinstance(block.content, list) or int(item_index) >= len(block.content):
                return None
            value = block.content[int(item_index)]
            return str(value).strip() if not isinstance(value, list) else None

        for image_slot in rebound.get("image_slots") or []:
            fingerprint = image_source_fingerprint(parsed, image_slot)
            if not image_slot.get("source_fingerprint"):
                # Leave an old slot and its outstanding request untouched until
                # one of its actual inputs changes. Bind to the pre-edit source.
                if previous_article is not None:
                    before = image_source_fingerprint(previous_article, image_slot)
                    if before != fingerprint:
                        image_slot["source_fingerprint"] = before
                elif current_plan is not None:
                    # Restoring an older layout must not discard that first binding.
                    previous = next((s for s in current_plan["image_slots"] if all(
                        s[k] == image_slot[k] for k in ("image_slot_id", "purpose", "source_block_ids")
                    )), None)
                    if previous and previous.get("source_fingerprint"):
                        image_slot["source_fingerprint"] = previous["source_fingerprint"]
            if image_slot.get("purpose") != "structured_infographic":
                continue
            if image_slot.get("source_fingerprint"):
                image_slot["source_fingerprint"] = fingerprint
            bindings = image_slot.get("fact_bindings") or {}
            visual_intent = image_slot.setdefault("visual_intent", {})
            legacy = visual_intent.get("intent_version") != "image_visual_intent.v4"
            title_ref = bindings.get("title_ref")
            if title_ref and previous_article is not None:
                current_title = resolve_reference(title_ref, blocks)
                old_title = resolve_reference(title_ref, previous_blocks)
                if current_title and old_title and current_title != old_title:
                    if legacy:
                        visual_intent["subject"] = current_title[:160]
                    role = visual_intent.get("visual_role")
                    if role and visual_intent.get("learning_objective") == infographic_reading_goal(old_title, role):
                        visual_intent["learning_objective"] = infographic_reading_goal(current_title, role)
            if not legacy:
                refs = bindings.get("item_refs") or []
                source = blocks.get(refs[0].partition(":item:")[0]) if refs else None
                if source and source.type in {"ordered_list", "unordered_list"} and len(source.content) != len(refs):
                    bindings["source_cardinality_changed"] = True
                    continue
                bindings.pop("source_cardinality_changed", None)
            anchors = [
                value
                for value in (resolve_reference(reference, blocks) for reference in bindings.get("item_refs") or [])
                if value
            ]
            if not anchors:
                continue
            prior_facts = None
            if previous_article is not None and legacy:
                prior_facts = [resolve_reference(ref, previous_blocks) or "" for ref in bindings.get("item_refs") or []]
            rebind_visual_grammar(visual_intent, anchors, previous_source=prior_facts)
        if "basic_roles" in rebound:
            rebound["structure_fingerprint"] = structure_fingerprint(rebound)
        return rebound

    def infographic_candidate_stale(parsed, slot, candidate) -> bool:
        if slot.get("purpose") != "structured_infographic":
            return False
        checks = candidate.get("machine_checks") or {}
        intent = slot["visual_intent"]
        try:
            if checks.get("source_fingerprint") and checks["source_fingerprint"] != image_source_fingerprint(parsed, slot):
                return True
            if manual_source := checks.get("manual_source_sha256"):
                title, rows = current_list_copy(parsed, slot["fact_bindings"])
                return manual_source != hash_json([title, *rows])
            if not checks.get("locked_copy"):
                return False
            title, rows = resolve_overlay_copy(parsed, slot["fact_bindings"], intent_version=intent.get("intent_version"))
            heading, labels = resolve_display_copy(intent, title, rows)
            return (checks["locked_copy"] != [heading, *labels] or
                    (checks.get("bound_source_sha256") is not None and checks["bound_source_sha256"] != hash_json([title, *rows])))
        except InfographicOverlayError:
            return True

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> Response:
        # Only the planning endpoint exposes a repair contract to the host.
        if getattr(request.scope.get("route"), "name", "") == "start_plan_generation":
            issues = [{"path": ".".join(str(part) for part in error["loc"] if part != "body"),
                       "message": error["msg"]} for error in exc.errors()]
            version = exc.body.get("expected_task_version") if isinstance(exc.body, dict) else None
            return _brief_error(request.path_params["task_id"], version if type(version) is int else None, issues)
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(NotFoundError)
    async def not_found_handler(_: Request, exc: NotFoundError) -> JSONResponse:
        return _error(404, "not_found", str(exc))

    @app.exception_handler(PublicationLockedError)
    async def publication_locked_handler(_: Request, exc: PublicationLockedError) -> JSONResponse:
        return _error(409, "publication_revision_locked", str(exc), retryable=False)

    @app.exception_handler(VersionConflictError)
    async def conflict_handler(_: Request, exc: VersionConflictError) -> JSONResponse:
        if isinstance(exc, MetadataConflictError):
            return _error(409, "metadata_conflict", str(exc), retryable=False)
        return _error(409, "version_conflict", str(exc), retryable=True)

    def preflight_for_task(task: dict[str, Any]) -> dict[str, Any]:
        return run_preflight(
            task["normalized_markdown"] or task["markdown"],
            title_override=task["title"], requested_article_type=task["article_type"],
            promote_images=False, source_parser_version=source_version(task),
        ).report.to_dict()

    def ensure_preflight_report(task_id: str) -> dict[str, Any]:
        return repository.ensure_preflight_report(task_id, preflight_for_task)

    image_mismatch = "正文图片的位置、数量或来源与当前稿件不符。请在主题选择中点击「更新主题渲染」，若没有此按钮，可切换主题后再切回。"

    def asset_hash_matches(path: Path, digest: str) -> bool:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == digest

    def publication_readiness(
        task_id: str, *, body_only: bool = False,
        freeze: FreezeRequest | None = None,
        copy_proof: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        task = ensure_preflight_report(task_id)
        if not body_only and task.get("selected_plan_id"):
            selected = repository.get_plan(task_id, task["selected_plan_id"])
            repository.ensure_image_slot_states(task_id, selected["id"], selected.get("image_slots", []))
        snapshot = repository.delivery_snapshot(task_id)
        task = snapshot.task
        if freeze:
            freeze.check_preview(snapshot)
        if copy_proof is not None and not snapshot.matches_body(copy_proof):
            raise VersionConflictError("正文、主题或图片已在其他位置更新，请查看新版后再复制。")
        blockers: list[dict[str, Any]] = []
        checks = {
            "plan_selected": "pending",
            "preflight_resolved": "pending",
            "assets_complete": "pending",
            "image_slots_decided": "pending",
            "compatibility": "pending",
            "draft_operation_clear": "pending",
        }

        def block(code: str, message: str, resource_type: str, resource_id: str | None, action: str) -> None:
            blockers.append(
                {
                    "code": code,
                    "message": message,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "action": action,
                }
            )

        if task.get("active_publication_revision_id"):
            block(
                "active_revision_exists",
                "当前任务已有有效冻结版本",
                "publication_revision",
                task["active_publication_revision_id"],
                "view_frozen_revision",
            )

        plan = snapshot.plan
        if not task.get("selected_plan_id"):
            checks["plan_selected"] = "blocking"
            block("plan_not_selected", "请先选择一套视觉方案", "task", task_id, "select_plan")
        else:
            checks["plan_selected"] = "pass"

        report = task["input_summary"].get("preflight_report") or {}
        asset_preflight_codes = {
            "missing_cover",
            "placeholder_cover",
            "cover_requires_import",
            "placeholder_image",
            "source_image_requires_import",
        }
        # Copy omits publication-only requirements (notably the cover); it must
        # still honor an old manuscript's hard block or unresolved source error.
        applies = blocks_planning if body_only else blocks_draft
        applicable = [item for item in report.get("findings") or [] if applies(item)]
        if applicable or report.get("status") == "BLOCK" or (not body_only and not report.get("draft_creation_allowed")):
            checks["preflight_resolved"] = "blocking"
            unresolved_non_asset_findings = [
                item
                for item in applicable
                if item.get("code") not in asset_preflight_codes or blocks_planning(item)
            ]
            for finding in unresolved_non_asset_findings:
                policy = str(finding.get("resolution_policy") or "")
                block(
                    "preflight_finding_unresolved",
                    str(finding.get("message") or "存在未处理的内容检查项"),
                    "preflight_finding",
                    str(finding.get("block_id") or finding.get("code") or "root"),
                    "replace_asset" if policy == "REPLACE_ASSET" else "edit_source",
                )
            if not applicable or (report.get("status") == "BLOCK" and not unresolved_non_asset_findings):
                block(
                    "preflight_not_ready",
                    "输入检查状态尚未就绪，请刷新任务后重试",
                    "preflight_report",
                    task_id,
                    "refresh_preflight",
                )
        else:
            checks["preflight_resolved"] = "pass"

        replacements = snapshot.replacements
        cover_asset = next((item for item in replacements if item["asset_role"] == "cover"), None)
        if cover_asset is None and not body_only:
            block(
                "cover_asset_not_controlled",
                "封面尚未进入受控资产库",
                "preflight_finding",
                "cover",
                "replace_asset",
            )
        parsed = parsed_task_article(task)
        source_blocks = [item for item in parsed.blocks if item.type == "image_reference"]
        if legacy_notes_affect_output(task["normalized_markdown"], task["title"], source_version(task)):
            block("legacy_private_note", "旧稿的批注影响了正文，请保留当前修改并让 Agent 重新导入原稿。",
                  "preflight_report", task_id, "edit_source")
            checks["preflight_resolved"] = "blocking"
        # Older reports and pasted edits can predate/bypass import-time checks.
        for item in parsed.blocks:
            if contains_unbound_image(item.content):
                block("unbound_image_reference", f"{item.id} 的图片未导入，请将原图改为独立图块。",
                      "content_block", item.id, "edit_source")
                checks["preflight_resolved"] = "blocking"
        replacement_by_block = {
            str(item["block_id"]): item
            for item in replacements
            if item["asset_role"] == "body_image" and item.get("block_id")
        }
        for source_block in source_blocks:
            if source_block.id not in replacement_by_block:
                label = str(source_block.content.get("alt") or "").strip()[:60]
                copy_message = f"原稿图片「{label}」还没导入，请先补图" if label else "还有原稿图片未导入，请先补图"
                block(
                    "source_image_not_controlled",
                    copy_message if body_only else "原稿图片尚未进入受控资产库",
                    "content_block",
                    source_block.id,
                    "replace_asset",
                )

        def verify_asset_hash(
            *,
            path: Path,
            expected_sha256: str,
            resource_type: str,
            resource_id: str,
        ) -> None:
            if not asset_hash_matches(path, expected_sha256):
                block(
                    "selected_asset_hash_mismatch",
                    "已确认资产与登记哈希不一致，请重新上传或生成",
                    resource_type,
                    resource_id,
                    "replace_asset",
                )

        if cover_asset is not None and not body_only:
            try:
                cover_path_for_check, _ = repository.get_preflight_asset(cover_asset["id"])
                verify_asset_hash(
                    path=cover_path_for_check,
                    expected_sha256=cover_asset["output_sha256"],
                    resource_type="preflight_asset",
                    resource_id=cover_asset["id"],
                )
            except NotFoundError:
                block("selected_asset_missing", "已确认封面文件不存在", "preflight_asset", cover_asset["id"], "replace_asset")
        for asset in replacement_by_block.values():
            try:
                source_path_for_check, _ = repository.get_preflight_asset(asset["id"])
                verify_asset_hash(
                    path=source_path_for_check,
                    expected_sha256=asset["output_sha256"],
                    resource_type="preflight_asset",
                    resource_id=asset["id"],
                )
            except NotFoundError:
                block("selected_asset_missing", "已确认原稿图片文件不存在", "preflight_asset", asset["id"], "replace_asset")

        selected_states: list[dict[str, Any]] = []
        omit_unusable_suggestions = False
        if plan is not None:
            selected_states = snapshot.states
            slots_by_id = {slot["image_slot_id"]: slot for slot in plan.get("image_slots", [])}
            for state in selected_states:
                slot = slots_by_id.get(state["image_slot_id"], {})
                intent = slot.get("visual_intent") or {}
                unrenderable = (
                    slot.get("purpose") == "structured_infographic" and intent.get("intent_version") == "image_visual_intent.v4"
                    and ((slot.get("fact_bindings") or {}).get("source_cardinality_changed") or
                         not readable_node_copy((intent.get("visual_grammar") or {}).get("display_labels") or []))
                )
                if slot.get("purpose") == "atmosphere":
                    unrenderable = scene_source_changed(slot, image_source_fingerprint(parsed, slot))
                pending = not is_adopted(state) and slot_decision(state) != "skipped"
                if unrenderable and pending:
                    omit_unusable_suggestions = True
                if not body_only and not unrenderable and pending:
                    block(
                        "image_slot_pending",
                        "规划图片槽尚未做出采用、替换或跳过决定",
                        "image_slot",
                        state["image_slot_id"],
                        "review_image_slot",
                    )
                if is_adopted(state):
                    selected = adopted_candidate(state)
                    if selected is None:
                        block(
                            "selected_asset_missing",
                            "已采用的规划图片文件不存在",
                            "image_slot",
                            state["image_slot_id"],
                            "review_image_slot",
                        )
                    else:
                        if infographic_candidate_stale(parsed, slot, selected):
                            block("image_slot_content_changed", "信息图对应的正文已改动，请换图或跳过这张图",
                                  "image_slot", state["image_slot_id"], "review_image_slot")
                        try:
                            selected_path_for_check, _ = repository.get_image_candidate_asset(selected["id"])
                            verify_asset_hash(
                                path=selected_path_for_check,
                                expected_sha256=selected["output_sha256"],
                                resource_type="image_candidate",
                                resource_id=selected["id"],
                            )
                        except NotFoundError:
                            block(
                                "selected_asset_missing",
                                "已采用的规划图片文件不存在",
                                "image_candidate",
                                selected["id"],
                                "review_image_slot",
                            )
        checks["image_slots_decided"] = (
            "blocking"
            if any(item["code"] in {"image_slot_pending", "image_slot_content_changed", "selected_asset_missing", "selected_asset_hash_mismatch"} for item in blockers)
            else "pass"
        )

        cta_path = app.state.brand_asset_path
        if cta_path is not None and not cta_path.is_file():
            block("cta_asset_missing", "固定 CTA 资产不存在", "brand_asset", "brand-cta", "restore_brand_asset")
        checks["assets_complete"] = (
            "blocking"
            if any(
                item["code"]
                in {
                    "cover_asset_not_controlled",
                    "source_image_not_controlled",
                    "selected_asset_missing",
                    "selected_asset_hash_mismatch",
                    "cta_asset_missing",
                }
                for item in blockers
            )
            else "pass"
        )

        operation_status = None if body_only else repository.has_blocking_draft_operation(task_id)
        if operation_status:
            code = "draft_operation_unknown" if operation_status == "unknown" else "draft_operation_in_progress"
            block(code, "存在未完成的草稿操作", "draft_operation", None, "resolve_draft_operation")
            checks["draft_operation_clear"] = "blocking"
        else:
            checks["draft_operation_clear"] = "pass"

        prepared: dict[str, Any] | None = None
        if not blockers and plan is not None:
            adopted_slots = {
                str(state["image_slot_id"]) for state in selected_states
                if is_adopted(state)
            }
            document = materialize_document_images(
                repository.get_artifact(plan["preview_artifact_id"]), selected_states, replacements,
                adopted_slots=adopted_slots if body_only or omit_unusable_suggestions else None,
            )
            if body_only:
                document = extract_delivery_body(document)
            asset_sources: list[dict[str, Any]] = []
            posters = {item["block_id"]: item["caption"] for item in _working_video_posters(report)}

            def add_path_asset(
                *,
                token: str,
                role: str,
                resource_type: str,
                resource_id: str,
                path: Path,
                content_type: str,
                width: int,
                height: int,
                source_url: str | None = None,
                block_id: str | None = None,
                image_slot_id: str | None = None,
                expected_digest: str | None = None,
            ) -> None:
                try:
                    # Only freezing needs a snapshot of every file. Readiness
                    # and working copy can hash one at a time; copy checks the
                    # digest again when it reads each image within its budget.
                    if freeze is not None:
                        content = path.read_bytes()
                        digest = hashlib.sha256(content).hexdigest()
                    else:
                        with path.open("rb") as stream:
                            digest = hashlib.file_digest(stream, "sha256").hexdigest()
                except OSError as exc:
                    raise VersionConflictError("图片文件已变化，请查看新版后再试。") from exc
                if expected_digest is not None and digest != expected_digest:
                    raise VersionConflictError("图片文件与确认时不一致，请重新选择图片。")
                asset_sources.append(
                    {
                        "asset_token": token,
                        "asset_role": role,
                        "source_resource_type": resource_type,
                        "source_resource_id": resource_id,
                        "source_url": source_url,
                        "block_id": block_id,
                        **({"video_poster_caption": posters[block_id]} if block_id in posters else {}),
                        "image_slot_id": image_slot_id,
                        "path": path,
                        **({"content": content} if freeze is not None else {}),
                        "content_type": content_type,
                        "output_sha256": digest,
                        "width": width,
                        "height": height,
                    }
                )

            if cover_asset is not None and not body_only:
                cover_path, cover_type = repository.get_preflight_asset(cover_asset["id"])
                add_path_asset(
                    token="cover",
                    role="cover",
                    resource_type="preflight_asset",
                    resource_id=cover_asset["id"],
                    expected_digest=cover_asset["output_sha256"],
                    path=cover_path,
                    content_type=cover_type,
                    width=int(cover_asset["width"]),
                    height=int(cover_asset["height"]),
                )
            # Preserve article order even if images were supplied in a different order.
            for source_block in source_blocks:
                block_id = source_block.id
                asset = replacement_by_block[block_id]
                path, content_type = repository.get_preflight_asset(asset["id"])
                add_path_asset(
                    token=f"source-{block_id}",
                    role="source_body_image",
                    resource_type="preflight_asset",
                    resource_id=asset["id"],
                    path=path,
                    expected_digest=asset["output_sha256"],
                    content_type=content_type,
                    width=int(asset["width"]),
                    height=int(asset["height"]),
                    source_url=asset["content_url"],
                    block_id=block_id,
                )
            for state in selected_states:
                selected = adopted_candidate(state)
                if selected is None:
                    continue
                path, content_type = repository.get_image_candidate_asset(selected["id"])
                add_path_asset(
                    token=f'planned-{state["image_slot_id"]}',
                    role="planned_image",
                    resource_type="image_candidate",
                    resource_id=selected["id"],
                    path=path,
                    expected_digest=selected["output_sha256"],
                    content_type=content_type,
                    width=int(selected["width"]),
                    height=int(selected["height"]),
                    source_url=selected["content_url"],
                    image_slot_id=state["image_slot_id"],
                )
            body_sources = {
                asset["block_id"] or asset["image_slot_id"]: asset["source_url"]
                for asset in asset_sources if asset["asset_role"] in {"source_body_image", "planned_image"}
            }
            if len(replacement_by_block) != len(source_blocks) or not images_match_article(
                document, parsed, plan, body_sources, legacy=source_version(task) < 3,
            ):
                block("image_placement_mismatch", image_mismatch, "plan", plan["id"], "rerender_theme")
                checks["assets_complete"] = "blocking"
            if cta_path is not None:
                with Image.open(cta_path) as cta_image:
                    cta_width, cta_height = cta_image.size
                    cta_content_type = Image.MIME.get(cta_image.format, "application/octet-stream")
                add_path_asset(
                    token="brand-cta",
                    role="brand_cta",
                    resource_type="brand_asset",
                    resource_id=task["fixed_footer_asset_version"],
                    path=cta_path,
                    content_type=cta_content_type,
                    width=cta_width,
                    height=cta_height,
                    source_url="/api/v1/brand-assets/current/content",
                )
            for source_url, asset_name in referenced_theme_assets(document):
                metadata = theme_asset_metadata(root, asset_name)
                if metadata is None:
                    block(
                        "theme_asset_missing",
                        f"主题装饰资产不存在：{asset_name}",
                        "theme_asset",
                        asset_name,
                        "restore_theme_asset",
                    )
                    checks["assets_complete"] = "blocking"
                    continue
                asset_path, asset_width, asset_height, asset_content_type = metadata
                add_path_asset(
                    token=f"theme-{asset_name.removesuffix('.png')}",
                    role="theme_decoration",
                    resource_type="theme_asset",
                    resource_id=asset_name,
                    path=asset_path,
                    content_type=asset_content_type,
                    width=asset_width,
                    height=asset_height,
                    source_url=source_url,
                )
            try:
                asset_sources.extend(compiled_decoration_assets(document))
            except (ValueError, OSError) as exc:
                block("theme_decoration_invalid", str(exc), "theme_decoration", None, "rerender_theme")
                checks["assets_complete"] = "blocking"
            url_to_token = {
                item["source_url"]: item["asset_token"]
                for item in asset_sources
                if item.get("source_url")
            }
            frozen_html = preserve_wechat_decorative_nodes(
                strip_workbench_editor_attributes(replace_asset_urls(document, url_to_token))
            )
            compatibility = check_frozen_html(
                frozen_html, asset_tokens={item["asset_token"] for item in asset_sources},
            ).to_dict()
            compatibility["preflight_status"] = (
                "REVIEW_RESOLVED" if report.get("status") == "REVIEW" else str(report.get("status") or "PASS")
            )
            if compatibility["status"] != "pass":
                stale_drawing = compatibility["checks"].get("no_legacy_positioned_drawings") == "blocking"
                block(
                    "compatibility_failed",
                    "主题预览仍含旧版定位线稿，请重新渲染当前主题并确认后再保存最终版本"
                    if stale_drawing else describe_html_compatibility_blockers(compatibility["messages"]),
                    "compatibility_report",
                    task_id,
                    "rerender_theme" if stale_drawing else "review_compatibility",
                )
                checks["compatibility"] = "blocking"
            else:
                checks["compatibility"] = "pass"
                prepared = {
                    "snapshot": snapshot,
                    "task": task,
                    "plan": plan,
                    "report": report,
                    "frozen_html": frozen_html,
                    "compatibility_report": compatibility,
                    "assets": asset_sources,
                }

        return (
            {
                "task_id": task_id,
                "ready": not blockers,
                "publication_mode": "local",
                "suggested_draft_slot": repository.suggested_draft_slot(task_id),
                "blockers": blockers,
                "checks": checks,
            },
            prepared if not blockers else None,
        )

    def image_provider_settings_snapshot() -> dict[str, Any]:
        env_path: Path = app.state.runtime_env_path
        file_values = read_env_file(env_path)
        image_setting_keys = (
            "VISUAL_DIRECTOR_IMAGE_PROVIDER",
            "IMAGE_API_KEY",
            "IMAGE_API_ENDPOINT",
            "IMAGE_API_MODEL",
            "IMAGE_API_ADAPTER",
            "IMAGE_API_RESOLUTION",
            # Pre-v0.3 fields remain readable during migration.
            "IMAGE_API_PROTOCOL",
            "IMAGE_API_SIZE",
            "GEMINI_API_KEY",
            "GEMINI_IMAGE_ENDPOINT",
            "GEMINI_IMAGE_MODEL",
            "GEMINI_IMAGE_SIZE",
            # Legacy Agnes keys remain readable for a lossless upgrade.
            "AGNES_API_KEY",
            "AGNES_IMAGE_ENDPOINT",
            "AGNES_IMAGE_MODEL",
            "AGNES_IMAGE_SIZE",
        )
        process_keys = {
            key
            for key in image_setting_keys
            if key in os.environ
        }
        raw_mode = str(
            os.environ.get("VISUAL_DIRECTOR_IMAGE_PROVIDER")
            or file_values.get("VISUAL_DIRECTOR_IMAGE_PROVIDER")
            or "manual"
        ).strip().lower() or "manual"
        legacy_agnes = raw_mode == "agnes"
        legacy_gemini = raw_mode == "gemini"
        mode = "images_api" if legacy_agnes or legacy_gemini else raw_mode
        if app.state.image_provider_config_invalid:
            mode = "manual"
        if mode == "mock" and not allow_mock_generation:
            mode = "manual"
        active_key_name = "GEMINI_API_KEY" if legacy_gemini else "IMAGE_API_KEY"
        active_legacy_key_name = "AGNES_API_KEY" if legacy_agnes else ""
        process_has_primary_key = active_key_name in os.environ
        file_has_primary_key = active_key_name in file_values
        process_api_key = str(
            os.environ.get(active_key_name, "")
            if process_has_primary_key
            else os.environ.get(active_legacy_key_name, "")
            if active_legacy_key_name
            else ""
        ).strip()
        file_api_key = str(
            file_values.get(active_key_name, "")
            if file_has_primary_key
            else file_values.get(active_legacy_key_name, "")
            if active_legacy_key_name
            else ""
        ).strip()
        api_key_configured = bool(
            process_api_key or file_api_key
        )
        credential_source = (
            "process_environment"
            if process_api_key
            else "local_env_file"
            if file_api_key
            else "missing"
        )
        active_provider = app.state.image_provider
        warnings: list[str] = []
        if app.state.image_provider_config_invalid:
            warnings.append("image_settings_invalid")
        if mode == "manual":
            warnings.append("manual_upload_only")
        elif mode == "mock":
            warnings.append("mock_images_are_not_production_assets")
        elif mode == "images_api" and not active_provider.configured:
            warnings.append("image_api_key_missing")
        if legacy_agnes:
            warnings.append("legacy_agnes_settings_mapped_to_images_api")
        if legacy_gemini:
            warnings.append("legacy_gemini_settings_mapped_to_images_api")
        images_endpoint = str(
            os.environ.get("IMAGE_API_ENDPOINT")
            or file_values.get("IMAGE_API_ENDPOINT")
            or (
                "https://generativelanguage.googleapis.com/v1beta/openai/images/generations"
                if legacy_gemini
                else ""
            )
            or os.environ.get("AGNES_IMAGE_ENDPOINT")
            or file_values.get("AGNES_IMAGE_ENDPOINT")
            or (DEFAULT_AGNES_ENDPOINT if legacy_agnes else DEFAULT_IMAGES_API_ENDPOINT)
        )
        images_model = str(
            os.environ.get("IMAGE_API_MODEL")
            or file_values.get("IMAGE_API_MODEL")
            or (
                os.environ.get("GEMINI_IMAGE_MODEL")
                or file_values.get("GEMINI_IMAGE_MODEL")
                if legacy_gemini
                else ""
            )
            or os.environ.get("AGNES_IMAGE_MODEL")
            or file_values.get("AGNES_IMAGE_MODEL")
            or (DEFAULT_AGNES_MODEL if legacy_agnes else DEFAULT_IMAGES_API_MODEL)
        )
        images_resolution = str(
            os.environ.get("IMAGE_API_RESOLUTION")
            or file_values.get("IMAGE_API_RESOLUTION")
            or os.environ.get("IMAGE_API_SIZE")
            or file_values.get("IMAGE_API_SIZE")
            or (
                os.environ.get("GEMINI_IMAGE_SIZE")
                or file_values.get("GEMINI_IMAGE_SIZE")
                if legacy_gemini
                else ""
            )
            or os.environ.get("AGNES_IMAGE_SIZE")
            or file_values.get("AGNES_IMAGE_SIZE")
            or "1K"
        ).upper()
        if images_resolution not in {"1K", "2K"}:
            images_resolution = "1K"
        resolved_adapter = resolve_images_api_adapter(images_endpoint, images_model)
        return {
            "schema_version": IMAGE_PROVIDER_SETTINGS_SCHEMA_VERSION,
            "mode": mode,
            "active_provider": "images_api" if legacy_gemini else active_provider.provider,
            "active_model": active_provider.model,
            "real_generation_available": real_image_generation_available(),
            "api_key_configured": api_key_configured,
            "credential_source": credential_source,
            "managed_by_environment": bool(process_keys),
            "managed_fields": sorted(process_keys),
            "config_file": str(env_path),
            "providers": {
                "images_api": {
                    "endpoint": images_endpoint,
                    "model": images_model,
                    "adapter": resolved_adapter,
                    "resolution": images_resolution,
                    "api_key_configured": bool(
                        str(
                            os.environ.get(active_key_name, "")
                            if active_key_name in os.environ
                            else file_values.get(active_key_name, "")
                            if active_key_name in file_values
                            else os.environ.get(active_legacy_key_name, "")
                            or file_values.get(active_legacy_key_name, "")
                        ).strip()
                    ),
                },
            },
            "legacy_agnes": {
                "detected": legacy_agnes,
                "size": str(
                    os.environ.get("AGNES_IMAGE_SIZE")
                    or file_values.get("AGNES_IMAGE_SIZE")
                    or "1K"
                ),
            },
            "prompt_strategy": "visual_director_managed",
            "external_connection_tested": False,
            "restart_required": False,
            "warnings": warnings,
        }

    @app.get("/api/v1/settings/image-provider")
    def get_image_provider_settings() -> dict[str, Any]:
        return {"settings": image_provider_settings_snapshot()}

    @app.put("/api/v1/settings/image-provider")
    def update_image_provider_settings(
        payload: ImageProviderSettingsRequest,
        request: Request,
        x_settings_intent: str | None = Header(default=None, alias="X-Settings-Intent"),
    ) -> Any:
        if not _local_settings_request(request, x_settings_intent):
            return _error(
                403,
                "local_settings_required",
                "生图配置只允许从本机工作台修改。",
            )
        current = image_provider_settings_snapshot()
        if current["managed_by_environment"]:
            return _error(
                409,
                "image_settings_environment_managed",
                "当前生图配置由进程环境变量托管，请在启动环境中修改后重启。",
                details={"managed_fields": current["managed_fields"]},
            )
        api_key = payload.api_key.strip() if payload.api_key is not None else None
        if payload.clear_api_key and api_key:
            return _error(
                422,
                "image_api_key_conflict",
                "不能同时填写新 Key 和清除 Key。",
            )

        env_path: Path = app.state.runtime_env_path
        file_values = read_env_file(env_path)
        updates = {"VISUAL_DIRECTOR_IMAGE_PROVIDER": payload.mode}
        if payload.mode == "images_api":
            next_endpoint = (payload.endpoint or current["providers"]["images_api"]["endpoint"]).strip()
            next_model = (payload.model or current["providers"]["images_api"]["model"]).strip()
            next_resolution = payload.resolution or current["providers"]["images_api"]["resolution"]
            updates.update(
                {
                    # The endpoint is stored and requested verbatim.  Adapter
                    # selection is deterministic and never exposed as a user setting.
                    "IMAGE_API_ENDPOINT": next_endpoint,
                    "IMAGE_API_MODEL": next_model,
                    "IMAGE_API_ADAPTER": resolve_images_api_adapter(next_endpoint, next_model),
                    "IMAGE_API_RESOLUTION": next_resolution,
                    # Stop stale v0.2 fields from overriding the unified connection.
                    "IMAGE_API_PROTOCOL": "",
                    "IMAGE_API_SIZE": "",
                }
            )
            if app.state.image_provider_config_invalid:
                updates.update(IMAGE_API_TIMEOUT_SECONDS="180", IMAGE_API_RETRY_DELAY_SECONDS="1")
            if payload.clear_api_key:
                updates["IMAGE_API_KEY"] = ""
            elif api_key is not None:
                updates["IMAGE_API_KEY"] = api_key
            elif not str(file_values.get("IMAGE_API_KEY", "")).strip():
                # One-time migration from the removed Gemini/Agnes cards.
                legacy_key = str(
                    file_values.get("GEMINI_API_KEY")
                    or file_values.get("AGNES_API_KEY")
                    or ""
                ).strip()
                if legacy_key:
                    updates["IMAGE_API_KEY"] = legacy_key
        elif api_key is not None or payload.clear_api_key:
            return _error(
                422,
                "image_api_key_mode_invalid",
                "人工上传和 Mock 模式不接收 API Key 修改。",
            )
        prospective_settings = {**file_values, **updates, **os.environ}
        try:
            provider = workbench_image_provider(prospective_settings)
            update_env_file(env_path, updates)
        except (OSError, ValueError) as error:
            return _error(
                422,
                "image_settings_invalid",
                str(error),
            )
        app.state.image_provider = provider
        app.state.image_provider_config_invalid = False
        app.state.runtime_settings = prospective_settings
        return {
            "saved": True,
            "validation_scope": "local_configuration",
            "settings": image_provider_settings_snapshot(),
        }

    def provider_probe_status() -> dict[str, Any]:
        path: Path = app.state.provider_status_path
        if not path.is_file():
            return {"schema_version": "provider_probe_status.v0.1"}
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return {"schema_version": "provider_probe_status.v0.1"}
        return payload if isinstance(payload, dict) else {"schema_version": "provider_probe_status.v0.1"}

    def wechat_publisher_settings_snapshot() -> dict[str, Any]:
        env_path: Path = app.state.runtime_env_path
        file_values = read_env_file(env_path)
        managed_fields = sorted(
            key
            for key in (
                "WECHAT_APP_ID",
                "WECHAT_APP_SECRET",
            )
            if key in os.environ
        )
        app_id = str(
            os.environ.get("WECHAT_APP_ID")
            if "WECHAT_APP_ID" in os.environ
            else file_values.get("WECHAT_APP_ID", "")
        ).strip()
        app_secret = str(
            os.environ.get("WECHAT_APP_SECRET")
            if "WECHAT_APP_SECRET" in os.environ
            else file_values.get("WECHAT_APP_SECRET", "")
        ).strip()
        probe = provider_probe_status().get("wechat_connection")
        return {
            "schema_version": "wechat_publisher_settings.v0.2",
            "credentials_configured": bool(app_id and app_secret),
            "app_id_configured": bool(app_id),
            "app_secret_configured": bool(app_secret),
            "credential_source": (
                "process_environment"
                if app_id and app_secret and {
                    "WECHAT_APP_ID",
                    "WECHAT_APP_SECRET",
                }.issubset(os.environ)
                else "local_env_file"
                if app_id and app_secret
                else "missing"
            ),
            "managed_by_environment": bool(managed_fields),
            "managed_fields": managed_fields,
            "connection_probe": probe if isinstance(probe, dict) else None,
            "config_file": str(env_path),
            "secrets_returned": False,
            "restart_required": False,
        }

    def capability_settings_snapshot() -> dict[str, Any]:
        preferences = read_setup_preferences(app.state.setup_preferences_path)
        image_settings = image_provider_settings_snapshot()
        wechat_settings = wechat_publisher_settings_snapshot()
        publisher_status = (
            app.state.wechat_publisher.quick_status()
            if hasattr(app.state.wechat_publisher, "quick_status")
            else app.state.wechat_publisher.status()
        )
        target_mode = preferences["target_mode"]
        image_ready = bool(image_settings["real_generation_available"])
        wechat_probe = wechat_settings.get("connection_probe") or {}
        publisher_ready = bool(
            publisher_status.get("ready_for_connection_probe", publisher_status.get("ready", False))
        )
        wechat_ready = bool(publisher_ready and wechat_probe.get("ok"))
        required = {
            "typesetting": True,
            "image_generation": target_mode in {"images", "full_delivery"},
            "wechat_draft": target_mode == "full_delivery",
        }
        complete = (
            (not required["image_generation"] or image_ready)
            and (not required["wechat_draft"] or wechat_ready)
        )
        if required["image_generation"] and not image_ready:
            next_action = "configure_image_provider"
        elif required["wechat_draft"] and not wechat_settings["credentials_configured"]:
            next_action = "configure_wechat_credentials"
        elif required["wechat_draft"] and not wechat_ready:
            next_action = "test_wechat_connection"
        else:
            next_action = "create_article"
        return {
            "schema_version": CAPABILITY_SETTINGS_SCHEMA_VERSION,
            "target_mode": target_mode,
            "complete_for_target": complete,
            "next_action": next_action,
            "preferences": preferences,
            "capabilities": {
                "typesetting": {
                    "state": "ready",
                    "required": required["typesetting"],
                },
                "image_generation": {
                    "state": "ready" if image_ready else "configuration",
                    "required": required["image_generation"],
                    "mode": image_settings["mode"],
                },
                "wechat_draft": {
                    "state": (
                        "ready"
                        if wechat_ready
                        else "configuration"
                        if not wechat_settings["credentials_configured"]
                        else "review_required"
                    ),
                    "required": required["wechat_draft"],
                    "publisher_ready": publisher_ready,
                    "connection_tested": bool(
                        wechat_probe.get("checked_at")
                        and wechat_probe.get("code") != "not_checked"
                    ),
                    "connection_ok": bool(wechat_probe.get("ok")),
                },
                "rich_copy": {"state": "ready", "required": False},
                "bundle_export": {"state": "ready", "required": False},
            },
        }

    @app.get("/api/v1/settings/capabilities")
    def get_capability_settings() -> dict[str, Any]:
        return {"settings": capability_settings_snapshot()}

    @app.get("/api/v1/settings/setup-preferences")
    def get_setup_preferences() -> dict[str, Any]:
        return {
            "settings": read_setup_preferences(app.state.setup_preferences_path),
            "onboarding": read_workbench_onboarding(app.state.onboarding_path),
        }

    @app.get("/api/v1/settings/onboarding")
    def get_workbench_onboarding() -> dict[str, Any]:
        return {"onboarding": read_workbench_onboarding(app.state.onboarding_path)}

    @app.post("/api/v1/settings/onboarding/acknowledge")
    def acknowledge_onboarding(
        request: Request,
        x_settings_intent: str | None = Header(default=None, alias="X-Settings-Intent"),
    ) -> Any:
        if not _local_settings_request(request, x_settings_intent):
            return _error(403, "local_settings_required", "请在本机工作台收起上手指南。")
        try:
            return {"onboarding": acknowledge_workbench_onboarding(app.state.onboarding_path)}
        except OSError:
            return _error(500, "onboarding_save_failed", "暂时无法保存指南状态，请稍后重试。")

    @app.get("/api/v1/settings/backups")
    def get_backups(
        request: Request,
        x_settings_intent: str | None = Header(default=None, alias="X-Settings-Intent"),
    ) -> JSONResponse:
        if not _local_settings_request(request, x_settings_intent):
            return _error(403, "local_settings_required", "请在本机工作台查看备份。")
        return JSONResponse(list_backups(app.state.runtime_identity), headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/settings/backups/preview")
    def get_backup_preview(
        request: Request,
        x_settings_intent: str | None = Header(default=None, alias="X-Settings-Intent"),
    ) -> JSONResponse:
        if not _local_settings_request(request, x_settings_intent):
            return _error(403, "local_settings_required", "请在本机工作台核对备份。")
        return JSONResponse(preview_backups(app.state.runtime_identity), headers={"Cache-Control": "no-store"})

    @app.post("/api/v1/settings/backups/cleanup")
    async def post_backup_cleanup(request: Request) -> JSONResponse:
        from .backup_cleanup import BackupCleanupError, cleanup_backups

        if not _local_cleanup_request(request):
            return _cleanup_failure(403, "local_settings_required", "请在本机工作台确认清理重复备份。")
        try:
            payload = await _cleanup_confirmation(request)
        except (ValueError, RecursionError):
            return _cleanup_failure(422, "backup_cleanup_confirmation_required", "请重新查看备份并确认本次清理清单。")
        try:
            result = await run_in_threadpool(cleanup_backups, app.state.runtime_identity, **payload)
        except BackupCleanupError as exc:
            return _cleanup_failure(422 if exc.code == "backup_cleanup_confirmation_required" else 409, exc.code, exc.message)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    def unfinished_access_error(request: Request) -> JSONResponse | None:
        if not _local_cleanup_request(request):
            return _cleanup_failure(403, "local_settings_required", "请在本机工作台查看或清理未完成稿。")
        # CLI pins this request to the service it just verified, even if the port
        # has changed hands since /health. Browser requests are same-origin.
        fingerprints = request.headers.getlist("x-settings-runtime")
        if fingerprints and fingerprints != [app.state.runtime_identity["fingerprint"]]:
            return _cleanup_failure(409, "core_runtime_mismatch", "当前工作台与预期数据不符，请重新核对。")
        return None

    @app.get("/api/v1/settings/unfinished/preview")
    def get_unfinished_preview(request: Request) -> JSONResponse:
        if error := unfinished_access_error(request):
            return error
        return JSONResponse(repository.preview_unfinished(), headers={"Cache-Control": "no-store"})

    @app.post("/api/v1/settings/unfinished/cleanup")
    async def post_unfinished_cleanup(request: Request) -> JSONResponse:
        from .unfinished_cleanup import UnfinishedCleanupError

        if error := unfinished_access_error(request):
            return error
        try:
            payload = await _cleanup_confirmation(request, unfinished=True)
        except (ValueError, RecursionError):
            return _cleanup_failure(422, "unfinished_confirmation_required", "请重新查看未完成稿并确认所选稿件。")
        try:
            result = await run_in_threadpool(repository.cleanup_unfinished, **payload)
        except UnfinishedCleanupError as exc:
            status = 422 if exc.code == "unfinished_confirmation_required" else 409
            return _cleanup_failure(status, exc.code, exc.message)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/settings/backups/{backup_id}/verification")
    def get_backup_verification(
        backup_id: str,
        request: Request,
        x_settings_intent: str | None = Header(default=None, alias="X-Settings-Intent"),
    ) -> JSONResponse:
        if not _local_settings_request(request, x_settings_intent):
            return _error(403, "local_settings_required", "请在本机工作台核验备份。")
        result = check_backup(app.state.runtime_identity, backup_id)
        if result is None:
            return _error(404, "backup_unavailable", "备份位置已变化或无法读取，请刷新列表。")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/settings/software-update")
    def software_update_status() -> dict[str, Any]:
        return app.state.software_update.status()

    @app.post("/api/v1/settings/software-update/ignore")
    def ignore_software_update(
        payload: IgnoreSoftwareUpdateRequest,
        request: Request,
        x_settings_intent: str | None = Header(default=None, alias="X-Settings-Intent"),
    ) -> Any:
        if not _local_settings_request(request, x_settings_intent):
            return _error(403, "local_settings_required", "请在本机工作台忽略此版本。")
        try:
            return app.state.software_update.ignore(payload.version)
        except ValueError:
            return _error(409, "software_update_changed", "可用版本已变化，请刷新后重试。")
        except OSError:
            return _error(500, "software_update_ignore_failed", "未能保存忽略设置，请稍后重试。")

    @app.put("/api/v1/settings/setup-preferences")
    def update_setup_preferences(
        payload: SetupPreferencesRequest,
        request: Request,
        x_settings_intent: str | None = Header(default=None, alias="X-Settings-Intent"),
    ) -> Any:
        if not _local_settings_request(request, x_settings_intent):
            return _error(403, "local_settings_required", "本机能力设置只允许从本机工作台修改。")
        try:
            settings = write_setup_preferences(
                app.state.setup_preferences_path,
                payload.target_mode,
            )
        except (OSError, ValueError) as error:
            return _error(422, "setup_preferences_invalid", str(error))
        return {"saved": True, "settings": settings, "capability_settings": capability_settings_snapshot()}

    @app.get("/api/v1/settings/wechat-publisher")
    def get_wechat_publisher_settings() -> dict[str, Any]:
        return {"settings": wechat_publisher_settings_snapshot()}

    @app.put("/api/v1/settings/wechat-publisher")
    def update_wechat_publisher_settings(
        payload: WechatPublisherSettingsRequest,
        request: Request,
        x_settings_intent: str | None = Header(default=None, alias="X-Settings-Intent"),
    ) -> Any:
        if not _local_settings_request(request, x_settings_intent):
            return _error(403, "local_settings_required", "微信公众号配置只允许从本机工作台修改。")
        current = wechat_publisher_settings_snapshot()
        if current["managed_by_environment"]:
            return _error(
                409,
                "wechat_settings_environment_managed",
                "当前微信公众号配置由进程环境变量托管，请在启动环境中修改后重启。",
                details={"managed_fields": current["managed_fields"]},
            )
        if payload.clear_credentials and (payload.app_id or payload.app_secret):
            return _error(422, "wechat_credentials_conflict", "不能同时填写新凭据和清除凭据。")
        updates: dict[str, str] = {}
        if payload.clear_credentials:
            updates.update({"WECHAT_APP_ID": "", "WECHAT_APP_SECRET": ""})
        else:
            if payload.app_id is not None:
                updates["WECHAT_APP_ID"] = payload.app_id.strip()
            if payload.app_secret is not None:
                updates["WECHAT_APP_SECRET"] = payload.app_secret.strip()
        if not updates:
            return _error(422, "wechat_settings_empty", "没有需要保存的微信公众号配置。")
        try:
            update_env_file(app.state.runtime_env_path, updates)
            write_probe_status(
                app.state.provider_status_path,
                "wechat_connection",
                {"ok": False, "code": "not_checked", "checked_at": None},
            )
        except (OSError, ValueError) as error:
            return _error(422, "wechat_settings_invalid", str(error))
        app.state.runtime_settings = {
            **read_env_file(app.state.runtime_env_path),
            **os.environ,
        }
        app.state.wechat_publisher.invalidate_token_cache()
        return {"saved": True, "settings": wechat_publisher_settings_snapshot()}

    @app.post("/api/v1/settings/wechat-publisher/probe")
    def probe_wechat_publisher(
        request: Request,
        x_settings_intent: str | None = Header(default=None, alias="X-Settings-Intent"),
    ) -> Any:
        if not _local_settings_request(request, x_settings_intent):
            return _error(403, "local_settings_required", "微信公众号连通性检测只允许从本机发起。")
        values = {**read_env_file(app.state.runtime_env_path), **os.environ}
        result = app.state.wechat_connection_probe.probe(
            str(values.get("WECHAT_APP_ID") or "").strip(),
            str(values.get("WECHAT_APP_SECRET") or "").strip(),
        )
        # The probe obtains its own token. Never keep using an older cached one.
        app.state.wechat_publisher.invalidate_token_cache()
        try:
            write_probe_status(app.state.provider_status_path, "wechat_connection", result)
        except OSError:
            pass
        return result

    @app.post("/api/v1/settings/network/public-ip-probe")
    def probe_public_ip(
        request: Request,
        x_settings_intent: str | None = Header(default=None, alias="X-Settings-Intent"),
    ) -> Any:
        if not _local_settings_request(request, x_settings_intent):
            return _error(403, "local_settings_required", "公网 IP 检测只允许从本机显式发起。")
        result = app.state.public_ip_probe.probe()
        try:
            write_probe_status(app.state.provider_status_path, "public_ip", result)
        except OSError:
            pass
        return result

    @app.get("/api/health")
    @app.get("/health")
    def health() -> dict[str, Any]:
        runtime = {
            **app.state.runtime_identity,
            "task_count": int(repository.list_tasks_page(page=1, page_size=1, include_unplanned=True)["total"]),
        }
        return {
            "status": "ok",
            "application": "wechat_visual_director_workbench",
            "application_version": application_version(),
            "task_workflow_contract_version": TASK_WORKFLOW_CONTRACT_VERSION,
            "planner": "editorial_brief",
            "image_provider": app.state.image_provider.provider,
            "image_provider_configured": app.state.image_provider.configured,
            "image_provider_settings_schema_version": IMAGE_PROVIDER_SETTINGS_SCHEMA_VERSION,
            "capability_settings_schema_version": CAPABILITY_SETTINGS_SCHEMA_VERSION,
            "image_prompt_version": IMAGE_PROMPT_VERSION,
            "text_planner_provider": "host_agent",
            "host_light_edits": True,
            "text_planner_model": "host_managed",
            "text_planner_configured": False,
            "text_planner_prompt_version": HOST_AGENT_PROMPT_VERSION,
            "editorial_brief_schema_version": EDITORIAL_BRIEF_SCHEMA_VERSION,
            "editorial_brief_normalizer_version": EDITORIAL_BRIEF_NORMALIZER_VERSION,
            "preflight_schema_version": PREFLIGHT_SCHEMA_VERSION,
            "preflight_ruleset_version": PREFLIGHT_RULESET_VERSION,
            "publication_schema_version": PUBLICATION_SCHEMA_VERSION,
            "publication_mode": "local",
            "runtime_identity": runtime,
        }

    @app.get("/api/v1/theme-gallery")
    def theme_gallery(request: Request, theme_id: str | None = None, summary: bool = False,
                      x_local_intent: str | None = Header(default=None, alias="X-Local-Intent")) -> dict[str, Any]:
        return {
            "schema_version": THEME_GALLERY_SCHEMA_VERSION,
            "themes": build_theme_gallery(theme_id=theme_id, summary=summary,
                                          include_actions=summary and local_theme_operator(request, x_local_intent)),
        }

    @app.get("/api/v1/theme-card-specimens")
    def theme_card_specimens(variant: ThemeCardVariant = "hero") -> dict[str, Any]:
        return {"specimens": build_theme_card_specimens(variant)}

    def local_theme_operator(request: Request, intent: str | None) -> bool:
        return len(request.headers.getlist("x-local-intent")) == 1 and _local_settings_request(request, intent)

    @app.get("/api/v1/theme-packs")
    def list_theme_packs(
        request: Request,
        x_local_intent: str | None = Header(default=None, alias="X-Local-Intent"),
    ) -> Any:
        items = installed_theme_packs()
        result = {"schema_version": THEME_PACK_SCHEMA_VERSION, "items": items}
        if local_theme_operator(request, x_local_intent):
            result["undo_tokens"] = {
                item["id"]: token for item in items
                if (token := theme_pack_undo_token(item["id"], expected_manifest=item))
            }
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    def theme_pack_failure(exc: ThemePackError) -> JSONResponse:
        details = {"field_errors": exc.field_errors, "delivery_report": exc.delivery_report}
        status = 500 if exc.code == "theme_pack_install_failed" else 422
        if exc.code in {"theme_pack_conflict", "theme_pack_changed"}:
            status = 409
            details["next_action"] = (
                "confirm_theme_pack_conflict" if exc.code == "theme_pack_conflict" else "review_theme_pack_again"
            )
            if exc.conflict:
                details["conflict"] = exc.conflict
        return _error(status, exc.code, str(exc), details=details)

    @app.post("/api/v1/theme-packs/validate")
    async def validate_theme_pack(
        request: Request,
        theme_file: UploadFile = File(...),
        x_local_intent: str | None = Header(default=None, alias="X-Local-Intent"),
    ) -> Any:
        if not _local_settings_request(request, x_local_intent):
            return _error(403, "local_operator_required", "主题扩展包只能由本机操作员校验")
        content = await theme_file.read(THEME_PACK_MAX_BYTES + 1)
        if len(content) > THEME_PACK_MAX_BYTES:
            return _error(413, "theme_pack_too_large", "主题扩展包不能超过 2 MB")
        try:
            manifest, report = validate_theme_pack_delivery_bytes(content, theme_file.filename or "theme.json")
        except ThemePackError as exc:
            return theme_pack_failure(exc)
        return {"valid": True, "manifest": manifest, "delivery_report": report}

    # New clients use /install: an older server would ignore confirmation fields
    # at the original endpoint and overwrite the installed pack unconditionally.
    @app.post("/api/v1/theme-packs/install")
    @app.post("/api/v1/theme-packs")
    async def install_theme_pack(
        request: Request,
        theme_file: UploadFile = File(...),
        action: Literal["replace", "save_as"] | None = Form(None),
        expected_conflict: str | None = Form(None),
        x_local_intent: str | None = Header(default=None, alias="X-Local-Intent"),
    ) -> Any:
        if not local_theme_operator(request, x_local_intent):
            return _error(403, "local_operator_required", "主题扩展包只能安装到本机")
        form = await request.form()
        if (request.query_params or len(form) != len(form.multi_items())
                or set(form) - {"theme_file", "action", "expected_conflict"}):
            return _error(422, "theme_pack_invalid", "请只提交一份主题文件和一组明确的导入选择。")
        content = await theme_file.read(THEME_PACK_MAX_BYTES + 1)
        if len(content) > THEME_PACK_MAX_BYTES:
            return _error(413, "theme_pack_too_large", "主题扩展包不能超过 2 MB")
        try:
            result = await run_in_threadpool(
                install_theme_pack_bytes, content, theme_file.filename or "theme.json",
                with_report=True, action=action, expected_conflict=expected_conflict,
            )
        except ThemePackError as exc:
            return theme_pack_failure(exc)
        return {"installed": True, **result}

    @app.post("/api/v1/theme-packs/{theme_id}/undo-replace")
    async def undo_theme_replace(
        theme_id: str,
        request: Request,
        x_local_intent: str | None = Header(default=None, alias="X-Local-Intent"),
    ) -> Any:
        if not local_theme_operator(request, x_local_intent):
            return _error(403, "local_operator_required", "主题替换只能由本机操作员撤销")
        try:
            payload = await _confirmation_json(request)
            token = payload.get("expected_undo")
            if payload.keys() != {"expected_undo"} or not isinstance(token, str) or not re.fullmatch("[a-f0-9]{64}", token):
                raise ValueError
        except (ValueError, RecursionError):
            return _error(422, "theme_pack_invalid", "请确认要撤销的主题替换。")
        try:
            return await run_in_threadpool(undo_theme_pack_replace, theme_id, token)
        except ThemePackError as exc:
            return theme_pack_failure(exc)

    @app.delete("/api/v1/theme-packs/{theme_id}")
    def remove_theme_pack(
        theme_id: str,
        request: Request,
        expected_revision: str | None = Query(None),
        x_local_intent: str | None = Header(default=None, alias="X-Local-Intent"),
    ) -> Any:
        if not local_theme_operator(request, x_local_intent):
            return _error(403, "local_operator_required", "主题扩展包只能从本机删除")
        # Only the original empty request may omit a revision. Never interpret
        # an ambiguous or misplaced confirmation as a legacy delete.
        if (set(request.query_params) - {"expected_revision"} or len(request.query_params.multi_items()) > 1
                or request.headers.get("content-length", "0") != "0" or "transfer-encoding" in request.headers):
            return _error(422, "theme_pack_invalid", "请重新查看并确认要删除的主题版本。")
        try:
            deleted = delete_theme_pack(theme_id, expected_revision=expected_revision)
        except ThemePackError as exc:
            if exc.code == "theme_pack_changed":
                return theme_pack_failure(exc)
            return _error(409, "theme_pack_protected", str(exc))
        if not deleted:
            return _error(404, "theme_pack_not_found", "主题扩展包不存在")
        return {"deleted": True, "theme_id": theme_id}

    @app.get("/api/v1/theme-packs/{theme_id}/export")
    def download_theme_pack(theme_id: str) -> Any:
        try:
            content = export_theme_pack(theme_id)
        except ThemePackError as exc:
            return _error(404, "theme_pack_not_found", str(exc))
        return Response(
            content=content,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{theme_id}.vdtheme"'},
        )

    @app.get("/api/v1/article-tasks")
    def list_tasks(
        page: int | None = Query(default=None, ge=1),
        page_size: int | None = Query(default=None, ge=1, le=50),
        q: str = Query(default="", max_length=200),
        scope: Literal["ready", "all"] = "ready",
    ) -> dict[str, Any]:
        # Existing CLI discovery may explicitly request internal, unplanned tasks.
        include_unplanned = scope == "all"
        if page is None and page_size is None and not q.strip():
            items = [_public_task(task) for task in repository.list_tasks(include_unplanned=include_unplanned)]
            return {"items": items, "next_cursor": None}
        resolved_page = page or 1
        resolved_page_size = page_size or 8
        result = repository.list_tasks_page(page=resolved_page, page_size=resolved_page_size, query=q, include_unplanned=include_unplanned)
        total = int(result["total"])
        total_pages = max(1, (total + resolved_page_size - 1) // resolved_page_size)
        return {
            "schema_version": "article_task_page.v0.1",
            "items": [_public_task(task) for task in result["items"]],
            "page": resolved_page,
            "page_size": resolved_page_size,
            "total": total,
            "total_pages": total_pages,
            "has_previous": resolved_page > 1,
            "has_next": resolved_page < total_pages,
            "next_cursor": None,
        }

    @app.post("/api/v1/article-tasks/batch-delete")
    def batch_delete_tasks(payload: BatchDeleteTasksRequest) -> dict[str, Any]:
        result = repository.delete_tasks(payload.task_ids)
        return {
            "schema_version": "task_batch_delete_result.v0.1",
            "deleted_count": len(result["deleted_task_ids"]),
            **result,
        }

    @app.get("/api/v1/blind-reviews/{eval_set_id}")
    def get_blind_review_set(eval_set_id: str, reviewer_id: str) -> Any:
        dataset: BlindReviewDataset | None = app.state.blind_review_dataset
        if dataset is None:
            raise NotFoundError("当前发行包未包含盲评实验样本")
        if eval_set_id != dataset.eval_set_id:
            raise NotFoundError("盲评集合不存在")
        if reviewer_id not in dataset.reviewers:
            return _error(422, "unknown_reviewer", "请选择有效的评审身份")
        submitted = {
            item["sample_id"]
            for item in repository.list_blind_review_submissions(eval_set_id, reviewer_id)
        }
        return dataset.public_set(reviewer_id, submitted)

    @app.get(
        "/api/v1/blind-reviews/{eval_set_id}/reviewers/{reviewer_id}/samples/{sample_id}/candidates/{position}/preview",
        response_class=HTMLResponse,
    )
    def get_blind_candidate_preview(
        eval_set_id: str,
        reviewer_id: str,
        sample_id: str,
        position: str,
    ) -> Any:
        dataset: BlindReviewDataset | None = app.state.blind_review_dataset
        if dataset is None:
            raise NotFoundError("当前发行包未包含盲评实验样本")
        if eval_set_id != dataset.eval_set_id:
            raise NotFoundError("盲评集合不存在")
        try:
            return HTMLResponse(dataset.preview_html(reviewer_id, sample_id, position))
        except KeyError as exc:
            raise NotFoundError(str(exc)) from exc

    @app.post(
        "/api/v1/blind-reviews/{eval_set_id}/samples/{sample_id}/submissions",
        status_code=201,
    )
    def submit_blind_review(
        eval_set_id: str,
        sample_id: str,
        payload: BlindReviewSubmissionRequest,
    ) -> Any:
        dataset: BlindReviewDataset | None = app.state.blind_review_dataset
        if dataset is None:
            raise NotFoundError("当前发行包未包含盲评实验样本")
        if eval_set_id != dataset.eval_set_id or sample_id not in dataset.samples_by_id:
            raise NotFoundError("盲评样本不存在")
        if payload.reviewer_id not in dataset.reviewers:
            return _error(422, "unknown_reviewer", "请选择有效的评审身份")
        expected_token = dataset.assignment_token(payload.reviewer_id, sample_id)
        if payload.assignment_token != expected_token:
            return _error(409, "assignment_changed", "候选顺序已变化，请刷新页面后重新评分", retryable=True)
        response = payload.model_dump(mode="json")
        repository.create_blind_review_submission(
            eval_set_id=eval_set_id,
            reviewer_id=payload.reviewer_id,
            sample_id=sample_id,
            assignment_token=payload.assignment_token,
            response=response,
        )
        completed = len(repository.list_blind_review_submissions(eval_set_id, payload.reviewer_id))
        return {
            "submitted": True,
            "sample_id": sample_id,
            "locked": True,
            "progress": {"completed": completed, "total": len(dataset.samples)},
        }

    @app.get("/api/v1/blind-reviews/{eval_set_id}/results")
    def get_blind_review_results(eval_set_id: str) -> Any:
        dataset: BlindReviewDataset | None = app.state.blind_review_dataset
        if dataset is None:
            raise NotFoundError("当前发行包未包含盲评实验样本")
        if eval_set_id != dataset.eval_set_id:
            raise NotFoundError("盲评集合不存在")
        submissions = repository.list_blind_review_submissions(eval_set_id)
        expected = len(dataset.samples) * len(dataset.reviewers)
        if len(submissions) < expected:
            return _error(
                409,
                "review_incomplete",
                "两位评审者全部提交后才能统一揭盲",
                details={"completed": len(submissions), "total": expected},
            )
        totals = {
            "baseline": {key: [] for key, _, _ in BLIND_REVIEW_DIMENSIONS},
            "candidate": {key: [] for key, _, _ in BLIND_REVIEW_DIMENSIONS},
        }
        preferences = {"baseline": 0, "candidate": 0, "tie": 0}
        for submission in submissions:
            reviewer_id = submission["reviewer_id"]
            sample_id = submission["sample_id"]
            response = submission["response"]
            for key, _, _ in BLIND_REVIEW_DIMENSIONS:
                rating = response["scores"][key]
                left_source = dataset.source_for_position(reviewer_id, sample_id, "left")
                right_source = dataset.source_for_position(reviewer_id, sample_id, "right")
                totals[left_source][key].append(rating["left"])
                totals[right_source][key].append(rating["right"])
            preferred = response["preferred_candidate"]
            if preferred == "tie":
                preferences["tie"] += 1
            else:
                preferences[dataset.source_for_position(reviewer_id, sample_id, preferred)] += 1
        averages = {
            source: {
                key: round(sum(values) / len(values), 2)
                for key, values in dimensions.items()
            }
            for source, dimensions in totals.items()
        }
        return {
            "eval_set_id": eval_set_id,
            "revealed": True,
            "formal_conclusion_allowed": False,
            "sources": {
                "baseline": "R · 确定性规则方案",
                "candidate": "L · 固定快照文本规划方案",
            },
            "average_scores": averages,
            "preferences": preferences,
            "note": dataset.manifest["note"],
        }

    @app.post("/api/v1/article-tasks", status_code=201)
    async def create_task(
        account_id: str = Form("default"),
        markdown_file: UploadFile = File(...),
        article_type: str | None = Form(None),
        title_override: str | None = Form(None),
        allow_light_edits: bool = Form(False),
        idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    ) -> Any:
        if idempotency_key is not None and (not idempotency_key.strip() or len(idempotency_key) > 200):
            return _error(422, "invalid_idempotency_key", "Idempotency-Key must contain 1 to 200 characters")
        if not markdown_file.filename or not markdown_file.filename.lower().endswith((".md", ".markdown")):
            return _error(415, "unsupported_media_type", "只支持 .md 或 .markdown 文件")
        raw = await markdown_file.read()
        if len(raw) > 2 * 1024 * 1024:
            return _error(413, "file_too_large", "Markdown 文件不能超过 2MB")
        try:
            markdown = raw.decode("utf-8")
        except UnicodeDecodeError:
            return _error(422, "invalid_encoding", "Markdown 必须使用 UTF-8 编码")
        preflight = run_preflight(
            markdown,
            title_override=title_override,
            requested_article_type=article_type,
        )
        preflight_report = preflight.report.to_dict()
        if preflight.report.status == "BLOCK" or preflight.parsed is None:
            return _error(
                422,
                "preflight_blocked",
                "Markdown 预检未通过，请修复阻断项后重试",
                details={"preflight_report": preflight_report},
            )
        parsed = preflight.parsed
        resolved_type = classify_article(parsed, article_type)
        warnings = [
            {"code": finding.code, "message": finding.message}
            for finding in preflight.report.findings
        ]
        input_summary = {
            **({"allow_light_edits": True} if allow_light_edits else {}),
            "source_parser_version": SOURCE_PARSER_VERSION,
            "article_type_source": ("user" if article_type == resolved_type else
                                    "frontmatter" if parsed.frontmatter.get("article_type") == resolved_type else "suggested"),
            "title_source": parsed.title_source if parsed.title_source != "override" else "frontmatter",
            "section_count": parsed.section_count,
            "image_reference_count": parsed.image_reference_count,
            "warnings": warnings,
            "preflight_report": preflight_report,
        }
        request_hash = hash_json(
            {
                "account_id": account_id,
                "article_type": resolved_type,
                "title": parsed.title,
                "normalized_hash": preflight.report.normalized_hash,
                **({"allow_light_edits": True} if allow_light_edits else {}),
            }
        )
        task, idempotency_replayed = repository.create_task(
            account_id=account_id,
            title=parsed.title,
            article_type=resolved_type,
            markdown=markdown,
            source_hash=preflight.report.source_hash,
            normalized_markdown=preflight.normalized_markdown,
            normalized_hash=preflight.report.normalized_hash,
            input_summary=input_summary,
            idempotency_key=idempotency_key,
            request_hash=request_hash if idempotency_key else None,
        )
        if idempotency_replayed and not task["input_summary"].get("preflight_report"):
            task["input_summary"]["preflight_report"] = preflight_for_task(task)
        return {
            "task": _public_task(task),
            "input_summary": task["input_summary"],
            **handoff_fields(task),
            "idempotency_replayed": idempotency_replayed,
        }

    def handoff_fields(task: dict[str, Any]) -> dict[str, Any]:
        report = task["input_summary"].get("preflight_report") or {}
        handoff = task_handoff(task, reviewable=bool(task["review_path"]),
                               planning_allowed=bool(report.get("planning_allowed")))
        return {"review_path": task["review_path"], "available_actions": list(handoff.actions),
                "next_action": handoff.next_action}

    def task_detail(task_id: str) -> dict[str, Any]:
        snapshot = repository.delivery_snapshot(task_id)
        task = snapshot.task
        posters = _working_video_posters(task["input_summary"].get("preflight_report") or {})
        return {
            "task": _public_task(task),
            **({"video_posters": posters} if posters else {}),
            "delivery_guard": snapshot.guard,
            "progress": task["progress"],
            "input_summary": task["input_summary"],
            **handoff_fields(task),
            "last_error": task["last_error"],
        }

    @app.get("/api/v1/article-tasks/{task_id}")
    def get_task(task_id: str) -> dict[str, Any]:
        ensure_preflight_report(task_id)
        return task_detail(task_id)

    @app.patch("/api/v1/article-tasks/{task_id}/publication-draft")
    def save_publication_draft(
        task_id: str,
        payload: SavePublicationMetadataRequest,
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> dict[str, Any]:
        if operator_id not in {"operator", "product_owner"}:
            return _error(422, "invalid_operator", "请选择有效的操作身份")
        return repository.save_publication_draft_metadata(
            task_id=task_id,
            metadata=payload.model_dump(exclude={"expected_metadata"}),
            expected_metadata=payload.expected_metadata.model_dump() if payload.expected_metadata else None,
            operator_id=operator_id,
        )

    def editor_response(snapshot) -> dict[str, Any]:
        task, plan = snapshot.task, snapshot.plan
        document = content_editor_document(
            parsed_task_article(task),
            task["content_edits"],
            task_id=task["id"],
            plan_id=plan["id"],
            preview_url=f'/api/v1/render-artifacts/{plan["preview_artifact_id"]}/content',
        ) | {"delivery_guard": snapshot.guard}
        if task["light_edits"] and not task["active_publication_revision_id"]:
            document["light_edits"] = [
                {key: item[key] for key in ("id", "block_id", "original", "replacement", "status")}
                for item in task["light_edits"]
            ]
        return document

    @app.get("/api/v1/article-tasks/{task_id}/content-editor")
    def get_content_editor(task_id: str) -> Any:
        snapshot = repository.delivery_snapshot(task_id)
        if not snapshot.plan:
            return _error(409, "plan_not_selected", "请先生成并选定视觉方案")
        return editor_response(snapshot)

    @app.post("/api/v1/article-tasks/{task_id}/content-editor/restore")
    def restore_content_editor(
        task_id: str,
        payload: RestoreLightEditsRequest,
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> Any:
        if not payload.confirm:
            return _error(422, "confirmation_required", "请先确认要恢复的原句。")
        return update_content(task_id, payload, operator_id)

    @app.patch("/api/v1/article-tasks/{task_id}/content-editor")
    def save_content_editor(
        task_id: str,
        payload: ContentEditRequest,
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> Any:
        return update_content(task_id, payload, operator_id)

    def update_content(
        task_id: str, payload: ContentEditRequest | RestoreLightEditsRequest, operator_id: str,
    ) -> Any:
        if operator_id not in {"operator", "product_owner"}:
            return _error(422, "invalid_operator", "请选择有效的操作身份")
        repository.assert_task_editable(task_id)
        snapshot = repository.delivery_snapshot(task_id)
        task = snapshot.task
        if not snapshot.plan:
            return _error(409, "plan_not_selected", "请先生成并选定视觉方案")
        guard = payload.expected_delivery_guard.model_dump() if payload.expected_delivery_guard else None
        if payload.expected_revision != task["content_edits"]["revision"] or (
            guard is not None and not snapshot.matches_body(guard)
        ):
            raise VersionConflictError("正文或排版已有新版，请刷新后重试。")
        previous_article = parsed_task_article(task)
        blocks = {block.id: block for block in previous_article.blocks}
        title = task["title"]
        updates: dict[str, Any] = {}
        records = task["light_edits"]
        if isinstance(payload, RestoreLightEditsRequest):
            try:
                updates, records = restore_light_edits(
                    records, {key: b.content for key, b in blocks.items()}, payload.ids,
                )
                for key, value in updates.items():
                    if validate_content_for_block(blocks[key], value) != value:
                        raise ValueError("原句无法完整恢复，未修改正文。")
            except ValueError as error:
                return _error(422, "invalid_light_edit_restore", str(error))
        elif payload.target == "title":
            if payload.block_id is not None or not isinstance(payload.content, str):
                return _error(422, "invalid_content_edit", "标题编辑参数无效")
            title = payload.content.strip()
            if not title or len(title) > 120:
                return _error(422, "invalid_content_edit", "标题不能为空，且不能超过 120 字")
        else:
            if payload.block_id is None:
                return _error(422, "invalid_content_edit", "正文编辑必须指定内容块")
            block = blocks.get(payload.block_id)
            if block is None or block.type not in EDITABLE_BLOCK_TYPES:
                return _error(422, "invalid_content_edit", "该内容块不存在或不可编辑")
            try:
                updates[block.id] = validate_content_for_block(block, payload.content)
            except ValueError as error:
                return _error(422, "invalid_content_edit", str(error))
            records = reconcile_manual(records, block.id, block.content, updates[block.id])

        edits = task["content_edits"]
        parsed = parsed_task_article({**task, "title": title, "content_edits": {
            **edits, "blocks": {**edits["blocks"], **updates},
        }})
        rendered_plans = []
        try:
            for plan in repository.list_plans(task_id):
                validated = validate_plan_for_article(rebind_edited_plan(plan, parsed, previous_article=previous_article), parsed)
                rendered_plans.append(
                    (
                        plan["id"],
                        validated,
                        render_preview(parsed, validated, brand_profile=app.state.brand_profile),
                    )
                )
        except (ValueError, IndexError) as error:
            return _error(422, "content_edit_breaks_layout", f"这次修改无法保持现有组件结构：{error}")

        saved = repository.save_content_edit_and_refresh_previews(
            task_id=task_id,
            expected_revision=payload.expected_revision,
            expected_delivery_guard=guard,
            title=title,
            block_updates=updates,
            light_edits=records,
            restoring=isinstance(payload, RestoreLightEditsRequest),
            rendered_plans=rendered_plans,
            operator_id=operator_id,
        )
        return editor_response(saved["snapshot"]) | {"saved_at": saved["saved_at"]}

    @app.get("/api/v1/article-tasks/{task_id}/publication-readiness")
    def get_publication_readiness(task_id: str) -> dict[str, Any]:
        readiness, _ = publication_readiness(task_id)
        return readiness

    @app.get("/api/v1/article-tasks/{task_id}/publication-revisions")
    def get_publication_revisions(task_id: str) -> dict[str, Any]:
        return {
            "task_id": task_id,
            "items": [
                _public_publication_revision(
                    item,
                    suggested_draft_slot=repository.suggested_draft_slot(task_id),
                )
                for item in repository.list_publication_revisions(task_id)
            ],
        }

    @app.post("/api/v1/article-tasks/{task_id}/publication-revisions", status_code=201)
    def freeze_publication_revision(
        task_id: str,
        payload: FreezePublicationRequest,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> Any:
        if operator_id not in {"operator", "product_owner"}:
            return _error(422, "invalid_operator", "请选择有效的操作身份")
        request = FreezeRequest(
            task_id=task_id,
            expected_task_version=payload.expected_task_version,
            expected_content_revision=payload.expected_content_revision,
            metadata=payload.metadata.model_dump(mode="json"),
            expected_delivery_guard=payload.expected_delivery_guard.model_dump() if payload.expected_delivery_guard else None,
        )
        try:
            revision, updated_task = freeze_publication(
                repository, request, idempotency_key=idempotency_key,
                operator_id=operator_id, prepare=publication_readiness,
            )
        except PublicationBlocked as exc:
            return _error(409, "publication_gate_blocked", str(exc), details=exc.details)
        return {
            "revision": _public_publication_revision(
                revision,
                suggested_draft_slot=repository.suggested_draft_slot(task_id),
            ),
            "task": _public_task(updated_task),
        }

    @app.get("/api/v1/publication-revisions/{revision_id}")
    def get_publication_revision(revision_id: str) -> dict[str, Any]:
        revision = repository.get_publication_revision(revision_id)
        return _public_publication_revision(
            revision,
            suggested_draft_slot=repository.suggested_draft_slot(revision["task_id"]),
        )

    @app.get("/api/v1/publication-revisions/{revision_id}/content", response_class=HTMLResponse)
    def publication_revision_content(revision_id: str) -> HTMLResponse:
        revision = repository.get_publication_revision(revision_id)
        assets = repository.list_publication_assets(revision_id)
        document = render_frozen_asset_urls(
            revision["frozen_html"],
            {item["asset_token"]: item["content_url"] for item in assets},
        )
        return HTMLResponse(
            content=document,
            headers={
                "Content-Security-Policy": "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline';",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )

    @app.get("/api/v1/publishers/wechat/status")
    def wechat_publisher_status() -> dict[str, Any]:
        return app.state.wechat_publisher.status()

    @app.get("/api/v1/article-tasks/{task_id}/clipboard")
    def working_clipboard_payload(
        task_id: str,
        request: Request,
        plan_id: str = Query(..., min_length=1),
        plan_revision: int = Query(..., ge=1),
        content_revision: int = Query(..., ge=0),
        expected_body_hash: str | None = Query(default=None, min_length=1),
        x_local_intent: str | None = Header(default=None, alias="X-Local-Intent"),
    ) -> Any:
        if not _local_settings_request(request, x_local_intent):
            return _error(403, "local_intent_required", "请从本机工作台复制图文")
        try:
            # Compare the requested edition against the exact inputs used for rendering.
            proof = {"task_id": task_id, "plan_id": plan_id, "plan_revision": plan_revision,
                     "content_revision": content_revision, "body_hash": expected_body_hash}
            readiness, prepared = publication_readiness(task_id, body_only=True, copy_proof=proof)
            if prepared is None:
                blockers = readiness["blockers"]
                if blockers:
                    blocker = blockers[0]
                    return _error(409, blocker["code"], f'{blocker["message"]}，尚未复制。', details={"blockers": blockers})
                return _error(409, "clipboard_body_unavailable", "正文尚未准备好，请重新打开工作台后再试。")
            assets = [{**source, "id": source["asset_token"]} for source in prepared["assets"]]
            by_id = {asset["id"]: asset for asset in assets}
            payload = build_clipboard_payload(
                {"frozen_html": prepared["frozen_html"], "metadata": {"title": prepared["task"]["title"]},
                 "visual_plan": prepared["plan"]},
                assets,
                lambda asset_id: f"asset://{asset_id}",
                read_asset=lambda asset_id: (by_id[asset_id].get("path") or by_id[asset_id]["content"],
                                             by_id[asset_id]["content_type"]),
            )
            # Recheck after building the clipboard. Even legacy callers now have a body hash.
            if not repository.delivery_snapshot(task_id).matches_body(prepared["snapshot"].guard):
                raise VersionConflictError("正文、主题或图片已在其他位置更新，请查看新版后再复制。")
        except ClipboardPreparationError as exc:
            return _error(409, exc.code, str(exc))
        except (ValueError, OSError):
            return _error(409, "clipboard_body_unavailable", "无法准备当前图文，尚未复制。请检查正文图片后重试。")
        return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})

    @app.get("/api/v1/publication-revisions/{revision_id}/clipboard")
    def publication_clipboard_payload(revision_id: str, request: Request) -> Any:
        revision = repository.get_publication_revision(revision_id)
        assets = repository.list_publication_assets(revision_id)
        base_url = str(request.base_url).rstrip("/")
        try:
            payload = build_clipboard_payload(
                revision,
                assets,
                lambda asset_id: f"{base_url}/api/v1/publication-assets/{asset_id}/content",
                read_asset=repository.get_publication_asset,
            )
        except ClipboardPreparationError as exc:
            return _error(409, exc.code, str(exc))
        return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})

    @app.post("/api/v1/publication-revisions/{revision_id}/clipboard/wechat")
    def prepare_wechat_clipboard(revision_id: str, request: Request, x_local_intent: str | None = Header(default=None, alias="X-Local-Intent")) -> Any:
        if not _local_settings_request(request, x_local_intent):
            return _error(403, "local_intent_required", "请从本机工作台明确点击上传图片并复制")
        revision = repository.get_publication_revision(revision_id)
        assets = repository.list_publication_assets(revision_id)
        result = app.state.wechat_publisher.prepare_clipboard_images(revision, assets, repository.get_publication_asset)
        if result.get("error"):
            error = result["error"]
            return _error(409, error["code"], error["message"], retryable=error.get("retryable", False), details=error.get("details"))
        base_url = str(request.base_url).rstrip("/")
        payload = build_clipboard_payload(revision, assets, lambda asset_id: f"{base_url}/api/v1/publication-assets/{asset_id}/content", hosted_asset_urls=result["asset_urls"])
        return {**payload, "draft_created": False}

    @app.get("/api/v1/publication-revisions/{revision_id}/bundle")
    def download_publication_bundle(revision_id: str) -> Response:
        revision = repository.get_publication_revision(revision_id)
        assets = repository.list_publication_assets(revision_id)
        try:
            files = build_delivery_files(revision, assets, repository.get_publication_asset)
        except (BundleAssetError, NotFoundError):
            return _error(409, "frozen_image_invalid", "图片缺失或与定稿不符，未生成交付包。请检查图片后重新保存最终版本。")
        archive = build_delivery_zip(files)
        return Response(
            content=archive,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="wechat-visual-director-{revision_id}.zip"',
                "Cache-Control": "private, no-store",
            },
        )

    @app.get("/api/v1/publication-assets/{asset_id}/content")
    def publication_asset_content(asset_id: str) -> FileResponse:
        path, content_type = repository.get_publication_asset(asset_id)
        return FileResponse(path, media_type=content_type, filename=path.name)

    @app.post("/api/v1/publication-revisions/{revision_id}/continue-editing")
    def continue_editing_publication(
        revision_id: str,
        payload: ContinueEditingRequest,
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> dict[str, Any]:
        if operator_id not in {"operator", "product_owner"}:
            return _error(422, "invalid_operator", "请选择有效的操作身份")
        task = repository.continue_editing_publication(
            revision_id=revision_id,
            expected_task_version=payload.expected_task_version,
            operator_id=operator_id,
        )
        return {"task": _public_task(task)}

    @app.post("/api/v1/publication-revisions/{revision_id}/draft-operations")
    def create_mock_draft_operation(
        revision_id: str,
        payload: CreateMockDraftRequest,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> Any:
        if operator_id not in {"operator", "product_owner"}:
            return _error(422, "invalid_operator", "请选择有效的操作身份")
        if payload.simulation_mode != "success" and os.environ.get("VISUAL_DIRECTOR_ENABLE_MOCK_FAILURES") != "1":
            return _error(422, "mock_failure_injection_disabled", "当前环境未开启 Mock 故障注入")
        request_hash = hash_json(
            {"revision_id": revision_id, **payload.model_dump(mode="json"), "operator_id": operator_id}
        )
        operation, task = repository.create_mock_draft_operation(
            revision_id=revision_id,
            draft_slot=payload.draft_slot,
            expected_task_version=payload.expected_task_version,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            simulation_mode=payload.simulation_mode,
            confirmed_by=operator_id,
        )
        return {"operation": operation, "task": _public_task(task)}

    @app.post("/api/v1/publication-revisions/{revision_id}/wechat-draft")
    def create_wechat_draft_operation(
        revision_id: str,
        payload: CreateWechatDraftRequest,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> Any:
        if operator_id not in {"operator", "product_owner"}:
            return _error(422, "invalid_operator", "请选择有效的操作身份")
        publisher_status = app.state.wechat_publisher.status()
        if not publisher_status["ready"]:
            return _error(
                409,
                "wechat_publisher_not_ready",
                "请先在本地设置中配置微信公众号 AppID 和 AppSecret，并检测连接。",
                retryable=True,
                details={"publisher": publisher_status},
            )
        request_hash = hash_json(
            {"revision_id": revision_id, **payload.model_dump(mode="json"), "operator_id": operator_id}
        )
        task_id = repository.get_publication_revision(revision_id)["task_id"]
        operation, task, replayed = run_wechat_draft(
            repository, app.state.wechat_publisher, task_id=task_id, scope="create_wechat_draft",
            idempotency_key=idempotency_key, request_hash=request_hash,
            begin=lambda: repository.begin_wechat_draft_operation(
                revision_id=revision_id,
                draft_slot=payload.draft_slot,
                expected_task_version=payload.expected_task_version,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                confirmed_by=operator_id,
            ),
        )
        return {"operation": operation, "task": _public_task(task), "idempotency_replayed": replayed}

    @app.get("/api/v1/draft-operations/{operation_id}")
    def get_draft_operation(operation_id: str) -> dict[str, Any]:
        return {"operation": repository.get_draft_operation(operation_id)}

    @app.get("/api/v1/article-tasks/{task_id}/draft-operations")
    def get_task_draft_operations(task_id: str) -> dict[str, Any]:
        repository.get_task(task_id)
        return {"items": repository.list_draft_operations(task_id)}

    @app.post("/api/v1/draft-operations/{operation_id}/wechat-retry")
    def retry_wechat_draft_operation(
        operation_id: str,
        payload: RetryMockDraftRequest,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> Any:
        if operator_id not in {"operator", "product_owner"}:
            return _error(422, "invalid_operator", "请选择有效的操作身份")
        publisher_status = app.state.wechat_publisher.status()
        if not publisher_status["ready"]:
            return _error(
                409,
                "wechat_publisher_not_ready",
                "请先完成微信公众号 AppID、AppSecret 与 IP 白名单配置。",
                retryable=True,
                details={"publisher": publisher_status},
            )
        request_hash = hash_json(
            {"operation_id": operation_id, **payload.model_dump(mode="json"), "operator_id": operator_id}
        )
        task_id = repository.get_draft_operation(operation_id)["task_id"]
        operation, task, replayed = run_wechat_draft(
            repository, app.state.wechat_publisher, task_id=task_id, scope="retry_wechat_draft",
            idempotency_key=idempotency_key, request_hash=request_hash,
            begin=lambda: repository.retry_wechat_draft_operation(
                operation_id=operation_id,
                expected_task_version=payload.expected_task_version,
                expected_operation_version=payload.expected_operation_version,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                operator_id=operator_id,
            ),
        )
        return {"operation": operation, "task": _public_task(task), "idempotency_replayed": replayed}

    @app.post("/api/v1/draft-operations/{operation_id}/retry")
    def retry_mock_draft_operation(
        operation_id: str,
        payload: RetryMockDraftRequest,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> dict[str, Any]:
        request_hash = hash_json(
            {"operation_id": operation_id, **payload.model_dump(mode="json"), "operator_id": operator_id}
        )
        operation, task = repository.retry_mock_draft_operation(
            operation_id=operation_id,
            expected_task_version=payload.expected_task_version,
            expected_operation_version=payload.expected_operation_version,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            operator_id=operator_id,
        )
        return {"operation": operation, "task": _public_task(task)}

    @app.post("/api/v1/draft-operations/{operation_id}/resolve-unknown")
    def resolve_unknown_draft_operation(
        operation_id: str,
        payload: ResolveUnknownDraftRequest,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> Any:
        if operator_id not in {"operator", "product_owner"}:
            return _error(422, "invalid_operator", "请选择有效的核对身份")
        request_hash = hash_json(
            {"operation_id": operation_id, **payload.model_dump(mode="json"), "operator_id": operator_id}
        )
        operation, task = repository.resolve_unknown_draft_operation(
            operation_id=operation_id,
            expected_task_version=payload.expected_task_version,
            expected_operation_version=payload.expected_operation_version,
            outcome=payload.outcome,
            evidence=payload.evidence,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            operator_id=operator_id,
        )
        return {"operation": operation, "task": _public_task(task)}

    @app.post("/api/v1/article-tasks/{task_id}/preflight/findings/{finding_code}/acknowledge")
    def acknowledge_preflight_finding(
        task_id: str,
        finding_code: str,
        payload: AcknowledgePreflightFindingRequest,
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> Any:
        repository.resume_import(task_id)
        repository.assert_task_editable(task_id)
        ensure_preflight_report(task_id)
        if operator_id not in {"operator", "product_owner"}:
            return _error(422, "invalid_operator", "请选择有效的确认身份")
        try:
            task = repository.acknowledge_preflight_finding(
                task_id=task_id,
                finding_code=finding_code,
                block_id=payload.block_id,
                expected_version=payload.expected_task_version,
                resolved_by=operator_id,
            )
        except ValueError as exc:
            return _error(422, "finding_not_acknowledgeable", str(exc))
        return task_detail(task_id)

    @app.post("/api/v1/article-tasks/{task_id}/preflight/findings/{finding_code}/replace-asset")
    async def replace_preflight_asset(
        request: Request,
        task_id: str,
        finding_code: str,
        expected_task_version: int = Form(...),
        image_file: UploadFile = File(...),
        block_id: str | None = Form(None),
        source_binding: str | None = Form(None),
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> Any:
        repository.resume_import(task_id)
        repository.assert_task_editable(task_id)
        if not source_binding and "source_binding" in await request.form():
            return _error(422, "invalid_source_binding", "请从 task context 读取原稿标识。")
        ensure_preflight_report(task_id)
        if operator_id not in {"operator", "product_owner"}:
            return _error(422, "invalid_operator", "请选择有效的确认身份")

        def verify_source(latest: dict[str, Any]) -> None:
            parsed = parsed_task_article(latest)
            if _host_source_binding(latest, parsed) != source_binding:
                raise VersionConflictError("原稿已变化，请重新读取任务并核对原图位置。")
            inventory = _source_image_inventory(parsed, latest["input_summary"]["preflight_report"])
            if not any(s["block_id"] == block_id and s["finding_code"] == finding_code for s in inventory):
                raise ValueError("此位置不是当前任务的原稿图片。")

        content = await image_file.read(10 * 1024 * 1024 + 1)
        if not content:
            return _error(422, "empty_image", "上传图片为空")
        if len(content) > 10 * 1024 * 1024:
            return _error(413, "image_too_large", "单张图片不能超过 10MB")
        try:
            width, height, content_type, extension = await run_in_threadpool(
                inspect_upload, content, allow_gif=finding_code in {"source_image_requires_import", "placeholder_image"},
            )
        except ImageImportError as exc:
            return _error(exc.status, exc.code, str(exc))
        if width < 480 or height < 240:
            return _error(
                422,
                "image_too_small",
                "图片尺寸过小，宽度至少 480px、高度至少 240px",
                details={"width": width, "height": height},
            )
        try:
            task = repository.replace_preflight_asset(
                task_id=task_id,
                finding_code=finding_code,
                block_id=block_id,
                expected_version=expected_task_version,
                content=content,
                content_type=content_type,
                extension=extension,
                width=width,
                height=height,
                replaced_by=operator_id,
                check_source=verify_source if source_binding is not None else None,
            )
        except ValueError as exc:
            return _error(422, "finding_not_replaceable", str(exc))
        if source_binding is not None:
            # A batch must advance from our own committed version, not a later
            # task_detail() read that could silently absorb another editor's update.
            finding = next(f for f in task["input_summary"]["preflight_report"]["findings"]
                           if f["code"] == finding_code and f.get("block_id") == block_id)
            evidence = finding["resolution_evidence"]
            return {"task_id": task_id, "version": task["version"], "block_id": block_id,
                    "asset_id": evidence["asset_id"], "sha256": evidence["output_sha256"]}
        return task_detail(task_id)

    @app.post("/api/v1/article-tasks/{task_id}/generate-plans", status_code=202)
    def start_plan_generation(task_id: str, payload: GeneratePlansRequest) -> dict[str, Any]:
        current = repository.resume_import(task_id)
        if current["review_path"]:
            return _error(409, "plan_already_exists", "已有可编辑方案，请继续当前成稿",
                          details={"task_id": task_id, "review_path": current["review_path"]})
        if current["version"] != payload.expected_task_version:
            raise VersionConflictError("任务已被更新，请读取最新上下文后重试")
        # Validation of a first brief must not advance task status or write to
        # a legacy task. Compute a missing preflight report in memory only.
        preflight_report = current["input_summary"].get("preflight_report") or preflight_for_task(current)
        pending = [f for f in preflight_report.get("findings", []) if blocks_planning(f)]
        if preflight_report.get("status") == "BLOCK" or pending:
            return _error(409, "preflight_confirmation_required", "存在必须在生成方案前解决的 Markdown 结构问题",
                          details={"findings": pending})
        parsed = parsed_task_article(current)
        recent = repository.list_recent_component_summaries(current["account_id"], current["history_window"])
        request = TextPlannerRequest(
            parsed=parsed, article_type=current["article_type"], history_window=current["history_window"],
            recent_summaries=recent, brand_config=public_brand_profile(app.state.brand_profile),
        )
        try:
            brief = payload.editorial_brief.copy()
            binding = _host_source_binding(current, parsed)
            if brief.pop("source_binding", None) != binding:
                raise BriefDecisionError(
                    "source_binding", "原稿标识缺失或与本任务不符。请重新读取本任务的 task context，"
                    "按当前原稿重新规划并带回 context.source_binding，不要只替换旧规划的标识。",
                )
            # Validate the plan against the unmodified source; edits cannot make
            # an invalid cover excerpt or component binding appear legitimate.
            suggestions = brief.pop("light_edits", None)
            result = adopt_host_agent_editorial_brief(brief, request, host_model=payload.host_model)
            initial_blocks, records = {}, []
            allow_edits = current["input_summary"].get("allow_light_edits") is True
            if allow_edits and suggestions:
                choices = result.brief
                protected = {r.block_id for r in choices.basic_roles}
                protected.update(b for s in choices.sections if s.component_intent != "plain" for b in s.source_block_ids)
                protected.update(b for image in choices.image_intents for b in image.source_block_ids)
                if choices.cover_concept:
                    protected.update(ref.block_id for ref in choices.cover_concept.source_refs)
                initial_blocks, records = prepare_light_edits(parsed, suggestions, protected=protected)
                parsed = apply_content_edits(parsed, {"blocks": initial_blocks})
            plan = compile_editorial_brief_recommended(parsed, result.brief, request.history_window, recent)
        except BriefDecisionError as exc:
            return _brief_error(task_id, current["version"],
                                [{"path": "editorial_brief." + exc.path, "message": exc.message}])
        except (ValueError, TypeError, KeyError) as exc:
            issues = [
                {"path": ".".join(["editorial_brief", *map(str, item["loc"])]), "message": item["msg"]}
                for item in exc.errors(include_input=False, include_url=False)
            ] if isinstance(exc, ValidationError) else [{"path": "editorial_brief", "message": str(exc)}]
            return _brief_error(task_id, current["version"], issues)
        metadata = {
            "mode": "host_agent", "provider": result.provider, "model": result.model,
            "prompt_version": HOST_AGENT_PROMPT_VERSION, "planner_call_count": 0,
            "latency_ms": result.latency_ms, "fallback_used": False, "fallback_reason": None,
            "repair_count": 0, "estimated_cost_yuan": 0, "input_tokens": 0, "output_tokens": 0,
            "provider_error_code": None, "normalization_count": result.normalization_count,
            "normalization_adjustments": result.normalization_adjustments,
        }
        plan["planner_metadata"] = metadata
        document = render_preview(parsed, plan, brand_profile=app.state.brand_profile)

        def verify_source(latest: dict) -> None:
            if _host_source_binding(latest, parsed_task_article(latest)) != binding:
                raise VersionConflictError("原稿已变化，请重新读取本任务的 task context 并按新原稿规划。")

        try:
            saved = repository.save_first_plan(
                task_id, payload.expected_task_version, plan, document, check_source=verify_source,
                initial_blocks=initial_blocks, light_edits=records,
            )
        except PlanAlreadyExistsError as exc:
            return _error(409, "plan_already_exists", str(exc),
                          details={"task_id": task_id, "review_path": f"/tasks/{task_id}"})
        return {
            "task_id": task_id, "status": saved["status"], "planner": "host_agent", "planner_call_count": 0,
            "planner_metadata": metadata, "version": saved["version"], "review_path": saved["review_path"],
            "accepted_decisions": {
                **({"light_edit_count": len(records)} if allow_edits else {}),
                **({"cover_concept": plan["cover_concept"]} if plan.get("cover_concept") else {}),
                "basic_roles": plan["basic_roles"],
                "components": [{"type": slot["component_type"], "bindings": slot["content_bindings"]}
                               for slot in plan["slots"]],
                "images": [{"anchor_block_id": slot["anchor_block_id"], "purpose": slot["purpose"],
                            "fact_bindings": slot["fact_bindings"], "visual_role": slot["visual_intent"]["visual_role"],
                            "layout_family": slot["visual_intent"]["layout_family"],
                            "display_labels": slot["visual_intent"]["visual_grammar"]["display_labels"]}
                           for slot in plan["image_slots"]],
            },
        }

    @app.get("/api/v1/article-tasks/{task_id}/editorial-brief/context")
    def get_editorial_brief_context(task_id: str) -> dict[str, Any]:
        task = repository.resume_import(task_id)
        parsed = parsed_task_article(task)
        source_images = _source_image_inventory(
            parsed, task["input_summary"].get("preflight_report") or preflight_for_task(task),
        )
        if source_images:
            available = repository.intact_source_assets(task_id)
            for slot in source_images:
                asset = available.get(slot["block_id"], {})
                slot.update(asset_id=asset.get("id"), sha256=asset.get("output_sha256"))
        recent_summaries = repository.list_recent_component_summaries(
            task["account_id"],
            task["history_window"],
        )
        request = TextPlannerRequest(
            parsed=parsed,
            article_type=task["article_type"],
            history_window=task["history_window"],
            recent_summaries=recent_summaries,
            brand_config=public_brand_profile(app.state.brand_profile),
            article_type_source=task["input_summary"].get("article_type_source", "unspecified"),
        )
        return {
            "task_id": task_id,
            "expected_task_version": task["version"],
            "context": {
                **build_host_agent_planner_context(
                    request, source_binding=_host_source_binding(task, parsed),
                    allow_light_edits=not task["review_path"] and task["input_summary"].get("allow_light_edits") is True,
                ),
                "source_images": source_images,
            },
        }


    def plan_for_workbench(plan: dict[str, Any], *, can_undo_theme: bool | None = None) -> dict[str, Any]:
        slots = []
        for slot in plan.get("slots", []):
            definition = COMPONENT_CATALOG[slot["component_type"]]
            slots.append(
                {
                    **slot,
                    "component_label": definition["label"],
                    "variant_options": component_options(slot["component_type"]),
                }
            )
        public_plan = {
            key: value
            for key, value in plan.items()
            if key not in {"configuration", "slots", "theme_undo_stack"}
        } | {
            "slots": slots,
            "can_undo_theme": (can_undo_theme if can_undo_theme is not None else
                               bool(repository.theme_undo_stacks(plan["task_id"], [plan])[plan["id"]])),
            "render_refresh_available": plan.get("renderer_version") != RENDERER_VERSION,
            "preview_url": f'/api/v1/render-artifacts/{plan["preview_artifact_id"]}/content',
        }
        metadata = copy.deepcopy(public_plan.get("visual_system_metadata") or {})
        catalog = registered_visual_system_catalog()
        current_theme = plan.get("visual_system") or plan.get("style_mode")
        options = [item for item in metadata.get("available_visual_systems") or []
                   if item.get("value") in catalog or item.get("value") == current_theme]
        seen = {item.get("value") for item in options}
        for theme_id in registered_visual_system_order():
            if theme_id in seen:
                continue
            options.append(
                {
                    "value": theme_id,
                    "label": catalog[theme_id]["label"],
                    "description": catalog[theme_id]["description"],
                    "recent_use_count": 0,
                }
            )
        # Derive current labels/groups even for plans persisted before promotion.
        for option in options:
            entry = catalog.get(option.get("value"), {})
            option.update(theme_group_metadata(option.get("value") or ""))
            if entry:
                option["label"] = entry["label"]
                option["description"] = entry["description"]
            coverage = entry.get("layout_coverage")
            if coverage:
                option["layout_coverage"] = coverage
            else:
                option.pop("layout_coverage", None)
        metadata["available_visual_systems"] = options
        public_plan["visual_system_metadata"] = metadata
        return public_plan

    @app.get("/api/v1/article-tasks/{task_id}/plans")
    def list_plans(task_id: str) -> dict[str, Any]:
        task = repository.get_task(task_id)
        plans = repository.list_plans(task_id)
        theme_stacks = repository.theme_undo_stacks(task_id, plans)
        summaries = [plan_for_workbench(plan, can_undo_theme=bool(theme_stacks[plan["id"]])) for plan in plans]
        structure_fingerprints = {
            plan.get("structure_fingerprint")
            for plan in plans
            if plan.get("structure_fingerprint")
        }
        shared_structure = len(structure_fingerprints) == 1
        return {
            "task_id": task_id,
            "selected_plan_id": task["selected_plan_id"],
            "plans": summaries,
            "comparison": {
                "structural_difference_count": structural_difference_count(plans),
                "shared_structure": shared_structure,
                "mode": "single_recommendation",
                "summary": "已推荐一套完整主题；可在不改变正文、图片和组件锚点的前提下即时换主题并回退。",
            },
        }

    @app.get("/api/v1/article-tasks/{task_id}/plans/{plan_id}")
    def get_plan(task_id: str, plan_id: str) -> dict[str, Any]:
        plan = repository.get_plan(task_id, plan_id)
        return {
            "plan": {**{k: v for k, v in plan.items() if k != "theme_undo_stack"},
                     "can_undo_theme": bool(repository.theme_undo_stacks(task_id, [plan])[plan_id])},
            "preview_url": f'/api/v1/render-artifacts/{plan["preview_artifact_id"]}/content',
        }

    @app.patch("/api/v1/article-tasks/{task_id}/plans/{plan_id}/slots/{slot_id}")
    def update_plan_slot(task_id: str, plan_id: str, slot_id: str, payload: UpdateSlotRequest) -> Any:
        repository.assert_task_editable(task_id)
        current = repository.get_plan(task_id, plan_id)
        if current["revision"] != payload.expected_plan_revision:
            raise VersionConflictError("方案已被更新，请刷新后重试")
        slot = next((item for item in current.get("slots", []) if item["slot_id"] == slot_id), None)
        if slot is None:
            raise NotFoundError("组件插槽不存在")
        if payload.variant not in allowed_variants(slot["component_type"]):
            return _error(422, "unknown_component_variant", "该变体未获准用于当前组件")
        if payload.variant == slot["variant"]:
            return _error(409, "variant_unchanged", "当前插槽已经使用该变体")

        revised = copy.deepcopy(current)
        revised["revision"] = current["revision"] + 1
        revised["undo_stack"] = [*current.get("undo_stack", []), current["revision"]]
        revised_slot = next(item for item in revised["slots"] if item["slot_id"] == slot_id)
        previous_variant = revised_slot["variant"]
        revised_slot["variant"] = payload.variant
        task = repository.get_task(task_id)
        parsed = parsed_task_article(task)
        revised = validate_plan_for_article(revised, parsed)
        document = render_preview(parsed, revised, brand_profile=app.state.brand_profile)
        saved = repository.save_plan_revision(
            task_id=task_id,
            plan_id=plan_id,
            plan=revised,
            html_document=document,
            change_reason=payload.reason,
            event_type="component_variant_switched",
            event_payload={
                "slot_id": slot_id,
                "component_type": slot["component_type"],
                "from_variant": previous_variant,
                "to_variant": payload.variant,
            },
        )
        return {
            "task_id": task_id,
            "plan_id": plan_id,
            "slot_id": slot_id,
            "revision": saved["revision"],
            "preview_url": f'/api/v1/render-artifacts/{saved["preview_artifact_id"]}/content',
            "preview_content_hash": saved["preview_content_hash"],
            "planner_called": False,
            "plan": plan_for_workbench(saved),
        }

    @app.patch("/api/v1/article-tasks/{task_id}/plans/{plan_id}/theme")
    def update_plan_theme(task_id: str, plan_id: str, payload: UpdateThemeRequest) -> Any:
        repository.assert_task_editable(task_id)
        current = repository.get_plan(task_id, plan_id)
        if current["revision"] != payload.expected_plan_revision:
            raise VersionConflictError("方案已被更新，请刷新后重试")
        same_theme = payload.visual_system == (current.get("visual_system") or current.get("style_mode"))
        if payload.refresh_current and not same_theme:
            return _error(422, "refresh_theme_mismatch", "更新渲染必须保留当前主题")
        if same_theme and not payload.refresh_current:
            return _error(409, "theme_unchanged", "当前文章已经使用该主题")

        previous_visual_system = current.get("visual_system") or current.get("style_mode")
        task = repository.get_task(task_id)
        recent_summaries = repository.list_recent_component_summaries(
            task["account_id"],
            task["history_window"],
        )
        # A renderer upgrade must not replace the saved theme configuration,
        # component choices, or image art direction with today's catalog defaults.
        try:
            revised = copy.deepcopy(current) if payload.refresh_current else apply_visual_system(
                current,
                payload.visual_system,
                previous_visual_system=current.get("visual_system_metadata", {}).get("previous_visual_system"),
                recommended_visual_system=current.get("visual_system_metadata", {}).get("recommended_visual_system"),
                history_window=task["history_window"],
                recent_summaries=recent_summaries,
            )
        except EditorialBriefCompileError:
            return _error(422, "theme_unavailable", "该主题已不可用，请刷新后选择其他主题。当前排版未变。")
        revised["revision"] = current["revision"] + 1
        revised["renderer_version"] = RENDERER_VERSION
        revised["undo_stack"] = [*current.get("undo_stack", []), current["revision"]]
        theme_stack = repository.theme_undo_stacks(task_id, [current])[plan_id]
        revised["theme_undo_stack"] = theme_stack if same_theme else [*theme_stack, current["revision"]]
        parsed = parsed_task_article(task)
        revised = validate_plan_for_article(revised, parsed)
        document = render_preview(parsed, revised, brand_profile=app.state.brand_profile)
        saved = repository.save_plan_revision(
            task_id=task_id,
            plan_id=plan_id,
            plan=revised,
            html_document=document,
            change_reason="operator_render_refresh" if payload.refresh_current else payload.reason,
            event_type="visual_theme_render_refreshed" if payload.refresh_current else "visual_theme_switched",
            expected_preview_artifact_id=current["preview_artifact_id"],
            event_payload={
                "from_visual_system": previous_visual_system,
                "to_visual_system": payload.visual_system,
                "previous_renderer_version": current.get("renderer_version"),
                "renderer_version": RENDERER_VERSION,
                "planner_called": False,
                "images_regenerated": False,
            },
        )
        return {
            "task_id": task_id,
            "plan_id": plan_id,
            "revision": saved["revision"],
            "preview_url": f'/api/v1/render-artifacts/{saved["preview_artifact_id"]}/content',
            "preview_content_hash": saved["preview_content_hash"],
            "planner_called": False,
            "images_regenerated": False,
            "plan": plan_for_workbench(saved),
        }

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/theme/undo")
    def undo_theme_change(task_id: str, plan_id: str, payload: UndoPlanRequest) -> Any:
        repository.assert_task_editable(task_id)
        current = repository.get_plan(task_id, plan_id)
        if current["revision"] != payload.expected_plan_revision:
            raise VersionConflictError("方案已被更新，请刷新后重试")
        stack = repository.theme_undo_stacks(task_id, [current])[plan_id]
        if not stack:
            return _error(409, "nothing_to_undo_theme", "没有可撤销的主题切换")

        before_revision = stack[-1]
        before = repository.get_plan_revision(task_id, plan_id, before_revision)
        applied = repository.get_plan_revision(task_id, plan_id, before_revision + 1)
        restored = undo_theme_appearance(
            current, before, applied, repository.variant_edits_after_switch(task_id, current, before_revision),
        )
        restored["theme_undo_stack"] = stack[:-1]
        restored["revision"] = current["revision"] + 1
        restored["renderer_version"] = RENDERER_VERSION
        restored["undo_stack"] = [*current.get("undo_stack", []), current["revision"]]
        parsed = parsed_task_article(repository.get_task(task_id))
        restored = validate_plan_for_article(restored, parsed)
        saved = repository.save_plan_revision(
            task_id=task_id, plan_id=plan_id, plan=restored,
            html_document=render_preview(parsed, restored, brand_profile=app.state.brand_profile),
            change_reason="undo_theme_switch", event_type="visual_theme_switch_undone",
            event_payload={"undone_switch_revision": before_revision + 1,
                           "from_visual_system": current.get("visual_system") or current.get("style_mode"),
                           "to_visual_system": restored.get("visual_system") or restored.get("style_mode")},
            expected_preview_artifact_id=current["preview_artifact_id"],
        )
        return {
            "task_id": task_id, "plan_id": plan_id, "revision": saved["revision"],
            "preview_url": f'/api/v1/render-artifacts/{saved["preview_artifact_id"]}/content',
            "preview_content_hash": saved["preview_content_hash"],
            "planner_called": False, "images_regenerated": False, "plan": plan_for_workbench(saved),
        }

    @app.patch("/api/v1/article-tasks/{task_id}/plans/{plan_id}/cover-concept")
    def revise_cover_concept(task_id: str, plan_id: str, payload: ReviseCoverConceptRequest) -> Any:
        # Host-only workflow: change the idea, not the article, artwork or selected cover.
        repository.assert_task_editable(task_id)
        task = repository.get_task(task_id)
        try:
            validate_cover_concept(payload.cover_concept, parsed_task_article(task))
        except BriefDecisionError as exc:
            return _error(422, "cover_concept_invalid", exc.message, details={"path": exc.path})
        saved = repository.save_cover_concept(
            task_id, plan_id, expected_plan_revision=payload.expected_plan_revision,
            expected_content_revision=int(task["content_edits"].get("revision") or 0),
            concept=payload.cover_concept.model_dump(mode="json"),
        )
        return {"task_id": task_id, "plan_id": plan_id, "plan_revision": saved["revision"],
                "changed": saved["revision"] != payload.expected_plan_revision}

    @app.get("/api/v1/article-tasks/{task_id}/plans/{plan_id}/revisions")
    def list_plan_revisions(task_id: str, plan_id: str) -> dict[str, Any]:
        return {"items": repository.list_plan_revisions(task_id, plan_id)}

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/undo")
    def undo_plan_change(task_id: str, plan_id: str, payload: UndoPlanRequest) -> Any:
        repository.assert_task_editable(task_id)
        current = repository.get_plan(task_id, plan_id)
        if current["revision"] != payload.expected_plan_revision:
            raise VersionConflictError("方案已被更新，请刷新后重试")
        undo_stack = current.get("undo_stack", [])
        if not undo_stack:
            return _error(409, "nothing_to_undo", "没有可撤回的主题或方案修改")
        target_revision = undo_stack[-1]
        target = repository.get_plan_revision(task_id, plan_id, target_revision)
        restored = copy.deepcopy(target)
        restored["revision"] = current["revision"] + 1
        restored["undo_stack"] = undo_stack[:-1]
        task = repository.get_task(task_id)
        parsed = parsed_task_article(task)
        try:
            restored = validate_plan_for_article(rebind_edited_plan(restored, parsed, current_plan=current), parsed)
        except ValueError as exc:
            return _error(422, "revision_incompatible_with_content", f"当前正文与待撤回的排版不兼容：{exc}")
        document = render_preview(parsed, restored, brand_profile=app.state.brand_profile)
        saved = repository.save_plan_revision(
            task_id=task_id,
            plan_id=plan_id,
            plan=restored,
            html_document=document,
            change_reason=f"undo_revision_{target_revision}",
            event_type="plan_change_undone",
            event_payload={"undone_to_revision": target_revision},
        )
        return {
            "task_id": task_id,
            "plan_id": plan_id,
            "undone_to_revision": target_revision,
            "revision": saved["revision"],
            "can_undo": bool(saved.get("undo_stack")),
            "preview_url": f'/api/v1/render-artifacts/{saved["preview_artifact_id"]}/content',
            "preview_content_hash": saved["preview_content_hash"],
            "plan": plan_for_workbench(saved),
        }

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/revisions/{revision}/restore")
    def restore_plan_revision(
        task_id: str,
        plan_id: str,
        revision: int,
        payload: RestoreRevisionRequest,
    ) -> dict[str, Any]:
        repository.assert_task_editable(task_id)
        current = repository.get_plan(task_id, plan_id)
        if current["revision"] != payload.expected_plan_revision:
            raise VersionConflictError("方案已被更新，请刷新后重试")
        target = repository.get_plan_revision(task_id, plan_id, revision)
        restored = copy.deepcopy(target)
        restored["revision"] = current["revision"] + 1
        restored["undo_stack"] = [*current.get("undo_stack", []), current["revision"]]
        # Explicitly restoring a complete snapshot is not a theme-picker switch.
        # Do not offer already-consumed switches on that old branch as theme undo.
        restored["theme_undo_stack"] = []
        task = repository.get_task(task_id)
        parsed = parsed_task_article(task)
        try:
            restored = validate_plan_for_article(rebind_edited_plan(restored, parsed, current_plan=current), parsed)
        except ValueError as exc:
            return _error(422, "revision_incompatible_with_content", f"当前正文与历史排版不兼容：{exc}")
        document = render_preview(parsed, restored, brand_profile=app.state.brand_profile)
        saved = repository.save_plan_revision(
            task_id=task_id,
            plan_id=plan_id,
            plan=restored,
            html_document=document,
            change_reason=f"restore_revision_{revision}",
            event_type="plan_revision_restored",
            event_payload={"restored_from_revision": revision},
        )
        return {
            "task_id": task_id,
            "plan_id": plan_id,
            "restored_from_revision": revision,
            "revision": saved["revision"],
            "preview_url": f'/api/v1/render-artifacts/{saved["preview_artifact_id"]}/content',
            "preview_content_hash": saved["preview_content_hash"],
        }

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/select")
    def select_plan(task_id: str, plan_id: str, payload: SelectPlanRequest) -> dict[str, Any]:
        repository.assert_task_editable(task_id)
        if payload.plan_id != plan_id:
            return _error(422, "plan_id_mismatch", "路径与请求体的 plan_id 不一致")
        task = repository.select_plan(task_id, plan_id, payload.expected_task_version)
        return {
            "task_id": task_id,
            "selected_plan_id": plan_id,
            "status": "plan_selected",
            "selection_change_count": task["selection_change_count"],
            "version": task["version"],
            "updated_at": task["updated_at"],
        }

    def image_inputs(task_id: str, plan_id: str, *, body: bool = True) -> tuple[dict, dict, dict]:
        # An autosave can rebind a slot without changing the plan revision. Read
        # the source and its plan together, then release the lock before generation.
        snapshot = repository.delivery_snapshot(task_id)
        plan = snapshot.plan
        if not plan or plan["id"] != plan_id:
            raise VersionConflictError("只有当前选中的方案可以生成或修改图片")
        states = {s["image_slot_id"]: s for s in snapshot.states}
        slots = plan.get("image_slots", [])
        if body and any(s["image_slot_id"] not in states for s in slots):
            repository.ensure_image_slot_states(task_id, plan_id, slots)
            states = {s["image_slot_id"]: s for s in repository.list_image_slot_states(task_id, plan_id)}
        return snapshot.task, plan, states

    def image_slot_for_plan(task_id: str, plan_id: str, image_slot_id: str) -> tuple[dict, dict, dict, dict]:
        task, plan, states = image_inputs(task_id, plan_id)
        image_slot = next(
            (item for item in plan.get("image_slots", []) if item["image_slot_id"] == image_slot_id),
            None,
        )
        if image_slot is None:
            raise NotFoundError("图片槽不存在")
        return task, plan, states, image_slot

    def host_image_generation_context(
        task: dict,
        plan: dict,
        states: dict,
        *,
        asset_type: str = "body_image",
    ) -> dict[str, Any]:
        """Compile theme-bound image requests for a capable host Agent.

        The host is deliberately outside the synchronous Provider interface: it
        generates an image with its own tool, then imports the file through the
        controlled candidate pipeline below. Request ids preserve the visual
        direction used at generation time. A later theme switch does not invalidate
        the result by itself: import keeps the original art-direction snapshot and
        lets the normal compatibility review compare it with the current theme.
        """
        task_id, plan_id = task["id"], plan["id"]
        if asset_type not in {"body_image", "cover", "all"}:
            raise ValueError("未知的宿主生图资产类型")
        visual_system = plan.get("visual_system") or plan.get("style_mode")
        recent_summaries = repository.list_recent_component_summaries(
            task["account_id"],
            task["history_window"],
        )
        parsed = parsed_task_article(task)
        requests: list[dict[str, Any]] = []
        blocked_targets: list[dict[str, Any]] = []
        if asset_type in {"body_image", "all"}:
            image_slots = list(plan.get("image_slots", []))
            if not image_slots:
                blocked_targets.append(
                    {
                        "asset_type": "body_image",
                        "reason": "no_image_slots",
                        "message": "当前方案没有正文图片槽，宿主不得自行补造配图任务。",
                    }
                )
            for image_slot in image_slots:
                state = states[image_slot["image_slot_id"]]
                source_fingerprint = image_source_fingerprint(parsed, image_slot)
                if scene_source_changed(image_slot, source_fingerprint):
                    blocked_targets.append({
                        "asset_type": "body_image", "image_slot_id": image_slot["image_slot_id"],
                        "reason": "image_slot_content_changed", "message": SCENE_SOURCE_CHANGED,
                    })
                    continue
                model_candidate_count = sum(
                    1
                    for candidate in state.get("candidates", [])
                    if candidate.get("provider") != "manual_upload"
                )
                generation_slot = apply_theme_to_image_slot(
                    image_slot,
                    visual_system,
                    article_type=str(plan.get("article_type") or "viewpoint_trend"),
                    recent_summaries=recent_summaries,
                    art_direction=plan.get("image_art_direction"),
                )
                locked_copy: list[str] = []
                infographic_title: str | None = None
                infographic_items: list[str] | None = None
                if image_slot["purpose"] == "structured_infographic":
                    try:
                        infographic_title, infographic_items = resolve_overlay_copy(
                            parsed, image_slot["fact_bindings"],
                            intent_version=(image_slot.get("visual_intent") or {}).get("intent_version"),
                        )
                    except InfographicOverlayError as exc:
                        blocked_targets.append({"asset_type": "body_image", "image_slot_id": image_slot["image_slot_id"],
                                                "reason": "infographic_source_changed", "message": str(exc)})
                        continue
                    display_title, display_items = resolve_display_copy(
                        generation_slot["visual_intent"],
                        infographic_title,
                        infographic_items,
                    )
                    locked_copy = [display_title, *display_items]
                    if not readable_node_copy(display_items):
                        blocked_targets.append({"asset_type": "body_image", "image_slot_id": image_slot["image_slot_id"],
                                                "reason": "infographic_copy_too_long",
                                                "message": "当前节点没有适合上图的短句，可重新规划此图、上传或跳过。"})
                        continue
                candidate_index = model_candidate_count + 1
                try:
                    prompt = build_provider_prompt(
                        generation_slot,
                        str(plan.get("article_type") or "viewpoint_trend"),
                        infographic_title=infographic_title,
                        infographic_items=infographic_items,
                        prompt_profile="generic",
                        candidate_index=candidate_index,
                    )
                except ImageProviderError as exc:
                    # Never send unsafe/oversize copy or suppress the requests
                    # for otherwise valid slots in the same article.
                    blocked_targets.append({"asset_type": "body_image", "image_slot_id": image_slot["image_slot_id"],
                                            "reason": exc.code, "message": exc.public_message})
                    continue
                prompt_sha256 = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
                request_seed = "|".join(
                    [
                        task_id,
                        plan_id,
                        image_slot["image_slot_id"],
                        str(plan.get("revision") or 1),
                        str(state["image_revision"]),
                        prompt_sha256,
                        # Preserve pre-upgrade requests for unchanged legacy slots.
                        *([source_fingerprint] if image_slot.get("source_fingerprint") else []),
                    ]
                )
                request_id = hashlib.sha256(request_seed.encode("utf-8")).hexdigest()[:24]
                requests.append(
                    {
                        "asset_type": "body_image",
                        "request_id": request_id,
                        "image_slot_id": image_slot["image_slot_id"],
                        "purpose": image_slot["purpose"],
                        "aspect_ratio": image_slot["aspect_ratio"],
                        "anchor_block_id": image_slot["anchor_block_id"],
                        "source_fingerprint": source_fingerprint,
                        "reason": image_slot["reason"],
                        "prompt": prompt,
                        "prompt_sha256": prompt_sha256,
                        "locked_copy": locked_copy,
                        "bound_source_sha256": hash_json([infographic_title, *infographic_items]) if infographic_items is not None else None,
                        "expected_plan_revision": int(plan.get("revision") or 1),
                        "expected_image_revision": int(state["image_revision"]),
                        "current_decision": slot_decision(state) or "pending",
                        "existing_candidate_count": len(state.get("candidates", [])),
                        "suggested_output_filename": f'host-{image_slot["image_slot_id"]}-{request_id}.png',
                    }
                )

        if asset_type in {"cover", "all"}:
            brief = build_cover_brief(task, plan, reuse_sources=[], parsed=parsed)
            issue = cover_source_issue(task, plan)
            if issue:
                blocked_targets.append({"asset_type": "cover", "reason": "cover_source_changed", "message": issue})
            else:
                try:
                    requests.append(build_host_cover_request(
                        task_id, plan_id, int(plan.get("revision") or 1), brief,
                        len(repository.list_cover_candidates(task_id, plan_id)),
                    ))
                except ImageProviderError as exc:
                    blocked_targets.append({"asset_type": "cover", "reason": exc.code, "message": exc.public_message})
        return {
            "schema_version": "host_image_generation_context.v0.2",
            "task_id": task_id,
            "plan_id": plan_id,
            "plan_revision": int(plan.get("revision") or 1),
            "visual_system": visual_system,
            "prompt_version": IMAGE_PROMPT_VERSION,
            "requested_asset_type": asset_type,
            "requests": requests,
            "blocked_targets": blocked_targets,
            "output_rules": [
                "只在当前宿主明确具备图片生成工具时执行；不得静默调用收费 API。",
                "逐条原样使用 prompt，不补写文章事实、Logo、二维码或水印。",
                "每张图片生成后使用 request_id 导入；不得替用户自动采用候选。",
                "只有 requests 中的绑定请求可以生图。请求为空时不调用生图工具，不自行编写 prompt 或改走普通上传。",
                "宿主不具备生图能力时明确返回 host_image_generation_unavailable。",
            ],
        }

    def cover_source_issue(task: dict, plan: dict) -> str | None:
        concept = plan.get("cover_concept")
        if concept is not None:
            try:
                validate_cover_concept(CoverConcept.model_validate(concept), parsed_task_article(task))
            except (BriefDecisionError, ValidationError):
                return "封面构思引用的原文已变化。可请 Agent 更新构思，或上传、复用现有图片。"
        return None

    def fallback_revisions(task: dict, plan: dict) -> tuple[int, ...]:
        # Unrelated body edits are harmless; edit-then-restore on an input is not.
        stamps = task["content_edits"].get("target_revisions") or {}
        refs = plan["cover_concept"]["source_refs"]
        return (int(plan.get("cover_concept_revision") or 1), stamps.get("title", 0),
                *(stamps.get(ref["block_id"], 0) for ref in refs))

    def check_cover_snapshot(task_id: str, plan_id: str, original: dict, count: int, *,
                             fallback_stamp: tuple[int, ...] | None = None) -> dict:
        """Read-only: also runs inside the atomic candidate insert, after slow generation/OCR."""
        task = repository.get_task(task_id)
        current_plan = repository.get_plan(task_id, plan_id)
        issue = cover_source_issue(task, current_plan)
        if fallback_stamp is not None:
            if (not issue or fallback_revisions(task, current_plan) != fallback_stamp
                    or title_theme_cover_brief(task, current_plan) != original):
                raise VersionConflictError("生成期间标题、原文、封面构思或主题已变化，请刷新后重试。")
        elif issue or not same_cover_semantics(
            original, build_cover_brief(task, current_plan, reuse_sources=[], parsed=parsed_task_article(task)),
        ):
            raise VersionConflictError(issue or "封面构思已变化，请按当前构思重新生成。")
        if len(repository.list_cover_candidates(task_id, plan_id)) != count:
            raise VersionConflictError("封面候选已变化，请刷新后再试。")
        return current_plan

    def cover_workspace(task_id: str, plan_id: str) -> dict[str, Any]:
        task = ensure_preflight_report(task_id)
        if task["selected_plan_id"] != plan_id:
            raise VersionConflictError("只有当前选中的方案可以规划封面")
        plan = repository.get_plan(task_id, plan_id)
        candidates = repository.list_cover_candidates(task_id, plan_id)
        replacements = repository.list_preflight_asset_replacements(task_id)
        selected_cover = next((item for item in replacements if item["asset_role"] == "cover"), None)
        selected_sha = selected_cover["output_sha256"] if selected_cover else None
        repository.ensure_image_slot_states(task_id, plan_id, plan.get("image_slots", []))
        reuse_sources = [
            {
                "source_type": kind,
                "source_id": asset["id"],
                "label": "原稿受控图片" if kind == "controlled_source_image" else f"已采纳正文配图 · {position}",
                "content_url": asset["content_url"],
                **({"is_gif": True} if asset.get("content_type") == "image/gif" else {}),
            }
            for kind, position, asset in body_images(replacements, repository.list_image_slot_states(task_id, plan_id))
            if asset is not None
        ]
        brief = build_cover_brief(task, plan, reuse_sources=reuse_sources, parsed=parsed_task_article(task))
        source_status = None
        if plan.get("cover_concept") is not None:
            source_status = "source_changed" if cover_source_issue(task, plan) else "current"
        current_receipt = concept_receipt(brief)

        def review_candidate(candidate: dict) -> dict:
            checks = candidate.get("machine_checks") or {}
            selected = selected_sha is not None and selected_sha in (
                candidate["output_sha256"], checks.get("cover_display_output_sha256"),
            )
            result = {**candidate, "selected": selected}
            if candidate["source_type"] not in {"ai_generated", "host_generated"}:
                return result
            receipt = concept_receipt(checks)
            if checks.get("cover_generation_basis") != TITLE_THEME_FALLBACK and (receipt or current_receipt):
                result["cover_concept_status"] = (
                    "previous" if receipt != current_receipt else source_status or "current"
                )
            generated_theme = checks.get("generated_visual_system")
            if generated_theme and brief["visual_system"] and generated_theme != brief["visual_system"]:
                result["cover_theme_mismatch"] = True
            return result

        return {
            "task_id": task_id,
            "plan_id": plan_id,
            "provider_mode": app.state.image_provider.provider,
            "real_generation_available": real_image_generation_available(),
            "cover_brief": brief,
            **({"cover_source_status": source_status} if source_status is not None else {}),
            "selected_cover": selected_cover,
            "candidates": [review_candidate(candidate) for candidate in candidates],
            "reuse_sources": reuse_sources,
        }

    @app.get("/api/v1/article-tasks/{task_id}/plans/{plan_id}/cover-candidates")
    def list_cover_candidates(task_id: str, plan_id: str) -> dict[str, Any]:
        return cover_workspace(task_id, plan_id)

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/cover-candidates/generate")
    def generate_cover_candidate(task_id: str, plan_id: str, payload: GenerateCoverRequest) -> Any:
        repository.assert_task_editable(task_id)
        task = ensure_preflight_report(task_id)
        if task["selected_plan_id"] != plan_id:
            raise VersionConflictError("只有当前选中的方案可以规划封面")
        unavailable = image_generation_unavailable()
        if unavailable is not None:
            return unavailable
        if task["version"] != payload.expected_task_version:
            raise VersionConflictError("任务已被更新，请刷新后重试")
        candidate_index = len(repository.list_cover_candidates(task_id, plan_id)) + 1
        plan = repository.get_plan(task_id, plan_id)
        fallback_stamp = None
        if cover_source_issue(task, plan):
            brief = title_theme_cover_brief(task, plan)
            fallback_stamp = fallback_revisions(task, plan)
            receipt = {"cover_generation_basis": TITLE_THEME_FALLBACK, "generated_title_sha256": sha256_text(task["title"])}
        else:
            brief = build_cover_brief(task, plan, reuse_sources=[], parsed=parsed_task_article(task))
            receipt = concept_receipt(brief)

        def recheck_generation() -> None:
            check_cover_snapshot(task_id, plan_id, brief, candidate_index - 1, fallback_stamp=fallback_stamp)

        recheck_generation()
        try:
            prompt = build_cover_prompt(
                brief, prompt_profile=image_prompt_profile(app.state.image_provider), candidate_index=candidate_index,
            )
            generated = generate_cover_image(app.state.image_provider, prompt=prompt, candidate_index=candidate_index)
            fitted = _fit_cover(generated.content)
        except ImageProviderError as error:
            return _error(
                error.http_status,
                error.code,
                error.public_message,
                retryable=error.retryable,
                details=error.details,
            )
        text_absence = verify_no_text(fitted)
        candidate = repository.add_cover_candidate(
            task_id=task_id,
            plan_id=plan_id,
            source_type="ai_generated",
            source_resource_id=None,
            provider=generated.provider,
            model=generated.model,
            provider_prompt=generated.prompt,
            content=fitted,
            content_type="image/png",
            extension=".png",
            width=WECHAT_COVER_MASTER_SIZE[0],
            height=WECHAT_COVER_MASTER_SIZE[1],
            latency_ms=generated.latency_ms,
            before_insert=recheck_generation,
            machine_checks={
                **generated.machine_checks,
                **receipt,
                "generated_visual_system": brief["visual_system"],
                "cover_fit": COVER_FIT_LABEL,
                "ratio_valid": True,
                "text_risk": (
                    "none"
                    if text_absence.status == "passed"
                    else "detected"
                    if text_absence.status == "failed"
                    else "human_review"
                ),
                "text_absence": text_absence.as_dict(),
            },
        )
        return {"candidate": candidate, "workspace": cover_workspace(task_id, plan_id)}

    def body_image_path(kind: str, asset_id: str) -> Path:
        load = repository.get_preflight_asset if kind == "controlled_source_image" else repository.get_image_candidate_asset
        return load(asset_id)[0]

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/cover-candidates/reuse")
    def reuse_cover_candidate(task_id: str, plan_id: str, payload: ReuseCoverRequest) -> dict[str, Any]:
        repository.assert_task_editable(task_id)
        changed = "正文图片已变化，请刷新后重新选择。"

        def source_key(*, committing: bool) -> tuple[str, str]:
            snapshot = repository.delivery_snapshot(task_id)
            if snapshot.task["selected_plan_id"] != plan_id:
                raise VersionConflictError("只有当前选中的方案可以修改封面")
            if not committing and snapshot.task["version"] != payload.expected_task_version:
                raise VersionConflictError("任务已被更新，请刷新后重试")
            for kind, position, asset in body_images(snapshot.replacements, snapshot.states):
                if kind == payload.source_type and asset is not None and asset["id"] == payload.source_id:
                    return position, asset["output_sha256"]
            if committing:
                raise VersionConflictError(changed)
            raise NotFoundError("可复用正文图片不存在")

        original = source_key(committing=False)
        try:
            content = body_image_path(payload.source_type, payload.source_id).read_bytes()
        except (NotFoundError, OSError) as exc:
            raise VersionConflictError(changed) from exc
        if hashlib.sha256(content).hexdigest() != original[1]:
            raise VersionConflictError(changed)
        fitted = _fit_cover(content)

        def recheck_source() -> None:
            # Only the chosen occurrence matters. A new candidate in another
            # slot must not invalidate the author's selection.
            if source_key(committing=True) != original:
                raise VersionConflictError(changed)
            try:
                path = body_image_path(payload.source_type, payload.source_id)
                if not asset_hash_matches(path, original[1]):
                    raise VersionConflictError(changed)
            except (NotFoundError, OSError) as exc:
                raise VersionConflictError(changed) from exc

        candidate = repository.add_cover_candidate(
            task_id=task_id,
            plan_id=plan_id,
            source_type=payload.source_type,
            source_resource_id=payload.source_id,
            before_insert=recheck_source,
            provider="reuse",
            model="deterministic_cover_fit_v2",
            provider_prompt=f"reuse accepted article image; deterministic {MASTER_SIZE_LABEL} contain fit",
            content=fitted,
            content_type="image/png",
            extension=".png",
            width=WECHAT_COVER_MASTER_SIZE[0],
            height=WECHAT_COVER_MASTER_SIZE[1],
            latency_ms=0,
            machine_checks={
                "file_valid": True,
                "ratio_valid": True,
                "cover_fit": COVER_FIT_LABEL,
            },
        )
        return {"candidate": candidate, "workspace": cover_workspace(task_id, plan_id)}

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/cover-candidates/{candidate_id}/select")
    def select_cover_candidate(
        task_id: str,
        plan_id: str,
        candidate_id: str,
        payload: SelectCoverRequest,
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> dict[str, Any]:
        repository.assert_task_editable(task_id)
        cover_workspace(task_id, plan_id)
        candidate = repository.get_cover_candidate(candidate_id)
        if candidate["task_id"] != task_id or candidate["plan_id"] != plan_id:
            raise NotFoundError("封面候选不属于当前方案")
        task = repository.get_task(task_id)
        report = task["input_summary"].get("preflight_report") or {}
        cover_finding = next(
            (
                item
                for item in report.get("findings", [])
                if item.get("code") in {"missing_cover", "placeholder_cover", "cover_requires_import"}
            ),
            None,
        )
        if cover_finding is None:
            raise NotFoundError("当前任务没有可替换的封面预检项")
        path, _ = repository.get_cover_candidate_asset(candidate_id)
        transform = _cover_display_transform(candidate)
        content = _crop_cover(path.read_bytes(), **transform)
        updated = repository.replace_preflight_asset(
            task_id=task_id,
            finding_code=cover_finding["code"],
            block_id=cover_finding.get("block_id"),
            expected_version=payload.expected_task_version,
            content=content,
            content_type="image/png",
            extension=".png",
            width=WECHAT_HEADLINE_COVER_SIZE[0],
            height=WECHAT_HEADLINE_COVER_SIZE[1],
            replaced_by=operator_id,
        )
        repository.update_cover_candidate_display_area(
            candidate_id=candidate_id,
            machine_check_updates=_cover_display_checks(
                candidate,
                transform=transform,
                content=content,
                increment_revision=False,
            ),
        )
        return {"task": _public_task(updated), "workspace": cover_workspace(task_id, plan_id)}

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/cover-candidates/fallback")
    def use_theme_fallback_cover(
        task_id: str,
        plan_id: str,
        payload: GenerateCoverRequest,
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> dict[str, Any]:
        """Skip model/upload while still satisfying WeChat's required cover asset."""
        repository.assert_task_editable(task_id)
        workspace = cover_workspace(task_id, plan_id)
        task = repository.get_task(task_id)
        if task["version"] != payload.expected_task_version:
            raise VersionConflictError("任务已被更新，请刷新后重试")
        report = task["input_summary"].get("preflight_report") or {}
        cover_finding = next(
            (
                item
                for item in report.get("findings", [])
                if item.get("code") in {"missing_cover", "placeholder_cover", "cover_requires_import"}
            ),
            None,
        )
        if cover_finding is None:
            raise NotFoundError("当前任务没有可替换的封面预检项")
        content = build_theme_fallback_cover(
            workspace["cover_brief"], configuration=repository.get_plan(task_id, plan_id).get("configuration"),
        )
        candidate = repository.add_cover_candidate(
            task_id=task_id,
            plan_id=plan_id,
            source_type="theme_fallback",
            source_resource_id=None,
            provider="deterministic_fallback",
            model="theme-cover-v1",
            provider_prompt="local image-only theme fallback cover; no model request",
            content=content,
            content_type="image/png",
            extension=".png",
            width=WECHAT_COVER_MASTER_SIZE[0],
            height=WECHAT_COVER_MASTER_SIZE[1],
            latency_ms=0,
            machine_checks={
                "file_valid": True,
                "ratio_valid": True,
                "qr_risk": "none",
                "text_risk": "none",
                "logo_risk": "none",
                "person_risk": "none",
                "generation_mode": "deterministic_theme_fallback",
            },
        )
        transform = _cover_display_transform(candidate)
        display_content = _crop_cover(content, **transform)
        updated = repository.replace_preflight_asset(
            task_id=task_id,
            finding_code=cover_finding["code"],
            block_id=cover_finding.get("block_id"),
            expected_version=payload.expected_task_version,
            content=display_content,
            content_type="image/png",
            extension=".png",
            width=WECHAT_HEADLINE_COVER_SIZE[0],
            height=WECHAT_HEADLINE_COVER_SIZE[1],
            replaced_by=operator_id,
        )
        candidate = repository.update_cover_candidate_display_area(
            candidate_id=candidate["id"],
            machine_check_updates=_cover_display_checks(
                candidate,
                transform=transform,
                content=display_content,
                increment_revision=False,
            ),
        )
        return {
            "candidate": candidate,
            "task": _public_task(updated),
            "workspace": cover_workspace(task_id, plan_id),
        }

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/cover-candidates/{candidate_id}/crop")
    def crop_cover_candidate(
        task_id: str,
        plan_id: str,
        candidate_id: str,
        payload: CropCoverRequest,
        operator_id: str = Header("operator", alias="X-Operator-Id"),
    ) -> dict[str, Any]:
        repository.assert_task_editable(task_id)
        workspace = cover_workspace(task_id, plan_id)
        task = repository.get_task(task_id)
        if task["version"] != payload.expected_task_version:
            raise VersionConflictError("任务已被更新，请刷新后重试")
        source_candidate = repository.get_cover_candidate(candidate_id)
        if source_candidate["task_id"] != task_id or source_candidate["plan_id"] != plan_id:
            raise NotFoundError("封面候选不属于当前方案")
        report = task["input_summary"].get("preflight_report") or {}
        cover_finding = next(
            (
                item
                for item in report.get("findings", [])
                if item.get("code") in {"missing_cover", "placeholder_cover", "cover_requires_import"}
            ),
            None,
        )
        if cover_finding is None:
            raise NotFoundError("当前任务没有可替换的封面预检项")
        source_path, _ = repository.get_cover_candidate_asset(candidate_id)
        content = _crop_cover(
            source_path.read_bytes(),
            scale=payload.scale,
            offset_x=payload.offset_x,
            offset_y=payload.offset_y,
        )
        transform = {
            "scale": payload.scale,
            "offset_x": payload.offset_x,
            "offset_y": payload.offset_y,
        }
        updated = repository.replace_preflight_asset(
            task_id=task_id,
            finding_code=cover_finding["code"],
            block_id=cover_finding.get("block_id"),
            expected_version=payload.expected_task_version,
            content=content,
            content_type="image/png",
            extension=".png",
            width=WECHAT_HEADLINE_COVER_SIZE[0],
            height=WECHAT_HEADLINE_COVER_SIZE[1],
            replaced_by=operator_id,
        )
        text_absence = _cover_candidate_text_absence(source_candidate)
        candidate = repository.update_cover_candidate_display_area(
            candidate_id=candidate_id,
            machine_check_updates={
                "file_valid": True,
                "ratio_valid": True,
                "text_risk": "none" if text_absence.get("status") == "passed" else "human_review",
                "text_absence": text_absence,
                **_cover_display_checks(
                    source_candidate,
                    transform=transform,
                    content=content,
                    increment_revision=True,
                ),
            },
        )
        return {
            "candidate": candidate,
            "task": _public_task(updated),
            "workspace": cover_workspace(task_id, plan_id),
        }

    @app.get("/api/v1/cover-candidates/{candidate_id}/content")
    def cover_candidate_content(candidate_id: str) -> FileResponse:
        path, content_type = repository.get_cover_candidate_asset(candidate_id)
        return FileResponse(path, media_type=content_type, filename=path.name)

    @app.get("/api/v1/article-tasks/{task_id}/plans/{plan_id}/image-slots")
    def list_image_slots(task_id: str, plan_id: str) -> dict[str, Any]:
        task, plan, states = image_inputs(task_id, plan_id)
        visual_system = plan.get("visual_system") or plan.get("style_mode")
        parsed = parsed_task_article(task)
        items = []
        for slot in plan.get("image_slots", []):
            state = states[slot["image_slot_id"]]
            fingerprint = image_source_fingerprint(parsed, slot)
            for candidate in state.get("candidates", []):
                checks = candidate.get("machine_checks") or {}
                candidate["theme_compatibility"] = evaluate_theme_compatibility(
                    checks.get("art_direction_snapshot"), visual_system,
                )
                if infographic_candidate_stale(parsed, slot, candidate):
                    candidate["source_status"] = "source_changed"
                elif checks.get("source_fingerprint"):
                    candidate["source_status"] = (
                        "current" if checks["source_fingerprint"] == fingerprint else "source_changed"
                    )
            item = {**slot, "state": state}
            if slot.get("source_fingerprint"):
                changed = scene_source_changed(slot, fingerprint) or slot["fact_bindings"].get("source_cardinality_changed")
                item["source_status"] = "source_changed" if changed else "current"
                if changed and slot["purpose"] == "atmosphere":
                    item["current_source_fingerprint"] = fingerprint
            items.append(item)
        return {
            "task_id": task_id,
            "plan_id": plan_id,
            "provider_mode": app.state.image_provider.provider,
            "real_generation_available": real_image_generation_available(),
            "visual_system": visual_system,
            "content_revision": int((task.get("content_edits") or {}).get("revision") or 0),
            "items": items,
        }

    @app.get("/api/v1/article-tasks/{task_id}/plans/{plan_id}/host-image-context")
    def get_host_image_generation_context(
        task_id: str,
        plan_id: str,
        asset_type: str = Query(default="body_image", pattern="^(body_image|cover|all)$"),
    ) -> dict[str, Any]:
        repository.assert_task_editable(task_id)
        inputs = image_inputs(task_id, plan_id, body=asset_type != "cover")
        return host_image_generation_context(*inputs, asset_type=asset_type)

    @app.post(
        "/api/v1/article-tasks/{task_id}/plans/{plan_id}/cover-candidates/host-import"
    )
    async def import_host_cover_candidate(
        task_id: str,
        plan_id: str,
        request_id: str = Form(..., min_length=8, max_length=80),
        expected_plan_revision: int = Form(..., ge=1),
        expected_cover_candidate_count: int = Form(..., ge=0),
        host_name: str = Form(default="host_agent", max_length=80),
        host_model: str = Form(default="host_managed", max_length=160),
        image_file: UploadFile = File(...),
    ) -> Any:
        repository.assert_task_editable(task_id)
        task = repository.get_task(task_id)
        if task["selected_plan_id"] != plan_id:
            raise VersionConflictError("只有当前选中的方案可以导入宿主封面")
        current_plan = repository.get_plan(task_id, plan_id)
        current_plan_revision = int(current_plan.get("revision") or 1)
        try:
            generation_plan = (
                current_plan if expected_plan_revision == current_plan_revision
                else repository.get_plan_revision(task_id, plan_id, expected_plan_revision)
            )
        except NotFoundError:
            return _error(
                409,
                "host_cover_request_stale",
                "找不到这张封面对应的历史生成请求，请重新读取当前封面请求。",
                retryable=True,
                details={
                    "expected_plan_revision": expected_plan_revision,
                    "current_plan_revision": current_plan_revision,
                },
            )

        parsed = parsed_task_article(task)
        generation_brief = build_cover_brief(task, generation_plan, reuse_sources=[], parsed=parsed)
        current_brief = build_cover_brief(task, current_plan, reuse_sources=[], parsed=parsed)
        if not same_cover_semantics(generation_brief, current_brief) or cover_source_issue(task, current_plan):
            return _error(
                409,
                "host_cover_semantic_context_changed",
                "封面对应的文章语义已经变化，请按当前内容重新生成。",
                retryable=True,
                details={
                    "expected_plan_revision": expected_plan_revision,
                    "current_plan_revision": current_plan_revision,
                },
            )

        current_cover_candidate_count = len(repository.list_cover_candidates(task_id, plan_id))
        if current_cover_candidate_count != expected_cover_candidate_count:
            return _error(
                409,
                "host_cover_revision_changed",
                "封面候选已经发生变化，请重新读取当前封面请求。",
                retryable=True,
                details={
                    "expected_cover_candidate_count": expected_cover_candidate_count,
                    "current_cover_candidate_count": current_cover_candidate_count,
                },
            )
        host_request = match_host_cover_request(
            task_id, plan_id, expected_plan_revision, generation_brief, expected_cover_candidate_count, request_id,
        )
        if host_request is None:
            return _error(
                409,
                "host_cover_request_stale",
                "这条宿主封面请求已经过期或已完成，请重新读取当前封面请求。",
                retryable=True,
            )

        content = await image_file.read()
        if len(content) > 8 * 1024 * 1024:
            return _error(413, "image_too_large", "宿主 Agent 生成的封面不能超过 8MB")
        try:
            with Image.open(BytesIO(content)) as image:
                image.verify()
        except (UnidentifiedImageError, OSError):
            return _error(422, "invalid_image", "宿主 Agent 返回的文件不是有效图片")

        fitted = _fit_cover(content)
        text_absence = verify_no_text(fitted)
        safe_host_name = re.sub(r"[^A-Za-z0-9._-]+", "_", host_name.strip())[:80] or "host_agent"
        safe_host_model = re.sub(r"[\r\n\t]+", " ", host_model.strip())[:160] or "host_managed"
        generated_visual_system = generation_plan.get("visual_system") or generation_plan.get("style_mode")
        receipt = {
            "schema_version": "host_cover_generation_receipt.v0.1",
            "request_id": request_id, "host_name": safe_host_name, "host_model": safe_host_model,
            "prompt_sha256": host_request["prompt_sha256"], "generated_plan_revision": expected_plan_revision,
        }
        def recheck_on_import() -> None:
            nonlocal current_plan
            current_plan = check_cover_snapshot(task_id, plan_id, generation_brief, expected_cover_candidate_count)
            receipt["imported_plan_revision"] = int(current_plan.get("revision") or 1)

        candidate = repository.add_cover_candidate(
            task_id=task_id,
            plan_id=plan_id,
            source_type="host_generated",
            source_resource_id=None,
            provider="host_agent",
            model=safe_host_model,
            provider_prompt=str(host_request["prompt"]),
            content=fitted,
            content_type="image/png",
            extension=".png",
            width=WECHAT_COVER_MASTER_SIZE[0],
            height=WECHAT_COVER_MASTER_SIZE[1],
            latency_ms=0,
            before_insert=recheck_on_import,
            machine_checks={
                "file_valid": True,
                "ratio_valid": True,
                "cover_fit": COVER_FIT_LABEL,
                "text_risk": (
                    "none"
                    if text_absence.status == "passed"
                    else "detected"
                    if text_absence.status == "failed"
                    else "human_review"
                ),
                "text_absence": text_absence.as_dict(),
                "generated_visual_system": generated_visual_system,
                **concept_receipt(generation_brief),
                "host_generation": receipt,
            },
        )
        current_visual_system = current_plan.get("visual_system") or current_plan.get("style_mode")
        return {
            "candidate": candidate,
            "workspace": cover_workspace(task_id, plan_id),
            "host_request": {
                "request_id": request_id,
                "host_name": safe_host_name,
                "host_model": safe_host_model,
            },
            "review_notice": (
                "封面已作为候选插入，但生成时主题与当前主题不同，请人工确认后再采用。"
                if generated_visual_system != current_visual_system
                else "封面已作为候选插入，请人工确认后再采用。"
            ),
        }

    def check_image_snapshot(task: dict, plan_id: str, slot_id: str, fingerprint: str) -> dict:
        # Runs inside the candidate transaction. Do not use image_slot_for_plan:
        # its ensure_image_slot_states() commits. A theme change alone is safe.
        current_plan = repository.get_plan(task["id"], plan_id)
        slot = next((s for s in current_plan["image_slots"] if s["image_slot_id"] == slot_id), None)
        if slot is None or image_source_fingerprint(parsed_task_article(task), slot) != fingerprint:
            raise VersionConflictError("这张配图对应的原文已变化，请核对当前内容后再试。")
        return current_plan

    @app.post(
        "/api/v1/article-tasks/{task_id}/plans/{plan_id}/image-slots/{image_slot_id}/host-import"
    )
    async def import_host_image_candidate(
        task_id: str,
        plan_id: str,
        image_slot_id: str,
        request_id: str = Form(..., min_length=8, max_length=80),
        expected_plan_revision: int = Form(..., ge=1),
        expected_image_revision: int = Form(..., ge=1),
        host_name: str = Form(default="host_agent", max_length=80),
        host_model: str = Form(default="host_managed", max_length=160),
        image_file: UploadFile = File(...),
    ) -> Any:
        repository.assert_task_editable(task_id)
        task, plan, states, image_slot = image_slot_for_plan(task_id, plan_id, image_slot_id)
        current_plan_revision = int(plan.get("revision") or 1)
        try:
            generation_plan = (
                plan if expected_plan_revision == current_plan_revision
                else repository.get_plan_revision(task_id, plan_id, expected_plan_revision)
            )
        except NotFoundError:
            return _error(
                409,
                "host_image_request_stale",
                "找不到这张图片对应的历史生成请求，请重新读取当前任务的配图请求。",
                retryable=True,
                details={
                    "expected_plan_revision": expected_plan_revision,
                    "current_plan_revision": current_plan_revision,
                },
            )
        if expected_plan_revision != current_plan_revision:
            # Keep historical visual direction but verify against the current source.
            generation_plan = rebind_edited_plan(
                generation_plan, parsed_task_article(task), current_plan=plan,
            )
        generation_slot = next(
            (
                item
                for item in generation_plan.get("image_slots", [])
                if item.get("image_slot_id") == image_slot_id
            ),
            None,
        )
        semantic_fields = (
            "image_slot_id",
            "purpose",
            "aspect_ratio",
            "anchor_block_id",
            "source_block_ids",
            "reason",
            "fact_bindings",
            "visual_intent",
        )
        if generation_slot is None or any(
            generation_slot.get(field) != image_slot.get(field)
            for field in semantic_fields
        ):
            return _error(
                409,
                "host_image_semantic_context_changed",
                "图片对应的正文位置或表达任务已经变化，请按当前内容重新生成。",
                retryable=True,
                details={
                    "expected_plan_revision": expected_plan_revision,
                    "current_plan_revision": current_plan_revision,
                },
            )
        current_state = states[image_slot_id]
        if int(current_state["image_revision"]) != expected_image_revision:
            return _error(
                409,
                "host_image_revision_changed",
                "图片槽已经被处理或加入了其他候选，请刷新后再决定是否继续生成。",
                retryable=True,
                details={
                    "expected_image_revision": expected_image_revision,
                    "current_image_revision": int(current_state["image_revision"]),
                },
            )
        context = host_image_generation_context(task, {**generation_plan, "image_slots": [generation_slot]}, states)
        host_request = next(
            (
                item
                for item in context["requests"]
                if item["request_id"] == request_id
                and item["image_slot_id"] == image_slot_id
            ),
            None,
        )
        if host_request is None:
            return _error(
                409,
                "host_image_request_stale",
                "这条宿主配图请求已经过期或已完成，请重新读取当前任务的配图请求。",
                retryable=True,
            )
        if int(host_request["expected_image_revision"]) != expected_image_revision:
            return _error(
                409,
                "host_image_revision_changed",
                "图片槽已经发生变化，请重新读取当前任务的配图请求。",
                retryable=True,
            )

        content = await image_file.read()
        if len(content) > 8 * 1024 * 1024:
            return _error(413, "image_too_large", "宿主 Agent 生成的图片不能超过 8MB")
        try:
            with Image.open(BytesIO(content)) as image:
                image.verify()
            with Image.open(BytesIO(content)) as image:
                width, height = image.size
                image_format = (image.format or "").upper()
        except (UnidentifiedImageError, OSError):
            return _error(422, "invalid_image", "宿主 Agent 返回的文件不是有效图片")
        format_map = {
            "PNG": ("image/png", ".png"),
            "JPEG": ("image/jpeg", ".jpg"),
            "WEBP": ("image/webp", ".webp"),
        }
        if image_format not in format_map:
            return _error(415, "unsupported_image_type", "只支持 PNG、JPEG 和 WEBP")
        content_type, extension = format_map[image_format]
        expected_ratio = 4 / 3 if image_slot["aspect_ratio"] == "4:3" else 16 / 9
        actual_ratio = width / height
        ratio_valid = abs(actual_ratio - expected_ratio) / expected_ratio <= 0.08
        generated_visual_system = generation_plan.get("visual_system") or generation_plan.get("style_mode")
        themed_generation_slot = apply_theme_to_image_slot(
            generation_slot,
            generated_visual_system,
            article_type=str(generation_plan.get("article_type") or "viewpoint_trend"),
            recent_summaries=repository.list_recent_component_summaries(
                task["account_id"],
                task["history_window"],
            ),
            art_direction=generation_plan.get("image_art_direction"),
        )
        art_direction_snapshot = build_art_direction_snapshot(
            visual_system=generated_visual_system,
            visual_intent=themed_generation_slot["visual_intent"],
            plan_revision=expected_plan_revision,
        )
        locked_copy = list(host_request.get("locked_copy") or [])
        text_consistency = (
            verify_locked_copy(content, locked_copy).as_dict()
            if image_slot["purpose"] == "structured_infographic"
            else {
                "status": "not_applicable",
                "human_confirmation_required": False,
            }
        )
        safe_host_name = re.sub(r"[^A-Za-z0-9._-]+", "_", host_name.strip())[:80] or "host_agent"
        safe_host_model = re.sub(r"[\r\n\t]+", " ", host_model.strip())[:160] or "host_managed"
        receipt = {
            "schema_version": "host_image_generation_receipt.v0.1",
            "request_id": request_id,
            "host_name": safe_host_name,
            "host_model": safe_host_model,
            "prompt_sha256": host_request["prompt_sha256"],
            "generated_plan_revision": expected_plan_revision,
        }

        def recheck_on_import(current: dict) -> None:
            nonlocal plan
            plan = check_image_snapshot(current, plan_id, image_slot_id, host_request["source_fingerprint"])
            receipt["imported_plan_revision"] = int(plan.get("revision") or 1)

        updated = repository.add_image_candidate(
            task_id=task_id,
            plan_id=plan_id,
            image_slot_id=image_slot_id,
            expected_image_revision=expected_image_revision,
            provider="host_agent",
            check_source=recheck_on_import,
            model=safe_host_model,
            provider_prompt=str(host_request["prompt"]),
            content=content,
            content_type=content_type,
            extension=extension,
            width=width,
            height=height,
            latency_ms=0,
            machine_checks={
                "file_valid": True,
                "ratio_valid": ratio_valid,
                "qr_risk": "unknown",
                "text_risk": "locked_copy_review" if locked_copy else "none_requested",
                "logo_risk": "unknown",
                "person_risk": "unknown",
                "generation_mode": (
                    "model_end_to_end_infographic"
                    if image_slot["purpose"] == "structured_infographic"
                    else "semantic_illustration"
                ),
                "art_direction_snapshot": art_direction_snapshot,
                "locked_copy": locked_copy,
                "bound_source_sha256": host_request.get("bound_source_sha256"),
                "text_consistency": text_consistency,
                "source_fingerprint": host_request["source_fingerprint"],
                "host_generation": receipt,
            },
            raw_content=content,
        )
        current_visual_system = plan.get("visual_system") or plan.get("style_mode")
        return {
            "image_slot": updated,
            "provider_mode": app.state.image_provider.provider,
            "host_request": {
                "request_id": request_id,
                "host_name": safe_host_name,
                "host_model": safe_host_model,
            },
            "theme_compatibility": evaluate_theme_compatibility(art_direction_snapshot, current_visual_system),
            "review_notice": (
                "图片已作为候选插入，但生成时主题与当前主题不同，请根据兼容度人工确认。"
                if generated_visual_system != current_visual_system
                else "图片已作为候选插入，请人工确认后再采用。"
            ),
        }

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/image-slots/{image_slot_id}/generate")
    def generate_image_candidate(
        task_id: str,
        plan_id: str,
        image_slot_id: str,
        payload: GenerateImageRequest,
    ) -> Any:
        repository.assert_task_editable(task_id)
        task, plan, states, image_slot = image_slot_for_plan(task_id, plan_id, image_slot_id)
        state = states[image_slot_id]
        if state["image_revision"] != payload.expected_image_revision:
            raise VersionConflictError("图片槽已被更新，请刷新后重试")
        parsed = parsed_task_article(task)
        source_fingerprint = image_source_fingerprint(parsed, image_slot)
        # Only a deliberate workbench action can reuse the previous scene, and
        # only for the exact saved text shown when the author chose that action.
        reuse = payload.reuse_scene_for_source
        if reuse is not None and (image_slot["purpose"] != "atmosphere" or reuse != source_fingerprint):
            raise VersionConflictError("这处正文又有修改，请按当前内容选择配图。")
        if scene_source_changed(image_slot, source_fingerprint) and reuse is None:
            return _error(409, "image_slot_content_changed", SCENE_SOURCE_CHANGED)
        unavailable = image_generation_unavailable()
        if unavailable is not None:
            return unavailable
        visual_system = plan.get("visual_system") or plan.get("style_mode")
        recent_summaries = repository.list_recent_component_summaries(
            task["account_id"],
            task["history_window"],
        )
        generation_slot = apply_theme_to_image_slot(
            image_slot,
            visual_system,
            article_type=str(plan.get("article_type") or "viewpoint_trend"),
            recent_summaries=recent_summaries,
            art_direction=plan.get("image_art_direction"),
        )
        art_direction_snapshot = build_art_direction_snapshot(
            visual_system=visual_system,
            visual_intent=generation_slot["visual_intent"],
            plan_revision=int(plan.get("revision") or 1),
        )

        def recheck_generation(current: dict) -> None:
            check_image_snapshot(current, plan_id, image_slot_id, source_fingerprint)

        try:
            locked_copy: list[str] = []
            infographic_title: str | None = None
            infographic_items: list[str] | None = None
            if image_slot["purpose"] == "structured_infographic":
                infographic_title, infographic_items = resolve_overlay_copy(
                    parsed,
                    image_slot["fact_bindings"],
                    intent_version=(image_slot.get("visual_intent") or {}).get("intent_version"),
                )
                display_title, display_items = resolve_display_copy(
                    generation_slot["visual_intent"],
                    infographic_title,
                    infographic_items,
                )
                locked_copy = [display_title, *display_items]
            candidate_index = len(state["candidates"]) + 1
            prompt = build_provider_prompt(
                generation_slot,
                str(plan.get("article_type", "viewpoint_trend")),
                infographic_title=infographic_title,
                infographic_items=infographic_items,
                prompt_profile=image_prompt_profile(app.state.image_provider),
                candidate_index=candidate_index,
            )
            generated = app.state.image_provider.generate(
                prompt=prompt,
                aspect_ratio=image_slot["aspect_ratio"],
                candidate_index=candidate_index,
            )
            raw_content = generated.content
            if image_slot["purpose"] == "structured_infographic":
                text_consistency = verify_locked_copy(generated.content, locked_copy)
                generated = type(generated)(
                    provider=generated.provider,
                    model=generated.model,
                    prompt=generated.prompt,
                    content=generated.content,
                    content_type=generated.content_type,
                    width=generated.width,
                    height=generated.height,
                    latency_ms=generated.latency_ms,
                    machine_checks={
                        **generated.machine_checks,
                        "generation_mode": "model_end_to_end_infographic",
                        "art_direction_snapshot": art_direction_snapshot,
                        "locked_copy": locked_copy,
                        "bound_source_sha256": hash_json([infographic_title, *infographic_items]) if infographic_items is not None else None,
                        "text_consistency": text_consistency.as_dict(),
                    },
                )
            elif image_slot["purpose"] != "structured_infographic":
                generated = type(generated)(
                    provider=generated.provider,
                    model=generated.model,
                    prompt=generated.prompt,
                    content=generated.content,
                    content_type=generated.content_type,
                    width=generated.width,
                    height=generated.height,
                    latency_ms=generated.latency_ms,
                    machine_checks={
                        **generated.machine_checks,
                        "generation_mode": "semantic_illustration",
                        "art_direction_snapshot": art_direction_snapshot,
                        "text_consistency": {
                            "status": "not_applicable",
                            "human_confirmation_required": False,
                        },
                    },
                )
        except InfographicOverlayError as error:
            failed_state = repository.mark_image_slot_failed(
                check_source=recheck_generation,
                task_id=task_id,
                plan_id=plan_id,
                image_slot_id=image_slot_id,
                expected_image_revision=payload.expected_image_revision,
                error={
                    "code": "infographic_copy_resolution_failed",
                    "message": str(error),
                    "retryable": False,
                },
            )
            return _error(
                422,
                "infographic_copy_resolution_failed",
                str(error),
                details={
                    "image_slot_id": image_slot_id,
                    "image_revision": failed_state["image_revision"],
                },
            )
        except ImageProviderError as error:
            failed_state = repository.mark_image_slot_failed(
                check_source=recheck_generation,
                task_id=task_id,
                plan_id=plan_id,
                image_slot_id=image_slot_id,
                expected_image_revision=payload.expected_image_revision,
                error={
                    "code": error.code,
                    "message": error.public_message,
                    "retryable": error.retryable,
                },
            )
            return _error(
                error.http_status,
                error.code,
                error.public_message,
                retryable=error.retryable,
                details={
                    **error.details,
                    "image_slot_id": image_slot_id,
                    "image_revision": failed_state["image_revision"],
                },
            )
        extension_by_type = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/webp": ".webp",
        }
        updated = repository.add_image_candidate(
            task_id=task_id,
            plan_id=plan_id,
            image_slot_id=image_slot_id,
            expected_image_revision=payload.expected_image_revision,
            provider=generated.provider,
            check_source=recheck_generation,
            model=generated.model,
            provider_prompt=generated.prompt,
            content=generated.content,
            content_type=generated.content_type,
            extension=extension_by_type[generated.content_type],
            width=generated.width,
            height=generated.height,
            latency_ms=generated.latency_ms,
            machine_checks={
                **generated.machine_checks,
                "source_fingerprint": source_fingerprint,
                "art_direction_snapshot": generated.machine_checks.get(
                    "art_direction_snapshot",
                    art_direction_snapshot,
                ),
            },
            raw_content=raw_content,
        )
        return {"image_slot": updated, "provider_mode": app.state.image_provider.provider}

    @app.post(
        "/api/v1/article-tasks/{task_id}/plans/{plan_id}/image-slots/{image_slot_id}/candidates/{candidate_id}/accept"
    )
    def accept_image_candidate(
        task_id: str,
        plan_id: str,
        image_slot_id: str,
        candidate_id: str,
        payload: ImageDecisionRequest,
    ) -> dict[str, Any]:
        repository.assert_task_editable(task_id)
        task, _, _, image_slot = image_slot_for_plan(task_id, plan_id, image_slot_id)
        candidate = repository.get_image_candidate(candidate_id)
        if (
            candidate["task_id"] != task_id
            or candidate["plan_id"] != plan_id
            or candidate["image_slot_id"] != image_slot_id
        ):
            return _error(404, "image_candidate_not_found", "图片候选不存在")
        parsed = parsed_task_article(task)
        if image_slot["purpose"] == "structured_infographic":
            if infographic_candidate_stale(parsed, image_slot, candidate):
                return _error(409, "image_slot_content_changed", "当前正文与这张候选图的来源不一致，请换图或跳过。")
            text_check = candidate["machine_checks"].get("text_consistency", {})
            if text_check.get("status") != "passed" and not payload.text_verified:
                return _error(
                    422,
                    "image_text_verification_required",
                    "自动 OCR 未能证明图片文字与原文完全一致，请逐项人工核对后再确认。",
                )
        source_fingerprint = image_source_fingerprint(parsed, image_slot)
        updated = repository.decide_image_slot(
            task_id=task_id,
            plan_id=plan_id,
            image_slot_id=image_slot_id,
            expected_image_revision=payload.expected_image_revision,
            decision="accepted",
            candidate_id=candidate_id,
            check_source=lambda current: check_image_snapshot(current, plan_id, image_slot_id, source_fingerprint),
        )
        return {"image_slot": updated}

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/image-slots/{image_slot_id}/skip")
    def skip_image_slot(
        task_id: str,
        plan_id: str,
        image_slot_id: str,
        payload: ImageDecisionRequest,
    ) -> dict[str, Any]:
        repository.assert_task_editable(task_id)
        image_slot_for_plan(task_id, plan_id, image_slot_id)
        updated = repository.decide_image_slot(
            task_id=task_id,
            plan_id=plan_id,
            image_slot_id=image_slot_id,
            expected_image_revision=payload.expected_image_revision,
            decision="skipped",
        )
        return {"image_slot": updated}

    @app.post("/api/v1/article-tasks/{task_id}/plans/{plan_id}/image-slots/{image_slot_id}/replace")
    async def replace_image_slot(
        task_id: str,
        plan_id: str,
        image_slot_id: str,
        expected_image_revision: int = Form(..., ge=1),
        image_file: UploadFile = File(...),
    ) -> Any:
        repository.assert_task_editable(task_id)
        task, _, _, image_slot = image_slot_for_plan(task_id, plan_id, image_slot_id)
        parsed = parsed_task_article(task)
        source_fingerprint = image_source_fingerprint(parsed, image_slot)
        content = await image_file.read(8 * 1024 * 1024 + 1)
        if len(content) > 8 * 1024 * 1024:
            return _error(413, "image_too_large", "替换图片不能超过 8MB")
        try:
            width, height, content_type, extension = await run_in_threadpool(
                inspect_upload, content, allow_gif=True,
            )
        except ImageImportError as exc:
            return _error(exc.status, exc.code, str(exc))
        expected_ratio = 4 / 3 if image_slot["aspect_ratio"] == "4:3" else 16 / 9
        actual_ratio = width / height
        ratio_valid = abs(actual_ratio - expected_ratio) / expected_ratio <= 0.08
        source_check = {"source_fingerprint": source_fingerprint}
        if image_slot["purpose"] == "structured_infographic" and image_slot["visual_intent"].get("intent_version") == "image_visual_intent.v4":
            title, rows = current_list_copy(parsed, image_slot["fact_bindings"])
            source_check["manual_source_sha256"] = hash_json([title, *rows])
        updated = repository.add_image_candidate(
            task_id=task_id,
            plan_id=plan_id,
            image_slot_id=image_slot_id,
            expected_image_revision=expected_image_revision,
            provider="manual_upload",
            model="operator_asset",
            provider_prompt="manual upload",
            content=content,
            content_type=content_type,
            extension=extension,
            width=width,
            height=height,
            latency_ms=0,
            machine_checks={
                **source_check,
                "file_valid": True,
                "ratio_valid": ratio_valid,
                "qr_risk": "unknown",
                "text_risk": "unknown",
                "logo_risk": "unknown",
                "person_risk": "unknown",
            },
            auto_select=True,
            check_source=lambda current: check_image_snapshot(current, plan_id, image_slot_id, source_fingerprint),
        )
        return {"image_slot": updated}

    @app.get("/api/v1/image-candidates/{candidate_id}/content")
    def image_candidate_content(candidate_id: str) -> FileResponse:
        path, content_type = repository.get_image_candidate_asset(candidate_id)
        return FileResponse(path, media_type=content_type, filename=path.name)

    @app.get("/api/v1/image-candidates/{candidate_id}/raw-content")
    def raw_image_candidate_content(candidate_id: str) -> FileResponse:
        path, content_type = repository.get_raw_image_candidate_asset(candidate_id)
        return FileResponse(path, media_type=content_type, filename=path.name)

    @app.get("/api/v1/render-artifacts/{artifact_id}/content", response_class=HTMLResponse)
    def preview_content(artifact_id: str, expected_body_hash: str | None = None) -> Response:
        def blocked(message: str) -> HTMLResponse:
            return HTMLResponse(
                '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                '<body><main role="alert"><h2>请先检查正文图片</h2>'
                f'<p>{html.escape(message)}</p></main></body></html>',
                status_code=409,
            )

        artifact = repository.get_artifact_record(artifact_id)
        task_id = artifact["task_id"]
        if expected_body_hash is not None:
            snapshot = repository.delivery_snapshot(task_id)
            plan = snapshot.plan
            if (not plan or plan["preview_artifact_id"] != artifact_id
                    or expected_body_hash != snapshot.guard["body_hash"]):
                return HTMLResponse(
                    '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                    '<body data-delivery-conflict><main role="alert">稿件已在其他位置更新，请查看新版。</main></body></html>',
                    status_code=409, headers={"Cache-Control": "no-store"},
                )
            task, states, replacements = snapshot.task, snapshot.states, snapshot.replacements
        else:
            states = repository.list_image_slot_states(task_id, artifact["plan_id"])
            replacements = repository.list_preflight_asset_replacements(task_id)
        document = materialize_document_images(artifact["html"], states, replacements)
        images = list(body_images(replacements, states))
        has_images = (bool(images)
                      or "/api/v1/preflight-assets/" in document or "/api/v1/image-candidates/" in document)
        if expected_body_hash is None:
            plan = repository.get_plan(task_id, artifact["plan_id"]) if has_images else None
            task = repository.get_task(task_id) if plan else None
        if has_images and plan and plan["preview_artifact_id"] == artifact_id:
            if any(image.asset is None for image in images):
                return blocked("已采用的图片不存在，请重新选择或跳过该图片。")
            if not images_match_article(document, parsed_task_article(task), plan,
                                        {key: asset["content_url"] for _, key, asset in images if asset is not None},
                                        legacy=source_version(task) < 3):
                return blocked(image_mismatch)
            for kind, _, asset in images:
                try:
                    path = body_image_path(kind, asset["id"])
                    if not asset_hash_matches(path, asset["output_sha256"]):
                        return blocked("图片文件与确认时的内容不一致，请重新上传或选择图片。")
                except (NotFoundError, OSError):
                    return blocked("无法读取已确认的图片文件，请重新上传或选择图片。")
        return HTMLResponse(
            content=document,
            headers={
                "Content-Security-Policy": "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline';",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/api/v1/preflight-assets/{asset_id}/content")
    def preflight_asset_content(asset_id: str) -> FileResponse:
        path, content_type = repository.get_preflight_asset(asset_id)
        return FileResponse(path, media_type=content_type, filename=path.name)

    @app.get("/api/v1/brand-assets/current/content")
    def current_brand_asset() -> Any:
        asset = app.state.brand_asset_path
        if asset is None or not asset.is_file():
            return _error(404, "brand_asset_not_configured", "The current brand has no fixed footer asset")
        return FileResponse(asset, filename=asset.name)

    @app.get("/api/v1/theme-assets/{asset_name}")
    def current_theme_asset(asset_name: str) -> Any:
        asset = theme_asset_path(root, asset_name)
        if asset is None:
            return _error(404, "theme_asset_not_found", "Theme decoration asset not found")
        return FileResponse(asset, media_type="image/png", filename=asset.name)

    web_dist = Path(
        os.environ.get("VISUAL_DIRECTOR_WEB_DIST", str(root / "apps" / "web" / "dist"))
    ).expanduser().resolve()
    app.state.web_dist = web_dist

    @app.get("/{full_path:path}", include_in_schema=False)
    def workbench_static(full_path: str) -> Any:
        if full_path == "api" or full_path.startswith("api/"):
            return _error(404, "not_found", "API endpoint not found")
        candidate = (web_dist / full_path).resolve()
        if candidate.is_relative_to(web_dist) and candidate.is_file():
            return FileResponse(candidate)
        index_file = web_dist / "index.html"
        if index_file.is_file():
            return FileResponse(index_file, media_type="text/html")
        return _error(
            503,
            "workbench_build_missing",
            "本地工作台静态文件尚未构建",
            details={"expected": str(index_file)},
        )

    return app


app = create_app()

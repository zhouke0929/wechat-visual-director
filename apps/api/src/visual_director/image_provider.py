from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import time
import base64
import binascii
import urllib.error
import urllib.request
from dataclasses import dataclass
from io import BytesIO
from typing import Any, Protocol
from urllib.parse import urlparse

from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError

from .cover_concept import TITLE_THEME_FALLBACK
from .cover_geometry import COVER_FRAMING_EN, COVER_FRAMING_ZH, COVER_MASTER_RATIO, SAFE_HEIGHT_PERCENT, WECHAT_COVER_MASTER_SIZE
from .image_intent import build_visual_grammar, readable_node_copy, resolve_display_copy, unsafe_node_excerpt
from .infographic_limits import supports_node_count
from .preview_profiles import REVIEW_PROFILES
from .visual_dna import image_style_recipe


EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)
PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
LONG_NUMBER_RE = re.compile(r"(?<!\d)\d{6,}(?!\d)")
SENSITIVE_LABEL_RE = re.compile(
    r"(?:身份证|手机号|手机号码|电话号码|联系电话|学号|邮箱|电子邮箱|客户资料|内部经营|未公开数据)",
    re.IGNORECASE,
)
DEFAULT_IMAGES_API_ENDPOINT = "https://api.openai.com/v1/images/generations"
DEFAULT_IMAGES_API_MODEL = "gpt-image-2"
DEFAULT_IMAGES_API_PROTOCOL = "auto"
DEFAULT_GEMINI_IMAGE_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/interactions"
DEFAULT_GEMINI_IMAGE_MODEL = "gemini-3.1-flash-image"
DEFAULT_AGNES_ENDPOINT = "https://apihub.agnes-ai.com/v1/images/generations"
DEFAULT_AGNES_MODEL = "agnes-image-2.1-flash"
IMAGE_PROVIDER_SETTINGS_SCHEMA_VERSION = "image_provider_settings.v0.3"
IMAGE_PROMPT_VERSION = "v10-visual-dna-article-direction"
ALLOWED_RATIOS = {"4:3", "16:9"}
GENERATION_RATIOS = ALLOWED_RATIOS | {COVER_MASTER_RATIO}
# OpenAI and Gemini can return the generated image inline as Base64. A 4K
# image can make the JSON envelope much larger than a normal API response.
MAX_JSON_BYTES = 18 * 1024 * 1024
MAX_IMAGE_BYTES = 12 * 1024 * 1024
IMAGE_URL_READY_ATTEMPTS = 4
IMAGE_URL_READY_DELAY_SECONDS = 1.0


def resolve_images_api_adapter(endpoint: str, model: str = "") -> str:
    """Resolve a hidden adapter without changing the user-supplied endpoint."""
    parsed = urlparse(endpoint.strip())
    host = (parsed.hostname or "").lower()
    path = parsed.path.lower()
    normalized_model = model.strip().lower()
    if host == "ark.cn-beijing.volces.com" or host.endswith(".volces.com"):
        return "ark_plan" if "/api/plan/" in path else "ark"
    if (
        host == "dashscope.aliyuncs.com"
        or host == "dashscope-intl.aliyuncs.com"
        or host.endswith(".maas.aliyuncs.com")
    ):
        return "dashscope"
    if host == "apihub.agnes-ai.com" or "agnes" in host or "agnes" in normalized_model:
        return "extended"
    return "openai"


@dataclass(frozen=True)
class GeneratedImage:
    provider: str
    model: str
    prompt: str
    content: bytes
    content_type: str
    width: int
    height: int
    latency_ms: int
    machine_checks: dict[str, Any]


class ImageProvider(Protocol):
    provider: str
    model: str
    configured: bool

    def generate(self, *, prompt: str, aspect_ratio: str, candidate_index: int) -> GeneratedImage: ...


def generate_cover_image(provider: ImageProvider, *, prompt: str, candidate_index: int) -> GeneratedImage:
    # An injected older provider may only accept its existing body ratios.
    # Our adapters accept the logical master ratio and choose a legal wire size.
    return provider.generate(prompt=prompt, aspect_ratio=getattr(provider, "cover_generation_ratio", "4:3"),
                             candidate_index=candidate_index)


class ImageProviderError(RuntimeError):
    def __init__(
        self,
        code: str,
        public_message: str,
        *,
        retryable: bool,
        http_status: int = 503,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(public_message)
        self.code = code
        self.public_message = public_message
        self.retryable = retryable
        self.http_status = http_status
        self.details = details or {}


def _infographic_copy(intent: dict[str, Any], title: str, items: list[str]) -> tuple[str, list[str]]:
    title, labels = resolve_display_copy(intent, title, items)
    if not readable_node_copy(labels):
        raise ImageProviderError("infographic_copy_too_long", "节点没有适合上图的短句，可重新规划此图、上传或跳过。",
                                 retryable=False, http_status=422)
    if any(unsafe_node_excerpt(item, label) for item, label in zip(items, labels, strict=True)):
        raise ImageProviderError("infographic_copy_incomplete", "图中文字可能漏掉原文条件，可重排配图、上传或跳过。",
                                 retryable=False, http_status=422)
    return title, labels


def _infographic_brief(slot: dict[str, Any], grammar: dict[str, Any]) -> tuple[str, str]:
    intent = slot["visual_intent"]
    if intent.get("intent_version") == "image_visual_intent.v4":
        return slot["aspect_ratio"], sanitize_subject(intent["subject"], limit=160)
    # A host may be returning a pre-upgrade image; its request hashes the
    # original prompt byte for byte. Never reinterpret a saved legacy slot.
    return "4:3", grammar.get("scene_metaphor")


def sanitize_subject(value: str, *, limit: int = 120) -> str:
    sanitized = EMAIL_RE.sub("[redacted]", value)
    sanitized = PHONE_RE.sub("[redacted]", sanitized)
    sanitized = LONG_NUMBER_RE.sub("[redacted]", sanitized)
    sanitized = SENSITIVE_LABEL_RE.sub("[redacted]", sanitized)
    sanitized = re.sub(r"扫码(?:了解|查看)?", "了解", sanitized)
    return sanitized.strip()[:limit]


def validate_provider_prompt(prompt: str) -> None:
    if not prompt.strip() or len(prompt) > 1000:
        raise ImageProviderError(
            "provider_prompt_invalid",
            "图片提示词为空或超过安全长度，已停止外发。",
            retryable=False,
            http_status=422,
        )
    if EMAIL_RE.search(prompt) or PHONE_RE.search(prompt) or LONG_NUMBER_RE.search(prompt) or SENSITIVE_LABEL_RE.search(prompt):
        raise ImageProviderError(
            "provider_prompt_sensitive",
            "图片提示词可能包含敏感信息，已改为人工处理。",
            retryable=False,
            http_status=422,
        )


def _semantic_focus(subject: str, learning_objective: str | None = None) -> str:
    """Use article-bound semantics instead of guessing an industry from keywords.

    ``subject`` and ``learning_objective`` are compiled from the current article's
    image slot.  Older versions routed words such as ``科技`` to a fixed education
    concept, which could silently contaminate unrelated retail or brand articles.
    """
    objective = sanitize_subject(str(learning_objective or ""))
    if objective:
        return objective
    normalized_subject = sanitize_subject(subject)
    return normalized_subject or "帮助读者理解当前章节的核心情境"


def image_prompt_profile(provider: ImageProvider) -> str:
    """Resolve provider-specific prompt syntax without leaking it into planning."""
    model = str(getattr(provider, "model", "")).lower()
    protocol = str(getattr(provider, "protocol", "")).lower()
    if "seedream" in model or protocol in {"ark", "ark_plan"}:
        return "seedream"
    if str(getattr(provider, "provider", "")) == "gemini":
        return "gemini"
    if protocol == "openai":
        return "openai"
    return "generic"


def _structured_style_direction(style_family: str, candidate_index: int, style_variant: str | None = None) -> str:
    recipe = image_style_recipe(style_family, style_variant)
    if recipe is not None:
        return "。".join(part for part in (recipe.artwork_zh, recipe.structured_note_zh.rstrip("。")) if part)
    variant = max(0, candidate_index - 1) % 3
    if style_family == "soft_flat_illustration":
        edges = (
            "开放式手绘边缘",
            "局部越出浅色形状的自由边缘",
            "柔和弧形与少量贴纸式切边",
        )
        return f"清爽编辑绘本插画，柔和扁平色块配铅笔细节，{edges[variant]}，不做规则卡片"
    if style_family == "clean_3d_geometry":
        edges = (
            "低矮连续地台",
            "一条贯穿画面的空间轨道",
            "错落但统一材质的微缩场景",
        )
        return f"轻量三维编辑微缩场景，统一哑光材质与柔和投影，{edges[variant]}，不做界面面板"
    if style_family == "editorial_tech_collage":
        edges = (
            "半透明信息薄片与连续信号曲线形成不对称编辑场",
            "两三层磨砂薄片沿一条流动轨迹向前展开",
            "前景语义物件与背景数据轨迹形成开放式科技杂志跨页",
        )
        return (
            f"科技编辑拼贴与克制2.5D空间，纸张和磨砂半透明材质并存，{edges[variant]}；"
            "每个节点使用不同的语义物件，禁止路牌、站牌、塑料玩具和重复小图标"
        )
    if style_family == "oriental_ink_folio":
        layouts = ("横向展开的册页折线", "由淡墨远景串联的连续卷轴", "以一枚朱砂印记锚定的留白跨页")
        return f"当代东方册页插画，宣纸纤维、淡墨与少量朱砂，{layouts[variant]}；不画古装海报、金色宫廷边框或仿公文底纹"
    if style_family == "archival_halftone_collage":
        layouts = ("剪报沿一条事件线错落衔接", "粗细新闻版线切分连续证据路径", "标题栏与材料碎片形成不对称跨页")
        return f"复古新闻剪报插画，网点油墨、纸张毛边和克制红色套印，{layouts[variant]}；不做整齐PPT栏框"
    if style_family == "graphic_poster_collage":
        layouts = ("一枚超大符号带动节点爆发", "异形贴纸沿对角线跳跃展开", "错位套印色块形成高能量阅读动线")
        return f"当代波普丝网海报插画，粗轮廓、异形贴纸和错位套印，{layouts[variant]}；不做规则卡片墙"
    if style_family == "botanical_field_illustration":
        layouts = ("观察路径像枝叶一样自然生长", "标本与注记沿田野笔记跨页展开", "节点围绕中央自然对象形成有机星座")
        return f"自然观察图鉴插画，水彩、植物线稿与细腻铅笔纹理，{layouts[variant]}；不做机械网格或医疗宣传页"
    if style_family == "executive_signal_editorial":
        layouts = ("指标圆盘与信号轨道构成决策地图", "关键证据沿锐利对角线递进", "一个核心判断向外展开行动路径")
        return f"当代商业画报插画，清晰信号图形、编辑印刷质感与少量高亮色，{layouts[variant]}；不做仪表盘、后台界面或规则报表"
    if style_family == "cinematic_storyboard_collage":
        layouts = ("连续分镜像电影节画册一样推进", "一个宽银幕主场景串联少量镜头切片", "正反打镜头围绕同一叙事焦点展开")
        return f"明亮电影节画册插画，分镜纸页、票根切片和细腻胶片颗粒，{layouts[variant]}；不使用大面积黑底或监控画面"
    edges = (
        "一整张带自然毛边的手工纸作为统一场景",
        "两三层错位撕纸边缘形成连续纵深",
        "纸张角部轻微卷起并带装订线细节",
    )
    return f"现代编辑纸艺绘本，水彩与彩铅细节，{edges[variant]}，所有节点处在同一纸面世界"


def _structured_density_direction(candidate_index: int, style_family: str = "") -> str:
    paths = (
        "用一条大幅S形路径贯穿画面",
        "用左下到右上的对角阅读路径贯穿画面",
        "用中央枢纽与两侧展开的宽路径填满主体区",
    )
    base = (
        f"{paths[max(0, candidate_index - 1) % len(paths)]}；核心内容占画布70%到85%，"
        "主场景横向铺开，顶部标题区不超过画面12%，上下空白带各不超过8%。"
        "节点必须画成可辨认的小场景或物体组合，不能缩成一排小图标；"
        f"短标签按{next(p['content_width'] for p in REVIEW_PROFILES if p['id'] == 'mobile')}px正文净宽的手机预览设计，使用清晰大字，不能缩成注释小字。"
    )
    if style_family == "editorial_tech_collage":
        return (
            f"{base} 画面上半部也必须有信号轨迹、半透明层或主体延伸，不得留下超过画面15%的连续空白；"
            "禁止深色道路横贯整幅画面，禁止把流程做成四块等宽站牌。"
        )
    if style_family in {"archival_halftone_collage", "graphic_poster_collage", "executive_signal_editorial"}:
        return f"{base} 图形、材料和主体必须共同填充主要阅读区，不得用空白分隔出彼此孤立的模板卡片。"
    if style_family == "oriental_ink_folio":
        return (
            f"{base} 东方留白只能保留在画面边缘和节点之间作为呼吸，不能占据中央主体阅读区；"
            "主体、连接路径和标签共同占画布78%到88%，最大连续空白区域不得超过画面18%。"
            "每个节点的语义物件与标签都要明显放大、沿横向册页连续展开，不得散落成远处小人物或微型注记。"
        )
    return base


def _cover_style_direction(style_family: str, candidate_index: int) -> str:
    """Compile article Visual DNA into a cover-specific, single-focus art direction."""
    variant = max(0, candidate_index - 1) % 3
    if style_family == "soft_flat_illustration":
        edges = ("开放手绘边缘", "浅色形状自然越出局部轮廓", "柔和弧线与少量贴纸切边")
        return f"柔和编辑插画，扁平色块配铅笔细节，{edges[variant]}"
    if style_family == "clean_3d_geometry":
        spaces = ("连续低矮地台", "一条贯穿画面的空间轨道", "错落但统一材质的微缩场景")
        return f"干净哑光三维编辑几何，统一材质与柔和投影，{spaces[variant]}；禁止仪表盘和塑料玩具感"
    if style_family == "editorial_tech_collage":
        layouts = ("不对称信息场", "沿信号曲线展开的两三层薄片", "前景物件与背景数据轨迹形成开放跨页")
        return (
            f"科技编辑拼贴，磨砂半透明薄片、纸张纤维与克制2.5D并存，{layouts[variant]}；"
            "禁止路牌、站牌、深色道路、塑料玩具和重复小图标"
        )
    if style_family == "oriental_ink_folio":
        layouts = ("横向册页", "淡墨远景", "朱砂锚点留白")
        return f"当代东方册页插画，宣纸纤维、淡墨层次与少量朱砂，采用{layouts[variant]}；禁止仿古公文和宫廷边框"
    if style_family == "archival_halftone_collage":
        layouts = ("不对称剪报焦点", "新闻版线构图", "材料碎片叙事")
        return f"复古新闻剪报插画，网点油墨、纸张毛边与克制红色套印，采用{layouts[variant]}"
    if style_family == "graphic_poster_collage":
        layouts = ("超大单一符号", "对角贴纸动线", "错位套印主场景")
        return f"当代波普丝网海报插画，粗轮廓、异形贴纸与高能量撞色，采用{layouts[variant]}；禁止卡片墙"
    if style_family == "botanical_field_illustration":
        layouts = ("中央自然标本", "枝叶生长动线", "田野笔记跨页")
        return f"自然观察图鉴插画，水彩、植物线稿和铅笔纹理，采用{layouts[variant]}，安静但不空洞"
    if style_family == "executive_signal_editorial":
        layouts = ("单一指标圆盘", "决策信号轨道", "锐利对角主场景")
        return f"当代商业画报插画，清晰信号图形、编辑印刷质感与少量高亮色，采用{layouts[variant]}；禁止仪表盘和后台界面"
    if style_family == "cinematic_storyboard_collage":
        layouts = ("宽银幕单焦点", "电影节画册切片", "明亮分镜主场景")
        return f"明亮电影节画册插画，票根纸片、分镜边缘与细腻胶片颗粒，采用{layouts[variant]}；禁止大面积黑底"
    edges = ("自然毛边", "错位撕纸边缘", "轻微卷起的装订纸边")
    return f"现代编辑纸艺插画，水彩和彩铅细节，以一整张{edges[variant]}纸面形成统一场景"


PALETTE_ROLE_LABELS = {
    "deep_navy": "深海军蓝",
    "muted_teal": "低饱和青绿",
    "warm_ivory": "暖象牙白",
    "coral_accent": "珊瑚橙点缀",
    "sunlit_yellow": "日光黄点缀",
    "soft_sky": "柔和天蓝",
    "paper_white": "自然纸白",
    "cinnabar": "克制朱砂红",
    "aged_gold": "旧金色点缀",
    "sage_ink": "鼠尾草灰绿墨色",
    "newsprint": "暖调新闻纸色",
    "carbon_ink": "碳黑油墨",
    "editorial_red": "编辑红点缀",
    "signal_yellow": "高亮信号黄",
    "hot_pink": "少量亮粉点缀",
    "fern_green": "蕨类深绿",
    "ochre": "自然赭黄",
    "clay": "陶土橙",
    "lime_signal": "清亮青柠绿",
    "muted_plum": "低饱和梅紫",
    "apricot": "温暖杏橙",
    "brick_red": "克制砖红",
}

SURFACE_LABELS = {
    "airy_open_page": "轻盈开放的书页底",
    "soft_margin_paper": "带柔和页边的浅色纸面",
    "warm_tactile_paper": "可见细腻纤维的暖调手工纸",
    "watercolor_note_paper": "带淡水彩晕染的笔记纸",
    "campus_bulletin_paper": "轻微错位装订的校园公告纸",
    "sketchbook_paper": "带铅笔痕迹的素描本纸页",
    "independent_magazine_paper": "对比清楚的独立杂志纸面",
    "annotated_report_paper": "带克制编辑批注的报告纸",
    "structured_spatial_surface": "统一哑光材质的结构化空间",
    "precision_grid_surface": "弱网格衬底上的精密哑光结构",
    "future_signal_surface": "带柔和信号光的未来空间表面",
    "quiet_technology_surface": "低反光、安静克制的科技材质",
    "rice_paper_folio": "带细腻纤维与册页折痕的浅色宣纸",
    "bound_archive_page": "装订克制的东方档案册页",
    "aged_newsprint": "带自然旧化与网点油墨的新闻纸",
    "clipped_press_page": "层叠剪报毛边形成的材料页面",
    "offset_poster": "具有轻微错位套印的海报纸面",
    "layered_sticker_wall": "异形贴纸与色块自然叠压的纸面",
    "field_notebook": "带铅笔观察痕迹的田野笔记纸",
    "botanical_specimen_page": "植物标本与水彩纹理共存的图鉴纸页",
    "clean_editorial_stock": "清爽厚实的当代画报纸面",
    "signal_map_page": "信号轨道与编辑图形自然融合的画报页面",
    "film_festival_program": "明亮温暖的电影节节目册纸面",
    "light_storyboard_page": "带细腻胶片颗粒的浅色分镜纸页",
    "woven_indigo": "有细密斜纹和克制缝线的靛蓝织物",
    "matte_relief": "光线柔和、起伏浅而清晰的哑光浮雕材质",
}

COMPOSITION_FAMILY_LABELS = {
    "editorial_storyline": "连续编辑叙事",
    "open_diagonal": "开放对角动线",
    "layered_spread": "层叠跨页",
    "open_scene": "开放单场景",
    "gentle_path": "柔和连续路径",
    "balanced_focus": "均衡单焦点",
    "spatial_route": "连续空间轨道",
    "miniature_stage": "微缩叙事地台",
    "axial_system": "清晰轴线系统",
    "asymmetric_editorial_field": "不对称科技编辑场",
    "flowing_signal_path": "连续流动的信号路径",
    "layered_horizon": "层叠展开的未来地平线",
    "scrolling_folio": "横向舒展的册页阅读动线",
    "ink_landscape_path": "淡墨远景串联的连续路径",
    "seal_anchor_spread": "以朱砂锚点平衡留白的跨页",
    "clipping_storyline": "沿事件线推进的剪报叙事",
    "column_break_spread": "粗细版线切分的新闻跨页",
    "headline_evidence_path": "标题与证据材料递进的阅读路径",
    "poster_burst": "由超大符号向外爆发的海报构图",
    "sticker_diagonal": "异形贴纸沿对角线跳跃的动线",
    "oversized_symbol_field": "单一大符号主导的开放画面",
    "specimen_growth_path": "像枝叶一样自然生长的观察路径",
    "field_note_spread": "田野笔记式横向展开",
    "organic_constellation": "自然对象组成的有机星座",
    "signal_orbit": "围绕核心判断展开的信号轨道",
    "executive_diagonal": "清晰锐利的商业对角动线",
    "decision_map": "证据通向行动的决策地图",
    "storyboard_sequence": "连续镜头推进的分镜序列",
    "widescreen_scene": "单一焦点的宽银幕场景",
    "shot_reverse_shot": "围绕同一焦点展开的正反打叙事",
}


def _palette_prompt_label(role: Any) -> str:
    value = str(role)
    # Custom themes use hex colors. Express their channels separately so an
    # all-digit hex value is not mistaken for a private long number. Keep the
    # sensitive-content validator unchanged for article and label text.
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
        channels = [int(value[index:index + 2], 16) for index in (1, 3, 5)]
        return f"RGB({channels[0]}, {channels[1]}, {channels[2]})"
    return PALETTE_ROLE_LABELS.get(value, value)


def _resolved_art_labels(intent: dict[str, Any]) -> tuple[str, str, str, str]:
    direction = intent.get("article_art_direction") or {}
    roles = direction.get("palette_roles") or intent.get("palette_roles") or []
    palette = "、".join(_palette_prompt_label(role) for role in roles)
    surface_key = str(direction.get("surface_treatment") or "")
    recipe = image_style_recipe(
        str(direction.get("style_family") or intent.get("style_family") or ""), direction.get("style_variant")
    )
    composition_key = str(direction.get("composition_family") or "")
    tone = "、".join(str(value) for value in direction.get("tone") or intent.get("tone") or [])
    return (
        palette or "暖白、墨蓝与少量克制强调色",
        recipe.surface_zh if recipe is not None else SURFACE_LABELS.get(surface_key, surface_key or "统一、克制的编辑表面"),
        COMPOSITION_FAMILY_LABELS.get(composition_key, composition_key or "连续单一阅读动线"),
        tone or "清晰、可信、克制",
    )


def _cover_surface_direction(style_family: str) -> str:
    """Translate article styling into image-only cover materials.

    Article themes may describe reports, bulletins, indexes or page systems because
    those are valid deterministic HTML components. A model cover must never receive
    those literal publishing objects: they strongly invite invented copy.
    """
    return {
        "editorial_paper_cut": "tactile unprinted paper layers with subtle handmade fibers",
        "soft_flat_illustration": "clean matte color fields with soft hand-drawn edges",
        "clean_3d_geometry": "unlabeled matte three-dimensional objects with soft shadows",
        "editorial_tech_collage": "frosted translucent shapes, tactile fibers, and restrained depth",
        "oriental_ink_folio": "unmarked rice-paper texture with restrained ink wash and cinnabar accents",
        "archival_halftone_collage": "unprinted aged paper shapes with halftone grain and clipped edges",
        "graphic_poster_collage": "screen-print color shapes, cut-paper silhouettes, and slight ink misregistration",
        "botanical_field_illustration": "natural paper, watercolor forms, and pencil-like organic contours",
        "executive_signal_editorial": "crisp geometric forms, restrained paths, and precise matte contrast",
        "cinematic_storyboard_collage": "one unified cinematic scene with subtle film grain and layered depth",
    }.get(style_family, "cohesive matte editorial materials without printed marks")


def _cover_composition_direction(composition_family: str) -> str:
    """Keep theme rhythm without leaking document, table or interface semantics."""
    return {
        "editorial_storyline": "one continuous scene with a clear visual journey",
        "open_diagonal": "one dominant subject on an open diagonal movement",
        "layered_spread": "one connected scene with layered foreground and background depth",
        "open_scene": "one open scene with generous negative space",
        "gentle_path": "one gentle visual path formed by people, objects, and light",
        "balanced_focus": "one balanced focal subject with calm surrounding space",
        "spatial_route": "one continuous spatial route expressed only through physical objects",
        "miniature_stage": "one coherent miniature-like environment around a single focal event",
        "axial_system": "one clear spatial axis connecting the main subject and supporting objects",
        "asymmetric_editorial_field": "one asymmetric scene balanced by light, scale, and empty space",
        "flowing_signal_path": "one flowing path expressed through light and object placement",
        "layered_horizon": "one layered horizon leading toward the main subject",
        "scrolling_folio": "one horizontally unfolding scene with open breathing room",
        "ink_landscape_path": "one restrained landscape path connecting concrete subjects",
        "seal_anchor_spread": "one visual anchor balancing a large quiet field",
        "clipping_storyline": "one continuous scene built from layered image shapes",
        "column_break_spread": "one asymmetric vertical balance using scene depth and pure shapes",
        "headline_evidence_path": "one dominant subject supported by a secondary concrete object",
        "poster_burst": "one oversized visual symbol radiating energy through color and silhouettes",
        "sticker_diagonal": "one diagonal movement built from image-only cut shapes",
        "oversized_symbol_field": "one large concrete symbol in an open field",
        "specimen_growth_path": "one organic growth path formed by real natural subjects",
        "field_note_spread": "one observational scene with natural objects and open margins",
        "organic_constellation": "one coherent cluster of related natural subjects",
        "signal_orbit": "one central subject surrounded by a restrained orbit of unlabeled visual cues",
        "executive_diagonal": "one precise diagonal movement with a strong focal subject",
        "decision_map": "one continuous visual route expressed through objects and spatial depth",
        "storyboard_sequence": "one unified cinematic moment rather than multiple panels",
        "widescreen_scene": "one wide cinematic scene with a single focal event",
        "shot_reverse_shot": "one unified interaction between two subjects around the same focal event",
    }.get(composition_family, "one continuous image-only scene with a single focal subject")


def _seedream_scene(subject: str, article_type: str, candidate_index: int) -> tuple[str, str, str]:
    """Keep the article-bound scene and rotate only composition/medium."""
    scene = sanitize_subject(subject) or "一个与当前章节直接相关的具体场景"
    options = (
        (scene, "俯视斜构图，主体关系清楚", "现代编辑拼贴与细腻纸艺"),
        (scene, "横向叙事构图，主场景连贯展开", "克制的杂志插画与柔和颗粒质感"),
        (scene, "侧向景深构图，唯一焦点明确", "精致微缩场景与低饱和材质"),
    )
    digest = hashlib.sha256(f"{article_type}|{subject}".encode("utf-8")).digest()
    return options[(digest[0] + max(0, candidate_index - 1)) % len(options)]


def _seedream_provider_prompt(
    image_slot: dict[str, Any],
    article_type: str,
    *,
    infographic_title: str | None,
    infographic_items: list[str] | None,
    candidate_index: int,
) -> str:
    intent = image_slot["visual_intent"]
    subject = sanitize_subject(str(intent.get("subject") or ""))
    learning_objective = sanitize_subject(str(intent.get("learning_objective") or ""))
    layout_family = str(intent.get("layout_family") or "semantic_scene")
    palette, surface, article_composition, tone = _resolved_art_labels(intent)
    direction = intent.get("article_art_direction") or {}
    style_family = str(direction.get("style_family") or intent.get("style_family") or "editorial_paper_cut")
    style_variant = direction.get("style_variant")
    if image_slot["purpose"] == "structured_infographic":
        title = " ".join((infographic_title or "").replace("**", "").split())
        items = [
            " ".join(str(item).replace("**", "").split())
            for item in (infographic_items or [])
            if str(item).strip()
        ]
        if not title or not supports_node_count(len(items)):
            raise ImageProviderError(
                "infographic_copy_missing",
                "结构信息图缺少可锁定的原文标题或节点，已停止生成。",
                retryable=False,
                http_status=422,
            )
        title, labels = _infographic_copy(intent, title, items)
        grammar = intent.get("visual_grammar") or build_visual_grammar(
            layout_family=layout_family,
            fact_anchors=items,
            style_family=str(intent.get("style_family") or "editorial_paper_cut"),
            article_type=article_type,
            legacy_replay=intent.get("intent_version") != "image_visual_intent.v4",
        )
        node_visuals = list(grammar.get("node_visuals") or [])
        nodes = "；".join(
            f'{index + 1}.“{label}”配{node_visuals[index] if index < len(node_visuals) else "对应的具象物体"}'
            for index, label in enumerate(labels)
        )
        zones = "、".join(str(value) for value in grammar.get("spatial_zones") or [])
        motifs = "、".join(str(value) for value in grammar.get("decorative_motifs") or [])
        style_direction = _structured_style_direction(
            style_family,
            candidate_index,
            style_variant,
        )
        ratio, metaphor = _infographic_brief(image_slot, grammar)
        prompt = " ".join(
            [
                f"微信公众号横版{ratio}插画型信息图，像一本高质量编辑画册的跨页，不是PPT、表格或卡片模板。",
                f'顶部只放左对齐标题“{title}”。核心场景隐喻：{metaphor}。空间分区：{zones}。',
                f'节点脚本：{nodes}。连接方式：{grammar.get("connector_language")}。图像承担主要解释，短标签贴近对应物体。',
                f"阅读目标：{learning_objective or '帮助读者看懂节点关系'}。严格文字白名单：只允许标题和上述引号中的标签；场景隐喻、连接词和装饰要求只画不写，不补充句子、数据或结论。",
                f"美术方向：{style_direction}；整篇统一采用{surface}、{article_composition}，气质{tone}。装饰仅用{motifs or '细线和少量手绘标记'}。",
                _structured_density_direction(candidate_index, style_family),
                f"配色只用{palette}；关键内容不贴边、不裁切。",
                "无二维码、Logo、水印、条形码和官方印章。",
            ]
        )
        validate_provider_prompt(prompt)
        return prompt

    scene, composition, medium = _seedream_scene(subject, article_type, candidate_index)
    recipe = image_style_recipe(style_family, style_variant)
    if recipe is not None:
        composition, medium = article_composition, recipe.artwork_zh
    elif style_family == "editorial_tech_collage":
        composition = "不对称横向编辑构图，主体与信号动线占据画面75%到85%"
        medium = "科技编辑拼贴、磨砂半透明薄片、细腻纸张纤维与克制的2.5D空间"
    elif style_family in {
        "oriental_ink_folio",
        "archival_halftone_collage",
        "graphic_poster_collage",
        "botanical_field_illustration",
        "executive_signal_editorial",
        "cinematic_storyboard_collage",
    }:
        composition = article_composition
        medium = _cover_style_direction(style_family, candidate_index)
    special_negative = {
        "editorial_tech_collage": "不同信息使用不同的真实语义物件，不使用路牌、站牌、塑料玩具或重复小图标；不使用深色大底，画面上半部不得形成大面积空白。",
        "oriental_ink_folio": "不使用仿古公文底纹、金色宫廷边框、书法文字或传统文化符号堆砌。",
        "archival_halftone_collage": "不做整齐多栏模板、PPT信息框或满版密集小字。",
        "graphic_poster_collage": "不做规则卡片墙，不把每个信息都塞进相同矩形。",
        "botanical_field_illustration": "不做机械网格、医疗宣传页或无关植物装饰堆砌。",
        "executive_signal_editorial": "不做仪表盘、后台界面、金融K线或规则报表。",
        "cinematic_storyboard_collage": "不使用大面积黑底、监控画面、胶片孔满框或沉重悬疑滤镜。",
    }.get(style_family, "保持一个清晰主体和连贯阅读动线。")
    prompt = " ".join(
        [
            "微信公众号正文横版语义插画，画面不是信息图或海报。",
            f"章节语义是{_semantic_focus(subject, learning_objective)}。",
            f"场景：{scene}。{composition}，并服从整篇的{article_composition}；{medium}，{surface}，配色只用{palette}，气质{tone}，自然柔光。",
            special_negative,
            "主体完整位于中央80%安全区，不贴边、不截断。",
            "画面不出现任何文字、数字、表格、图表、文档界面、Logo、水印、二维码、条形码或官方印章。",
        ]
    )
    validate_provider_prompt(prompt)
    return prompt


def build_provider_prompt(
    image_slot: dict[str, Any],
    article_type: str = "viewpoint_trend",
    *,
    infographic_title: str | None = None,
    infographic_items: list[str] | None = None,
    prompt_profile: str = "generic",
    candidate_index: int = 1,
) -> str:
    if prompt_profile == "seedream":
        return _seedream_provider_prompt(
            image_slot,
            article_type,
            infographic_title=infographic_title,
            infographic_items=infographic_items,
            candidate_index=candidate_index,
        )
    intent = image_slot["visual_intent"]
    learning_objective = sanitize_subject(str(intent.get("learning_objective") or ""))
    semantic_focus = _semantic_focus(str(intent.get("subject") or ""), learning_objective)
    layout_family = str(intent.get("layout_family") or "semantic_scene")
    style_family = str(intent.get("style_family") or "")
    style_variant = (intent.get("article_art_direction") or {}).get("style_variant")
    recipe = image_style_recipe(style_family, style_variant)
    style_labels = {
        "editorial_paper_cut": "精致的编辑纸雕拼贴风，具有杂志感、轻微纸张层次和克制的装饰细节",
        "soft_flat_illustration": "柔和扁平编辑插画风，图形简洁但不幼稚，边缘清晰",
        "clean_3d_geometry": "干净的轻量三维几何插画风，材质统一，空间层次清楚",
        "editorial_tech_collage": "科技编辑拼贴风，磨砂半透明薄片、纸张纤维和克制2.5D空间形成开放叙事",
        "oriental_ink_folio": "当代东方册页插画，以宣纸纤维、淡墨层次和少量朱砂建立雅致叙事",
        "archival_halftone_collage": "复古新闻剪报插画，以网点油墨、纸张毛边和编辑红套印组织材料",
        "graphic_poster_collage": "当代波普丝网海报插画，以粗轮廓、异形贴纸和错位套印制造节奏",
        "botanical_field_illustration": "自然观察图鉴插画，以水彩、植物线稿和铅笔纹理组织知识",
        "executive_signal_editorial": "当代商业画报插画，以信号轨道、指标图形和编辑印刷质感呈现判断",
        "cinematic_storyboard_collage": "明亮电影节画册插画，以分镜纸页、票根切片和胶片颗粒推进叙事",
    }
    fallback_palettes = {
        "data_policy": ["warm_ivory", "deep_navy", "muted_teal", "sunlit_yellow"],
        "tutorial_steps": ["warm_ivory", "muted_teal", "coral_accent", "sunlit_yellow"],
        "lively_growth": ["warm_ivory", "soft_sky", "coral_accent", "sunlit_yellow"],
        "viewpoint_trend": ["warm_ivory", "deep_navy", "soft_sky", "coral_accent"],
    }
    style = recipe.artwork_zh if recipe is not None else style_labels.get(style_family, style_labels["editorial_paper_cut"])
    palette_roles = intent.get("palette_roles") or fallback_palettes.get(
        article_type,
        fallback_palettes["viewpoint_trend"],
    )
    palette = "、".join(_palette_prompt_label(role) for role in palette_roles)
    tone = "、".join(str(value) for value in intent.get("tone") or ["清晰", "可信", "克制"])
    composition_labels = {
        "branching": "用清楚的阅读动线连接各信息节点，节点之间有充分留白",
        "layered": "使用分层结构建立明确的主次关系",
        "wide_scene": "采用一个连贯横向场景，只有一个主要视觉焦点并保留呼吸感",
        "centered": "采用平衡的中心视觉隐喻，四周保持干净留白",
    }
    negative_space_labels = {
        "none": "整体留白均衡",
        "lower_right": "右下区域保持相对安静",
        "lower_third": "下方区域保持相对安静",
    }
    composition = composition_labels.get(str(intent.get("composition")), composition_labels["centered"])
    negative_space = negative_space_labels.get(
        str(intent.get("negative_space")),
        negative_space_labels["none"],
    )
    if image_slot["purpose"] == "structured_infographic":
        title = " ".join((infographic_title or "").replace("**", "").split())
        items = [
            " ".join(str(item).replace("**", "").split())
            for item in (infographic_items or [])
            if str(item).strip()
        ]
        if not title or not supports_node_count(len(items)):
            raise ImageProviderError(
                "infographic_copy_missing",
                "结构信息图缺少可锁定的原文标题或节点，已停止生成。",
                retryable=False,
                http_status=422,
            )
        title, labels = _infographic_copy(intent, title, items)
        grammar = intent.get("visual_grammar") or build_visual_grammar(
            layout_family=layout_family,
            fact_anchors=items,
            style_family=str(intent.get("style_family") or "editorial_paper_cut"),
            article_type=article_type,
            legacy_replay=intent.get("intent_version") != "image_visual_intent.v4",
        )
        node_visuals = list(grammar.get("node_visuals") or [])
        nodes = "；".join(
            f'{index + 1}.“{label}”配{node_visuals[index] if index < len(node_visuals) else "对应的具象物体"}'
            for index, label in enumerate(labels)
        )
        zones = "、".join(str(value) for value in grammar.get("spatial_zones") or [])
        motifs = "、".join(str(value) for value in grammar.get("decorative_motifs") or [])
        style_direction = _structured_style_direction(
            str(intent.get("style_family") or "editorial_paper_cut"),
            candidate_index,
            style_variant,
        )
        direction_palette, surface, article_composition, direction_tone = _resolved_art_labels(intent)
        ratio, metaphor = _infographic_brief(image_slot, grammar)
        prompt = " ".join(
            [
                f"设计一张微信公众号横版{ratio}插画型信息图，像一页有呼吸感的高质量编辑画册，不是PPT、后台界面、表格或卡片模板。",
                f'顶部只放左对齐标题“{title}”。核心场景隐喻：{metaphor}。空间分区：{zones}。',
                f'节点脚本：{nodes}。连接方式：{grammar.get("connector_language")}。让物体、人物动作与空间关系承担主要解释。',
                f"阅读目标：{learning_objective or '帮助读者理解原文节点关系'}。严格文字白名单：只允许标题和上述引号中的标签；场景隐喻、连接词和装饰要求只画不写，不增加说明、数据或结论。",
                f"美术方向：{style_direction}；整篇统一采用{surface}、{article_composition}。气质：{direction_tone or tone}；配色只用：{direction_palette or palette}。",
                f"装饰仅用{motifs or '细线和少量手绘标记'}；避免独立圆角框、机械多列和粗重阴影。{_structured_density_direction(candidate_index, str(intent.get('style_family') or ''))}关键内容不贴边、不裁切。",
                "不得出现二维码、Logo、水印、条形码或官方印章。",
            ]
        )
        validate_provider_prompt(prompt)
        return prompt
    _, surface, article_composition, direction_tone = _resolved_art_labels(intent)
    prompt = " ".join(
        [
            f"为微信公众号正文生成一张完整的横版{image_slot.get('aspect_ratio') if image_slot.get('aspect_ratio') in ALLOWED_RATIOS else '16:9'}语义插画，不是信息图、海报或界面模板。所有主体完整留在画面中央80%的安全区内，不贴边、不截断。",
            f"章节语义：{semantic_focus}。",
            f"具体视觉隐喻：{sanitize_subject(str(intent.get('subject') or ''))}。",
            f"构图：{composition}；{negative_space}；整篇采用{article_composition}。",
            f"美术方向：{style}，表面语言为{surface}。整体气质：{direction_tone or tone}。配色：{palette}。",
            "使用一个明确、具体的主要场景，不使用没有信息目的的装饰几何形状，画面有层次但不过度堆砌。",
            "画面中不要出现文字、字母、汉字、数字、表格、图表、文档、界面、Logo、水印、二维码、条形码、官方印章或招牌。",
        ]
    )
    validate_provider_prompt(prompt)
    return prompt


def build_cover_prompt(
    cover_brief: dict[str, Any],
    *,
    prompt_profile: str = "generic",
    candidate_index: int = 1,
    legacy_framing: bool = False,
) -> str:
    """Build a provider-safe, image-only prompt from the full-article editorial brief."""
    article_type = str(cover_brief.get("article_type") or "viewpoint_trend")
    subject = sanitize_subject(
        " ".join(
            value
            for value in (
                str(cover_brief.get("title") or ""),
                str(cover_brief.get("narrative") or ""),
                str(cover_brief.get("reader_task") or ""),
            )
            if value
        )
    )
    concept = sanitize_subject(
        str(cover_brief.get("narrative") or "")
        or str(cover_brief.get("reader_task") or "")
        or str(cover_brief.get("title") or "")
    ) or subject
    scene_anchor = sanitize_subject(
        str(cover_brief.get("scene_anchor") or "")
        or str(cover_brief.get("title") or "")
        or str(cover_brief.get("reader_task") or "")
    ) or subject
    # A signed article-specific scene is already the complete concept. Never
    # append unrelated editorial text (or its quoted source) to this request.
    explicit_scene = (bool(cover_brief.get("cover_concept_sha256"))
                      or cover_brief.get("cover_generation_basis") == TITLE_THEME_FALLBACK)
    direction = cover_brief.get("image_art_direction") or {}
    palette, article_surface, _, tone = _resolved_art_labels(
        {"article_art_direction": direction}
    )
    style_family = str(direction.get("style_family") or "editorial_paper_cut")
    recipe = image_style_recipe(style_family, direction.get("style_variant"))
    if recipe is not None:
        cover_surface = recipe.surface_zh if prompt_profile == "seedream" else recipe.surface_en
    else:
        cover_surface = (
            article_surface if str(direction.get("palette_family", "")).startswith("official_pack:")
            else _cover_surface_direction(style_family)
        )
    cover_composition = _cover_composition_direction(
        str(direction.get("composition_family") or "")
    )
    if prompt_profile == "seedream":
        scene, composition, _ = _seedream_scene(scene_anchor, article_type, candidate_index)
        style_direction = recipe.artwork_zh if recipe is not None else _cover_style_direction(style_family, candidate_index)
        prompt = " ".join(
            [
                f"微信公众号{COVER_MASTER_RATIO}封面底图，只生成图片，不排标题。",
                f"具体场景为{scene}。" if explicit_scene else f"核心概念是{concept}，具体场景为{scene}。",
                f"{composition}；整篇构图为{cover_composition}；{style_direction}，表面语言为{cover_surface}，配色只用{palette}，气质{tone}。",
                "只保留一个鲜明视觉隐喻，不做信息图、多面板或并排步骤卡。",
                "文章主题的抽象特征只通过色彩、材质、留白以及人物与物体的空间关系表达，不生成任何承载信息的版面元素。",
                (COVER_FRAMING_ZH if not legacy_framing else
                 recipe.cover_framing_zh if recipe and recipe.cover_framing_zh else
                 "重要主体完整位于中央70%，左上与中央保留平静的标题安全区，不贴边、不截断。"),
                "不出现文字、字母、数字、表格、图表、文档界面、Logo、水印、二维码、条形码、印章或招牌。",
            ]
        )
        validate_provider_prompt(prompt)
        return prompt
    fallback_style, fallback_palette = {
        "data_policy": (
            "precise editorial paper-cut illustration with a clear evidence motif",
            "warm ivory, deep navy, muted teal, and one amber accent",
        ),
        "tutorial_steps": (
            "orderly tactile editorial illustration with a clear path and calm depth",
            "warm ivory, forest green, clay orange, and muted gold",
        ),
        "lively_growth": (
            "warm human-centered editorial illustration with crafted playful forms",
            "warm ivory, fresh teal, coral, and optimistic yellow",
        ),
        "viewpoint_trend": (
            "thoughtful magazine cover illustration with one strong visual metaphor",
            "warm ivory, ink blue, muted cyan, and a small coral accent",
        ),
    }.get(article_type, (
        "thoughtful magazine cover illustration with one strong visual metaphor",
        "warm ivory, ink blue, muted cyan, and a small coral accent",
    ))
    style_labels = {
        "editorial_paper_cut": "tactile editorial paper-cut illustration with subtle handmade fibers",
        "soft_flat_illustration": "soft flat editorial illustration with open hand-drawn edges",
        "clean_3d_geometry": "clean matte three-dimensional editorial geometry",
        "editorial_tech_collage": "editorial technology collage with frosted translucent layers, tactile paper fibers, and restrained 2.5D depth",
        "oriental_ink_folio": "contemporary oriental ink folio illustration on tactile rice paper with restrained cinnabar accents",
        "archival_halftone_collage": "archival collage with unprinted aged paper shapes, halftone grain, and restrained editorial red",
        "graphic_poster_collage": "contemporary screen-print poster collage with bold cut stickers and misregistered color layers",
        "botanical_field_illustration": "botanical field-note illustration with watercolor specimens, pencil lines, and organic growth paths",
        "executive_signal_editorial": "executive editorial illustration with restrained paths, circular forms, and crisp geometric contrast",
        "cinematic_storyboard_collage": "bright cinematic editorial collage with one unified scene and subtle film grain",
    }
    style = recipe.artwork_en if recipe is not None else style_labels.get(style_family, fallback_style)
    direction_palette = ", ".join(_palette_prompt_label(value) for value in direction.get("palette_roles") or [])
    prompt = " ".join(
        [
            f"Create a premium {COVER_MASTER_RATIO} image-only cover background for a WeChat article.",
            *([f"Scene: {scene_anchor}."] if explicit_scene else
              [f"Scene: {scene_anchor[:90]}.", f"Mood, never copy: {concept[:40]}."]),
            f"Visual style: {style}. Materials: {cover_surface}. Layout: {cover_composition}. Palette: {direction_palette or fallback_palette}.",
            *(["Abstract ideas: use only color, material, light and spatial relationships."]
              if not legacy_framing and not (recipe and recipe.cover_framing_en) else []),
            (COVER_FRAMING_EN if not legacy_framing else
             recipe.cover_framing_en if recipe and recipe.cover_framing_en else
             "One coherent scene, one focus, generous breathing room. Express abstract ideas only with color, material, light, and real spatial relationships. "
             "Keep the upper-left and center calm; keep important subjects inside the middle 70 percent."),
            "STRICT IMAGE-ONLY RULE: no text, letters, Chinese characters, numbers, tables, charts, documents, interfaces, logos, watermarks, QR codes, barcodes, seals, or signs.",
        ]
    )
    validate_provider_prompt(prompt)
    return prompt


def build_theme_fallback_cover(cover_brief: dict[str, Any], *, configuration: dict[str, Any] | None = None) -> bytes:
    """Create an image-only local cover so delivery never depends on a model or upload."""
    from .theme_packs import theme_pack, resolve_theme_base

    width, height = WECHAT_COVER_MASTER_SIZE
    visual_system = str(cover_brief.get("visual_system") or "light_reading")
    palettes = {
        "light_reading": ("#FFFDF8", "#BDE3DD", "#2F7E78", "#E78672"),
        "warm_humanist": ("#FFF8EE", "#E9C9A4", "#9B563F", "#D9A629"),
        "youth_campus": ("#FFFDF6", "#BDE8F0", "#287FA1", "#F39A66"),
        "editorial_contrast": ("#FFFDF8", "#EFCFC5", "#262B2A", "#C34D3A"),
        "structured_grid": ("#F8FBFA", "#C9DED9", "#215F5A", "#D4A63A"),
        "future_tech": ("#F7FAFF", "#C9D4FF", "#384D96", "#37A9A0"),
        "oriental_archive": ("#FBF7EF", "#D8C6A5", "#4B6258", "#A34F3C"),
        "vintage_press": ("#F4EAD8", "#D2B98C", "#2D2924", "#9A3F32"),
        "pop_poster": ("#FFF7E8", "#FFD84D", "#25306B", "#F05243"),
        "natural_atlas": ("#F6F5E9", "#C9D8B5", "#456A55", "#C8794C"),
        "business_review": ("#F5F3EE", "#CED8D9", "#1F414A", "#C49645"),
        "cinematic_story": ("#F1EDE4", "#D3C6AE", "#272B31", "#A84B3E"),
    }
    # A local pack can be replaced or removed while a saved article retains its
    # original palette and base. Only legacy callers need a live pack lookup.
    snapshot = configuration or {}
    if snapshot.get("theme_id") == visual_system and snapshot.get("base_theme") and snapshot.get("palette"):
        pack = snapshot
        render_system = resolve_theme_base(snapshot["base_theme"])
    else:
        pack = theme_pack(visual_system)
        render_system = resolve_theme_base(visual_system) if pack else visual_system
    if pack:
        colors = pack["palette"]
        background, soft, primary, accent = (colors[k] for k in ("surface", "pale", "primary", "accent"))
    else:
        background, soft, primary, accent = palettes.get(visual_system, palettes["light_reading"])
    image = Image.new("RGBA", (width, height), background)
    draw = ImageDraw.Draw(image, "RGBA")
    for step in range(0, height, 8):
        opacity = int(10 + 32 * step / height)
        draw.rectangle((0, step, width, step + 8), fill=(*Image.new("RGB", (1, 1), soft).getpixel((0, 0)), opacity))

    digest = hashlib.sha256(
        f"{cover_brief.get('title', '')}|{cover_brief.get('article_type', '')}|{visual_system}".encode("utf-8")
    ).digest()
    if render_system in {"light_reading", "warm_humanist", "oriental_archive", "natural_atlas"}:
        draw.ellipse((615, 180, 1025, 590), fill=soft, outline=primary, width=5)
        draw.arc((535, 95, 940, 500), 205, 355, fill=accent, width=18)
        for index in range(5):
            x = 690 + index * 55
            y = 585 + (digest[index] % 75)
            draw.ellipse((x, y, x + 32, y + 18), fill=primary)
    elif render_system in {"youth_campus", "pop_poster"}:
        draw.rounded_rectangle((610, 155, 1015, 330), radius=50, fill=soft, outline=primary, width=5)
        draw.polygon(((650, 630), (810, 345), (995, 630)), fill=primary)
        draw.polygon(((725, 630), (820, 465), (930, 630)), fill=accent)
        draw.arc((560, 75, 1010, 520), 205, 332, fill=accent, width=16)
    elif render_system in {"editorial_contrast", "vintage_press", "cinematic_story"}:
        draw.rectangle((645, 145, 1010, 610), fill=soft)
        draw.rectangle((715, 90, 865, 700), fill=primary)
        draw.rectangle((590, 405, 1025, 525), fill=accent)
        draw.line((595, 690, 1015, 690), fill=primary, width=6)
    elif render_system in {"structured_grid", "business_review"}:
        for x in range(620, 1040, 70):
            draw.line((x, 135, x, 710), fill=soft, width=3)
        for y in range(150, 720, 70):
            draw.line((600, y, 1030, y), fill=soft, width=3)
        draw.line((630, 620, 740, 500, 850, 535, 995, 275), fill=primary, width=18, joint="curve")
        for x, y in ((630, 620), (740, 500), (850, 535), (995, 275)):
            draw.ellipse((x - 22, y - 22, x + 22, y + 22), fill=accent, outline=background, width=7)
    else:
        center = (820, 430)
        for radius, color, line_width in ((270, soft, 7), (195, primary, 10), (115, accent, 16)):
            draw.ellipse(
                (center[0] - radius, center[1] - radius, center[0] + radius, center[1] + radius),
                outline=color,
                width=line_width,
            )
        draw.ellipse((782, 392, 858, 468), fill=primary)
        draw.line((565, 680, 1015, 185), fill=accent, width=8)

    draw.rectangle((60, 70, 535, 795), fill=(255, 255, 255, 72))
    output = BytesIO()
    image.convert("RGB").save(output, format="PNG", optimize=True)
    return output.getvalue()


class MockImageProvider:
    provider = "mock"
    model = "deterministic-shapes-v1"
    configured = True
    cover_generation_ratio = COVER_MASTER_RATIO

    def generate(self, *, prompt: str, aspect_ratio: str, candidate_index: int) -> GeneratedImage:
        started = time.perf_counter()
        width, height = (WECHAT_COVER_MASTER_SIZE if aspect_ratio == COVER_MASTER_RATIO
                         else (1152, 864) if aspect_ratio == "4:3" else (1312, 736))
        digest = hashlib.sha256(f"{prompt}:{candidate_index}".encode("utf-8")).digest()
        palettes = [
            ("#FFFCF4", "#0D988E", "#F16E59", "#F2C84B"),
            ("#FFFDF8", "#315E68", "#E8886D", "#EEC55B"),
            ("#F9FCF8", "#12837A", "#E76F51", "#72B7D6"),
        ]
        background, primary, accent, secondary = palettes[(candidate_index - 1) % len(palettes)]
        image = Image.new("RGB", (width, height), background)
        draw = ImageDraw.Draw(image)
        margin = int(width * 0.08)
        center_x, center_y = int(width * 0.46), int(height * 0.5)
        path_width = max(18, width // 42)
        offsets = (-int(height * 0.28), 0, int(height * 0.28))
        colors = (primary, accent, secondary)
        for index, (offset, color) in enumerate(zip(offsets, colors, strict=True)):
            wobble = digest[index] % max(20, height // 12)
            end_y = max(margin, min(height - margin, center_y + offset + wobble - 20))
            radius = 38 + digest[index + 4] % 34
            if aspect_ratio == COVER_MASTER_RATIO:
                half_span = height * SAFE_HEIGHT_PERCENT // 200 - radius
                end_y = max(center_y - half_span, min(center_y + half_span, end_y))
            points = [
                (margin, center_y),
                (center_x - width // 6, center_y),
                (center_x, center_y),
                (center_x + width // 7, end_y),
                (width - margin, end_y),
            ]
            draw.line(points, fill=color, width=path_width, joint="curve")
            draw.ellipse(
                (width - margin - radius, end_y - radius, width - margin + radius, end_y + radius),
                fill=color,
            )
        hub_radius = max(54, width // 17)
        draw.ellipse(
            (center_x - hub_radius, center_y - hub_radius, center_x + hub_radius, center_y + hub_radius),
            fill="#FFF7DB",
            outline=primary,
            width=max(6, width // 150),
        )
        for index in range(7):
            x = margin + digest[8 + index] * (width - 2 * margin) // 255
            y = margin + digest[16 + index] * (height - 2 * margin) // 255
            radius = 8 + digest[24 + index] % 14
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=colors[index % 3])
        buffer = BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        content = buffer.getvalue()
        latency_ms = max(1, round((time.perf_counter() - started) * 1000))
        return GeneratedImage(
            provider=self.provider,
            model=self.model,
            prompt=prompt,
            content=content,
            content_type="image/png",
            width=width,
            height=height,
            latency_ms=latency_ms,
            machine_checks={
                "file_valid": True,
                "ratio_valid": True,
                "qr_risk": "unknown",
                "text_risk": "unknown",
                "logo_risk": "unknown",
                "person_risk": "unknown",
            },
        )


class ManualImageProvider:
    provider = "manual"
    model = "manual-upload"
    configured = False

    def generate(self, *, prompt: str, aspect_ratio: str, candidate_index: int) -> GeneratedImage:
        del prompt, aspect_ratio, candidate_index
        raise ImageProviderError(
            "manual_upload_required",
            "当前使用人工上传模式，请上传图片、沿用原图或跳过该图片槽。",
            retryable=False,
            http_status=422,
        )


class ImagesApiProvider:
    """One user-facing image connection backed by hidden provider adapters.

    The product contract remains provider-neutral. ``protocol`` only controls
    the small payload differences required by the upstream service:

    - ``openai``: OpenAI Images API and strict compatible relays.
    - ``ark``: Volcengine Ark pay-as-you-go / Seedream image generation.
    - ``ark_plan``: Volcengine Agent Plan / Seedream dedicated route.
    - ``dashscope``: Alibaba Model Studio native image endpoints.
    - ``extended``: legacy relays that accept ``ratio`` and ``extra_body``.
    """

    provider = "images_api"
    cover_generation_ratio = COVER_MASTER_RATIO

    def __init__(
        self,
        *,
        api_key: str,
        endpoint: str = DEFAULT_IMAGES_API_ENDPOINT,
        model: str = DEFAULT_IMAGES_API_MODEL,
        protocol: str = DEFAULT_IMAGES_API_PROTOCOL,
        size: str = "1K",
        timeout_seconds: int = 180,
        max_attempts: int = 2,
        retry_delay_seconds: float = 1.0,
        urlopen: Any = urllib.request.urlopen,
        sleep: Any = time.sleep,
        resolve_host: Any = socket.getaddrinfo,
    ) -> None:
        self.api_key = api_key.strip()
        self.endpoint = endpoint.strip()
        self.model = model.strip()
        requested_protocol = protocol.strip().lower()
        self.protocol = (
            resolve_images_api_adapter(self.endpoint, self.model)
            if requested_protocol in {"", "auto"}
            else requested_protocol
        )
        self.size = size.strip().upper()
        self.timeout_seconds = timeout_seconds
        self.max_attempts = max_attempts
        self.retry_delay_seconds = retry_delay_seconds
        self._urlopen = urlopen
        self._sleep = sleep
        self._resolve_host = resolve_host
        self.configured = bool(self.api_key)
        parsed_endpoint = urlparse(self.endpoint)
        if (
            parsed_endpoint.scheme != "https"
            or not parsed_endpoint.hostname
            or parsed_endpoint.username
            or parsed_endpoint.password
        ):
            raise ValueError("Images API endpoint 必须是有效的 HTTPS URL")
        endpoint_host = parsed_endpoint.hostname.lower()
        if endpoint_host == "localhost" or endpoint_host.endswith(".local"):
            raise ValueError("Images API endpoint 不允许指向本机或局域网主机")
        try:
            endpoint_ip = ipaddress.ip_address(endpoint_host)
        except ValueError:
            endpoint_ip = None
        if endpoint_ip and (
            endpoint_ip.is_private
            or endpoint_ip.is_loopback
            or endpoint_ip.is_link_local
            or endpoint_ip.is_reserved
            or endpoint_ip.is_multicast
        ):
            raise ValueError("Images API endpoint 不允许指向本机或内部网络地址")
        if self.protocol not in {"openai", "ark", "ark_plan", "dashscope", "extended"}:
            raise ValueError("无法识别当前图片接口类型")
        if not self.model:
            raise ValueError("Images API model 不能为空")
        if self.size not in {"AUTO", "1K", "2K"}:
            raise ValueError("图片清晰度只允许 1K 或 2K")
        if not 60 <= self.timeout_seconds <= 360:
            raise ValueError("Images API timeout 必须在 60–360 秒之间")
        if self.max_attempts != 2:
            raise ValueError("Images API 固定首次失败后最多自动重试 1 次")

    def _request_size(self, aspect_ratio: str) -> str:
        # Don't infer a relay's capabilities from an OpenAI-compatible URL path.
        # Unknown models keep their existing, provider-supported transport size.
        if aspect_ratio == COVER_MASTER_RATIO:
            model = self.model.lower()
            host = urlparse(self.endpoint).hostname
            if self.protocol == "openai" and host == "api.openai.com" and model == "gpt-image-2":
                return "1280x1024"
            if (self.protocol == resolve_images_api_adapter(self.endpoint) == "dashscope"
                    and model in {"wan2.6-t2i", "wan2.7-image", "wan2.7-image-pro", "qwen-image-2.0", "qwen-image-2.0-pro"}):
                return "1600*1280" if self.size == "2K" else "1280*1024"
        if self.protocol == "openai":
            return "1536x1024"
        if self.protocol in {"ark", "ark_plan"}:
            # Seedream can infer the 5:4 shape from the cover prompt while
            # retaining the configured resolution tier and plan endpoint.
            return "2K" if self.size == "2K" else "1K"
        if self.protocol == "dashscope":
            if aspect_ratio == "16:9":
                return "1664*928" if self.size != "2K" else "1920*1080"
            return "1328*992" if self.size != "2K" else "1664*1248"
        return "2K" if self.size == "2K" else "1K"

    def _payload(self, *, prompt: str, aspect_ratio: str) -> dict[str, Any]:
        if aspect_ratio not in GENERATION_RATIOS:
            raise ImageProviderError(
                "unsupported_image_ratio",
                "正文生图使用 4:3 或 16:9，封面母图使用 5:4。",
                retryable=False,
                http_status=422,
            )
        request_size = self._request_size(aspect_ratio)
        base_payload: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "size": request_size,
        }
        if self.protocol == "openai":
            payload = {**base_payload, "n": 1}
            if urlparse(self.endpoint).hostname == "api.openai.com" and self.size == "2K":
                payload["quality"] = "high"
            return payload
        if self.protocol in {"ark", "ark_plan"}:
            return {
                **base_payload,
                "sequential_image_generation": "disabled",
                "response_format": "url",
            }
        if self.protocol == "dashscope":
            if "/multimodal-generation/" in urlparse(self.endpoint).path.lower():
                return {
                    "model": self.model,
                    "input": {
                        "messages": [
                            {"role": "user", "content": [{"text": prompt}]},
                        ],
                    },
                    "parameters": {"size": request_size, "n": 1},
                }
            return {
                "model": self.model,
                "input": {"prompt": prompt},
                "parameters": {"size": request_size, "n": 1},
            }
        return {
            **base_payload,
            "ratio": "4:3" if aspect_ratio == COVER_MASTER_RATIO else aspect_ratio,
            "extra_body": {"response_format": "url"},
        }

    @staticmethod
    def _response_image(response_payload: Any) -> tuple[str | None, str | None]:
        """Extract an image from OpenAI-compatible or DashScope envelopes."""
        if not isinstance(response_payload, dict):
            return None, None
        items = response_payload.get("data")
        first_item = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else None
        if first_item:
            image_url = first_item.get("url")
            encoded_image = first_item.get("b64_json")
            if isinstance(image_url, str) or isinstance(encoded_image, str):
                return image_url, encoded_image

        output = response_payload.get("output")
        if isinstance(output, dict):
            results = output.get("results")
            if isinstance(results, list):
                for result in results:
                    if isinstance(result, dict) and isinstance(result.get("url"), str):
                        return result["url"], None
            choices = output.get("choices")
            if isinstance(choices, list):
                for choice in choices:
                    message = choice.get("message") if isinstance(choice, dict) else None
                    content = message.get("content") if isinstance(message, dict) else None
                    if not isinstance(content, list):
                        continue
                    for part in content:
                        if not isinstance(part, dict):
                            continue
                        image_url = part.get("image") or part.get("url")
                        if isinstance(image_url, str):
                            return image_url, None
        return None, None

    @staticmethod
    def _http_error(status: int) -> ImageProviderError:
        if status in {401, 403}:
            return ImageProviderError(
                "image_api_auth_failed",
                "图片服务凭据无效或当前账号没有模型权限，请检查本机 Key。",
                retryable=False,
                http_status=503,
                details={"upstream_status": status},
            )
        if status == 402:
            return ImageProviderError(
                "image_api_quota_exhausted",
                "图片服务当前额度不足，仍可跳过图片或上传替换。",
                retryable=False,
                http_status=503,
                details={"upstream_status": status},
            )
        if status == 429:
            return ImageProviderError(
                "image_api_rate_limited",
                "图片服务请求过于频繁，自动重试仍未成功，请稍后再试。",
                retryable=True,
                http_status=503,
                details={"upstream_status": status},
            )
        if status in {408, 504}:
            return ImageProviderError(
                "image_api_timeout",
                "图片服务生成超时，自动重试仍未成功，可稍后重试或跳过。",
                retryable=True,
                http_status=504,
                details={"upstream_status": status},
            )
        if status >= 500:
            return ImageProviderError(
                "image_api_unavailable",
                "图片服务暂时不可用，自动重试仍未成功。",
                retryable=True,
                http_status=503,
                details={"upstream_status": status},
            )
        return ImageProviderError(
            "image_api_request_rejected",
            "图片服务拒绝了本次请求，请检查完整 Endpoint、模型和图片清晰度配置。",
            retryable=False,
            http_status=502,
            details={"upstream_status": status},
        )

    def _read_with_retry(self, request: urllib.request.Request, *, max_bytes: int) -> tuple[bytes, str]:
        last_error: ImageProviderError | None = None
        for attempt in range(self.max_attempts):
            try:
                with self._urlopen(request, timeout=self.timeout_seconds) as response:
                    content = response.read(max_bytes + 1)
                    if len(content) > max_bytes:
                        raise ImageProviderError(
                            "image_api_response_too_large",
                            "图片服务返回内容超过安全大小限制。",
                            retryable=False,
                            http_status=502,
                        )
                    return content, response.headers.get("Content-Type", "")
            except urllib.error.HTTPError as error:
                last_error = self._http_error(error.code)
            except (urllib.error.URLError, TimeoutError, socket.timeout):
                last_error = ImageProviderError(
                    "image_api_network_error",
                    "图片服务网络连接失败，自动重试仍未成功。",
                    retryable=True,
                    http_status=503,
                )
            if not last_error.retryable or attempt + 1 >= self.max_attempts:
                raise last_error
            self._sleep(self.retry_delay_seconds)
        raise last_error or RuntimeError("unreachable")

    def _validate_image_url(self, image_url: str) -> None:
        parsed = urlparse(image_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ImageProviderError(
                "image_api_url_invalid",
                "图片服务返回的图片地址不符合 HTTPS 安全要求。",
                retryable=False,
                http_status=502,
            )
        try:
            addresses = self._resolve_host(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
        except OSError as error:
            raise ImageProviderError(
                "image_api_host_unresolved",
                "图片服务返回的图片地址暂时无法解析。",
                retryable=True,
                http_status=502,
            ) from error
        try:
            ipaddress.ip_address(parsed.hostname)
            hostname_is_ip_literal = True
        except ValueError:
            hostname_is_ip_literal = False
        proxy_fake_ip_network = ipaddress.ip_network("198.18.0.0/15")
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            # Some desktop proxy/TUN clients map public hostnames to RFC 2544
            # benchmarking addresses. Permit only that exact range and only
            # when a provider returned a hostname, never an IP literal. RFC1918,
            # loopback, link-local and all other non-public ranges stay blocked.
            if ip in proxy_fake_ip_network and not hostname_is_ip_literal:
                continue
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise ImageProviderError(
                    "image_api_url_blocked",
                    "图片服务返回了不允许访问的内部图片地址。",
                    retryable=False,
                    http_status=502,
                )

    @staticmethod
    def _inspect_image(
        content: bytes,
        expected_ratio: str,
        *,
        upstream_content_type: str = "",
    ) -> tuple[str, str, int, int, bool]:
        try:
            with Image.open(BytesIO(content)) as image:
                image.verify()
            with Image.open(BytesIO(content)) as image:
                width, height = image.size
                image_format = (image.format or "").upper()
        except (UnidentifiedImageError, OSError) as error:
            normalized_content_type = upstream_content_type.split(";", 1)[0].strip().lower()
            returned_non_image = bool(normalized_content_type) and not normalized_content_type.startswith("image/")
            raise ImageProviderError(
                "image_api_invalid_image",
                (
                    "图片服务这次返回了网页或文本内容，而不是图片。请重试，"
                    "若持续出现可上传替换或切换图片服务。"
                    if returned_non_image
                    else "图片服务这次没有返回可用图片，请重试，若持续出现可上传替换或切换图片服务。"
                ),
                retryable=True,
                http_status=502,
                details={
                    "upstream_content_type": normalized_content_type or "unknown",
                    "response_bytes": len(content),
                    "response_sha256_prefix": hashlib.sha256(content).hexdigest()[:12],
                },
            ) from error
        format_map = {
            "PNG": ("image/png", ".png"),
            "JPEG": ("image/jpeg", ".jpg"),
            "WEBP": ("image/webp", ".webp"),
        }
        if image_format not in format_map:
            raise ImageProviderError(
                "image_api_unsupported_image",
                "图片服务返回了当前不支持的图片格式。",
                retryable=False,
                http_status=502,
            )
        left, right = map(int, expected_ratio.split(":"))
        expected = left / right
        ratio_valid = abs(width / height - expected) / expected <= 0.08
        content_type, extension = format_map[image_format]
        return content_type, extension, width, height, ratio_valid

    def _download_ready_image(
        self,
        request: urllib.request.Request,
        *,
        expected_ratio: str,
    ) -> tuple[bytes, str, int, int, bool, str]:
        """Wait briefly for provider-hosted image URLs to become readable.

        Some relay/free-tier providers return the final URL before the object is
        available on storage.  In that short window the URL may answer with an
        empty body or a placeholder document even though generation itself was
        reported as successful.  Retrying the same URL is cheaper than issuing
        another generation request and keeps the UI's single-click contract.
        """
        last_error: ImageProviderError | None = None
        for attempt in range(IMAGE_URL_READY_ATTEMPTS):
            content, upstream_content_type = self._read_with_retry(
                request,
                max_bytes=MAX_IMAGE_BYTES,
            )
            try:
                content_type, _, width, height, ratio_valid = self._inspect_image(
                    content,
                    expected_ratio,
                    upstream_content_type=upstream_content_type,
                )
                return content, content_type, width, height, ratio_valid, upstream_content_type
            except ImageProviderError as error:
                last_error = error
                if (
                    error.code != "image_api_invalid_image"
                    or not error.retryable
                    or attempt + 1 >= IMAGE_URL_READY_ATTEMPTS
                ):
                    error.details["download_attempts"] = attempt + 1
                    raise
                self._sleep(IMAGE_URL_READY_DELAY_SECONDS * (attempt + 1))
        raise last_error or RuntimeError("unreachable")

    @staticmethod
    def _crop_to_ratio(content: bytes, expected_ratio: str) -> bytes:
        left, right = map(int, expected_ratio.split(":"))
        target_ratio = left / right
        with Image.open(BytesIO(content)) as source:
            width, height = source.size
            if width / height > target_ratio:
                target_size = (round(height * target_ratio), height)
            else:
                target_size = (width, round(width / target_ratio))
            fitted = ImageOps.fit(source.convert("RGB"), target_size, method=Image.Resampling.LANCZOS)
            buffer = BytesIO()
            fitted.save(buffer, format="PNG", optimize=True)
            return buffer.getvalue()

    def generate(self, *, prompt: str, aspect_ratio: str, candidate_index: int) -> GeneratedImage:
        del candidate_index
        if not self.configured:
            raise ImageProviderError(
                "image_api_not_configured",
                "本机尚未配置当前 Images API 的 Key，请先在本地设置页填写。",
                retryable=False,
                http_status=503,
            )
        validate_provider_prompt(prompt)
        payload = self._payload(prompt=prompt, aspect_ratio=aspect_ratio)
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        started = time.perf_counter()
        response_bytes, _ = self._read_with_retry(request, max_bytes=MAX_JSON_BYTES)
        try:
            response_payload = json.loads(response_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ImageProviderError(
                "image_api_invalid_response",
                "图片服务返回了无法解析的响应。",
                retryable=False,
                http_status=502,
            ) from error
        image_url, encoded_image = self._response_image(response_payload)
        upstream_content_type = ""
        downloaded_from_url = False
        # Several OpenAI-compatible relays (including Agnes) return both
        # fields, with ``b64_json`` present as an empty string and the actual
        # image available through ``url``.  Treat an empty string as absent;
        # otherwise the URL branch is skipped and the later image metadata is
        # never initialized correctly.
        if isinstance(encoded_image, str) and encoded_image.strip():
            try:
                content = base64.b64decode(encoded_image, validate=True)
            except (ValueError, binascii.Error) as error:
                raise ImageProviderError(
                    "image_api_invalid_base64",
                    "图片服务返回了无法解析的 Base64 图片。",
                    retryable=False,
                    http_status=502,
                ) from error
        elif isinstance(image_url, str) and image_url.strip():
            downloaded_from_url = True
            self._validate_image_url(image_url)
            download_request = urllib.request.Request(
                image_url,
                headers={"Accept": "image/png,image/jpeg,image/webp"},
                method="GET",
            )
            download_request.add_header(
                "User-Agent",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) WechatVisualDirector/0.1",
            )
            (
                content,
                content_type,
                width,
                height,
                ratio_valid,
                upstream_content_type,
            ) = self._download_ready_image(
                download_request,
                expected_ratio=aspect_ratio,
            )
        else:
            raise ImageProviderError(
                "image_api_missing_image",
                "图片服务返回成功，但没有提供 URL 或 Base64 图片。",
                retryable=False,
                http_status=502,
            )
        if not downloaded_from_url:
            content_type, _, width, height, ratio_valid = self._inspect_image(
                content,
                aspect_ratio,
                upstream_content_type=upstream_content_type,
            )
        # Covers, including non-native sizes, are contained exactly once by
        # the shared master fitter. Do not cut off the sides here first.
        if not ratio_valid and aspect_ratio != COVER_MASTER_RATIO:
            content = self._crop_to_ratio(content, aspect_ratio)
            content_type, _, width, height, ratio_valid = self._inspect_image(content, aspect_ratio)
        latency_ms = max(1, round((time.perf_counter() - started) * 1000))
        return GeneratedImage(
            provider=self.provider,
            model=self.model,
            prompt=prompt,
            content=content,
            content_type=content_type,
            width=width,
            height=height,
            latency_ms=latency_ms,
            machine_checks={
                "file_valid": True,
                "ratio_valid": ratio_valid,
                "qr_risk": "unknown",
                "text_risk": "unknown",
                "logo_risk": "unknown",
                "person_risk": "unknown",
            },
        )


class GeminiImageProvider(ImagesApiProvider):
    """Native Gemini Interactions adapter for Nano Banana image models."""

    provider = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        endpoint: str = DEFAULT_GEMINI_IMAGE_ENDPOINT,
        model: str = DEFAULT_GEMINI_IMAGE_MODEL,
        size: str = "1K",
        **kwargs: Any,
    ) -> None:
        requested_size = size.strip().upper()
        super().__init__(
            api_key=api_key,
            endpoint=endpoint,
            model=model,
            protocol="openai",
            size=requested_size if requested_size in {"1K", "2K"} else "1K",
            **kwargs,
        )
        self.size = requested_size
        if self.size not in {"0.5K", "1K", "2K", "4K"}:
            raise ValueError("Gemini image size 只允许 0.5K、1K、2K 或 4K")

    def _payload(self, *, prompt: str, aspect_ratio: str) -> dict[str, Any]:
        if aspect_ratio not in GENERATION_RATIOS:
            raise ImageProviderError(
                "unsupported_image_ratio",
                "正文生图使用 4:3 或 16:9，封面母图使用 5:4。",
                retryable=False,
                http_status=422,
            )
        wire_ratio = aspect_ratio
        if aspect_ratio == COVER_MASTER_RATIO and (
            urlparse(self.endpoint).hostname != "generativelanguage.googleapis.com"
            or self.model not in {"gemini-3.1-flash-image", "gemini-3.1-flash-image-preview",
                                  "gemini-3-pro-image-preview", "gemini-2.5-flash-image"}
        ):
            wire_ratio = "4:3"
        return {
            "model": self.model,
            "input": [{"type": "text", "text": prompt}],
            "response_format": {
                "type": "image",
                "mime_type": "image/png",
                "aspect_ratio": wire_ratio,
                "image_size": self.size,
            },
        }

    def generate(self, *, prompt: str, aspect_ratio: str, candidate_index: int) -> GeneratedImage:
        del candidate_index
        if not self.configured:
            raise ImageProviderError(
                "gemini_not_configured",
                "本机尚未配置 Gemini API Key，请先在本地设置页填写。",
                retryable=False,
                http_status=503,
            )
        validate_provider_prompt(prompt)
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(self._payload(prompt=prompt, aspect_ratio=aspect_ratio), ensure_ascii=False).encode("utf-8"),
            headers={
                "X-Goog-Api-Key": self.api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        started = time.perf_counter()
        response_bytes, _ = self._read_with_retry(request, max_bytes=MAX_JSON_BYTES)
        try:
            response_payload = json.loads(response_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ImageProviderError(
                "gemini_invalid_response",
                "Gemini 返回了无法解析的响应。",
                retryable=False,
                http_status=502,
            ) from error

        output_image = response_payload.get("output_image") if isinstance(response_payload, dict) else None
        encoded_image = output_image.get("data") if isinstance(output_image, dict) else None
        if not isinstance(encoded_image, str):
            outputs = response_payload.get("outputs") if isinstance(response_payload, dict) else None
            for item in outputs if isinstance(outputs, list) else []:
                candidate = item.get("data") if isinstance(item, dict) else None
                if isinstance(candidate, str):
                    encoded_image = candidate
                    break
        if not isinstance(encoded_image, str):
            raise ImageProviderError(
                "gemini_missing_image",
                "Gemini 返回成功，但响应中没有图片数据。",
                retryable=False,
                http_status=502,
            )
        try:
            content = base64.b64decode(encoded_image, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ImageProviderError(
                "gemini_invalid_base64",
                "Gemini 返回了无法解析的 Base64 图片。",
                retryable=False,
                http_status=502,
            ) from error
        content_type, _, width, height, ratio_valid = self._inspect_image(content, aspect_ratio)
        if not ratio_valid and aspect_ratio != COVER_MASTER_RATIO:
            content = self._crop_to_ratio(content, aspect_ratio)
            content_type, _, width, height, ratio_valid = self._inspect_image(content, aspect_ratio)
        latency_ms = max(1, round((time.perf_counter() - started) * 1000))
        return GeneratedImage(
            provider=self.provider,
            model=self.model,
            prompt=prompt,
            content=content,
            content_type=content_type,
            width=width,
            height=height,
            latency_ms=latency_ms,
            machine_checks={
                "file_valid": True,
                "ratio_valid": ratio_valid,
                "qr_risk": "unknown",
                "text_risk": "unknown",
                "logo_risk": "unknown",
                "person_risk": "unknown",
            },
        )


# Backwards-compatible import for older integrations and persisted tests.
AgnesImageProvider = ImagesApiProvider


def create_image_provider_from_env(environ: dict[str, str] | None = None) -> ImageProvider:
    values = environ if environ is not None else os.environ
    mode = (values.get("VISUAL_DIRECTOR_IMAGE_PROVIDER") or "").strip().lower() or "manual"
    if mode == "manual":
        return ManualImageProvider()
    if mode == "mock":
        return MockImageProvider()
    legacy_agnes = mode == "agnes"
    if mode not in {"images_api", "gemini", "agnes"}:
        raise ValueError("VISUAL_DIRECTOR_IMAGE_PROVIDER 只允许 manual、mock、images_api 或 gemini")
    try:
        timeout_seconds = int(
            values.get("IMAGE_API_TIMEOUT_SECONDS")
            or values.get("AGNES_IMAGE_TIMEOUT_SECONDS")
            or "180"
        )
        retry_delay_seconds = float(
            values.get("IMAGE_API_RETRY_DELAY_SECONDS")
            or values.get("AGNES_IMAGE_RETRY_DELAY_SECONDS")
            or "1"
        )
    except ValueError as error:
        raise ValueError("图片服务 timeout 和 retry delay 必须是数字") from error
    if mode == "gemini":
        return GeminiImageProvider(
            api_key=values.get("GEMINI_API_KEY", ""),
            endpoint=values.get("GEMINI_IMAGE_ENDPOINT", DEFAULT_GEMINI_IMAGE_ENDPOINT),
            model=values.get("GEMINI_IMAGE_MODEL", DEFAULT_GEMINI_IMAGE_MODEL),
            size=values.get("GEMINI_IMAGE_SIZE", "1K"),
            timeout_seconds=timeout_seconds,
            retry_delay_seconds=retry_delay_seconds,
        )
    image_api_key = (
        values.get("IMAGE_API_KEY", "")
        if "IMAGE_API_KEY" in values
        else values.get("AGNES_API_KEY", "")
    )
    configured_resolution = (
        values.get("IMAGE_API_RESOLUTION")
        or values.get("IMAGE_API_SIZE")
        or values.get("AGNES_IMAGE_SIZE")
        or "1K"
    ).strip().upper()
    if configured_resolution not in {"AUTO", "1K", "2K"}:
        configured_resolution = "1K"
    return ImagesApiProvider(
        api_key=image_api_key,
        endpoint=(
            values.get("IMAGE_API_ENDPOINT")
            or values.get("AGNES_IMAGE_ENDPOINT")
            or (DEFAULT_AGNES_ENDPOINT if legacy_agnes else DEFAULT_IMAGES_API_ENDPOINT)
        ),
        model=(
            values.get("IMAGE_API_MODEL")
            or values.get("AGNES_IMAGE_MODEL")
            or (DEFAULT_AGNES_MODEL if legacy_agnes else DEFAULT_IMAGES_API_MODEL)
        ),
        protocol=(
            values.get("IMAGE_API_ADAPTER")
            or ("extended" if legacy_agnes else DEFAULT_IMAGES_API_PROTOCOL)
        ),
        size=configured_resolution,
        timeout_seconds=timeout_seconds,
        retry_delay_seconds=retry_delay_seconds,
    )

export type TaskStatus =
  | "created"
  | "analyzing"
  | "plans_ready"
  | "plan_selected"
  | "publication_frozen"
  | "mock_draft_created"
  | "mock_draft_failed"
  | "mock_draft_unknown"
  | "wechat_draft_syncing"
  | "wechat_draft_created"
  | "wechat_draft_failed"
  | "wechat_draft_unknown"
  | "failed";

export type Task = {
  id: string;
  account_id: string;
  title: string;
  article_type: string | null;
  status: TaskStatus;
  history_window: number;
  brand_profile_version: string;
  fixed_footer_asset_version: string;
  selected_plan_id: string | null;
  active_publication_revision_id: string | null;
  publication_mode: "local" | "mock";
  publication_draft_metadata: PublicationMetadata;
  version: number;
  created_at: string;
  updated_at: string;
};

export type TaskPage = {
  schema_version: "article_task_page.v0.1";
  items: Task[];
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
  has_previous: boolean;
  has_next: boolean;
};

export type ThemeComponentSpecimen = {
  component_type: string;
  label: string;
  variant: string;
  variant_label: string;
  status: "wechat_verified" | "wechat_candidate" | string;
  purpose: string;
  use_when: string;
  html: string;
};

export type ThemeRhythmPrimitive = {
  role: "section_heading" | "subheading" | "inline_emphasis" | "image_caption" | "divider" | "closing_cta";
  label: string;
  html: string;
  production_status: "production";
  production_trigger: string;
};

export type ThemeLayoutCoverage = {
  status: "complete" | "partial" | "inherited";
  covered_count: number;
  total_count: number;
  covered_roles: string[];
  missing_roles: string[];
  scope: "layout_declarations_only";
};

export type ThemeGalleryItem = {
  availability?: "unavailable";
  diagnostic?: { code: string; message: string };
  id: string;
  label: string;
  english: string;
  description: string;
  ideal_for: string[];
  personality: string[];
  palette: string[];
  status: string;
  source: "official" | "custom";
  theme_group?: string;
  theme_group_order?: number;
  base_theme: string;
  pack_version?: string;
  revision?: string | null;
  undo_token?: string | null;
  wechat_acceptance?: {
    status: "owner_reported_pass";
    paths: Array<"clipboard" | "api_draft">;
    scope: "acceptance_fixture_saved_roundtrip";
  };
  delivery_report?: {
    coverage?: ThemeLayoutCoverage;
    local_delivery: "blocking" | "review_required" | "static_pass" | "not_checked";
    wechat_saved_roundtrip: "not_verified";
    installation_warnings?: string[];
    capabilities: Record<string, string[]>;
    rehearsal: { status: "pass" | "blocking" | "not_applicable"; production?: { status: string; checked_roles: string[] } };
    design_review?: { status: string; unchanged_template_roles: string[] };
    findings: { code: string; role: string; path: string; message: string }[];
  } | null;
  author?: string;
  core_component_count: number;
  semantic_component_count: number;
  configuration: {
    heading_variant: string;
    quote_variant: string;
    list_variant: string;
    palette: Record<string, string>;
  };
  components: ThemeComponentSpecimen[];
  rhythm_primitives: ThemeRhythmPrimitive[];
  foundation_specimens?: Array<Omit<ThemeRhythmPrimitive, "role"> & { role: string }>;
  article_preview_html?: string;
  full_preview_html: string;
};

export type ThemeGallerySummary = Pick<ThemeGalleryItem, "id" | "label" | "english" | "description" | "ideal_for" | "palette" | "source" | "theme_group" | "theme_group_order" | "semantic_component_count" | "diagnostic" | "availability" | "delivery_report">
  & Partial<Pick<ThemeGalleryItem, "foundation_specimens" | "rhythm_primitives" | "pack_version" | "revision" | "undo_token" | "wechat_acceptance">> & { foundation_count?: number };

export type ThemeImportConflict = {
  current: Pick<ThemePackManifest, "id" | "name" | "version" | "palette" | "description">;
  incoming: ThemeImportConflict["current"];
  changed_fields: string[];
  token: string;
};

export type ThemeImportResult = {
  manifest: ThemePackManifest;
  delivery_report: ThemeGalleryItem["delivery_report"];
  outcome: "installed" | "unchanged" | "saved_as" | "replaced" | "restored";
  undo_token?: string;
};

export type ThemePackManifest = {
  schema_version: "visual_director.theme_pack.v1";
  id: string;
  name: string;
  english: string;
  description: string;
  version: string;
  author: string;
  base_theme: string;
  ideal_for: string[];
  personality: string[];
  palette: Record<string, string>;
  visual_dna: Record<string, number>;
  material_tags: string[];
  tone: string[];
  style_recipe?: {
    hero: string;
    heading: string;
    list: string;
    quote: string;
    table: string;
    divider: string;
    inline_emphasis: string;
    image_frame: string;
    component: string;
  };
  design_system?: {
    composition: "arched_editorial" | "offset_journal" | "modular_exhibit" | "ribbon_story" | "medallion_archive" | "woven_catalog";
    motifs: Array<"botanical_vine" | "honeycomb" | "celestial_orbit" | "paper_cut" | "wave_ripple" | "architectural_grid" | "none">;
    frame: "arched" | "double_rule" | "offset_shadow" | "stitched" | "bracketed" | "open_corner";
    marker: "seed" | "medallion" | "ticket" | "coordinate" | "petal" | "bar";
    surface: "quiet" | "tinted" | "layered" | "alternating";
    rhythm: { density: "airy" | "balanced" | "compact"; section_gap: number; component_gap: number; inset: number };
    typography: { heading_scale: number; body_scale: number; letter_spacing: "tight" | "normal" | "relaxed"; heading_weight: number };
    ornament: { density: number; border_width: number; corner_radius: number };
  };
  component_contract: {
    mode: "inherit";
    coverage: string[];
    edit_contract: "semantic_dom_v1";
  };
};

export type PublicationMetadata = {
  author: string;
  digest: string;
  content_source_url: string;
  show_cover_pic: boolean;
};

export type EditableContentValue = string | string[] | string[][];

export type ContentEditorBlock = {
  block_id: string;
  type:
    | "heading"
    | "paragraph"
    | "quote"
    | "source"
    | "ordered_list"
    | "unordered_list"
    | "reference_list"
    | "table";
  level: number | null;
  content: EditableContentValue;
};

export type DeliveryGuard = {
  task_id: string;
  plan_id: string;
  plan_revision: number;
  content_revision: number;
  body_hash: string;
  cover_hash: string;
};

export type LightEdit = {
  id: string;
  block_id: string;
  original: string;
  replacement: string;
  status: "active" | "manual" | "restored";
};

export type ContentEditorDocument = {
  schema_version: "content_editor_document.v0.1";
  task_id: string;
  plan_id: string;
  revision: number;
  title: string;
  preview_url: string;
  delivery_guard: DeliveryGuard;
  blocks: ContentEditorBlock[];
  light_edits?: LightEdit[];
  saved_at?: string;
};

export type ProgressStep = {
  key: string;
  label: string;
  status: "pending" | "running" | "succeeded" | "failed";
  message: string | null;
};

export type PreflightResolutionPolicy =
  | "ACKNOWLEDGE"
  | "EDIT_SOURCE"
  | "REPLACE_ASSET"
  | "HARD_BLOCK";

export type PreflightFinding = {
  code: string;
  message: string;
  resolution_policy: PreflightResolutionPolicy;
  planning_blocking: boolean;
  draft_blocking: boolean;
  block_id: string | null;
  details: Record<string, unknown> | null;
  resolved_at?: string;
  resolved_by?: "operator" | "product_owner";
  resolution_action?: "ACKNOWLEDGE" | "REPLACE_ASSET";
  resolution_evidence?: {
    asset_id: string;
    asset_role: "cover" | "body_image";
    content_url: string;
    content_type: "image/png" | "image/jpeg" | "image/webp" | "image/gif";
    output_sha256: string;
    width: number;
    height: number;
  };
};

export type PreflightReport = {
  schema_version: string;
  ruleset_version: string;
  status: "PASS" | "REVIEW" | "BLOCK";
  source_hash: string;
  normalized_hash: string;
  canonical_title: string | null;
  title_source: string | null;
  auto_repairs: Array<{ code: string; message: string; before: string | null; after: string | null }>;
  findings: PreflightFinding[];
  quality_dimensions: Record<string, "pass" | "warning" | "blocking">;
  planning_allowed: boolean;
  draft_creation_allowed: boolean;
};

export type VideoPoster = {
  block_id: string;
  source_index: number;
  caption: string;
  content_url: string | null;
};

export type TaskDetail = {
  video_posters?: VideoPoster[];
  review_path: string | null;
  task: Task;
  delivery_guard: DeliveryGuard | null;
  progress: ProgressStep[];
  input_summary: {
    title_source: string;
    section_count: number;
    image_reference_count: number;
    warnings: Array<{ code: string; message: string }>;
    preflight_report?: PreflightReport;
  };
  available_actions: string[];
  last_error: { message: string } | null;
};

export type VisualPlan = {
  render_refresh_available?: boolean;
  id: string;
  plan_index: number;
  plan_name: string;
  recommendation: "recommended" | "alternative";
  style_mode: string;
  visual_system?:
    | "light_reading"
    | "editorial_contrast"
    | "warm_humanist"
    | "structured_grid"
    | "youth_campus"
    | "future_tech";
  structure_fingerprint?: string;
  visual_system_metadata?: {
    visual_system: string;
    label: string;
    description: string;
    recent_use_count: number;
    previous_visual_system: string | null;
    recommended_visual_system: string;
    recommended_by_history: boolean;
    switch_requires_planner_call: false;
    shared_structure: true;
    available_visual_systems: Array<{
      value: string;
      label: string;
      theme_group?: string;
      theme_group_order?: number;
      layout_coverage?: ThemeLayoutCoverage;
      description: string;
      recent_use_count: number;
    }>;
  };
  planner_metadata?: {
    mode: "rule" | "intelligent" | "host_agent";
    provider: string;
    model: string;
    planner_call_count: number;
    fallback_used: boolean;
    fallback_reason?: string | null;
    repair_count?: number;
    input_tokens?: number;
    output_tokens?: number;
    normalization_count?: number;
    normalization_adjustments?: Array<Record<string, string>>;
    provider_error_code?: string | null;
  };
  component_diagnostics?: {
    source_block_count: number;
    source_block_types: Record<string, number>;
    eligible_candidate_count: number;
    eligible_component_types: string[];
    eligible_component_type_counts: Record<string, number>;
    candidate_anchors: Array<{
      component_type: string;
      anchor_block_id: string;
      consume_block_ids: string[];
    }>;
    requested_component_count?: number | null;
    selected_component_count: number;
    selected_component_types: string[];
    coverage_target?: number;
    coverage_added_count?: number;
    compiler_adjustments: Array<Record<string, string>>;
  };
  summary: string;
  difference_from_recent: string[];
  structural_differences: string[];
  component_usage: Record<string, number>;
  preview_artifact_id: string;
  preview_content_hash: string;
  preview_url: string;
  revision: number;
  undo_stack: number[];
  can_undo_theme?: boolean;
  component_library_version: string;
  slots: ComponentSlot[];
  image_slots: ImageSlotPlan[];
  image_art_direction?: {
    schema_version: "article_image_art_direction.v0.1";
    visual_dna_schema_version: "visual_dna.v0.1";
    visual_system: string;
    article_type: string;
    style_family: string; // Server image-style registry ID
    style_variant?: string;
    palette_family: string;
    palette_variant: string;
    palette_roles: string[];
    surface_treatment: string;
    edge_treatment: string;
    composition_family: string;
    scene_family: string;
    visual_dna: Record<string, number>;
    score: number;
    score_breakdown: Record<string, number>;
  };
};

export type ImagePurpose = "atmosphere" | "structured_infographic";

export type ImageSlotPlan = {
  image_slot_id: string;
  anchor_block_id: string;
  source_block_ids: string[];
  placement: "after_anchor";
  purpose: ImagePurpose;
  required: false;
  reason: string;
  aspect_ratio: "4:3" | "16:9";
  visual_intent: {
    subject: string;
    visual_role: "explain_sequence" | "compare_options" | "show_evolution" | "explain_framework" | "establish_context" | "create_emotional_pause";
    learning_objective: string;
    fact_anchors: string[];
    layout_family: "semantic_scene" | "linear_progression" | "binary_comparison" | "comparison_matrix" | "hierarchical_layers" | "hub_spoke" | "structural_breakdown" | "timeline" | "pathway";
    composition: "branching" | "layered" | "wide_scene" | "centered";
    style_family: string;
    style_treatment: string;
    palette_role: "plan_palette";
    palette_roles?: string[];
    palette_intent: string[];
    tone?: string[];
    negative_space: "none" | "lower_right" | "lower_third";
    visual_grammar?: {
      grammar_version: "infographic_visual_grammar.v0.1" | "infographic_visual_grammar.v0.2";
      scene_metaphor: string;
      spatial_zones: string[];
      node_visuals: string[];
      connector_language: string;
      label_budget: number;
      display_labels: string[];
      decorative_motifs: string[];
      text_mode: "label_only" | "verbatim_full_copy";
      title_mode?: "semantic_suffix" | "none";
      content_occupancy?: "dense_70_85";
      edge_treatment?: string;
    };
    intent_version: "image_visual_intent.v2" | "image_visual_intent.v3" | "image_visual_intent.v4";
    article_type: "data_policy" | "tutorial_steps" | "viewpoint_trend" | "lively_growth";
    article_art_direction?: VisualPlan["image_art_direction"];
  };
};

export type ImageCandidate = {
  source_status?: "current" | "source_changed";
  id: string;
  image_slot_id: string;
  candidate_index: number;
  provider: "mock" | "images_api" | "gemini" | "manual_upload" | "deterministic_fallback" | "host_agent" | "agnes";
  model: string;
  provider_prompt: string;
  status: "generated";
  content_url: string;
  raw_content_url?: string | null;
  width: number;
  height: number;
  latency_ms: number;
  human_decision: "pending" | "accepted" | "rejected";
  machine_checks: {
    file_valid: boolean;
    ratio_valid: boolean;
    qr_risk: string;
    text_risk: string;
    logo_risk: string;
    person_risk: string;
    generation_mode?: "semantic_illustration" | "model_end_to_end_infographic";
    locked_copy?: string[];
    text_consistency?: {
      status: "passed" | "failed" | "human_required" | "not_applicable";
      engine?: string;
      expected_count?: number;
      matched_count?: number;
      human_confirmation_required: boolean;
      reason?: string | null;
    };
    art_direction_snapshot?: {
      schema_version: "image_art_direction_snapshot.v0.1" | "image_art_direction_snapshot.v0.2";
      visual_system: string;
      plan_revision: number;
      style_family: string;
      style_variant?: string;
      style_treatment: string;
      palette_family: string;
      palette_roles: string[];
      surface_treatment: string;
      palette_variant?: string | null;
      composition_family?: string | null;
      edge_treatment?: string | null;
      scene_family?: string | null;
      visual_dna?: Record<string, number>;
      score?: number | null;
      score_breakdown?: Record<string, number>;
    };
  };
  theme_compatibility?: {
    level: "compatible" | "partial" | "incompatible" | "unknown";
    generated_visual_system: string | null;
    target_visual_system: string;
    message: string;
    score?: number | null;
  };
};

export type ImageSlotState = {
  image_slot_id: string;
  status: "planned" | "generated" | "accepted" | "replaced" | "skipped" | "failed";
  image_revision: number;
  selected_candidate_id: string | null;
  decision: "pending" | "accepted" | "replaced" | "skipped";
  last_error: {
    code: string;
    message: string;
    retryable: boolean;
  } | null;
  candidates: ImageCandidate[];
};

export type ImageSlotReview = ImageSlotPlan & {
  source_status?: "current" | "source_changed";
  current_source_fingerprint?: string;
  state: ImageSlotState;
};

export type ImageSlotList = {
  content_revision?: number;
  task_id: string;
  plan_id: string;
  provider_mode: ImageProviderMode;
  real_generation_available: boolean;
  visual_system?: string;
  items: ImageSlotReview[];
};

export type CoverCandidate = {
  id: string;
  candidate_index: number;
  source_type: "ai_generated" | "host_generated" | "accepted_body_image" | "controlled_source_image" | "theme_fallback" | "custom_crop";
  cover_concept_status?: "current" | "previous" | "source_changed" | "unknown" | null;
  cover_theme_mismatch?: boolean;
  source_resource_id: string | null;
  provider: string;
  model: string;
  content_url: string;
  output_sha256: string;
  width: 1080;
  height: 864;
  latency_ms: number;
  machine_checks: {
    file_valid: boolean;
    ratio_valid: boolean;
    text_risk?: string;
    text_absence?: {
      status: "passed" | "failed" | "human_required";
      engine: string;
      detected_character_count: number;
      human_confirmation_required: boolean;
      reason?: string | null;
    };
    [key: string]: unknown;
  };
  selected: boolean;
};

export type CoverReuseSource = {
  source_type: "accepted_body_image" | "controlled_source_image";
  source_id: string;
  label: string;
  content_url: string;
  is_gif?: boolean;
};

export type CoverWorkspace = {
  task_id: string;
  plan_id: string;
  provider_mode: ImageProviderMode;
  real_generation_available: boolean;
  cover_source_status?: "current" | "source_changed";
  cover_brief: {
    title: string;
    article_type: string;
    audience: string[];
    reader_task: string;
    narrative: string;
    scene_anchor: string;
    visual_system: string;
    output_size: "1080x864";
    text_policy: "image_only";
    recommended_source: "reuse_body_image" | "ai_generated";
  };
  selected_cover: {
    id: string;
    content_url: string;
    output_sha256: string;
    width: number;
    height: number;
  } | null;
  candidates: CoverCandidate[];
  reuse_sources: CoverReuseSource[];
};

export type VariantOption = {
  value: string;
  label: string;
  kind: "primary" | "alternate" | "fallback";
  marker: "A" | "B" | "C" | "D" | "E";
  status: "wechat_verified" | "wechat_candidate" | "product_approved";
};

export type ComponentSlot = {
  slot_id: string;
  anchor_block_id: string;
  consume_block_ids: string[];
  semantic_role: string;
  component_type: string;
  component_label: string;
  variant: string;
  fallback_variant: string;
  emphasis: "primary" | "secondary" | "subtle";
  selection_reason: string;
  variant_options: VariantOption[];
  history_evidence: {
    recent_use_count: number;
    penalty_applied: boolean;
    component_use_count: number;
    selected_variant: string | null;
    avoided_variant: string | null;
  };
};

export type PlanList = {
  task_id: string;
  selected_plan_id: string | null;
  plans: VisualPlan[];
  comparison: {
    structural_difference_count: number;
    shared_structure?: boolean;
    mode?: "single_recommendation";
    summary: string;
  };
};

export type PublicationBlocker = {
  code: string;
  message: string;
  resource_type: string;
  resource_id: string | null;
  action: string;
};

export type PublicationReadiness = {
  task_id: string;
  ready: boolean;
  publication_mode: "local" | "mock";
  suggested_draft_slot: string;
  blockers: PublicationBlocker[];
  checks: Record<string, "pass" | "pending" | "blocking">;
};

export type PublicationRevision = {
  video_posters?: VideoPoster[];
  id: string;
  task_id: string;
  revision_number: number;
  lifecycle_status: "active" | "superseded";
  plan_id: string;
  plan_revision: number;
  title: string;
  metadata: PublicationMetadata & { title: string };
  asset_summary: {
    cover_count: number;
    source_image_count: number;
    planned_image_count: number;
    body_gif_count?: number;
    brand_asset_count: number;
  };
  preflight_status: string;
  compatibility_status: "pass" | "blocking";
  frozen_html_hash: string;
  structure_hash: string;
  asset_manifest_hash: string;
  frozen_by: string;
  frozen_at: string;
  preview_url: string;
  is_mock: boolean;
  suggested_draft_slot: string;
};

export type DraftOperationStep = {
  id: string;
  step_key: string;
  sequence_no: number;
  status: "pending" | "running" | "succeeded" | "failed" | "unknown";
  version: number;
  attempt_count: number;
  output: Record<string, unknown> | null;
  last_error: { code: string; message: string; retryable: boolean } | null;
};

export type DraftOperation = {
  id: string;
  task_id: string;
  revision_id: string;
  draft_slot: string;
  provider: "mock" | "wechat_api";
  status: "pending" | "running" | "succeeded" | "failed" | "unknown" | "superseded";
  version: number;
  simulation_mode: "success" | "fail_once" | "unknown" | "real";
  media_id: string | null;
  is_mock: boolean;
  confirmed_by: string;
  confirmed_at: string;
  last_error: { code: string; message: string; retryable: boolean } | null;
  steps: DraftOperationStep[];
};

export type WechatPublisherStatus = {
  schema_version: "publisher_status.v0.3";
  provider: "wechat_api";
  transport: "built_in";
  credentials_configured: boolean;
  credential_source: "process_environment" | "local_env_file" | "missing";
  ready: boolean;
  warnings: string[];
};

export type ImageProviderMode = "manual" | "mock" | "images_api";

export type ImageProviderSettings = {
  schema_version: "image_provider_settings.v0.3";
  mode: ImageProviderMode;
  active_provider: ImageProviderMode;
  active_model: string;
  real_generation_available: boolean;
  api_key_configured: boolean;
  credential_source: "process_environment" | "local_env_file" | "missing";
  managed_by_environment: boolean;
  managed_fields: string[];
  config_file: string;
  providers: {
    images_api: {
      endpoint: string;
      model: string;
      adapter: "openai" | "ark" | "ark_plan" | "dashscope" | "extended";
      resolution: "1K" | "2K";
      api_key_configured: boolean;
    };
  };
  legacy_agnes: { detected: boolean; size: string };
  prompt_strategy: "visual_director_managed";
  external_connection_tested: false;
  restart_required: false;
  warnings: string[];
};

export type SetupTargetMode = "typeset_only" | "images" | "full_delivery";

export type WorkbenchOnboarding = {
  schema_version: "workbench_onboarding.v0.1";
  pending: boolean;
  acknowledged_at: string | null;
  guide: { schema_version: "first_run_guide.v0.1"; title: string; lines: string[] };
};

export type SetupPreferences = {
  schema_version: "setup_preferences.v0.1";
  target_mode: SetupTargetMode;
  updated_at: string | null;
};

export type CapabilityState = "ready" | "configuration" | "review_required" | "unavailable";

export type CapabilitySettings = {
  schema_version: "capability_settings.v0.1";
  target_mode: SetupTargetMode;
  complete_for_target: boolean;
  next_action: string;
  preferences: SetupPreferences;
  capabilities: {
    typesetting: { state: CapabilityState; required: boolean };
    image_generation: { state: CapabilityState; required: boolean; mode: ImageProviderMode };
    wechat_draft: {
      state: CapabilityState;
      required: boolean;
      publisher_ready: boolean;
      connection_tested: boolean;
      connection_ok: boolean;
    };
    rich_copy: { state: CapabilityState; required: boolean };
    bundle_export: { state: CapabilityState; required: boolean };
  };
};

export type WechatConnectionProbe = {
  ok: boolean;
  schema_version: "wechat_connection_probe.v0.1";
  code: string;
  message?: string;
  retryable?: boolean;
  checked_at: string | null;
  provider_code?: number | null;
  access_token_persisted?: false;
  draft_created?: false;
};

export type WechatPublisherSettings = {
  schema_version: "wechat_publisher_settings.v0.2";
  credentials_configured: boolean;
  app_id_configured: boolean;
  app_secret_configured: boolean;
  credential_source: "process_environment" | "local_env_file" | "missing";
  managed_by_environment: boolean;
  managed_fields: string[];
  connection_probe: WechatConnectionProbe | null;
  config_file: string;
  secrets_returned: false;
  restart_required: false;
};

export type PublicIpProbe = {
  ok: boolean;
  schema_version: "public_ip_probe.v0.1";
  code: string;
  message: string;
  public_ip: string | null;
  ip_version: number | null;
  checked_at: string;
  external_request_performed: true;
};

export type ClipboardPayload = {
  video_poster_count?: number;
  schema_version: "clipboard_payload.v0.1";
  title: string;
  html: string;
  text: string;
  cover_url: string | null;
  warnings: string[];
  image_count?: number;
  image_transport?: "no_images" | "local_urls" | "wechat_hosted" | "embedded_data";
  motion_warning?: string;
  html_bytes?: number;
};

export type BlindReviewDimension = {
  key: BlindReviewDimensionKey;
  label: string;
  description: string;
};

export type BlindReviewDimensionKey =
  | "article_understanding"
  | "component_planning"
  | "image_planning"
  | "style_direction"
  | "history_freshness"
  | "direct_adoption";

export type BlindCandidateSummary = {
  article: {
    article_type: string;
    audience: string[];
    reader_task: string;
    narrative: string;
  };
  art_direction: {
    tone: string[];
    palette_roles: string[];
    style_family: string;
    avoid_recent_patterns: string[];
  };
  components: Array<{ label: string; anchor: string; reason: string }>;
  images: Array<{ anchor: string; purpose: string; reason: string; visual_intent: string }>;
};

export type BlindCandidate = {
  position: "left" | "right";
  label: "方案 A" | "方案 B";
  summary: BlindCandidateSummary;
  preview_url: string;
};

export type BlindReviewSample = {
  sample_id: string;
  index: number;
  title: string;
  article_type: string;
  role: string;
  visual_scoring: boolean;
  submitted: boolean;
  assignment_token: string;
  candidates: [BlindCandidate, BlindCandidate];
};

export type BlindReviewSet = {
  schema_version: string;
  eval_set_id: string;
  mode: "development_ui_validation";
  formal_conclusion_allowed: false;
  note: string;
  reviewer: { id: "product_owner" | "operator"; label: string };
  dimensions: BlindReviewDimension[];
  progress: { completed: number; total: number };
  samples: BlindReviewSample[];
};

export type BlindDimensionRating = {
  left: number;
  right: number;
  reason: string;
};

export type BlindReviewSubmission = {
  reviewer_id: "product_owner" | "operator";
  assignment_token: string;
  scores: Record<BlindReviewDimensionKey, BlindDimensionRating>;
  preferred_candidate: "left" | "right" | "tie";
  preference_reason: string;
};

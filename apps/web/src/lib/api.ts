import type {
  BlindReviewSet,
  BlindReviewSubmission,
  ClipboardPayload,
  CapabilitySettings,
  ContentEditorDocument,
  EditableContentValue,
  CoverWorkspace,
  DeliveryGuard,
  DraftOperation,
  ImageProviderMode,
  ImageProviderSettings,
  ImageSlotList,
  PlanList,
  PublicationMetadata,
  PublicationReadiness,
  PublicationRevision,
  PublicIpProbe,
  SetupTargetMode,
  Task,
  TaskPage,
  TaskDetail,
  ThemeGalleryItem,
  ThemeImportConflict,
  ThemeImportResult,
  ThemePackManifest,
  VisualPlan,
  WechatConnectionProbe,
  WechatPublisherSettings,
  WechatPublisherStatus,
  WorkbenchOnboarding,
} from "./types";

// Browser traffic stays on the workbench origin and is forwarded by the
// runtime proxy. This keeps a production build portable across API ports and
// avoids baking a previous machine's API address into the static workbench bundle.
export const API_BASE = "/api/v1";

const API_ORIGIN = "";
const REQUEST_TIMEOUT_MS = 12_000;
const EXPECTED_APPLICATION_VERSION =
  import.meta.env.VITE_VISUAL_DIRECTOR_VERSION ?? null;

type RuntimeHealth = {
  status: string;
  application_version?: string;
  image_provider_settings_schema_version?: string;
  capability_settings_schema_version?: string;
};

async function fetchWithTimeout(
  input: RequestInfo | URL,
  init: RequestInit = {},
  timeoutMs = REQUEST_TIMEOUT_MS,
): Promise<Response> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(input, { ...init, signal: controller.signal });
  } catch (reason) {
    if (reason instanceof DOMException && reason.name === "AbortError") {
      throw new Error("本地服务响应超时，请运行 doctor --json 检查后重试。");
    }
    throw reason;
  } finally {
    window.clearTimeout(timer);
  }
}

export function absoluteApiUrl(path: string): string {
  if (/^https?:\/\//.test(path)) return path;
  return `${API_ORIGIN}${path.startsWith("/") ? path : `/${path}`}`;
}

export async function getApplicationVersion(): Promise<string> {
  const response = await fetchWithTimeout(`${API_ORIGIN}/health`, { cache: "no-store" });
  const payload = await parseResponse<{ application_version: string }>(response);
  return payload.application_version;
}

export type SoftwareUpdate = {
  current_version: string;
  update: { version: string; release_url: string } | null;
};

export async function getSoftwareUpdate(): Promise<SoftwareUpdate> {
  const response = await fetchWithTimeout(`${API_BASE}/settings/software-update`, { cache: "no-store" });
  return parseResponse<SoftwareUpdate>(response);
}

export type BackupPreview = {
  items: { status: "verified" | "unavailable" | "incomplete" }[];
  article_bytes: number | null;
  total_bytes: number | null;
  verified_count: number;
  duplicate_count: number;
  reclaimable_bytes: number;
  cleanup_token: string | null;
  partial: boolean;
};

type BackupCleanup = {
  status: "complete" | "partial";
  removed_count: number;
  removed_bytes: number;
  remaining_count: number;
  message: string;
};

export type UnfinishedPreview = {
  total_count: number;
  total_bytes: number | null;
  protected_count: number;
  items: { task_id: string; title: string; updated_at: string; size_bytes: number }[];
  cleanup_token: string | null;
};

type UnfinishedCleanup = {
  status: "completed" | "partial";
  removed_count: number;
  pending_asset_count: number;
  message: string;
};

type CleanupTarget = "backups" | "unfinished";

async function previewStorage<T>(target: CleanupTarget): Promise<T> {
  return parseResponse(await fetchWithTimeout(`${API_BASE}/settings/${target}/preview`, {
    cache: "no-store",
    headers: { "X-Settings-Intent": "local-operator" },
  }, 120_000));
}

async function confirmCleanup<T>(target: CleanupTarget, payload: { preview_token: string; task_ids?: string[] }):
    Promise<T | { status: "conflict"; message: string }> {
  const response = await fetchWithTimeout(`${API_BASE}/settings/${target}/cleanup`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Settings-Intent": "local-operator" },
    body: JSON.stringify({ ...payload, confirm: true }),
  }, 120_000);
  if (response.status === 409) {
    const payload = await response.json();
    return { status: "conflict", message: payload.error.message };
  }
  return parseResponse<T>(response);
}

export const previewBackups = () => previewStorage<BackupPreview>("backups");
export const previewUnfinished = () => previewStorage<UnfinishedPreview>("unfinished");
export const cleanupBackups = (token: string) => confirmCleanup<BackupCleanup>("backups", { preview_token: token });
export const cleanupUnfinished = (token: string, ids: string[]) =>
  confirmCleanup<UnfinishedCleanup>("unfinished", { preview_token: token, task_ids: ids });

export async function ignoreSoftwareUpdate(version: string): Promise<SoftwareUpdate> {
  const response = await fetchWithTimeout(`${API_BASE}/settings/software-update/ignore`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Settings-Intent": "local-operator" },
    body: JSON.stringify({ version }),
  });
  return parseResponse<SoftwareUpdate>(response);
}

export async function assertRuntimeCompatibility(): Promise<RuntimeHealth> {
  const response = await fetchWithTimeout(`${API_ORIGIN}/health`, { cache: "no-store" });
  const payload = await parseResponse<RuntimeHealth>(response);
  const versionMatches =
    !EXPECTED_APPLICATION_VERSION
    || payload.application_version === EXPECTED_APPLICATION_VERSION;
  if (
    !payload.application_version
    || payload.image_provider_settings_schema_version !== "image_provider_settings.v0.3"
    || payload.capability_settings_schema_version !== "capability_settings.v0.1"
    || !versionMatches
  ) {
    throw new Error(
      "检测到旧版或不匹配的核心服务仍占用端口。请关闭旧服务，再通过稳定启动器重新打开工作台。",
    );
  }
  return payload;
}

async function parseResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new Error(payload?.error?.message ?? `请求失败（${response.status}）`);
  }
  return response.json() as Promise<T>;
}

export async function listTasks(page = 1, pageSize = 8, search = ""): Promise<TaskPage> {
  const query = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  if (search.trim()) query.set("q", search.trim());
  const response = await fetch(`${API_BASE}/article-tasks?${query}`, { cache: "no-store" });
  const payload = await parseResponse<TaskPage | { items: Task[] }>(response);
  if ("schema_version" in payload && payload.schema_version === "article_task_page.v0.1") {
    return payload;
  }
  // A stale local core can ignore the pagination parameters. Keep the page usable
  // long enough for the launcher to surface the version mismatch and upgrade path.
  const items = (payload.items ?? []).filter(task => !search.trim() || task.title.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));
  const total = items.length;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  return {
    schema_version: "article_task_page.v0.1",
    items: items.slice((page - 1) * pageSize, page * pageSize),
    page,
    page_size: pageSize,
    total,
    total_pages: totalPages,
    has_previous: page > 1,
    has_next: page < totalPages,
  };
}

export async function deleteTasks(taskIds: string[]): Promise<{
  schema_version: "task_batch_delete_result.v0.1";
  deleted_count: number;
  deleted_task_ids: string[];
  missing_task_ids: string[];
  asset_cleanup_warnings: string[];
}> {
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/batch-delete`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ task_ids: taskIds }),
  });
  return parseResponse(response);
}

export async function getThemeGallery(themeId?: string, signal?: AbortSignal): Promise<ThemeGalleryItem[]> {
  const query = themeId ? `?theme_id=${encodeURIComponent(themeId)}` : "";
  const response = await fetch(`${API_BASE}/theme-gallery${query}`, { cache: "no-store", signal });
  const payload = await parseResponse<{
    schema_version: "theme_gallery.v0.5";
    themes: ThemeGalleryItem[];
  }>(response);
  return payload.themes;
}

export async function getThemeGallerySummary(): Promise<import("./types").ThemeGallerySummary[]> {
  const response = await fetch(`${API_BASE}/theme-gallery?summary=true`, { cache: "no-store", headers: { "X-Local-Intent": "local-operator" } });
  const payload = await parseResponse<{ themes: import("./types").ThemeGallerySummary[] }>(response);
  return payload.themes;
}

export async function getThemeCardSpecimens(signal: AbortSignal, variant?: "gallery"): Promise<Record<string, string>> {
  const query = variant === "gallery" ? "?variant=gallery" : "";
  const response = await fetch(`${API_BASE}/theme-card-specimens${query}`, { cache: "no-store", signal });
  const { specimens } = await parseResponse<{ specimens: Record<string, string> }>(response);
  return specimens;
}

export async function getThemePacks(): Promise<ThemePackManifest[]> {
  const response = await fetch(`${API_BASE}/theme-packs`, { cache: "no-store" });
  const payload = await parseResponse<{
    schema_version: "visual_director.theme_pack.v1";
    items: ThemePackManifest[];
  }>(response);
  return payload.items;
}

export class ThemeConflict extends Error {
  constructor(readonly conflict: ThemeImportConflict) {
    super("已存在同一标识的主题");
  }
}

async function themeWrite(path: string, body: FormData | string): Promise<ThemeImportResult> {
  const headers: Record<string, string> = { "X-Local-Intent": "local-operator" };
  if (typeof body === "string") headers["Content-Type"] = "application/json";
  const response = await fetchWithTimeout(`${API_BASE}/theme-packs/${path}`, { method: "POST", headers, body }, 30000);
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 404 || response.status === 405) throw new Error("本地服务不支持安全替换，请先更新工作台。");
    if (payload?.error?.code === "theme_pack_conflict" && payload.error.details?.conflict?.token) {
      throw new ThemeConflict(payload.error.details.conflict);
    }
    const fieldErrors = payload?.error?.details?.field_errors;
    const detail = Array.isArray(fieldErrors)
      ? fieldErrors.map((item) => `${item.field}：${item.message}`).join("；")
      : "";
    throw new Error(detail || payload?.error?.message || "未能更新主题，请刷新后核对。");
  }
  if (!payload?.manifest?.id || !payload.outcome) throw new Error("未收到完整的操作结果，请刷新后核对。");
  return payload;
}

export function installThemePack(file: File, decision?: { action: "replace" | "save_as"; token: string }) {
  const form = new FormData();
  form.append("theme_file", file);
  if (decision) {
    form.append("action", decision.action);
    form.append("expected_conflict", decision.token);
  }
  return themeWrite("install", form);
}

export function undoThemeReplacement(id: string, token: string) {
  return themeWrite(`${encodeURIComponent(id)}/undo-replace`, JSON.stringify({ expected_undo: token }));
}

export async function deleteThemePack(themeId: string, revision: string): Promise<void> {
  const response = await fetch(`${API_BASE}/theme-packs/${encodeURIComponent(themeId)}?expected_revision=${encodeURIComponent(revision)}`, {
    method: "DELETE",
    headers: { "X-Local-Intent": "local-operator" },
  });
  await parseResponse<{ deleted: true; theme_id: string }>(response);
}

export function themePackExportUrl(themeId: string): string {
  return `${API_BASE}/theme-packs/${encodeURIComponent(themeId)}/export`;
}

export async function getContentEditor(taskId: string): Promise<ContentEditorDocument> {
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/${taskId}/content-editor`, {
    cache: "no-store",
  });
  return parseResponse<ContentEditorDocument>(response);
}

export class ContentEditConflict extends Error {}

export async function restoreContentEdits(editor: ContentEditorDocument, ids: string[]): Promise<ContentEditorDocument> {
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/${editor.task_id}/content-editor/restore`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Operator-Id": "operator" },
    body: JSON.stringify({
      ids,
      confirm: true,
      expected_revision: editor.revision,
      expected_delivery_guard: editor.delivery_guard,
    }),
  });
  if (response.status === 409 || response.status === 422) {
    const body = await response.json().catch(() => null);
    throw new ContentEditConflict(body?.error?.message ?? "稿件或可恢复的文字已有变化。请查看新版后再恢复。");
  }
  return parseResponse<ContentEditorDocument>(response);
}

export async function saveContentEdit(
  taskId: string,
  payload: {
    expected_revision: number;
    expected_delivery_guard: DeliveryGuard;
    target: "title" | "block";
    block_id?: string;
    content: EditableContentValue;
  },
): Promise<ContentEditorDocument> {
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/${taskId}/content-editor`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json", "X-Operator-Id": "operator" },
    body: JSON.stringify(payload),
  });
  if (response.status === 409) {
    const body = await response.json().catch(() => null);
    throw new ContentEditConflict(body?.error?.message ?? "正文已在其他位置更新，请查看新版");
  }
  return parseResponse<ContentEditorDocument>(response);
}

export async function getImageProviderSettings(): Promise<ImageProviderSettings> {
  const response = await fetch(`${API_BASE}/settings/image-provider`, { cache: "no-store" });
  const payload = await parseResponse<{ settings: ImageProviderSettings }>(response);
  if (
    payload.settings?.schema_version !== "image_provider_settings.v0.3"
    || !payload.settings.providers?.images_api
  ) {
    throw new Error("检测到旧版核心服务仍占用端口。请停止旧服务并重新启动当前版本。");
  }
  return payload.settings;
}

export async function saveImageProviderSettings(payload: {
  mode: ImageProviderMode;
  api_key?: string;
  clear_api_key?: boolean;
  endpoint?: string;
  model?: string;
  resolution?: "1K" | "2K";
}): Promise<ImageProviderSettings> {
  const response = await fetch(`${API_BASE}/settings/image-provider`, {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      "X-Settings-Intent": "local-operator",
    },
    body: JSON.stringify(payload),
  });
  const result = await parseResponse<{ settings: ImageProviderSettings }>(response);
  return result.settings;
}

export async function getCapabilitySettings(): Promise<CapabilitySettings> {
  const response = await fetchWithTimeout(`${API_BASE}/settings/capabilities`, { cache: "no-store" });
  const payload = await parseResponse<{ settings: CapabilitySettings }>(response);
  return payload.settings;
}

export async function getWorkbenchOnboarding(): Promise<WorkbenchOnboarding> {
  const response = await fetchWithTimeout(`${API_BASE}/settings/onboarding`, { cache: "no-store" });
  return (await parseResponse<{ onboarding: WorkbenchOnboarding }>(response)).onboarding;
}

export async function acknowledgeWorkbenchOnboarding(): Promise<WorkbenchOnboarding> {
  const response = await fetchWithTimeout(`${API_BASE}/settings/onboarding/acknowledge`, {
    method: "POST",
    headers: { "X-Settings-Intent": "local-operator" },
  });
  return (await parseResponse<{ onboarding: WorkbenchOnboarding }>(response)).onboarding;
}

export async function saveSetupPreferences(targetMode: SetupTargetMode): Promise<CapabilitySettings> {
  const response = await fetchWithTimeout(`${API_BASE}/settings/setup-preferences`, {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      "X-Settings-Intent": "local-operator",
    },
    body: JSON.stringify({ target_mode: targetMode }),
  });
  const payload = await parseResponse<{ capability_settings: CapabilitySettings }>(response);
  return payload.capability_settings;
}

export async function getWechatPublisherSettings(): Promise<WechatPublisherSettings> {
  const response = await fetchWithTimeout(`${API_BASE}/settings/wechat-publisher`, { cache: "no-store" });
  const payload = await parseResponse<{ settings: WechatPublisherSettings }>(response);
  return payload.settings;
}

export async function saveWechatPublisherSettings(payload: {
  app_id?: string;
  app_secret?: string;
  clear_credentials?: boolean;
}): Promise<WechatPublisherSettings> {
  const response = await fetchWithTimeout(`${API_BASE}/settings/wechat-publisher`, {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      "X-Settings-Intent": "local-operator",
    },
    body: JSON.stringify(payload),
  });
  const result = await parseResponse<{ settings: WechatPublisherSettings }>(response);
  return result.settings;
}

export async function probeWechatPublisher(): Promise<WechatConnectionProbe> {
  const response = await fetchWithTimeout(`${API_BASE}/settings/wechat-publisher/probe`, {
    method: "POST",
    headers: { "X-Settings-Intent": "local-operator" },
  }, 20_000);
  return parseResponse<WechatConnectionProbe>(response);
}

export async function probePublicIp(): Promise<PublicIpProbe> {
  const response = await fetchWithTimeout(`${API_BASE}/settings/network/public-ip-probe`, {
    method: "POST",
    headers: { "X-Settings-Intent": "local-operator" },
  }, 15_000);
  return parseResponse<PublicIpProbe>(response);
}

export async function replacePreflightAsset(
  task: Task,
  findingCode: string,
  blockId: string | null,
  file: File,
): Promise<Pick<TaskDetail, "task" | "input_summary" | "progress" | "last_error" | "video_posters">> {
  const form = new FormData();
  form.append("expected_task_version", String(task.version));
  if (blockId) form.append("block_id", blockId);
  form.append("image_file", file);
  const response = await fetch(
    `${API_BASE}/article-tasks/${task.id}/preflight/findings/${findingCode}/replace-asset`,
    {
      method: "POST",
      headers: { "X-Operator-Id": "operator" },
      body: form,
    },
  );
  return parseResponse<Pick<TaskDetail, "task" | "input_summary" | "progress" | "last_error" | "video_posters">>(response);
}

export async function getTask(taskId: string): Promise<TaskDetail> {
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/${taskId}`, { cache: "no-store" });
  return parseResponse<TaskDetail>(response);
}

export async function getPlans(taskId: string): Promise<PlanList> {
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/${taskId}/plans`, { cache: "no-store" });
  return parseResponse<PlanList>(response);
}

export async function selectPlan(task: Task, planId: string): Promise<void> {
  const response = await fetch(
    `${API_BASE}/article-tasks/${task.id}/plans/${planId}/select`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: JSON.stringify({ plan_id: planId, expected_task_version: task.version }),
    },
  );
  await parseResponse(response);
}

export async function switchPlanSlot(
  taskId: string,
  planId: string,
  slotId: string,
  variant: string,
  expectedPlanRevision: number,
): Promise<{ plan: VisualPlan }> {
  const response = await fetch(
    `${API_BASE}/article-tasks/${taskId}/plans/${planId}/slots/${slotId}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        variant,
        expected_plan_revision: expectedPlanRevision,
        reason: "operator_manual_switch",
      }),
    },
  );
  return parseResponse<{ plan: VisualPlan }>(response);
}

export async function switchPlanTheme(
  taskId: string,
  planId: string,
  visualSystem: string,
  expectedPlanRevision: number,
  refreshCurrent = false,
): Promise<{ plan: VisualPlan; planner_called: false; images_regenerated: false }> {
  const response = await fetch(
    `${API_BASE}/article-tasks/${taskId}/plans/${planId}/theme`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        visual_system: visualSystem,
        expected_plan_revision: expectedPlanRevision,
        reason: "operator_theme_switch",
        refresh_current: refreshCurrent,
      }),
    },
  );
  return parseResponse<{ plan: VisualPlan; planner_called: false; images_regenerated: false }>(response);
}

export async function restorePlanRevision(
  taskId: string,
  planId: string,
  revision: number,
  expectedPlanRevision: number,
): Promise<void> {
  const response = await fetch(
    `${API_BASE}/article-tasks/${taskId}/plans/${planId}/revisions/${revision}/restore`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ expected_plan_revision: expectedPlanRevision }),
    },
  );
  await parseResponse(response);
}

export async function undoPlanChange(
  taskId: string,
  planId: string,
  expectedPlanRevision: number,
): Promise<{ plan: VisualPlan }> {
  const response = await fetch(
    `${API_BASE}/article-tasks/${taskId}/plans/${planId}/undo`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ expected_plan_revision: expectedPlanRevision }),
    },
  );
  return parseResponse<{ plan: VisualPlan }>(response);
}

export async function undoThemeSwitch(
  taskId: string,
  planId: string,
  expectedPlanRevision: number,
): Promise<{ plan: VisualPlan }> {
  const response = await fetch(`${API_BASE}/article-tasks/${taskId}/plans/${planId}/theme/undo`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_plan_revision: expectedPlanRevision }),
  });
  return parseResponse<{ plan: VisualPlan }>(response);
}

export async function getImageSlots(taskId: string, planId: string): Promise<ImageSlotList> {
  const response = await fetchWithTimeout(
    `${API_BASE}/article-tasks/${taskId}/plans/${planId}/image-slots`,
    { cache: "no-store" },
  );
  return parseResponse<ImageSlotList>(response);
}

export async function getCoverWorkspace(taskId: string, planId: string): Promise<CoverWorkspace> {
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/${taskId}/plans/${planId}/cover-candidates`, {
    cache: "no-store",
  });
  return parseResponse<CoverWorkspace>(response);
}

export async function generateCoverCandidate(task: Task, planId: string): Promise<CoverWorkspace> {
  const response = await fetch(`${API_BASE}/article-tasks/${task.id}/plans/${planId}/cover-candidates/generate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_task_version: task.version }),
  });
  const payload = await parseResponse<{ workspace: CoverWorkspace }>(response);
  return payload.workspace;
}

export async function useThemeFallbackCover(task: Task, planId: string): Promise<CoverWorkspace> {
  const response = await fetch(`${API_BASE}/article-tasks/${task.id}/plans/${planId}/cover-candidates/fallback`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Operator-Id": "operator" },
    body: JSON.stringify({ expected_task_version: task.version }),
  });
  const payload = await parseResponse<{ workspace: CoverWorkspace }>(response);
  return payload.workspace;
}

export async function reuseCoverCandidate(
  task: Task,
  planId: string,
  sourceType: "accepted_body_image" | "controlled_source_image",
  sourceId: string,
): Promise<CoverWorkspace> {
  const response = await fetch(`${API_BASE}/article-tasks/${task.id}/plans/${planId}/cover-candidates/reuse`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      expected_task_version: task.version,
      source_type: sourceType,
      source_id: sourceId,
    }),
  });
  const payload = await parseResponse<{ workspace: CoverWorkspace }>(response);
  return payload.workspace;
}

export async function selectCoverCandidate(
  task: Task,
  planId: string,
  candidateId: string,
): Promise<void> {
  const response = await fetch(
    `${API_BASE}/article-tasks/${task.id}/plans/${planId}/cover-candidates/${candidateId}/select`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Operator-Id": "operator" },
      body: JSON.stringify({ expected_task_version: task.version }),
    },
  );
  await parseResponse(response);
}

export async function cropCoverCandidate(
  task: Task,
  planId: string,
  candidateId: string,
  transform: { scale: number; offsetX: number; offsetY: number },
): Promise<CoverWorkspace> {
  const response = await fetch(
    `${API_BASE}/article-tasks/${task.id}/plans/${planId}/cover-candidates/${candidateId}/crop`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Operator-Id": "operator" },
      body: JSON.stringify({
        expected_task_version: task.version,
        scale: transform.scale,
        offset_x: transform.offsetX,
        offset_y: transform.offsetY,
      }),
    },
  );
  const payload = await parseResponse<{ workspace: CoverWorkspace }>(response);
  return payload.workspace;
}

export async function generateImageCandidate(
  taskId: string,
  planId: string,
  imageSlotId: string,
  expectedImageRevision: number,
  mode: "start" | "regenerate",
  reuseSceneForSource?: string,
): Promise<void> {
  const response = await fetch(
    `${API_BASE}/article-tasks/${taskId}/plans/${planId}/image-slots/${imageSlotId}/generate`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode, expected_image_revision: expectedImageRevision, reuse_scene_for_source: reuseSceneForSource }),
    },
  );
  await parseResponse(response);
}

export async function acceptImageCandidate(
  taskId: string,
  planId: string,
  imageSlotId: string,
  candidateId: string,
  expectedImageRevision: number,
  textVerified = false,
): Promise<void> {
  const response = await fetch(
    `${API_BASE}/article-tasks/${taskId}/plans/${planId}/image-slots/${imageSlotId}/candidates/${candidateId}/accept`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        expected_image_revision: expectedImageRevision,
        text_verified: textVerified,
      }),
    },
  );
  await parseResponse(response);
}

export async function skipImageSlot(
  taskId: string,
  planId: string,
  imageSlotId: string,
  expectedImageRevision: number,
): Promise<void> {
  const response = await fetch(
    `${API_BASE}/article-tasks/${taskId}/plans/${planId}/image-slots/${imageSlotId}/skip`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ expected_image_revision: expectedImageRevision }),
    },
  );
  await parseResponse(response);
}

export async function replaceImageSlot(
  taskId: string,
  planId: string,
  imageSlotId: string,
  expectedImageRevision: number,
  file: File,
): Promise<void> {
  const form = new FormData();
  form.append("expected_image_revision", String(expectedImageRevision));
  form.append("image_file", file);
  const response = await fetch(
    `${API_BASE}/article-tasks/${taskId}/plans/${planId}/image-slots/${imageSlotId}/replace`,
    { method: "POST", body: form },
  );
  await parseResponse(response);
}

export async function getPublicationReadiness(taskId: string): Promise<PublicationReadiness> {
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/${taskId}/publication-readiness`, {
    cache: "no-store",
  });
  return parseResponse<PublicationReadiness>(response);
}

export class PublicationMetadataConflict extends Error {}

export async function savePublicationDraft(
  taskId: string,
  metadata: PublicationMetadata,
  expected: PublicationMetadata,
): Promise<{ metadata: PublicationMetadata; saved_at: string }> {
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/${taskId}/publication-draft`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json", "X-Operator-Id": "operator" },
    body: JSON.stringify({ ...metadata, expected_metadata: expected }),
  });
  if (response.status === 409) {
    const body = await response.json().catch(() => null);
    if (body?.error?.code === "metadata_conflict") throw new PublicationMetadataConflict(body.error.message);
    throw new Error(body?.error?.message ?? "发布信息保存失败，请查看新版");
  }
  return parseResponse(response);
}

export async function getPublicationRevisions(taskId: string): Promise<PublicationRevision[]> {
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/${taskId}/publication-revisions`, {
    cache: "no-store",
  });
  const payload = await parseResponse<{ items: PublicationRevision[] }>(response);
  return payload.items;
}

export class DeliveryConflict extends Error {}
export class ClipboardTooLarge extends Error {}

async function parseDeliveryResponse<T>(response: Response): Promise<T> {
  if (response.status === 409) {
    const body = await response.json().catch(() => null);
    if (body?.error?.code === "version_conflict") throw new DeliveryConflict(body.error.message);
    if (body?.error?.code === "clipboard_too_large") throw new ClipboardTooLarge(body.error.message);
    throw new Error(body?.error?.message ?? "交付失败，请检查预览后重试。");
  }
  return parseResponse<T>(response);
}

export async function freezePublication(
  task: Task,
  metadata: PublicationMetadata,
  guard: DeliveryGuard,
): Promise<{ revision: PublicationRevision; task: Task }> {
  const response = await fetch(`${API_BASE}/article-tasks/${task.id}/publication-revisions`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
      "X-Operator-Id": "operator",
    },
    body: JSON.stringify({
      expected_task_version: task.version,
      expected_content_revision: guard.content_revision,
      expected_delivery_guard: guard,
      metadata,
    }),
  });
  return parseDeliveryResponse(response);
}

export async function continueEditingPublication(
  task: Task,
  revisionId: string,
): Promise<{ task: Task }> {
  const response = await fetch(`${API_BASE}/publication-revisions/${revisionId}/continue-editing`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Operator-Id": "operator" },
    body: JSON.stringify({ expected_task_version: task.version }),
  });
  return parseResponse(response);
}

export async function createMockDraft(
  task: Task,
  revision: PublicationRevision,
): Promise<{ operation: DraftOperation; task: Task }> {
  const response = await fetch(`${API_BASE}/publication-revisions/${revision.id}/draft-operations`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
      "X-Operator-Id": "operator",
    },
    body: JSON.stringify({
      expected_task_version: task.version,
      draft_slot: revision.suggested_draft_slot,
      simulation_mode: "success",
    }),
  });
  return parseResponse(response);
}

export async function getWechatPublisherStatus(): Promise<WechatPublisherStatus> {
  const response = await fetchWithTimeout(`${API_BASE}/publishers/wechat/status`, { cache: "no-store" });
  return parseResponse<WechatPublisherStatus>(response);
}

export async function createWechatDraft(
  task: Task,
  revision: PublicationRevision,
): Promise<{ operation: DraftOperation; task: Task; idempotency_replayed: boolean }> {
  const response = await fetch(`${API_BASE}/publication-revisions/${revision.id}/wechat-draft`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
      "X-Operator-Id": "operator",
    },
    body: JSON.stringify({
      expected_task_version: task.version,
      draft_slot: revision.suggested_draft_slot,
    }),
  });
  return parseResponse(response);
}

export async function getClipboardPayload(revisionId: string, uploadImages = false): Promise<ClipboardPayload> {
  const response = await fetch(`${API_BASE}/publication-revisions/${revisionId}/clipboard${uploadImages ? "/wechat" : ""}`, {
    cache: "no-store",
    method: uploadImages ? "POST" : "GET",
    headers: uploadImages ? { "X-Local-Intent": "local-operator" } : undefined,
  });
  return parseResponse<ClipboardPayload>(response);
}

export async function getWorkingClipboardPayload(
  guard: DeliveryGuard,
): Promise<ClipboardPayload> {
  const query = new URLSearchParams({
    plan_id: guard.plan_id,
    plan_revision: String(guard.plan_revision),
    content_revision: String(guard.content_revision),
    expected_body_hash: guard.body_hash,
  });
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/${guard.task_id}/clipboard?${query}`, {
    cache: "no-store",
    headers: { "X-Local-Intent": "local-operator" },
  });
  return parseDeliveryResponse<ClipboardPayload>(response);
}

export function publicationBundleUrl(revisionId: string): string {
  return `${API_BASE}/publication-revisions/${revisionId}/bundle`;
}

export async function getDraftOperations(taskId: string): Promise<DraftOperation[]> {
  const response = await fetchWithTimeout(`${API_BASE}/article-tasks/${taskId}/draft-operations`, {
    cache: "no-store",
  });
  const payload = await parseResponse<{ items: DraftOperation[] }>(response);
  return payload.items;
}

export async function retryMockDraft(
  task: Task,
  operation: DraftOperation,
): Promise<{ operation: DraftOperation; task: Task }> {
  const response = await fetch(`${API_BASE}/draft-operations/${operation.id}/retry`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
      "X-Operator-Id": "operator",
    },
    body: JSON.stringify({
      expected_task_version: task.version,
      expected_operation_version: operation.version,
    }),
  });
  return parseResponse(response);
}

export async function retryWechatDraft(
  task: Task,
  operation: DraftOperation,
): Promise<{ operation: DraftOperation; task: Task; idempotency_replayed: boolean }> {
  const response = await fetch(`${API_BASE}/draft-operations/${operation.id}/wechat-retry`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
      "X-Operator-Id": "operator",
    },
    body: JSON.stringify({
      expected_task_version: task.version,
      expected_operation_version: operation.version,
    }),
  });
  return parseResponse(response);
}

export async function resolveUnknownDraft(
  task: Task,
  operation: DraftOperation,
  outcome: "confirmed_succeeded" | "confirmed_not_created",
): Promise<{ operation: DraftOperation; task: Task }> {
  const evidence = outcome === "confirmed_succeeded"
    ? "用户已在微信公众号后台确认该草稿已经存在。"
    : "用户已在微信公众号后台确认没有创建该草稿。";
  const response = await fetch(`${API_BASE}/draft-operations/${operation.id}/resolve-unknown`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
      "X-Operator-Id": "operator",
    },
    body: JSON.stringify({
      expected_task_version: task.version,
      expected_operation_version: operation.version,
      outcome,
      evidence,
    }),
  });
  return parseResponse(response);
}

export async function getBlindReviewSet(
  evalSetId: string,
  reviewerId: "product_owner" | "operator",
): Promise<BlindReviewSet> {
  const response = await fetch(
    `${API_BASE}/blind-reviews/${evalSetId}?reviewer_id=${reviewerId}`,
    { cache: "no-store" },
  );
  return parseResponse<BlindReviewSet>(response);
}

export async function submitBlindReview(
  evalSetId: string,
  sampleId: string,
  payload: BlindReviewSubmission,
): Promise<{ submitted: true; locked: true; progress: { completed: number; total: number } }> {
  const response = await fetch(
    `${API_BASE}/blind-reviews/${evalSetId}/samples/${sampleId}/submissions`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
  return parseResponse(response);
}

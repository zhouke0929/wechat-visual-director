"use client";

import Link, { useRouteParam } from "@/lib/router";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useWorkbenchReturn } from "@/lib/use-workbench-return";
import { usePanelReads } from "@/lib/use-panel-reads";
import { PanelRetry } from "@/components/panel-retry";
import { readWorkbenchChanges } from "@/lib/workbench-changes";
import { belongsToPlan, reviewedBodyGuard } from "@/lib/edit-guards";
import { BackIcon } from "@/components/icons";
import { LocalSettingsLink } from "@/components/software-update";
import { ImageReviewPanel } from "@/components/image-review-panel";
import { CoverReviewPanel } from "@/components/cover-review-panel";
import { ThemeQuickPick } from "@/components/theme-quick-pick";
import { sourceImageImports, SourceImageImports } from "@/components/source-image-imports";
import { PublicationPanel, type PublicationSync } from "@/components/publication-panel";
import { VideoPosterNote, videoReminder } from "@/components/video-poster-note";
import {
  ResilientPreviewFrame,
  type InlineSaveState,
  type PreviewEditTarget,
} from "@/components/resilient-preview-frame";
import { ArticlePreviewViewport } from "@/components/article-preview-viewport";
import { LightEditReview } from "@/components/light-edit-review";
import { hasLocalBodyEdits, useInlineRecovery } from "@/components/inline-recovery";
import { StatusPill } from "@/components/status-pill";
import {
  absoluteApiUrl,
  assertRuntimeCompatibility,
  acceptImageCandidate,
  ClipboardTooLarge,
  ContentEditConflict,
  continueEditingPublication,
  cropCoverCandidate,
  createWechatDraft,
  DeliveryConflict,
  freezePublication,
  generateCoverCandidate,
  generateImageCandidate,
  getDraftOperations,
  getClipboardPayload,
  getWorkingClipboardPayload,
  getCoverWorkspace,
  getContentEditor,
  getImageSlots,
  getPlans,
  getPublicationReadiness,
  getPublicationRevisions,
  getTask,
  getWechatPublisherStatus,
  retryWechatDraft,
  resolveUnknownDraft,
  publicationBundleUrl,
  replacePreflightAsset,
  replaceImageSlot,
  restoreContentEdits,
  reuseCoverCandidate,
  savePublicationDraft,
  saveContentEdit,
  selectPlan,
  selectCoverCandidate,
  skipImageSlot,
  switchPlanTheme,
  undoThemeSwitch,
  useThemeFallbackCover,
} from "@/lib/api";
import type {
  CoverCandidate,
  CoverReuseSource,
  CoverWorkspace,
  ClipboardPayload,
  ContentEditorDocument,
  DraftOperation,
  ImageCandidate,
  ImageSlotList,
  ImageSlotReview,
  PlanList,
  PreflightFinding,
  PublicationReadiness,
  PublicationMetadata,
  PublicationRevision,
  TaskDetail,
  EditableContentValue,
  VisualPlan,
  WechatPublisherStatus,
} from "@/lib/types";

const styleLabels: Record<string, string> = {
  data_decision: "DATA DECISION",
  editorial_insight: "EDITORIAL INSIGHT",
  lively_science: "LIVELY SCIENCE",
  light_reading: "轻盈阅读",
  editorial_contrast: "编辑对比",
  warm_humanist: "温暖人文",
  structured_grid: "理性网格",
  youth_campus: "青春校园",
  future_tech: "未来科技",
  oriental_archive: "新中式雅集",
  vintage_press: "复古报刊",
  pop_poster: "波普海报",
  natural_atlas: "自然图鉴",
  business_review: "商业画报",
  cinematic_story: "电影叙事",
};

function supportsRichClipboard() {
  return typeof navigator.clipboard?.write === "function" && typeof ClipboardItem !== "undefined";
}

function draftSuccess(revision: PublicationRevision | null, message: string, receipt = "公众号草稿已创建。") {
  return revision?.video_posters?.length
    ? `${receipt}${videoReminder(revision.video_posters.length)}。`
    : message;
}

async function copyRichArticle(loadPayload: () => Promise<ClipboardPayload>) {
  const payloadPromise = loadPayload();
  const html = payloadPromise.then(payload => new Blob([payload.html], { type: "text/html" }));
  const text = payloadPromise.then(payload => new Blob([payload.text], { type: "text/plain" }));
  void html.catch(() => undefined);
  void text.catch(() => undefined);
  // Start the write in the click gesture even if autosave and image preparation are still running.
  const write = navigator.clipboard.write([new ClipboardItem({ "text/html": html, "text/plain": text })]);
  void write.catch(() => undefined);
  const payload = await payloadPromise;
  await write;
  return payload;
}

function workingCopyError(reason: unknown, canCreateDraft: boolean) {
  if (reason instanceof ClipboardTooLarge) {
    return canCreateDraft
      ? "图文超过本地复制上限，尚未复制。可减少或缩小图片，或使用「创建公众号草稿」。"
      : "图文超过本地复制上限，尚未复制。可减少或缩小图片，或保存最终版本后下载交付包。";
  }
  if (reason instanceof DOMException && ["NotAllowedError", "SecurityError"].includes(reason.name)) {
    return "浏览器未允许此次图文复制，尚未复制。请保持页面在前台并检查剪贴板权限。";
  }
  if (reason instanceof DOMException && reason.name === "NotSupportedError") {
    return "当前浏览器不支持所需的图文复制格式，尚未复制。请换用支持富文本剪贴板的浏览器。";
  }
  return reason instanceof Error ? reason.message : "复制图文失败，请重试。";
}

function withEditorPreview(
  plans: PlanList | null,
  editor: ContentEditorDocument | null,
  initialGuard: TaskDetail["delivery_guard"] = null,
) {
  // Start the iframe on the checked URL: switching from a bare URL after
  // the editor arrives would add an extra Back step to the browser history.
  const guard = editor ? editor.delivery_guard : initialGuard;
  if (!plans || !guard || !belongsToPlan(plans.task_id, editor?.plan_id ?? plans.selected_plan_id, guard)) return plans;
  return {
    ...plans,
    plans: plans.plans.map(plan => (editor ? reviewedBodyGuard(plans.task_id, plan, editor)
      : plan.id === guard.plan_id && guard.plan_revision === plan.revision)
      ? { ...plan, preview_url: `${editor?.preview_url ?? plan.preview_url}?expected_body_hash=${guard.body_hash}` }
      : plan),
  };
}

export default function TaskReviewPage() {
  const taskId = useRouteParam("tasks");
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [planList, setPlanList] = useState<PlanList | null>(null);
  const [activeEditorTab, setActiveEditorTab] = useState<"images" | "cover" | "themes">("themes");
  const [returningToEdit, setReturningToEdit] = useState(false);
  const [loading, setLoading] = useState(true);
  const [selecting, setSelecting] = useState("");
  const [switchingTheme, setSwitchingTheme] = useState("");
  const [restoring, setRestoring] = useState("");
  const [imageReview, setImageReview] = useState<ImageSlotList | null>(null);
  const [coverReview, setCoverReview] = useState<CoverWorkspace | null>(null);
  const [savedContentRevision, setSavedContentRevision] = useState<Pick<ContentEditorDocument, "task_id" | "plan_id" | "revision"> | null>(null);
  const verifiedCover = useRef<{ workspace: CoverWorkspace; revision: number } | null>(null);
  const [contentEditor, setContentEditor] = useState<ContentEditorDocument | null>(null);
  const contentEditorRef = useRef<ContentEditorDocument | null>(null);
  const recovery = useInlineRecovery(contentEditor);
  const pendingContent = recovery.pending;
  const flushInlineEditsRef = useRef<(() => Promise<void>) | null>(null);
  const themeChangeBusyRef = useRef(false);
  const [contentSaveState, setContentSaveState] = useState<InlineSaveState>("idle");
  const [contentSaveMessage, setContentSaveMessage] = useState("");
  const [contentPreviewRefreshToken, setContentPreviewRefreshToken] = useState(0);
  const previewInlineEditingRef = useRef(false);
  const composingText = useRef(false);
  const editFocusGeneration = useRef(0);
  const appliedContentRevisionRef = useRef(0);
  const [coverBusy, setCoverBusy] = useState("");
  const [imageBusy, setImageBusy] = useState<string[]>([]);
  const imageBusyRef = useRef(new Set<string>());
  const [visibleBodyHash, setVisibleBodyHash] = useState<string | null>(null);
  const [deliveryConflict, setDeliveryConflict] = useState("");
  const [focusSlotByPlan, setFocusSlotByPlan] = useState<Record<string, string>>({});
  const [sourceImageBusy, setSourceImageBusy] = useState<string | null>(null);
  const [publicationBusy, setPublicationBusy] = useState("");
  const [copyFallbackRevisionId, setCopyFallbackRevisionId] = useState<string | null>(null);
  const [publicationReadiness, setPublicationReadiness] = useState<PublicationReadiness | null>(null);
  const [publicationRevisions, setPublicationRevisions] = useState<PublicationRevision[]>([]);
  const [draftOperations, setDraftOperations] = useState<DraftOperation[]>([]);
  const [wechatPublisher, setWechatPublisher] = useState<WechatPublisherStatus | null>(null);
  const [notice, setNotice] = useState("");
  const [themeReceipt, setThemeReceipt] = useState<{ theme: string; label: string } | null>(null);
  useEffect(() => {
    if (!themeReceipt) return;
    const timer = window.setTimeout(() => setThemeReceipt(null), 3000);
    return () => window.clearTimeout(timer);
  }, [themeReceipt]);
  const [error, setError] = useState("");
  const { states, read, accept } = usePanelReads(taskId);
  const publicationSync = useRef<PublicationSync | null>(null);
  const returnRequest = useRef(0);
  const [returnNotice, setReturnNotice] = useState<{
    held?: boolean; imageId?: string; coverId?: string;
  } | null>(null);
  const returnedImages = useRef<ImageSlotList | null>(null);

  const showEditor = useCallback((editor: ContentEditorDocument, preserveConflict = false) => {
    if (!preserveConflict) setDeliveryConflict("");
    contentEditorRef.current = editor;
    appliedContentRevisionRef.current = editor.revision;
    setPlanList(plans => withEditorPreview(plans, editor));
    setContentEditor(editor);
  }, []);

  const readImages = useCallback((planId: string) =>
    read("images", () => getImageSlots(taskId, planId), setImageReview), [read, taskId]);

  const readCover = useCallback((planId: string) => {
    const revision = contentEditorRef.current?.revision;
    return read("cover", () => getCoverWorkspace(taskId, planId), next => {
      if (revision !== undefined) verifiedCover.current = { workspace: next, revision };
      setCoverReview(next);
    });
  }, [read, taskId]);

  const readEditor = useCallback((preserveConflict = false) => {
    const before = contentEditorRef.current;
    return read("editor", () => getContentEditor(taskId), next => {
      // Never replace a pending draft or advance its expected revision on retry.
      if (before === contentEditorRef.current && !pendingContent.current.size && !previewInlineEditingRef.current) {
        showEditor(next, preserveConflict);
      }
    });
  }, [pendingContent, read, showEditor, taskId]);

  const readReadiness = useCallback(() => {
    setPublicationReadiness(null);
    return read("readiness", () => getPublicationReadiness(taskId), setPublicationReadiness);
  }, [read, taskId]);

  const readPublisher = useCallback(() => {
    setWechatPublisher(null);
    return read("publisher", getWechatPublisherStatus, setWechatPublisher);
  }, [read]);

  const readRevisions = useCallback((revisionId: string) =>
    read("revisions", async () => {
      const revisions = await getPublicationRevisions(taskId);
      if (!revisions.some(item => item.id === revisionId)) throw new Error("最终版本尚未就绪");
      return revisions;
    }, setPublicationRevisions), [read, taskId]);

  const readOperations = useCallback(() =>
    read("operations", () => getDraftOperations(taskId), setDraftOperations), [read, taskId]);

  const loadSupplementalWorkspace = useCallback((nextDetail: TaskDetail) => {
    const { selected_plan_id: plan, active_publication_revision_id: revision } = nextDetail.task;
    void readPublisher();
    if (revision) {
      void readRevisions(revision);
      void readOperations();
    } else if (plan) {
      void readEditor();
      void readImages(plan);
      void readCover(plan);
      void readReadiness();
    }
  }, [readPublisher, readRevisions, readOperations, readEditor, readImages, readCover, readReadiness]);


  const load = useCallback(async () => {
    await assertRuntimeCompatibility();
    const nextDetail = await getTask(taskId);
    setPublicationReadiness(null);
    setDetail(nextDetail);
    if (!nextDetail.review_path) {
      setPlanList(null);
      return;
    }
    if (!nextDetail.task.active_publication_revision_id) {
      setPlanList(withEditorPreview(await getPlans(taskId), contentEditorRef.current, nextDetail.delivery_guard));
    }
    loadSupplementalWorkspace(nextDetail);
  }, [loadSupplementalWorkspace, taskId]);

  useEffect(() => {
    load()
      .catch((reason: Error) => setError(reason.message))
      .finally(() => setLoading(false));
  }, [load]);

  const articleBusy = Boolean(selecting || switchingTheme || restoring || sourceImageBusy || publicationBusy);
  const imagesBusy = imageBusy.length > 0;
  const deskBusy = articleBusy || imagesBusy || Boolean(coverBusy);
  useLayoutEffect(() => {
    // Reviewing one type of media does not acknowledge the other.
    if (articleBusy) setReturnNotice(null);
    else if (imagesBusy || coverBusy) {
      setReturnNotice(current => {
        if (!imagesBusy && current?.imageId) return { imageId: current.imageId };
        if (!coverBusy && current?.coverId) return { coverId: current.coverId };
        return null;
      });
    }
  }, [articleBusy, imagesBusy, coverBusy]);
  useLayoutEffect(() => {
    // Invalidate in-flight reads on navigation, local actions and newer snapshots.
    return () => { returnRequest.current++; };
  }, [taskId, deskBusy, detail, imageReview, coverReview, contentEditor]);

  useWorkbenchReturn(async () => {
    const request = ++returnRequest.current;
    const editor = contentEditorRef.current;
    if (deskBusy || !detail) return;
    if (detail.task.active_publication_revision_id) {
      // Frozen articles have no live editor. Another window can still resume editing.
      const latest = await getTask(taskId).catch(() => null);
      if (latest && request === returnRequest.current && (latest.task.version !== detail.task.version
        || latest.task.active_publication_revision_id !== detail.task.active_publication_revision_id)) {
        await load().catch(() => undefined);
      }
      return;
    }
    if (!editor || !belongsToPlan(taskId, detail.task.selected_plan_id, editor)
      || (!imageReview && states.images === "loading") || (!coverReview && states.cover === "loading")) return;
    const metadata = publicationSync.current?.current() ?? detail.task.publication_draft_metadata;
    const focus = editFocusGeneration.current;
    const changed = await readWorkbenchChanges({
      detail, editor, images: imageReview, cover: coverReview, metadata,
    }).catch(() => null); // A transient failure must not clear the current proof.
    if (!changed || request !== returnRequest.current
      || editor !== contentEditorRef.current || themeChangeBusyRef.current || imageBusyRef.current.size
      || (publicationSync.current && metadata !== publicationSync.current.current())) return;
    if (changed.recoveryOnly) {
      if (!imageReview) {
        accept("images");
        returnedImages.current = changed.images;
        setImageReview(changed.images);
      }
      if (!coverReview) {
        accept("cover");
        setCoverReview(changed.cover);
      }
      return;
    }
    if (pendingContent.current.size || recovery.conflict.current || composingText.current
      || (changed.proof && focus !== editFocusGeneration.current) || publicationSync.current?.isDirty()
      || document.querySelector(".cover-crop-dialog, .light-edit-dialog[open]")) {
      setReturnNotice({ held: true });
      return;
    }
    const { proof, publication, images, cover, imageId, coverId } = changed;
    accept("images", "cover", "readiness");
    if (proof) accept("editor");
    if (publication) accept("revisions", "operations");
    publicationSync.current?.accept(changed.detail.task.publication_draft_metadata);
    setDetail(changed.detail);
    returnedImages.current = images;
    setImageReview(images);
    setCoverReview(cover);
    setPublicationReadiness(changed.readiness);
    if (publication) {
      setPublicationRevisions(publication[0]);
      setDraftOperations(publication[1]);
    }
    if (proof) {
      setSavedContentRevision(null);
      setPlanList(proof[0]);
      showEditor(proof[1]);
    }
    // Separate returns can deliver the two candidates in either order.
    setReturnNotice(current => ({
      imageId: imageId ?? images.items.flatMap(slot => slot.state.candidates).find(c => c.id === current?.imageId)?.id,
      coverId: coverId ?? cover.candidates.find(c => c.id === current?.coverId)?.id,
    }));
  });

  useEffect(() => {
    if (activeEditorTab !== "cover" || !savedContentRevision || !coverReview?.cover_source_status
        || !belongsToPlan(taskId, detail?.task.selected_plan_id, savedContentRevision, coverReview)) return;
    if (verifiedCover.current?.workspace === coverReview && verifiedCover.current.revision === savedContentRevision.revision) return;

    // Recheck only saved edits in a source-bound cover desk. Do not reload the editor/iframe.
    // A later edit, tab change or candidate action supersedes this exact workspace snapshot.
    let superseded = false;
    void read("cover", () => getCoverWorkspace(taskId, coverReview.plan_id), next => {
      verifiedCover.current = { workspace: next, revision: savedContentRevision.revision };
      setCoverReview(current => current === coverReview ? next : current);
    }, () => !superseded);
    return () => { superseded = true; };
  }, [activeEditorTab, coverReview, detail?.task.selected_plan_id, read, savedContentRevision, taskId]);

  useEffect(() => {
    if (activeEditorTab !== "images" || !savedContentRevision || !imageReview?.items.length
        || !belongsToPlan(taskId, detail?.task.selected_plan_id, savedContentRevision, imageReview)
        || imageReview.content_revision === undefined
        || imageReview.content_revision >= savedContentRevision.revision) return;
    // Only refresh the visible image desk, never the editor or a newer candidate list.
    let superseded = false;
    void read("images", () => getImageSlots(taskId, imageReview.plan_id), next => {
      if (next.content_revision !== undefined && next.content_revision >= savedContentRevision.revision) {
        setImageReview(current => current === imageReview ? next : current);
      }
    }, () => !superseded);
    return () => { superseded = true; };
  }, [activeEditorTab, detail?.task.selected_plan_id, imageReview, read, savedContentRevision, taskId]);

  async function handleSelection(plan: VisualPlan) {
    if (!detail) return;
    setSelecting(plan.id);
    setError("");
    setNotice("");
    try {
      const wasSelected = detail.task.selected_plan_id;
      await selectPlan(detail.task, plan.id);
      await load();
      setActiveEditorTab("themes");
      setNotice(wasSelected && wasSelected !== plan.id ? "方案已切换；没有重新调用规划器。" : "方案已选中，可以继续进入下一阶段。 ");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "选择方案失败");
    } finally {
      setSelecting("");
    }
  }

  async function handleThemeSwitch(plan: VisualPlan, visualSystem: string, refreshCurrent = false) {
    if (themeChangeBusyRef.current || (!refreshCurrent && visualSystem === (plan.visual_system ?? plan.style_mode))) return;
    themeChangeBusyRef.current = true;
    setSwitchingTheme(visualSystem);
    setError("");
    setNotice("");
    try {
      try {
        await flushInlineEditsRef.current?.();
      } catch (reason) {
        setError(`正文未保存，未切换主题。${reason instanceof Error ? reason.message : "请检查正文后重试。"}`);
        return;
      }
      const result = await switchPlanTheme(taskId, plan.id, visualSystem, plan.revision, refreshCurrent);
      recordThemePreview(result.plan, refreshCurrent ? "已更新" : "已切换为");
      setPlanList((current) => current ? {
        ...current,
        plans: current.plans.map((item) => item.id === result.plan.id ? result.plan : item),
      } : current);
      if (detail?.task.selected_plan_id === plan.id) {
        setPublicationReadiness(null);
        await refreshImageReview(plan.id);
      }
      if (refreshCurrent) setNotice("主题渲染已更新，正文、组件和已有图片均已保留。请检查预览后重新确认最终版本。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "切换主题失败");
    } finally {
      themeChangeBusyRef.current = false;
      setSwitchingTheme("");
    }
  }

  async function handleUndoTheme(plan: VisualPlan) {
    if (themeChangeBusyRef.current || plan.can_undo_theme !== true) return;
    themeChangeBusyRef.current = true;
    setRestoring(plan.id);
    setError("");
    setNotice("");
    try {
      try {
        await flushInlineEditsRef.current?.();
      } catch (reason) {
        setError(`正文未保存，未撤销主题切换。${reason instanceof Error ? reason.message : "请检查正文后重试。"}`);
        return;
      }
      const result = await undoThemeSwitch(taskId, plan.id, plan.revision);
      recordThemePreview(result.plan, "已切回");
      setPlanList((current) => current ? {
        ...current,
        plans: current.plans.map((item) => item.id === result.plan.id ? result.plan : item),
      } : current);
      if (detail?.task.selected_plan_id === plan.id) {
        setPublicationReadiness(null);
        await refreshImageReview(plan.id);
      }
      if (activeEditorTab !== "themes") {
        setNotice(`已切回「${result.plan.visual_system_metadata?.label ?? result.plan.visual_system ?? result.plan.style_mode}」。正文、配图和封面构思已保留。`);
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "撤销主题切换失败");
    } finally {
      themeChangeBusyRef.current = false;
      setRestoring("");
    }
  }

  function recordThemePreview(plan: VisualPlan, label: string) {
    setFocusSlotByPlan((current) => ({ ...current, [plan.id]: "" }));
    setThemeReceipt({ theme: plan.visual_system ?? plan.style_mode, label });
    const editor = contentEditorRef.current;
    if (editor?.plan_id !== plan.id) return;
    // The new artifact already contains the flushed revision. Do not let the
    // editor's blur callback replace it with the previous theme's artifact.
    appliedContentRevisionRef.current = editor.revision;
    previewInlineEditingRef.current = false;
    const next = { ...editor, preview_url: plan.preview_url };
    contentEditorRef.current = next;
    setContentEditor(next);
  }

  async function refreshImageReview(planId: string, previewChanged = true) {
    // The mutation already succeeded. A failed GET must never ask for another write.
    await Promise.all([
      readImages(planId), readCover(planId),
      previewChanged && readEditor(),
      detail?.task.selected_plan_id === planId && readReadiness(),
    ]);
  }


  async function handleImageGenerate(plan: VisualPlan, slot: ImageSlotReview) {
    const key = `${slot.image_slot_id}:generate`;
    if (imageBusyRef.current.has(slot.image_slot_id)) return;
    imageBusyRef.current.add(slot.image_slot_id);
    const modelCandidateCount = slot.state.candidates.filter((candidate) => candidate.provider !== "manual_upload").length;
    setImageBusy((current) => [...current, key]);
    setError("");
    setNotice("");
    try {
      await generateImageCandidate(
        taskId,
        plan.id,
        slot.image_slot_id,
        slot.state.image_revision,
        modelCandidateCount ? "regenerate" : "start",
        slot.purpose === "atmosphere" && slot.source_status === "source_changed"
          ? slot.current_source_fingerprint : undefined,
      );
      await refreshImageReview(plan.id, false);
      setFocusSlotByPlan((current) => ({ ...current, [plan.id]: slot.image_slot_id }));
      setNotice(modelCandidateCount ? `已生成候选 ${modelCandidateCount + 1}，原采纳图片没有被覆盖。` : "第一张候选已生成，请确认后再采用。 ");
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "生成图片候选失败";
      try {
        await refreshImageReview(plan.id, false);
      } catch {
        // 保留原始 Provider 错误，避免刷新错误覆盖真正失败原因。
      }
      setError(message);
    } finally {
      imageBusyRef.current.delete(slot.image_slot_id);
      setImageBusy((current) => current.filter((item) => item !== key));
    }
  }

  async function handleImageAccept(
    plan: VisualPlan,
    slot: ImageSlotReview,
    candidate: ImageCandidate,
    textVerified: boolean,
  ) {
    const key = `${slot.image_slot_id}:accept`;
    if (imageBusyRef.current.has(slot.image_slot_id)) return;
    imageBusyRef.current.add(slot.image_slot_id);
    setImageBusy((current) => [...current, key]);
    setError("");
    setNotice("");
    try {
      await acceptImageCandidate(
        taskId,
        plan.id,
        slot.image_slot_id,
        candidate.id,
        slot.state.image_revision,
        textVerified,
      );
      setFocusSlotByPlan((current) => ({ ...current, [plan.id]: slot.image_slot_id }));
      await refreshImageReview(plan.id);
      setNotice("图片已采用，预览已定位到对应插入位置。 ");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "采用图片失败");
    } finally {
      imageBusyRef.current.delete(slot.image_slot_id);
      setImageBusy((current) => current.filter((item) => item !== key));
    }
  }

  async function handleImageSkip(plan: VisualPlan, slot: ImageSlotReview) {
    const key = `${slot.image_slot_id}:skip`;
    if (imageBusyRef.current.has(slot.image_slot_id)) return;
    imageBusyRef.current.add(slot.image_slot_id);
    setImageBusy((current) => [...current, key]);
    setError("");
    setNotice("");
    try {
      await skipImageSlot(taskId, plan.id, slot.image_slot_id, slot.state.image_revision);
      setFocusSlotByPlan((current) => ({ ...current, [plan.id]: slot.image_slot_id }));
      await refreshImageReview(plan.id);
      setNotice("已跳过这个图片槽；图片不是发布阻断项。 ");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "跳过图片槽失败");
    } finally {
      imageBusyRef.current.delete(slot.image_slot_id);
      setImageBusy((current) => current.filter((item) => item !== key));
    }
  }

  async function handleImageReplace(plan: VisualPlan, slot: ImageSlotReview, file: File) {
    const key = `${slot.image_slot_id}:replace`;
    if (imageBusyRef.current.has(slot.image_slot_id)) return;
    imageBusyRef.current.add(slot.image_slot_id);
    setImageBusy((current) => [...current, key]);
    setError("");
    setNotice("");
    try {
      await replaceImageSlot(taskId, plan.id, slot.image_slot_id, slot.state.image_revision, file);
      setFocusSlotByPlan((current) => ({ ...current, [plan.id]: slot.image_slot_id }));
      await refreshImageReview(plan.id);
      setNotice("人工图片已替换并自动采用，预览已更新。 ");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "上传替换图片失败");
    } finally {
      imageBusyRef.current.delete(slot.image_slot_id);
      setImageBusy((current) => current.filter((item) => item !== key));
    }
  }

  function acceptCover(next: CoverWorkspace) {
    accept("cover");
    setCoverReview(next);
  }

  async function handleCoverGenerate(plan: VisualPlan) {
    if (!detail) return;
    setCoverBusy("generate");
    setError("");
    setNotice("");
    try {
      try {
        await flushInlineEditsRef.current?.();
      } catch (reason) {
        setError(`正文未保存，未生成封面。${reason instanceof Error ? reason.message : "请检查正文后重试。"}`);
        return;
      }
      const { task } = await getTask(taskId);
      if (task.selected_plan_id !== plan.id) {
        setError("当前方案已变更，未生成封面。请刷新工作台后重试。");
        return;
      }
      acceptCover(await generateCoverCandidate(task, plan.id));
      setNotice("已生成一张候选，点「采用」即可设为封面。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "生成封面候选失败");
    } finally {
      setCoverBusy("");
    }
  }

  async function handleCoverReuse(plan: VisualPlan, source: CoverReuseSource) {
    if (!detail) return;
    setCoverBusy(`reuse:${source.source_id}`);
    setError("");
    try {
      acceptCover(await reuseCoverCandidate(detail.task, plan.id, source.source_type, source.source_id));
      setNotice("正文图片已复制为独立封面候选，正文原图没有被修改。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "复用正文图片失败");
    } finally {
      setCoverBusy("");
    }
  }

  async function handleCoverFallback(plan: VisualPlan) {
    if (!detail) return;
    setCoverBusy("fallback");
    setError("");
    try {
      acceptCover(await useThemeFallbackCover(detail.task, plan.id));
      await load();
      setNotice("已采用主题封面。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "使用主题封面失败");
    } finally {
      setCoverBusy("");
    }
  }

  async function handleCoverSelect(plan: VisualPlan, candidate: CoverCandidate) {
    if (!detail) return;
    setCoverBusy(`select:${candidate.id}`);
    setError("");
    try {
      await selectCoverCandidate(detail.task, plan.id, candidate.id);
      await load();
      setNotice("已采用这张封面。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "采用封面失败");
    } finally {
      setCoverBusy("");
    }
  }

  async function handleCoverCrop(
    plan: VisualPlan,
    candidate: CoverCandidate,
    transform: { scale: number; offsetX: number; offsetY: number },
  ) {
    if (!detail) return;
    setCoverBusy(`crop:${candidate.id}`);
    setError("");
    try {
      acceptCover(await cropCoverCandidate(detail.task, plan.id, candidate.id, transform));
      await load();
      setNotice("封面显示区已保存并自动采用，候选原图保持不变。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存封面显示区失败");
      throw reason;
    } finally {
      setCoverBusy("");
    }
  }

  async function handleCoverUpload(file: File) {
    if (!detail) return;
    const finding = detail.input_summary.preflight_report?.findings.find((item) =>
      ["missing_cover", "placeholder_cover", "cover_requires_import"].includes(item.code),
    );
    if (!finding) {
      setError("当前任务暂不支持上传封面，请刷新后重试。");
      return;
    }
    setCoverBusy("upload");
    setError("");
    try {
      await replacePreflightAsset(detail.task, finding.code, finding.block_id, file);
      await load();
      setNotice("已将上传的图片设为封面。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "上传封面失败");
    } finally {
      setCoverBusy("");
    }
  }

  async function handleSourceImageImport(finding: PreflightFinding, file: File) {
    if (!detail || !finding.block_id || sourceImageBusy) return;
    setSourceImageBusy(finding.block_id);
    setError("");
    setNotice("");
    try {
      await flushInlineEditsRef.current?.();
      const update = await replacePreflightAsset(
        detail.task,
        finding.code,
        finding.block_id,
        file,
      );
      // Asset mutations return updated fields, not the GET detail's review path and actions.
      setDetail(current => current ? { ...current, ...update } : current);
      if (update.task.selected_plan_id) {
        await refreshImageReview(update.task.selected_plan_id);
      }
      setNotice("原稿图片已导入。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "上传替换图片失败");
    } finally {
      setSourceImageBusy(null);
    }
  }

  async function handlePublicationAutosave(metadata: PublicationMetadata, expected: PublicationMetadata) {
    return (await savePublicationDraft(taskId, metadata, expected)).metadata;
  }

  async function handleContentSave(target: PreviewEditTarget, content: EditableContentValue) {
    const current = contentEditorRef.current;
    if (!current) throw new Error("文字编辑器尚未就绪，请刷新后重试");
    if (recovery.conflict.current) throw new Error("请先查看新版，未覆盖其他窗口的修改");
    const blockId = target.kind === "blocks" ? target.blockIds[0] : undefined;
    const next = await saveContentEdit(taskId, {
      expected_revision: current.revision,
      expected_delivery_guard: current.delivery_guard,
      target: target.kind === "title" ? "title" : "block",
      block_id: blockId,
      content,
    }).catch(reason => {
      if (reason instanceof ContentEditConflict) recovery.markConflict();
      throw reason;
    });
    acceptContentSave(next);
    if (target.kind === "title" && typeof content === "string") {
      setDetail((currentDetail) => currentDetail ? {
        ...currentDetail,
        task: { ...currentDetail.task, title: content.trim() },
      } : currentDetail);
    }
  }

  function acceptContentSave(next: ContentEditorDocument) {
    accept("editor");
    contentEditorRef.current = next;
    setContentEditor(next);
    setSavedContentRevision({ task_id: next.task_id, plan_id: next.plan_id, revision: next.revision });
    if (!previewInlineEditingRef.current && !themeChangeBusyRef.current) applyContentPreview(next);
  }

  async function handleLightEditRestore(reviewed: ContentEditorDocument, ids: string[]) {
    await flushInlineEditsRef.current?.();
    // Confirmation belongs to the displayed comparison, not the latest GET.
    if (reviewed !== contentEditorRef.current || !reviewedBodyGuard(taskId, activePlan, reviewed)
      || pendingContent.current.size || composingText.current || recovery.conflict.current || themeChangeBusyRef.current) {
      throw new ContentEditConflict("当前正文已变化，请重新查看修改后再恢复。");
    }
    const next = await restoreContentEdits(reviewed, ids);
    acceptContentSave(next);
  }

  function applyContentPreview(next: ContentEditorDocument) {
    if (appliedContentRevisionRef.current >= next.revision) return;
    appliedContentRevisionRef.current = next.revision;
    setPlanList(plans => withEditorPreview(plans, next));
    setContentPreviewRefreshToken(next.revision);
  }

  function handleInlineEditingChange(editing: boolean) {
    if (editing) editFocusGeneration.current++;
    previewInlineEditingRef.current = editing;
    if (!editing && !themeChangeBusyRef.current && contentEditorRef.current) applyContentPreview(contentEditorRef.current);
  }

  async function flushBeforeLeavingProof() {
    const focus = editFocusGeneration.current;
    try {
      await flushInlineEditsRef.current?.();
      // Do not switch away if the user started editing again during a slow save.
      return focus === editFocusGeneration.current;
    } catch (reason) {
      setContentSaveState("error");
      setContentSaveMessage(reason instanceof Error ? reason.message : "正文保存失败，请重试");
      return false;
    }
  }

  function reviewedBody() {
    // A click may flush the author's own typing. Never fetch a replacement
    // guard from the server here: it could belong to a different window.
    const guard = reviewedBodyGuard(taskId, activePlan, contentEditorRef.current);
    if (!guard) {
      throw new DeliveryConflict("当前预览和稿件版本不一致。");
    }
    return guard;
  }

  async function handleFreezePublication(flushMetadata: () => Promise<PublicationMetadata>) {
    if (!detail) return;
    setDeliveryConflict("");
    setPublicationBusy("freeze");
    setError("");
    setNotice("");
    try {
      await flushInlineEditsRef.current?.();
    } catch {
      setError("正文还未保存，请先重试保存正文，再交付最终版本。");
      setPublicationBusy("");
      return;
    }
    const proof = contentEditorRef.current;
    let metadata: PublicationMetadata;
    try {
      metadata = await flushMetadata();
    } catch {
      setError("发布信息还未保存，请检查发布详情后重试。");
      setPublicationBusy("");
      return;
    }
    try {
      // A text autosave acknowledges the body only. A cover changed elsewhere
      // must still conflict until the author actually opens that version.
      const cover = detail.delivery_guard;
      if (!cover || contentEditorRef.current !== proof) throw new DeliveryConflict("当前稿件尚未确认。");
      const frozen = await freezePublication(detail.task, metadata, {
        ...reviewedBody(), cover_hash: cover.cover_hash,
      });
      if (wechatPublisher?.ready) {
        setPublicationBusy("publish");
        const result = await createWechatDraft(frozen.task, frozen.revision);
        await load();
        if (result.operation.status === "succeeded") {
          setNotice(draftSuccess(frozen.revision, "最终版本已保存，并创建微信公众号草稿。请到公众号后台完成最终审核。"));
        } else if (result.operation.status === "unknown") {
          setError("最终版本已保存，但草稿创建结果未知。请先到公众号草稿箱核对，不要重复点击。");
        } else {
          setError(result.operation.last_error?.message ?? "最终版本已保存，但微信公众号草稿创建失败");
        }
      } else {
        await load();
        setNotice("最终版本已保存到本地，可以复制图文或下载交付包。");
      }
      window.requestAnimationFrame(() => document.getElementById("publication-console")?.scrollIntoView({ block: "start" }));
    } catch (reason) {
      if (reason instanceof DeliveryConflict) {
        setDeliveryConflict("稿件或发布信息已有新版。本次未保存最终版本，也未创建草稿。");
        return;
      }
      await load().catch(() => undefined);
      setError(reason instanceof Error ? reason.message : "保存最终版本失败");
    } finally {
      setPublicationBusy("");
    }
  }

  async function handlePublishToWechat(revision: PublicationRevision) {
    if (!detail) return;
    setPublicationBusy("publish");
    setError("");
    setNotice("");
    try {
      const result = await createWechatDraft(detail.task, revision);
      await load();
      if (result.operation.status === "succeeded") {
        setNotice(draftSuccess(revision, "微信公众号草稿已创建，请到后台完成最终审核和发布。"));
      } else if (result.operation.status === "unknown") {
        setError("发布结果未知，请先到公众号草稿箱核对，不要重复点击。");
      } else {
        setError(result.operation.last_error?.message ?? "微信公众号草稿创建失败");
      }
    } catch (reason) {
      await load().catch(() => undefined);
      setError(reason instanceof Error ? reason.message : "微信公众号草稿创建失败");
    } finally {
      setPublicationBusy("");
    }
  }

  async function handleCopyWorkingArticle() {
    setPublicationBusy("copy-working");
    setDeliveryConflict("");
    setError("");
    setNotice("");
    try {
      if (!supportsRichClipboard()) {
        throw new Error("当前浏览器不支持图文剪贴板，尚未复制。请换用支持富文本复制的浏览器。");
      }
      const payload = await copyRichArticle(async () => {
        try {
          await flushInlineEditsRef.current?.();
        } catch (reason) {
          throw new Error(`正文未保存，尚未复制：${reason instanceof Error ? reason.message : "请检查正文后重试。"}`);
        }
        return getWorkingClipboardPayload(reviewedBody());
      });
      const reminder = payload.video_poster_count ? `${videoReminder(payload.video_poster_count)}。` : "";
      setNotice(`图文已复制。${reminder}${payload.motion_warning ?? "请在公众号后台粘贴正文，标题和封面在后台填写。"}`);
    } catch (reason) {
      if (reason instanceof DeliveryConflict) {
        setDeliveryConflict("正文、主题或配图已有新版。本次未复制。");
        return;
      }
      if (publicationReadiness?.blockers.some(item => item.code === "source_image_not_controlled")) {
        enterWorkbench("source-images");
      }
      setError(workingCopyError(reason, Boolean(wechatPublisher?.ready)));
    } finally {
      setPublicationBusy("");
    }
  }

  async function handleCopyPublication(revision: PublicationRevision, uploadImages = false) {
    setPublicationBusy("copy");
    setError("");
    setNotice("");
    if (!uploadImages) setCopyFallbackRevisionId(null);
    const richClipboard = supportsRichClipboard();
    try {
      if (!richClipboard) {
        throw new Error("当前浏览器不支持图文剪贴板，尚未复制。请换用支持富文本复制的浏览器，或下载交付包。");
      }
      const payload = await copyRichArticle(() => getClipboardPayload(revision.id, uploadImages));
      setCopyFallbackRevisionId(null);
      const reminder = payload.video_poster_count ? `${videoReminder(payload.video_poster_count)}。` : "";
      setNotice(`图文已复制${payload.image_count ? `（含 ${payload.image_count} 处图片）` : ""}。${reminder}${payload.warnings.length ? payload.warnings.join(" ") : "粘贴到公众号后台后，请保存并检查手机预览。"}`);
    } catch (reason) {
      if (richClipboard && !uploadImages) setCopyFallbackRevisionId(revision.id);
      if (reason instanceof DOMException && ["NotAllowedError", "SecurityError"].includes(reason.name)) {
        setError("浏览器未允许此次图文复制，尚未复制。请保持页面在前台，检查剪贴板权限后重试；也可换用支持图文复制的浏览器，或下载交付包。");
      } else if (reason instanceof DOMException && reason.name === "NotSupportedError") {
        setError("当前浏览器不支持所需的图文复制格式，尚未复制。请换用支持富文本剪贴板的浏览器，或下载交付包。");
      } else {
        setError(reason instanceof Error ? reason.message : "复制正文失败，请重试或下载交付包。");
      }
    } finally {
      setPublicationBusy("");
    }
  }

  async function handleRetryWechatDraft(operation: DraftOperation) {
    if (!detail) return;
    setPublicationBusy("retry");
    setError("");
    setNotice("");
    try {
      const result = await retryWechatDraft(detail.task, operation);
      await load();
      if (result.operation.status === "succeeded") {
        setNotice(draftSuccess(activeRevision, "微信公众号草稿已创建，请到后台完成最终审核和发布。"));
      } else if (result.operation.status === "unknown") {
        setError("重试结果未知，请先到公众号草稿箱核对，不要再次重试。");
      } else {
        setError(result.operation.last_error?.message ?? "微信公众号草稿重试失败");
      }
    } catch (reason) {
      await load().catch(() => undefined);
      setError(reason instanceof Error ? reason.message : "微信公众号草稿重试失败");
    } finally {
      setPublicationBusy("");
    }
  }

  async function handleResolveUnknownDraft(
    operation: DraftOperation,
    outcome: "confirmed_succeeded" | "confirmed_not_created",
  ) {
    if (!detail) return;
    const confirmed = window.confirm(
      outcome === "confirmed_succeeded"
        ? "请确认：你已经在微信公众号后台找到这篇草稿。确认后系统会把本次交付记为完成。"
        : "请确认：你已经在微信公众号后台搜索并确认没有这篇草稿。确认后会解除锁定，并允许重新保存。",
    );
    if (!confirmed) return;
    setPublicationBusy("resolve-unknown");
    setError("");
    setNotice("");
    try {
      await resolveUnknownDraft(detail.task, operation, outcome);
      await load();
      setNotice(
        outcome === "confirmed_succeeded"
          ? draftSuccess(activeRevision, "已记录后台核对结果：草稿存在，本次交付已完成。", "已记录后台核对结果：草稿存在。")
          : "已记录后台核对结果：未发现草稿，锁定已解除，现在可以重新保存。",
      );
    } catch (reason) {
      await load().catch(() => undefined);
      setError(reason instanceof Error ? reason.message : "记录后台核对结果失败");
    } finally {
      setPublicationBusy("");
    }
  }

  async function handleContinueEditing(revision: PublicationRevision) {
    if (!detail) return;
    setPublicationBusy("continue");
    setError("");
    setNotice("");
    try {
      await continueEditingPublication(detail.task, revision.id);
      setReturningToEdit(true);
      await load();
      setNotice("旧冻结版本已保留并失效；现在可以继续修改工作稿。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "恢复编辑失败");
    } finally {
      setPublicationBusy("");
    }
  }

  function focusedPreviewUrl(plan: VisualPlan) {
    const url = absoluteApiUrl(plan.preview_url);
    const slotId = focusSlotByPlan[plan.id];
    return slotId ? `${url}#${slotId}` : url;
  }

  function enterWorkbench(tab: "images" | "cover" | "source-images") {
    setActiveEditorTab(tab === "source-images" ? "images" : tab);
    window.requestAnimationFrame(() => {
      const section = (tab === "source-images" && document.getElementById("source-image-imports"))
        || document.getElementById("editor-workbench");
      section?.scrollIntoView({
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
        block: "start",
      });
    });
  }

  function locateCandidate(tab: "images" | "cover", id: string) {
    setActiveEditorTab(tab);
    setReturnNotice(current => current?.imageId && current.coverId
      ? tab === "images" ? { coverId: current.coverId } : { imageId: current.imageId }
      : null);
    window.requestAnimationFrame(() => {
      const card = document.getElementById(tab + "-candidate-" + id);
      card?.focus({ preventScroll: true });
      card?.scrollIntoView({ block: "center" });
    });
  }

  if (loading) {
    return <main className="review-loading" role="status">正在装订推荐稿…</main>;
  }

  if (error && !detail) {
    return <main className="review-loading"><p role="alert">{error}</p><Link href="/tasks">返回最近任务</Link></main>;
  }

  if (!detail) return null;
  if (!detail.review_path) {
    return <main className="review-loading"><p>这个任务还没有可审核的稿件。</p><Link href="/tasks">返回最近任务</Link></main>;
  }

  const activePlan = planList?.plans.find((item) => item.id === detail.task.selected_plan_id)
    ?? planList?.plans[0]
    ?? null;
  const activePlanSelected = Boolean(activePlan && detail.task.selected_plan_id === activePlan.id);
  const proofHash = activePlan && new URL(activePlan.preview_url, window.location.href).searchParams.get("expected_body_hash");
  const proofMismatch = activePlanSelected && contentEditor && !switchingTheme && !restoring
    && !reviewedBodyGuard(taskId, activePlan, contentEditor);
  const proofReady = Boolean(proofHash && visibleBodyHash === proofHash && contentEditor && !proofMismatch && states.editor === "ready"
    && !switchingTheme && !restoring && !selecting && !sourceImageBusy && !imageBusy.some(key => !key.endsWith(":generate"))
    && (!coverBusy || coverBusy === "generate" || coverBusy.startsWith("reuse:")));
  // A generic revision (e.g. editing a cover concept) is not a theme switch.
  const undoTheme = activePlan?.can_undo_theme === true ? () => handleUndoTheme(activePlan) : undefined;
  const themeOptions: NonNullable<VisualPlan["visual_system_metadata"]>["available_visual_systems"] = activePlan?.visual_system_metadata?.available_visual_systems?.length
    ? activePlan.visual_system_metadata.available_visual_systems
    : Object.entries(styleLabels).slice(3).map(([value, label]) => ({ value, label, description: "", recent_use_count: 0 }));
  const currentTheme = activePlan?.visual_system ?? activePlan?.style_mode ?? "";
  const currentThemeLabel = themeOptions.find((theme) => theme.value === currentTheme)?.label
    ?? activePlan?.visual_system_metadata?.label ?? styleLabels[currentTheme] ?? currentTheme;
  const resolvedImageCount = imageReview?.items.filter(
    (item) => Boolean(item.state.selected_candidate_id) || item.state.status === "skipped",
  ).length ?? 0;
  const totalImageCount = imageReview?.items.length ?? 0;
  const coverStatusLabel = coverReview?.selected_cover ? "已完成" : "待选择";
  // A failed GET is not evidence that the task is editable or that a draft was never sent.
  const frozenId = detail.task.active_publication_revision_id;
  const activeRevision = publicationRevisions.find(item => item.id === frozenId) ?? null;
  const operationsReady = states.operations === "ready";
  const activeDraftOperation = !operationsReady ? null : draftOperations.find(
    (item) => item.revision_id === activeRevision?.id && item.status !== "superseded",
  ) ?? null;
  const workingCopyVisible = Boolean(activePlanSelected && !frozenId);
  const retryPanel = (key: keyof typeof states, label: string, retry: () => Promise<void>, message?: string) =>
    states[key] === "failed" || states[key] === "retrying"
      ? <PanelRetry label={label} message={message} pending={states[key] === "retrying"} retry={() => {
          returnRequest.current++;
          return retry();
        }} />
      : null;
  const publisherRetry = retryPanel("publisher", "微信配置", readPublisher,
    frozenId ? "微信配置暂时无法读取。" : "微信配置暂时无法读取，保存最终版本只会保存到本地。");
  const coverRetry = activePlan && retryPanel("cover", "封面", () => readCover(activePlan.id));
  const imagesRetry = activePlan && retryPanel("images", "配图", () => readImages(activePlan.id));
  const { missing: missingSourceImages, total: sourceCount } = sourceImageImports(detail.input_summary.preflight_report?.findings ?? []);
  const imageStatusLabel = imagesRetry ? "待重试"
    : missingSourceImages.length ? `${missingSourceImages.length} 张原图待导入`
    : !imageReview ? "加载中"
    : totalImageCount ? `${resolvedImageCount}/${totalImageCount}`
    : sourceCount ? `${sourceCount} 张原图` : "无需审核";

  return (
    <main className={`review-page${activePlan && !frozenId ? " review-page-workbench" : ""}`}>
      <header className={`review-topbar${workingCopyVisible ? " review-topbar-with-copy" : ""}`}>
        <Link className="back-link" href="/tasks"><BackIcon />最近任务</Link>
        <div className="review-title">
          <p>VISUAL REVIEW / {taskId.slice(0, 8).toUpperCase()}</p>
          <h1>{detail.task.title}</h1>
        </div>
        <div className="review-topbar-actions">
          <LocalSettingsLink className="review-settings-link" />
          {workingCopyVisible && activePlan ? (
            <button
              className={`working-copy-button${wechatPublisher?.ready ? "" : " working-copy-primary"}`}
              type="button"
              disabled={!proofReady || Boolean(publicationBusy)}
              onClick={() => void handleCopyWorkingArticle()}
              title="复制正文、已采用的图片和排版，不需要封面"
            >
              <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.3" aria-hidden="true">
                <rect x="5" y="5" width="9" height="9" rx="1" />
                <path d="M11 5V3a1 1 0 0 0-1-1H3a1 1 0 0 0-1 1v7a1 1 0 0 0 1 1h2" />
              </svg>
              {publicationBusy === "copy-working" ? "正在复制…" : "复制图文"}
            </button>
          ) : null}
          {detail.task.selected_plan_id && !frozenId ? (
            <PublicationPanel
              syncRef={publicationSync}
              busy={publicationBusy}
              bundleUrl={null}
              operation={activeDraftOperation}
              publisher={wechatPublisher}
              publisherPending={states.publisher === "loading" || states.publisher === "retrying"}
              checkFailed={states.readiness === "failed" || states.editor === "failed"}
              readiness={publicationReadiness?.ready && !proofReady ? null : publicationReadiness}
              revision={null}
              task={detail.task}
              onAutosave={handlePublicationAutosave}
              onContinueEditing={() => Promise.resolve()}
              onCopy={() => Promise.resolve()}
              onFreeze={handleFreezePublication}
              onReviewBlocker={enterWorkbench}
              onPublish={() => Promise.resolve()}
              onRetry={() => Promise.resolve()}
              onResolveUnknown={() => Promise.resolve()}
            />
          ) : (
            <StatusPill status={detail.task.status} />
          )}
        </div>
      </header>

      {planList && !frozenId ? (
        <>
          {activePlan ? (
            <section className="editor-workbench" id="editor-workbench" aria-label={`${activePlan.plan_name} 编辑工作台`}>
              <aside className="editor-controls">
                <div className="workbench-mode-tabs" role="tablist" aria-label="切换编辑内容">
                  <button
                    aria-controls="workbench-theme-picker"
                    aria-selected={activeEditorTab === "themes"}
                    className={activeEditorTab === "themes" ? "active" : ""}
                    id="workbench-theme-tab"
                    onClick={() => setActiveEditorTab("themes")}
                    role="tab"
                    type="button"
                  >
                    <span>01</span>
                    <strong>主题选择</strong>
                  </button>
                  <button
                    aria-selected={activeEditorTab === "images"}
                    className={activeEditorTab === "images" ? "active" : ""}
                    onClick={() => enterWorkbench("images")}
                    role="tab"
                    type="button"
                  >
                    <span>02</span>
                    <strong>配图审核</strong>
                    <small>{imageStatusLabel}</small>
                  </button>
                  <button
                    aria-selected={activeEditorTab === "cover"}
                    className={activeEditorTab === "cover" ? "active" : ""}
                    onClick={() => enterWorkbench("cover")}
                    role="tab"
                    type="button"
                  >
                    <span>03</span>
                    <strong>文章封面</strong>
                    <small>{coverRetry ? "待重试" : coverReview ? coverStatusLabel : "加载中"}</small>
                  </button>
                </div>

                <VideoPosterNote posters={detail.video_posters} />
                {returnNotice && (
                  <div className="workbench-return-notice" role="status">
                    {returnNotice.held ? (
                      <>
                        <span>有新内容，已保留你的修改。</span>
                        <a href={window.location.href} target="_blank" rel="noopener">另开窗口查看</a>
                      </>
                    ) : (
                      <>
                        <span>{returnNotice.imageId || returnNotice.coverId ? "有新图片" : "稿件已更新"}</span>
                        {returnNotice.imageId && <button type="button" onClick={() => locateCandidate("images", returnNotice.imageId!)}>查看配图</button>}
                        {returnNotice.coverId && <button type="button" onClick={() => locateCandidate("cover", returnNotice.coverId!)}>查看封面</button>}
                      </>
                    )}
                    <button type="button" aria-label="关闭更新提示" onClick={() => setReturnNotice(null)}>×</button>
                  </div>
                )}
                <div className={`editor-control-scroll${activeEditorTab === "themes" ? " editor-theme-scroll" : ""}`}>
                  <div aria-labelledby="workbench-theme-tab" hidden={activeEditorTab !== "themes"} id="workbench-theme-picker" role="tabpanel">
                    <ThemeQuickPick
                      activeTheme={currentTheme}
                      activeThemeLabel={currentThemeLabel}
                      changeLabel={themeReceipt?.theme === currentTheme ? themeReceipt.label : undefined}
                      busy={Boolean(switchingTheme || restoring)}
                      onPick={(theme) => void handleThemeSwitch(activePlan, theme)}
                      onRefresh={activePlan.render_refresh_available ? () => void handleThemeSwitch(activePlan, currentTheme, true) : undefined}
                      onUndo={undoTheme}
                      options={themeOptions}
                      pendingTheme={switchingTheme}
                      previewId={`preview-${activePlan.id}`}
                      restoring={Boolean(restoring)}
                    />
                    {!activePlanSelected && (
                      <div className="image-locked-panel">
                        <button disabled={Boolean(selecting || switchingTheme || restoring)} onClick={() => handleSelection(activePlan)} type="button">
                          {selecting === activePlan.id ? "保存中…" : "选定这篇旧任务方案"}
                        </button>
                      </div>
                    )}
                  </div>
                  {activePlanSelected && activeEditorTab === "images" ? (
                    <SourceImageImports busyBlockId={sourceImageBusy} missing={missingSourceImages} onImport={handleSourceImageImport} />
                  ) : null}
                  {activeEditorTab === "themes" ? null : !activePlanSelected ? (
                    <div className="image-locked-panel">
                      <span>EDITORIAL DESK LOCKED</span>
                      <h3>先选定方案，再处理{activeEditorTab === "cover" ? "封面" : "配图"}</h3>
                      <p>这是旧版本遗留的未选方案任务。选定后即可继续处理图片与封面。</p>
                      <button disabled={Boolean(selecting)} onClick={() => handleSelection(activePlan)} type="button">
                        {selecting === activePlan.id ? "选定中…" : `选定当前方案并进入${activeEditorTab === "cover" ? "封面" : "配图"}`}
                      </button>
                    </div>
                  ) : activeEditorTab === "images" ? (
                    <>
                      {imagesRetry}
                      <div hidden={Boolean(imagesRetry)}>
                        <ImageReviewPanel
                          taskId={taskId}
                          passive={returnedImages.current === imageReview}
                          busy={imageBusy}
                          onAccept={(slot, candidate, textVerified) =>
                            handleImageAccept(activePlan, slot, candidate, textVerified)
                          }
                          onGenerate={(slot) => handleImageGenerate(activePlan, slot)}
                          onReplace={(slot, file) => handleImageReplace(activePlan, slot, file)}
                          onUndoTheme={undoTheme}
                          onSkip={(slot) => handleImageSkip(activePlan, slot)}
                          plan={activePlan}
                          review={imageReview}
                        />
                      </div>
                    </>
                  ) : (
                    <>
                      {coverRetry}
                      {/* Keep an open crop dialog mounted if a background read fails. */}
                      <div hidden={Boolean(coverRetry)}>
                        <CoverReviewPanel
                          taskId={taskId}
                          busy={coverBusy}
                          onGenerate={() => handleCoverGenerate(activePlan)}
                          onFallback={() => handleCoverFallback(activePlan)}
                          onCrop={(candidate, transform) => handleCoverCrop(activePlan, candidate, transform)}
                          onReuse={(source) => handleCoverReuse(activePlan, source)}
                          onSelect={(candidate) => handleCoverSelect(activePlan, candidate)}
                          onUpload={handleCoverUpload}
                          review={coverReview}
                        />
                      </div>
                    </>
                  )}
                </div>
              </aside>

              <section className="preview-workspace" id={`preview-${activePlan.id}`} inert={Boolean(switchingTheme || restoring)}>
                {publisherRetry}
                {retryPanel("readiness", "交付检查", readReadiness)}
                {retryPanel("editor", "正文", () => readEditor(true), "正文编辑信息暂时无法加载。")}
                {recovery.panel}
                <ArticlePreviewViewport
                  initialMode={() => !returningToEdit && window.matchMedia("(min-width: 1101px)").matches
                    && !hasLocalBodyEdits(taskId, activePlan.id) ? "mobile" : "proof"}
                  beforeMobilePreview={activePlanSelected && contentEditor ? flushBeforeLeavingProof : undefined}
                  toolbarAction={activePlanSelected && contentEditor?.light_edits?.some(edit => edit.status === "active") && (
                    <LightEditReview
                      editor={contentEditor}
                      disabled={deskBusy || Boolean(proofMismatch) || states.editor !== "ready"}
                      beforeOpen={flushBeforeLeavingProof}
                      onRestore={handleLightEditRestore}
                    />
                  )}
                  editingEnabled={Boolean(activePlanSelected && contentEditor)}
                  editingMessage={contentSaveMessage}
                  editingState={contentSaveState}
                >
                  <ResilientPreviewFrame
                    themeKey={currentTheme}
                    contentRevision={contentPreviewRefreshToken}
                    editable={Boolean(activePlanSelected && contentEditor && !proofMismatch)}
                    editorDocument={contentEditor}
                    flushEditsRef={flushInlineEditsRef}
                    onDraft={contentEditor ? (target, value) => recovery.remember(contentEditorRef.current ?? contentEditor, target, value) : undefined}
                    onEditingChange={handleInlineEditingChange}
                    onCompositionChange={active => { composingText.current = active; }}
                    onProofLoaded={(hash, conflict) => {
                      setVisibleBodyHash(hash);
                      if (conflict) setDeliveryConflict("稿件已有新版，请核对后再交付。");
                    }}
                    onSave={handleContentSave}
                    onSaveStateChange={(state, message) => {
                      setContentSaveState(state);
                      setContentSaveMessage(message ?? "");
                    }}
                    src={focusedPreviewUrl(activePlan)}
                    title={`${activePlan.plan_name} 公众号移动端预览`}
                  />
                </ArticlePreviewViewport>
              </section>
            </section>
          ) : null}
        </>
      ) : null}

      {frozenId && (
        <>
          {publisherRetry}
          {retryPanel("operations", "草稿状态", readOperations, "暂时无法确认草稿状态，请核对后再继续。")}
          {retryPanel("revisions", "最终版本", () => readRevisions(frozenId))}
          {!activeRevision && states.revisions === "loading" && <p role="status">正在读取最终版本…</p>}
        </>
      )}
      {activeRevision ? (
        <div id="publication-console">
          <PublicationPanel
            busy={publicationBusy}
            bundleUrl={publicationBundleUrl(activeRevision.id)}
            copyFallbackAvailable={copyFallbackRevisionId === activeRevision.id}
            operationsReady={operationsReady}
            operation={activeDraftOperation}
            publisher={wechatPublisher}
            readiness={publicationReadiness}
            revision={activeRevision}
            task={detail.task}
            onAutosave={handlePublicationAutosave}
            onContinueEditing={() => activeRevision ? handleContinueEditing(activeRevision) : Promise.resolve()}
            onCopy={(uploadImages) => handleCopyPublication(activeRevision, uploadImages)}
            onFreeze={handleFreezePublication}
            onPublish={() => handlePublishToWechat(activeRevision)}
            onRetry={() => activeDraftOperation ? handleRetryWechatDraft(activeDraftOperation) : Promise.resolve()}
            onResolveUnknown={(outcome) => activeDraftOperation
              ? handleResolveUnknownDraft(activeDraftOperation, outcome)
              : Promise.resolve()}
          />
        </div>
      ) : null}

      {notice ? <div className="toast toast-success" role="status">{notice}</div> : null}
      {error ? <div className="toast toast-error" role="alert">{error}</div> : null}
      {(deliveryConflict || proofMismatch) && !frozenId && (
        <div className="toast toast-error" role="alert">
          {deliveryConflict || "当前稿件已更新，请核对后再交付。"} <a href={window.location.href} target="_blank" rel="noopener">查看新版</a>（在新窗口打开，保留这里的输入）
        </div>
      )}
    </main>
  );
}

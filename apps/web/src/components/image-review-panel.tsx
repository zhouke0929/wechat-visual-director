"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { MediaCandidate, MediaDialog } from "@/components/media-review";
import { HostImageEntry } from "@/components/host-image-entry";

import { absoluteApiUrl } from "@/lib/api";
import { ResilientImage } from "@/components/resilient-image";
import type {
  ImageCandidate,
  ImageSlotList,
  ImageSlotReview,
  VisualPlan,
} from "@/lib/types";

const purposeLabels = {
  atmosphere: "氛围概念图",
  structured_infographic: "轻量结构信息图",
} as const;

const roleLabels = {
  explain_sequence: "解释顺序",
  compare_options: "比较差异",
  show_evolution: "展示演进",
  explain_framework: "说明框架",
  establish_context: "建立语境",
  create_emotional_pause: "情绪停顿",
} as const;

const layoutLabels = {
  semantic_scene: "语义场景",
  linear_progression: "线性进程",
  binary_comparison: "二元对比",
  comparison_matrix: "比较矩阵",
  hierarchical_layers: "层级关系",
  hub_spoke: "中心辐射",
  structural_breakdown: "结构拆解",
  timeline: "时间线",
  pathway: "连续路径",
} as const;

type Props = {
  taskId: string;
  plan: VisualPlan;
  review: ImageSlotList | null;
  passive?: boolean;
  busy: readonly string[];
  onGenerate: (slot: ImageSlotReview) => Promise<void>;
  onAccept: (slot: ImageSlotReview, candidate: ImageCandidate, textVerified: boolean) => Promise<void>;
  onSkip: (slot: ImageSlotReview) => Promise<void>;
  onReplace: (slot: ImageSlotReview, file: File) => Promise<void>;
  onUndoTheme?: () => Promise<void>;
};

type ReviewTarget = {
  slot: ImageSlotReview;
  candidate: ImageCandidate;
};

function candidateLabel(candidate: ImageCandidate) {
  if (candidate.provider === "manual_upload") return "上传图片";
  if (candidate.provider === "host_agent") return "Agent 配图";
  if (candidate.provider === "deterministic_fallback") return "主题配图";
  return candidate.provider === "mock" ? "本地 Mock" : "AI 生成";
}

// The brief compiler prefixes its description with an internal necessity value.
function imageReason(slot: ImageSlotReview) {
  return slot.reason.replace(/^optional：/, "可选配图：").replace(/^recommended：/, "建议配图：");
}

function targetKey(target: ReviewTarget): string {
  return `${target.slot.image_slot_id}:${target.candidate.id}`;
}

function reviewStatus(slot: ImageSlotReview): "accepted" | "skipped" | "pending" {
  if (slot.state.selected_candidate_id) return "accepted";
  if (slot.state.decision === "skipped") return "skipped";
  return "pending";
}

export function ImageReviewPanel({
  taskId,
  plan,
  review,
  passive,
  busy,
  onGenerate,
  onAccept,
  onSkip,
  onReplace,
  onUndoTheme,
}: Props) {
  const [activeTargetKey, setActiveTargetKey] = useState<string | null>(null);
  const knownCandidateIds = useRef<Set<string> | null>(null);
  const knownReviewIdentity = useRef<string | null>(null);

  const allTargets = useMemo<ReviewTarget[]>(
    () =>
      review?.items.flatMap((slot) =>
        slot.state.candidates.map((candidate) => ({ slot, candidate })),
      ) ?? [],
    [review],
  );

  const reviewQueue = useMemo<ReviewTarget[]>(
    () =>
      review?.items.flatMap((slot) => {
        if (reviewStatus(slot) !== "pending") return [];
        const candidate = slot.state.candidates.at(-1);
        return candidate ? [{ slot, candidate }] : [];
      }) ?? [],
    [review],
  );

  const activeTarget =
    allTargets.find((target) => targetKey(target) === activeTargetKey) ?? null;
  const reviewIdentity = review ? `${review.task_id}:${review.plan_id}` : null;
  const anyImageActionBusy = busy.length > 0;

  useEffect(() => {
    const currentIds = new Set(allTargets.map((target) => target.candidate.id));
    if (!reviewIdentity) {
      knownReviewIdentity.current = null;
      knownCandidateIds.current = null;
      setActiveTargetKey(null);
      return;
    }
    if (knownReviewIdentity.current !== reviewIdentity || knownCandidateIds.current === null) {
      knownReviewIdentity.current = reviewIdentity;
      knownCandidateIds.current = currentIds;
      setActiveTargetKey(null);
      return;
    }
    const newTarget = allTargets.find(
      (target) => !knownCandidateIds.current?.has(target.candidate.id),
    );
    knownCandidateIds.current = currentIds;
    if (newTarget && !passive) setActiveTargetKey(targetKey(newTarget));
  }, [allTargets, reviewIdentity, passive]);

  const toolbar = (
    <header className="host-image-toolbar">
      <h3>正文配图</h3>
      <HostImageEntry taskId={taskId} assetType="body" />
    </header>
  );

  if (!review) {
    return (
      <section className="image-editor" aria-label="配图确认">
        {toolbar}
        <p className="image-editor-loading" role="status">正在读取配图…</p>
      </section>
    );
  }

  async function acceptFromViewer(target: ReviewTarget) {
    const textCheck = target.candidate.machine_checks.text_consistency;
    const requiresManualTextConfirmation =
      target.slot.purpose === "structured_infographic" && textCheck?.status !== "passed";
    const currentQueueIndex = reviewQueue.findIndex(
      (item) => targetKey(item) === targetKey(target),
    );
    const nextTarget =
      reviewQueue[currentQueueIndex + 1] ??
      reviewQueue.find((item) => targetKey(item) !== targetKey(target)) ??
      null;

    await onAccept(
      target.slot,
      target.candidate,
      requiresManualTextConfirmation,
    );
    setActiveTargetKey(nextTarget ? targetKey(nextTarget) : null);
  }

  function moveInQueue(direction: -1 | 1) {
    if (!activeTarget || !reviewQueue.length) return;
    const currentIndex = reviewQueue.findIndex(
      (target) => targetKey(target) === targetKey(activeTarget),
    );
    const baseIndex = currentIndex < 0 ? 0 : currentIndex;
    const nextIndex = (baseIndex + direction + reviewQueue.length) % reviewQueue.length;
    setActiveTargetKey(targetKey(reviewQueue[nextIndex]));
  }

  const canGenerate = review.real_generation_available;
  const staleInfographic = activeTarget?.slot.purpose === "structured_infographic"
    && activeTarget.candidate.source_status === "source_changed";
  return (
    <section className="image-editor" aria-label={`${plan.plan_name} 配图确认`}>
      {toolbar}
      {review.items.length ? (
        <div className="image-slot-list">
          {review.items.map((slot, slotIndex) => {
            const modelCandidates = slot.state.candidates.filter(
              (candidate) =>
                candidate.provider !== "manual_upload" &&
                candidate.provider !== "deterministic_fallback",
            );
            const currentVisualSystem = plan.visual_system ?? plan.style_mode;
            const currentThemeCandidates = modelCandidates.filter((candidate) => {
              const snapshot = candidate.machine_checks.art_direction_snapshot;
              return !snapshot || snapshot.visual_system === currentVisualSystem;
            });
            const compatibilityCandidate =
              slot.state.candidates.find(
                (candidate) => candidate.id === slot.state.selected_candidate_id,
              ) ?? slot.state.candidates.at(-1);
            const compatibility = compatibilityCandidate?.theme_compatibility;
            const slotBusy = busy.some((key) => key.startsWith(`${slot.image_slot_id}:`));
            const status = reviewStatus(slot);
            const previousScene = slot.purpose === "atmosphere" && slot.source_status === "source_changed";
            return (
              <article
                className={`image-slot-card image-slot-${status}`}
                id={`control-${slot.image_slot_id}`}
                key={slot.image_slot_id}
              >
                <div className="image-slot-brief">
                  <span className="media-number">
                    {String(slotIndex + 1).padStart(2, "0")}
                  </span>
                  <div>
                    <div className="image-slot-title-row">
                      <strong>{purposeLabels[slot.purpose]}</strong>
                      <span>{slot.aspect_ratio}</span>
                      <span className={`slot-status slot-status-${status}`}>
                        {status === "accepted" ? "已采用" : status === "skipped" ? "已跳过" : "待处理"}
                      </span>
                    </div>
                    {previousScene && (
                      <p role="status">这段正文已修改。原构思：{slot.visual_intent.subject}</p>
                    )}
                    <details className="image-slot-intent">
                      <summary>查看配图意图</summary>
                      <p>{imageReason(slot)}</p>
                      <small>
                        图片目标：{roleLabels[slot.visual_intent.visual_role]} · {layoutLabels[slot.visual_intent.layout_family]}
                      </small>
                      <small>{slot.visual_intent.learning_objective}</small>
                      {slot.purpose === "structured_infographic" ? (
                        <small>
                          {slot.visual_intent.visual_grammar?.scene_metaphor && `画面：${slot.visual_intent.visual_grammar.scene_metaphor} · `}
                          {slot.visual_intent.visual_grammar?.text_mode === "verbatim_full_copy"
                            ? "原文短句"
                            : "短标签插画"}
                        </small>
                      ) : null}
                      <small>插入位置：{slot.anchor_block_id} 之后</small>
                    </details>
                  </div>
                </div>

                {!previousScene && compatibility?.level === "incompatible" ? (
                  <div className={`image-theme-compatibility image-theme-${compatibility.level}`} role="status">
                    <div>
                      <strong>图片与新主题差异较大</strong>
                      <p>{compatibility.message} 默认继续保留，不会自动重生成或产生费用。</p>
                    </div>
                    {(canGenerate || onUndoTheme) && (
                      <div>
                        {canGenerate && (
                          <button className="workspace-button" disabled={slotBusy} onClick={() => void onGenerate(slot)} type="button">
                            按新主题抽一张
                          </button>
                        )}
                        {onUndoTheme && (
                          <button className="workspace-button" disabled={anyImageActionBusy} onClick={() => void onUndoTheme()} type="button">
                            撤销主题切换
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                ) : null}

                {slot.state.last_error ? (
                  <div className="image-slot-error" role="status">
                    <div>
                      <strong>本次生成未完成</strong>
                      <p>{slot.state.last_error.message}</p>
                    </div>
                    <span>
                      {slot.state.last_error.retryable
                        ? "可重新生成"
                        : "请检查配置或上传替换"}
                    </span>
                  </div>
                ) : null}

                {slot.state.candidates.length ? (
                  <div className="candidate-contact-sheet">
                    {slot.state.candidates.map((candidate) => {
                      const selected =
                        slot.state.selected_candidate_id === candidate.id;
                      const textCheck = candidate.machine_checks.text_consistency;
                      return (
                        <MediaCandidate
                          key={candidate.id}
                          selected={selected}
                          index={candidate.candidate_index}
                          label={candidateLabel(candidate)}
                          preview={
                            <button
                              className="candidate-image-wrap candidate-preview-button"
                              id={`images-candidate-${candidate.id}`}
                              aria-haspopup="dialog"
                              onClick={() => setActiveTargetKey(targetKey({ slot, candidate }))}
                              type="button"
                            >
                              <ResilientImage
                                src={absoluteApiUrl(candidate.content_url)}
                                alt={`${purposeLabels[slot.purpose]}候选 ${candidate.candidate_index}`}
                              />
                              {selected && <span className="candidate-badge">已采用</span>}
                              <i>点击放大审核</i>
                            </button>
                          }
                        >
                          {candidate.source_status === "source_changed" ? (
                            <p className="candidate-check">依据的正文已修改</p>
                          ) : slot.purpose === "structured_infographic" ? (
                            <p className="candidate-check">{textCheck?.status === "passed" ? "OCR 已核对" : "需人工核对文字"}</p>
                          ) : null}
                          <button
                            className={selected
                              ? "workspace-button candidate-accepted-button"
                              : "workspace-button workspace-button-primary candidate-accept-button"}
                            disabled={slotBusy}
                            aria-haspopup="dialog"
                            onClick={() => setActiveTargetKey(targetKey({ slot, candidate }))}
                            type="button"
                          >
                            {selected ? "查看已采用图片" : "放大并审核"}
                          </button>
                        </MediaCandidate>
                      );
                    })}
                  </div>
                ) : previousScene || status === "skipped" ? null : (
                  <div className="image-empty-contact">
                    {canGenerate ? "可以生成或上传图片，也可以跳过此处。" : "可以让 Agent 配图、上传图片，或跳过此处。"}
                  </div>
                )}

                <div className="image-slot-actions">
                  {canGenerate && (
                    <button
                      className="workspace-button media-primary image-generate-button"
                      disabled={slotBusy}
                      onClick={() => void onGenerate(slot)}
                      type="button"
                    >
                      {busy.includes(`${slot.image_slot_id}:generate`)
                        ? "图片生成中…"
                        : previousScene ? "按原构思生成"
                        : modelCandidates.length
                          ? currentThemeCandidates.length
                            ? `再抽一张（本主题已有 ${currentThemeCandidates.length} 张）`
                            : "按当前主题抽一张"
                          : "生成图片"}
                    </button>
                  )}
                  <label className={`workspace-button image-upload-button${slotBusy ? " disabled" : ""}`}>
                    {slot.state.candidates.length ? "上传替换" : "上传图片"}
                    <input
                      accept="image/png,image/jpeg,image/webp"
                      disabled={slotBusy}
                      onChange={(event) => {
                        const file = event.target.files?.[0];
                        if (file) void onReplace(slot, file);
                        event.target.value = "";
                      }}
                      type="file"
                    />
                  </label>
                  <button
                    className="workspace-button image-skip-button"
                    disabled={slotBusy || status === "skipped"}
                    onClick={() => void onSkip(slot)}
                    type="button"
                  >
                    {status === "skipped" ? "已跳过" : "跳过此处"}
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      ) : (
        <div className="image-plan-empty">
          <strong>这篇文章没有需要审核的配图</strong>
        </div>
      )}

      {activeTarget && (
        <MediaDialog
          className="image-review-modal"
          label="图片大图审核"
          kicker="IMAGE REVIEW"
          title={`${purposeLabels[activeTarget.slot.purpose]} · 候选 ${activeTarget.candidate.candidate_index}`}
          busy={busy.includes(`${activeTarget.slot.image_slot_id}:accept`)}
          onDismiss={() => setActiveTargetKey(null)}
        >
          <div className="image-review-dialog-body">
            <div className="image-review-canvas">
              <div className="image-review-canvas-scroll">
                <ResilientImage
                  src={absoluteApiUrl(activeTarget.candidate.content_url)}
                  alt={`${purposeLabels[activeTarget.slot.purpose]}审核大图`}
                />
              </div>
              <div className="image-review-canvas-caption">
                <span>
                  {activeTarget.candidate.width}×{activeTarget.candidate.height}
                </span>
                <span>{activeTarget.candidate.model}</span>
                {activeTarget.candidate.raw_content_url ? (
                  <a
                    href={absoluteApiUrl(activeTarget.candidate.raw_content_url)}
                    rel="noreferrer"
                    target="_blank"
                  >
                    查看模型原始输出
                  </a>
                ) : null}
              </div>
            </div>

            <aside className="image-review-inspector">
              <span>EDITOR CHECK</span>
              <h4>{activeTarget.slot.purpose === "structured_infographic" ? "核对信息图" : "查看画面"}</h4>
              <p>{imageReason(activeTarget.slot)}</p>

              {staleInfographic ? (
                <p role="status">这张信息图依据的正文已修改，请重新生成或上传替换。</p>
              ) : activeTarget.slot.purpose === "structured_infographic" ? (
                <section className="image-review-locked-copy">
                  <div>
                    <strong>必须与图片一致的原文</strong>
                    <i>
                      {activeTarget.candidate.machine_checks.text_consistency?.status ===
                      "passed"
                        ? "OCR 已通过"
                        : "需人工核对"}
                    </i>
                  </div>
                  <ol>
                    {(activeTarget.candidate.machine_checks.locked_copy ?? []).map(
                      (value) => <li key={value}>{value}</li>,
                    )}
                  </ol>
                  {activeTarget.candidate.machine_checks.text_consistency?.status !==
                  "passed" ? (
                    <small>
                      点击“文字无误，采用此图”即代表你已逐项确认，不需要再勾选一次。
                    </small>
                  ) : null}
                </section>
              ) : (
                <section className="image-review-no-copy">
                  <strong>配图意图</strong>
                  <p>{activeTarget.slot.visual_intent.learning_objective}</p>
                </section>
              )}

              <details>
                <summary>查看脱敏提示词</summary>
                <p>{activeTarget.candidate.provider_prompt}</p>
              </details>

              <div className="image-review-primary-actions">
                <button
                  className="workspace-button workspace-button-primary image-review-accept"
                  disabled={
                    anyImageActionBusy || staleInfographic ||
                    activeTarget.slot.state.selected_candidate_id ===
                      activeTarget.candidate.id
                  }
                  onClick={() => void acceptFromViewer(activeTarget)}
                  type="button"
                >
                  {staleInfographic ? "请更新信息图" : activeTarget.slot.state.selected_candidate_id ===
                  activeTarget.candidate.id
                    ? "这张图片已采用"
                    : activeTarget.slot.purpose === "structured_infographic" &&
                        activeTarget.candidate.machine_checks.text_consistency
                          ?.status !== "passed"
                      ? "文字无误，采用此图"
                      : "采用此图"}
                </button>
                <button className="workspace-button"
                  disabled={anyImageActionBusy}
                  onClick={() => {
                    setActiveTargetKey(null);
                    void onSkip(activeTarget.slot);
                  }}
                  type="button"
                >
                  跳过此处
                </button>
              </div>
            </aside>
          </div>

          {reviewQueue.length > 1 ? (
            <footer className="image-review-dialog-footer">
              <button onClick={() => moveInQueue(-1)} type="button">← 上一张待审核</button>
              <span>{reviewQueue.length} 张图片等待决定</span>
              <button onClick={() => moveInQueue(1)} type="button">下一张待审核 →</button>
            </footer>
          ) : null}
        </MediaDialog>
      )}
    </section>
  );
}

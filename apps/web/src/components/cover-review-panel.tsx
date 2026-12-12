"use client";

import { useRef, useState } from "react";
import type { CSSProperties, PointerEvent as ReactPointerEvent, WheelEvent as ReactWheelEvent } from "react";
import { MediaCandidate, MediaDialog } from "@/components/media-review";
import { HostImageEntry } from "@/components/host-image-entry";
import { ImageIcon, UploadIcon } from "@/components/icons";
import { absoluteApiUrl } from "@/lib/api";
import type { CoverCandidate, CoverReuseSource, CoverWorkspace } from "@/lib/types";

type Props = {
  taskId: string;
  busy: string;
  review: CoverWorkspace | null;
  refreshFailed?: boolean;
  onGenerate: () => Promise<void>;
  onFallback: () => Promise<void>;
  onCrop: (
    candidate: CoverCandidate,
    transform: { scale: number; offsetX: number; offsetY: number },
  ) => Promise<void>;
  onReuse: (source: CoverReuseSource) => Promise<void>;
  onSelect: (candidate: CoverCandidate) => Promise<void>;
  onUpload: (file: File) => Promise<void>;
};

const sourceLabels: Record<CoverCandidate["source_type"], string> = {
  ai_generated: "AI 生成",
  host_generated: "AI 生成",
  accepted_body_image: "正文配图",
  controlled_source_image: "原稿图片",
  theme_fallback: "主题封面",
  custom_crop: "已调整显示区",
};

const DEFAULT_CROP_SCALE = 1;
const COVER_MASTER_ASPECT = 5 / 4;
const WECHAT_HEADLINE_ASPECT = 900 / 383;

type CoverDisplayTransform = { scale: number; offsetX: number; offsetY: number };

function displayFrameSize(scale: number) {
  const width = 1 / scale;
  return { width, height: width * COVER_MASTER_ASPECT / WECHAT_HEADLINE_ASPECT };
}

function clampOffset(value: number, scale: number, axis: "x" | "y") {
  const frame = displayFrameSize(scale);
  const limit = Math.max(0, (1 - (axis === "x" ? frame.width : frame.height)) / 2);
  return Math.max(-limit, Math.min(limit, value));
}

function savedDisplayTransform(candidate: CoverCandidate): CoverDisplayTransform {
  const stored = candidate.machine_checks.crop_transform as Record<string, unknown> | undefined;
  const scale = Math.max(1, Math.min(3, Number(stored?.scale) || DEFAULT_CROP_SCALE));
  return {
    scale,
    offsetX: clampOffset(Number(stored?.offset_x) || 0, scale, "x"),
    offsetY: clampOffset(Number(stored?.offset_y) || 0, scale, "y"),
  };
}

function displayAreaStyle(transform: CoverDisplayTransform) {
  return {
    "--cover-display-width": `${100 / transform.scale}%`,
    "--cover-display-x": `${transform.offsetX * 100}%`,
    "--cover-display-y": `${transform.offsetY * 100}%`,
  } as CSSProperties;
}

function CurrentCover({ cover }: { cover: NonNullable<CoverWorkspace["selected_cover"]> }) {
  // This is the saved file, not the 5:4 candidate. WeChat chooses its own thumbnail crop.
  const url = absoluteApiUrl(cover.content_url);
  return (
    <section className="cover-current" aria-label="当前封面">
      <header>
        <h3>当前封面</h3>
        <span>居中预览，实际裁切以微信为准</span>
      </header>
      <div className="cover-current-pair">
        <figure>
          <img className="cover-current-wide" src={url} alt="当前封面横版预览" />
          <figcaption>横版 · 2.35:1</figcaption>
        </figure>
        <figure>
          <img className="cover-current-square" src={url} alt="当前封面方形预览" />
          <figcaption>方形 · 1:1</figcaption>
        </figure>
      </div>
    </section>
  );
}

export function CoverReviewPanel({ taskId, busy, review, refreshFailed = false, onGenerate, onFallback, onCrop, onReuse, onSelect, onUpload }: Props) {
  const [cropCandidate, setCropCandidate] = useState<CoverCandidate | null>(null);
  const [cropScale, setCropScale] = useState(DEFAULT_CROP_SCALE);
  const [cropOffset, setCropOffset] = useState({ x: 0, y: 0 });
  const dragRef = useRef<{
    pointerId: number;
    startX: number;
    startY: number;
    offsetX: number;
    offsetY: number;
  } | null>(null);

  function openCrop(candidate: CoverCandidate) {
    const saved = savedDisplayTransform(candidate);
    setCropCandidate(candidate);
    setCropScale(saved.scale);
    setCropOffset({ x: saved.offsetX, y: saved.offsetY });
  }

  function changeScale(nextScale: number) {
    setCropScale(nextScale);
    setCropOffset((current) => ({
      x: clampOffset(current.x, nextScale, "x"),
      y: clampOffset(current.y, nextScale, "y"),
    }));
  }

  function startDrag(event: ReactPointerEvent<HTMLDivElement>) {
    if (!cropCandidate) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      offsetX: cropOffset.x,
      offsetY: cropOffset.y,
    };
  }

  function moveDrag(event: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const bounds = event.currentTarget.parentElement?.getBoundingClientRect() ?? event.currentTarget.getBoundingClientRect();
    setCropOffset({
      x: clampOffset(drag.offsetX + (event.clientX - drag.startX) / bounds.width, cropScale, "x"),
      y: clampOffset(drag.offsetY + (event.clientY - drag.startY) / bounds.height, cropScale, "y"),
    });
  }

  function stopDrag(event: ReactPointerEvent<HTMLDivElement>) {
    if (dragRef.current?.pointerId !== event.pointerId) return;
    dragRef.current = null;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  }

  function zoomWithWheel(event: ReactWheelEvent<HTMLDivElement>) {
    event.preventDefault();
    const step = event.deltaY < 0 ? 0.1 : -0.1;
    changeScale(Math.max(1, Math.min(3, Number((cropScale + step).toFixed(2)))));
  }

  async function saveCrop() {
    if (!cropCandidate) return;
    try {
      await onCrop(cropCandidate, {
        scale: cropScale,
        offsetX: cropOffset.x,
        offsetY: cropOffset.y,
      });
      setCropCandidate(null);
    } catch {
      // The task page renders the API error; keep the crop state open for correction or retry.
    }
  }

  const agent = <HostImageEntry taskId={taskId} assetType="cover" primary={!review?.real_generation_available} />;
  if (!review) return (
    <div className="cover-loading">
      <p role="status">正在读取封面…</p>
      <div className="cover-actions-grid">{agent}</div>
    </div>
  );
  const sourceChanged = review.cover_source_status === "source_changed";
  const notice = refreshFailed ? "封面信息未能刷新，请重新打开封面区。"
    : sourceChanged && (review.selected_cover || review.candidates.length > 0)
      ? "正文有改动，可以看看封面是否还合适。" : null;
  return (
    <section className="cover-desk" aria-label="封面规划与选择">
      {review.selected_cover && <CurrentCover cover={review.selected_cover} />}
      {notice && <p className="cover-source-notice" role="status">{notice}</p>}
      <section className="cover-choices">
        <header>
          <h3>{review.selected_cover ? "更换封面" : "选择封面"}</h3>
          <button className="cover-theme-action" disabled={Boolean(busy)} onClick={onFallback} type="button">
            {busy === "fallback" ? "正在制作…" : "直接使用主题封面"}
          </button>
        </header>
        <div className="cover-actions-grid">
          {review.real_generation_available && (
            <button
              className="workspace-button media-choice media-primary"
              aria-description={sourceChanged ? "根据当前标题和主题生成" : "根据文章内容和当前主题生成"}
              disabled={Boolean(busy)}
              onClick={onGenerate}
              type="button"
            >
              <ImageIcon width={16} height={16} />
              {busy === "generate" ? "生成中…" : "用 API 生成"}
            </button>
          )}
          {agent}
          <label className={`workspace-button media-choice${busy ? " disabled" : ""}`}>
            <input
              className="visually-hidden"
              aria-label="上传并采用"
              accept="image/png,image/jpeg,image/webp"
              disabled={Boolean(busy)}
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) void onUpload(file);
                event.currentTarget.value = "";
              }}
              type="file"
            />
            <UploadIcon width={16} height={16} />
            {busy === "upload" ? "上传中…" : "上传并采用"}
          </label>
        </div>
      </section>

      {review.reuse_sources.length > 0 && (
        <section className="cover-source-strip">
          <header><h3>从正文中挑选</h3><span>点击图片加入候选</span></header>
          <div>
            {review.reuse_sources.map((source, index) => (
              <button disabled={Boolean(busy)} key={source.source_type + source.source_id} onClick={() => void onReuse(source)} type="button">
                <img alt={`${source.source_type === "controlled_source_image" ? "原稿图片" : "正文配图"} ${index + 1}`} src={absoluteApiUrl(source.content_url)} />
              </button>
            ))}
          </div>
        </section>
      )}

      {review.candidates.length > 0 && (
        <section className="cover-contact-sheet">
          <header>
            <h3>封面候选</h3>
            <span>{review.candidates.length} 张 · 采用后才会成为封面</span>
          </header>
          <div className="candidate-contact-sheet">
            {review.candidates.map((candidate) => {
              const displayTransform = savedDisplayTransform(candidate);
              return (
                <MediaCandidate
                  key={candidate.id}
                  id={`cover-candidate-${candidate.id}`}
                  selected={candidate.selected}
                  index={candidate.candidate_index}
                  label={sourceLabels[candidate.source_type]}
                  preview={
                    <div className="cover-crop-frame">
                      <img alt={`封面候选 ${candidate.candidate_index}`} src={absoluteApiUrl(candidate.content_url)} />
                      <div className="cover-display-area" style={displayAreaStyle(displayTransform)}><i>封面显示区</i></div>
                    </div>
                  }
                >
                  <div className="cover-candidate-actions">
                    <button className="workspace-button" aria-haspopup="dialog" disabled={Boolean(busy)} onClick={() => openCrop(candidate)} type="button">调整封面显示区</button>
                    <button
                      className="workspace-button workspace-button-primary"
                      disabled={candidate.selected || Boolean(busy)}
                      onClick={() => void onSelect(candidate)}
                      type="button"
                    >
                      {candidate.selected
                        ? "已采用"
                        : busy === `select:${candidate.id}`
                          ? "采用中…"
                          : "采用"}
                    </button>
                  </div>
                </MediaCandidate>
              );
            })}
          </div>
        </section>
      )}

      {cropCandidate && (
        <MediaDialog
          className="cover-crop-dialog"
          label="调整封面显示区"
          kicker="COVER DISPLAY / 2.35:1"
          title="调整封面显示区"
          busy={Boolean(busy)}
          onDismiss={() => setCropCandidate(null)}
        >
          <div className="cover-crop-workspace">
            <div className="cover-crop-viewport" onWheel={zoomWithWheel}>
              <img
                alt="封面裁切预览"
                draggable={false}
                src={absoluteApiUrl(cropCandidate.content_url)}
              />
              <div
                className="cover-crop-selection"
                onPointerCancel={stopDrag}
                onPointerDown={startDrag}
                onPointerMove={moveDrag}
                onPointerUp={stopDrag}
                style={{
                  "--crop-frame-size": `${100 / cropScale}%`,
                  "--crop-frame-x": `${cropOffset.x * 100}%`,
                  "--crop-frame-y": `${cropOffset.y * 100}%`,
                } as CSSProperties}
              >
                <div className="cover-crop-grid" aria-hidden="true"><i /><i /><i /><i /></div>
                <span>封面显示区</span>
              </div>
            </div>
            <aside>
              <span>显示范围</span>
              <strong>{cropScale === 1 ? "完整宽度" : `聚焦 ${Math.round(100 / cropScale)}%`}</strong>
              <input
                aria-label="调整封面显示区大小"
                min="1"
                max="3"
                step="0.01"
                type="range"
                value={cropScale}
                onChange={(event) => changeScale(Number(event.target.value))}
              />
              <p>{cropScale === 1 ? "当前显示区已占满原图宽度；上下拖动可选择头图保留位置。" : "使用滚轮或滑条调整范围，再拖动白色显示区选择画面重点。"}</p>
              <button className="workspace-button"
                disabled={Boolean(busy)}
                onClick={() => { setCropScale(DEFAULT_CROP_SCALE); setCropOffset({ x: 0, y: 0 }); }}
                type="button"
              >恢复完整宽度</button>
            </aside>
          </div>
          <footer>
            <p>保存后会采用所选区域，候选原图不变。</p>
            <button className="workspace-button workspace-button-primary" disabled={Boolean(busy)} onClick={() => void saveCrop()} type="button">
              {busy === `crop:${cropCandidate.id}` ? "保存显示区中…" : "保存显示区并采用"}
            </button>
          </footer>
        </MediaDialog>
      )}
    </section>
  );
}

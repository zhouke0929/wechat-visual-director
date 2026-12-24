import { useContext, useLayoutEffect, useRef, useState } from "react";
import { ArticlePreviewModeContext } from "@/components/article-preview-viewport";
import { ContentEditConflict } from "@/lib/api";
import type { ContentEditorDocument, LightEdit } from "@/lib/types";
import "./light-edit-review.css";

type Props = {
  editor: ContentEditorDocument;
  disabled: boolean;
  beforeOpen: () => Promise<boolean>;
  onRestore: (reviewed: ContentEditorDocument, ids: string[]) => Promise<void>;
};

// Only mark the changed span. Keep shared context and emoji sequences intact.
function comparison(edit: LightEdit) {
  const segmenter = typeof Intl.Segmenter === "function" && new Intl.Segmenter("zh");
  const split = (text: string) => segmenter
    ? Array.from(segmenter.segment(text), part => part.segment) : Array.from(text);
  const before = split(edit.original);
  const after = split(edit.replacement);
  let start = 0;
  let end = 0;
  while (start < before.length && before[start] === after[start]) start++;
  while (end < Math.min(before.length, after.length) - start && before.at(-1 - end) === after.at(-1 - end)) end++;
  function sentence(chars: string[]) {
    const change = chars.slice(start, chars.length - end).join("");
    return <p>{chars.slice(0, start).join("")}{change && <mark>{change}</mark>}{chars.slice(chars.length - end).join("")}</p>;
  }
  return <>
    <div><dt>原句</dt><dd>{sentence(before)}</dd></div>
    <div><dt>{edit.status === "manual" ? "手改前" : "调整后"}</dt><dd>{sentence(after)}</dd></div>
  </>;
}

export function LightEditReview({ editor, disabled, beforeOpen, onRestore }: Props) {
  const { locateBlock } = useContext(ArticlePreviewModeContext);
  const dialog = useRef<HTMLDialogElement>(null);
  const close = useRef<HTMLButtonElement>(null);
  const source = useRef<HTMLButtonElement | null>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const [opening, setOpening] = useState(false);
  const [open, setOpen] = useState(false);
  const [selection, setSelection] = useState<{ editor: ContentEditorDocument; ids: string[]; label: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState("");
  const edits = editor.light_edits?.filter(edit => edit.status !== "restored") ?? [];
  const active = edits.filter(edit => edit.status === "active");
  const skipped = edits.length - active.length;

  useLayoutEffect(() => {
    if (!open || !dialog.current) return;
    dialog.current.showModal();
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { document.body.style.overflow = overflow; };
  }, [open]);

  useLayoutEffect(() => {
    if (saving) return;
    if (selection) cancel.current?.focus();
    else if (source.current?.isConnected) source.current.focus();
    else close.current?.focus();
  }, [selection, saving]);

  function choose(button: HTMLButtonElement, ids: string[], label: string) {
    source.current = button;
    setSelection({ editor, ids, label });
    setResult("");
    setError("");
  }

  async function restore() {
    if (!selection || saving) return;
    setSaving(true);
    setError("");
    try {
      await onRestore(selection.editor, selection.ids);
      setSelection(null);
      if (selection.ids.length === active.length) {
        const tab = dialog.current?.closest(".article-preview-toolbar")?.querySelector<HTMLButtonElement>('[aria-selected="true"]');
        dialog.current?.close();
        tab?.focus({ preventScroll: true });
      } else {
        setResult("已恢复原句。");
      }
    } catch (reason) {
      setError(reason instanceof ContentEditConflict ? reason.message : "无法确认恢复结果。请先查看新版，核对后再试。");
    } finally {
      setSaving(false);
    }
  }

  if (!active.length) return null;
  return <>
    <button type="button" className="light-edit-entry" aria-haspopup="dialog" disabled={disabled}
      aria-busy={opening} onClick={async () => {
        if (opening) return;
        setOpening(true);
        if (await beforeOpen()) {
          setError("");
          setResult("");
          setSelection(null);
          setOpen(true);
        }
        setOpening(false);
      }}>
      已调整 {active.length} 处文字 <strong>查看修改</strong>
    </button>
    {open && <dialog className="light-edit-dialog" aria-label="文字调整" ref={dialog}
      onClose={() => setOpen(false)}
      onCancel={event => {
        if (saving || selection) event.preventDefault();
        if (!saving) { setSelection(null); setError(""); }
      }}>
      <header>
        <h2>文字调整</h2>
        <button type="button" className="workspace-button" ref={close} disabled={saving} onClick={() => dialog.current?.close()}>关闭</button>
      </header>
      <div className="light-edit-list">
        {edits.map((edit, index) => (
          <article key={edit.id} data-edit-id={edit.id} data-status={edit.status}
            aria-current={selection?.ids.includes(edit.id) || undefined}>
            <div className="light-edit-actions">
              <span>第 {index + 1} 处</span>
              <button type="button" disabled={!!selection} onClick={() => {
                if (locateBlock?.current?.(edit.block_id)) dialog.current?.close();
                else setError("暂时无法定位，请等待正文预览加载完成后重试。");
              }}>看上下文</button>
              {edit.status === "manual" ? <small>已手动修改</small> :
                <button type="button" className="workspace-button" disabled={!!selection}
                  onClick={event => choose(event.currentTarget, [edit.id], `第 ${index + 1} 处`)}>恢复原句</button>}
            </div>
            <dl>{comparison(edit)}</dl>
          </article>
        ))}
      </div>
      <footer>
        {error && <p role="alert">{error} {selection && <a href={window.location.href} target="_blank" rel="noopener">查看新版</a>}</p>}
        {selection ? <>
          <p>将{selection.label}恢复为原句，保存到当前工作稿。保留排版，跳过手动修改。</p>
          <button type="button" className="workspace-button" ref={cancel} disabled={saving}
            onClick={() => { setSelection(null); setError(""); }}>取消</button>
          <button type="button" className="workspace-button workspace-button-primary" disabled={saving || !!error || disabled}
            onClick={() => void restore()}>{saving ? "恢复中…" : "确认恢复"}</button>
        </> : <>
          <span role="status">{result}{skipped ? `跳过 ${skipped} 处手动修改` : `可恢复 ${active.length} 处`}</span>
          <button type="button" className="workspace-button" disabled={disabled}
            onClick={event => choose(event.currentTarget, active.map(edit => edit.id), `全部 ${active.length} 处调整`)}>全部恢复</button>
        </>}
      </footer>
    </dialog>}
  </>;
}

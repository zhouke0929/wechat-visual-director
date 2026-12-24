import { useEffect, useRef, useState } from "react";
import type { PreviewEditTarget } from "@/components/resilient-preview-frame";
import { listLocalEdits, localEditPrefix, newEditId } from "@/lib/local-edits";
import type { ContentEditorDocument, EditableContentValue } from "@/lib/types";

type Copy = { key: string; revision: number; field: string; raw: string; stored: boolean };

function prefix(editor: Pick<ContentEditorDocument, "task_id" | "plan_id">) {
  return localEditPrefix(editor.task_id, "body") + editor.plan_id + ":";
}

// The task can open before its editor document arrives. Use only the key
// namespace to choose the view; readCopies still verifies each actual draft.
export function hasLocalBodyEdits(taskId: string, planId: string) {
  return listLocalEdits(prefix({ task_id: taskId, plan_id: planId })).length > 0;
}

function forget(copy: Copy) {
  try {
    // A newer input from the original window may already own this key.
    if (copy.stored && localStorage.getItem(copy.key) === copy.raw) localStorage.removeItem(copy.key);
    return true;
  } catch {
    // A storage policy change must never turn an acknowledged PATCH into a retry.
    return false;
  }
}

function readCopies(editor: ContentEditorDocument, owner: string): Copy[] {
  const base = prefix(editor);
  const copies: Copy[] = [];
  for (const key of listLocalEdits(base)) {
    const [version, writer, field] = key.slice(base.length).split(":");
    if (writer === owner || !field || !Number.isInteger(Number(version))) continue;
    let raw: string | null;
    try {
      raw = localStorage.getItem(key);
    } catch {
      continue;
    }
    if (!raw) continue;
    const copy = { key, raw, field, revision: Number(version), stored: true };
    const saved = field === "title" ? editor.title : editor.blocks.find(b => b.block_id === field)?.content;
    // A page may have closed between the server accepting the save and its ACK.
    if (editor.revision > copy.revision && JSON.stringify(saved) === raw) forget(copy);
    else copies.push(copy);
  }
  return copies;
}

function copyText(raw: string): string {
  try {
    const value = JSON.parse(raw);
    if (typeof value === "string") return value;
    return value.map((row: unknown) => Array.isArray(row) ? row.join("\t") : String(row)).join("\n");
  } catch {
    return raw;
  }
}

export function useInlineRecovery(editor: ContentEditorDocument | null) {
  const [owner] = useState(newEditId);
  const pending = useRef(new Map<string, Copy>());
  const conflict = useRef(false);
  const [previous, setPrevious] = useState<Copy[]>([]);
  const [current, setCurrent] = useState<Copy[]>([]);

  useEffect(() => {
    if (!editor) return;
    setPrevious(readCopies(editor, owner));
    // Do not display every keystroke typed in a second, still active window.
    const onStorage = (event: StorageEvent) => {
      if (event.key?.startsWith(prefix(editor))) {
        setPrevious(copies => copies.filter(copy => copy.key !== event.key || copy.raw === event.newValue));
      }
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [editor, owner]);

  function showUnconfirmed() {
    setCurrent([...pending.current.values()].filter(copy => conflict.current || !copy.stored));
  }

  function remember(document: ContentEditorDocument, target: PreviewEditTarget, value: EditableContentValue) {
    const field = target.kind === "title" ? "title" : target.blockIds[0];
    const key = `${prefix(document)}${document.revision}:${owner}:${field}`;
    const prior = pending.current.get(field);
    const copy = { key, field, revision: document.revision, raw: JSON.stringify(value), stored: true };
    try {
      localStorage.setItem(key, copy.raw);
      if (prior && prior.key !== key) forget(prior);
    } catch {
      copy.stored = false;
    }
    pending.current.set(field, copy);
    if (conflict.current || !copy.stored || prior?.stored === false) showUnconfirmed();
    return () => {
      // Identity, not text equality: an A → B → A edit has two distinct A's.
      if (pending.current.get(field) !== copy) return;
      pending.current.delete(field);
      forget(copy);
      if (conflict.current || !copy.stored) showUnconfirmed();
    };
  }

  function markConflict() {
    conflict.current = true;
    showUnconfirmed();
  }

  const panel = previous.length || current.length ? (
    <aside className="inline-recovery" aria-label="找回未保存正文">
      {current.length > 0 && (
        current.every(copy => copy.stored)
          ? <p>正文已有新版。查看新版后仍可复制这里的文字。 <button type="button" onClick={() => window.location.reload()}>查看新版</button></p>
          : <p role="alert">浏览器无法暂存，请先复制再离开。 <a href={window.location.href} target="_blank" rel="noopener">查看新版</a></p>
      )}
      {[...current, ...previous].map(copy => (
        <LocalCopy key={copy.key} copy={copy} discard={current.includes(copy) ? undefined : () => {
          if (!forget(copy)) return false;
          setPrevious(copies => copies.filter(c => c !== copy));
          return true;
        }} />
      ))}
    </aside>
  ) : null;

  return { remember, markConflict, conflict, pending, panel };
}

function LocalCopy({ copy, discard }: { copy: Copy; discard?: () => boolean }) {
  const [message, setMessage] = useState("");
  const text = copyText(copy.raw);
  return (
    <div>
      <p>本地未保存{copy.field === "title" ? "标题" : "正文"} · 第 {copy.revision} 版{discard ? "（未写入当前稿）" : ""}</p>
      <textarea aria-label="本地未保存正文" readOnly rows={2} value={text} />
      <button type="button" onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setMessage("已复制");
        } catch {
          setMessage("请选中上方文字手动复制");
        }
      }}>复制本地文字</button>
      {discard && <button type="button" onClick={() => {
        if (!discard()) setMessage("浏览器未能清理，请检查存储权限后重试");
      }}>丢弃本地副本</button>}
      <span role="status">{message}</span>
    </div>
  );
}

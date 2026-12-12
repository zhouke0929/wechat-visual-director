import { useId, useRef, useState, type ReactNode } from "react";
import { PanelRetry } from "@/components/panel-retry";
import {
  cleanupBackups, cleanupUnfinished, previewBackups, previewUnfinished,
  type BackupPreview, type UnfinishedPreview,
} from "@/lib/api";
import styles from "./settings.module.css";

function fileSize(bytes: number | null) {
  if (bytes == null) return "大小未知";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let index = 0;
  while (bytes >= 1024 && index < units.length - 1) {
    bytes /= 1024;
    index++;
  }
  return `${Number(bytes.toFixed(1))} ${units[index]}`;
}

function backupSummary(preview: BackupPreview) {
  if (preview.partial) return "部分备份无法统计，暂时不能清理。";
  if (preview.duplicate_count > 0 && !preview.cleanup_token) return "本地数据未能完整核对，暂时不能清理。";
  const total = preview.items.length;
  if (!total) return "暂无备份";
  const unchecked = total - preview.verified_count;
  return `共 ${total} 份备份`
    + (preview.duplicate_count ? `，其中 ${preview.duplicate_count} 份重复` : "")
    + (unchecked ? `，${unchecked} 份未通过核验，将保留` : "")
    + "。";
}

type Notice = { warning: boolean; text: string };
type Preview<T> = { phase: "closed" | "loading" | "failed" } | { phase: "ready"; preview: T };

function usePreview<T>(read: () => Promise<T>) {
  const [state, setState] = useState<Preview<T>>({ phase: "closed" });
  const request = useRef(0);

  async function load() {
    const sequence = ++request.current;
    setState({ phase: "loading" });
    try {
      const next = await read();
      if (sequence === request.current) setState({ phase: "ready", preview: next });
    } catch {
      if (sequence === request.current) setState({ phase: "failed" });
    }
  }

  function close() {
    request.current++;
    setState({ phase: "closed" });
  }

  return { phase: state.phase, preview: state.phase === "ready" ? state.preview : null, load, close };
}

type CleanupProps = {
  label: string;
  title: string;
  disabled?: boolean;
  children: ReactNode;
  submit: () => Promise<Notice>;
  done: (notice: Notice) => void;
};

function CleanupAction({ label, title, disabled, children, submit, done }: CleanupProps) {
  const id = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);

  async function confirm() {
    if (busy || disabled || !dialog.current?.open) return;
    setBusy(true);
    let notice: Notice;
    try {
      notice = await submit();
    } catch {
      notice = { warning: true, text: "未能确认清理结果，请核对最新占用后再决定是否清理。" };
    }
    dialog.current?.close();
    setBusy(false);
    done(notice);
  }

  return (
    <>
      <button className="workspace-button" type="button" aria-haspopup="dialog" disabled={disabled}
        onClick={() => dialog.current?.showModal()}>{label}</button>
      <dialog ref={dialog} className={`task-delete-dialog ${styles.cleanupDialog}`}
        aria-labelledby={id} aria-describedby={`${id}-impact`}
        onCancel={event => { if (busy) event.preventDefault(); }}>
        <p className="eyebrow">LOCAL DATA / CLEANUP</p>
        <h2 id={id}>{title}</h2>
        <div id={`${id}-impact`} className={styles.cleanupImpact}>{children}</div>
        <div className="task-delete-dialog-actions">
          <button className="workspace-button" type="button" disabled={busy} onClick={() => dialog.current?.close()}>取消</button>
          <button className="task-delete-button" type="button" disabled={busy} onClick={confirm}>
            {busy ? "正在清理…" : "确认清理"}
          </button>
        </div>
      </dialog>
    </>
  );
}

async function submitBackup(token: string) {
  const result = await cleanupBackups(token);
  if (result.status === "conflict") return { warning: true, text: result.message };
  const size = fileSize(result.removed_bytes);
  const summary = result.removed_count === 0 && result.removed_bytes > 0
    ? `已移除部分文件，共 ${size}，尚未完整清理任何一份备份。`
    : `已清理 ${result.removed_count} 份重复备份，共 ${size}。`;
  const partial = result.status === "partial";
  return { warning: partial, text: partial ? summary + result.message : summary };
}

const MAX_SELECTION = 100;

function UnfinishedList({ preview, done }: { preview: UnfinishedPreview; done: CleanupProps["done"] }) {
  const [expanded, setExpanded] = useState(false);
  const [ids, setIds] = useState<string[]>([]);
  const { items, total_count, total_bytes, protected_count, cleanup_token } = preview;
  const selected = items.filter(item => ids.includes(item.task_id));
  if (!total_count) return <strong role="status">暂无未完成稿</strong>;

  function toggleList() {
    setExpanded(!expanded);
    setIds([]);
  }

  async function submit() {
    if (!cleanup_token || !ids.length || ids.length > MAX_SELECTION) {
      return { warning: true, text: "请重新核对未完成稿清单。" };
    }
    const result = await cleanupUnfinished(cleanup_token, ids);
    return { warning: result.status !== "completed", text: result.message };
  }

  return (
    <>
      <div className={styles.storageFooter}>
        <div>
          <strong role="status">
            未完成稿 {total_count} 篇，{total_bytes == null ? "占用未知" : `约 ${fileSize(total_bytes)}`}
            {cleanup_token && items.length > 0 ? `，${items.length} 篇可清理` : "，暂无可清理的稿件"}。
          </strong>
          <p>仅可清理停在导入阶段、且最近 24 小时无活动的稿件。{protected_count > 0 && items.length > 0 && `其余 ${protected_count} 篇将保留。`}</p>
        </div>
        {cleanup_token && items.length > 0 && (
          <div className={styles.storageActions}>
            <button type="button" className="workspace-button" aria-expanded={expanded}
              aria-controls="unfinished-list" onClick={toggleList}>
              {expanded ? "退出选择" : "选择未完成稿"}
            </button>
          </div>
        )}
      </div>
      <div id="unfinished-list" hidden={!expanded}>
        <div className={styles.draftChoices}>
          {items.map(item => {
            const checked = ids.includes(item.task_id);
            return (
              <label key={item.task_id}>
                <input type="checkbox" checked={checked} disabled={!checked && ids.length >= MAX_SELECTION}
                  aria-label={item.title} aria-describedby={`draft-time-${item.task_id}`}
                  onChange={() => setIds(checked ? ids.filter(id => id !== item.task_id) : [...ids, item.task_id])} />
                <span>{item.title}</span>
                <small id={`draft-time-${item.task_id}`}>
                  {new Date(item.updated_at).toLocaleString("zh-CN")} · {fileSize(item.size_bytes)}
                </small>
              </label>
            );
          })}
        </div>
        <div className={styles.storageFooter}>
          <span role="status">已选 {ids.length} 篇{items.length > MAX_SELECTION && `，每次最多 ${MAX_SELECTION} 篇`}</span>
          <CleanupAction label="清理所选" title={`清理 ${selected.length} 篇未完成稿？`} disabled={!selected.length}
            submit={submit} done={done}>
            将删除所选稿件的本地副本和专用图片。保留原文件、其他稿件共用的图片和已有备份。清理后无法撤销。
            <ul>
              {selected.map(item => (
                <li key={item.task_id}>{item.title} <small>{new Date(item.updated_at).toLocaleString("zh-CN")}</small></li>
              ))}
            </ul>
          </CleanupAction>
        </div>
      </div>
    </>
  );
}

export function LocalDataPanel() {
  const backups = usePreview(previewBackups);
  const unfinished = usePreview(previewUnfinished);
  const [notice, setNotice] = useState<Notice | null>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const open = backups.phase !== "closed";
  const preview = backups.preview;
  const canClean = preview && !preview.partial && preview.duplicate_count > 0 && preview.cleanup_token;

  function refresh() {
    void backups.load();
    void unfinished.load();
  }

  function togglePanel() {
    setNotice(null);
    if (open) {
      backups.close();
      unfinished.close();
    } else {
      refresh();
    }
  }

  function finishCleanup(result: Notice) {
    setNotice(result);
    toggle.current?.focus({ preventScroll: true });
    // Never retry a write, even if the response was lost. Discard the old preview.
    refresh();
  }

  return (
    <section className={styles.localData} aria-labelledby="local-data-heading">
      <header className={styles.sectionHeading}>
        <div>
          <span>LOCAL / STORAGE</span>
          <h2 id="local-data-heading">本地数据管理</h2>
          <p>查看本地占用，按需清理重复备份和未完成稿。</p>
        </div>
        <button ref={toggle} className="workspace-button" type="button" aria-expanded={open}
          aria-controls="local-data-usage" onClick={togglePanel}>
          {open ? "收起" : "查看占用"}
        </button>
      </header>
      <div id="local-data-usage" hidden={!open}>
        {notice && <div className={notice.warning ? "task-notice task-notice-error" : "task-notice"}
          role={notice.warning ? "alert" : "status"}>{notice.text}</div>}
        {backups.phase === "failed" && <PanelRetry label="本地数据" pending={false} retry={backups.load} />}
        {backups.phase === "loading" && <p role="status">正在统计占用并核对备份…</p>}
        {preview && (
          <>
            <dl className={styles.storageFigures}>
              <div><dt>文章与素材</dt><dd>{fileSize(preview.article_bytes)}</dd></div>
              <div><dt>数据备份</dt><dd>{fileSize(preview.total_bytes)}</dd></div>
              <div>
                <dt>重复备份预计可释放</dt>
                <dd>{preview.partial || (preview.duplicate_count > 0 && !canClean)
                  ? "大小未知" : fileSize(preview.reclaimable_bytes)}</dd>
              </div>
            </dl>
            <div className={styles.storageFooter}>
              <div>
                <strong role="status">{backupSummary(preview)}</strong>
                <p>删除任务不会清除旧备份。需要找回旧稿时，可请 Agent 核对备份。</p>
              </div>
              <div className={styles.storageActions}>
                <button className="workspace-button" type="button" onClick={refresh}>重新统计</button>
                {canClean && (
                  <CleanupAction label="清理重复备份" title={`清理 ${preview.duplicate_count} 份重复备份？`}
                    submit={() => submitBackup(canClean)} done={finishCleanup}>
                    预计可释放 {fileSize(preview.reclaimable_bytes)}。相同的备份各保留一份，清理后还剩 {preview.items.length - preview.duplicate_count} 份。
                    当前文章和素材不受影响。清理后无法撤销。
                  </CleanupAction>
                )}
              </div>
            </div>
          </>
        )}
        <section aria-label="未完成稿" className={styles.unfinished}>
          {unfinished.phase === "failed" && <PanelRetry label="未完成稿" pending={false} retry={unfinished.load} />}
          {unfinished.phase === "loading" && <p role="status">正在统计未完成稿…</p>}
          {unfinished.preview && <UnfinishedList preview={unfinished.preview} done={finishCleanup} />}
        </section>
      </div>
    </section>
  );
}

"use client";

import Link from "@/lib/router";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowIcon } from "@/components/icons";
import { StatusPill } from "@/components/status-pill";
import { WorkspacePageIntro } from "@/components/workspace-page";
import { WorkbenchHeader } from "@/components/workbench-header";
import { deleteTasks, listTasks } from "@/lib/api";
import { clearTaskEdits } from "@/lib/local-edits";
import { useWorkbenchReturn } from "@/lib/use-workbench-return";
import type { Task } from "@/lib/types";
import styles from "./tasks.module.css";

const TASK_PAGE_SIZE = 8;
type TaskHistory = { search: string; searchInput: string; taskPage: number; scrollY: number };

const articleLabels: Record<string, string> = {
  data_policy: "数据与规则解读",
  tutorial_steps: "教程与步骤指南",
  viewpoint_trend: "观点与趋势分析",
  lively_growth: "故事与案例叙事",
};

export default function RecentTasksPage() {
  const [saved] = useState<TaskHistory | undefined>(() => window.history.state?.taskHistory);
  const restoreY = useRef<number | null>(saved?.scrollY ?? 0);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loading, setLoading] = useState(true);
  const [taskError, setTaskError] = useState("");
  const [manageTasks, setManageTasks] = useState(false);
  const [selectedTaskIds, setSelectedTaskIds] = useState<Set<string>>(new Set());
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [taskNotice, setTaskNotice] = useState("");
  const [taskPage, setTaskPage] = useState(saved?.taskPage ?? 1);
  const [taskTotal, setTaskTotal] = useState(0);
  const [taskTotalPages, setTaskTotalPages] = useState(1);
  const [searchInput, setSearchInput] = useState(saved?.searchInput ?? "");
  const [search, setSearch] = useState(saved?.search ?? "");
  const loadSequence = useRef(0);

  const loadTaskPage = useCallback(async (page: number, background = false) => {
    const sequence = ++loadSequence.current;
    if (!background) setLoading(true);
    try {
      const result = await listTasks(page, TASK_PAGE_SIZE, search);
      if (sequence !== loadSequence.current) return;
      // Another window may have removed the last page while this one was away.
      if (page > result.total_pages) {
        setTaskPage(result.total_pages);
        return;
      }
      setTasks(result.items);
      setTaskPage(result.page);
      setTaskTotal(result.total);
      setTaskTotalPages(result.total_pages);
      setTaskError("");
    } catch (reason) {
      if (sequence !== loadSequence.current) return;
      setTaskError(reason instanceof Error ? reason.message : "读取历史任务失败");
    }
    setLoading(false);
  }, [search]);

  useEffect(() => {
    void loadTaskPage(taskPage);
  }, [loadTaskPage, taskPage]);

  useWorkbenchReturn(() => {
    if (!manageTasks) void loadTaskPage(taskPage, true);
  });

  // Restore only once, after the rows and pagination make the old offset reachable.
  useLayoutEffect(() => {
    if (loading || taskError || restoreY.current === null) return;
    window.scrollTo(0, restoreY.current);
    restoreY.current = null;
  }, [loading, taskError]);

  function rememberHistory() {
    const taskHistory: TaskHistory = { search, searchInput, taskPage, scrollY: window.scrollY };
    window.history.replaceState({ ...window.history.state, taskHistory }, "");
  }

  function startManageMode() {
    // A late background response must not move rows under a pending deletion.
    ++loadSequence.current;
    setManageTasks(true);
    setTaskNotice("");
    setTaskError("");
  }

  useEffect(() => {
    if (!confirmDelete) return undefined;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !deleting) setConfirmDelete(false);
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [confirmDelete, deleting]);

  function toggleTaskSelection(taskId: string) {
    setSelectedTaskIds((current) => {
      const next = new Set(current);
      if (next.has(taskId)) next.delete(taskId);
      else next.add(taskId);
      return next;
    });
  }

  function closeManageMode() {
    setManageTasks(false);
    setSelectedTaskIds(new Set());
    setTaskNotice("");
    setTaskError("");
  }

  async function confirmTaskDeletion() {
    const ids = Array.from(selectedTaskIds);
    if (ids.length === 0) return;
    setDeleting(true);
    setTaskError("");
    try {
      const result = await deleteTasks(ids);
      const cleanupFailed = [...result.deleted_task_ids, ...result.missing_task_ids].map(clearTaskEdits).includes(false);
      const nextTotal = Math.max(0, taskTotal - result.deleted_count);
      const nextTotalPages = Math.max(1, Math.ceil(nextTotal / TASK_PAGE_SIZE));
      const nextPage = Math.min(taskPage, nextTotalPages);
      setSelectedTaskIds(new Set());
      setManageTasks(false);
      setConfirmDelete(false);
      const summary = result.asset_cleanup_warnings.length > 0
        ? `已删除 ${result.deleted_count} 个任务，部分素材暂未清理。请解除文件占用后重启工作台服务重试。`
        : `已删除 ${result.deleted_count} 个历史任务。`;
      setTaskNotice(cleanupFailed ? summary + "浏览器未能清理本地编辑副本。" : summary);
      if (nextPage === taskPage) await loadTaskPage(nextPage);
      else setTaskPage(nextPage);
    } catch (reason) {
      setTaskError(reason instanceof Error ? reason.message : "删除历史任务失败");
      setConfirmDelete(false);
    } finally {
      setDeleting(false);
    }
  }

  function changeTaskPage(nextPage: number) {
    if (nextPage < 1 || nextPage > taskTotalPages || nextPage === taskPage) return;
    setSelectedTaskIds(new Set());
    setConfirmDelete(false);
    setTaskNotice("");
    setTaskError("");
    setTaskPage(nextPage);
  }

  return (
    <main className="workspace-page recent-tasks-page">
      <WorkbenchHeader current="/tasks" />
      <WorkspacePageIntro eyebrow="RECENT BRIEFS" title="最近任务" titleId="recent-title" description="打开已有文章，继续编辑与审核。">
        {taskTotal > 0 && !manageTasks ? (
          <button className="workspace-button" type="button" disabled={loading} onClick={startManageMode}>
            管理历史任务
          </button>
        ) : null}
      </WorkspacePageIntro>
      <section className={styles.content} id="recent-tasks" aria-labelledby="recent-title">

        <form className={styles.search} onSubmit={(event) => {
          event.preventDefault();
          closeManageMode();
          setTaskPage(1);
          setSearch(searchInput.trim());
        }}>
          <label htmlFor="task-search">按文章标题查找</label>
          <input id="task-search" type="search" maxLength={200} value={searchInput} onChange={event => setSearchInput(event.target.value)} placeholder="输入标题关键词" />
          <button className="workspace-button workspace-button-primary" type="submit">查找</button>
          {search ? <button className="workspace-button" type="button" onClick={() => { closeManageMode(); setSearchInput(""); setSearch(""); setTaskPage(1); }}>显示全部</button> : null}
        </form>

        {manageTasks ? (
          <div className="task-manage-toolbar" aria-label="历史任务批量管理">
            <button
              className="task-select-all"
              type="button"
              onClick={() => setSelectedTaskIds(
                selectedTaskIds.size === tasks.length ? new Set() : new Set(tasks.map((task) => task.id)),
              )}
            >
              <span className={selectedTaskIds.size === tasks.length ? "task-check is-selected" : "task-check"} aria-hidden="true">
                {selectedTaskIds.size === tasks.length ? "✓" : ""}
              </span>
              {selectedTaskIds.size === tasks.length ? "取消全选" : "全选本页"}
            </button>
            <span className="task-selected-count" aria-live="polite">已选 {selectedTaskIds.size} 项</span>
            <div className="task-manage-toolbar-actions">
              <button className="task-cancel-button" type="button" onClick={closeManageMode}>退出管理</button>
              <button
                className="task-delete-button"
                type="button"
                disabled={selectedTaskIds.size === 0}
                onClick={() => setConfirmDelete(true)}
              >
                删除所选
              </button>
            </div>
          </div>
        ) : null}

        {taskNotice ? <p className="task-notice" role="status">{taskNotice}</p> : null}
        {taskError ? <p className="task-notice task-notice-error" role="alert">{taskError}</p> : null}

        {loading ? <div className="loading-line" role="status">正在读取任务…</div> : null}
        {!loading && taskTotal === 0 ? (
          <div className="empty-state">
            <span>01</span>
            <h3>{search ? "没有找到匹配的任务" : "还没有视觉任务"}</h3>
            <p>{search ? "可以缩短标题关键词，或点击“显示全部”查看历史任务。" : "回到 Agent 对话，给它一个选题或一篇原稿；完成内容整理与规划后，再来这里确认成稿。"}</p>
            <Link className="desk-recent-link" href="/">回到首页开始 <span aria-hidden="true">↗</span></Link>
          </div>
        ) : null}
        <div className="task-list">
          {tasks.map((task, index) => {
            const rowContent = (
              <>
                <span className={manageTasks ? (selectedTaskIds.has(task.id) ? "task-check is-selected" : "task-check") : "task-index"}>
                  {manageTasks ? (selectedTaskIds.has(task.id) ? "✓" : "") : String((taskPage - 1) * TASK_PAGE_SIZE + index + 1).padStart(2, "0")}
                </span>
                <div className="task-main">
                  <h3>{task.title}</h3>
                  <p>{articleLabels[task.article_type ?? ""] ?? "待识别"} · 历史 {task.history_window} 篇 · {new Date(task.updated_at).toLocaleString("zh-CN")}</p>
                </div>
                <StatusPill status={task.status} />
                {manageTasks ? <span className="task-selection-state">{selectedTaskIds.has(task.id) ? "已选择" : "选择"}</span> : <ArrowIcon className="task-arrow" />}
              </>
            );
            return manageTasks ? (
              <button
                aria-checked={selectedTaskIds.has(task.id)}
                className="task-row task-select-row"
                key={task.id}
                role="checkbox"
                type="button"
                onClick={() => toggleTaskSelection(task.id)}
              >
                {rowContent}
              </button>
            ) : (
              <Link className="task-row" href={`/tasks/${task.id}`} key={task.id} onClick={rememberHistory}>{rowContent}</Link>
            );
          })}
        </div>
        {!loading && taskTotal > 0 ? (
          <nav className="task-pagination" aria-label="历史任务分页">
            <p>共 {taskTotal} 篇 · 第 {taskPage} / {taskTotalPages} 页</p>
            <div>
              <button
                type="button"
                disabled={taskPage <= 1}
                onClick={() => changeTaskPage(taskPage - 1)}
              >
                上一页
              </button>
              <span aria-current="page">{taskPage}</span>
              <button
                type="button"
                disabled={taskPage >= taskTotalPages}
                onClick={() => changeTaskPage(taskPage + 1)}
              >
                下一页
              </button>
            </div>
          </nav>
        ) : null}
      </section>

      {confirmDelete ? (
        <div className="task-delete-modal" role="presentation" onMouseDown={(event) => {
          if (event.currentTarget === event.target && !deleting) setConfirmDelete(false);
        }}>
          <section className="task-delete-dialog" role="dialog" aria-modal="true" aria-labelledby="delete-task-title">
            <p className="eyebrow">LOCAL DATA / CLEANUP</p>
            <h2 id="delete-task-title">删除 {selectedTaskIds.size} 个历史任务？</h2>
            <p>
              将清理这些任务的本地正文、预览、生成图片和冻结交付资产。曾完成最终冻结的任务仍会保留不含正文和图片的轻量视觉记录，用于最近 5 篇主题避重。公众号后台已有草稿和已发布文章不会受影响。
            </p>
            <ul>
              {tasks.filter((task) => selectedTaskIds.has(task.id)).slice(0, 3).map((task) => <li key={task.id}>{task.title}</li>)}
              {selectedTaskIds.size > 3 ? <li>以及另外 {selectedTaskIds.size - 3} 个任务</li> : null}
            </ul>
            <div className="task-delete-dialog-actions">
              <button className="task-cancel-button" type="button" disabled={deleting} onClick={() => setConfirmDelete(false)}>保留任务</button>
              <button className="task-delete-button" type="button" disabled={deleting} onClick={confirmTaskDeletion}>
                {deleting ? "正在删除…" : "确认永久删除"}
              </button>
            </div>
          </section>
        </div>
      ) : null}
    </main>
  );
}

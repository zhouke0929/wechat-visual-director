"use client";

import { themeReview } from "@/lib/theme-coverage";
import { groupThemes, themeGroupLabel } from "@/lib/theme-groups";
import { WorkspacePageIntro } from "@/components/workspace-page";
import { WorkbenchHeader } from "@/components/workbench-header";
import { PanelRetry } from "@/components/panel-retry";
import ImportDialog, { type PendingThemeChange } from "./import-dialog";
import ThemeCompare from "./theme-compare";
import { GallerySpecimen, useGallerySpecimens } from "./gallery-specimen";

import Link from "@/lib/router";
import { ChangeEvent, MouseEvent, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { deleteThemePack, getThemeGallerySummary, installThemePack, themePackExportUrl, ThemeConflict, undoThemeReplacement } from "@/lib/api";
import type { ThemeGallerySummary, ThemeImportResult } from "@/lib/types";
import styles from "./theme-gallery.module.css";

type GalleryHistory = { group: string; pinned: string; scrollY: number };

export default function ThemeGalleryPage() {
  const [saved] = useState<GalleryHistory | undefined>(() => window.history.state?.galleryHistory);
  const restoreY = useRef(saved?.scrollY ?? 0);
  const [themes, setThemes] = useState<ThemeGallerySummary[]>([]);
  const { samples, failed, retry } = useGallerySpecimens(themes);
  const [pinnedId, setPinnedId] = useState(saved?.pinned ?? "");
  const [pair, setPair] = useState<[string, string] | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [sample, setSample] = useState("");
  const [activeCollection, setCollection] = useState<"official" | "custom">(
    () => new URLSearchParams(window.location.search).get("collection") === "custom" ? "custom" : "official",
  );
  const [activeGroup, setActiveGroup] = useState(saved?.group ?? "");
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<PendingThemeChange | null>(null);
  const [reload, setReload] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const sequence = useRef(0);

  function setActiveCollection(collection: typeof activeCollection) {
    setCollection(collection);
    const url = new URL(window.location.href);
    if (collection === "custom") url.searchParams.set("collection", "custom");
    else url.searchParams.delete("collection");
    window.history.replaceState(window.history.state, "", url);
  }

  useLayoutEffect(() => { window.scrollTo(0, 0); }, []);
  useLayoutEffect(() => {
    if (!loaded || !restoreY.current) return;
    window.scrollTo(0, restoreY.current);
    restoreY.current = 0;
  }, [loaded]);

  function rememberBrowse() {
    const galleryHistory: GalleryHistory = { group: activeGroup, pinned: pinnedId, scrollY: window.scrollY };
    window.history.replaceState({ ...window.history.state, galleryHistory }, "");
  }

  const refresh = async () => {
    const request = ++sequence.current;
    try {
      const collection = await getThemeGallerySummary();
      if (sequence.current !== request) return;
      setThemes(collection);
      setLoaded(true);
      setReload(false);
    } catch {
      if (sequence.current === request) setReload(true);
    }
  };

  useEffect(() => {
    void refresh();
    return () => { sequence.current++; };
  }, []);

  const officialThemes = useMemo(() => themes.filter((theme) => theme.source !== "custom"), [themes]);
  const customThemes = useMemo(() => themes.filter((theme) => theme.source === "custom" && theme.availability !== "unavailable"), [themes]);
  const unavailableThemes = useMemo(() => themes.filter((theme) => theme.availability === "unavailable"), [themes]);
  const officialGroups = useMemo(() => groupThemes(officialThemes), [officialThemes]);
  const choices = useMemo(() => [...officialThemes, ...customThemes], [officialThemes, customThemes]);
  const pinned = choices.find((item) => item.id === pinnedId);

  function compare(theme: ThemeGallerySummary) {
    if (!pinned) setPinnedId(theme.id);
    else if (pinned.id === theme.id) setPinnedId("");
    else setPair([pinned.id, theme.id]);
  }
  const collectionThemes = activeCollection === "official" ? officialThemes : customThemes;
  const visibleThemes = activeCollection === "official" && activeGroup
    ? officialGroups.find((group) => group.label === activeGroup)?.options ?? officialThemes
    : collectionThemes;

  const handleInstall = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (file) void writeTheme(() => installThemePack(file), file);
  };

  async function writeTheme(write: () => Promise<ThemeImportResult>, file?: File) {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    setSample("");
    try {
      const result = await write();
      const action = {
        installed: "已导入", replaced: "已替换，可在卡片上撤销", saved_as: "已另存，原主题已保留",
        unchanged: "已在主题库中，没有重复导入", restored: "已恢复到上一版",
      }[result.outcome];
      const kept = result.delivery_report?.installation_warnings?.includes("original_theme_file_retained");
      setNotice(`「${result.manifest.name}」${action}。${kept ? "原来的损坏文件已保留。" : ""}`);
      setSample(result.manifest.id);
      setActiveCollection("custom");
      await refresh();
      setPending(null);
    } catch (reason) {
      if (reason instanceof ThemeConflict && file) {
        setPending({ type: "import", file, conflict: reason.conflict });
        return;
      }
      setPending(null);
      setError(reason instanceof Error && !(reason instanceof TypeError) ? reason.message : "未收到操作结果，请先核对主题库。");
      await refresh();
    } finally {
      setBusy(false);
    }
  }

  const handleDelete = async (event: MouseEvent, theme: ThemeGallerySummary) => {
    event.preventDefault();
    event.stopPropagation();
    if (!theme.revision || !window.confirm(`从本机删除“${theme.label}”及其备份？文章内容不会被删除。`)) return;
    setBusy(true);
    setError("");
    setNotice("");
    setSample("");
    try {
      await deleteThemePack(theme.id, theme.revision);
      await refresh();
      setNotice(`${theme.label} 已从本机主题库移除。`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "删除失败");
      await refresh();
    } finally {
      setBusy(false);
    }
  };

  const handleExport = (event: MouseEvent, theme: ThemeGallerySummary) => {
    event.preventDefault();
    event.stopPropagation();
    window.location.href = themePackExportUrl(theme.id);
  };

  const foundationCount = (theme: ThemeGallerySummary) => theme.foundation_count ?? (theme.foundation_specimens ?? theme.rhythm_primitives)?.length ?? 0;
  return (
    <main className={`workspace-page ${styles.page}`}>
      <WorkbenchHeader current="/theme-gallery" />
      <WorkspacePageIntro eyebrow="THEME LIBRARY" title="主题样本册" description="点开一套看整篇样张和部件，也可以选两套对比同一篇文章。" />

      <nav className={styles.collections} aria-label="主题集合">
        <div className={styles.collectionTabs}>
          <button
            className={activeCollection === "official" ? styles.activeCollection : ""}
            aria-pressed={activeCollection === "official"}
            onClick={() => setActiveCollection("official")}
            type="button"
          >
            官方主题 <span>{officialThemes.length}</span>
          </button>
          <button
            className={activeCollection === "custom" ? styles.activeCollection : ""}
            aria-pressed={activeCollection === "custom"}
            onClick={() => setActiveCollection("custom")}
            type="button"
          >
            我的主题 <span>{customThemes.length}</span>
          </button>
        </div>
        <div className={styles.importControl}>
          <input
            accept=".json,.zip,.vdtheme,application/json,application/zip"
            onChange={handleInstall}
            ref={fileInput}
            type="file"
          />
          <button className="workspace-button" ref={trigger} disabled={busy} onClick={() => fileInput.current?.click()} type="button" title="仅接收声明式主题扩展包，不执行 CSS 或脚本">
            {busy ? "正在处理…" : "导入主题扩展包"}
          </button>
        </div>
      </nav>

      {error ? <p role="alert" className={styles.error}>{error}</p> : null}
      {failed && <div className={styles.feedback}><PanelRetry label="卡片样张" pending={false}
        message="卡片样张暂未加载，仍可查看整篇或对比主题。" retry={retry} /></div>}
      {notice ? <p role="status" className={styles.notice}>{notice}
        {sample && <Link href={`/theme-gallery/${sample}`} onClick={rememberBrowse}>查看样张 →</Link>}
      </p> : null}
      {reload && <div className={styles.feedback}><PanelRetry label="主题库" pending={busy}
        message="主题列表没有刷新，请先重新加载。" retry={async () => { setBusy(true); await refresh(); setBusy(false); }} /></div>}
      {pending && <ImportDialog change={pending} busy={busy} dismiss={() => {
        setPending(null);
        if (pending.type === "import") requestAnimationFrame(() => trigger.current?.focus({ preventScroll: true }));
      }}
        onImport={(file, decision) => void writeTheme(() => installThemePack(file, decision))}
        onUndo={(id, token) => void writeTheme(() => undoThemeReplacement(id, token))}
      />}
      {unavailableThemes.length > 0 && <section className={styles.error} role="status" aria-label="暂不可用的主题">
        <strong>{unavailableThemes.length} 个自定义主题暂不可用，正常主题仍可浏览。</strong>
        <ul>{unavailableThemes.map((theme) => <li key={theme.id}>{theme.label}：{theme.diagnostic?.message}（{theme.diagnostic?.code}）</li>)}</ul>
        <p>请让 Agent 检查这些主题并修复后重新导入；原文件没有被自动删除。</p>
      </section>}
      {!reload && !error && !loaded ? <p className={styles.loading}>正在装订主题样本……</p> : null}

      {activeCollection === "custom" && loaded && !error && customThemes.length === 0 ? (
        <section className={styles.emptyCollection}>
          <span>YOUR VISUAL DNA / 00</span>
          <h2>这里会收纳你自己的阅读气质。</h2>
          <p>
            推荐给已安装 Skill 的 Agent 喜欢的组件截图，更容易对齐风格；没有图也可描述需求探索。它会寻找具体参考、联想并延展整套视觉语言；完成的扩展包可在这里浏览、导入和导出，再用于真实文章。
          </p>
          <button className="workspace-button workspace-button-primary" disabled={busy} onClick={() => fileInput.current?.click()} type="button">导入第一套主题</button>
        </section>
      ) : null}

      {activeCollection === "official" && officialGroups.length > 1 && (
        <div className={styles.groupBar}>
          <div className={styles.groupFilters} role="group" aria-label="按主题分组筛选">
            <button type="button" aria-pressed={!activeGroup} onClick={() => setActiveGroup("")}>全部</button>
            {officialGroups.map(({ label }) => (
              <button type="button" key={label} aria-pressed={activeGroup === label} onClick={() => setActiveGroup(label)}>{label}</button>
            ))}
          </div>
          <span role="status">{visibleThemes.length} 套</span>
        </div>
      )}

      {visibleThemes.length > 0 && <section className={`${styles.themeGrid} ${activeCollection === "custom" ? styles.customGrid : ""}`} aria-label={`${activeCollection === "official" ? "官方" : "我的"}视觉主题`}>
        {visibleThemes.map((theme, index) => {
          const review = theme.source === "custom" ? themeReview(theme.delivery_report) : null;
          const chosen = pinned?.id === theme.id;
          const compareLabel = chosen ? `取消对比${theme.label}` : pinned
            ? `${theme.label}与${pinned.label}对比` : `${theme.label}加入对比`;
          return (
            <article className={styles.themeCard} key={theme.id} data-selected={chosen}>
              <div className={styles.cardTop}>
                <span>{String(index + 1).padStart(2, "0")}</span>
                <h2>{theme.label}</h2>
                <small>{review?.status ?? themeGroupLabel(theme)}</small>
              </div>
              <GallerySpecimen theme={theme} html={samples?.[theme.id]} pending={!samples && !failed} />
              {review?.layout && <p className={styles.coverage}>{review.layout}</p>}
              <p className={styles.cardTags}>{theme.ideal_for.join(" · ")}</p>
              <div className={styles.cardFooter}>
                <button type="button" className={styles.compare} disabled={busy} aria-pressed={chosen}
                  aria-label={compareLabel} onClick={() => compare(theme)}>
                  <i aria-hidden="true" />{chosen ? "已选对比" : pinned ? "与它对比" : "加入对比"}
                </button>
                <Link className={styles.detailLink} href={`/theme-gallery/${theme.id}`} onClick={rememberBrowse}
                  aria-label={`查看${theme.label}样张`}>查看样张 →</Link>
              </div>
              {theme.source === "custom" && (
                <footer className={styles.cardFooter}>
                  {theme.undo_token ? <button className={styles.undo} type="button" disabled={busy || reload} onClick={() =>
                    setPending({ type: "undo", id: theme.id, name: theme.label, token: theme.undo_token! })}>撤销替换</button>
                    : <span>{foundationCount(theme) + theme.semantic_component_count} 个部件</span>}
                  <div className={styles.cardActions}>
                    <button onClick={(event) => handleExport(event, theme)} type="button">导出</button>
                    <button disabled={busy || reload || !theme.revision} onClick={(event) => handleDelete(event, theme)} type="button">删除</button>
                  </div>
                </footer>
              )}
            </article>
          );
        })}
      </section>}
      {pinned && <div className={styles.selection}>
        <span role="status">已选 <strong>{pinned.label}</strong>，再选一套对比</span>
        <button className="workspace-button" type="button" onClick={() => setPinnedId("")}>取消对比</button>
      </div>}
      {pair && <ThemeCompare themes={choices} initial={pair} onDismiss={() => setPair(null)} />}
    </main>
  );
}

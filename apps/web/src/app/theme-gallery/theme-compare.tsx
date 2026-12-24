import { memo, useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { MediaDialog } from "@/components/media-review";
import { PanelRetry } from "@/components/panel-retry";
import { getThemeGallery } from "@/lib/api";
import { PREVIEW_PROFILES } from "@/lib/preview-profiles";
import type { ThemeGallerySummary } from "@/lib/types";
import { createComparisonScroll, passages } from "./comparison-scroll";
import detail from "./[themeId]/theme-detail.module.css";
import styles from "./theme-compare.module.css";

type SampleProps = {
  side: number;
  theme: ThemeGallerySummary;
  reader: ReturnType<typeof createComparisonScroll>;
};

const Sample = memo(function Sample({ side, theme, reader }: SampleProps) {
  const article = useRef<HTMLElement>(null);
  const [attempt, setAttempt] = useState(0);
  const [html, setHtml] = useState<string | null>(null);

  useEffect(() => {
    const request = new AbortController();
    getThemeGallery(theme.id, request.signal).then(items => {
      if (request.signal.aborted) return;
      const sample = items.find(item => item.id === theme.id && item.availability !== "unavailable");
      setHtml(sample?.article_preview_html ?? "");
    }).catch(() => {
      if (!request.signal.aborted) setHtml("");
    });
    return () => request.abort();
  }, [theme.id, attempt]);

  useLayoutEffect(() => {
    const node = article.current;
    if (!node || !html) return;
    const detach = reader.attach(side, node.parentElement!, node);
    if (!detach) setHtml("");
    return detach;
  }, [html, reader, side]);

  if (html === null && !attempt) return <p className={styles.loading} role="status">正在加载样张…</p>;
  if (!html) return (
    <PanelRetry label="样张" pending={html === null} retry={async () => {
      setHtml(null);
      setAttempt(value => value + 1);
    }} />
  );
  return (
    <div className={styles.viewport} role="region" aria-label={theme.label + "样张"} tabIndex={0}>
      <article ref={article} className={detail.phone} onErrorCapture={() => setHtml("")}
        dangerouslySetInnerHTML={{ __html: html }} />
    </div>
  );
});

type Props = {
  themes: ThemeGallerySummary[];
  initial: [string, string];
  onDismiss: () => void;
};

export default function ThemeCompare({ themes, initial, onDismiss }: Props) {
  const [pair, setPair] = useState(initial);
  const [tab, setTab] = useState(0);
  const [reader] = useState(createComparisonScroll);
  const selected = pair.map(id => themes.find(theme => theme.id === id)!);

  return (
    <MediaDialog className={styles.dialog} kicker="THEME COMPARISON" title="同稿对比 · 公开样张"
      label="同稿对比" onDismiss={onDismiss}>
      <div className={styles.tools}>
        <nav aria-label="样张定位" className={styles.passages}>
          {passages.map(label => (
            <button key={label} type="button" onClick={() => reader.jump(label)}>{label}</button>
          ))}
        </nav>
        <label className={styles.link}>
          <input type="checkbox" defaultChecked aria-label="同步滚动" onChange={event => reader.setLinked(event.target.checked)} />
          同步滚动
        </label>
        <div className={styles.tabs}>
          {selected.map(({ label }, side) => (
            <button key={side} type="button" aria-pressed={tab === side} onClick={() => {
              if (tab !== side) reader.follow(side);
              setTab(side);
            }}>{label}</button>
          ))}
        </div>
      </div>
      <div className={styles.pages} style={{ "--gallery-viewport-width": PREVIEW_PROFILES.mobile.viewport_width + "px" } as CSSProperties}>
        {selected.map((theme, side) => (
          <section key={side} className={styles.column} data-active={tab === side}>
            <div className={styles.selector}>
              <select aria-label={side === 0 ? "左侧主题" : "右侧主题"} value={theme.id} onChange={event => {
                const id = event.target.value;
                setPair(side === 0 ? [id, pair[1]] : [pair[0], id]);
                setTab(side);
              }}>
                {themes.map(option => (
                  <option key={option.id} value={option.id} disabled={option.id === pair[1 - side]}>
                    {option.label}
                  </option>
                ))}
              </select>
            </div>
            <Sample key={theme.id} theme={theme} side={side} reader={reader} />
          </section>
        ))}
      </div>
    </MediaDialog>
  );
}

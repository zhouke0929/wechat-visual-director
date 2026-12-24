import { useEffect, useRef, useState } from "react";
import { getThemeCardSpecimens } from "@/lib/api";
import type { ThemeGallerySummary } from "@/lib/types";
import styles from "./theme-gallery.module.css";

export function useGallerySpecimens(themes: ThemeGallerySummary[]) {
  const [samples, setSamples] = useState<Record<string, string>>();
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  // A new listing may come from an import or replacement under the same theme ID.
  useEffect(() => {
    if (!themes.length) return;
    const request = new AbortController();
    setSamples(undefined);
    setFailed(false);
    getThemeCardSpecimens(request.signal, "gallery").then((items) => {
      if (!request.signal.aborted) setSamples(items);
    }).catch(() => {
      if (!request.signal.aborted) setFailed(true);
    });
    return () => request.abort();
  }, [themes, attempt]);

  return { samples, failed, retry: async () => setAttempt((n) => n + 1) };
}

// A fixed layout width keeps the same line breaks across the catalog. Scale the
// whole miniature, not the type or decoration inside an individual theme.
const WIDTH = 465;
const HEIGHT = 272;

function sampleDocument(markup: string, overlay: boolean) {
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <style>
      html { background: white; }
      body { margin: 0; display: grid; align-items: center; min-height: 100vh; box-sizing: border-box;
             padding: ${overlay ? 36 : 0}px 18px 0; overflow: hidden; }
      main { min-width: 0; }
      main > :first-child { margin-top: 0 !important; }
      main > :last-child { margin-bottom: 0 !important; }
    </style></head><body><main>${markup}</main></body></html>`;
}

export function GallerySpecimen({ theme, html, pending }: {
  theme: ThemeGallerySummary; html?: string; pending: boolean;
}) {
  const frame = useRef<HTMLIFrameElement>(null);
  const preview = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  // Floating stickers extend above the normal heading box. Reserve extra room
  // for those specimens without stretching the other cards in the row.
  const overlay = !!html?.includes('data-decoration-layer="overlay"');
  const width = overlay ? 560 : WIDTH;
  useEffect(() => {
    const upcoming = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) {
        setVisible(true);
        upcoming.disconnect();
      }
    }, { rootMargin: "600px 0px" });
    upcoming.observe(preview.current!);
    return () => upcoming.disconnect();
  }, []);
  useEffect(() => {
    const el = frame.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => {
      el.style.transform = `scale(${entry.contentRect.width / width})`;
    });
    observer.observe(el.parentElement!);
    return () => observer.disconnect();
  }, [visible, width, html]);

  return (
    <div ref={preview} className={styles.miniature} style={{ aspectRatio: `${WIDTH} / ${HEIGHT}` }} aria-hidden="true">
      {html && visible ? <iframe title={`${theme.label}章节与正文样张`} sandbox="" tabIndex={-1}
        ref={frame} width={width} height={Math.round(width * HEIGHT / WIDTH)} srcDoc={sampleDocument(html, overlay)} />
        : pending || !visible ? <span>加载样张…</span>
        : <div className={styles.fallback}>
          <div className={styles.palette}>{theme.palette.map((color, i) => <i key={i} style={{ backgroundColor: color }} />)}</div>
          {theme.description}
        </div>}
    </div>
  );
}

// Public samples share source blocks, but hero, component and picture heights vary.
const markers = [
  // The sample's first heading is a chapter. Some layouts omit its level.
  ["章节", '[data-editor-block-type="heading"]'],
  ["引用", '[data-editor-block-type="quote"]'],
  ["配图", ".source-image-anchor"],
  ["表格", '[data-editor-block-type="table"]'],
];
export const passages = ["开头", ...markers.map(([label]) => label), "文末"];

type Position = { key: string; progress: number };
type Point = { key: string; top: number; passage?: string };

function measure(viewport: HTMLElement, article: HTMLElement) {
  const origin = viewport.getBoundingClientRect().top - viewport.scrollTop;
  const end = Math.max(0, viewport.scrollHeight - viewport.clientHeight);
  const points: Point[] = [{ key: "开头", top: 0 }];
  const blocks = article.querySelectorAll<HTMLElement>(
    "[data-gallery-production-article] main > :is([data-editor-block-ids], .source-image-anchor[id])",
  );
  for (const block of blocks) {
    const key = block.dataset.editorBlockIds ?? block.id;
    const top = Math.min(end, Math.max(0, block.getBoundingClientRect().top - origin - 8));
    const passage = markers.find(([, selector]) => block.matches(selector))?.[0];
    points.push({ key, top, passage });
  }
  points.push({ key: "文末", top: end });
  return points;
}

function read(points: Point[], top: number): Position {
  let i = 0;
  while (i + 1 < points.length && points[i + 1].top <= top + 0.5) i++;
  const height = points[i + 1]?.top - points[i].top;
  return { key: points[i].key, progress: height ? Math.max(0, (top - points[i].top) / height) : 0 };
}

export function createComparisonScroll() {
  const positions: Position[] = [{ key: "开头", progress: 0 }, { key: "开头", progress: 0 }];
  const views = new Map<number, () => void>();
  let linked = true;
  let last = 0;

  function follow(side: number) {
    positions[side] = positions[1 - side];
    views.get(side)?.();
  }

  function attach(side: number, viewport: HTMLElement, article: HTMLElement) {
    let points = measure(viewport, article);
    // A partial response must not silently send just one column to a passage.
    if (markers.some(([label]) => !points.some(point => point.passage === label))) return;
    let written = -1;

    function restore() {
      const { key, progress } = positions[side];
      const i = points.findIndex(point => point.key === key || point.passage === key);
      if (i === -1) return;
      const start = points[i].top;
      viewport.scrollTop = start + progress * ((points[i + 1]?.top ?? start) - start);
      // The browser rounds/clamps the write. Never feed that scroll event back.
      written = viewport.scrollTop;
    }

    function onScroll() {
      if (Math.abs(viewport.scrollTop - written) < 0.5) return;
      written = -1;
      last = side;
      positions[side] = read(points, viewport.scrollTop);
      if (linked) follow(1 - side);
    }

    const resize = new ResizeObserver(() => {
      points = measure(viewport, article);
      restore();
    });
    resize.observe(article);
    resize.observe(viewport);
    viewport.addEventListener("scroll", onScroll);
    views.set(side, restore);
    restore();
    return () => {
      resize.disconnect();
      viewport.removeEventListener("scroll", onScroll);
      views.delete(side);
    };
  }

  return {
    attach,
    follow,
    jump(key: string) {
      positions.fill({ key, progress: 0 });
      views.forEach(restore => restore());
    },
    setLinked(value: boolean) {
      linked = value;
      if (linked) follow(1 - last);
    },
  };
}

import { absoluteApiUrl } from "@/lib/api";
import type { VideoPoster } from "@/lib/types";

export function videoReminder(count: number) {
  return `${count} 处视频需在公众号后台手动插入`;
}

export function VideoPosterNote({ posters }: { posters?: VideoPoster[] }) {
  if (!posters?.length) return null;
  return (
    <details className="video-poster-note">
      <summary>{videoReminder(posters.length)}</summary>
      <div>
        <p>请在公众号后台把下列图片换成原视频。</p>
        <ol>
          {posters.map(poster => (
            <li key={poster.block_id}>
              <span>原图 {poster.source_index}</span>
              {poster.content_url
                ? <img alt="视频海报" loading="lazy" src={absoluteApiUrl(poster.content_url)} />
                : <small>待导入</small>}
              <span>{poster.caption || "视频海报"}</span>
            </li>
          ))}
        </ol>
      </div>
    </details>
  );
}

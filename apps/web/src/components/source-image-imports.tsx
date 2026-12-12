import type { PreflightFinding } from "@/lib/types";

type Props = {
  missing: ReturnType<typeof pendingSourceImages>;
  busyBlockId: string | null;
  onImport: (finding: PreflightFinding, file: File) => Promise<void>;
};

function filenameOf(source: unknown) {
  if (typeof source !== "string" || source.toLowerCase().startsWith("data:")) return "";
  const filename = source.split(/[?#]/, 1)[0].split(/[/\\]/).at(-1) ?? "";
  try {
    return decodeURIComponent(filename);
  } catch {
    return filename;
  }
}

export function pendingSourceImages(findings: PreflightFinding[]) {
  return findings.filter((finding) => finding.resolution_policy === "REPLACE_ASSET" && finding.block_id)
    .map((finding, i) => ({ finding, title: `原稿图片 ${i + 1}`, filename: filenameOf(finding.details?.source) }))
    .filter(({ finding }) => !finding.resolved_at);
}

export function SourceImageImports({ missing, busyBlockId, onImport }: Props) {
  if (!missing.length) return null;
  return (
    <section aria-label="待导入的原稿图片" className="image-editor source-image-imports" id="source-image-imports">
      {missing.map(({ finding, title, filename }) => {
        return (
          <div className="image-slot-card" key={finding.block_id}>
            <div className="image-slot-title-row">
              <strong>{title}</strong><span>待导入</span>
            </div>
            {filename ? <p>{filename}</p> : null}
            <label className={`workspace-button image-upload-button${busyBlockId ? " disabled" : ""}`}>
              {busyBlockId === finding.block_id ? "上传中…" : "上传原图"}
              <input
                accept="image/png,image/jpeg,image/webp"
                aria-label={`上传${title}${filename ? `：${filename}` : ""}`}
                disabled={Boolean(busyBlockId)}
                onChange={(event) => {
                  const file = event.currentTarget.files?.[0];
                  event.currentTarget.value = "";
                  if (file) void onImport(finding, file);
                }}
                type="file"
              />
            </label>
            <small>PNG / JPG / WebP，至少 480 × 240 像素</small>
          </div>
        );
      })}
    </section>
  );
}

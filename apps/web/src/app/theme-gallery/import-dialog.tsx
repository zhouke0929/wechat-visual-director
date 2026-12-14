import { MediaDialog } from "@/components/media-review";
import type { ThemeImportConflict } from "@/lib/types";
import styles from "./theme-gallery.module.css";

function differences(conflict: ThemeImportConflict) {
  const changed = new Set(conflict.changed_fields);
  const groups = [
    ["组件布局", "design_system"], ["配色", "palette"], ["基础主题", "base_theme"],
    ["风格设定", "visual_dna", "tone", "material_tags", "personality"],
    ["组件设置", "component_contract"], ["主题信息", "name", "description", "english", "ideal_for", "author", "version"],
  ];
  const labels = groups.filter(([, ...keys]) => keys.some(key => changed.has(key))).map(([label]) => label);
  return labels.length ? `不同之处：${labels.join("、")}。` : "两份文件的主题标识相同，内容不同。";
}

export type PendingThemeChange =
  | { type: "import"; file: File; conflict: ThemeImportConflict }
  | { type: "undo"; id: string; name: string; token: string };

function ThemeProof({ caption, theme }: { caption: string; theme: ThemeImportConflict["current"] }) {
  return (
    <section className={styles.proof}>
      <div><strong>{caption}</strong><span>{theme.version}</span></div>
      <div className={styles.palette} aria-hidden>
        {["primary", "secondary", "accent", "surface"].map(key => <i key={key} style={{ backgroundColor: theme.palette[key] }} />)}
      </div>
      <h4>{theme.name}</h4>
      <p>{theme.description}</p>
    </section>
  );
}

type Props = {
  change: PendingThemeChange;
  busy: boolean;
  dismiss: () => void;
  onImport: (file: File, decision: { action: "replace" | "save_as"; token: string }) => void;
  onUndo: (id: string, token: string) => void;
};

export default function ImportDialog({ change, busy, dismiss, onImport, onUndo }: Props) {
  const replacing = change.type === "import";
  const title = replacing ? "这套主题已有另一个版本" : "撤销上次替换？";
  return (
    <MediaDialog className={styles.importDialog} kicker={replacing ? "IMPORT THEME" : "RESTORE THEME"}
      label={title} title={title} busy={busy} onDismiss={dismiss} dismissLabel="取消">
      {replacing ? (
        <>
          <div className={styles.proofs}>
            <ThemeProof caption="本机已有" theme={change.conflict.current} />
            <ThemeProof caption="准备导入" theme={change.conflict.incoming} />
          </div>
          <p className={styles.impact}>
            <strong>{differences(change.conflict)}</strong><br />
            另存保留两套，替换可撤销一次。已有文章的排版不变。
          </p>
          <footer>
            <button className="workspace-button" type="button" disabled={busy}
              onClick={() => onImport(change.file, { action: "replace", token: change.conflict.token })}>替换本机版本</button>
            <button className="workspace-button workspace-button-primary" type="button" disabled={busy}
              onClick={() => onImport(change.file, { action: "save_as", token: change.conflict.token })}>另存为新主题</button>
          </footer>
        </>
      ) : (
        <>
          <p className={styles.impact}>「{change.name}」将恢复到替换前的版本。当前版本将从主题库移除，已有文章的排版不变。</p>
          <footer>
            <button className="workspace-button workspace-button-primary" type="button" disabled={busy}
              onClick={() => onUndo(change.id, change.token)}>{busy ? "正在恢复…" : "恢复上一版"}</button>
          </footer>
        </>
      )}
    </MediaDialog>
  );
}

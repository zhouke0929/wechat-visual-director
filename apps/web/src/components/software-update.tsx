import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import Link from "@/lib/router";
import { getSoftwareUpdate, ignoreSoftwareUpdate, type SoftwareUpdate } from "@/lib/api";
import styles from "./software-update.module.css";

type UpdateActions = {
  status: SoftwareUpdate | null;
  ignore: (version: string) => Promise<void>;
};
const UpdateContext = createContext<UpdateActions | null>(null);

// The provider stays mounted during workbench navigation. The server owns the
// weekly cache and the ignored version; nothing about this probe gates startup.
export function SoftwareUpdateProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<SoftwareUpdate | null>(null);
  const initial = useRef<Promise<SoftwareUpdate> | null>(null);
  const ignoredElsewhere = useRef(new Set<string>());
  const channel = useRef<BroadcastChannel | null>(null);
  useEffect(() => {
    let live = true;
    try {
      if (typeof BroadcastChannel !== "undefined") {
        const updates = new BroadcastChannel("workbench:ignored-software-update");
        channel.current = updates;
        updates.onmessage = ({ data }) => {
          if (typeof data !== "string") return;
          ignoredElsewhere.current.add(data);
          setStatus((value) => value?.update?.version === data ? { ...value, update: null } : value);
        };
      }
    } catch { /* Embedded browsers can disallow inter-tab communication. */ }
    initial.current ??= getSoftwareUpdate();
    void initial.current.then((result) => {
      if (live) setStatus(result.update && ignoredElsewhere.current.has(result.update.version)
        ? { ...result, update: null } : result);
    }).catch(() => { /* Update checks must not interrupt article editing. */ });
    return () => { live = false; channel.current?.close(); channel.current = null; };
  }, []);

  async function ignore(version: string) {
    const result = await ignoreSoftwareUpdate(version);
    setStatus(result);
    channel.current?.postMessage(version);
  }
  return <UpdateContext.Provider value={{ status, ignore }}>{children}</UpdateContext.Provider>;
}

export function LocalSettingsLink({ current, className }: { current?: boolean; className?: string }) {
  const hasUpdate = !!useContext(UpdateContext)?.status?.update && !current;
  return <Link href="/settings" aria-current={current ? "page" : undefined}
    className={className} title={hasUpdate ? "有新版本可用" : undefined}>
    <span className={hasUpdate ? styles.marked : undefined}>本地设置</span>
    {hasUpdate && <span className="visually-hidden">，有新版本可用</span>}
  </Link>;
}

const upgradePrompt = "请按官方安装说明 https://github.com/zhouke0929/wechat-visual-director/blob/main/INSTALL_FOR_AGENT.md 升级本机的 wechat-visual-director。只升级到已正式发布、且有本机安装包和校验文件的稳定版；不满足就保留当前版本。保留现有任务和配置，升级后打开本地工作台。";

async function copyUpgradePrompt() {
  try {
    await navigator.clipboard.writeText(upgradePrompt);
  } catch {
    // Some embedded browsers expose only the user-initiated copy command.
    const field = document.createElement("textarea");
    field.value = upgradePrompt;
    field.readOnly = true;
    field.className = "visually-hidden";
    const previous = document.activeElement;
    document.body.append(field);
    try {
      field.focus({ preventScroll: true });
      field.select();
      if (!document.execCommand("copy")) throw new Error("copy unavailable");
    } finally {
      field.remove();
      if (previous instanceof HTMLElement) previous.focus({ preventScroll: true });
    }
  }
}

export function SoftwareUpdateNotice() {
  const context = useContext(UpdateContext);
  const offer = context?.status?.update;
  if (!context?.status || !offer) return null;
  return <UpdateOffer key={offer.version} offer={offer} current={context.status.current_version} ignore={context.ignore} />;
}

function UpdateOffer({ offer, current, ignore }: {
  offer: NonNullable<SoftwareUpdate["update"]>;
  current: string;
  ignore: UpdateActions["ignore"];
}) {
  const [copy, setCopy] = useState<"idle" | "copying" | "copied" | "failed">("idle");
  const [dismiss, setDismiss] = useState<"idle" | "busy" | "failed">("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; clearTimeout(timer.current); };
  }, []);
  async function onCopy() {
    clearTimeout(timer.current);
    setCopy("copying");
    try {
      await copyUpgradePrompt();
      if (!live.current) return;
      setCopy("copied");
      timer.current = setTimeout(() => setCopy("idle"), 1800);
    } catch {
      if (live.current) setCopy("failed");
    }
  }
  async function onIgnore(button: HTMLButtonElement) {
    const hadFocus = document.activeElement === button;
    setDismiss("busy");
    try {
      await ignore(offer.version);
      if (hadFocus && (document.activeElement === button || document.activeElement === document.body)) {
        document.querySelector<HTMLElement>('nav a[aria-current="page"][href="/settings"]')?.focus({ preventScroll: true });
      }
    } catch {
      if (live.current) setDismiss("failed");
    }
  }
  const labels = { idle: "复制升级指令", copying: "正在复制…", copied: "✓ 已复制", failed: "重试复制" };
  return (
    <section className={styles.notice} aria-labelledby="software-update-heading">
      <div>
        <h2 id="software-update-heading">软件更新 <span>v{offer.version}</span></h2>
        <div className={styles.meta}>
          <span>当前使用 v{current}</span>
          <a href={offer.release_url} target="_blank" rel="noopener noreferrer">查看更新说明 <span aria-hidden="true">↗</span></a>
        </div>
      </div>
      <div className={styles.actions}>
        <button type="button" className={styles.ignore} onClick={(event) => onIgnore(event.currentTarget)} disabled={dismiss === "busy"}>
          {dismiss === "failed" ? "重试忽略" : "忽略此版本"}
        </button>
        <button type="button" className={`workspace-button workspace-button-primary ${styles.copy}`}
          aria-live="polite" data-copy-state={copy} disabled={copy === "copying"} onClick={onCopy}>{labels[copy]}</button>
      </div>
    </section>
  );
}

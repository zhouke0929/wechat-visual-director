import { useEffect, useRef, useState } from "react";
import { CheckIcon } from "@/components/icons";

const modes = {
  article: {
    name: "已有文章", title: "给文章排版",
    prompt: "请用 wechat-visual-director 给这篇公众号文章排版。保留原文的顺序、事实、数字和观点，原图放在对应段落。排好后，把工作台的编辑链接发给我。先不生图，也不创建微信草稿。",
    hint: "复制后，和原文或文档一起发到 Agent 对话。",
  },
  topic: {
    name: "有一个选题", title: "从选题起草",
    prompt: "请用 wechat-visual-director，围绕【填写选题】写一篇公众号初稿并排版。缺少关键资料时先问我。完成后，把工作台的编辑链接发给我。先不生图，也不创建微信草稿。",
    hint: "粘贴到 Agent 对话，填上选题和参考资料。",
  },
  theme: {
    name: "创作新主题", title: "创作新主题",
    prompt: "请用 wechat-visual-director，根据我提供的组件参考图或风格描述，设计一整套新主题，不只替换配色。保留可编辑的正文，让我在主题样本册和示例文章里查看效果。先不创建微信草稿。",
    hint: "复制后，附上喜欢的组件截图或风格描述，发给 Agent。",
  },
};

export type StartMode = keyof typeof modes;

export function AgentStart({ mode, onMode }: { mode: StartMode; onMode: (mode: StartMode) => void }) {
  const [state, setState] = useState<"idle" | "copying" | "copied" | "failed">("idle");
  const field = useRef<HTMLTextAreaElement>(null);
  const attempt = useRef(0);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => { attempt.current++; clearTimeout(timer.current); }, []);

  function select(key: StartMode) {
    attempt.current++;
    clearTimeout(timer.current);
    setState("idle");
    onMode(key);
    if (field.current) field.current.scrollTop = 0;
  }

  async function copy() {
    const id = ++attempt.current;
    clearTimeout(timer.current);
    setState("copying");
    try {
      await navigator.clipboard.writeText(modes[mode].prompt);
      if (id !== attempt.current) return;
      setState("copied");
      timer.current = window.setTimeout(() => setState("idle"), 1800);
    } catch {
      if (id !== attempt.current) return;
      field.current?.focus({ preventScroll: true });
      field.current?.select();
      setState("failed");
    }
  }

  return <section className="brief-paper" aria-labelledby="agent-start-title">
    <p className="folio">AGENT BRIEF</p>
    <h2 id="agent-start-title">在 Agent 对话里开始</h2>
    <div className="brief-choices" role="group" aria-label="你想从哪里开始">
      {(Object.keys(modes) as StartMode[]).map(key => <button type="button" key={key} aria-pressed={mode === key} onClick={() => select(key)}>{modes[key].name}</button>)}
    </div>
    <div className="prompt-sheet">
      <label htmlFor="agent-writing-prompt">{modes[mode].title}</label>
      <textarea ref={field} id="agent-writing-prompt" readOnly value={modes[mode].prompt} />
    </div>
    <button className="primary-button brief-copy" type="button" data-copy-state={state} onClick={copy} aria-live="polite" disabled={state === "copying"}>
      {state === "copied" ? <><CheckIcon/>已复制</> : state === "copying" ? "正在复制…" : state === "failed" ? "重试复制" : <>
        <svg aria-hidden="true" width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6"><rect x="6.5" y="6.5" width="11.5" height="11.5" rx="1.3"/><path d="M13 5V3a1 1 0 0 0-1-1H3a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h2"/></svg>
        复制给 Agent 的指令
      </>}
    </button>
    <p className="brief-note" role="status">{state === "failed" ? "已选中指令，请手动复制到 Agent 对话。" : modes[mode].hint}</p>
  </section>;
}

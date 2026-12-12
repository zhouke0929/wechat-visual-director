import { useCallback, useEffect, useRef, useState } from "react";
import { WorkbenchHeader } from "@/components/workbench-header";
import { StatusPill } from "@/components/status-pill";
import { ArrowIcon } from "@/components/icons";
import { listTasks } from "@/lib/api";
import Link from "@/lib/router";
import type { Task, TaskPage } from "@/lib/types";
import { useWorkbenchReturn } from "@/lib/use-workbench-return";
import { GettingStarted } from "@/components/getting-started";
import { AgentStart, type StartMode } from "@/components/agent-start";
import "./home.css";

function editable(task: Task) {
  return task.status === "plan_selected" && !!task.selected_plan_id && !task.active_publication_revision_id;
}

function timeLabel(iso: string) {
  const date = new Date(iso);
  const prefix = date.toDateString() === new Date().toDateString() ? "今天" :
    date.toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" });
  return prefix + " " + date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
}

function Recent({ page }: { page: TaskPage }) {
  const lead = page.items.find(editable) ?? page.items[0];
  const rest = page.items.filter(item => item.id !== lead.id);
  return <section className="recent-story" aria-label="继续上次的工作">
    <p className="folio">RECENT WORK</p>
    <h1>{lead.title}</h1>
    <div className="story-meta">
      {!editable(lead) && <StatusPill status={lead.status}/>}
      <time dateTime={lead.updated_at}>最近更新　{timeLabel(lead.updated_at)}</time>
    </div>
    <Link className="primary-button open-story" href={"/tasks/" + lead.id}>
      {editable(lead) ? "继续编辑" : lead.active_publication_revision_id ? "查看定稿" : "打开稿件"} <ArrowIcon/>
    </Link>
    {rest.length > 0 && <div className="recent-index">
      <div className="index-head"><h2>最近任务</h2><Link href="/tasks">查看全部 <ArrowIcon width="17"/></Link></div>
      {rest.map(task => <Link key={task.id} className="index-item" href={"/tasks/" + task.id}>
        <span>{task.title}</span>
        {editable(task) ? <time dateTime={task.updated_at}>{timeLabel(task.updated_at)}</time> : <StatusPill status={task.status}/>}
        <ArrowIcon width={17} />
      </Link>)}
    </div>}
  </section>;
}

function FirstStory({ mode }: { mode: StartMode }) {
  const topic = mode === "topic";
  return <section className="first-story" aria-label="从文章到成稿">
    <p className="folio">EDITORIAL WORKBENCH</p>
    <h1>让 Agent {topic ? "起草" : "排版"}，<br/><span>你来定稿</span><i>。</i></h1>
    <p className="intro">{topic ? "把选题和资料发给 Agent，先拿到一篇初稿。" : "把写好的文章发给 Agent，不用手动排格式。"}<br/>回到这里换主题、校对，再预览手机上的效果。</p>
    <GettingStarted topic={topic} />
  </section>;
}

export default function EditorialDeskPage() {
  const [mode, setMode] = useState<StartMode>("article");
  const [recent, setRecent] = useState<TaskPage>();
  const [failed, setFailed] = useState(false);
  const sequence = useRef(0);
  const check = useCallback(async () => {
    const id = ++sequence.current;
    try {
      const next = await listTasks(1, 4);
      if (id !== sequence.current) return;
      setRecent(next);
      setFailed(false);
    } catch {
      if (id === sequence.current) setFailed(true);
    }
  }, []);
  useEffect(() => {
    window.scrollTo(0, 0);
    void check();
    return () => { sequence.current++; };
  }, [check]);
  useWorkbenchReturn(check);
  const returning = !!recent?.items.length;
  return <main className="desk-page home-page">
    <WorkbenchHeader/>
    <div className="desk-spread">
      <div className="desk-stories">
        {failed && <div role="alert" className="home-failure">最近任务暂时没能更新 <button type="button" onClick={check}>重试</button></div>}
        {recent && returning ? <Recent page={recent}/> : recent || failed ? <FirstStory mode={mode} /> :
          <p className="intro" role="status">正在读取最近任务…</p>}
      </div>
      <AgentStart mode={mode} onMode={setMode} />
    </div>
  </main>;
}

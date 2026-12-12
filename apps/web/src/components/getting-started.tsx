const illustrations = [
  <g transform="rotate(-8 59 39)">
    <path fill="#deae4a" d="M38 13h48v58H38z" stroke="none"/>
    <path fill="#fffefa" d="M32 7h36l12 12v46H32z"/>
    <path fill="#d4e5dd" d="M68 7v13h12z"/>
    <path d="M41 21h16m-16 9h28m-28 7h28m-28 7h19m-19 7h11"/>
    <g transform="rotate(42 77 43)"><path d="M73 19h9v43l-4.5 10L73 62z" fill="#db7046"/><path d="M73 26h9m-9 36h9l-4.5 9z" fill="#fffefa"/></g>
    <path d="M23 32h-6m9-7-6-3m6 17-6 3" stroke="#0f766e"/>
  </g>,
  <g>
    <path fill="#15776d" stroke="none" d="M26 19h77v47H26z"/>
    <path fill="#fffefa" d="M20 13h77v47H20z"/>
    <path d="M20 23h77M26 18h1m4 0h1m4 0h1m-6 14h23m-23 6h16m-16 8h23m-23 6h19"/>
    <path fill="#efc762" d="M63 31h25v21H63z"/>
    <path fill="#dfeeea" d="M63 47l7-8 5 5 6-7 7 7v8H63z"/>
    <path fill="#fffefa" d="M90 48l18 11-10 1-4 9z"/>
    <path stroke="#ba5130" d="M13 27H7m7-6-5-3m5 15-5 3" />
  </g>,
  <g transform="rotate(7 57 40)">
    <rect x="36" y="6" width="38" height="65" rx="6" fill="#fffefa"/>
    <path d="M49 11h12M49 66h12M42 20h26m-26 5h16m-16 24h25m-25 6h19"/>
    <path d="M42 30h25v13H42z" fill="#b3d9c8"/>
    <circle cx="76" cy="52" r="14" fill="#0f766e"/>
    <path d="m69 52 5 5 9-11" stroke="#fffefa" strokeWidth="2.7"/>
    <path d="m83 29 7-6m-9 0 3-8m4 20 8-3" stroke="#c15b30"/>
  </g>,
];

export function GettingStarted({ topic }: { topic: boolean }) {
  const steps = [topic ? "发送选题" : "发送原文", "校对排版", "预览与交付"];
  return <ol className="mini-press" aria-label="从发稿到交付">
    {steps.map((title, i) => <li key={i}>
      <svg aria-hidden="true" viewBox="0 0 116 80" fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinejoin="round" strokeLinecap="round">{illustrations[i]}</svg>
      <span><b>0{i+1}</b>{title}</span>
    </li>)}
  </ol>;
}

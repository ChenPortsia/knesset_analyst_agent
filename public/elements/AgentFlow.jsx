// The agent's flow, live: each graph step and sub-agent task with its status, a link to its
// system prompt, and expandable details — what it was asked, what it found, the checker's
// issues, the drafts (props from ui/render.py Flow, updated as the question runs).
// Inline styles: Chainlit's CSS only has the Tailwind classes it uses itself.
const COLORS = {
  waiting: { background: "#6b728033", color: "#9ca3af" },
  running: { background: "#f59e0b", color: "white" },
  done: { background: "#059669", color: "white" },
  failed: { background: "#dc2626", color: "white" },
  skipped: { background: "#6b728033", color: "#9ca3af", textDecoration: "line-through" },
};
const LABELS = { running: "⏳ running" };

export default function AgentFlow() {
  const nodes = props.nodes || [];
  return (
    <div className="flex flex-col gap-1 p-2 text-sm">
      <div className="font-semibold mb-1">{props.title || "Agent flow"}</div>
      {nodes.map((n, i) => (
        <div key={n.id} className="flex flex-col" style={{ marginInlineStart: n.indent ? 20 : 0 }}>
          {i > 0 && !n.indent && <div className="text-muted-foreground pl-3 leading-none">↓</div>}
          <div className="flex items-center gap-2" style={{ flexWrap: "wrap" }}>
            <span style={{ borderRadius: 999, padding: "1px 8px", fontSize: 11, fontWeight: 600,
                           ...(COLORS[n.status] || COLORS.waiting) }}>
              {LABELS[n.status] || n.status}
            </span>
            <span className="font-medium">{n.label}</span>
            {n.prompt && (
              <a href={`/pages/prompts#${n.prompt}`} target="_blank" rel="noreferrer"
                 style={{ fontSize: 11, opacity: 0.7 }}>system prompt ↗</a>
            )}
          </div>
          {n.detail && <div className="text-xs text-muted-foreground pl-1" dir="auto">{n.detail}</div>}
          {(n.details || []).map((d, k) => (
            <details key={k} style={{ marginInlineStart: 8, fontSize: 12 }}>
              <summary style={{ cursor: "pointer", opacity: 0.85 }}>{d.title}</summary>
              <div dir="auto" style={{ whiteSpace: "pre-wrap", padding: "4px 8px", margin: "2px 0",
                                        borderInlineStart: "2px solid #6b728066" }}>
                {d.text}
              </div>
            </details>
          ))}
        </div>
      ))}
      {props.footer && <div className="text-xs text-muted-foreground mt-2">{props.footer}</div>}
    </div>
  );
}

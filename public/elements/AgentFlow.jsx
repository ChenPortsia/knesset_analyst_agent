// The agent's flow, live: each graph step and sub-agent task with its status (props.nodes).
// Updated from the server as the question runs (ui/app.py, flow()).
// inline colors: Chainlit's CSS only has the Tailwind classes it uses itself
const COLORS = {
  waiting: { background: "#6b728033", color: "#9ca3af" },
  running: { background: "#f59e0b", color: "white" },
  done: { background: "#059669", color: "white" },
  failed: { background: "#dc2626", color: "white" },
  skipped: { background: "#6b728033", color: "#9ca3af", textDecoration: "line-through" },
};

export default function AgentFlow() {
  const nodes = props.nodes || [];
  return (
    <div className="flex flex-col gap-1 p-2 text-sm">
      <div className="font-semibold mb-1">{props.title || "Agent flow"}</div>
      {nodes.map((n, i) => (
        <div key={n.id} className="flex flex-col" style={{ marginInlineStart: n.indent ? 20 : 0 }}>
          {i > 0 && !n.indent && <div className="text-muted-foreground pl-3 leading-none">↓</div>}
          <div className="flex items-center gap-2">
            <span style={{ borderRadius: 999, padding: "1px 8px", fontSize: 11, fontWeight: 600,
                           ...(COLORS[n.status] || COLORS.waiting) }}>
              {n.status}
            </span>
            <span className="font-medium">{n.label}</span>
          </div>
          {n.detail && <div className="text-xs text-muted-foreground pl-1" dir="auto">{n.detail}</div>}
        </div>
      ))}
      {props.footer && <div className="text-xs text-muted-foreground mt-2">{props.footer}</div>}
    </div>
  );
}

// The agents and their tools (props from ui/labs.py agent_map(), built from the code).
// Inline styles: Chainlit's CSS has only the Tailwind classes it uses itself.
const COLORS = { orchestrator: "#7c3aed", analyst: "#0891b2", researcher: "#059669",
                 summarizer: "#d97706", writer: "#2563eb", verifier: "#dc2626" };

function Box({ b }) {
  const color = COLORS[b.id] || "#6b7280";
  return (
    <div style={{ border: `2px solid ${color}`, borderRadius: 12, padding: 10,
                  background: `${color}14`, display: "flex", flexDirection: "column", gap: 6 }}>
      <div style={{ display: "flex", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
        <span style={{ fontWeight: 700, color }}>{b.name}</span>
        <span dir="ltr" style={{ fontSize: 11, opacity: 0.75 }}>
          {b.model}{b.effort ? ` · ${b.effort}` : ""}{b.mode && b.mode !== "local" ? ` · ${b.mode}` : ""}
        </span>
      </div>
      <div style={{ fontSize: 12, lineHeight: 1.5 }}>{b.role}</div>
      {b.tools.length > 0 && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
          {b.tools.map((t) => (
            <span key={t.name} title={t.about} dir="ltr"
                  style={{ fontSize: 11, padding: "1px 6px", borderRadius: 6, cursor: "help",
                           background: `${color}26`, border: `1px solid ${color}55` }}>
              {t.name}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

function Arrow({ text }) {
  return (
    <div style={{ textAlign: "center", fontSize: 12, opacity: 0.8 }}>
      ↓ {text}
    </div>
  );
}

export default function AgentMap() {
  const m = props;
  return (
    <div dir="rtl" style={{ display: "flex", flexDirection: "column", gap: 6, padding: 4 }}>
      <Box b={m.orchestrator} />
      <Arrow text="משימות — במקביל כשאפשר" />
      <div style={{ display: "grid", gap: 8,
                    gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))" }}>
        {m.specialists.map((b) => <Box key={b.id} b={b} />)}
      </div>
      <Arrow text="ממצאים, כל אחד עם המקור שלו" />
      <Box b={m.writer} />
      <Arrow text="טיוטה" />
      <Box b={m.verifier} />
      <Arrow text="תשובה עם מקורות — או תיקון של מה שלא נמצא במקור" />
      <div style={{ fontSize: 11, opacity: 0.7 }}>מעבר עם העכבר על כלי מציג מה הוא עושה.</div>
    </div>
  );
}

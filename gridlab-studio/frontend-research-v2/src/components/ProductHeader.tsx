export type ConnectionState = "connecting" | "online" | "offline";

/**
 * Compact, persistent product header. It identifies the Research-only authority
 * context, the backend connection state, and a compact durable-jobs affordance,
 * and links out to Classic Studio Operations. It grants no online-trading,
 * Paper, Testnet, or runtime authority.
 *
 * The durable-jobs affordance is a reserved, honest indicator: until a job
 * contract exists (a later ticket), it shows a clearly empty state and never
 * fabricates progress or becomes a second job store.
 */
export function ProductHeader({ connection }: { connection: ConnectionState }) {
  const status = CONNECTION_META[connection];
  return (
    <header className="app-header" aria-label="Research Studio">
      <div className="app-header__brand">
        <span className="app-header__mark" aria-hidden="true">◆</span>
        <div>
          <p className="app-header__title">GridLab Research Studio</p>
          <p className="app-header__context">Research authority · read-only evidence workspace</p>
        </div>
      </div>
      <div className="app-header__meta">
        <span className="header-jobs" aria-label="Background jobs">
          <span className="header-jobs__glyph" aria-hidden="true">◷</span>
          No active jobs
        </span>
        <span className={`conn conn--${connection}`} role="status" aria-live="polite">
          <span className="conn__dot" aria-hidden="true" />
          <span className="conn__label">{status.label}</span>
          <span className="visually-hidden">{status.description}</span>
        </span>
        <a className="app-header__operations" href="/studio/#/operations">
          Classic Studio Operations
        </a>
      </div>
    </header>
  );
}

const CONNECTION_META: Record<ConnectionState, { label: string; description: string }> = {
  connecting: { label: "Connecting…", description: "Contacting the Shared Studio backend." },
  online: { label: "Backend connected", description: "The Shared Studio backend is reachable." },
  offline: {
    label: "Backend unavailable",
    description: "The Shared Studio backend is not reachable. Shown data may be stale.",
  },
};

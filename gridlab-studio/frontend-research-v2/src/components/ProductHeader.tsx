export type ConnectionState = "connecting" | "online" | "offline";

/**
 * Compact product header. It identifies the Research-only authority context and
 * the local/backend connection state, and links out to Classic Studio
 * Operations. It deliberately grants no online-trading authority.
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
        <span
          className={`conn conn--${connection}`}
          role="status"
          aria-live="polite"
        >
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

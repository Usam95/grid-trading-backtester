import { useEffect, useRef, type FormEvent, type ReactNode } from "react";

import { lifecycleLabel } from "../research/destinations";
import { LIFECYCLE_STATES, type LifecycleState, type ResearchProject } from "../research/port";

/**
 * A subordinate, accessible "Manage project" dialog. Project administration —
 * renaming and lifecycle transitions — lives here rather than in a large,
 * always-visible form, so the workflow stays primary. It preserves every
 * Ticket 52 semantic: mutations send `expected_revision`, invalid transitions
 * fail closed with the backend reason, and stale updates resync without
 * overwriting.
 *
 * It implements a focus-trapped modal (initial focus, Escape to close, backdrop
 * dismissal, and Tab containment) without depending on native `<dialog>`
 * modal behaviour, so it is predictable across browsers and the test runtime.
 */
export function ManageProjectDialog({
  project,
  busy,
  error,
  renameValue,
  onRenameChange,
  onRename,
  pendingState,
  onPendingStateChange,
  onLifecycle,
  onClose,
}: {
  project: ResearchProject;
  busy: boolean;
  error?: string;
  renameValue: string;
  onRenameChange: (value: string) => void;
  onRename: () => void;
  pendingState: LifecycleState | "";
  onPendingStateChange: (value: LifecycleState) => void;
  onLifecycle: () => void;
  onClose: () => void;
}) {
  const panelRef = useRef<HTMLDivElement>(null);
  const firstFieldRef = useRef<HTMLInputElement>(null);
  const openerRef = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    openerRef.current = document.activeElement as HTMLElement | null;
    firstFieldRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCloseRef.current();
        return;
      }
      if (event.key !== "Tab") return;
      const focusable = getFocusable(panelRef.current);
      if (focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (event.shiftKey && active === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("keydown", onKeyDown, true);
      openerRef.current?.focus?.();
    };
  }, []);

  return (
    <div className="modal">
      <button type="button" className="modal__backdrop" aria-label="Close" tabIndex={-1} onClick={onClose} />
      <div
        className="modal__panel card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="manage-heading"
        ref={panelRef}
      >
        <div className="modal__head">
          <h2 id="manage-heading">Manage project</h2>
          <button type="button" className="modal__close" aria-label="Close manage project" onClick={onClose}>
            ×
          </button>
        </div>
        <p className="modal__ids tnum">
          <span className="badge-id" title="Backend project identity">{project.id}</span>
          <span className="muted">revision {project.revision}</span>
        </p>

        {error && <p className="inline-error" role="alert">{error}</p>}

        <ManageForm
          label="Rename project"
          onSubmit={(event) => {
            event.preventDefault();
            if (renameValue.trim() && renameValue.trim() !== project.name) onRename();
          }}
          action={
            <button
              type="submit"
              className="button button--primary"
              disabled={busy || !renameValue.trim() || renameValue.trim() === project.name}
            >
              {busy ? "Saving…" : "Rename"}
            </button>
          }
        >
          <input
            id="rename"
            ref={firstFieldRef}
            value={renameValue}
            maxLength={200}
            autoComplete="off"
            onChange={(event) => onRenameChange(event.currentTarget.value)}
          />
        </ManageForm>

        <ManageForm
          label="Lifecycle state"
          onSubmit={(event) => {
            event.preventDefault();
            if (pendingState && pendingState !== project.lifecycle_state) onLifecycle();
          }}
          action={
            <button
              type="submit"
              className="button button--primary"
              disabled={busy || !pendingState || pendingState === project.lifecycle_state}
            >
              {busy ? "Saving…" : "Update state"}
            </button>
          }
        >
          <select
            id="lifecycle"
            value={pendingState || project.lifecycle_state}
            onChange={(event) => onPendingStateChange(event.currentTarget.value as LifecycleState)}
          >
            {LIFECYCLE_STATES.filter((state) =>
              state === project.lifecycle_state || (state !== "candidate_selected" && state !== "handed_off"),
            ).map((state) => (
              <option key={state} value={state}>{lifecycleLabel(state)}</option>
            ))}
          </select>
        </ManageForm>

        <p className="muted modal__note">
          The backend validates every transition. Invalid moves are refused with an actionable reason
          and leave the project unchanged.
        </p>
      </div>
    </div>
  );
}

function ManageForm({
  label,
  onSubmit,
  action,
  children,
}: {
  label: string;
  onSubmit: (event: FormEvent) => void;
  action: ReactNode;
  children: ReactNode;
}) {
  const controlId = label === "Rename project" ? "rename" : "lifecycle";
  return (
    <form className="control-row" onSubmit={onSubmit}>
      <div className="field">
        <label htmlFor={controlId}>{label}</label>
        {children}
      </div>
      {action}
    </form>
  );
}

function getFocusable(root: HTMLElement | null): HTMLElement[] {
  if (!root) return [];
  return Array.from(
    root.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])',
    ),
  );
}

const LAST_PROJECT_KEY = "gridlab.research-v2.lastProject";

/**
 * Browser storage is a non-authoritative convenience only. It may hold the id
 * of the last opened project so a bare `/research-v2/` entry can offer a resume
 * shortcut, but the backend record and the URL remain the sole authority. A
 * remembered id is never trusted to exist and never silently substituted for a
 * requested project.
 */
export function rememberLastProject(id: string): void {
  try {
    window.localStorage.setItem(LAST_PROJECT_KEY, id);
  } catch {
    /* ignore quota / privacy-mode errors: storage is optional */
  }
}

export function readLastProject(): string | undefined {
  try {
    return window.localStorage.getItem(LAST_PROJECT_KEY) ?? undefined;
  } catch {
    return undefined;
  }
}

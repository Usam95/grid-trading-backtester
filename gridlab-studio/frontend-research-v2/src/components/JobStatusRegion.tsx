/**
 * A reserved, non-intrusive region for durable job progress and backend failure
 * explanations. Later tickets fill it with real job records; today it is either
 * empty or renders a single backend error message so the shell never needs to be
 * redesigned to make room for them.
 */
export function JobStatusRegion({ error }: { error?: string }) {
  return (
    <aside className="job-region" aria-label="Background activity" aria-live="polite">
      {error ? (
        <p className="job-region__error" role="alert">
          <span className="job-region__icon" aria-hidden="true">!</span>
          {error}
        </p>
      ) : (
        <p className="job-region__idle">No background research jobs are running.</p>
      )}
    </aside>
  );
}

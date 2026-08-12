import { CONFIGURATION_SUMMARY_LABELS } from "./configuration";
import { IdentityValue } from "../components/IdentityValue";
import type { GridLabRunConfigurationEvidence } from "../research/port";

export function EffectiveConfigurationReview({
  effectiveConfig,
}: {
  effectiveConfig: GridLabRunConfigurationEvidence | undefined;
}) {
  if (!effectiveConfig) return null;
  return (
    <section className="production-data" aria-labelledby="effective-config-heading">
      <h2 id="effective-config-heading">Effective run basis</h2>
      <p className="section-copy">
        Submitted overrides merged with backend defaults, using the same canonical merge path the engine executes
        with. This identity binds the review, the submitted job, and the final result together.
      </p>
      <div className="summary-grid">
        <article>
          <span>Configuration identity</span>
          <IdentityValue value={effectiveConfig.effective_identity} />
        </article>
        <article>
          <span>Submitted-only identity</span>
          <IdentityValue value={effectiveConfig.submitted_identity} />
        </article>
      </div>
      {effectiveConfig.summary && Object.entries(effectiveConfig.summary).length > 0 && (
        <div className="summary-grid">
          {Object.entries(effectiveConfig.summary).map(([key, value]) => (
            <article key={key}>
              <span>{CONFIGURATION_SUMMARY_LABELS[key] ?? key}</span>
              <strong>{value}</strong>
            </article>
          ))}
        </div>
      )}
      {(effectiveConfig.active_fields?.length || effectiveConfig.ignored_fields?.length) ? (
        <div className="summary-grid">
          {effectiveConfig.active_fields && effectiveConfig.active_fields.length > 0 && (
            <article>
              <span>Active for this policy</span>
              <ul>
                {effectiveConfig.active_fields.map((field) => <li key={field}>{field}</li>)}
              </ul>
            </article>
          )}
          {effectiveConfig.ignored_fields && effectiveConfig.ignored_fields.length > 0 && (
            <article>
              <span>Ignored for this policy</span>
              <ul>
                {effectiveConfig.ignored_fields.map((field) => <li key={field}>{field}</li>)}
              </ul>
            </article>
          )}
        </div>
      ) : null}
      <details className="disclosure-section">
        <summary>Technical details<small className="field-help">Raw submitted and effective configuration JSON</small></summary>
        <div className="chart-table-wrap">
          <p><strong>Submitted overrides</strong></p>
          <pre>{JSON.stringify(effectiveConfig.submitted, null, 2)}</pre>
          <p><strong>Effective configuration (submitted + inherited defaults)</strong></p>
          <pre>{JSON.stringify(effectiveConfig.effective, null, 2)}</pre>
        </div>
      </details>
    </section>
  );
}

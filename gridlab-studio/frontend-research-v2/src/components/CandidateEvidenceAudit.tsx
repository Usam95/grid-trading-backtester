import { useEffect } from "react";
import type { ReactNode } from "react";

import type {
  ResearchCandidateEvidence,
  ResearchEvidenceAuditRecord,
} from "../research/port";

export function AuditRecordLink({
  records,
  recordKey,
  hrefForKey,
  children,
}: {
  records?: ResearchEvidenceAuditRecord[];
  recordKey?: string;
  hrefForKey: (key: string) => string;
  children: ReactNode;
}) {
  if (!recordKey || !records?.some((record) => record.key === recordKey)) return null;
  return <a href={hrefForKey(recordKey)}>{children}</a>;
}

export function EvidenceAuditRecords({
  evidence,
  selectedKey,
}: {
  evidence?: ResearchCandidateEvidence;
  selectedKey?: string;
}) {
  const records = evidence?.robustness.audit_records ?? [];
  const selectedRecordAvailable = Boolean(
    selectedKey && records.some((record) => record.key === selectedKey),
  );

  useEffect(() => {
    if (!selectedKey || !selectedRecordAvailable) return;
    const target = document.getElementById(`evidence-artifact-record-${selectedKey}`);
    target?.scrollIntoView?.({ block: "start" });
    target?.focus({ preventScroll: true });
  }, [selectedKey, selectedRecordAvailable]);

  if (records.length === 0) return null;
  return (
    <section className="result-section" aria-labelledby="upstream-artifact-records-heading">
      <h4 id="upstream-artifact-records-heading">Exact upstream artifact records</h4>
      {records.map((record) => (
        <article key={record.key} id={`evidence-artifact-record-${record.key}`} className="result-section" tabIndex={-1}>
          <h5>{record.label}</h5>
          <dl className="identity-grid">
            <div><dt>Artifact identity</dt><dd className="tnum">{record.artifact_identity ?? "Unavailable"}</dd></div>
            <div><dt>Artifact path</dt><dd className="tnum">{record.artifact_path ?? "Unavailable"}</dd></div>
            <div><dt>Evidence kind</dt><dd>{record.evidence_kind ?? "Unavailable"}</dd></div>
            <div><dt>Freshness</dt><dd>{record.freshness ?? "Unavailable"}</dd></div>
            <div><dt>Computation status</dt><dd>{record.computation_status ?? "Unavailable"}</dd></div>
          </dl>
          <details open={record.key === selectedKey}>
            <summary>Upstream identities, provenance, coverage, and gate results</summary>
            <pre>{JSON.stringify({
              upstream_identities: record.upstream_identities,
              provenance: record.provenance,
              dimensions: record.dimensions,
              summary: record.summary,
              gates: record.gates,
              failure_reasons: record.failure_reasons,
            }, null, 2)}</pre>
          </details>
        </article>
      ))}
    </section>
  );
}

import { useState } from "react";

/** Compact, copyable presentation for long backend identities/fingerprints
 * (dataset identity, range identity, configuration fingerprints, etc.).
 * Shared between App.tsx and gridlab/GridLabPanel.tsx so both surfaces
 * present technical identities identically and remain wrapped for narrow
 * viewports (see `.identity-value`/`.identity-hash` in styles.css). */
export function IdentityValue({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard unavailable (e.g. insecure context) — the value remains fully visible and selectable.
    }
  }

  return (
    <span className="identity-value">
      <code className="identity-hash" title={value}>{value}</code>
      <button type="button" className="copy-identity" onClick={() => void copy()} aria-label={`Copy full identity ${value}`}>
        {copied ? "Copied" : "Copy"}
      </button>
    </span>
  );
}

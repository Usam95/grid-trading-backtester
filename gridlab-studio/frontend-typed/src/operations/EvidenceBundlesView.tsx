import { useEffect, useState } from "react";
import type { EvidenceBundle, EvidenceRecipe, OperationsPort } from "./port";

export function EvidenceBundlesView({ operations }: { operations: OperationsPort }) {
  const [bundles, setBundles] = useState<EvidenceBundle[]>();
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState<string>();
  const [recipes, setRecipes] = useState<EvidenceRecipe[]>([]);
  const [building, setBuilding] = useState(false);

  useEffect(() => {
    let active = true;
    operations.listEvidenceRecipes?.().then((items) => {
      if (active) setRecipes(items);
    }).catch((reason: unknown) => {
      if (active) setError(reason instanceof Error ? reason.message : "Evidence recipes unavailable");
    });
    return () => { active = false; };
  }, [operations]);

  useEffect(() => {
    let active = true;
    if (!operations.listEvidenceBundles) {
      setError("Evidence bundle service unavailable");
      return;
    }
    operations.listEvidenceBundles().then((items) => {
      if (active) setBundles(items);
    }).catch((reason: unknown) => {
      if (active) setError(reason instanceof Error ? reason.message : "Evidence bundles unavailable");
    });
    return () => { active = false; };
  }, [operations]);

  async function download(bundle: EvidenceBundle) {
    if (!operations.downloadEvidenceBundle) return;
    setBusy(bundle.id);
    setError(undefined);
    try {
      const blob = await operations.downloadEvidenceBundle(bundle);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `evidence-${bundle.sha256}.zip`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Evidence download failed");
    } finally {
      setBusy(undefined);
    }
  }

  async function build(recipe: EvidenceRecipe) {
    if (!operations.buildEvidenceBundle) return;
    setBuilding(true);
    setError(undefined);
    try {
      const bundle = await operations.buildEvidenceBundle(recipe);
      setBundles((items) => [...(items ?? []).filter((item) => item.id !== bundle.id), bundle]);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Evidence bundle build failed");
    } finally {
      setBuilding(false);
    }
  }

  return <section className="production-data" aria-labelledby="evidence-bundles-heading">
    <h2 id="evidence-bundles-heading">Verified evidence bundles</h2>
    <p>Download checksum-verified archives for local causal analysis. Source evidence remains unchanged.</p>
    {recipes.map((recipe) => <article key={recipe.id} style={{ overflowWrap: "anywhere" }}>
      <strong>Recipe {recipe.id}</strong>
      <p><code>{recipe.sha256}</code></p>
      <button type="button" disabled={building || !operations.buildEvidenceBundle}
        onClick={() => void build(recipe)}>Build evidence bundle</button>
    </article>)}
    {error && <p role="alert" className="error">{error}</p>}
    {!bundles && !error && <p role="status">Loading evidence bundles…</p>}
    {bundles?.length === 0 && <p>No evidence bundles available.</p>}
    {bundles?.map((bundle) => <article key={bundle.id} style={{ overflowWrap: "anywhere" }}>
      <strong>{bundle.bundle_id}</strong>
      <p><code>{bundle.sha256}</code></p>
      <button type="button" disabled={Boolean(busy) || !operations.downloadEvidenceBundle}
        onClick={() => void download(bundle)}>{busy === bundle.id ? "Verifying…" : "Download ZIP"}</button>
    </article>)}
  </section>;
}

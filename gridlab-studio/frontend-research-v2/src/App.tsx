import { useEffect, useState } from "react";

import { ProductHeader, type ConnectionState } from "./components/ProductHeader";
import { ProjectsLanding } from "./components/ProjectsLanding";
import { LegacyRunCompatibility } from "./components/LegacyRunCompatibility";
import { ProjectWorkspace } from "./components/ProjectWorkspace";
import type { ResearchProjectPort } from "./research/port";
import { parseRoute, type Route } from "./routing";

function useHashRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.hash));
  useEffect(() => {
    const onHashChange = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener("hashchange", onHashChange);
    // Normalise a bare entry so refresh/deep-link always resolves a real route.
    if (!window.location.hash) window.location.hash = "#/projects";
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);
  return route;
}

function useConnection(port: ResearchProjectPort): ConnectionState {
  const [state, setState] = useState<ConnectionState>("connecting");
  useEffect(() => {
    let cancelled = false;
    const probe = () => {
      port
        .checkConnection()
        .then((ok) => {
          if (!cancelled) setState(ok ? "online" : "offline");
        })
        .catch(() => {
          if (!cancelled) setState("offline");
        });
    };
    probe();
    const timer = window.setInterval(probe, 15_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [port]);
  return state;
}

/**
 * Research Studio V2 application shell. It owns presentation, routing, and typed
 * orchestration of the Ticket 52 project spine. It grants no financial, dataset,
 * job, evidence, or runtime authority — that all stays in the Shared Studio
 * backend.
 */
export function App({ port }: { port: ResearchProjectPort }) {
  const route = useHashRoute();
  const connection = useConnection(port);

  return (
    <div className="app-frame">
      <ProductHeader
        connection={connection}
        port={port}
        projectId={route.kind === "project" ? route.projectId : undefined}
      />
      {route.kind === "legacy_run" ? (
        <LegacyRunCompatibility key={`${route.family}:${route.jobId}`} family={route.family} jobId={route.jobId} />
      ) : route.kind === "legacy_invalid" ? (
        <main className="workspace"><section role="alert"><h1>Legacy record unavailable</h1><p>{route.error}</p></section></main>
      ) : route.kind === "project" ? (
        <ProjectWorkspace
          port={port}
          projectId={route.projectId}
          destination={route.destination}
          result={route.result}
          section={route.section}
          auditRecordKey={route.auditRecordKey}
          research={route.research}
        />
      ) : (
        <ProjectsLanding port={port} />
      )}
      <footer className="app-footer">
        <p>
          Research Studio V2 · read-only research evidence. Classic Studio Operations
          provides control previews; runtime commands require a configured and admitted gateway.
        </p>
      </footer>
    </div>
  );
}

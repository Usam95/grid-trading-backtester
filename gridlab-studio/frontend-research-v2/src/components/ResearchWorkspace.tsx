import { useEffect, useState } from "react";

import { ResearchBenchmarks } from "./ResearchBenchmarks";
import { ResearchConfiguration } from "./ResearchConfiguration";
import { ResearchExecution } from "./ResearchExecution";
import {
  isResearchBenchmarkPort,
  isResearchConfigurationPort,
  isResearchSearchPort,
  type ResearchBenchmarkPort,
  type ResearchProject,
  type ResearchProjectPort,
  type ResearchSearchPort,
} from "../research/port";
import type { ResearchContextRoute } from "../routing";

type ResearchStage = "strategy" | "benchmarks" | "search" | "review";

export function resolveResearchStage(
  requested: ResearchStage,
  strategySaved: boolean,
  benchmarkSaved: boolean,
): ResearchStage {
  if (requested !== "strategy" && !strategySaved) return "strategy";
  if ((requested === "search" || requested === "review") && !benchmarkSaved) {
    return "benchmarks";
  }
  return requested;
}

const STAGES: Array<{ id: ResearchStage; label: string; description: string }> = [
  { id: "strategy", label: "Strategy", description: "Edit the regime-aware primary configuration." },
  { id: "benchmarks", label: "Benchmarks", description: "Select backend-owned comparison evidence." },
  { id: "search", label: "Search", description: "Choose a selected run or a bounded parameter family." },
  { id: "review", label: "Review / Run", description: "Review immutable inputs and start a durable research run." },
];

export function ResearchWorkspace({
  port,
  project,
  onProjectChange,
  context,
}: {
  port: ResearchProjectPort;
  project: ResearchProject;
  onProjectChange: (project: ResearchProject) => void;
  context?: ResearchContextRoute;
}) {
  const canConfigure = isResearchConfigurationPort(port);
  const canBenchmark = isResearchBenchmarkPort(port);
  const canSearch = isResearchSearchPort(port);
  const strategySaved = Boolean(project.references?.configuration);
  const benchmarkSaved = Boolean(project.references?.benchmark);
  const [stage, setStage] = useState<ResearchStage>(() => resolveResearchStage(
    context?.stage ?? (project.references?.search ? "search" : project.references?.benchmark ? "benchmarks" : "strategy"),
    strategySaved,
    benchmarkSaved,
  ));

  useEffect(() => {
    setStage((current) => resolveResearchStage(current, strategySaved, benchmarkSaved));
  }, [strategySaved, benchmarkSaved]);

  useEffect(() => {
    if (context?.stage) {
      setStage(resolveResearchStage(context.stage, strategySaved, benchmarkSaved));
    }
  }, [context?.stage, context?.jobId, strategySaved, benchmarkSaved]);

  const selectStage = (next: ResearchStage) => {
    setStage(resolveResearchStage(next, strategySaved, benchmarkSaved));
  };

  return (
    <section className="research-workspace" aria-labelledby="research-workspace-heading">
      <div className="research-workspace__head">
        <div>
          <p className="eyebrow">Research · guided workflow</p>
          <h2 id="research-workspace-heading">Build a reproducible research run</h2>
          <p className="research-workspace__lede">
            Keep the regime-aware strategy primary. Benchmarks provide context and never change its configuration.
          </p>
        </div>
        <div className="research-workspace__identity" aria-label="Research bindings">
          <span className={`badge ${strategySaved ? "state-completed" : ""}`}>
            {strategySaved ? "Strategy bound" : "Strategy not bound"}
          </span>
          <span className={`badge ${benchmarkSaved ? "state-completed" : ""}`}>
            {benchmarkSaved ? "Benchmarks bound" : "Benchmarks not bound"}
          </span>
        </div>
      </div>

      <nav className="research-stage-nav" aria-label="Research stages">
        <ol>
          {STAGES.map((item, index) => {
            const active = stage === item.id;
            const complete = item.id === "strategy" ? strategySaved : item.id === "benchmarks" ? benchmarkSaved : item.id === "search" ? Boolean(project.references?.search) : false;
            const locked = resolveResearchStage(item.id, strategySaved, benchmarkSaved) !== item.id;
            return (
              <li key={item.id}>
                <button
                  type="button"
                  className={`research-stage${active ? " is-active" : ""}${complete ? " is-complete" : ""}`}
                  aria-current={active ? "step" : undefined}
                  aria-describedby={`research-stage-${item.id}-detail`}
                  disabled={locked}
                  onClick={() => selectStage(item.id)}
                >
                  <span className="research-stage__index" aria-hidden="true">{complete ? "✓" : index + 1}</span>
                  <span>
                    <span className="research-stage__label">{item.label}</span>
                    <span id={`research-stage-${item.id}-detail`} className="research-stage__detail">
                      {locked ? "Waiting for the previous stage" : item.description}
                    </span>
                  </span>
                </button>
              </li>
            );
          })}
        </ol>
      </nav>

      {stage === "strategy" && canConfigure ? (
        <ResearchConfiguration
          port={port}
          project={project}
          onProjectChange={onProjectChange}
        />
      ) : stage === "benchmarks" && canBenchmark ? (
        <ResearchBenchmarks
          port={port as ResearchProjectPort & ResearchBenchmarkPort}
          project={project}
          onProjectChange={onProjectChange}
          onContinue={() => selectStage("search")}
          focusJobId={context?.stage === "benchmarks" ? context.jobId : undefined}
        />
      ) : stage === "strategy" ? (
        <UnavailableStage title="Strategy unavailable" body="The backend configuration port is not available in this session." />
      ) : stage === "benchmarks" ? (
        <UnavailableStage title="Benchmarks unavailable" body="The backend benchmark port is not available in this session." />
      ) : (stage === "search" || stage === "review") && canSearch ? (
        <ResearchExecution
          port={port as ResearchProjectPort & ResearchSearchPort}
          project={project}
          onProjectChange={onProjectChange}
          focusJobId={context?.stage === "search" ? context.jobId : undefined}
        />
      ) : stage === "search" ? (
        <UnavailableStage title="Search unavailable" body="The backend search port is not available in this session." />
      ) : (
        <UnavailableStage title="Review / Run unavailable" body="The backend search port is not available in this session." />
      )}
    </section>
  );
}

function UnavailableStage({ title, body }: { title: string; body: string }) {
  return (
    <section className="card research-stage-unavailable" aria-labelledby="research-stage-unavailable-heading">
      <p className="eyebrow">Later stage</p>
      <h3 id="research-stage-unavailable-heading">{title}</h3>
      <p>{body}</p>
      <button type="button" className="button button--primary" disabled>Unavailable</button>
    </section>
  );
}

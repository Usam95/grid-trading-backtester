import { useEffect, useRef, useState } from "react";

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

type ResearchStage = "strategy" | "benchmarks" | "search";

export function resolveResearchStage(
  requested: ResearchStage,
  strategySaved: boolean,
  benchmarkSaved: boolean,
): ResearchStage {
  if (requested !== "strategy" && !strategySaved) return "strategy";
  if (requested === "search" && !benchmarkSaved) {
    return "benchmarks";
  }
  return requested;
}

const STAGES: Array<{ id: ResearchStage; label: string; description: string }> = [
  { id: "strategy", label: "Strategy", description: "Set how the grid trades and adapts." },
  { id: "benchmarks", label: "Benchmarks", description: "Choose a baseline, such as buy and hold." },
  { id: "search", label: "Search & run", description: "Review a single backtest or a parameter search." },
];

export function ResearchWorkspace({
  port,
  project,
  onProjectChange,
  context,
  recoveringRange = false,
  onEditRange,
}: {
  port: ResearchProjectPort;
  project: ResearchProject;
  onProjectChange: (project: ResearchProject) => void;
  context?: ResearchContextRoute;
  recoveringRange?: boolean;
  onEditRange?: () => void;
}) {
  const canConfigure = isResearchConfigurationPort(port);
  const canBenchmark = isResearchBenchmarkPort(port);
  const canSearch = isResearchSearchPort(port);
  const strategySaved = Boolean(project.references?.configuration);
  const benchmarkSaved = Boolean(project.references?.benchmark);
  const stageNavigation = useRef<HTMLElement>(null);
  const focusStageAfterSave = useRef(false);
  const [stage, setStage] = useState<ResearchStage>(() => resolveResearchStage(
    recoveringRange ? "search" : context?.stage ?? (benchmarkSaved ? "search" : strategySaved ? "benchmarks" : "strategy"),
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

  useEffect(() => {
    if (!focusStageAfterSave.current || stage !== "benchmarks" || !strategySaved) return;
    focusStageAfterSave.current = false;
    stageNavigation.current?.querySelector<HTMLButtonElement>('[data-stage="benchmarks"]')?.focus();
  }, [stage, strategySaved]);

  const selectStage = (next: ResearchStage) => {
    const resolved = resolveResearchStage(next, strategySaved, benchmarkSaved);
    setStage(resolved);
    stageNavigation.current?.querySelector<HTMLButtonElement>(`[data-stage="${resolved}"]`)?.focus();
  };

  return (
    <section className="research-workspace" aria-labelledby="research-workspace-heading">
      <div className="research-workspace__head">
        <div>
          <h2 id="research-workspace-heading">Set up a research run</h2>
          <p className="research-workspace__lede">
            Save your strategy, choose what to compare it with, then review and start a run.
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

      <div className="research-setup">
      <p className="research-setup__label">Step 2 · Research setup</p>
      <nav className="research-stage-nav" aria-label="Research stages" ref={stageNavigation}>
        <ol>
          {STAGES.map((item, index) => {
            const active = stage === item.id;
            const complete = item.id === "strategy" ? strategySaved : item.id === "benchmarks" ? benchmarkSaved : item.id === "search" ? Boolean(project.references?.search) : false;
            const locked = resolveResearchStage(item.id, strategySaved, benchmarkSaved) !== item.id;
            return (
              <li key={item.id}>
                <button
                  type="button"
                  data-stage={item.id}
                  className={`research-stage${active ? " is-active" : ""}${complete ? " is-complete" : ""}`}
                  aria-current={active ? "step" : undefined}
                  aria-describedby={`research-stage-${item.id}-detail`}
                  disabled={locked}
                  onClick={() => selectStage(item.id)}
                >
                  <span className="research-stage__index" aria-hidden="true">{complete ? "✓" : `2.${index + 1}`}</span>
                  <span>
                    <span className="research-stage__label">{item.label}</span>
                    <span id={`research-stage-${item.id}-detail`} className="research-stage__detail">
                      {locked ? (!strategySaved ? "Save a strategy first" : "Save benchmarks first") : complete && item.id !== "search" ? "Saved · " + item.description : item.description}
                    </span>
                  </span>
                </button>
              </li>
            );
          })}
        </ol>
      </nav>
      </div>
      {recoveringRange && (stage === "strategy" || stage === "benchmarks") && (
        <p role="status" className="bound-note">
          {stage === "strategy"
            ? "Save a strategy for this data range, then set up its benchmarks before reviewing the run again."
            : "Set up benchmarks for this data range, then review the run again."}
        </p>
      )}

      {stage === "strategy" && canConfigure ? (
        <ResearchConfiguration
          port={port}
          project={project}
          onProjectChange={onProjectChange}
          onContinue={canBenchmark ? () => selectStage("benchmarks") : undefined}
          onSaved={canBenchmark ? () => {
            focusStageAfterSave.current = true;
            setStage("benchmarks");
          } : undefined}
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
      ) : canSearch ? (
        <ResearchExecution
          port={port as ResearchProjectPort & ResearchSearchPort}
          project={project}
          onProjectChange={onProjectChange}
          onEditRange={onEditRange}
          focusJobId={context?.stage === "search" ? context.jobId : undefined}
        />
      ) : (
        <UnavailableStage title="Search unavailable" body="The backend search port is not available in this session." />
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

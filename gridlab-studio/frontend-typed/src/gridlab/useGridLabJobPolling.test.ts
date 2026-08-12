import { act, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { createElement, useState } from "react";
import { useGridLabJobPolling } from "./useGridLabJobPolling";

type Job = { id: string; status: string; value?: number };
const terminal = (job: Job) => ["COMPLETED", "FAILED", "CANCELLED"].includes(job.status);

function Harness({ initial, fetchJob }: { initial: Array<{ key: string; job: Job }>; fetchJob: (id: string) => Promise<Job> }) {
  const [jobs, setJobs] = useState(initial);
  const [updates, setUpdates] = useState<Job[]>([]);
  const polling = useGridLabJobPolling({
    jobs,
    fetchJob,
    isTerminal: terminal,
    onUpdate: (key, next) => {
      setUpdates((current) => [...current, next]);
      setJobs((current) => current.map((entry) => entry.key === key ? { ...entry, job: next } : entry));
    },
    onError: () => undefined,
  });
  return createElement("div", null,
    createElement("output", { "data-testid": "lost" }, String(polling.connectionLost)),
    createElement("output", { "data-testid": "updates" }, updates.length),
    createElement("button", { onClick: polling.retry }, "retry"),
    createElement("button", { onClick: () => setJobs([{ key: "job", job: { id: "new", status: "RUNNING" } }]) }, "change"),
  );
}

describe("useGridLabJobPolling", () => {
  it("retries two transient failures then succeeds with exponential backoff", async () => {
    vi.useFakeTimers();
    const fetchJob = vi.fn()
      .mockRejectedValueOnce(new Error("one"))
      .mockRejectedValueOnce(new Error("two"))
      .mockResolvedValue({ id: "job", status: "COMPLETED" });
    render(createElement(Harness, { initial: [{ key: "job", job: { id: "job", status: "RUNNING" } }], fetchJob }));
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
    expect(fetchJob).toHaveBeenCalledTimes(3);
    expect(screen.getByTestId("lost").textContent).toBe("false");
    vi.useRealTimers();
  });

  it("exposes connection lost after bounded retry exhaustion and manually resumes", async () => {
    vi.useFakeTimers();
    const fetchJob = vi.fn()
      .mockRejectedValueOnce(new Error("one"))
      .mockRejectedValueOnce(new Error("two"))
      .mockRejectedValueOnce(new Error("three"))
      .mockResolvedValue({ id: "job", status: "COMPLETED" });
    render(createElement(Harness, { initial: [{ key: "job", job: { id: "job", status: "RUNNING" } }], fetchJob }));
    await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
    expect(screen.getByTestId("lost").textContent).toBe("true");
    await act(async () => { screen.getByRole("button", { name: "retry" }).click(); });
    expect(fetchJob).toHaveBeenCalledTimes(4);
    expect(screen.getByTestId("lost").textContent).toBe("false");
    vi.useRealTimers();
  });

  it("stops at terminal status, ignores stale identity responses, and cleans up on unmount", async () => {
    vi.useFakeTimers();
    let resolveOld!: (job: Job) => void;
    const fetchJob = vi.fn()
      .mockImplementationOnce(() => new Promise<Job>((r) => { resolveOld = r; }))
      .mockImplementation(() => new Promise<Job>(() => undefined));
    const view = render(createElement(Harness, { initial: [{ key: "job", job: { id: "job", status: "RUNNING" } }], fetchJob }));
    await act(async () => { screen.getByRole("button", { name: "change" }).click(); });
    resolveOld({ id: "job", status: "COMPLETED", value: 1 });
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByTestId("updates").textContent).toBe("0");
    view.unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
    expect(fetchJob).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });

  it("polls simultaneous jobs independently", async () => {
    vi.useFakeTimers();
    const fetchJob = vi.fn()
      .mockRejectedValueOnce(new Error("first"))
      .mockResolvedValueOnce({ id: "b", status: "COMPLETED" })
      .mockResolvedValueOnce({ id: "a", status: "COMPLETED" });
    render(createElement(Harness, { initial: [
      { key: "a", job: { id: "a", status: "RUNNING" } },
      { key: "b", job: { id: "b", status: "RUNNING" } },
    ], fetchJob }));
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(fetchJob).toHaveBeenCalledTimes(3);
    expect(screen.getByTestId("updates").textContent).toBe("2");
    vi.useRealTimers();
  });
});

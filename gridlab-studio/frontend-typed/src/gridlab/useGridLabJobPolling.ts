import { useCallback, useEffect, useMemo, useRef, useState } from "react";

type TrackedJob<TJob> = { key: string; job: TJob };

type PollingRecord = {
  identity: string;
  attempt: number;
  timer?: number;
  cycle: number;
};

export function useGridLabJobPolling<TJob extends { id: string; status: string }>(params: {
  jobs: Array<TrackedJob<TJob>>;
  fetchJob: ((id: string) => Promise<TJob>) | undefined;
  isTerminal: (job: TJob) => boolean;
  onUpdate: (key: string, next: TJob) => void;
  onError?: (key: string, error: unknown) => void;
  intervalMs?: number;
  maxAttempts?: number;
}): { connectionLost: boolean; retry: () => void } {
  const {
    jobs,
    fetchJob,
    isTerminal,
    onUpdate,
    onError,
    intervalMs = 1000,
    maxAttempts = 3,
  } = params;
  const records = useRef(new Map<string, PollingRecord>());
  const jobsRef = useRef(jobs);
  const fetchRef = useRef(fetchJob);
  const terminalRef = useRef(isTerminal);
  const updateRef = useRef(onUpdate);
  const errorRef = useRef(onError);
  const pollRef = useRef<((key: string, identity: string, cycle: number) => Promise<void>) | undefined>(undefined);
  const mounted = useRef(true);
  const [, rerender] = useState(0);
  const signature = useMemo(
    () => jobs.map(({ key, job }) => `${key}\u0000${job.id}\u0000${job.status}`).join("\u0001"),
    [jobs],
  );

  jobsRef.current = jobs;
  fetchRef.current = fetchJob;
  terminalRef.current = isTerminal;
  updateRef.current = onUpdate;
  errorRef.current = onError;

  const setLost = useCallback((key: string, lost: boolean) => {
    const record = records.current.get(key);
    if (record) (record as PollingRecord & { lost?: boolean }).lost = lost;
    rerender((value) => value + 1);
  }, []);

  useEffect(() => {
    const current = new Map(jobsRef.current.map((entry) => [entry.key, entry]));
    let removed = false;
    for (const [key, record] of records.current) {
      const entry = current.get(key);
      if (!entry || record.identity !== entry.job.id) {
        if (record.timer !== undefined) window.clearTimeout(record.timer);
        records.current.delete(key);
        removed = true;
      }
    }
    if (removed) rerender((value) => value + 1);

    const poll = async (key: string, identity: string, cycle: number): Promise<void> => {
      const record = records.current.get(key);
      const entry = jobsRef.current.find((item) => item.key === key);
      if (!mounted.current || !record || record.identity !== identity || record.cycle !== cycle || !entry) return;
      if (terminalRef.current(entry.job)) return;
      try {
        const next = await fetchRef.current?.(entry.job.id);
        const latest = records.current.get(key);
        if (!mounted.current || !next || !latest || latest.identity !== identity || latest.cycle !== cycle) return;
        latest.attempt = 0;
        setLost(key, false);
        updateRef.current(key, next);
        if (!terminalRef.current(next)) {
          latest.timer = window.setTimeout(() => void poll(key, identity, cycle), intervalMs);
        }
      } catch (error) {
        const latest = records.current.get(key);
        if (!mounted.current || !latest || latest.identity !== identity || latest.cycle !== cycle) return;
        latest.attempt += 1;
        if (latest.attempt >= maxAttempts) {
          setLost(key, true);
          errorRef.current?.(key, error);
          return;
        }
        latest.timer = window.setTimeout(
          () => void poll(key, identity, cycle),
          Math.min(intervalMs * 2 ** latest.attempt, 8000),
        );
      }
    };
    pollRef.current = poll;

    for (const entry of jobsRef.current) {
      if (terminalRef.current(entry.job)) continue;
      let record = records.current.get(entry.key);
      if (!record) {
        record = { identity: entry.job.id, attempt: 0, cycle: 0 };
        records.current.set(entry.key, record);
        void poll(entry.key, record.identity, record.cycle);
      }
    }
  }, [signature, intervalMs, maxAttempts, setLost]);

  useEffect(() => () => {
    mounted.current = false;
    for (const record of records.current.values()) {
      if (record.timer !== undefined) window.clearTimeout(record.timer);
    }
    records.current.clear();
  }, []);

  const retry = useCallback(() => {
    for (const entry of jobsRef.current) {
      if (terminalRef.current(entry.job)) continue;
      const record = records.current.get(entry.key);
      if (!record) continue;
      if (record.timer !== undefined) window.clearTimeout(record.timer);
      record.attempt = 0;
      record.cycle += 1;
      setLost(entry.key, false);
      void pollRef.current?.(entry.key, record.identity, record.cycle);
    }
  }, [intervalMs, setLost]);

  return {
    connectionLost: [...records.current.values()].some((record) => (record as PollingRecord & { lost?: boolean }).lost),
    retry,
  };
}

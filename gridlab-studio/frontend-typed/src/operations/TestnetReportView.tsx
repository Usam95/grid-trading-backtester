import { useEffect, useRef, useState } from "react";

import type { NativeBalances, ReportGrid, TestnetCheckpoint, TestnetReportPresentation } from "./testnet-report";
import "./testnet-report.css";

type Loader = () => Promise<TestnetReportPresentation>;

const reportsApi = "/api/studio/testnet-reports";
const refreshIntervalMs = 60_000;

const label = (code: string) => code.toLowerCase().replaceAll("_", " ");
const utc = (value: string) => value.replace("T", " ").replace(/Z$/, " UTC");
function elapsed(value: number | null) {
  if (value === null) return "Unavailable";
  const seconds = Math.round(value / 1_000_000);
  if (seconds >= 3600) return `${Math.floor(seconds / 3600)} h ${Math.floor((seconds % 3600) / 60)} min`;
  if (seconds >= 60) return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
  return `${seconds} s`;
}

function Balances({ values }: { values?: NativeBalances }) {
  const amounts = Object.entries(values ?? {});
  return amounts.length ? (
    <dl className="report-balances">
      {amounts.map(([asset, amount]) => <div key={asset}><dt>{asset}</dt><dd>{amount}</dd></div>)}
    </dl>
  ) : <span className="report-muted">{values ? "None recorded" : "Unavailable"}</span>;
}

function GridDetail({ checkpoint, grid }: { checkpoint: TestnetCheckpoint; grid: ReportGrid }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, [grid.grid_id]);
  const decisions = checkpoint.admission_decisions.filter((item) => item.allocation_id === grid.allocation_id);
  const epochs = checkpoint.epoch_configurations.filter((item) => item.allocation_id === grid.allocation_id);
  const postings = checkpoint.posting_references.filter((item) => item.allocation_id === grid.allocation_id);
  const executions = checkpoint.executions.filter((item) => item.symbol === grid.symbol);
  const fillById = new Map(grid.fills?.map((fill) => [fill.fill_id, fill]));
  const availability = grid.balance_breakdown && Object.fromEntries(
    Object.entries(grid.balance_breakdown).map(([asset, balance]) => [asset, balance.available]),
  );
  const reservations = grid.balance_breakdown && Object.fromEntries(
    Object.entries(grid.balance_breakdown).map(([asset, balance]) => [asset, balance.reserved]),
  );

  return <section className="report-panel" aria-labelledby="testnet-grid-heading">
    <h2 id="testnet-grid-heading" ref={heading} tabIndex={-1}>{grid.symbol} evidence</h2>
    <div className="report-detail-grid">
      <div><h3>Native holdings</h3><Balances values={grid.balances} /></div>
      <div><h3>Available</h3><Balances values={availability} /></div>
      <div><h3>Reserved</h3><Balances values={reservations} /></div>
      <div><h3>Fees by asset</h3><Balances values={grid.fees_by_asset} /></div>
      <div><h3>Equity change net of flows</h3><p>{grid.equity_change_net_of_flows_quote == null ? "Unavailable" : `${grid.equity_change_net_of_flows_quote} USDT`}</p></div>
    </div>
    {grid.unvalued_assets.length > 0 && <p>Current equity is incomplete. Missing marks for {grid.unvalued_assets.join(", ")}.</p>}

    <details className="report-disclosure">
      <summary>Profile and epoch configuration</summary>
      <dl className="report-identities">
        <div><dt>Grid run</dt><dd>{grid.run_id}</dd></div>
        <div><dt>Allocation</dt><dd>{grid.allocation_id}</dd></div>
        <div><dt>Effective profile</dt><dd>{grid.effective_profile_id}</dd></div>
        <div><dt>Level spacing</dt><dd>{label(grid.profile.spacing)}</dd></div>
        <div><dt>Candle interval</dt><dd>{grid.profile.candle_interval}</dd></div>
        <div><dt>Grid BUY limit</dt><dd>{grid.profile.local_max_open_buy_notional.value} USDT</dd></div>
      </dl>
      {epochs.length ? epochs.map((epoch) => <details className="report-disclosure" key={epoch.epoch_id}>
        <summary>Epoch {epoch.epoch_id.slice(7, 19)}</summary>
        <dl className="report-identities">
          <div><dt>Epoch identity</dt><dd>{epoch.epoch_id}</dd></div>
          <div><dt>Configuration identity</dt><dd>{epoch.configuration_id}</dd></div>
        </dl>
        <pre className="report-payload">{JSON.stringify(epoch.configuration, null, 2)}</pre>
      </details>) : <p>No epoch configuration in this checkpoint.</p>}
    </details>

    <details className="report-disclosure">
      <summary>Admission and refusals ({decisions.length})</summary>
      {decisions.length ? <ul className="report-evidence-list">{decisions.map((decision) => (
        <li key={decision.request_identity}>
          <strong>{decision.admitted ? "Admitted" : "Refused"}</strong>
          {decision.reason && <span>{label(decision.reason)}</span>}
          <code>{decision.request_identity}</code>
          {decision.posting_batch_id && <span>Posting batch <code>{decision.posting_batch_id}</code></span>}
        </li>
      ))}</ul> : <p>No admission evidence in this checkpoint.</p>}
    </details>

    <details className="report-disclosure">
      <summary>Orders and completed cycles</summary>
      <p>At checkpoint · Placement eligibility {checkpoint.placement_eligibility
        ? label(checkpoint.placement_eligibility.status) : "unavailable"} · Grid {grid.stop_state
        ? label(grid.stop_state.status) : "status unavailable"}. This view cannot authorize orders.</p>
      {Object.entries(checkpoint.fill_reactions ?? {}).map(([id, reaction]) =>
        reaction.grid_id === grid.grid_id && (
          <p key={id}>
            {reaction.side} follow-on · {label(reaction.state)}
            {reaction.reason && ` · ${label(reaction.reason)}`}
            {reaction.last_deferral && reaction.state !== "BLOCKED" &&
              ` · Previously held for ${label(reaction.last_deferral)}`}
            {reaction.scheduled_at && <span> · Scheduled {utc(reaction.scheduled_at)}</span>}
            {reaction.at && <span> · Last update {utc(reaction.at)}</span>}
            {reaction.price && <span> · Last evaluated price {reaction.price}</span>}
            {reaction.deferrals != null && <span> · Deferrals {reaction.deferrals}</span>}
            {reaction.retry_condition && <span> · Waiting for {label(reaction.retry_condition)}</span>}
            {reaction.claim_to_result_ms != null &&
              <span> · Claim to result {reaction.claim_to_result_ms} ms</span>}
            <br /><code>{id}</code>
          </p>
        )
      )}
      {grid.orders?.length ? <ul className="report-evidence-list">{grid.orders.map((order) => (
        <li key={order.managed_order_id}>
          <strong>{order.side} · {order.execution_state ? label(order.execution_state) :
            order.state === "ACTIVE" && !order.venue_order_id ? "internal only · venue status unverified" :
              label(order.state)}</strong>
          <span>{order.requested_base_quantity} base asset</span>
          {order.venue_order_id && <span>Venue order {order.venue_order_id}</span>}
          {order.paired_obligation && <>
            <span>Time since originating fill at checkpoint {order.paired_obligation.age_seconds == null
              ? "unavailable" : `${order.paired_obligation.age_seconds} s`}</span>
            <span>Gross acquired {order.paired_obligation.acquired_base ?? "unavailable"} · Intended price {order.paired_obligation.intended_price ?? "unavailable"}</span>
            <span>Net acquired {order.paired_obligation.net_base} · Paired {order.paired_obligation.paired_base}</span>
            <span>Sold {order.paired_obligation.sold_base} · Residual {order.paired_obligation.residual_base}</span>
            <span>Inventory lot <code>{order.paired_obligation.lot_id}</code></span>
            {order.paired_obligation.origin_fill_id &&
              <span>Originating fill <code>{order.paired_obligation.origin_fill_id}</code></span>}
          </>}
          <code>{order.managed_order_id}</code>
        </li>
      ))}</ul> : <p>{grid.orders ? "No recorded orders." : "Order evidence is unavailable."}</p>}
      {grid.completed_cycles?.length ? <ul className="report-evidence-list">{grid.completed_cycles.map((cycle) => (
        <li key={cycle.cycle_id}><strong>Completed pair</strong><code>{cycle.cycle_id}</code>
          {cycle.acquisition_quote_quantity && <span>Acquisition {cycle.acquisition_quote_quantity} USDT</span>}
          {cycle.proceeds_quote_quantity && <span>Proceeds {cycle.proceeds_quote_quantity} USDT</span>}
          <span>Realized quote result {cycle.realized_quote_result} USDT</span>
        </li>
      ))}</ul> : <p>{grid.completed_cycles ? "No completed pairs." : "Cycle evidence is unavailable."}</p>}
    </details>

    <details className="report-disclosure">
      <summary>Executions and ledger postings ({executions.length})</summary>
      {!executions.length && <p>No executions in this checkpoint.</p>}
      <ul className="report-evidence-list">{executions.map((execution) => {
        const fill = fillById.get(execution.execution_identity);
        const epoch = fill && epochs.find((item) => item.epoch_id === fill.epoch_id);
        return (
        <li key={execution.execution_identity}>
          <strong>{execution.side} · {label(execution.status)} · Trade {execution.trade_id}</strong>
          <span>{execution.base_quantity} base asset · {execution.quote_quantity} USDT</span>
          <span>Fee {execution.fee_quantity} {execution.fee_asset ?? ""}{execution.fee_value_quote === null ? " · Conversion unavailable" : ""}</span>
          <time dateTime={execution.exchange_time}>{utc(execution.exchange_time)}</time>
          <code>{execution.execution_identity}</code>
          {execution.posting_batch_id && <span>Posting batch <code>{execution.posting_batch_id}</code></span>}
          {fill && <span>Managed order <code>{fill.managed_order_id}</code></span>}
          {epoch && <details className="report-disclosure">
            <summary>Configuration for this fill</summary>
            <dl className="report-identities">
              <div><dt>Epoch identity</dt><dd>{epoch.epoch_id}</dd></div>
              <div><dt>Configuration identity</dt><dd>{epoch.configuration_id}</dd></div>
            </dl>
            <pre className="report-payload">{JSON.stringify(epoch.configuration, null, 2)}</pre>
          </details>}
        </li>
        );
      })}</ul>
      {postings.length > 0 && <details className="report-disclosure">
        <summary>Posting references ({postings.length})</summary>
        <ul className="report-evidence-list">{postings.map((item) => <li key={item.batch_id}>
          <strong>Ledger position {item.processing_position}</strong><code>{item.batch_id}</code><span>Source <code>{item.source_event_id}</code></span>
        </li>)}</ul>
      </details>}
    </details>
  </section>;
}

export function TestnetReportView({ load }: { load?: Loader }) {
  const [report, setReport] = useState<TestnetReportPresentation>();
  const [failed, setFailed] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [selectedGrid, selectGrid] = useState<string>();

  useEffect(() => {
    if (!load) return;
    let active = true;
    load().then((next) => {
      if (active) { setReport(next); setFailed(false); }
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [load, refresh]);

  useEffect(() => {
    if (!load) return;
    const request = () => { if (!document.hidden) setRefresh((value) => value + 1); };
    const timer = window.setInterval(request, refreshIntervalMs);
    document.addEventListener("visibilitychange", request);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", request);
    };
  }, [load]);

  const checkpoint = report?.checkpoint;
  const grid = checkpoint?.grids.find((item) => item.grid_id === selectedGrid);
  const health = report?.producer_health;
  const producer = typeof health === "string" ? label(health) : health?.state ?? health?.status;
  const stale = (report?.last_good_age_microseconds ?? 0) > refreshIntervalMs * 2 * 1000;
  const status = failed ? "Refresh unavailable" : report?.status === "CURRENT" ? "Local reader caught up"
    : report ? label(report.status) : load ? "Reading local evidence" : "Reader unavailable";
  const portable = checkpoint ? `${reportsApi}/portable?checkpoint_id=${encodeURIComponent(checkpoint.source_checkpoint_id)}` : undefined;

  return <main className="workspace testnet-report">
    <header className="report-page-heading">
      <div><h1>Testnet account</h1>{checkpoint && <p>{checkpoint.account_id}</p>}</div>
      <div className="report-actions">
        <button type="button" onClick={() => setRefresh((value) => value + 1)} disabled={!load}>Refresh evidence</button>
        {portable && <a href={portable}>Download checkpoint</a>}
      </div>
    </header>
    <p className="report-status" role="status">{status}{failed && checkpoint ? " · Showing the last verified checkpoint" : ""}{stale ? " · Checkpoint is stale" : ""}</p>
    {report?.reason && <p className="report-muted">{label(report.reason)}</p>}
    {!checkpoint ? <p>Verified checkpoints from the local export folder appear here.</p> : <>
      <section className="report-panel" aria-labelledby="testnet-account-heading">
        <h2 id="testnet-account-heading">Account evidence</h2>
        <div className="report-summary">
          <div><h3>Account holdings</h3><Balances values={checkpoint.canonical_account_balances} /></div>
          <div><h3>Outside grid allocations</h3><Balances values={checkpoint.outside_account_balances} /></div>
          <div><h3>Native fees</h3><Balances values={checkpoint.fees.by_asset} /></div>
          <div><h3>Account equity</h3>
            <p>{checkpoint.valuation.account_current_equity_quote == null ? "Current equity incomplete" : `${checkpoint.valuation.account_current_equity_quote} USDT`}</p>
            <p>{checkpoint.valuation.fee_conversion_complete ? "Fee conversion complete" : "Fee conversion incomplete"}</p>
          </div>
          <div><h3>Equity change net of flows</h3><p>{checkpoint.valuation.equity_change_net_of_flows_quote == null ? "Unavailable" : `${checkpoint.valuation.equity_change_net_of_flows_quote} USDT`}</p></div>
        </div>
        <dl className="report-stream">
          <div><dt>Checkpoint</dt><dd><time dateTime={checkpoint.cutoff}>{utc(checkpoint.cutoff)}</time></dd></div>
          <div><dt>Venue update</dt><dd><time dateTime={checkpoint.source_times.exchange_update}>{utc(checkpoint.source_times.exchange_update)}</time></dd></div>
          <div><dt>Reader age</dt><dd>{elapsed(report?.last_good_age_microseconds ?? null)}</dd></div>
          <div><dt>Publication lag</dt><dd>{elapsed(report?.publication_lag_microseconds ?? null)}</dd></div>
          <div><dt>Producer health</dt><dd>{producer ?? "Unavailable"}</dd></div>
          <div><dt>Source coverage</dt><dd>{checkpoint.source_coverage_complete ? "Complete" : "Incomplete"}</dd></div>
          <div><dt>Placement eligibility</dt><dd>{checkpoint.placement_eligibility ? label(checkpoint.placement_eligibility.status) : "Unavailable"}</dd></div>
        </dl>
        {report?.missing_sequence_range && <p>Missing publications {report.missing_sequence_range.join("–")}</p>}
        {(checkpoint.reason_codes.length > 0 || !checkpoint.valuation.complete) && <details className="report-disclosure">
          <summary>Incomplete evidence</summary>
          <ul>{checkpoint.reason_codes.map((reason) => <li key={reason}>{label(reason)}</li>)}{checkpoint.valuation.missing_assets.length > 0 && <li>Missing current marks for {checkpoint.valuation.missing_assets.join(", ")}</li>}</ul>
          <h3>Unsettled native changes</h3><Balances values={checkpoint.unsettled_native_deltas} />
          <h3>Unexplained balances</h3><Balances values={checkpoint.unexplained_native_differences} />
        </details>}
        {checkpoint.valuation.market_marks.length > 0 && <details className="report-disclosure">
          <summary>Market marks</summary>
          <ul className="report-evidence-list">{checkpoint.valuation.market_marks.map((mark) => <li key={mark.native_asset}>
            <strong>{mark.native_asset} · {mark.fresh ? "Fresh" : "Stale"}</strong>
            <span>{mark.current_rate} USDT</span><time dateTime={mark.observed_at}>{utc(mark.observed_at)}</time>
          </li>)}</ul>
        </details>}
      </section>

      <section className="report-panel" aria-labelledby="testnet-grid-list-heading">
        <h2 id="testnet-grid-list-heading">Grids ({checkpoint.grids.length})</h2>
        <div className="report-table-scroll" tabIndex={0} role="region" aria-label="Grid comparison table">
          <table className="report-table">
            <thead><tr><th scope="col">Symbol</th><th scope="col">Allocation</th><th scope="col">Principal</th><th scope="col">Levels</th><th scope="col">Current equity</th><th scope="col">STOP scope</th></tr></thead>
            <tbody>{checkpoint.grids.map((entry) => <tr key={entry.grid_id} data-selected={entry.grid_id === selectedGrid || undefined}>
              <th scope="row"><button type="button" onClick={() => selectGrid(entry.grid_id)} aria-label={`Inspect ${entry.symbol}`}>{entry.symbol}</button></th>
              <td>{entry.profile.allocated_quote.value} USDT</td><td>{entry.profile.principal_quote.value} USDT</td><td>{entry.profile.level_count_including_bounds}</td>
              <td>{entry.current_equity_quote === null ? "Incomplete" : `${entry.current_equity_quote} USDT`}</td>
              <td>{entry.stop_state?.scope ? label(entry.stop_state.scope) : entry.stop_state?.status === "RUNNING" ? "None" : "Unavailable"}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </section>
      {grid && <GridDetail checkpoint={checkpoint} grid={grid} />}
      <details className="report-panel report-disclosure">
        <summary>Checkpoint provenance</summary>
        <dl className="report-identities">
          <div><dt>Checkpoint identity</dt><dd>{checkpoint.source_checkpoint_id}</dd></div>
          <div><dt>Source revision</dt><dd>{checkpoint.source_revision}</dd></div>
          <div><dt>Campaign</dt><dd>{checkpoint.campaign_id}</dd></div>
          <div><dt>Account generation</dt><dd>{checkpoint.generation_id}</dd></div>
          <div><dt>Manifest</dt><dd>{checkpoint.manifest_id}</dd></div>
          <div><dt>Local sequence</dt><dd>{report?.sequence}</dd></div>
        </dl>
      </details>
    </>}
  </main>;
}

(function () {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const value = (id) => Number(byId(id).value);

  function classify() {
    const fast = value("fast-ema");
    const slow = value("slow-ema");
    const slope = value("ema-slope");
    const rsi = value("rsi");
    const adx = value("adx");
    const vol = value("volatility");
    const warmup = byId("warmup").checked;
    const missing = byId("missing").checked;
    const relationship = fast > slow + 0.01 ? "fast_above_slow" : fast < slow - 0.01 ? "fast_below_slow" : "flat";
    const trendUp = relationship === "fast_above_slow" && slope > 0 && rsi >= 60 && adx >= 25;
    const trendDown = relationship === "fast_below_slow" && slope < 0 && rsi <= 40 && adx >= 25;
    const highVol = relationship === "flat" && Math.abs(slope) <= 0.01 && adx < 25 && vol >= .8;
    let state = "RANGE_NORMAL";
    let detail = "Range core holds and volatility is below the high-volatility entry percentile.";
    let tone = "range";
    if (warmup || missing) { state = "UNCERTAIN"; detail = warmup ? "Warm-up is incomplete: the classifier fails closed." : "A missing/non-finite input forces UNCERTAIN."; tone = "uncertain"; }
    else if (trendUp) { state = "TREND_UP"; detail = "Directional relationship, positive slope, RSI confirmation, and ADX strength all pass."; tone = "trend"; }
    else if (trendDown) { state = "TREND_DOWN"; detail = "Downward relationship, negative slope, RSI confirmation, and ADX strength all pass."; tone = "trend"; }
    else if (highVol) { state = "RANGE_HIGH_VOLATILITY"; detail = "The flat range core holds, but volatility percentile is elevated."; tone = "range"; }
    byId("state-display").className = `state-display ${tone}`;
    byId("state-name").textContent = state;
    byId("state-detail").textContent = detail;
    byId("relationship").textContent = relationship;
    byId("signal-summary").textContent = `EMA relationship: ${relationship}; ADX: ${adx.toFixed(1)}; RSI: ${rsi.toFixed(1)}; volatility percentile: ${vol.toFixed(2)}.`;
  }

  ["fast-ema", "slow-ema", "ema-slope", "rsi", "adx", "volatility", "warmup", "missing"].forEach((id) => {
    const element = byId(id);
    if (element) element.addEventListener("input", classify);
    if (element) element.addEventListener("change", classify);
  });
  if (byId("state-display")) classify();

  document.querySelectorAll("[data-epoch-step]").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll("[data-epoch-step]").forEach((item) => item.classList.remove("active"));
      button.classList.add("active");
      document.querySelectorAll("[data-epoch-panel]").forEach((panel) => {
        panel.hidden = panel.dataset.epochPanel !== button.dataset.epochStep;
      });
    });
  });
})();

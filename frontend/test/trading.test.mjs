import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

// Use the project's TSX transform, without a listening server or any account requests.
const vite = await createServer({
  configFile: false,
  envFile: false,
  esbuild: { jsx: "automatic" },
  optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, hmr: false, ws: false, watch: null },
});
after(() => vite.close());
const { TradingDashboard } = await vite.ssrLoadModule("/src/trading/TradingDashboard.tsx");
const { DecisionControls } = await vite.ssrLoadModule("/src/trading/DecisionControls.tsx");
const { Funnel } = await vite.ssrLoadModule("/src/trading/TradingStatus.tsx");
const { ComparisonRows, accountLabel } = await vite.ssrLoadModule("/src/trading/AccountComparison.tsx");
const now = "2026-01-05T02:00:00Z";
const account = {
  positions: [],
  decision_reports: [],
  notices: [],
  max_positions: 3,
  currency: "CNY",
  observed_at: now,
  total_equity: "10000",
  initial_capital: "10000",
  cash_balance: "10000",
  market_value: "0",
  invested_cost: "0",
  cumulative_pnl: "0",
  cumulative_return_percent: "0",
  daily_pnl: null,
  month_to_date_pnl: null,
};
const decision = {
  symbol: "SAMPLE",
  display_name: "样本",
  decision: "skip",
  score: "85.33",
  supportive_factor_count: 1,
  adverse_factor_count: 0,
  blockers: ["风险预算不足"],
  unavailable_factor_ids: ["rsi_14"],
};
function run(id, report = decision) {
  return {
    run_id: String(id),
    completed_at: now,
    trigger: "scheduled",
    status: "completed",
    decision_reports: report ? [report] : [],
    position_count: 0,
    notices: [],
    total_equity: "10000",
  };
}
function dashboard(override = {}, runs = []) {
  return renderToStaticMarkup(
    createElement(TradingDashboard, {
      overview: { ...account, ...override },
      runs,
      running: false,
      refreshing: false,
      closing: false,
      syncing: false,
      refresh() {
        assert.fail();
      },
      refreshPrices() {
        assert.fail();
      },
    }),
  );
}

test("空账户保留真实零值，缺失的盈亏和历史不填零", () => {
  const html = dashboard();
  assert.match(html, /当前空仓/);
  assert.match(html, /10,000.00/);
  assert.equal(html.match(/暂无数据/g)?.length, 2);
  assert.match(html, /暂无有效权益记录/);
  assert.doesNotMatch(html, /NaN|Infinity|<polyline/);
});

test("空仓时仍展示未建仓原因，复核失败处断开评分曲线", () => {
  const failed = { ...run(2), status: "failed", error_message: "数据中断", total_equity: null };
  const html = dashboard({ decision_reports: [decision] }, [run(3), failed, run(1)]);
  assert.match(html, /风险预算不足/);
  assert.match(html, /14 日 RSI/);
  assert.match(html, /1 轮无数据/);
  assert.equal(html.match(/<polyline/g)?.length, 4);
  assert.doesNotMatch(html, /NaN|Infinity/);
});

test("仅有持仓复核时按账户权益作图，不编造评分", () => {
  const html = dashboard({}, [run(1, null), run(2, null)]);
  assert.match(html, /复核时账户总权益/);
  assert.doesNotMatch(html, /最高分|NaN|Infinity/);
  assert.equal(html.match(/<polyline/g)?.length, 1);
});

test("持仓展示成本、实际仓位、红涨绿跌与首批卖出数量", () => {
  const position = {
    position_id: "demo",
    display_name: "示例股票",
    symbol: "SAMPLE",
    instrument_type: "equity",
    quantity: "200",
    average_cost: "9.81",
    buy_price: "9.8",
    cost_amount: "1962",
    opened_at: now,
    last_price: "10",
    market_value: "2000",
    daily_pnl: "-2",
    month_to_date_pnl: "8",
    unrealized_pnl: "38",
    unrealized_pnl_percent: "1.94",
    hard_stop_price: "9.2",
    first_profit_target_price: "11.1",
    first_profit_sell_quantity: "100",
    profit_take_stage: 0,
    highest_price: "10",
    trailing_stop_price: null,
    candidate_score: "87",
    factor_context: [],
    rationale: [],
  };
  const html = dashboard({
    positions: [position],
    market_value: "2000",
    cash_balance: "8000",
    invested_cost: "1962",
  });
  assert.match(html, /20%/);
  assert.match(html, /9.2 \/ 11.1/);
  assert.match(html, /9.8 CNY/);
  assert.match(html, /100 股/);
  assert.match(html, /profit down">-2.00/);
  assert.match(html, /profit up">\+38.00/);
  assert.doesNotMatch(html, /NaN|Infinity/);
});


test("模式选择仅显示当前账户值，股票账户不展示选基范围", () => {
  const controls = (llm, etf) => renderToStaticMarkup(createElement(DecisionControls, {
    value: { use_llm: llm, etf_scope: "market" }, etf, onChange() {},
  }));
  const stock = controls(true, false);
  assert.match(stock, /class="chosen"><input[^>]*checked=""[^>]*><strong>LLM 辅助/);
  assert.doesNotMatch(stock, /场内 ETF/);
  const fund = controls(false, true);
  assert.match(fund, /class="chosen"><input[^>]*checked=""[^>]*><strong>纯量化/);
  assert.match(fund, /selected="">动态全市场 ETF/);
});

test("按实际阶段显示上轮漏斗，纯量化和旧记录不虚构研究环节", () => {
  const funnel = (rows) => renderToStaticMarkup(createElement(Funnel, {
    run: {...run(1), decision_reports: rows},
  })).replace(/<[^>]+>/g, "");
  const samples = ["excluded","rules","limit","research","execution","buy"].map(stage =>
    ({...decision, stage, mode: "llm", decision: stage === "buy" ? "buy" : "skip"}));
  assert.match(funnel(samples), /评估 6通过初筛 4研究审核 3成交复核 2建仓 1/);
  assert.doesNotMatch(funnel([decision]), /通过初筛|研究审核/);
  const pure = funnel([{...samples[5], mode: "quant"}]);
  assert.match(pure, /纯量化.*成交复核 1建仓 1/);
  assert.doesNotMatch(pure, /研究审核/);
});


test("对比表按账户 ID 配对，自定义名称和模式可区分，零值与待复核分开", () => {
  const first = {account_name: "主账户", portfolio_id: "abcdef10", market: "a_share", use_llm: true};
  const other = {account_name: "对照账户", portfolio_id: "98765420", market: "a_share", use_llm: false};
  const fresh = {portfolio_id: other.portfolio_id, start: now, return_percent: 0, entry_percent: null,
    max_drawdown_percent: null, evaluated: 0, entries: 0, valuations: 0, missing_valuations: 0};
  const reviewed = {...fresh, portfolio_id: first.portfolio_id, last_valuation: now,
    last_review: now, return_percent: 2.834, entry_percent: 25, max_drawdown_percent: 1.77,
    entries: 1, evaluated: 4, valuations: 4, missing_valuations: 1};
  const markup = renderToStaticMarkup(createElement(ComparisonRows, {
    accounts: [first, other], rows: [fresh, reviewed],
  })).replace(/<[^>]+>/g, "");
  assert.match(markup, /主账户LLM 辅助.*\+2.83%.*25.00%.*1 \/ 4 轮.*1.77%.*跳过 1/);
  assert.match(markup, /对照账户纯量化.*等待首次复核.*收益率0.00%.*建仓率—.*最大回撤—/);
  assert.match(accountLabel(first), /主账户 · LLM 辅助/);
  assert.match(accountLabel({...other,account_name:""}), /A 股账户 · 纯量化/);
});

import { TradingStatus } from "./TradingStatus";
import { decisionReason } from "./DecisionControls";
import { useState, type ReactNode } from "react";
import {
  ArrowDownRight,
  ArrowUpRight,
  BriefcaseBusiness,
  CalendarDays,
  ChartPie,
  ChevronDown,
  CircleDollarSign,
  History,
  RefreshCw,
  Sparkles,
  TrendingUp,
  Wallet,
} from "lucide-react";
import type { AiSimulationDecision, AiSimulationOverview, AiSimulationRun } from "../api";
import {
  amount,
  clock,
  displayText,
  formatPercentValue,
  formatPositionNumber,
  profitTone,
  shortDate,
} from "../display";
import { AiExitProtection } from "./ExitProtection";
import { RunChart } from "./RunChart";

type Account = { overview: AiSimulationOverview };
type Prices = {
  closing: boolean;
  refreshing: boolean;
  running: boolean;
  refreshPrices: (closeOnly: boolean) => void;
};

function KeyMetrics({ overview: data }: Account) {
  const rate = data.cumulative_return_percent;
  const metrics = [
    { label: "账户总权益", value: data.total_equity, Icon: Wallet },
    { label: "累计收益", value: data.cumulative_pnl, Icon: TrendingUp },
    { label: "当日盈亏", value: data.daily_pnl, Icon: CircleDollarSign },
    { label: "本月持仓盈亏", value: data.month_to_date_pnl, Icon: CalendarDays },
  ];
  return (
    <section className="key-metrics" aria-label="账户概况">
      {metrics.map(({ label, value, Icon }, i) => (
        <div key={label} className="desk-card">
          <div className="metric-title">
            <Icon size={16} />
            {label}
            {!i && <small>{data.currency}</small>}
          </div>
          <div className="metric-amount">
            <strong className={i ? profitTone(value) : ""}>{amount(value, i > 0)}</strong>
            {i === 1 && rate != null && (
              <span title="累计收益 ÷ 初始本金" className={"return-rate " + profitTone(rate)}>
                {Number(rate) > 0 ? (
                  <ArrowUpRight size={14} />
                ) : Number(rate) < 0 ? (
                  <ArrowDownRight size={14} />
                ) : null}
                {formatPercentValue(rate)}
              </span>
            )}
            {value == null && <small>暂无数据</small>}
          </div>
        </div>
      ))}
    </section>
  );
}

function Allocation({ overview: data }: Account) {
  const equity = Number(data.total_equity);
  const ratio =
    equity > 0 && data.market_value != null && !data.positions.some((p) => p.market_value == null)
      ? (Number(data.market_value) / equity) * 100
      : NaN;
  const available = Number.isFinite(ratio) && ratio >= 0 && ratio <= 100;
  return (
    <section className="desk-card allocation">
      <div className="desk-head">
        <h2>
          <ChartPie />
          资金分布
        </h2>
        <small>{data.currency}</small>
      </div>
      <div className="allocation-visual">
        <div
          className="allocation-ring"
          style={{ background: available ? "conic-gradient(#16b5a9 " + ratio + "%, #3368f4 0)" : "#e7ecf5" }}
        >
          <div>
            <strong>{available ? Number(ratio.toFixed(1)) + "%" : "—"}</strong>仓位
          </div>
        </div>
        <dl>
          <div>
            <dt>可用现金</dt>
            <dd>{amount(data.cash_balance)}</dd>
          </div>
          <div>
            <dt>持仓市值</dt>
            <dd>{amount(data.market_value)}</dd>
          </div>
        </dl>
      </div>
      <dl className="allocation-footer">
        <div>
          <dt>初始本金</dt>
          <dd>{amount(data.initial_capital)}</dd>
        </div>
        <div>
          <dt>持仓成本</dt>
          <dd>{amount(data.invested_cost)}</dd>
        </div>
      </dl>
    </section>
  );
}

function Positions({ overview, closing, refreshing, running, refreshPrices }: Account & Prices) {
  return (
    <section className="desk-card positions">
      <div className="desk-head">
        <h2>
          <BriefcaseBusiness />
          当前持仓{" "}
          <small>
            {overview.positions.length} / {overview.max_positions}
          </small>
        </h2>
        {!overview.positions.length && <span className="flat-account">当前空仓</span>}
        <div className="price-controls">
          <small>
            {closing ? "收盘估值" : "最新估值"} · {shortDate(overview.observed_at)}{" "}
            {clock(overview.observed_at, true)}
          </small>
          {[false, true].map((mode) => (
            <button
              key={String(mode)}
              className="text-action"
              disabled={running || refreshing}
              onClick={() => refreshPrices(mode)}
              title="仅刷新估值，不执行交易"
            >
              {mode ? (
                "刷新收盘价"
              ) : (
                <>
                  <RefreshCw size={13} className={refreshing ? "spin" : ""} />
                  刷新最新行情
                </>
              )}
            </button>
          ))}
        </div>
      </div>
      {overview.positions.map((p) => (
        <details className="holding" key={p.position_id}>
          <summary>
            <span className="symbol">
              <b>{p.display_name || p.symbol}</b>
              <small>{p.display_name && p.symbol}</small>
            </span>
            <span>
              数量 / 成本价
              <b>
                {formatPositionNumber(p.quantity)} / {formatPositionNumber(p.average_cost)}
              </b>
            </span>
            <span>
              现价 / 市值
              <b>
                {p.last_price == null ? "—" : formatPositionNumber(p.last_price)} / {amount(p.market_value)}
              </b>
            </span>
            <span>
              保护价 / {p.profit_take_stage > 0 ? "移动止盈" : "首次止盈"}
              <b>
                {formatPositionNumber(p.hard_stop_price)} /{" "}
                {p.profit_take_stage > 0
                  ? p.trailing_stop_price
                    ? formatPositionNumber(p.trailing_stop_price)
                    : "—"
                  : formatPositionNumber(p.first_profit_target_price)}
              </b>
            </span>
            <span>
              持仓盈亏
              <b className={profitTone(p.unrealized_pnl)}>
                {amount(p.unrealized_pnl, true)}{" "}
                {p.unrealized_pnl_percent != null && formatPercentValue(p.unrealized_pnl_percent)}
              </b>
            </span>
            <ChevronDown size={16} />
          </summary>
          <div className="desk-detail">
            <b>
              建仓于 {new Date(p.opened_at).toLocaleString()} · 候选评分 {amount(p.candidate_score)} / 100
            </b>
            <p>
              成本金额 {amount(p.cost_amount)} {overview.currency}　当日盈亏{" "}
              <span className={profitTone(p.daily_pnl)}>{amount(p.daily_pnl, true)}</span>　本月持仓盈亏{" "}
              <span className={profitTone(p.month_to_date_pnl)}>{amount(p.month_to_date_pnl, true)}</span>
            </p>
            <AiExitProtection position={p} currency={overview.currency} />
            <div className="ai-factor-context">
              {p.factor_context.map((f) => (
                <span className="tag info" key={f}>
                  {displayText(f)}
                </span>
              ))}
            </div>
            <ul className="ai-simulation-rationale">
              {p.rationale.map((reason, i) => (
                <li key={i}>{reason}</li>
              ))}
            </ul>
          </div>
        </details>
      ))}
      {overview.notices.length > 0 && (
        <details className="account-notes">
          <summary>账户与数据提示（{overview.notices.length}）</summary>
          {overview.notices.map((notice, i) => (
            <p key={i}>{notice}</p>
          ))}
        </details>
      )}
    </section>
  );
}

const decisions = { buy: "模拟买入", skip: "未建仓", already_held: "已持仓" };
function Reason({ report }: { report: AiSimulationDecision }) {
  return (
    <div className="desk-detail">
      <b>
        支持 {report.supportive_factor_count} 项 · 逆风 {report.adverse_factor_count} 项
      </b>
      {report.blockers.map((reason, i) => (
        <p key={i}>{displayText(decisionReason(reason))}</p>
      ))}
      {report.research_notes?.map((note, i) => (
        <p key={i}>{displayText(note)}</p>
      ))}
      {report.unavailable_factor_ids.length > 0 && (
        <p>缺失因子 · {report.unavailable_factor_ids.map(displayText).join("、")}</p>
      )}
    </div>
  );
}

function Decisions({ reports, latest }: { reports: AiSimulationDecision[]; latest?: AiSimulationRun }) {
  const [filter, setFilter] = useState("all");
  const visible = reports.filter((r) => filter === "all" || r.decision === filter);
  return (
    <section className="desk-card decisions">
      <div className="desk-head">
        <h2>
          <Sparkles />
          本轮选股决策 <small>{reports.length}</small>
        </h2>
        <select aria-label="筛选决策" value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="all">全部决策</option>
          {Object.entries(decisions).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </div>
      {latest?.status === "failed" && (
        <div className="notice">最近一轮失败 · {latest.error_message || "请查看运行记录"}</div>
      )}
      {visible.length ? (
        <>
          <div className="decision-line column-head">
            <span>标的</span>
            <span>候选评分</span>
            <span>动作</span>
            <span>决策依据</span>
          </div>
          {visible.map((r) => (
            <details key={r.symbol} className="decision-row">
              <summary className="decision-line">
                <span className="symbol">
                  <b>{r.display_name || r.symbol}</b>
                  <small>{r.display_name && r.symbol}</small>
                </span>
                <span className="candidate-score">
                  {amount(r.score)}
                  <meter aria-hidden="true" min="0" max="100" value={Number(r.score)} />
                </span>
                <span className={"decision-chip " + r.decision}>{decisions[r.decision]}</span>
                <span className="decision-reason">
                  {displayText(decisionReason(r.blockers[0] || r.research_notes?.[0] || "查看因子与决策详情"))}
                </span>
                <ChevronDown size={15} />
              </summary>
              <Reason report={r} />
            </details>
          ))}
        </>
      ) : (
        <div className="desk-empty">
          {reports.length
            ? "没有符合筛选条件的决策"
            : latest
              ? "本轮没有候选决策，详情见运行记录。"
              : "完成首轮模拟后，这里将显示候选评分与决策依据。"}
        </div>
      )}
    </section>
  );
}

function Review({ run, currency }: { run: AiSimulationRun; currency: string }) {
  const [expanded, setExpanded] = useState(false);
  return (
    <details className="review" onToggle={(e) => setExpanded(e.currentTarget.open)}>
      <summary>
        <div>
          <b>{run.trigger === "scheduled" ? "定时复核" : "手动运行"}</b>
          <span className={"review-state " + run.status}>{displayText(run.status)}</span>
          <time title={new Date(run.completed_at).toLocaleString()}>
            {shortDate(run.completed_at)} {clock(run.completed_at)}
          </time>
        </div>
        <div>
          {run.status === "failed"
            ? "查看失败原因"
            : "建仓 " +
              run.decision_reports.filter((r) => r.decision === "buy").length +
              "　跳过 " +
              run.decision_reports.filter((r) => r.decision === "skip").length +
              "　持仓 " +
              run.position_count}
          <ChevronDown size={14} />
        </div>
      </summary>
      {expanded && (
        <div className="desk-detail">
          {new Date(run.completed_at).toLocaleString()}
          <br />
          总权益 {amount(run.total_equity)} {currency}
          {run.error_message && <p>{run.error_message}</p>}
          {run.notices.map((notice, i) => (
            <p key={i}>{notice}</p>
          ))}
          {run.decision_reports.map((r) => (
            <details key={r.symbol}>
              <summary>
                {r.display_name || r.symbol} · {amount(r.score)} · {decisions[r.decision]}
              </summary>
              <Reason report={r} />
            </details>
          ))}
        </div>
      )}
    </details>
  );
}

function RunHistory({
  runs,
  refresh,
  disabled,
  currency,
  error,
}: {
  runs: AiSimulationRun[];
  refresh: () => void;
  disabled: boolean;
  currency: string;
  error: string | null;
}) {
  return (
    <section className="desk-card history-card">
      <div className="desk-head">
        <h2>
          <History />
          运行记录
        </h2>
        <button className="text-action" aria-label="刷新记录" disabled={disabled} onClick={refresh}>
          <RefreshCw size={14} />
          刷新
        </button>
      </div>
      {error && <div className="notice">{error}</div>}
      {!runs.length && !error && <div className="desk-empty">尚无模拟记录</div>}
      <div className="history-feed">
        {runs.map((run) => (
          <Review key={run.run_id} run={run} currency={currency} />
        ))}
      </div>
    </section>
  );
}

export function TradingDashboard(
  props: Account &
    Prices & {
      comparison?: ReactNode;
      syncing: boolean;
      runs: AiSimulationRun[];
      error: string | null;
      refresh: () => void;
    },
) {
  const { overview, runs, refresh, error, refreshing, running } = props;
  return (
    <div className="desk-grid">
      <KeyMetrics overview={overview} />
      <TradingStatus key={overview.portfolio_id} accountId={overview.portfolio_id} run={runs[0]} />
      {props.comparison}
      <RunChart runs={runs} currency={overview.currency} />
      <Allocation overview={overview} />
      <Positions {...props} />
      <Decisions reports={overview.decision_reports} latest={runs[0]} key={runs[0]?.run_id} />
      <RunHistory
        runs={runs}
        currency={overview.currency}
        refresh={refresh}
        disabled={running || refreshing || props.syncing}
        error={error}
      />
    </div>
  );
}

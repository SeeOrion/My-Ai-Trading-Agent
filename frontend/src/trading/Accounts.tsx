import { AccountComparison, AccountNameField, RenameAccount, accountLabel } from "./AccountComparison";
import { DecisionControls } from "./DecisionControls";
import type { DecisionSettings } from "../api";
import { FormEvent, ReactNode, useEffect, useRef, useState } from "react";
import { AgentSettingsPanel } from "../AgentSettingsPanel";
import { errorText, marketLabels } from "../display";
import {
  Discipline,
  fetchDisciplines,
  Market,
  Strategy,
  AiSimulationAccount,
  fetchAiSimulationAccounts,
  createAiSimulationAccount,
  copySimulationAccount,
  deleteAiSimulationAccount,
  AiSimulationOverview,
  AiSimulationRun,
  AiSimulationRunInput,
  fetchAiSimulationOverview,
  fetchAiSimulationRuns,
  runAiSimulation,
  updateAiSimulationSettings,
} from "../api";
import { TradingDashboard } from "./TradingDashboard";
import { ChevronDown, Play, Plus, RefreshCw, Settings2, Trash2, Wallet, X } from "lucide-react";

type AiSimulationMarket = Exclude<Market, "fund">;
type AiSimulationWorkspaceData = {
  overview: AiSimulationOverview | null;
  runs: AiSimulationRun[];
  runHistoryError: string | null;
  loadedAt: number;
};

const aiSimulationCache = new Map<string, AiSimulationWorkspaceData>();
const aiSimulationRequests = new Map<string, Promise<AiSimulationWorkspaceData>>();
const aiSimulationCacheTtlMs = 30_000;

function isMissingAiSimulationAccount(error: unknown) {
  return error instanceof Error && error.message.includes("尚未创建该市场的 AI 模拟组合");
}

function readWorkspace(market: AiSimulationMarket, accountId: string, closeOnly = false) {
  return Promise.allSettled([
    fetchAiSimulationOverview(market, closeOnly, accountId),
    fetchAiSimulationRuns(market, accountId),
  ]);
}

async function loadAiSimulationWorkspaceData(market: AiSimulationMarket, accountId: string) {
  const cached = aiSimulationCache.get(accountId);
  if (cached && Date.now() - cached.loadedAt < aiSimulationCacheTtlMs) return cached;
  const pending = aiSimulationRequests.get(accountId);
  if (pending) return pending;
  const request = (async () => {
    const [overviewResult, runsResult] = await readWorkspace(market, accountId);
    if (overviewResult.status === "rejected" && !isMissingAiSimulationAccount(overviewResult.reason))
      throw overviewResult.reason;
    const data: AiSimulationWorkspaceData = {
      overview: overviewResult.status === "fulfilled" ? overviewResult.value : null,
      runs: runsResult.status === "fulfilled" ? runsResult.value : [],
      runHistoryError: runsResult.status === "rejected" ? errorText(runsResult.reason, "运行历史读取失败") : null,
      loadedAt: Date.now(),
    };
    aiSimulationCache.set(accountId, data);
    return data;
  })();
  aiSimulationRequests.set(accountId, request);
  try {
    return await request;
  } finally {
    aiSimulationRequests.delete(accountId);
  }
}

function invalidateAiSimulationWorkspaceData(accountId: string) {
  aiSimulationCache.delete(accountId);
}

function normalizeEditableMoney(value: string) {
  const normalized = value.replace(/(\.\d*?[1-9])0+$|\.0+$/, "$1");
  return normalized || "0";
}

function AiSimulationAccountSettings({
  market,
  initialCapital,
  maxPositions,
  disciplineIds,
  setDisciplineIds,
  strategyIds,
  strategies,
  setInitialCapital,
  setMaxPositions,
  setStrategyIds,
  onOpenDisciplines,
}: {
  market: AiSimulationMarket;
  initialCapital: string;
  maxPositions: number;
  disciplineIds: string[];
  setDisciplineIds: (ids: string[]) => void;
  strategyIds: string[];
  strategies: Strategy[];
  setInitialCapital: (value: string) => void;
  setMaxPositions: (value: number) => void;
  setStrategyIds: (value: string[]) => void;
  onOpenDisciplines: () => void;
}) {
  const [rules, setRules] = useState<Discipline[]>([]);
  const [ruleError, setRuleError] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    void fetchDisciplines()
      .then((items) => {
        if (active) setRules(items);
      })
      .catch(() => {
        if (active) setRuleError("纪律列表读取失败；已有选择保留，请稍后重试。");
      });
    return () => {
      active = false;
    };
  }, []);
  const availableStrategies = strategies.filter(
    (item) => item.status === "active" && item.markets.includes(market),
  );
  function toggleStrategy(strategyId: string) {
    setStrategyIds(
      strategyIds.includes(strategyId)
        ? strategyIds.filter((item) => item !== strategyId)
        : [...strategyIds, strategyId],
    );
  }
  return (
    <div className="ai-simulation-controls">
      <label>
        市场
        <select disabled title="账户市场创建后不可更改，请新建其他市场账户" value={market}>
          <option value="a_share">A 股</option>
          <option value="hong_kong">港股</option>
          <option value="united_states">美股</option>
        </select>
      </label>
      <label>
        初始本金
        <input
          type="number"
          min="1"
          step="0.01"
          value={initialCapital}
          onChange={(event) => setInitialCapital(event.target.value)}
        />
      </label>
      <label>
        最多持仓
        <select value={maxPositions} onChange={(event) => setMaxPositions(Number(event.target.value))}>
          {[1, 2, 3, 4, 5].map((value) => (
            <option value={value} key={value}>
              {value} 只
            </option>
          ))}
        </select>
      </label>
      <fieldset className="ai-strategy-selector">
        <legend>联合注入策略</legend>
        {availableStrategies.length ? (
          availableStrategies.map((strategy) => (
            <label className="check" key={strategy.strategy_id}>
              <input
                type="checkbox"
                checked={strategyIds.includes(strategy.strategy_id)}
                onChange={() => toggleStrategy(strategy.strategy_id)}
              />
              {strategy.name}（上限 {strategy.max_position_pct}%）
            </label>
          ))
        ) : (
          <small>当前市场暂无已启用策略，将使用内置风险预算。</small>
        )}
        <small>仅参考全部勾选策略；仓位上限取其中最严格的值。</small>
      </fieldset>
      <fieldset className="ai-discipline-control">
        <legend>本账户个人纪律（可选）</legend>
        {ruleError && <small>{ruleError}</small>}
        {rules
          .filter((rule) => rule.market === market)
          .map((rule) => (
            <label className="check" key={rule.discipline_id}>
              <input
                type="checkbox"
                checked={disciplineIds.includes(rule.discipline_id)}
                disabled={rule.status !== "active" && !disciplineIds.includes(rule.discipline_id)}
                onChange={() =>
                  setDisciplineIds(
                    disciplineIds.includes(rule.discipline_id)
                      ? disciplineIds.filter((id) => id !== rule.discipline_id)
                      : [...disciplineIds, rule.discipline_id],
                  )
                }
              />
              {rule.name} · {rule.symbol}
              {rule.status !== "active" ? "（未启用，请取消选择）" : ""}
            </label>
          ))}
        {disciplineIds
          .filter((id) => !rules.some((rule) => rule.discipline_id === id))
          .map((id) => (
            <label className="check" key={id}>
              <input
                type="checkbox"
                checked
                onChange={() => setDisciplineIds(disciplineIds.filter((item) => item !== id))}
              />
              已选纪律 {id.slice(0, 8)}（暂未加载或已删除，可取消）
            </label>
          ))}
        <small>
          仅本账户勾选的纪律参与买入和卖出判断；不勾选则按因子、策略与风险预算运行。纪律模板可共用，修改模板会影响选择它的账户；不同规则请新建不同模板。
        </small>
        <button type="button" className="secondary" onClick={onOpenDisciplines}>
          新建 / 编辑个人纪律
        </button>
      </fieldset>
    </div>
  );
}

// Remember navigation within this tab only. Never persist balances or identifiers to browser storage.
let lastAccount = "";

export function AiSimulationAccounts({
  strategies,
  onOpenDisciplines,
}: {
  strategies: Strategy[];
  onOpenDisciplines: () => void;
}) {
  const [accounts, setAccounts] = useState<AiSimulationAccount[]>([]);
  const [decision, setDecision] = useState<DecisionSettings>({use_llm: true, etf_scope: "watchlist"});
  const [accountType, setAccountType] = useState<"equity" | "etf">("equity");
  const [selected, setSelected] = useState(() => lastAccount);
  useEffect(() => {
    lastAccount = selected;
  }, [selected]);
  const [accountName, setAccountName] = useState("");
  const [copyCurrent, setCopyCurrent] = useState(false);
  function openCreate() {
    setAccountName("");
    setCopyCurrent(false);
    setDecision({use_llm: true, etf_scope: "watchlist"});
    setCreating(true);
  }
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [market, setMarket] = useState<AiSimulationMarket>("a_share");
  const [capital, setCapital] = useState("100000");
  async function reload() {
    setLoading(true);
    setError(null);
    try {
      const items = await fetchAiSimulationAccounts();
      setAccounts(items);
      setSelected((current) =>
        items.some((a) => a.portfolio_id === current) ? current : (items[0]?.portfolio_id ?? ""),
      );
    } catch (e) {
      setError(errorText(e, "账户列表读取失败"));
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => {
    void reload();
  }, []);
  async function create(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const item = copyCurrent && account
        ? await copySimulationAccount(account.portfolio_id, accountName.trim(), decision.use_llm)
        : await createAiSimulationAccount({
        account_name: accountName.trim(),
        market: accountType === "etf" ? "a_share" : market,
        use_llm: decision.use_llm,
        etf_scope: accountType === "etf" ? decision.etf_scope : "watchlist",
        account_type: accountType,
        initial_capital: capital,
        max_positions: 3,
        strategy_ids: [],
        discipline_ids: [],
      });
      setAccounts((items) => [...items, item]);
      setSelected(item.portfolio_id);
      setDecision({use_llm: true, etf_scope: "watchlist"});
      setCreating(false);
    } catch (e) {
      setError(errorText(e, "创建账户失败"));
    } finally {
      setBusy(false);
    }
  }
  const account = accounts.find((a) => a.portfolio_id === selected);
  async function removeAccount() {
    if (!account || busy) return;
    const id = account.portfolio_id;
    if (
      !window.confirm(
        `确认删除${accountLabel(account)}？\n该账户将归档并停止定时复核，持仓与交易历史保留但不再展示，不会卖出持仓或影响其他账户。`,
      )
    )
      return;
    setBusy(true);
    setError(null);
    try {
      await deleteAiSimulationAccount(id);
      const remaining = accounts.filter((item) => item.portfolio_id !== id);
      setAccounts(remaining);
      setSelected(remaining[0]?.portfolio_id ?? "");
    } catch (e) {
      setError(errorText(e, "删除账户失败"));
    } finally {
      setBusy(false);
    }
  }

  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (creating) dialog.current?.showModal();
  }, [creating]);
  const toolbar = (actions?: ReactNode, locked = false) => (
    <div className="trade-bar">
      <h1>AI 模拟选股与交易</h1>
      <div className="account-picker">
        <Wallet size={16} />
        <select
          aria-label="切换账户"
          disabled={busy || loading || locked}
          value={selected}
          onChange={(e) => {
            setSelected(e.target.value);
            setError(null);
          }}
        >
          <option value="" disabled>
            {loading ? "正在读取…" : "请选择账户"}
          </option>
          {accounts.map(a => (
            <option key={a.portfolio_id} value={a.portfolio_id}>
              {accountLabel(a)}
            </option>
          ))}
        </select>
        <ChevronDown size={15} />
      </div>
      <button
        className="secondary icon-action"
        disabled={busy || loading || locked}
        aria-label="新建账户"
        title="新建模拟账户"
        onClick={() => {
          setError(null);
          openCreate();
        }}
      >
        <Plus size={18} />
      </button>
      <button
        className="secondary icon-action"
        disabled={busy || loading || locked}
        aria-label="刷新账户"
        title="刷新账户列表"
        onClick={() => void reload()}
      >
        <RefreshCw size={15} className={loading ? "spin" : ""} />
      </button>
      {actions && <div className="trade-actions">{actions}</div>}
    </div>
  );
  return (
    <section className="trade-desk">
      {error && !creating && (
        <div className="notice" role="alert">
          {error}
        </div>
      )}
      {account ? (
        <AiSimulationWorkspace
          key={account.portfolio_id}
          account={account}
          accounts={accounts}
          updateAccount={patch => setAccounts(list => list.map(a => a.portfolio_id === account.portfolio_id ? {...a, ...patch} : a))}
          strategies={strategies}
          toolbar={toolbar}
          removing={busy}
          remove={removeAccount}
          onOpenDisciplines={onOpenDisciplines}
        />
      ) : (
        <>
          {toolbar()}
          <section className="desk-card onboarding">
            <Wallet size={35} />
            <h2>{loading ? "正在读取模拟账户…" : error ? "账户列表暂时不可用" : "创建第一个模拟账户"}</h2>
            {!loading &&
              (error ? (
                <button className="secondary" onClick={() => void reload()}>
                  重新读取
                </button>
              ) : (
                <>
                  <p>选择股票或场内 ETF，设置本金。各账户独立记录持仓、交易和收益。</p>
                  <button className="primary" onClick={openCreate}>
                    新建模拟账户
                  </button>
                </>
              ))}
          </section>
        </>
      )}
      {creating && (
        <dialog
          ref={dialog}
          className="panel create-account"
          aria-labelledby="create-title"
          onCancel={(event) => {
            if (busy) event.preventDefault();
            else {
              setError(null);
              setCreating(false);
            }
          }}
        >
          <div className="desk-head">
            <h2 id="create-title">新建模拟账户</h2>
            <button
              className="text-action"
              aria-label="取消"
              disabled={busy}
              onClick={() => {
                setError(null);
                setCreating(false);
              }}
            >
              <X size={18} />
            </button>
          </div>
          <form onSubmit={create}>
            <AccountNameField value={accountName} change={setAccountName} />
            {account && <label className="check">
              <input type="checkbox" checked={copyCurrent} onChange={e => {
                setCopyCurrent(e.target.checked);
                if (e.target.checked) setDecision({...decision, use_llm: !account.use_llm});
              }} />
              复制当前账户配置
            </label>}
            {copyCurrent && account ? <p>
              从「{accountLabel(account)}」复制本金 {normalizeEditableMoney(account.initial_capital)} {account.currency}、仓位上限、策略、个人纪律与筛选设置。新账户独立记账，不复制持仓和历史，持仓检验默认关闭。
            </p> : <>
            <label>
              账户类型
              <select
                value={accountType}
                onChange={(e) => {
                  setAccountType(e.target.value as "equity" | "etf");
                  if (e.target.value === "etf") setMarket("a_share");
                }}
              >
                <option value="equity">模拟股票账户</option>
                <option value="etf">模拟 ETF 账户</option>
              </select>
            </label>
            <label>
              市场
              <select
                disabled={accountType === "etf"}
                value={market}
                onChange={(e) => setMarket(e.target.value as AiSimulationMarket)}
              >
                {(["a_share", "hong_kong", "united_states"] as const).map((m) => (
                  <option key={m} value={m}>
                    {marketLabels[m]}
                  </option>
                ))}
              </select>
            </label>
            <label>
              初始本金
              <input
                required
                type="number"
                min="1"
                step="0.01"
                value={capital}
                onChange={(e) => setCapital(e.target.value)}
              />
            </label>
            </>}
            <p>
              创建时不会立即买卖。各账户独立保存本金、持仓和历史，按所属市场交易时段定时复核。创建后可设置策略、纪律与仓位上限。
            </p>
            <DecisionControls value={decision} onChange={setDecision} etf={!copyCurrent && accountType === "etf"} />
            {error && (
              <div role="alert" className="notice">
                {error}
              </div>
            )}
            <button className="primary" disabled={busy}>
              {busy ? "正在创建…" : "创建模拟账户"}
            </button>
          </form>
        </dialog>
      )}
    </section>
  );
}

function AiSimulationWorkspace({
  accounts,
  updateAccount,
  strategies,
  onOpenDisciplines,
  account,
  toolbar,
  removing,
  remove,
}: {
  strategies: Strategy[];
  onOpenDisciplines: () => void;
  account: AiSimulationAccount;
  accounts: AiSimulationAccount[];
  updateAccount: (patch: Partial<Pick<AiSimulationAccount, "account_name" | "use_llm">>) => void;
  toolbar: (actions?: ReactNode, locked?: boolean) => ReactNode;
  removing: boolean;
  remove: () => void;
}) {
  const market = account.market;
  const accountId = account.portfolio_id;
  const [initialCapital, setInitialCapital] = useState("100000");
  const [maxPositions, setMaxPositions] = useState(3);
  const [strategyIds, setStrategyIds] = useState<string[]>([]);
  const [disciplineIds, setDisciplineIds] = useState<string[]>([]);
  const [overview, setOverview] = useState<AiSimulationOverview | null>(null);
  const [runHistory, setRunHistory] = useState<AiSimulationRun[]>([]);
  const [runHistoryError, setRunHistoryError] = useState<string | null>(null);
  const [accountLoading, setAccountLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadVersion, setLoadVersion] = useState(0);
  const [view, setView] = useState<"account" | "settings">("account");
  const [message, setMessage] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [savingSettings, setSavingSettings] = useState(false);
  const [refreshingPrices, setRefreshingPrices] = useState(false);
  const closingView = useRef(false);
  const priceRequest = useRef(0);
  async function refreshPrices(closeOnly: boolean) {
    if (refreshingPrices) return;
    const requestId = ++priceRequest.current;
    setRefreshingPrices(true);
    setMessage(null);
    try {
      const result = await fetchAiSimulationOverview(market, closeOnly, accountId);
      if (requestId !== priceRequest.current) return;
      applyOverview(result);
      closingView.current = closeOnly;
      invalidateAiSimulationWorkspaceData(accountId);
      setMessage(
        closeOnly
          ? "已刷新最近可用收盘价，盈亏截至提示中的交易日；未执行模拟交易。"
          : "已刷新最新行情；未执行模拟交易。",
      );
    } catch (error) {
      if (requestId !== priceRequest.current) return;
      setMessage(errorText(error, "价格刷新失败，保留之前的估值。"));
    } finally {
      if (requestId === priceRequest.current) setRefreshingPrices(false);
    }
  }
  const payload = (): AiSimulationRunInput => ({
    portfolio_id: accountId,
    market,
    initial_capital: initialCapital,
    max_positions: maxPositions,
    strategy_ids: strategyIds,
    discipline_ids: disciplineIds,
  });
  const applyOverview = (result: AiSimulationOverview) => {
    setOverview(result);
    setInitialCapital(normalizeEditableMoney(result.initial_capital));
    setMaxPositions(result.max_positions);
    setStrategyIds(result.strategy_ids);
    setDisciplineIds(result.discipline_ids);
  };
  const syncVersion = useRef(0);
  const [syncing, setSyncing] = useState(false);
  async function refreshScheduledWorkspace() {
    if (syncing || running || refreshingPrices || view === "settings") return;
    const version = ++syncVersion.current;
    setSyncing(true);
    try {
      const [result, history] = await readWorkspace(market, accountId, closingView.current);
      if (version !== syncVersion.current) return;
      const errors: string[] = [];
      if (history.status === "fulfilled") {
        setRunHistory(history.value);
        if (result.status === "rejected")
          setOverview(
            (current) =>
              current && {
                ...current,
                decision_reports: history.value[0]?.decision_reports ?? current.decision_reports,
              },
          );
      } else errors.push(errorText(history.reason, "运行历史读取失败"));
      if (result.status === "fulfilled") {
        applyOverview(result.value);
        invalidateAiSimulationWorkspaceData(accountId);
      } else errors.push(errorText(result.reason, "账户估值同步失败，保留上次结果"));
      setRunHistoryError(errors.join(" · ") || null);
    } finally {
      if (version === syncVersion.current) setSyncing(false);
    }
  }
  useEffect(() => {
    let active = true;
    priceRequest.current++;
    closingView.current = false;
    setRefreshingPrices(false);
    setAccountLoading(true);
    setLoadError(null);
    setOverview(null);
    setRunHistory([]);
    setRunHistoryError(null);
    setMessage(null);
    setView("account");
    void loadAiSimulationWorkspaceData(market, accountId)
      .then((data) => {
        if (!active) return;
        if (data.overview) applyOverview(data.overview);
        setRunHistory(data.runs);
        setRunHistoryError(data.runHistoryError);
      })
      .catch((error) => {
        if (active) setLoadError(errorText(error, "AI 模拟账户读取失败"));
      })
      .finally(() => {
        if (active) setAccountLoading(false);
      });
    return () => {
      active = false;
      priceRequest.current++;
    };
  }, [market, loadVersion]);

  // Suspend polling during edits and mutations. Ignore any sync already in flight.
  useEffect(() => {
    if (view !== "account" || running || refreshingPrices || syncing || accountLoading || !overview) return;
    const timer = window.setInterval(() => void refreshScheduledWorkspace(), 60_000);
    return () => window.clearInterval(timer);
  }, [accountId, market, view, running, refreshingPrices, syncing, accountLoading, !!overview]);
  useEffect(() => {
    setSyncing(false);
    return () => {
      syncVersion.current++;
    };
  }, [view, running, refreshingPrices, accountId]);
  async function run() {
    if (running || savingSettings || refreshingPrices) return;
    setRunning(true);
    setMessage(null);
    try {
      const result = await runAiSimulation(payload());
      closingView.current = false;
      applyOverview(result);
      invalidateAiSimulationWorkspaceData(accountId);
      try {
        const runs = await fetchAiSimulationRuns(market, accountId);
        setRunHistory(runs);
        setRunHistoryError(null);
        aiSimulationCache.set(accountId, { overview: result, runs, runHistoryError: null, loadedAt: Date.now() });
      } catch (error) {
        setRunHistoryError(errorText(error, "运行记录暂未同步，保留上次记录"));
      }
      setMessage("本轮模拟已完成，选股结果与持仓已更新。");
    } catch (error) {
      setMessage(errorText(error, "AI 模拟选股失败"));
    } finally {
      setRunning(false);
    }
  }
  async function saveSettings() {
    setSavingSettings(true);
    setMessage(null);
    try {
      const result = await updateAiSimulationSettings(payload());
      closingView.current = false;
      applyOverview(result);
      aiSimulationCache.set(accountId, {
        overview: result,
        runs: runHistory,
        runHistoryError,
        loadedAt: Date.now(),
      });
      setView("account");
      setMessage("AI 模拟账户设置已同步；既有持仓和运行记录已保留，未执行新的模拟买入。");
    } catch (error) {
      setMessage(errorText(error, "AI 模拟账户更新失败"));
    } finally {
      setSavingSettings(false);
    }
  }
  const settings = (
    <>
      <fieldset className="account-fields" disabled={running || savingSettings}>
        <AiSimulationAccountSettings
          market={market}
          initialCapital={initialCapital}
          maxPositions={maxPositions}
          disciplineIds={disciplineIds}
          setDisciplineIds={setDisciplineIds}
          strategyIds={strategyIds}
          strategies={strategies}
          setInitialCapital={setInitialCapital}
          setMaxPositions={setMaxPositions}
          setStrategyIds={setStrategyIds}
          onOpenDisciplines={onOpenDisciplines}
        />
      </fieldset>
    </>
  );

  const locked = running || savingSettings || removing;
  const banner = message && (
    <p role="status" className="ai-simulation-message">
      {message}
    </p>
  );
  if (accountLoading)
    return (
      <>
        {toolbar()}
        <section className="desk-card desk-empty">正在读取持仓估值与最近运行记录…</section>
      </>
    );
  if (loadError)
    return (
      <>
        {toolbar()}
        <section className="panel ai-simulation-empty">
          <h3>AI 模拟账户暂时不可用</h3>
          <p>{loadError}</p>
          <button
            className="secondary"
            onClick={() => {
              invalidateAiSimulationWorkspaceData(accountId);
              setLoadVersion((v) => v + 1);
            }}
          >
            重新读取
          </button>
        </section>
      </>
    );
  if (overview === null || view === "settings")
    return (
      <>
        {toolbar(
          overview && (
            <button
              className="secondary"
              disabled={savingSettings || removing}
              onClick={() => {
                applyOverview(overview);
                setView("account");
                setMessage(null);
              }}
            >
              返回账户
            </button>
          ),
          locked || view === "settings",
        )}
        <RenameAccount account={account} updated={item => updateAccount({account_name: item.account_name})} />
        <AgentSettingsPanel onModeSaved={use_llm => updateAccount({use_llm})} key={accountId} accountId={accountId} isStock={account.account_type === "equity"} />
        <section className="panel account-editor">
          <h2>{overview ? "模拟账户设置" : "初始化模拟组合"}</h2>
          <p className="muted">
            本金、策略、纪律和持仓上限只影响当前账户。保存设置会保留交易历史，其他账户继续独立复核。
          </p>
          {running && <p role="status">模拟运行中，可随时关闭上方的持仓检验。请在本轮结束后修改账户参数。</p>}
          {settings}
          <div className="ai-simulation-actions">
            {overview ? (
              <button className="primary" onClick={() => void saveSettings()} disabled={locked}>
                {savingSettings ? "正在同步账户…" : "保存账户设置"}
              </button>
            ) : (
              <button className="primary" onClick={() => void run()} disabled={locked}>
                {running ? "AI 正在筛选与估值…" : "创建账户并执行首轮模拟"}
              </button>
            )}
          </div>
          {banner}
          <div className="archive-area">
            <small>删除后将归档此账户并停止定时复核，不执行卖出。</small>
            <button className="secondary" disabled={locked} onClick={remove}>
              <Trash2 size={14} />
              删除账户
            </button>
          </div>
        </section>
      </>
    );
  return (
    <>
      {toolbar(
        <>
          <button
            className="secondary"
            disabled={removing || refreshingPrices}
            onClick={() => {
              setMessage(null);
              setView("settings");
            }}
          >
            <Settings2 size={16} />
            账户设置
          </button>
          <button className="primary" disabled={locked || refreshingPrices} onClick={() => void run()}>
            {running ? (
              <>
                <RefreshCw size={15} className="spin" />
                模拟进行中…
              </>
            ) : (
              <>
                <Play size={15} fill="currentColor" />
                执行一轮模拟
              </>
            )}
          </button>
        </>,
        locked,
      )}
      {banner}
      <TradingDashboard
        comparison={<AccountComparison accounts={accounts} account={account} reviewId={runHistory[0]?.run_id} />}
        overview={overview}
        runs={runHistory}
        error={runHistoryError}
        closing={closingView.current}
        refreshing={refreshingPrices}
        running={running}
        refreshPrices={refreshPrices}
        syncing={syncing}
        refresh={refreshScheduledWorkspace}
      />
    </>
  );
}

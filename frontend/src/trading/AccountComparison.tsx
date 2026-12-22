import { useEffect, useState } from "react";
import { ArrowLeftRight, RefreshCw } from "lucide-react";
import {
  compareSimulationAccounts, renameSimulationAccount,
  type AiSimulationAccount, type AccountPerformance, type PerformancePair,
} from "../api";
import { amount, errorText, marketLabels, profitTone, shortDate, clock } from "../display";
import "./comparison.css";

type Account = AiSimulationAccount;
const mode = (item: Account) => item.use_llm ? "LLM 辅助" : "纯量化";
const title = (item: Account) => item.account_name ||
  (item.account_type === "etf" ? "ETF" : marketLabels[item.market]) + "账户";
export const accountLabel = (item: Account) =>
  title(item) + " · " + mode(item) + " · " + item.portfolio_id.slice(0, 6);

export function AccountNameField({ value, change }: {value: string; change: (s: string) => void}) {
  return <label>账户名称
    <input value={value} maxLength={32} placeholder="可选，最多 32 个字符"
      onChange={e => change(e.target.value)} />
  </label>;
}

export function RenameAccount({ account, updated }: { account: Account; updated: (a: Account) => void }) {
  const [name, setName] = useState(account.account_name);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  return <section className="panel account-name">
    <form onSubmit={async e => {
      e.preventDefault();
      if (busy || name.trim() === account.account_name) return;
      setBusy(true);
      try {
        const result = await renameSimulationAccount(account.portfolio_id, name.trim());
        updated(result);
        setName(result.account_name);
        setNotice("名称已保存");
      } catch (err) {
        setNotice(errorText(err, "名称保存失败"));
      } finally {setBusy(false);}
    }}>
      <AccountNameField value={name} change={s => { setName(s); setNotice(""); }} />
      <button className="secondary" disabled={busy || name.trim() === account.account_name}>保存名称</button>
      {notice && <span role="status">{notice}</span>}
    </form>
  </section>;
}

function percentage(value: number | null, signed = false) {
  return value == null ? "—" : amount(value, signed) + "%";
}

export function ComparisonRows({ accounts, rows }: {accounts: Account[]; rows: AccountPerformance[]}) {
  return <div className="pair-table">
    <div className="pair-fields">
      <span>账户 / 当前模式</span><span>收益率</span><span>建仓率</span><span>最大回撤</span>
    </div>
    {accounts.map(item => {
      const data = rows.find(row => row.portfolio_id === item.portfolio_id);
      if (!data) return null;
      const rate = data.return_percent;
      return <div className="pair-fields pair-row" key={item.portfolio_id}>
        <div className="pair-title">
          <strong title={accountLabel(item)}>{title(item)}</strong>
          <span className={item.use_llm ? "model" : "quant"}>{mode(item)}</span>
          <small>{item.portfolio_id.slice(0, 6)} · {data.last_valuation
            ? "估值 " + shortDate(data.last_valuation) + " " + clock(data.last_valuation)
            : data.last_review ? "暂无完整估值" : "等待首次复核"}</small>
        </div>
        <div><span>收益率</span>
          <b className={profitTone(rate == null ? null : String(rate))}>{percentage(rate, true)}</b>
          <small>起于 {new Date(data.start).toLocaleDateString("zh-CN")}</small>
        </div>
        <div><span>建仓率</span><b>{percentage(data.entry_percent)}</b>
          <small>{data.evaluated ? data.entries + " / " + data.evaluated + " 轮" : "暂无候选轮次"}</small>
        </div>
        <div><span>最大回撤</span><b>{percentage(data.max_drawdown_percent)}</b>
          <small>{data.valuations} 个估值点{data.missing_valuations > 0 && " · 跳过 " + data.missing_valuations}</small>
        </div>
      </div>;
    })}
  </div>;
}

export function AccountComparison({ account, accounts, reviewId }: {
  account: Account; accounts: Account[]; reviewId?: string;
}) {
  const peers = accounts.filter(a => a.portfolio_id !== account.portfolio_id &&
    a.market === account.market && a.account_type === account.account_type && a.currency === account.currency);
  const [choice, setChoice] = useState("");
  const peer = peers.find(a => a.portfolio_id === choice) ??
    peers.find(a => a.use_llm !== account.use_llm) ?? peers[0];
  const [period, setPeriod] = useState<keyof PerformancePair>("lifetime");
  const [data, setData] = useState<PerformancePair>();
  const [failed, setFailed] = useState(false);
  const [revision, setRevision] = useState(0);
  const first = account.portfolio_id;
  const second = peer?.portfolio_id;
  useEffect(() => {
    if (!second) return;
    let active = true;
    let timer: number;
    const load = async () => {
      try {
        const result = await compareSimulationAccounts(first, second);
        if (active) { setData(result); setFailed(false); }
      } catch { if (active) setFailed(true); }
      if (active) timer = window.setTimeout(load, 60000);
    };
    void load();
    return () => { active = false; window.clearTimeout(timer); };
  }, [first, second, reviewId, revision]);
  if (!peer) return null;
  const rows = data?.[period];
  const matches = rows?.[0]?.portfolio_id === first && rows?.[1]?.portfolio_id === second;
  return <section className="desk-card compare-accounts" aria-label="模拟账户对比">
    <div className="desk-head">
      <h2><ArrowLeftRight />账户表现对比</h2>
      {peers.length > 1 && <select aria-label="选择对比账户" value={second} onChange={e => setChoice(e.target.value)}>
        {peers.map(p => <option key={p.portfolio_id} value={p.portfolio_id}>{accountLabel(p)}</option>)}
      </select>}
      <div className="pair-period">
        <button type="button" aria-pressed={period === "lifetime"} onClick={() => setPeriod("lifetime")}>各自累计</button>
        <button type="button" aria-pressed={period === "common"} onClick={() => setPeriod("common")}>同期对比</button>
      </div>
      <button className="text-action" type="button" aria-label="刷新账户对比" onClick={() => setRevision(r => r + 1)}>
        <RefreshCw size={15} />
      </button>
    </div>
    {failed ? <p role="alert">对比数据暂时不可用，请刷新重试。</p> :
      matches ? <ComparisonRows accounts={[account, peer]} rows={rows} /> : <p>正在读取复核记录…</p>}
    <details>
      <summary>{period === "common" ? "从较晚开户时起，按各自最新完整复核估值对比" :
        "各账户起点不同，切换到同期对比可统一起点"} · 计算说明</summary>
      <p>累计收益率按最新完整复核的盈亏除以初始本金计算。同期对比以较晚开户时的本金或此前最近完整估值为基准，按区间收益连乘，扣除已记录的本金变动。</p>
      <p>建仓率为至少买入一次的轮数占有新候选的成功复核轮数的比例，包含手动和定时复核。多只买入只算一轮。</p>
      <p>最大回撤为从历史峰值到随后低点的最大跌幅。失败或部分估值缺失的轮次不计入权益曲线。旧账户缺少起始本金记录时，从首个完整估值点计算。样本不足显示“—”。</p>
      <p>模式标签表示当前设置，历史记录包含切换前的结果。对比只读已保存记录，盘中刷新报价不会改写历史。</p>
    </details>
  </section>;
}

import { DecisionControls, decisionReason } from "./trading/DecisionControls";
import { useEffect, useState } from "react";
import { AgentSettings, StockSelectionAudit, AgentAudit, EntryBudget, fetchAgentSettings, saveAgentSettings, fetchAgentAudits } from "./api";

const labels: Record<string,string> = {completed:"完成", failed:"失败", timeout:"超时", insufficient_evidence:"证据不足", disabled:"已关闭或配置变化", token_limit:"达到用量上限", round_limit:"达到轮数上限", repeat_limit:"重复查询受限", usage_unknown:"用量未报告", invalid_tool:"工具参数无效", buy:"买入", skip:"跳过", hold:"持有", reduce:"减仓", exit:"退出", wait:"暂缓", pending:"等待规则审核", approved:"规则审核通过", full_exit:"清仓", partial_exit:"减仓", intact:"假设成立", weakened:"假设削弱", invalidated:"假设失效", unverifiable:"无法验证", event_veracity:"事件可信度", earnings_persistence:"盈利持续性", thesis_resilience:"假设抗风险性", quote:"行情", financials:"财务", news:"新闻", capital_flow:"资金流", factors:"因子", technical:"技术指标", position:"持仓检验", critical:"关键风险", major:"重大风险", minor:"一般风险"};
Object.assign(labels, {running:"研究中", cancelled:"已取消", unavailable:"数据暂不可用"});
const label = (value: string) => labels[value] ?? value;

function BudgetDetail({ budget }: { budget: EntryBudget }) {
  const amount = (value: string) => Number(value).toLocaleString("zh-CN", {
    minimumFractionDigits: 2, maximumFractionDigits: 2,
  });
  return <div className="selection-detail">
    <strong>建仓预算 {amount(budget.base)} → {amount(budget.target)}</strong>
    <span>{budget.expected ? `适用因子可用 ${budget.observed}/${budget.expected} 项` : "没有适用的仓位因子"}
      {" · "}保留原预算的 {(Number(budget.multiplier) * 100).toFixed(2)}%</span>
  </div>;
}

function SelectionDetail({ data }: { data: StockSelectionAudit }) {
  const groups = Object.entries(data.groups);
  return <div className="selection-detail">
    <strong>行情第 {data.initial_rank} 名 → 复排第 {data.rank} 名</strong>
    {data.coverage && <small>{data.coverage}</small>}
    <span>可比样本 {data.sample_size} 只 · 行情分 {Number(data.initial_score).toFixed(1)} · 因子实际权重 {(Number(data.factor_weight) * 100).toFixed(1)}%</span>
    {groups.length > 0 ? <div className="ai-factor-context">
      {groups.map(([name, value]) => <span className="tag info" key={name}>{name} {Number(value).toFixed(1)}</span>)}
    </div> : <span>可比因子不足，沿用行情分后再考虑规模调整。</span>}
    <small>
      {!data.bars_through ? "收盘日未确认" : "日线截至 " + data.bars_through}
      {" · "}{data.size_percentile === null ? "规模数据不足" :
        `样本内市值第 ${Number(data.size_percentile).toFixed(1)} 百分位，扣 ${Number(data.size_penalty).toFixed(2)} 分`}
    </small>
  </div>;
}

export function AgentSettingsPanel({ accountId, isStock, onModeSaved }: {accountId: string; isStock: boolean; onModeSaved: (useLlm: boolean) => void}) {
  const [config, setConfig] = useState<AgentSettings | null>(null);
  const [generation, setGeneration] = useState(0);
  const [symbols, setSymbols] = useState("");
  const [audits, setAudits] = useState<AgentAudit[]>([]);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => { let active = true; Promise.all([fetchAgentSettings(accountId), fetchAgentAudits(accountId).catch(() => [])]).then(([c,a]) => {if(active){setConfig(c.settings);setGeneration(c.generation);setSymbols((c.settings.stock_symbols ?? []).join("，"));setAudits(a);}}).catch(() => {if(active)setMessage("决策设置暂不可用，请重新打开账户设置。");}); return () => {active=false;}; }, [accountId]);
  async function save(disable = false) {
    if (!config) return;
    if (isStock && !disable && (
      config.stock_factor_weight === "" || Number(config.stock_factor_weight) < 0 || Number(config.stock_factor_weight) > 1 ||
      config.small_cap_penalty === "" || Number(config.small_cap_penalty) < 0 || Number(config.small_cap_penalty) > 10 ||
      !Number.isInteger(config.stock_research_limit) || config.stock_research_limit < 1 || config.stock_research_limit > 10
    )) {
      setMessage("因子权重须在 0% 到 100% 之间，规模扣分须在 0 到 10 分之间，每轮研究 1 到 10 只股票。");
      return;
    }
    const selected = [...new Set(symbols.trim().toUpperCase().split(/[，,、；;\s]+/).filter(Boolean))];
    if (!disable && isStock && config.stock_scope === "custom" && (!selected.length || selected.length > 300)) {
      setMessage("指定股票池请填写 1 到 300 个本市场的股票代码。");
      return;
    }
    setBusy(true);
    try {
      const current = disable ? await fetchAgentSettings(accountId) : null;
      const next = current ? {...current.settings, position_enabled:false} : {
        ...config, stock_symbols: config.stock_scope === "custom" ? selected : config.stock_symbols,
      };
      const result = await saveAgentSettings(accountId, next, current?.generation ?? generation); setGeneration(result.generation); setConfig(result.settings); setSymbols(result.settings.stock_symbols.join("，"));
      onModeSaved(result.settings.use_llm);
      setMessage(disable ? "持仓检验已关闭，旧研究结果不再用于后续交易。" : "本账户决策设置已保存，下一轮复核将使用新设置。");
    } catch (e) {setMessage(e instanceof Error ? e.message : "保存失败");} finally {setBusy(false);}
  }
  if (!config) return <p>{message || "正在读取决策设置…"}</p>;
  const fields: Array<[keyof AgentSettings,string,number,number,number]> = [["workflow_weight","基础评分权重",0,1,.05],["research_weight","研究评分权重",0,1,.05],["entry_threshold","综合评分门槛",0,100,1],["holding_days","预期持有天数",1,3650,1],["max_price_move","研究期间允许价格偏移（0.02=2%）",0,.1,.005],["validity_seconds","研究与报价有效期（秒）",30,1800,30],["rounds","最多研究轮数",2,10,1],["tokens","每次研究 Token 预算",1000,20000,1000],["timeout_seconds","研究超时（秒）",5,90,5],["repeated_queries","相同查询最多次数",1,2,1]];
  return <section className="panel decision-editor">
    <h3>账户决策设置</h3>
    <DecisionControls value={config} etf={!isStock} onChange={value => {
      setConfig({...config, ...value, position_enabled: value.use_llm && config.position_enabled});
      setMessage("");
    }} />
    <small>仅影响当前账户的手动与定时复核。两种模式都执行纪律、报价、资金和仓位校验，评分不代表盈利概率。</small>
    <label>因子表决
      <select value={config.factor_policy} onChange={e => setConfig({...config, factor_policy: e.target.value as AgentSettings["factor_policy"]})}>
        <option value="votes">逐项表决</option>
        <option value="groups">同类因子分组表决（实验性）</option>
      </select>
      {config.factor_policy === "groups" && <small>同组内多数方向计一票，平票按中性处理。因子完整度仍按实际数据计算。</small>}
    </label>
    {config.use_llm && <label>每轮最多研究标的数
      <input type="number" min={1} max={10} step={1} value={config.stock_research_limit || ""}
        onChange={e => setConfig({...config, stock_research_limit: Number(e.target.value)})} />
    </label>}
    {isStock && <fieldset className="selection-settings">
      <legend>股票候选排序</legend>
      <div className="stock-scope">
        <label>选股范围
          <select value={config.stock_scope} onChange={e => setConfig({...config, stock_scope: e.target.value as AgentSettings["stock_scope"]})}>
            <option value="market">动态全市场</option>
            <option value="watchlist">仅我的自选股</option>
            <option value="custom">指定股票池</option>
          </select>
        </label>
        {config.stock_scope === "custom" && <label>股票代码（最多 300 只）
          <textarea value={symbols} rows={3} placeholder="输入本市场代码，以逗号、空格或换行分隔" onChange={e => setSymbols(e.target.value)} />
        </label>}
        <small>{config.stock_scope === "market"
          ? "从本市场有效快照筛选最多 300 只，盘中更新报价，入围前 30 只再按账户预算筛选，最多 10 只进入因子复排。"
          : "仅在所选范围内筛选本市场股票。名单为空或没有合格股票时不扩大范围。"}
          切换范围仅影响后续新买入，已有持仓继续复核。
        </small>
      </div>
      <div className="ai-simulation-controls">
        <label>因子权重上限（%）
          <input type="number" min={0} max={100} step={1} value={config.stock_factor_weight === "" ? "" : Number((Number(config.stock_factor_weight) * 100).toFixed(4))}
            onChange={e => setConfig({...config, stock_factor_weight: e.target.value === "" ? "" : String(Number(e.target.value) / 100)})} />
        </label>
        <label>小市值最多扣分
          <input type="number" min={0} max={10} step={0.5} value={config.small_cap_penalty}
            onChange={e => setConfig({...config, small_cap_penalty: e.target.value})} />
        </label>
      </div>
      <small>每个因子至少需要 5 只可比股票，少于 3 组时自动降低权重。规模扣分仅针对样本内市值最低的 20%，缺失时跳过。前两项都设为 0 可沿用行情排序。</small>
    </fieldset>}
    <p>支持因子不设最低数量。有逆风时，支持项须多于逆风项。中性项算可用，缺失项不算逆风。</p>
    <small>新建仓按适用因子的完整度保留原预算的 25% 至 100%。数据越少，预算越低。计入滑点和费用后买不起最小交易单位时跳过，不调整已有持仓。</small>
    {config.use_llm && <><label className="check"><input type="checkbox" checked={config.position_enabled} onChange={e=>setConfig({...config,position_enabled:e.target.checked})}/>启用持仓假设检验（保存后生效）</label>
    <button className="secondary" disabled={busy} onClick={()=>void save(true)}>立即关闭持仓检验</button></>}
    <div className="ai-simulation-controls">{fields.filter(([key]) => config.use_llm || ["entry_threshold","max_price_move","validity_seconds"].includes(key)).map(([key,title,min,max,step])=><label key={key}>{config.use_llm ? title : title.replace("综合评分", "基础评分").replace("研究期间","成交前").replace("研究与报价", "候选与报价")}<input type="number" min={min} max={max} step={step} value={String(config[key])} onChange={e=>setConfig({...config,[key]:typeof config[key]==="number"?Number(e.target.value):e.target.value})}/></label>)}</div>
    <button className="primary" disabled={busy} onClick={()=>void save()}>保存决策设置</button>{message&&<p role="status" className="notice">{message}</p>}
    <div className="panel-head"><h3>研究与规则审核记录</h3><button className="secondary" onClick={()=>fetchAgentAudits(accountId).then(setAudits).catch(()=>setMessage("研究记录读取失败"))}>刷新研究记录</button></div>
    {!audits.length&&<p>尚无研究记录；下一轮模拟会记录候选研究与规则审核结果。</p>}
    {audits.map(a=><details key={a.audit_id}><summary>{a.symbol} · {a.kind==="quant"?"纯量化审核":a.kind==="buy"?"买入研究":"持仓检验"} · {label(a.status)} · {label(a.rule_review.action)} · {new Date(a.created_at).toLocaleString()}</summary>
      <p>基础分 {a.rule_review.workflow_score??"—"} {a.kind !== "quant" && <> / 研究分 {a.rule_review.research_score??a.report?.score??"—"} / 综合分 {a.rule_review.combined_score??"—"} · 用量 {a.tokens}</>}</p>
      {a.rule_review.selection && <SelectionDetail data={a.rule_review.selection} />}
      {a.rule_review.entry_budget && <BudgetDetail budget={a.rule_review.entry_budget} />}
      {a.rule_review.blockers?.map((b,i)=><p key={i}>{decisionReason(b)}</p>)}
      {a.report&&<><p>买入假设：{a.report.thesis.text}</p><p>{label(a.report.thesis_state)} · 建议{label(a.report.recommendation)}</p>{Object.entries(a.report.dimensions).map(([key,d])=><p key={key}>{label(key)}：{d.score}，权重 {d.weight} · {d.text}</p>)}{a.report.support.map((s,i)=><p key={"s"+i}>支持：{s.text}</p>)}{a.report.opposition.map((s,i)=><p key={"o"+i}>反对：{s.text}</p>)}{a.report.risks.map((r,i)=><p key={"r"+i}>{label(r.severity)}：{r.text}<br/>原文依据：{r.source_quote}</p>)}{a.report.data_gaps.map((s,i)=><p key={"g"+i}>缺口：{s}</p>)}</>}
      {a.trace.length > 0 && <p>查询记录：{a.trace.map(t=>`${label(t.tool)}（${label(t.status)}，${new Date(t.started_at).toLocaleTimeString()}）`).join(" → ")}</p>}
    </details>)}
  </section>;
}

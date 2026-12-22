import type { DecisionSettings } from "../api";
import "./decision.css";

export function DecisionControls({ value, onChange, etf }: {
  value: DecisionSettings;
  onChange: (value: DecisionSettings) => void;
  etf: boolean;
}) {
  return <fieldset className="decision-controls">
    <legend>决策模式</legend>
    <div className="decision-options">
      {[true, false].map(enabled =>
        <label key={String(enabled)} className={value.use_llm === enabled ? "chosen" : ""}>
          <input type="radio" name="use_llm" checked={value.use_llm === enabled}
            onChange={() => onChange({ use_llm: enabled, etf_scope: value.etf_scope })} />
          <strong>{enabled ? "LLM 辅助" : "纯量化"}</strong>
          <small>{enabled ? "基础分与研究分加权，模型不可用时暂缓新买入。" :
            "按基础分与门槛决策，模拟交易全程不调用模型。"}</small>
        </label>)}
    </div>
    {etf && <label>场内 ETF 筛选范围
      <select value={value.etf_scope}
        onChange={e => onChange({use_llm: value.use_llm, etf_scope: e.target.value as DecisionSettings["etf_scope"]})}>
        <option value="watchlist">仅自选场内 ETF</option>
        <option value="market">动态全市场 ETF</option>
      </select>
      <small>{value.etf_scope === "market"
        ? "从境内场内 ETF 名单按成交额取前 300 只，核实报价后最多选出 10 只。"
        : "仅从自选跟踪中读取最近添加或更新的 50 只境内场内 ETF。"}</small>
    </label>}
  </fieldset>;
}

export function decisionReason(reason: string) {
  return reason.replace(/（[a-z_]+），暂缓新建仓/g, "，暂缓新建仓");
}

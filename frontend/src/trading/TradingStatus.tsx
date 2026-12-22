import { useEffect, useState } from "react";
import { ChevronRight } from "lucide-react";
import { fetchAgentSettings, type AiSimulationRun, type ModelHealth } from "../api";

const states = { unknown: "尚无请求", healthy: "最近请求成功", degraded: "请求异常", paused: "暂停调用", recovering: "等待下次请求验证" };
const modeName = { llm: "LLM 辅助", quant: "纯量化" };
type Status = Awaited<ReturnType<typeof fetchAgentSettings>>;

function ModelState({ health }: { health: ModelHealth }) {
  return <span className={"model-state " + health.state} title={health.checked_at
    ? "模拟研究服务最近请求 · " + new Date(health.checked_at).toLocaleString() : "服务启动后尚未发起模拟研究请求"}>
    {states[health.state]}
    {health.message && " · " + health.message}
    {health.retry_at && " · " + new Date(health.retry_at).toLocaleTimeString() + " 后按需重试"}
  </span>;
}

export function Funnel({ run }: { run: AiSimulationRun }) {
  const rows = run.decision_reports;
  const scope = run.notices.filter(n => /^(选股范围|选基范围|没有自选场内 ETF|公开 ETF 名单|有效报价覆盖|账户决策配置读取失败|持仓数已达到上限|可用现金不足)/.test(n));
  if (run.status === "failed") return <span>上轮失败，详见运行记录</span>;
  const mode = rows[0]?.mode;
  const known = mode && rows.every(r => r.mode === mode && r.stage);
  const steps: [string, number][] = [["评估", rows.length]];
  if (known) {
    const count = (...stages: string[]) => rows.filter(r => stages.includes(r.stage!)).length;
    steps.push(["通过初筛", count("limit", "quant", "research", "execution", "buy")]);
    if (mode === "llm") steps.push(["研究审核", count("research", "execution", "buy")]);
    steps.push(["成交复核", count("execution", "buy")]);
  }
  if (rows.length) steps.push(["建仓", rows.filter(r => r.decision === "buy").length]);
  return <>
    <div className="trade-funnel" aria-label="上轮选股进度">
      <span>上轮{mode ? " · " + modeName[mode] : ""}</span>
      {steps.map(([title, value], index) => <span key={title}>
        {index > 0 && <ChevronRight size={13} aria-hidden="true" />}
        {title} <b>{value}</b>
      </span>)}
    </div>
    {scope.length > 0 && <small>{scope.join(" ")}</small>}
  </>;
}

export function TradingStatus({ accountId, run }: {accountId: string; run?: AiSimulationRun}) {
  const [status, setStatus] = useState<Status | null>();
  useEffect(() => {
    let active = true;
    let timer: number;
    async function update() {
      try {
        const data = await fetchAgentSettings(accountId);
        if (active) setStatus(data);
      } catch {
        if (active) setStatus(null);
      }
      if (active) timer = window.setTimeout(update, 60000);
    }
    void update();
    return () => { active = false; window.clearTimeout(timer); };
  }, [accountId, run?.run_id]);
  return <section className="desk-card trade-status">
    <div className="current-mode">
      <span>当前决策</span>
      {status ? <>
        <strong>{status.settings.use_llm ? modeName.llm : modeName.quant}</strong>
        {status.settings.use_llm
          ? status.model_health && <ModelState health={status.model_health} />
          : <span>本账户模拟不调用模型</span>}
      </> : <span>{status === null ? "配置读取失败" : "读取中…"}</span>}
    </div>
    {run && <Funnel run={run} />}
  </section>;
}

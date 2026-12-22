import { ReactNode, useEffect, useState } from "react";
import {
  Bot,
  BookOpenText,
  ChartCandlestick,
  ChartPie,
  ChevronRight,
  FileScan,
  Menu,
  NotebookPen,
  Settings,
  ShieldCheck,
  SlidersHorizontal,
  Star,
  X,
} from "lucide-react";
import { checkBackend } from "./api";

const pages = [
  { id: "trading", group: "模拟交易", label: "AI 选股与交易", icon: Bot },
  { id: "positions", group: "模拟交易", label: "手动模拟持仓", icon: NotebookPen },
  { id: "dashboard", group: "行情研究", label: "市场总览", icon: ChartCandlestick },
  { id: "watchlist", group: "行情研究", label: "自选跟踪", icon: Star },
  { id: "funds", group: "行情研究", label: "基金 / ETF", icon: ChartPie },
  { id: "strategies", group: "策略管理", label: "个人策略", icon: SlidersHorizontal },
  { id: "disciplines", group: "策略管理", label: "个人纪律", icon: ShieldCheck },
  { id: "documents", group: "研究工具", label: "文档 / OCR", icon: FileScan },
  { id: "journal", group: "研究工具", label: "交易日志", icon: BookOpenText },
  { id: "settings", group: "", label: "系统设置", icon: Settings },
] as const;

function currentPage() {
  return pages.find((item) => item.id === window.location.hash.slice(1)) ?? pages[0];
}

export function useWorkspacePage() {
  const [page, setPage] = useState(currentPage);
  useEffect(() => {
    const navigate = () => {
      setPage(currentPage());
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", navigate);
    return () => window.removeEventListener("hashchange", navigate);
  }, []);
  useEffect(() => {
    document.title = page.label + " · 我的 AI 交易助手";
  }, [page]);
  return page;
}

function Connection() {
  const [status, setStatus] = useState<boolean | null>(null);
  useEffect(() => {
    let active = true;
    const update = () =>
      checkBackend().then((ok) => {
        if (active) setStatus(ok);
      });
    void update();
    const timer = window.setInterval(update, 60_000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);
  return (
    <div className="service-state" data-status={String(status)}>
      <i />
      {status === null ? "正在检查连接" : status ? "后端服务已连接" : "后端连接异常"}
    </div>
  );
}

export function Workspace({ active, children }: { active: (typeof pages)[number]; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    setOpen(false);
  }, [active]);
  return (
    <div className="app-frame">
      <aside
        className="rail"
        onKeyDown={(event) => {
          if (event.key === "Escape") setOpen(false);
        }}
      >
        <div className="rail-top">
          <a className="app-logo" href="#trading" onClick={() => setOpen(false)}>
            <img src="/mark.svg" width="34" height="34" alt="" />
            AI 交易助手
          </a>
          <button
            aria-label={open ? "收起导航" : "展开导航"}
            aria-expanded={open}
            aria-controls="app-navigation"
            onClick={() => setOpen(!open)}
          >
            {open ? <X /> : <Menu />}
          </button>
        </div>
        <nav id="app-navigation" aria-label="功能导航" className={open ? "opened" : ""}>
          {pages.map(({ icon: Icon, group, id, label }, index) => (
            <div key={id} className={group ? "rail-item" : "rail-footer"}>
              {group && pages[index - 1]?.group !== group && <div className="rail-group">{group}</div>}
              <a
                href={"#" + id}
                aria-current={id === active.id ? "page" : undefined}
                onClick={() => setOpen(false)}
              >
                <Icon size={18} />
                {label}
                {id === active.id && <ChevronRight className="current-arrow" size={15} />}
              </a>
            </div>
          ))}
          <Connection />
        </nav>
      </aside>
      <main className="workspace-body">
        {active.id !== "trading" && <h1>{active.label}</h1>}
        {children}
      </main>
    </div>
  );
}

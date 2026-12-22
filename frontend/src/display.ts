import type { Market } from "./api";

export const marketLabels: Record<Market, string> = {
  a_share: "A 股",
  hong_kong: "港股",
  united_states: "美股",
  fund: "场外基金",
};

export function errorText(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}

const uiValueLabels: Record<string, string> = {
  a_share: "A 股",
  hong_kong: "港股",
  united_states: "美股",
  equity: "股票",
  etf: "场内 ETF",
  fund: "场外基金",
  stock: "股票",
  bond: "债券",
  cash: "现金",
  other: "其他资产",
  partial: "部分数据可用",
  completed: "已完成",
  failed: "失败",
  pending: "等待中",
  neutral: "中性",
  bullish: "偏强",
  bearish: "偏弱",
  positive: "积极",
  negative: "消极",
  active: "启用",
  paused: "暂停",
  archived: "归档",
  draft: "草稿",
  hithink_finance_fund: "同花顺基金数据",
  hithink_finance_index: "同花顺指数数据",
  hithink_finance: "同花顺金融数据",
  "hithink_finance:cached": "同花顺金融数据（本地缓存）",
  "tushare:cached": "Tushare Pro（本地缓存）",
  tencent_public: "腾讯公开行情",
  tushare: "Tushare Pro",
  futu: "富途 OpenD",
  akshare: "AKShare",
  momentum_20d: "20 日动量",
  volatility_20d: "20 日波动率",
  short_reversal_5d: "5 日短期反转",
  rsi_14: "14 日 RSI",
  moving_average_trend: "均线趋势",
  relative_volume_20d: "相对成交量",
  earnings_yield: "盈利收益率",
  book_to_price: "账面市值比",
  return_on_equity: "净资产收益率",
  news_sentiment: "新闻情绪",
};

const uiValuePattern = new RegExp(
  Object.keys(uiValueLabels)
    .sort((left, right) => right.length - left.length)
    .map((value) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
    .join("|"),
  "g",
);

export function displayText(value: string) {
  return value.replace(uiValuePattern, (matched) => uiValueLabels[matched] ?? matched);
}

export function formatPortfolioMoney(value: string | null, currency: string, signed = false) {
  if (value === null) return "—";
  const number = Number(value);
  if (!Number.isFinite(number)) return value;
  const prefix = signed && number > 0 ? "+" : "";
  return `${prefix}${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 }).format(number)} ${currency}`;
}
export function formatPositionNumber(value: string) {
  const number = Number(value);
  return Number.isFinite(number)
    ? new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 4 }).format(number)
    : value;
}
export function formatPercentValue(value: string | null) {
  if (value === null) return "参考价不可用";
  const number = Number(value);
  return Number.isFinite(number) ? `${number > 0 ? "+" : ""}${number.toFixed(2)}%` : value;
}
export function profitTone(value: string | null) {
  return value !== null && Number(value) < 0
    ? "profit down"
    : value !== null && Number(value) > 0
      ? "profit up"
      : "";
}
export function formatPortfolioChange(value: string | null, currency: string, percent: string | null) {
  return `${formatPortfolioMoney(value, currency, true)} · ${formatPercentValue(percent)}`;
}

const decimal = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export function amount(value: number | string | null, signed = false) {
  if (value == null || String(value).trim() === "" || !Number.isFinite(Number(value))) return "—";
  return (signed && Number(value) > 0 ? "+" : "") + decimal.format(Number(value));
}

const two = (n: number) => String(n).padStart(2, "0");
export function clock(value: string, seconds = false) {
  const d = new Date(value);
  return [two(d.getHours()), two(d.getMinutes()), ...(seconds ? [two(d.getSeconds())] : [])].join(":");
}
export function shortDate(value: string) {
  const d = new Date(value);
  return two(d.getMonth() + 1) + "/" + two(d.getDate());
}

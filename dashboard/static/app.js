/* 期货量化策略监控 Dashboard — Frontend */

const $ = (id) => document.getElementById(id);
const ALL_CONTRACTS_TAB = "__all__";
const POSITION_STOP_SLUG = "position_stop_loss";
/** 全部合约板块展示顺序（与 config.yaml / sector_pulse 一致） */
const SECTOR_ORDER = [
  "黑色钢铁",
  "建材",
  "有色金属",
  "贵金属",
  "能源",
  "化工化纤",
  "油脂油料",
  "谷物",
  "软商品",
  "其他",
];

let pendingStopContract = null;
let pendingStopDirection = null;
let positionStopsList = [];
let focusedPositionSymbol = "";

let scanData = null;
let strategies = {};
let watchlist = [];
let watchlistSectorMap = {};
let currentTab = "";
let allContractsSort = { field: "change_pct", dir: "desc" };
let autoRefreshTimer = null;
let countdownTimer = null;
let secondsUntilRefresh = 60;
let isScanning = false;
let serverApiVersion = 0;
let paramsSlug = null;
let editorSlug = null;
let editorOriginalCode = "";
let editorDirty = false;
let pendingDeleteSlug = null;
let timelineData = null;
let recentTriggerModalBar = "1m";
let recentTriggerModalStrategy = "all";
let lastSeenSectorAlertIds = new Set();

const AUTO_REFRESH_SECONDS = 60;
const RECENT_ALERT_MS = 4 * 60 * 60 * 1000;
/** 近期触发保留：1 分钟=60 分钟；5/30 分钟=当前交易时段内 */
const RECENT_TRIGGER_1M_MS = 60 * 60 * 1000;
const RECENT_BAR_SUFFIX = { "1m": "_1m", "5m": "_5m", "30m": "_30m" };
const RECENT_BAR_LABELS = { all: "全部", "1m": "1分钟", "5m": "5分钟", "30m": "30分钟" };
const ALERT_REGISTRY_KEY = "futures_alert_registry";
const BADGE_CAP = 99;
const isFilePreview = window.location.protocol === "file:";

let tradingSessions = [];
let marketStatus = {
  trading_day: true,
  in_session: false,
  market_active: false,
  market_status: "",
};
const DEFAULT_TRADING_SESSIONS = [
  { id: "morning1", label: "上午一", start: "09:00", end: "10:15" },
  { id: "morning2", label: "上午二", start: "10:30", end: "11:30" },
  { id: "afternoon", label: "下午", start: "13:30", end: "15:00" },
  { id: "night", label: "夜盘", start: "21:00", end: "23:00" },
];

function hmToMinutes(hm) {
  const [h, m] = String(hm || "0:0").split(":").map((x) => parseInt(x, 10) || 0);
  return h * 60 + m;
}

/** 是否在 config.yaml 配置的任一交易时段内（上午/下午/夜盘） */
function isInTradingSession(now = new Date()) {
  const sessions = tradingSessions.length ? tradingSessions : DEFAULT_TRADING_SESSIONS;
  const mins = now.getHours() * 60 + now.getMinutes();
  return sessions.some((sess) => {
    const start = hmToMinutes(sess.start);
    const end = hmToMinutes(sess.end);
    if (start <= end) return mins >= start && mins <= end;
    return mins >= start || mins <= end;
  });
}

function tradingSessionHint() {
  const sessions = tradingSessions.length ? tradingSessions : DEFAULT_TRADING_SESSIONS;
  return sessions.map((s) => `${s.label || s.id} ${s.start}-${s.end}`).join("、");
}

function getCurrentSession(now = new Date()) {
  const sessions = tradingSessions.length ? tradingSessions : DEFAULT_TRADING_SESSIONS;
  const mins = now.getHours() * 60 + now.getMinutes();
  for (const sess of sessions) {
    const start = hmToMinutes(sess.start);
    const end = hmToMinutes(sess.end);
    if (start <= end) {
      if (mins >= start && mins <= end) return sess;
    } else if (mins >= start || mins <= end) {
      return sess;
    }
  }
  return null;
}

function getSessionEndTimestamp(now = new Date(), sess) {
  if (!sess) return now.getTime();
  const endMin = hmToMinutes(sess.end);
  const end = new Date(now);
  end.setHours(Math.floor(endMin / 60), endMin % 60, 59, 999);
  const startMin = hmToMinutes(sess.start);
  const nowMin = now.getHours() * 60 + now.getMinutes();
  if (startMin > endMin && nowMin >= startMin) {
    end.setDate(end.getDate() + 1);
  }
  return end.getTime();
}

function computeRetainUntil(slug, triggeredAt) {
  const suffix = getStrategyBarSuffix(slug);
  if (suffix === "_1m") return triggeredAt + RECENT_TRIGGER_1M_MS;
  if (suffix === "_5m" || suffix === "_30m") {
    return getTradingDayRetainEndTimestamp(new Date(triggeredAt));
  }
  return triggeredAt;
}

/** 5m/30m 触发保留至当日夜盘结束 23:00 */
function getTradingDayRetainEndTimestamp(dt) {
  const end = new Date(dt);
  end.setHours(23, 0, 59, 999);
  return end.getTime();
}

function getStrategyBarSeconds(slug) {
  const suffix = getStrategyBarSuffix(slug);
  if (suffix === "_1m") return 60;
  if (suffix === "_5m") return 300;
  if (suffix === "_30m") return 1800;
  return null;
}

function getSessionKeyForTime(dt) {
  const sess = getCurrentSession(dt);
  if (!sess) return null;
  return `${dt.toISOString().slice(0, 10)}:${sess.id || sess.start}`;
}

function getElapsedMinutesInSession(dt, sess = getCurrentSession(dt)) {
  if (!sess) return null;
  const startMin = hmToMinutes(sess.start);
  const endMin = hmToMinutes(sess.end);
  const nowMin = dt.getHours() * 60 + dt.getMinutes();
  if (startMin <= endMin) {
    if (nowMin < startMin || nowMin > endMin) return null;
    return nowMin - startMin;
  }
  if (nowMin >= startMin) return nowMin - startMin;
  if (nowMin <= endMin) return (24 * 60 - startMin) + nowMin;
  return null;
}

function parseBarDateTime(value) {
  if (!value) return null;
  const m = String(value).trim().match(/^(\d{4}-\d{2}-\d{2})\s+(\d{1,2}):(\d{2})/);
  if (!m) return null;
  const [, ymd, h, min] = m;
  const [y, mo, d] = ymd.split("-").map((x) => parseInt(x, 10));
  const dt = new Date(y, mo - 1, d, parseInt(h, 10), parseInt(min, 10), 0, 0);
  return Number.isNaN(dt.getTime()) ? null : dt;
}

/** K 线周期 token（对齐 Worker bar_close_key） */
function computeBarCycleToken(dt, barSeconds) {
  const sess = getCurrentSession(dt);
  if (!sess) return null;
  const sessKey = sess.id || sess.start;
  const elapsed = getElapsedMinutesInSession(dt, sess);
  if (elapsed == null || elapsed <= 0) return null;
  const barMin = barSeconds / 60;
  const barN = Math.floor(elapsed / barMin);
  if (barN <= 0) return null;
  return `${sessKey}:${barSeconds}s:${barN}`;
}

/** 当前时刻对应的「最新一根已收盘 K 线」周期 token */
function getLatestBarCycleToken(now = new Date(), barSeconds) {
  const sess = getCurrentSession(now);
  if (!sess) return null;
  const sessKey = sess.id || sess.start;
  const elapsed = getElapsedMinutesInSession(now, sess);
  if (elapsed == null || elapsed <= 0) return null;
  const barMin = barSeconds / 60;
  const barN = Math.floor(elapsed / barMin);
  if (barN <= 0) return null;
  return `${sessKey}:${barSeconds}s:${barN}`;
}

function barCycleTokenFromBarTime(barTimeStr, barSeconds) {
  const openDt = parseBarDateTime(barTimeStr);
  if (!openDt) return null;
  const closeDt = new Date(openDt.getTime() + barSeconds * 1000);
  return computeBarCycleToken(closeDt, barSeconds);
}

function resolveTriggerBarCycle(entry, signal, rowSlug) {
  if (entry?.triggerBarCycle) return entry.triggerBarCycle;
  const barSec = getStrategyBarSeconds(rowSlug);
  if (!barSec) return null;
  if (entry?.triggeredAt) {
    return computeBarCycleToken(new Date(entry.triggeredAt), barSec);
  }
  const barTime = entry?.snapshot?.details?.curr_bar_time || signal?.details?.curr_bar_time;
  if (barTime) return barCycleTokenFromBarTime(barTime, barSec);
  return null;
}

function isLatestBarCycleSignal(s, slug = currentTab, reg = loadAlertRegistry()) {
  const rowSlug = resolveSignalSlug(s, slug);
  if (!hasRetainPolicy(rowSlug)) return false;
  const barSec = getStrategyBarSeconds(rowSlug);
  if (!barSec) return false;
  const now = new Date();
  const entry = reg[alertRegistryKey(rowSlug, s.symbol)];
  if (entry?.triggeredAt) {
    const triggerDt = new Date(entry.triggeredAt);
    if (getSessionKeyForTime(triggerDt) !== getSessionKeyForTime(now)) return false;
  }
  const latestToken = getLatestBarCycleToken(now, barSec);
  const triggerToken = resolveTriggerBarCycle(entry, s, rowSlug);
  if (!latestToken || !triggerToken) return false;
  return latestToken === triggerToken;
}

/** 是否应运行自动刷新/视为开市（优先用 /api/health 交易日历，未加载时本地周末兜底） */
function isMarketActive(now = new Date()) {
  if (marketStatus.market_status) return Boolean(marketStatus.market_active);
  if (now.getDay() === 0 || now.getDay() === 6) return false;
  return isInTradingSession(now);
}

function marketIdleLabel() {
  if (marketStatus.market_status) return marketStatus.market_status;
  if (new Date().getDay() === 0 || new Date().getDay() === 6) return "周末休市";
  return "非交易时段";
}

const demoStrategies = {
  guillotine_beheading: {
    name: "断头铡刀",
    description: "30min 破位 + 15min 确认，优先捕捉空头延续信号",
  },
  guillotine_enhanced: {
    name: "增强断头铡刀",
    description: "加入 ATR、支撑位与量能过滤，降低假突破干扰",
  },
  sharp_drop_volume_1m: {
    name: "急跌放量·1分钟",
    description: "1 分钟 K 线：连续 2 根阴线 + 第二根放量 3 倍 + 实体击穿 MA30",
  },
  sharp_drop_volume_5m: {
    name: "急跌放量·5分钟",
    description: "5 分钟 K 线：连续 2 根阴线 + 第二根放量 3 倍 + 实体击穿 MA30",
  },
  sharp_drop_volume_30m: {
    name: "急跌放量·30分钟",
    description: "30 分钟 K 线：连续 2 根阴线 + 第二根放量 3 倍 + 实体击穿 MA30",
  },
};

function createDemoScanData() {
  const now = new Date().toISOString();
  return {
    ok: true,
    scan_time: now,
    watchlist_count: 52,
    triggered_count: 4,
    elapsed: 1.8,
    results: {
      guillotine_beheading: [
        {
          strategy_slug: "guillotine_beheading",
          contract_name: "螺纹主连",
          symbol: "SHFE.rb2610",
          direction: "做空",
          triggered: true,
          price: 3284,
          change_pct: -2.36,
          change_pct_basis: "昨结算",
          confidence: 4,
          scan_time: now,
          summary: "30min 跌破近端支撑，15min 反抽无力，成交量同步放大。",
          details: { "30min趋势": "空头排列", "15min确认": "跌破前低", "量比": "2.4x" },
        },
        {
          strategy_slug: "guillotine_beheading",
          contract_name: "热卷主连",
          symbol: "SHFE.hc2610",
          direction: "观望",
          triggered: false,
          price: 3412,
          change_pct: -0.68,
          change_pct_basis: "昨结算",
          confidence: 2,
          scan_time: now,
          summary: "价格接近关键支撑，尚未形成有效破位，建议等待确认。",
          details: { "支撑距离": "0.4%", "量能": "正常" },
        },
        {
          strategy_slug: "guillotine_beheading",
          contract_name: "沪金主连",
          symbol: "SHFE.au2608",
          direction: "观望",
          triggered: false,
          price: 563.18,
          change_pct: 0.21,
          change_pct_basis: "昨结算",
          confidence: 0,
          scan_time: now,
          summary: "趋势和量能均未达到策略条件。",
          details: { "状态": "未触发" },
        },
      ],
      guillotine_enhanced: [
        {
          strategy_slug: "guillotine_enhanced",
          contract_name: "焦煤主连",
          symbol: "DCE.jm2609",
          direction: "做空",
          triggered: true,
          price: 1126.5,
          change_pct: -1.54,
          change_pct_basis: "昨结算",
          confidence: 3,
          scan_time: now,
          summary: "ATR 扩张且跌破 20 根支撑，量能处于策略阈值区间。",
          details: { "ATR状态": "扩张", "支撑": "已跌破", "量比": "1.7x" },
        },
        {
          strategy_slug: "guillotine_enhanced",
          contract_name: "豆粕主连",
          symbol: "DCE.m2609",
          direction: "观望",
          triggered: false,
          price: 2878,
          change_pct: 0.06,
          confidence: 0,
          scan_time: now,
          summary: "波动不足，暂不满足增强策略过滤条件。",
          details: { "ATR状态": "收敛" },
        },
      ],
      sharp_drop_volume_1m: [
        {
          strategy_slug: "sharp_drop_volume_1m",
          contract_name: "沪银主连",
          symbol: "SHFE.ag2608",
          direction: "做空",
          triggered: true,
          price: 8236,
          change_pct: -1.12,
          change_pct_basis: "昨结算",
          confidence: 4,
          scan_time: now,
          summary: "[1min] 急跌放量: 连续2阴, 量比3.4x, 跌0.82%→1.05%, MA30第2根击穿",
          details: { 周期: "1min", 量比: "3.4x", "第1根跌幅": "-0.82%", "第2根跌幅": "-1.05%" },
        },
        {
          strategy_slug: "sharp_drop_volume_1m",
          contract_name: "原油主连",
          symbol: "INE.sc2607",
          direction: "观望",
          triggered: false,
          price: 612.4,
          change_pct: -0.12,
          confidence: 1,
          scan_time: now,
          summary: "[1min] 未触发(量比不足(1.8x<3x))",
          details: { 周期: "1min", 量比: "1.8x" },
        },
      ],
      sharp_drop_volume_5m: [
        {
          strategy_slug: "sharp_drop_volume_5m",
          contract_name: "焦煤主连",
          symbol: "DCE.jm2609",
          direction: "做空",
          triggered: true,
          price: 1126.5,
          change_pct: -1.54,
          change_pct_basis: "昨结算",
          confidence: 3,
          scan_time: now,
          summary: "[5min] 急跌放量: 连续2阴, 量比3.2x, 跌0.95%→1.21%, MA30第2根击穿",
          details: { 周期: "5min", 量比: "3.2x" },
        },
        {
          strategy_slug: "sharp_drop_volume_5m",
          contract_name: "螺纹主连",
          symbol: "SHFE.rb2610",
          direction: "观望",
          triggered: false,
          price: 3284,
          change_pct: -0.35,
          confidence: 0,
          scan_time: now,
          summary: "[5min] 未触发(非连续2根阴线)",
          details: { 周期: "5min" },
        },
      ],
      sharp_drop_volume_30m: [
        {
          strategy_slug: "sharp_drop_volume_30m",
          contract_name: "铁矿石主连",
          symbol: "DCE.i2609",
          direction: "做空",
          triggered: true,
          price: 756.5,
          change_pct: -2.08,
          change_pct_basis: "昨结算",
          confidence: 4,
          scan_time: now,
          summary: "[30min] 急跌放量: 连续2阴, 量比3.6x, 跌1.12%→1.85%, MA30两根均击穿",
          details: { 周期: "30min", 量比: "3.6x" },
        },
        {
          strategy_slug: "sharp_drop_volume_30m",
          contract_name: "豆粕主连",
          symbol: "DCE.m2609",
          direction: "观望",
          triggered: false,
          price: 2878,
          change_pct: 0.06,
          confidence: 0,
          scan_time: now,
          summary: "[30min] 未触发(未实体击穿MA30)",
          details: { 周期: "30min" },
        },
      ],
    },
  };
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function formatPct(v) {
  if (v == null) return "—";
  const n = Number(v);
  if (Number.isNaN(n)) return "—";
  return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
}

/** 从信号 details 或 summary 文本解析量比 */
function resolveVolRatio(signal) {
  const raw = signal?.details?.vol_ratio;
  if (raw != null && raw !== "") {
    const n = Number(raw);
    if (Number.isFinite(n) && n > 0) return n;
  }
  const m = String(signal?.summary || "").match(/量比([\d.]+)x/i);
  if (m) {
    const n = parseFloat(m[1]);
    if (Number.isFinite(n) && n > 0) return n;
  }
  return null;
}

function volRatioHighlightTier(ratio) {
  if (ratio == null || !Number.isFinite(ratio)) return null;
  if (ratio >= 10) return "extreme";
  if (ratio >= 5) return "high";
  return null;
}

function formatSummaryWithVolRatioHighlight(summary, volRatio) {
  const text = summary || "—";
  const tier = volRatioHighlightTier(volRatio);
  if (!tier) return escapeHtml(text);
  const raw = String(text);
  if (!/量比[\d.]+x/i.test(raw)) return escapeHtml(text);
  const escaped = escapeHtml(text);
  const badgeCls = tier === "extreme" ? "vol-ratio-extreme" : "vol-ratio-high";
  const mark = tier === "extreme" ? "★★ " : "★ ";
  return escaped.replace(/量比[\d.]+x/i, (match) =>
    `<span class="vol-ratio-em ${badgeCls}">${mark}${match}</span>`,
  );
}

function summaryCellRender(signal, baseClass = "summary-cell") {
  const ratio = resolveVolRatio(signal);
  const tier = volRatioHighlightTier(ratio);
  let cls = baseClass;
  if (tier === "extreme") cls += " vol-ratio-cell-extreme";
  else if (tier === "high") cls += " vol-ratio-cell-high";
  return {
    class: cls,
    html: formatSummaryWithVolRatioHighlight(signal?.summary, ratio),
  };
}

function safeVal(v, decimals = 2) {
  if (v == null || v === "") return "—";
  const n = Number(v);
  if (Number.isNaN(n)) return "—";
  return n.toFixed(decimals);
}

function quoteDirection(changePct) {
  if (changePct == null || changePct === "") return "flat";
  const n = Number(changePct);
  if (Number.isNaN(n) || n === 0) return "flat";
  return n > 0 ? "up" : "down";
}

function quoteChangeClass(changePct) {
  const dir = quoteDirection(changePct);
  if (dir === "up") return "market-up";
  if (dir === "down") return "market-down";
  return "market-flat";
}

/** 自触发价至现价的策略收益率（做多：涨为正；做空：跌为正） */
function computeTriggerReturnPct(direction, triggerPrice, currentPrice) {
  const trig = Number(triggerPrice);
  const curr = Number(currentPrice);
  if (!Number.isFinite(trig) || trig === 0 || !Number.isFinite(curr)) return null;
  if (isShortDirection(direction)) return ((trig - curr) / trig) * 100;
  if (isLongDirection(direction)) return ((curr - trig) / trig) * 100;
  return null;
}

/** 策略收益率着色：正收益红字，亏损绿字（与行情涨红跌绿一致） */
function formatReturnPctSpan(pct) {
  if (pct == null || Number.isNaN(Number(pct))) return null;
  const v = Number(pct);
  const text = `${v >= 0 ? "+" : ""}${v.toFixed(2)}%`;
  const cls = v >= 0 ? "trigger-ret-profit" : "trigger-ret-loss";
  return `<span class="${cls}">${text}</span>`;
}

function formatTriggerReturnHtml(direction, triggerPrice, currentPrice) {
  const pct = computeTriggerReturnPct(direction, triggerPrice, currentPrice);
  const inner = formatReturnPctSpan(pct);
  if (!inner) return `<td class="trigger-ret-na">—</td>`;
  const tdCls = Number(pct) >= 0 ? "trigger-ret-profit" : "trigger-ret-loss";
  return `<td class="${tdCls}">${inner}</td>`;
}

function quoteRowClass(changePct) {
  const dir = quoteDirection(changePct);
  if (dir === "up") return "quote-row-up";
  if (dir === "down") return "quote-row-down";
  return "";
}

function sortIndicator(field) {
  if (allContractsSort.field !== field) return "";
  return allContractsSort.dir === "asc" ? "↑" : "↓";
}

function rebuildWatchlistSectorMap() {
  watchlistSectorMap = {};
  for (const item of watchlist) {
    const sym = item?.symbol;
    if (!sym) continue;
    const sector = (item.sector || "").trim();
    watchlistSectorMap[sym] = sector || "其他";
  }
}

function resolveContractSector(symbol) {
  if (!symbol) return "其他";
  return watchlistSectorMap[symbol] || "其他";
}

function groupContractsBySector(contracts) {
  const buckets = new Map();
  for (const c of contracts) {
    const sector = c.sector || "其他";
    if (!buckets.has(sector)) buckets.set(sector, []);
    buckets.get(sector).push(c);
  }
  const order = [...SECTOR_ORDER];
  for (const sector of buckets.keys()) {
    if (!order.includes(sector)) order.push(sector);
  }
  return order
    .filter((sector) => buckets.has(sector))
    .map((sector) => ({
      sector,
      contracts: sortAllContracts(buckets.get(sector)),
    }));
}

function sectorGroupStats(contracts) {
  const up = contracts.filter((c) => quoteDirection(c.change_pct) === "up").length;
  const down = contracts.filter((c) => quoteDirection(c.change_pct) === "down").length;
  return { up, down };
}

function renderAllContractTableRow(c) {
  const basisHint = c.change_pct_basis ? ` (${c.change_pct_basis})` : "";
  const chgClass = quoteChangeClass(c.change_pct);
  const rowClass = quoteRowClass(c.change_pct);
  return `<tr class="${rowClass} context-target" data-symbol="${escapeHtml(c.symbol || "")}">
      <td><strong>${escapeHtml(c.contract_name || c.symbol || "—")}</strong></td>
      <td><span class="symbol-sub inline-symbol">${escapeHtml(c.symbol || "")}</span></td>
      <td class="${chgClass}">${escapeHtml(safeVal(c.price))}</td>
      <td class="${chgClass}">${escapeHtml(formatPct(c.change_pct) + (c.change_pct != null ? basisHint : ""))}</td>
    </tr>`;
}

function renderAllContractMobileCard(c) {
  const basisHint = c.change_pct_basis ? ` (${c.change_pct_basis})` : "";
  const chgClass = quoteChangeClass(c.change_pct);
  const rowClass = quoteRowClass(c.change_pct);
  return `<article class="signal-card market-card ${rowClass} context-target" data-symbol="${escapeHtml(c.symbol || "")}">
      <div class="signal-card-head">
        <div class="signal-card-title">
          <strong>${escapeHtml(c.contract_name || c.symbol || "—")}</strong>
          <span class="symbol-sub">${escapeHtml(c.symbol || "")}</span>
        </div>
        <strong class="${chgClass}">${escapeHtml(formatPct(c.change_pct) + (c.change_pct != null ? basisHint : ""))}</strong>
      </div>
      <div class="signal-card-grid market-card-grid">
        <div><span>最新价</span><strong class="${chgClass}">${escapeHtml(safeVal(c.price))}</strong></div>
      </div>
    </article>`;
}

function collectAllContracts() {
  const map = new Map();

  if (scanData?.results) {
    for (const signals of Object.values(scanData.results)) {
      for (const s of signals) {
        const sym = s.symbol;
        if (!sym) continue;
        const existing = map.get(sym);
        if (!existing || (s.price != null && existing.price == null)) {
          map.set(sym, {
            contract_name: s.contract_name || existing?.contract_name || sym,
            symbol: sym,
            sector: resolveContractSector(sym),
            price: s.price ?? existing?.price ?? null,
            change_pct: s.change_pct ?? existing?.change_pct ?? null,
            change_pct_basis: s.change_pct_basis ?? existing?.change_pct_basis ?? null,
          });
        } else if (existing && !existing.sector) {
          existing.sector = resolveContractSector(sym);
        }
      }
    }
  }

  for (const item of watchlist) {
    const sym = item.symbol;
    if (!sym || map.has(sym)) continue;
    map.set(sym, {
      contract_name: item.name || sym,
      symbol: sym,
      sector: resolveContractSector(sym),
      price: null,
      change_pct: null,
      change_pct_basis: null,
    });
  }

  return [...map.values()];
}

function sortAllContracts(list) {
  const { field, dir } = allContractsSort;
  const factor = dir === "asc" ? 1 : -1;

  return [...list].sort((a, b) => {
    if (field === "contract_name") {
      const nameA = (a.contract_name || a.symbol || "").toLowerCase();
      const nameB = (b.contract_name || b.symbol || "").toLowerCase();
      return nameA.localeCompare(nameB, "zh-CN") * factor;
    }

    const va = a[field];
    const vb = b[field];
    const na = va == null || va === "" ? null : Number(va);
    const nb = vb == null || vb === "" ? null : Number(vb);

    if (na == null && nb == null) return 0;
    if (na == null) return 1;
    if (nb == null) return -1;
    if (na === nb) {
      return (a.contract_name || a.symbol || "").localeCompare(b.contract_name || b.symbol || "", "zh-CN");
    }
    return (na - nb) * factor;
  });
}

function tag(text, cls = "tag-gray") {
  return `<span class="tag ${cls}">${escapeHtml(text)}</span>`;
}

/** 方向色：做多红、做空绿（与涨红跌绿行情色一致） */
function normalizeDirection(direction) {
  if (direction === "long" || direction === "做多") return "做多";
  if (direction === "short" || direction === "做空") return "做空";
  return direction || "";
}

function isLongDirection(direction) {
  return normalizeDirection(direction) === "做多";
}

function isShortDirection(direction) {
  return normalizeDirection(direction) === "做空";
}

function signalState(s) {
  if (s?.triggered) return "triggered";
  return "idle";
}

function isAlertState(state) {
  return state === "triggered";
}

function getStrategyBarSuffix(slug) {
  const s = String(slug || "");
  if (s.endsWith("_30m")) return "_30m";
  if (s.endsWith("_5m")) return "_5m";
  if (s.endsWith("_1m")) return "_1m";
  return null;
}

/** Tab 排序：下跌一组 / 上涨一组，组内 1→5→30 分钟 */
function strategyDirectionSortOrder(slug) {
  const s = String(slug || "");
  if (s.startsWith("fall_")) return 1;
  if (s.startsWith("rise_")) return 2;
  return 99;
}

function strategyBarSortOrder(slug) {
  const suffix = getStrategyBarSuffix(slug);
  if (suffix === "_1m") return 1;
  if (suffix === "_5m") return 2;
  if (suffix === "_30m") return 3;
  return 99;
}

function compareStrategyTabOrder(a, b) {
  const dirDiff = strategyDirectionSortOrder(a) - strategyDirectionSortOrder(b);
  if (dirDiff !== 0) return dirDiff;
  const periodDiff = strategyBarSortOrder(a) - strategyBarSortOrder(b);
  if (periodDiff !== 0) return periodDiff;
  return a.localeCompare(b, "zh-CN");
}

function hasRetainPolicy(slug) {
  return getStrategyBarSuffix(slug) !== null;
}

function parseRegistryKey(key) {
  const i = String(key).indexOf(":");
  if (i <= 0) return { slug: key, symbol: "" };
  return { slug: key.slice(0, i), symbol: key.slice(i + 1) };
}

function copySignalSnapshot(s) {
  const st = signalState(s);
  return {
    strategy_slug: s.strategy_slug,
    strategy_name: s.strategy_name,
    symbol: s.symbol,
    contract_name: s.contract_name,
    triggered: st === "triggered",
    direction: s.direction,
    summary: s.summary,
    confidence: s.confidence,
    details: s.details ? { ...s.details } : {},
    price: s.price,
    change_pct: s.change_pct,
    change_pct_basis: s.change_pct_basis,
    scan_time: s.scan_time,
  };
}

function isRetainingTrigger(key, reg = loadAlertRegistry()) {
  const entry = reg[key];
  if (!entry?.retainUntil || !entry?.triggeredAt) return false;
  const { slug } = parseRegistryKey(key);
  if (!hasRetainPolicy(slug)) return false;
  return Date.now() <= entry.retainUntil;
}

/** 是否在触发后的保留窗口内（含仍满足触发条件的实时信号） */
function isInRetainWindow(slug, symbol, reg = loadAlertRegistry()) {
  if (!symbol || !hasRetainPolicy(slug)) return false;
  return isRetainingTrigger(alertRegistryKey(slug, symbol), reg);
}

/** 条件已消退、仅展示快照的保留信号 */
function isGhostRetain(s, slug = currentTab, reg = loadAlertRegistry()) {
  if (!s?.symbol || s.triggered) return false;
  return isInRetainWindow(slug, s.symbol, reg);
}

/** 当前行是否应出现在「保留中」列表 */
function isRetainingDisplay(s, slug = currentTab, reg = loadAlertRegistry()) {
  if (!s?.symbol) return false;
  return isInRetainWindow(slug, s.symbol, reg);
}

function getDisplaySignal(s, slug, reg = loadAlertRegistry()) {
  const key = alertRegistryKey(slug, s.symbol);
  const entry = reg[key];
  if (!hasRetainPolicy(slug) || !isInRetainWindow(slug, s.symbol, reg)) {
    return s;
  }
  const alertState = entry?.state || signalState(s);
  if (alertState === "triggered" && entry?.snapshot && !s.triggered) {
    return {
      ...entry.snapshot,
      triggered: alertState === "triggered",
      _retaining: true,
      _alertState: alertState,
      _retainUntil: entry.retainUntil,
      price: s.price ?? entry.snapshot.price,
      change_pct: s.change_pct ?? entry.snapshot.change_pct,
      change_pct_basis: s.change_pct_basis ?? entry.snapshot.change_pct_basis,
    };
  }
  return {
    ...s,
    _retaining: true,
    _alertState: alertState,
    _retainUntil: entry?.retainUntil,
  };
}

function effectiveSignalState(s, slug, reg = loadAlertRegistry()) {
  if (s?._alertState) return s._alertState;
  const key = alertRegistryKey(slug, s?.symbol);
  const entry = reg[key];
  if (s?._retaining && entry?.state) return entry.state;
  if (isRetainingTrigger(key, reg) && entry?.state) return entry.state;
  return signalState(s);
}

function loadAlertRegistry() {
  try {
    let raw = localStorage.getItem(ALERT_REGISTRY_KEY);
    if (!raw) raw = sessionStorage.getItem(ALERT_REGISTRY_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function saveAlertRegistry(reg) {
  try {
    localStorage.setItem(ALERT_REGISTRY_KEY, JSON.stringify(reg));
    sessionStorage.removeItem(ALERT_REGISTRY_KEY);
  } catch {
    /* ignore quota errors */
  }
}

function parseSignalTriggeredAt(slug, symbol, signal, fallback = Date.now()) {
  const barSec = getStrategyBarSeconds(slug);
  if (barSec >= 300) {
    const barTime = signal?.details?.curr_bar_time;
    const openDt = parseBarDateTime(barTime);
    if (openDt) return openDt.getTime() + barSec * 1000;
  }
  if (signal?.scan_time && scanData?.scan_time) {
    const parts = String(signal.scan_time).split(":").map((x) => parseInt(x, 10) || 0);
    const [h, m, sec] = parts;
    const base = new Date(scanData.scan_time);
    if (!Number.isNaN(base.getTime())) {
      const ts = new Date(
        base.getFullYear(),
        base.getMonth(),
        base.getDate(),
        h,
        m,
        sec || 0,
      ).getTime();
      if (!Number.isNaN(ts)) return ts;
    }
  }
  return fallback;
}

/** 5m/30m 策略：信号对应当前时段最新一根已收盘 K 线（排除陈旧缓存） */
function isBarCloseTriggerEligible(slug, signal) {
  const suffix = getStrategyBarSuffix(slug);
  if (suffix !== "_5m" && suffix !== "_30m") return true;
  if (signal?.details?.scan_mode === "session_open") return false;
  const barSec = getStrategyBarSeconds(slug);
  const latestToken = getLatestBarCycleToken(new Date(), barSec);
  if (!latestToken) return false;
  const tokenFromDetails = signal?.details?.bar_cycle_token;
  if (tokenFromDetails) {
    return String(tokenFromDetails) === latestToken;
  }
  const barToken = barCycleTokenFromBarTime(signal?.details?.curr_bar_time, barSec);
  if (!barToken) return false;
  return barToken === latestToken;
}

function isWithinTriggerRetainWindow(slug, symbol, signal, ts, reg = loadAlertRegistry()) {
  if (isRetainingTrigger(alertRegistryKey(slug, symbol), reg)) return true;
  if (!ts) return false;
  return Date.now() <= computeRetainUntil(slug, ts);
}

function sortSignalsByRecency(rows, slug, reg = loadAlertRegistry()) {
  return [...rows].sort((a, b) => compareSignalsByRecency(a, b, slug, reg));
}

/** 策略 Tab 列表：时间线保留期内全部触发 + 当前最新 K 线实时信号 */
function collectDisplayTriggersForSlug(slug, reg = loadAlertRegistry()) {
  if (!hasRetainPolicy(slug)) return [];
  const rows = [];
  const seen = new Set();

  collectTimelineRowsForSlug(slug).forEach((s) => {
    const key = `tl:${s._timelineEventId}`;
    if (seen.has(key)) return;
    seen.add(key);
    rows.push(overlayLiveQuote(slug, s));
  });

  Object.keys(reg).forEach((key) => {
    const { slug: regSlug, symbol } = parseRegistryKey(key);
    if (regSlug !== slug || !symbol) return;
    if (!isRetainingTrigger(key, reg)) return;
    const entry = reg[key];
    if (entry.state === "watch") return;
    if (entry.state === "triggered" && hasTimelineTriggerForSymbol(slug, symbol)) return;
    const dedupe = `reg:${entry.state}:${symbol}`;
    if (seen.has(dedupe)) return;
    const row = buildDisplayRowFromRegistry(slug, symbol, reg);
    if (!row) return;
    seen.add(dedupe);
    rows.push(row);
  });

  (scanData?.results?.[slug] || []).forEach((s) => {
    if (!s?.symbol) return;
    if (!s.triggered) return;
    if (!isBarCloseTriggerEligible(slug, s)) return;
    const ts = parseSignalTriggeredAt(slug, s.symbol, s);
    if (!isWithinTriggerRetainWindow(slug, s.symbol, s, ts, reg)) return;
    const dedupe = `live:${symbolStateKey(s, slug)}:${s.symbol}`;
    if (seen.has(dedupe)) return;
    seen.add(dedupe);
    rows.push({
      ...getDisplaySignal(s, slug, reg),
      strategy_slug: slug,
      _listSlug: slug,
    });
  });

  return sortSignalsByRecency(rows, slug, reg);
}

function symbolStateKey(s, slug, reg = loadAlertRegistry()) {
  return effectiveSignalState(s, slug, reg);
}

function assignTriggerTiming(reg, key, slug, signal, ts) {
  const barSec = getStrategyBarSeconds(slug);
  reg[key].triggeredAt = ts;
  reg[key].retainUntil = computeRetainUntil(slug, ts);
  if (barSec) {
    reg[key].triggerBarCycle =
      computeBarCycleToken(new Date(ts), barSec) ||
      barCycleTokenFromBarTime(signal?.details?.curr_bar_time, barSec);
  }
}

function assignRegistryAlert(reg, key, slug, s, prev, now, alertState) {
  const barCloseEligible = isBarCloseTriggerEligible(slug, s);
  const expired = !prev?.retainUntil || now > prev.retainUntil;
  const risingEdge = !prev || prev.state !== alertState || expired;
  if (risingEdge && barCloseEligible) {
    assignTriggerTiming(reg, key, slug, s, parseSignalTriggeredAt(slug, s.symbol, s, now));
    if (s.price != null && Number.isFinite(Number(s.price))) {
      reg[key].triggerPrice = Number(s.price);
    }
  } else if (!reg[key].triggeredAt || !reg[key].retainUntil) {
    if (barCloseEligible) {
      assignTriggerTiming(reg, key, slug, s, parseSignalTriggeredAt(slug, s.symbol, s, now));
      if (reg[key].triggerPrice == null && s.price != null && Number.isFinite(Number(s.price))) {
        reg[key].triggerPrice = Number(s.price);
      }
    }
  } else if (!reg[key].triggerBarCycle) {
    const barSec = getStrategyBarSeconds(slug);
    if (barSec) {
      reg[key].triggerBarCycle =
        computeBarCycleToken(new Date(reg[key].triggeredAt), barSec) ||
        barCycleTokenFromBarTime(s?.details?.curr_bar_time, barSec);
    }
  }
  if (barCloseEligible || reg[key]?.triggeredAt) {
    reg[key].snapshot = copySignalSnapshot(s);
    reg[key].state = alertState;
  }
}

function syncAlertRegistry(data) {
  const reg = loadAlertRegistry();
  Object.keys(reg).forEach((key) => {
    if (reg[key]?.state === "watch") delete reg[key];
  });
  mergeTimelineIntoRegistry(reg);
  const now = Date.now();
  const activeKeys = new Set();

  // 保留策略变更后，按 triggeredAt 重算 retainUntil
  Object.keys(reg).forEach((key) => {
    const { slug } = parseRegistryKey(key);
    const entry = reg[key];
    if (!entry?.triggeredAt) return;
    const suffix = getStrategyBarSuffix(slug);
    if (suffix !== "_1m" && suffix !== "_5m" && suffix !== "_30m") return;
    const expectedUntil = computeRetainUntil(slug, entry.triggeredAt);
    if (!entry.retainUntil || entry.retainUntil < expectedUntil) {
      entry.retainUntil = expectedUntil;
    }
  });

  Object.entries(data?.results || {}).forEach(([slug, signals]) => {
    (signals || []).forEach((s) => {
      if (!s?.symbol) return;
      const key = alertRegistryKey(slug, s.symbol);
      const state = signalState(s);
      const inWindow = isInRetainWindow(slug, s.symbol, reg);

      if (state !== "idle") {
        activeKeys.add(key);
        const prev = reg[key];
        const retaining = Boolean(
          prev &&
            hasRetainPolicy(slug) &&
            prev.triggeredAt &&
            prev.retainUntil &&
            now <= prev.retainUntil,
        );

        if (!prev) {
          reg[key] = { state, firstSeen: now, lastSeen: now };
        } else if (!retaining) {
          reg[key].lastSeen = now;
          if (prev.state !== state) {
            reg[key].state = state;
            reg[key].firstSeen = now;
          }
        } else {
          reg[key].lastSeen = now;
        }

        if (isAlertState(state) && hasRetainPolicy(slug)) {
          assignRegistryAlert(reg, key, slug, s, prev, now, state);
        }
      } else if (inWindow) {
        activeKeys.add(key);
        if (!reg[key]?.triggerBarCycle && reg[key]?.triggeredAt) {
          const barSec = getStrategyBarSeconds(slug);
          if (barSec) {
            reg[key].triggerBarCycle =
              computeBarCycleToken(new Date(reg[key].triggeredAt), barSec) ||
              barCycleTokenFromBarTime(reg[key]?.snapshot?.details?.curr_bar_time, barSec);
          }
        }
      }

      if (hasRetainPolicy(slug) && isInRetainWindow(slug, s.symbol, reg)) {
        activeKeys.add(key);
        const rk = alertRegistryKey(slug, s.symbol);
        if (!reg[rk]?.triggerBarCycle && reg[rk]?.triggeredAt) {
          const barSec = getStrategyBarSeconds(slug);
          if (barSec) {
            reg[rk].triggerBarCycle =
              computeBarCycleToken(new Date(reg[rk].triggeredAt), barSec) ||
              barCycleTokenFromBarTime(reg[rk]?.snapshot?.details?.curr_bar_time, barSec);
          }
        }
      }
    });
  });

  Object.keys(reg).forEach((key) => {
    if (isRetainingTrigger(key, reg)) {
      activeKeys.add(key);
    }
  });

  Object.keys(reg).forEach((key) => {
    if (activeKeys.has(key)) return;
    delete reg[key];
  });

  saveAlertRegistry(reg);
  return reg;
}

function alertRegistryKey(slug, symbol) {
  return `${slug}:${symbol}`;
}

function isRecentAlert(key, reg = loadAlertRegistry(), slug = "") {
  const entry = reg[key];
  if (!entry?.firstSeen) return false;
  const resolvedSlug = slug || parseRegistryKey(key).slug;
  if (isRetainingTrigger(key, reg)) return true;
  return Date.now() - entry.firstSeen <= RECENT_ALERT_MS;
}

/** 提醒时间：优先用登记首次出现时刻，否则回退到信号/扫描时间 */
function resolveAlertFirstSeen(slug, symbol, signal, reg = loadAlertRegistry()) {
  if (signal?._triggeredAt) return signal._triggeredAt;
  const entry = reg[alertRegistryKey(slug, symbol)];
  if (entry?.triggeredAt) return entry.triggeredAt;
  if (entry?.firstSeen) return entry.firstSeen;
  if (signal?.scan_time) {
    const parts = String(signal.scan_time).split(":").map((x) => parseInt(x, 10) || 0);
    const [h, m, s] = parts;
    const base = scanData?.scan_time ? new Date(scanData.scan_time) : new Date();
    if (!Number.isNaN(base.getTime())) {
      return new Date(
        base.getFullYear(),
        base.getMonth(),
        base.getDate(),
        h,
        m,
        s,
      ).getTime();
    }
  }
  return parseScanTimestamp(scanData?.scan_time);
}

function formatSignalAlertTime(slug, symbol, signal, reg = loadAlertRegistry()) {
  return formatAlertTime(resolveAlertFirstSeen(slug, symbol, signal, reg));
}

function formatBadgeCount(count) {
  return count > BADGE_CAP ? `${BADGE_CAP}+` : String(count);
}

function formatAlertTime(ts) {
  if (!ts) return "—";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function parseScanTimestamp(scanTime) {
  if (!scanTime) return Date.now();
  const d = new Date(scanTime);
  return Number.isNaN(d.getTime()) ? Date.now() : d.getTime();
}

/** 触发事件时间戳（DB / 时间线格式：YYYY-MM-DD HH:MM:SS） */
function parseEventTimestamp(tsStr) {
  if (!tsStr) return null;
  const normalized = String(tsStr).trim().replace(" ", "T");
  const d = new Date(normalized);
  return Number.isNaN(d.getTime()) ? null : d.getTime();
}

/** 事件是否仍在该策略的保留窗口内（1m=60分钟；5m/30m=当日23:00） */
function isEventWithinRetainWindow(slug, eventTs) {
  if (!eventTs || !hasRetainPolicy(slug)) return false;
  const suffix = getStrategyBarSuffix(slug);
  const now = Date.now();
  if (suffix === "_1m") return now - eventTs <= RECENT_TRIGGER_1M_MS;
  if (suffix === "_5m" || suffix === "_30m") return now <= computeRetainUntil(slug, eventTs);
  return false;
}

function signalTriggeredAtMs(s, slug, reg) {
  if (s?._triggeredAt) return s._triggeredAt;
  const key = alertRegistryKey(slug, s?.symbol);
  const entry = reg[key];
  if (entry?.triggeredAt) return entry.triggeredAt;
  return parseSignalTriggeredAt(slug, s?.symbol, s);
}

function overlayLiveQuote(slug, row) {
  const raw = (scanData?.results?.[slug] || []).find((s) => s.symbol === row.symbol);
  if (!raw) return row;
  return {
    ...row,
    price: raw.price ?? row.price,
    change_pct: raw.change_pct ?? row.change_pct,
    change_pct_basis: raw.change_pct_basis ?? row.change_pct_basis,
  };
}

function timelineEventToSignalRow(ev, slug) {
  const ts = parseEventTimestamp(ev.ts);
  return {
    strategy_slug: slug,
    strategy_name: ev.strategy_name || slug,
    symbol: ev.symbol,
    contract_name: ev.contract_name || ev.symbol,
    triggered: true,
    scan_time: ev.time || "",
    direction: ev.direction || "观望",
    summary: ev.summary || "",
    confidence: ev.confidence ?? 0,
    details: ev.details ? { ...ev.details } : {},
    price: ev.trigger_price ?? null,
    change_pct: ev.change_pct ?? null,
    change_pct_basis: ev.change_pct_basis ?? null,
    _listSlug: slug,
    _timelineEventId: ev.id,
    _triggeredAt: ts,
  };
}

/** 时间线中某策略在保留期内的全部触发（1m=60分钟；5m/30m=全天至23:00） */
function collectTimelineRowsForSlug(slug) {
  if (!timelineData?.enabled || !slug) return [];
  return (timelineData.events || [])
    .filter((ev) => {
      if (ev.strategy_slug !== slug) return false;
      const ts = parseEventTimestamp(ev.ts);
      return ts && isEventWithinRetainWindow(slug, ts);
    })
    .map((ev) => timelineEventToSignalRow(ev, slug));
}

function collectTimelineRowsForSuffix(suffix) {
  if (!timelineData?.enabled || !suffix) return [];
  return (timelineData.events || [])
    .filter((ev) => {
      const slug = ev.strategy_slug;
      if (!slug?.endsWith(suffix)) return false;
      const ts = parseEventTimestamp(ev.ts);
      return ts && isEventWithinRetainWindow(slug, ts);
    })
    .map((ev) => timelineEventToSignalRow(ev, ev.strategy_slug));
}

function hasTimelineTriggerForSymbol(slug, symbol) {
  if (!timelineData?.enabled || !symbol) return false;
  return (timelineData.events || []).some(
    (ev) => ev.strategy_slug === slug && ev.symbol === symbol,
  );
}

function buildDisplayRowFromRegistry(slug, symbol, reg = loadAlertRegistry()) {
  const key = alertRegistryKey(slug, symbol);
  const entry = reg[key];
  if (!entry || entry.state === "watch" || !isRetainingTrigger(key, reg)) return null;
  const raw = (scanData?.results?.[slug] || []).find((s) => s.symbol === symbol);
  if (raw) {
    return {
      ...getDisplaySignal(raw, slug, reg),
      strategy_slug: slug,
      _listSlug: slug,
    };
  }
  if (!entry.snapshot) return null;
  return {
    ...entry.snapshot,
    triggered: entry.state === "triggered",
    strategy_slug: slug,
    _listSlug: slug,
    _retaining: true,
    _alertState: entry.state,
    _retainUntil: entry.retainUntil,
    _triggeredAt: entry.triggeredAt,
  };
}

/**
 * 从今日触发时间线回填 alertRegistry（打开浏览器时恢复保留期内信号）。
 * 1m=近60分钟；5m/30m=当日23:00前。每品种登记最近一次触发（供报价/徽章兜底）。
 */
function hydrateAlertRegistryFromTimeline(reg, events) {
  if (!events?.length) return false;
  const now = Date.now();
  let changed = false;

  const sorted = [...events].sort(
    (a, b) => (parseEventTimestamp(a.ts) || 0) - (parseEventTimestamp(b.ts) || 0),
  );

  sorted.forEach((ev) => {
    const slug = ev.strategy_slug;
    const symbol = ev.symbol;
    if (!slug || !symbol || !hasRetainPolicy(slug)) return;

    const ts = parseEventTimestamp(ev.ts);
    if (!ts || !isEventWithinRetainWindow(slug, ts)) return;

    const key = alertRegistryKey(slug, symbol);
    const prev = reg[key];
    if (prev?.triggeredAt && ts < prev.triggeredAt) return;

    const snapshot = {
      strategy_slug: slug,
      strategy_name: ev.strategy_name || slug,
      symbol,
      contract_name: ev.contract_name || symbol,
      triggered: true,
      direction: ev.direction || "观望",
      summary: ev.summary || "",
      confidence: ev.confidence ?? 0,
      details: ev.details ? { ...ev.details } : {},
      price: ev.trigger_price ?? null,
      change_pct: ev.change_pct ?? null,
      change_pct_basis: ev.change_pct_basis ?? null,
      scan_time: ev.time || "",
    };

    const entry = {
      state: "triggered",
      firstSeen: prev?.firstSeen || ts,
      lastSeen: now,
      triggeredAt: ts,
      retainUntil: computeRetainUntil(slug, ts),
      snapshot,
    };

    const barSec = getStrategyBarSeconds(slug);
    if (barSec) {
      entry.triggerBarCycle =
        ev.details?.bar_cycle_token ||
        computeBarCycleToken(new Date(ts), barSec) ||
        barCycleTokenFromBarTime(ev.details?.curr_bar_time, barSec);
    }

    reg[key] = entry;
    changed = true;
  });

  return changed;
}

function mergeTimelineIntoRegistry(reg = loadAlertRegistry()) {
  if (!timelineData?.enabled) return reg;
  if (hydrateAlertRegistryFromTimeline(reg, timelineData.events || [])) {
    saveAlertRegistry(reg);
  }
  return reg;
}

function refreshTriggerDisplayFromRegistry() {
  if (!scanData || isFilePreview) return;
  updateOverviewCounts(loadAlertRegistry());
  renderRecentTriggerRow();
  renderSectorPulseRow();
  updateSectorPulseCount();
  renderSignals(currentTab);
  updateTabBadges();
}

function isSectorAlertWithinRetainWindow(alert) {
  const ts = parseEventTimestamp(alert?.scan_time || alert?.window_end || alert?.bar_time);
  if (!ts) return true;
  return Date.now() <= getTradingDayRetainEndTimestamp(new Date(ts));
}

function getSectorAlertsRecent() {
  const raw = Array.isArray(scanData?.sector_alerts_recent) ? scanData.sector_alerts_recent : [];
  return raw.filter(isSectorAlertWithinRetainWindow);
}

function updateSectorPulseCount() {
  const el = $("sectorPulseCount");
  if (!el) return;
  const n = getSectorAlertsRecent().length;
  el.textContent = String(n);
  el.classList.toggle("signal-badge", n > 0);
}

function formatSectorPulseWindow(alert) {
  if (alert.window_start && alert.window_end) {
    const s = alert.window_start.split(" ")[1] || alert.window_start;
    const e = alert.window_end.split(" ")[1] || alert.window_end;
    return `${s}–${e}`;
  }
  return (alert.bar_time || alert.scan_time || "").split(" ")[1] || "";
}

function formatSectorPulseCardTitle(alert) {
  const dir = alert.direction === "rise" ? "↑" : "↓";
  const time = formatSectorPulseWindow(alert);
  return `${alert.sector} ${dir} ${alert.triggered_count}/${alert.total_count}${time ? ` · ${time}` : ""}`;
}

function renderSectorPulseRow() {
  const host = $("sectorPulseRow");
  if (!host) return;
  const alerts = [...getSectorAlertsRecent()].sort((a, b) => {
    const ta = parseEventTimestamp(a.scan_time || a.bar_time) || 0;
    const tb = parseEventTimestamp(b.scan_time || b.bar_time) || 0;
    return tb - ta;
  });
  if (!alerts.length) {
    host.innerHTML = `
      <span class="sector-pulse-label">板块异动</span>
      <span class="sector-pulse-empty">每10分钟检测 · 窗口内≥40%同向放量 · 列表保留全天至23:00</span>
    `;
    return;
  }
  const cards = alerts.slice(0, 12).map((a) => {
    const cls = a.direction === "rise" ? "rise" : "fall";
    const meta = `均量比 ${a.avg_vol_ratio || "—"}x`;
    return `<button type="button" class="sector-pulse-card ${cls}" data-alert-id="${escapeHtml(a.id)}" title="${escapeHtml(a.label || "")}">${escapeHtml(formatSectorPulseCardTitle(a))}<span class="sector-pulse-meta">${escapeHtml(meta)}</span></button>`;
  }).join("");
  const more = alerts.length > 12
    ? `<button type="button" class="sector-pulse-card" data-alert-id="" title="查看全部">+${alerts.length - 12} 更多</button>`
    : "";
  host.innerHTML = `
    <span class="sector-pulse-label">板块异动</span>
    ${cards}${more}
  `;
  host.querySelectorAll(".sector-pulse-card").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = btn.dataset.alertId;
      openSectorPulseModal(id || null);
    });
  });
}

function notifyNewSectorAlerts(newAlerts) {
  const list = Array.isArray(newAlerts) ? newAlerts : [];
  list.forEach((a) => {
    if (!a?.id || lastSeenSectorAlertIds.has(a.id)) return;
    lastSeenSectorAlertIds.add(a.id);
    const dirLabel = a.direction === "rise" ? "集体上涨放量" : "集体下跌放量";
    showToast(
      `【板块】${a.sector} ${a.triggered_count}/${a.total_count} ${dirLabel}`,
      a.direction === "rise" ? "error" : "success",
    );
  });
}

function openSectorPulseModal(alertId = null) {
  const overlay = $("sectorPulseOverlay");
  if (!overlay) return;
  overlay.style.display = "flex";
  renderSectorPulseModalContent(alertId);
}

function closeSectorPulseModal() {
  const overlay = $("sectorPulseOverlay");
  if (overlay) overlay.style.display = "none";
}

function renderSectorPulseModalContent(alertId = null) {
  const alerts = [...getSectorAlertsRecent()].sort((a, b) => {
    const ta = parseEventTimestamp(a.scan_time || a.bar_time) || 0;
    const tb = parseEventTimestamp(b.scan_time || b.bar_time) || 0;
    return tb - ta;
  });
  const focus = alertId ? alerts.find((a) => a.id === alertId) : alerts[0];
  $("sectorPulseModalTitle").textContent = focus
    ? `板块异动 · ${focus.sector}`
    : `板块异动（${alerts.length}）`;

  const body = $("sectorPulseModalBody");
  if (!alerts.length) {
    body.innerHTML = `<div class="empty-state"><strong>暂无板块异动</strong><span>每 10 分钟汇总一次：过去 10 分钟内同一板块 ≥40% 品种出现 1m 同向放量即提醒；记录保留至当日 23:00</span></div>`;
    return;
  }

  const listHtml = alerts.map((a) => {
    const active = focus && a.id === focus.id ? " signal-latest-bar" : "";
    const dirCls = a.direction === "rise" ? "tag-red" : "tag-green";
    const contracts = (a.contracts || []).map((c) =>
      `<li>${escapeHtml(c.contract_name || c.symbol)} · 量比 ${escapeHtml(String(c.vol_ratio ?? "—"))}x</li>`,
    ).join("");
    return `
      <div class="sector-pulse-detail${active}" data-alert-id="${escapeHtml(a.id)}">
        <div class="sector-pulse-detail-head">
          <strong>${escapeHtml(a.sector)}</strong>
          ${tag(a.direction_label || (a.direction === "rise" ? "做多" : "做空"), dirCls)}
          <span class="meta-text">${escapeHtml(a.window_start && a.window_end ? `${formatSectorPulseWindow(a)} 窗口` : (a.bar_time || a.scan_time || ""))}</span>
        </div>
        <p>${escapeHtml(a.label || "")}：${a.triggered_count}/${a.total_count}（10分钟内需≥${a.required_count}）· 均量比 ${a.avg_vol_ratio || "—"}x</p>
        <ul class="sector-pulse-contracts">${contracts || "<li>—</li>"}</ul>
      </div>
    `;
  }).join("");

  body.innerHTML = `<div class="recent-trigger-modal-scroll">${listHtml}</div>`;
}

function recentAlertSignals(signals, slug, reg = loadAlertRegistry()) {
  return signals
    .map((s) => getDisplaySignal(s, slug, reg))
    .filter((s) => {
      if (effectiveSignalState(s, slug, reg) !== "triggered") return false;
      return isRecentAlert(alertRegistryKey(slug, s.symbol), reg, slug);
    });
}

function countLiveTriggered(signals) {
  return (signals || []).filter((s) => Boolean(s?.triggered)).length;
}

function countRecentTriggerByBar(barKey, reg = loadAlertRegistry()) {
  return collectRecentTriggerRows(barKey, reg).filter((s) => {
    const slug = s._listSlug || s.strategy_slug;
    const st = effectiveSignalState(s, slug, reg);
    return st === "triggered" || Boolean(s._timelineEventId);
  }).length;
}

function collectRecentTriggerByBar(barKey, reg = loadAlertRegistry()) {
  const suffix = RECENT_BAR_SUFFIX[barKey];
  if (!suffix) return [];
  const rows = [];
  const seen = new Set();

  collectTimelineRowsForSuffix(suffix).forEach((s) => {
    const key = `tl:${s._timelineEventId}`;
    if (seen.has(key)) return;
    seen.add(key);
    rows.push(overlayLiveQuote(s._listSlug || s.strategy_slug, s));
  });

  Object.keys(reg).forEach((key) => {
    const { slug, symbol } = parseRegistryKey(key);
    if (!slug.endsWith(suffix) || !symbol) return;
    if (!isRetainingTrigger(key, reg)) return;
    if (reg[key]?.state === "triggered" && hasTimelineTriggerForSymbol(slug, symbol)) return;
    const dedupe = `reg:${slug}:${symbol}`;
    if (seen.has(dedupe)) return;
    const row = buildDisplayRowFromRegistry(slug, symbol, reg);
    if (!row) return;
    seen.add(dedupe);
    rows.push(row);
  });

  return rows.sort((a, b) => signalTriggeredAtMs(b, b._listSlug || b.strategy_slug, reg)
    - signalTriggeredAtMs(a, a._listSlug || a.strategy_slug, reg));
}

function collectAllRecentTriggers(reg = loadAlertRegistry()) {
  const rows = [];
  const seen = new Set();
  Object.keys(RECENT_BAR_SUFFIX).forEach((barKey) => {
    collectRecentTriggerByBar(barKey, reg).forEach((s) => {
      const rowKey = `${s._listSlug || s.strategy_slug}:${s.symbol}`;
      if (seen.has(rowKey)) return;
      seen.add(rowKey);
      rows.push(s);
    });
  });
  return rows.sort((a, b) => {
    const keyA = alertRegistryKey(a._listSlug || a.strategy_slug, a.symbol);
    const keyB = alertRegistryKey(b._listSlug || b.strategy_slug, b.symbol);
    const timeA = reg[keyA]?.triggeredAt || reg[keyA]?.firstSeen || 0;
    const timeB = reg[keyB]?.triggeredAt || reg[keyB]?.firstSeen || 0;
    return timeB - timeA;
  });
}

function collectRecentTriggerRows(barKey, reg = loadAlertRegistry()) {
  if (barKey === "all") return collectAllRecentTriggers(reg);
  return collectRecentTriggerByBar(barKey, reg);
}

/** 单策略保留窗口内：时间线全部触发（与周期横栏逻辑一致） */
function collectRecentTriggerForSlug(slug, reg = loadAlertRegistry()) {
  if (!hasRetainPolicy(slug)) return [];
  const rows = [];
  const seen = new Set();

  collectTimelineRowsForSlug(slug).forEach((s) => {
    const key = `tl:${s._timelineEventId}`;
    if (seen.has(key)) return;
    seen.add(key);
    rows.push(overlayLiveQuote(slug, s));
  });

  Object.keys(reg).forEach((key) => {
    const { slug: regSlug, symbol } = parseRegistryKey(key);
    if (regSlug !== slug || !symbol) return;
    if (!isRetainingTrigger(key, reg)) return;
    if (reg[key]?.state === "triggered" && hasTimelineTriggerForSymbol(slug, symbol)) return;
    const dedupe = `reg:${symbol}`;
    if (seen.has(dedupe)) return;
    const row = buildDisplayRowFromRegistry(slug, symbol, reg);
    if (!row) return;
    seen.add(dedupe);
    rows.push(row);
  });

  return rows.sort((a, b) => signalTriggeredAtMs(b, slug, reg) - signalTriggeredAtMs(a, slug, reg));
}

function countAllRecentTriggerStrip(reg = loadAlertRegistry()) {
  return Object.keys(RECENT_BAR_SUFFIX).reduce(
    (sum, barKey) => sum + countRecentTriggerByBar(barKey, reg),
    0,
  );
}

function resolveSignalSlug(s, tabSlug = currentTab) {
  return s._listSlug || s.strategy_slug || tabSlug;
}

function updateOverviewCounts(reg = loadAlertRegistry()) {
  const triggered = countAllRecentTriggerStrip(reg);
  $("triggerCount").textContent = triggered;
}

function countAllRecentTriggered(reg = loadAlertRegistry()) {
  return countAllRecentTriggerStrip(reg);
}

function compareSignalsByRecency(a, b, slug, reg) {
  const rowSlugA = a._listSlug || slug;
  const rowSlugB = b._listSlug || slug;
  const timeA = signalTriggeredAtMs(a, rowSlugA, reg) || parseScanTimestamp(scanData?.scan_time);
  const timeB = signalTriggeredAtMs(b, rowSlugB, reg) || parseScanTimestamp(scanData?.scan_time);
  if (timeB !== timeA) return timeB - timeA;

  const rank = { triggered: 0, idle: 1 };
  const stateDiff =
    rank[effectiveSignalState(a, rowSlugA, reg)] - rank[effectiveSignalState(b, rowSlugB, reg)];
  if (stateDiff !== 0) return stateDiff;
  return Number(b.confidence || 0) - Number(a.confidence || 0);
}

function signalRowClass(s, slug = currentTab) {
  const reg = loadAlertRegistry();
  const rowSlug = resolveSignalSlug(s, slug);
  if (isLatestBarCycleSignal(s, rowSlug, reg)) return "signal-latest-bar";
  if (isGhostRetain(s, rowSlug, reg)) return "signal-retaining";
  const state = effectiveSignalState(s, rowSlug, reg);
  if (state === "triggered") return "signal-hit";
  return "";
}

function directionTag(direction, triggered) {
  const d = normalizeDirection(direction);
  if (d === "做空") return tag("做空", "tag-green");
  if (d === "做多") return tag("做多", "tag-red");
  if (direction === "观望" && triggered) return tag("观望", "tag-yellow");
  return tag(direction || "—", "tag-gray");
}

function timelineBarPeriodKey(slug) {
  const suffix = getStrategyBarSuffix(slug);
  if (suffix === "_1m") return "1m";
  if (suffix === "_5m") return "5m";
  if (suffix === "_30m") return "30m";
  return "other";
}

function timelinePeriodLabel(periodKey) {
  const labels = { "1m": "1分钟", "5m": "5分钟", "30m": "30分钟", other: "" };
  return labels[periodKey] || "";
}

function timelineMarkerClasses(ev) {
  const parts = ["timeline-marker"];
  if (isLongDirection(ev.direction)) parts.push("timeline-marker-long");
  else if (isShortDirection(ev.direction)) parts.push("timeline-marker-short");
  parts.push(`timeline-marker-${timelineBarPeriodKey(ev.strategy_slug)}`);
  return parts.join(" ");
}

function timelineMarkerGlyph(periodKey) {
  if (periodKey === "5m") return '<span class="timeline-marker-glyph" aria-hidden="true">★</span>';
  if (periodKey === "30m") return '<span class="timeline-marker-glyph" aria-hidden="true">米</span>';
  return "";
}

function renderTimelineLegend() {
  const host = $("timelineLegend");
  if (!host) return;
  const items = [
    { period: "1m", label: "1分", legendClass: "" },
    { period: "5m", label: "5分", legendClass: "timeline-legend-item-5m" },
    { period: "30m", label: "30分", legendClass: "timeline-legend-item-30m" },
  ];
  host.innerHTML = items.map(({ period, label, legendClass }) => `
    <span class="timeline-legend-item ${legendClass}">
      <span class="timeline-legend-icon timeline-marker timeline-marker-long timeline-marker-${period}" aria-hidden="true">${timelineMarkerGlyph(period)}</span>
      ${escapeHtml(label)}
    </span>
  `).join("");
}

function triggerTag(s, slug = currentTab) {
  const reg = loadAlertRegistry();
  const rowSlug = resolveSignalSlug(s, slug);
  const state = effectiveSignalState(s, rowSlug, reg);
  const latest = isLatestBarCycleSignal(s, rowSlug, reg);
  if (state === "triggered") {
    if (latest) {
      const stateTag = isGhostRetain(s, rowSlug, reg)
        ? tag("触发·保留", "tag-red")
        : tag("触发", "tag-red");
      return `${tag("本周期", "tag-latest")} ${stateTag}`;
    }
    if (isGhostRetain(s, rowSlug, reg)) return tag("触发·保留", "tag-red");
    return tag("触发", "tag-red");
  }
  return tag("未触发", "tag-gray");
}

function strengthHtml(confidence) {
  const conf = Math.max(0, Math.min(4, Number(confidence || 0)));
  const width = conf * 25;
  return `<span class="strength"><span class="strength-bar"><span class="strength-fill" style="width:${width}%"></span></span><strong>${conf || "—"}</strong></span>`;
}

function findScanSignalForPosition(pos, scanSignals) {
  return (scanSignals || []).find((s) => {
    if (s?.symbol !== pos?.symbol) return false;
    const raw = s.details?.direction_raw;
    if (!raw || !pos?.direction) return true;
    return raw === pos.direction;
  });
}

function buildPositionStopFallback(pos, scanSignal = null) {
  if (scanSignal) return scanSignal;
  const direction = pos.direction === "short" ? "做空" : "做多";
  return {
    strategy_slug: POSITION_STOP_SLUG,
    strategy_name: strategies[POSITION_STOP_SLUG]?.name || "止损监控",
    symbol: pos.symbol,
    contract_name: pos.contract_name || pos.symbol,
    triggered: false,
    direction,
    summary: "等待 5m K 线扫描…",
    confidence: 0,
    details: {
      position_id: pos.id,
      entry_price: pos.entry_price,
      direction_raw: pos.direction,
      alert_level: 0,
      alert_label: "待扫描",
    },
    price: null,
    change_pct: null,
  };
}

function getPositionStopDisplaySignals() {
  const scanSignals = scanData?.results?.[POSITION_STOP_SLUG] || [];
  const used = new Set();
  const rows = positionStopsList.map((pos) => {
    const hit = findScanSignalForPosition(pos, scanSignals);
    if (hit) used.add(hit);
    return buildPositionStopFallback(pos, hit);
  });
  scanSignals.forEach((s) => {
    if (!used.has(s)) rows.push(s);
  });
  return rows.sort((a, b) => {
    if (Boolean(a.triggered) !== Boolean(b.triggered)) {
      return a.triggered ? -1 : 1;
    }
    return Number(b.confidence || 0) - Number(a.confidence || 0);
  });
}

function getSignals(slug = currentTab) {
  const signals = scanData?.results?.[slug] || [];
  if (slug === POSITION_STOP_SLUG) {
    return getPositionStopDisplaySignals();
  }
  if (hasRetainPolicy(slug)) {
    return collectDisplayTriggersForSlug(slug, loadAlertRegistry());
  }
  const reg = loadAlertRegistry();
  const recent = recentAlertSignals(signals, slug, reg);
  return [...recent].sort((a, b) => compareSignalsByRecency(a, b, slug, reg));
}

function backfillTriggerBarCycles(reg = loadAlertRegistry()) {
  let changed = false;
  Object.keys(reg).forEach((key) => {
    if (reg[key]?.triggerBarCycle) return;
    const { slug } = parseRegistryKey(key);
    if (!hasRetainPolicy(slug) || !reg[key]?.triggeredAt) return;
    const barSec = getStrategyBarSeconds(slug);
    if (!barSec) return;
    const token =
      computeBarCycleToken(new Date(reg[key].triggeredAt), barSec) ||
      barCycleTokenFromBarTime(reg[key]?.snapshot?.details?.curr_bar_time, barSec);
    if (!token) return;
    reg[key].triggerBarCycle = token;
    changed = true;
  });
  if (changed) saveAlertRegistry(reg);
  return reg;
}

function applyScanData(data) {
  scanData = data;
  backfillTriggerBarCycles();
  syncAlertRegistry(data);
  notifyNewSectorAlerts(data?.sector_alerts);
  getSectorAlertsRecent().forEach((a) => {
    if (a?.id) lastSeenSectorAlertIds.add(a.id);
  });
  updateOverviewCounts(loadAlertRegistry());
  updateSectorPulseCount();
  renderRecentTriggerRow();
  renderSectorPulseRow();
  if ($("recentTriggerOverlay")?.style.display === "flex") {
    renderRecentTriggerModalContent(recentTriggerModalBar, recentTriggerModalStrategy);
  }
  if ($("sectorPulseOverlay")?.style.display === "flex") {
    renderSectorPulseModalContent();
  }
  renderSignals(currentTab);
  updateTabBadges();
  renderPositionStopRow();
}

async function init() {
  if (isFilePreview) {
    initFilePreview();
    return;
  }

  await loadStrategies();
  await loadHealth();
  await loadConfig();
  await loadPositionStops();
  buildTabs();
  bindEvents();
  setInterval(() => updateTabBadges(), 30000);

  /** 近期触发保留项到期时刷新横栏与列表 */
  setInterval(() => {
    if (!scanData || isFilePreview) return;
    const reg = loadAlertRegistry();
    const hasPendingExpiry = Object.keys(reg).some((key) => {
      const { slug } = parseRegistryKey(key);
      if (!hasRetainPolicy(slug)) return false;
      const entry = reg[key];
      if (!entry?.retainUntil) return false;
      const remain = entry.retainUntil - Date.now();
      return remain > -15000 && remain <= RECENT_TRIGGER_1M_MS + 60000;
    });
    if (!hasPendingExpiry) return;
    syncAlertRegistry(scanData);
    updateOverviewCounts();
    renderRecentTriggerRow();
    renderSignals(currentTab);
    updateTabBadges();
  }, 15000);

  setInterval(async () => {
    await loadHealth();
    syncAutoRefreshWithSession();
  }, 30000);
  if ($("autoRefresh").checked) startAutoRefresh();
  else syncAutoRefreshWithSession();
  await loadTimeline();
  await runScan();
}

function initFilePreview() {
  strategies = demoStrategies;
  serverApiVersion = 2;
  $("strategyCount").textContent = Object.keys(strategies).length;
  $("watchCount").textContent = "52";
  applyScanData(createDemoScanData());
  $("connectionStatus").textContent = "预览模式";
  $("connectionStatus").className = "status-badge status-warn";
  $("tqStatus").textContent = "静态预览";
  $("lastScan").textContent = new Date(scanData.scan_time).toLocaleTimeString("zh-CN");
  bindEvents();
  buildTabs();
  setScanInfo("静态预览：52 个品种 · 4 个信号 · 用时 1.8s", "角标与列表仅显示近 4 小时内首次出现的预警");
  $("autoRefresh").checked = false;
  stopAutoRefresh();
  timelineData = createDemoTimeline();
  renderTimeline(timelineData);
}

async function loadStrategies() {
  try {
    const res = await fetch("/api/strategies");
    const data = await parseJsonResponse(res);
    if (data.ok) {
      strategies = data.strategies || {};
      $("strategyCount").textContent = Object.keys(strategies).length;
    }
  } catch (e) {
    console.warn("加载策略列表失败", e);
  }
}

function updateConnectionUi(data) {
  if (!data) return;
  const workerOk = Boolean(data.worker_alive);
  const cacheFresh = Boolean(data.cache_fresh);
  const dataOk = workerOk || cacheFresh;

  $("connectionStatus").textContent = workerOk
    ? "采集运行中"
    : cacheFresh
      ? "采集运行中（缓存）"
      : "采集未启动";
  $("connectionStatus").className = `status-badge ${dataOk ? "status-on" : "status-warn"}`;
  $("tqStatus").textContent = dataOk ? "已连接" : "未连接";
}

function pageStaticVersion() {
  return document.querySelector('meta[name="static-version"]')?.content || "";
}

function ensureFreshStaticAssets(serverVersion) {
  const pageVer = pageStaticVersion();
  if (!pageVer || pageVer === "dev" || !serverVersion || pageVer === serverVersion) return;
  const key = "futures_dashboard_reload";
  const last = sessionStorage.getItem(key);
  if (last === serverVersion) return;
  sessionStorage.setItem(key, serverVersion);
  const url = new URL(window.location.href);
  url.searchParams.set("_sv", serverVersion);
  window.location.replace(url.toString());
}

async function loadHealth() {
  try {
    const res = await fetch("/api/health", { cache: "no-store" });
    const data = await parseJsonResponse(res);
    if (data.ok) {
      serverApiVersion = data.api_version || 0;
      if (data.static_version) ensureFreshStaticAssets(data.static_version);
      updateConnectionUi(data);
      if (data.market_status != null) {
        marketStatus = {
          trading_day: Boolean(data.trading_day),
          in_session: Boolean(data.in_session),
          market_active: Boolean(data.market_active),
          market_status: data.market_status || "",
        };
      }
      if (serverApiVersion < 2) showServerOutdatedBanner();
    }
  } catch (e) {
    console.warn("健康检查失败", e);
  }
}

async function loadConfig() {
  try {
    const res = await fetch("/api/config");
    const data = await parseJsonResponse(res);
    if (data.ok && data.config) {
      watchlist = data.config.watchlist || [];
      rebuildWatchlistSectorMap();
      $("watchCount").textContent = watchlist.length;
      tradingSessions = data.config.trigger_tracking?.sessions || [];
    }
  } catch (e) {
    console.warn("加载配置失败", e);
  }
}

function bindEvents() {
  $("scanBtn").addEventListener("click", runScan);
  $("addStrategyBtn").addEventListener("click", openAddStrategyModal);
  $("autoRefresh").addEventListener("change", toggleAutoRefresh);
  $("closeDetailBtn").addEventListener("click", closeDetail);
  if ($("closeTriggerBtn")) $("closeTriggerBtn").addEventListener("click", closeTriggerPopover);
  if ($("triggerBackdrop")) $("triggerBackdrop").addEventListener("click", closeTriggerPopover);

  const ctxMenu = $("contractContextMenu");
  if (ctxMenu) {
    ctxMenu.querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => {
        const action = btn.dataset.action;
        hideContractContextMenu();
        if (action === "stop-long") openStopLossModal("long");
        if (action === "stop-short") openStopLossModal("short");
      });
    });
  }
  document.addEventListener("click", hideContractContextMenu);
  document.addEventListener("scroll", hideContractContextMenu, true);
  window.addEventListener("resize", hideContractContextMenu);
  if ($("confirmStopLossBtn")) $("confirmStopLossBtn").addEventListener("click", confirmStopLoss);
  if ($("cancelStopLossBtn")) $("cancelStopLossBtn").addEventListener("click", closeStopLossModal);
  if ($("stopLossOverlay")) {
    $("stopLossOverlay").addEventListener("click", (e) => {
      if (e.target === $("stopLossOverlay")) closeStopLossModal();
    });
  }

  if ($("closeRecentTriggerBtn")) {
    $("closeRecentTriggerBtn").addEventListener("click", closeRecentTriggerModal);
  }
  if ($("recentTriggerBarSelect")) {
    $("recentTriggerBarSelect").addEventListener("change", (e) => {
      recentTriggerModalStrategy = "all";
      renderRecentTriggerModalContent(e.target.value, "all");
    });
  }
  if ($("recentTriggerStrategySelect")) {
    $("recentTriggerStrategySelect").addEventListener("change", (e) => {
      renderRecentTriggerModalContent(recentTriggerModalBar, e.target.value);
    });
  }
  if ($("recentTriggerOverlay")) {
    $("recentTriggerOverlay").addEventListener("click", (e) => {
      if (e.target === $("recentTriggerOverlay")) closeRecentTriggerModal();
    });
  }
  if ($("closeSectorPulseBtn")) {
    $("closeSectorPulseBtn").addEventListener("click", closeSectorPulseModal);
  }
  if ($("sectorPulseOverlay")) {
    $("sectorPulseOverlay").addEventListener("click", (e) => {
      if (e.target === $("sectorPulseOverlay")) closeSectorPulseModal();
    });
  }

  $("confirmAddBtn").addEventListener("click", createStrategy);
  $("cancelAddBtn").addEventListener("click", closeAddStrategyModal);
  $("addStrategyOverlay").addEventListener("click", (e) => {
    if (e.target === $("addStrategyOverlay")) closeAddStrategyModal();
  });

  $("saveParamsBtn").addEventListener("click", saveStrategyParams);
  $("cancelParamsBtn").addEventListener("click", closeParamsModal);
  $("paramsOverlay").addEventListener("click", (e) => {
    if (e.target === $("paramsOverlay")) closeParamsModal();
  });

  $("saveBtn").addEventListener("click", saveEditor);
  $("cancelBtn").addEventListener("click", requestCloseEditor);
  $("reloadBtn").addEventListener("click", reloadStrategies);
  $("codeEditor").addEventListener("input", () => {
    editorDirty = $("codeEditor").value !== editorOriginalCode;
    updateEditorDirtyState();
  });
  $("editorOverlay").addEventListener("click", (e) => {
    if (e.target === $("editorOverlay")) requestCloseEditor();
  });

  $("deleteConfirmInput").addEventListener("input", updateDeleteConfirmState);
  $("confirmDeleteBtn").addEventListener("click", confirmDeleteStrategy);
  $("cancelDeleteBtn").addEventListener("click", closeDeleteModal);
  $("deleteOverlay").addEventListener("click", (e) => {
    if (e.target === $("deleteOverlay")) closeDeleteModal();
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest(".strategy-menu-host")) closeStrategyMenu();
  });

  document.addEventListener("keydown", handleKeyboard);
  window.addEventListener("beforeunload", (e) => {
    if (!editorDirty) return;
    e.preventDefault();
    e.returnValue = "";
  });
}

function buildTabs() {
  const container = $("strategyTabs");
  container.innerHTML = "";
  const keys = Object.keys(strategies).sort(compareStrategyTabOrder);

  const allBtn = document.createElement("button");
  allBtn.className = "tab-btn tab-all";
  allBtn.type = "button";
  allBtn.dataset.slug = ALL_CONTRACTS_TAB;
  allBtn.textContent = "全部合约";
  allBtn.addEventListener("click", () => selectTab(ALL_CONTRACTS_TAB));
  container.appendChild(allBtn);

  keys.forEach((slug) => {
    if (slug === POSITION_STOP_SLUG) return;
    const s = strategies[slug];
    const btn = document.createElement("button");
    btn.className = "tab-btn";
    btn.type = "button";
    btn.dataset.slug = slug;
    btn.textContent = s.name || slug;
    btn.addEventListener("click", () => selectTab(slug));
    container.appendChild(btn);
  });

  if (keys.length === 0) {
    const hint = document.createElement("span");
    hint.className = "meta-text";
    hint.textContent = "暂无策略，请先添加";
    container.appendChild(hint);
    $("strategyMenuHost").innerHTML = "";
    return;
  }

  const fallback = keys[0] || ALL_CONTRACTS_TAB;
  const nextTab = (currentTab && (strategies[currentTab] || currentTab === ALL_CONTRACTS_TAB))
    ? currentTab
    : fallback;
  selectTab(nextTab);
  renderPositionStopRow();
  renderRecentTriggerRow();
  updateTabBadges();
}

function positionChipClass(level) {
  const n = Number(level || 0);
  if (n >= 3) return "pos-chip-l3";
  if (n === 2) return "pos-chip-l2";
  if (n === 1) return "pos-chip-l1";
  return "pos-chip-safe";
}

function findPositionStopSignal(pos) {
  const scanSignals = scanData?.results?.[POSITION_STOP_SLUG] || [];
  return findScanSignalForPosition(pos, scanSignals)
    || scanSignals.find((s) => s?.symbol === pos?.symbol)
    || null;
}

function positionLevelBadgeHtml(level) {
  const n = Number(level || 0);
  if (n >= 3) {
    return `<span class="pos-chip-level pos-chip-level-3" title="三级触发">3</span>`;
  }
  if (n === 2) {
    return `<span class="pos-chip-level pos-chip-level-2" title="二级预警">2</span>`;
  }
  if (n === 1) {
    return `<span class="pos-chip-level pos-chip-level-1" title="一级预警">1</span>`;
  }
  return "";
}

function getPositionStopSignalMap() {
  const map = new Map();
  (scanData?.results?.[POSITION_STOP_SLUG] || []).forEach((s) => {
    if (!s?.symbol) return;
    const dir = s.details?.direction_raw || (s.direction === "做空" ? "short" : "long");
    map.set(`${s.symbol}:${dir}`, s);
    if (!map.has(s.symbol)) map.set(s.symbol, s);
  });
  return map;
}

async function loadPositionStops() {
  try {
    const res = await fetch("/api/position-stops");
    const data = await parseJsonResponse(res);
    positionStopsList = data.ok ? (data.positions || []) : [];
  } catch {
    positionStopsList = [];
  }
  renderPositionStopRow();
}

function renderPositionStopRow() {
  const host = $("positionStopRow");
  if (!host) return;

  const label = "止损监控";
  const signalMap = getPositionStopSignalMap();
  const items = positionStopsList.length
    ? positionStopsList
    : [...signalMap.values()].map((s) => ({
        symbol: s.symbol,
        contract_name: s.contract_name,
        direction: s.details?.direction_raw || (s.direction === "做空" ? "short" : "long"),
      }));

  if (items.length === 0) {
    host.innerHTML = `
      <button type="button" class="tab-btn position-stop-tab${currentTab === POSITION_STOP_SLUG ? " active" : ""}" data-action="open-stop-tab">${escapeHtml(label)}</button>
      <span class="position-stop-hint">暂无持仓 · 在「全部合约」右键加入</span>
    `;
    host.querySelector("[data-action='open-stop-tab']")?.addEventListener("click", () => {
      selectTab(POSITION_STOP_SLUG);
    });
    return;
  }

  const chips = items.map((pos) => {
    const sig = findPositionStopSignal(pos) || signalMap.get(pos.symbol);
    const level = Number(sig?.details?.alert_level ?? 0);
    const name = pos.contract_name || sig?.contract_name || pos.symbol;
    const dir = pos.direction === "short" || sig?.direction === "做空" ? "空" : "多";
    const active = currentTab === POSITION_STOP_SLUG && focusedPositionSymbol === pos.symbol;
    const levelLabel = ["安全", "一级", "二级", "三级"][Math.min(level, 3)] || "安全";
    const title = sig?.summary || `${name} · ${dir === "多" ? "做多" : "做空"} · ${levelLabel}`;
    const dirCls = dir === "空" ? "dir-short" : "dir-long";
    return `<button type="button" class="pos-chip-wrap ${positionChipClass(level)}${active ? " active" : ""}" data-symbol="${escapeHtml(pos.symbol)}" data-level="${level}" title="${escapeHtml(title)}">
      ${positionLevelBadgeHtml(level)}<span class="pos-chip-name">${escapeHtml(name)}</span><span class="pos-chip-dir ${dirCls}">${dir}</span>
    </button>`;
  }).join("");

  host.innerHTML = `
    <button type="button" class="tab-btn position-stop-tab${currentTab === POSITION_STOP_SLUG ? " active" : ""}" data-action="open-stop-tab">${escapeHtml(label)}</button>
    ${chips}
  `;

  host.querySelector("[data-action='open-stop-tab']")?.addEventListener("click", () => {
    focusedPositionSymbol = "";
    selectTab(POSITION_STOP_SLUG);
  });
  host.querySelectorAll(".pos-chip-wrap").forEach((btn) => {
    btn.addEventListener("click", () => {
      focusedPositionSymbol = btn.dataset.symbol || "";
      selectTab(POSITION_STOP_SLUG);
      const signals = getSignals(POSITION_STOP_SLUG);
      const hit = signals.find((s) => s.symbol === focusedPositionSymbol);
      if (hit) showDetail(hit);
    });
  });
}

function renderRecentTriggerRow() {
  const host = $("recentTriggerRow");
  if (!host) return;
  const reg = loadAlertRegistry();
  const cards = Object.keys(RECENT_BAR_SUFFIX).map((barKey) => {
    const count = countRecentTriggerByBar(barKey, reg);
    const label = RECENT_BAR_LABELS[barKey];
    const badge = count > 0
      ? `<span class="badge">${formatBadgeCount(count)}</span>`
      : `<span class="badge"></span>`;
    return `<button type="button" class="recent-trigger-card" data-bar="${barKey}" data-count="${count}" title="点击查看${label}近期触发">${escapeHtml(label)}${badge}</button>`;
  }).join("");

  host.innerHTML = `
    <span class="recent-trigger-label">近期触发</span>
    ${cards}
  `;

  host.querySelectorAll(".recent-trigger-card").forEach((btn) => {
    btn.addEventListener("click", () => openRecentTriggerModal(btn.dataset.bar));
  });
}

function updateRecentTriggerBarSelect(reg = loadAlertRegistry()) {
  const select = $("recentTriggerBarSelect");
  if (!select) return;
  const allCount = countRecentTriggerByBar("all", reg);
  const allOpt = select.querySelector('option[value="all"]');
  if (allOpt) allOpt.textContent = allCount > 0 ? `全部（${allCount}）` : "全部";
  Object.keys(RECENT_BAR_SUFFIX).forEach((key) => {
    const opt = select.querySelector(`option[value="${key}"]`);
    if (!opt) return;
    const n = countRecentTriggerByBar(key, reg);
    const base = RECENT_BAR_LABELS[key];
    opt.textContent = n > 0 ? `${base}（${n}）` : base;
  });
  if ([...select.options].some((o) => o.value === recentTriggerModalBar)) {
    select.value = recentTriggerModalBar;
  }
}

function updateRecentTriggerStrategySelect(sourceRows, strategyKey = recentTriggerModalStrategy) {
  const select = $("recentTriggerStrategySelect");
  if (!select) return;
  const slugCounts = new Map();
  sourceRows.forEach((s) => {
    const slug = s._listSlug || s.strategy_slug;
    if (!slug) return;
    slugCounts.set(slug, (slugCounts.get(slug) || 0) + 1);
  });
  const slugs = [...slugCounts.keys()].sort(compareStrategyTabOrder);
  let html = `<option value="all">全部策略${sourceRows.length ? `（${sourceRows.length}）` : ""}</option>`;
  slugs.forEach((slug) => {
    const name = strategies[slug]?.name || slug;
    const n = slugCounts.get(slug) || 0;
    html += `<option value="${escapeHtml(slug)}">${escapeHtml(name)}（${n}）</option>`;
  });
  select.innerHTML = html;
  const next = strategyKey !== "all" && slugCounts.has(strategyKey) ? strategyKey : "all";
  select.value = next;
  recentTriggerModalStrategy = next;
}

function renderRecentTriggerModalContent(barKey = recentTriggerModalBar, strategyKey = recentTriggerModalStrategy) {
  recentTriggerModalBar = barKey || "1m";
  recentTriggerModalStrategy = strategyKey || "all";
  const label = RECENT_BAR_LABELS[barKey] || barKey;
  const reg = loadAlertRegistry();
  const sourceRows = collectRecentTriggerRows(barKey, reg);
  updateRecentTriggerBarSelect(reg);
  updateRecentTriggerStrategySelect(sourceRows, strategyKey);
  const rows = recentTriggerModalStrategy === "all"
    ? sourceRows
    : sourceRows.filter((s) => (s._listSlug || s.strategy_slug) === recentTriggerModalStrategy);
  const count = rows.length;
  const titleSuffix = barKey === "all" ? "全部周期" : label;
  $("recentTriggerModalTitle").textContent = `近期触发 · ${titleSuffix}${count ? `（${count}）` : ""}`;

  const body = $("recentTriggerModalBody");
  if (!rows.length) {
    body.innerHTML = `<div class="empty-state"><strong>暂无${escapeHtml(titleSuffix)}触发记录</strong><span>使用上方「周期」「策略」下拉筛选；1 分钟保留 60 分钟，5/30 分钟保留当前交易时段内。</span></div>`;
    return;
  }

  let html = `<div class="recent-trigger-modal-scroll"><table class="signal-table"><thead><tr>
    <th>提醒时间</th><th>信号</th><th>策略</th><th>合约</th><th>方向</th><th>强度</th><th>原因</th><th>触发收益</th>
  </tr></thead><tbody>`;
  rows.forEach((s, idx) => {
    const rowSlug = s._listSlug || s.strategy_slug;
    const entry = reg[alertRegistryKey(rowSlug, s.symbol)];
    const alertAt = formatAlertTime(entry?.triggeredAt || entry?.firstSeen);
    const triggerPrice = entry?.triggerPrice ?? entry?.snapshot?.price;
    const sumCell = summaryCellRender(s);
    html += `<tr class="${signalRowClass(s, rowSlug)}" data-rt-idx="${idx}">
      <td class="time-cell">${escapeHtml(alertAt)}</td>
      <td>${triggerTag(s, rowSlug)}</td>
      <td class="summary-cell">${escapeHtml(strategies[rowSlug]?.name || s.strategy_name || rowSlug)}</td>
      <td><strong>${escapeHtml(s.contract_name || s.symbol || "—")}</strong><span class="symbol-sub">${escapeHtml(s.symbol || "")}</span></td>
      <td>${directionTag(s.direction, s.triggered)}</td>
      <td>${strengthHtml(s.confidence)}</td>
      <td class="${sumCell.class}">${sumCell.html}</td>
      ${formatTriggerReturnHtml(s.direction, triggerPrice, s.price)}
    </tr>`;
  });
  html += `</tbody></table></div>`;
  body.innerHTML = html;
  body.querySelectorAll("[data-rt-idx]").forEach((tr) => {
    tr.style.cursor = "pointer";
    tr.addEventListener("click", () => {
      const idx = Number(tr.dataset.rtIdx);
      if (!Number.isNaN(idx)) showDetail(rows[idx]);
    });
  });
}

function openRecentTriggerModal(barKey) {
  renderRecentTriggerModalContent(barKey, "all");
  $("recentTriggerOverlay").style.display = "flex";
}

function closeRecentTriggerModal() {
  if ($("recentTriggerOverlay")) $("recentTriggerOverlay").style.display = "none";
}

async function refreshStrategies() {
  try {
    const res = await fetch("/api/strategies");
    const data = await parseJsonResponse(res);
    if (data.ok) {
      strategies = data.strategies || {};
      $("strategyCount").textContent = Object.keys(strategies).length;
      buildTabs();
    }
  } catch (e) {
    console.warn("刷新策略列表失败", e);
  }
}

function selectTab(slug) {
  currentTab = slug;
  closeDetail();
  closeStrategyMenu();
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.slug === slug);
  });

  if (slug === ALL_CONTRACTS_TAB) {
    $("panelTitle").textContent = "全部合约";
    $("panelMeta").textContent = "按板块分组展示 · 涨红跌绿（同花顺风格）";
    $("strategyMenuHost").innerHTML = "";
    renderAllContracts();
    return;
  }

  const s = strategies[slug] || {};
  $("panelTitle").textContent = s.name || slug;
  const retainHint = hasRetainPolicy(slug)
    ? (getStrategyBarSuffix(slug) === "_1m"
      ? "触发（红）量比≥3；保留60分钟"
      : "触发（红）量比≥3；5/30分钟保留至当日23:00")
    : (s.description || "");
  $("panelMeta").textContent = retainHint;
  renderStrategyMenu(slug);
  renderSignals(slug);
  renderPositionStopRow();
}

function renderStrategyMenu(slug) {
  const s = strategies[slug] || {};
  $("strategyMenuHost").innerHTML = `
    <button id="strategyMenuBtn" class="menu-btn" type="button" title="策略操作" aria-label="策略操作">...</button>
    <div id="strategyMenu" class="strategy-menu" style="display:none">
      <button type="button" data-action="edit">编辑策略</button>
      <button type="button" data-action="params">参数设置</button>
      <button type="button" data-action="reload">重载策略</button>
      <button type="button" data-action="delete" class="danger-item">删除策略</button>
    </div>
  `;

  $("strategyMenuBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    const menu = $("strategyMenu");
    menu.style.display = menu.style.display === "block" ? "none" : "block";
  });

  $("strategyMenu").addEventListener("click", (e) => {
    const action = e.target.dataset.action;
    if (!action) return;
    closeStrategyMenu();
    if (action === "edit") openEditor(slug);
    if (action === "params") openParamsModal(slug);
    if (action === "reload") reloadStrategies();
    if (action === "delete") openDeleteModal(slug, s.name || slug);
  });
}

function closeStrategyMenu() {
  const menu = $("strategyMenu");
  if (menu) menu.style.display = "none";
}

async function runScan() {
  if (isScanning) return;

  if (isFilePreview) {
    applyScanData(createDemoScanData());
    $("lastScan").textContent = new Date(scanData.scan_time).toLocaleTimeString("zh-CN");
    setScanInfo("静态预览：52 个品种 · 4 个信号 · 用时 1.8s", "角标与列表仅显示近 4 小时内首次出现的预警");
    showToast("已刷新预览数据", "success");
    return;
  }

  isScanning = true;
  const btn = $("scanBtn");
  const startedAt = performance.now();
  btn.disabled = true;
  btn.textContent = "扫描中...";
  btn.classList.add("scanning");
  $("lastScan").textContent = "正在扫描";
  setScanInfo("正在读取缓存并刷新信号", "请稍候，当前结果会在扫描完成后更新");

  try {
    const res = await fetch("/api/scan?force=1");
    const data = await parseJsonResponse(res);
    if (data.ok) {
      applyScanData(data);
      const scanTime = new Date(data.scan_time || Date.now());
      const elapsed = data.elapsed != null ? `${Number(data.elapsed).toFixed(1)}s` : `${((performance.now() - startedAt) / 1000).toFixed(1)}s`;
      const watchCount = data.watchlist_count || $("watchCount").textContent || "—";
      const recentTriggered = countAllRecentTriggerStrip();
      $("lastScan").textContent = scanTime.toLocaleTimeString("zh-CN");
      await loadHealth();
      setScanInfo(
        `本次扫描：${watchCount} 个品种 · 近期触发 ${recentTriggered} 条 · 用时 ${elapsed}`,
        $("autoRefresh").checked
          ? `1分钟保留60分钟；5/30分钟触发保留至23:00 · 下次刷新约 ${secondsUntilRefresh}s 后`
          : "1分钟保留60分钟；5/30分钟触发保留至23:00；点击策略栏下方卡片查看详情",
      );
      await loadTimeline();
      resetCountdown();
    } else {
      const message = data.error || "扫描失败";
      $("lastScan").textContent = message;
      setScanInfo(message, data.hint || "请确认数据采集器已启动", true);
      if (message.includes("未连接")) {
        updateConnectionUi({ worker_alive: false, cache_fresh: false });
        $("connectionStatus").textContent = "未连接";
        $("connectionStatus").className = "status-badge status-off";
      }
    }
  } catch (e) {
    $("lastScan").textContent = "请求失败";
    setScanInfo(`请求失败：${e.message}`, "请确认看板服务正在运行", true);
  } finally {
    isScanning = false;
    btn.disabled = false;
    btn.textContent = "扫描信号";
    btn.classList.remove("scanning");
  }
}

function setScanInfo(primary, secondary, isError = false) {
  const info = $("scanInfo");
  info.classList.toggle("error", isError);
  info.innerHTML = `<span><strong>${escapeHtml(primary)}</strong></span><span>${escapeHtml(secondary || "")}</span>`;
}

function hideContractContextMenu() {
  const menu = $("contractContextMenu");
  if (menu) menu.style.display = "none";
}

function showContractContextMenu(clientX, clientY, contract) {
  const menu = $("contractContextMenu");
  if (!menu || !contract) return;
  pendingStopContract = contract;
  menu.style.display = "block";
  const rect = menu.getBoundingClientRect();
  const maxLeft = window.innerWidth - rect.width - 8;
  const maxTop = window.innerHeight - rect.height - 8;
  menu.style.left = `${Math.max(8, Math.min(clientX, maxLeft))}px`;
  menu.style.top = `${Math.max(8, Math.min(clientY, maxTop))}px`;
}

function openStopLossModal(direction) {
  const contract = pendingStopContract;
  if (!contract) return;
  pendingStopDirection = direction;
  const isLong = direction === "long";
  const titleEl = $("stopLossTitle");
  titleEl.textContent = isLong ? "加入做多止损" : "加入做空止损";
  titleEl.className = isLong ? "dir-long-text" : "dir-short-text";
  $("stopLossSymbol").textContent = `${contract.contract_name || contract.symbol} · ${contract.symbol || ""}`;
  const hintEl = $("stopLossDirectionHint");
  hintEl.textContent = isLong
    ? "将按做多持仓监控 5 分钟均线止损。"
    : "将按做空持仓监控 5 分钟均线止损。";
  hintEl.className = `meta-text ${isLong ? "dir-long-text" : "dir-short-text"}`;
  const rules = isLong
    ? [
        "一级预警：5m 收盘跌破 MA20",
        "二级预警：5m 收盘跌破 MA30",
        "三级红色触发：5m 收盘跌破 MA60",
      ]
    : [
        "一级预警：5m 收盘涨破 MA20",
        "二级预警：5m 收盘涨破 MA30",
        "三级红色触发：5m 收盘涨破 MA60",
      ];
  const rulesEl = $("stopLossRulesList");
  if (rulesEl) rulesEl.innerHTML = rules.map((r) => `<li>${escapeHtml(r)}</li>`).join("");
  $("stopLossEntry").value = contract.price != null ? String(contract.price) : "";
  $("stopLossStatus").textContent = "";
  $("stopLossOverlay").style.display = "flex";
}

function closeStopLossModal() {
  if ($("stopLossOverlay")) $("stopLossOverlay").style.display = "none";
  pendingStopDirection = null;
  $("stopLossStatus").textContent = "";
}

async function confirmStopLoss() {
  const contract = pendingStopContract;
  const direction = pendingStopDirection;
  if (!contract || !direction) return;

  const entry = parseFloat($("stopLossEntry").value);
  if (!entry || entry <= 0) {
    $("stopLossStatus").textContent = "请输入有效入场价";
    return;
  }
  const payload = {
    symbol: contract.symbol,
    contract_name: contract.contract_name || contract.symbol,
    direction,
    entry_price: entry,
  };

  $("confirmStopLossBtn").disabled = true;
  $("stopLossStatus").textContent = "提交中…";
  try {
    const res = await fetch("/api/position-stops", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await parseJsonResponse(res);
    if (!data.ok) throw new Error(data.error || "加入失败");
    closeStopLossModal();
    showToast(`已加入${direction === "long" ? "做多" : "做空"}止损监控`, "success");
    await loadPositionStops();
    await loadStrategies();
    buildTabs();
    focusedPositionSymbol = contract.symbol || "";
    selectTab(POSITION_STOP_SLUG);
    await runScan();
  } catch (e) {
    $("stopLossStatus").textContent = e.message || "加入失败";
  } finally {
    $("confirmStopLossBtn").disabled = false;
  }
}

function resolvePositionRemoveTarget(signalOrPos) {
  const sym = signalOrPos?.symbol || "";
  let direction = "long";
  if (signalOrPos?.details?.direction_raw) {
    direction = signalOrPos.details.direction_raw;
  } else if (signalOrPos?.direction === "做空") {
    direction = "short";
  } else if (signalOrPos?.direction === "short") {
    direction = "short";
  } else if (signalOrPos?.direction === "long") {
    direction = "long";
  }
  const fromList = positionStopsList.find(
    (p) => p.symbol === sym && p.direction === direction
  ) || positionStopsList.find((p) => p.symbol === sym);
  return {
    id: fromList?.id || signalOrPos?.details?.position_id || signalOrPos?.id || "",
    symbol: sym,
    direction: fromList?.direction || direction,
  };
}

async function removePositionStop(target) {
  const meta = typeof target === "string"
    ? { id: target, symbol: "", direction: "" }
    : resolvePositionRemoveTarget(target);
  if (!meta.id && !meta.symbol) return;
  try {
    const qs = new URLSearchParams();
    if (meta.id) qs.set("id", meta.id);
    if (meta.symbol) qs.set("symbol", meta.symbol);
    if (meta.direction) qs.set("direction", meta.direction);
    let res = await fetch(`/api/position-stops?${qs.toString()}`, { method: "DELETE" });
    let data = await parseJsonResponse(res);
    if (!data.ok) {
      res = await fetch("/api/position-stops", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "remove", ...meta }),
      });
      data = await parseJsonResponse(res);
    }
    if (!data.ok) throw new Error(data.error || "移除失败");
    showToast("已移出止损监控", "success");
    closeDetail();
    if (meta.symbol === focusedPositionSymbol) focusedPositionSymbol = "";
    await loadPositionStops();
    await runScan();
  } catch (e) {
    showToast(e.message || "移除失败", "error");
  }
}

function renderAllContracts() {
  const host = $("signalTableHost");
  const contracts = collectAllContracts();
  const groups = groupContractsBySector(contracts);
  const contractsBySymbol = new Map(contracts.map((c) => [c.symbol, c]));

  if (contracts.length === 0) {
    host.innerHTML = `<div class="empty-state"><strong>暂无合约行情</strong><span>点击扫描信号后，将展示所有监控品种的当日涨跌与价格。</span></div>`;
    return;
  }

  const upCount = contracts.filter((c) => quoteDirection(c.change_pct) === "up").length;
  const downCount = contracts.filter((c) => quoteDirection(c.change_pct) === "down").length;
  setScanInfo(
    `共 ${contracts.length} 个合约 · ${groups.length} 个板块 · 上涨 ${upCount} · 下跌 ${downCount}`,
    "点击表头排序（板块内）· 右键可加入止损监控",
  );

  let html = `<table class="signal-table market-table all-contracts-table">
    <thead><tr>
      <th class="sortable" data-sort="contract_name">合约<span class="sort-icon">${sortIndicator("contract_name")}</span></th>
      <th>代码</th>
      <th class="sortable" data-sort="price">最新价<span class="sort-icon">${sortIndicator("price")}</span></th>
      <th class="sortable" data-sort="change_pct">日涨跌<span class="sort-icon">${sortIndicator("change_pct")}</span></th>
    </tr></thead>`;

  groups.forEach(({ sector, contracts: sectorContracts }) => {
    const { up, down } = sectorGroupStats(sectorContracts);
    html += `<tbody class="sector-group-body" data-sector="${escapeHtml(sector)}">
      <tr class="sector-group-header">
        <td colspan="4">
          <span class="sector-group-title">${escapeHtml(sector)}</span>
          <span class="sector-group-meta">${sectorContracts.length} 个 · 涨 ${up} · 跌 ${down}</span>
        </td>
      </tr>`;
    sectorContracts.forEach((c) => {
      html += renderAllContractTableRow(c);
    });
    html += `</tbody>`;
  });
  html += `</table><div class="mobile-card-list all-contracts-mobile">`;

  groups.forEach(({ sector, contracts: sectorContracts }) => {
    const { up, down } = sectorGroupStats(sectorContracts);
    html += `<div class="sector-group-mobile" data-sector="${escapeHtml(sector)}">
      <div class="sector-group-mobile-head">
        <strong>${escapeHtml(sector)}</strong>
        <span class="sector-group-meta">${sectorContracts.length} 个 · 涨 ${up} · 跌 ${down}</span>
      </div>
      <div class="sector-group-mobile-cards">`;
    sectorContracts.forEach((c) => {
      html += renderAllContractMobileCard(c);
    });
    html += `</div></div>`;
  });
  html += `</div>`;

  host.innerHTML = html;
  host.oncontextmenu = (e) => {
    const row = e.target.closest("[data-symbol]");
    if (!row || !host.contains(row)) return;
    const sym = row.dataset.symbol;
    const contract = sym ? contractsBySymbol.get(sym) : null;
    if (!contract) return;
    e.preventDefault();
    showContractContextMenu(e.clientX, e.clientY, contract);
  };
  host.onclick = (e) => {
    const sortBtn = e.target.closest("[data-sort]");
    if (sortBtn && host.contains(sortBtn)) {
      const field = sortBtn.dataset.sort;
      if (allContractsSort.field === field) {
        allContractsSort.dir = allContractsSort.dir === "asc" ? "desc" : "asc";
      } else {
        allContractsSort.field = field;
        allContractsSort.dir = field === "contract_name" ? "asc" : "desc";
      }
      renderAllContracts();
      return;
    }

    const target = e.target.closest("[data-symbol]");
    if (!target || !host.contains(target)) return;
    const sym = target.dataset.symbol;
    if (sym) showQuoteDetail(contractsBySymbol.get(sym));
  };
}

function showQuoteDetail(contract) {
  if (!contract) return;
  $("detailTitle").textContent = contract.contract_name || contract.symbol || "合约行情";
  const basisHint = contract.change_pct_basis ? ` (${contract.change_pct_basis})` : "";
  const chgClass = quoteChangeClass(contract.change_pct);
  const items = [
    ["合约代码", contract.symbol || "—"],
    ["所属板块", contract.sector || resolveContractSector(contract.symbol) || "—"],
    ["最新价", safeVal(contract.price)],
    ["日涨跌", formatPct(contract.change_pct) + (contract.change_pct != null ? basisHint : "")],
    ["扫描时间", scanData?.scan_time || "—"],
  ];

  $("detailContent").innerHTML = `
    <div class="detail-grid">
      ${items.map(([label, value]) => {
        const cls = label === "日涨跌" ? chgClass : "";
        return `<div class="detail-item"><span class="label">${escapeHtml(label)}</span><span class="value ${cls}">${escapeHtml(value)}</span></div>`;
      }).join("")}
    </div>
  `;
  $("detailPanel").style.display = "block";
  $("detailPanel").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function renderPositionStopSignals(host, signals) {
  if (signals.length === 0) {
    host.innerHTML = `<div class="empty-state"><strong>当前筛选下无记录</strong><span>在「全部合约」右键可加入新的止损监控。</span></div>`;
    return;
  }

  let html = `<table class="signal-table">
    <thead><tr>
      <th>合约</th>
      <th>方向</th>
      <th>入场价</th>
      <th>现价</th>
      <th>5m MA20</th>
      <th>5m MA30</th>
      <th>5m MA60</th>
      <th>预警级别</th>
      <th>浮盈%</th>
      <th>操作</th>
    </tr></thead><tbody>`;

  signals.forEach((s, idx) => {
    const det = s.details || {};
    const level = Number(det.alert_level || 0);
    const levelTag = level >= 3
      ? tag("三级·触发", "tag-red")
      : level === 2
        ? tag("二级", "tag-yellow")
        : level === 1
          ? tag("一级", "tag-yellow")
          : tag("安全", "tag-gray");
    html += `<tr class="${signalRowClass(s)}" data-index="${idx}">
      <td><strong>${escapeHtml(s.contract_name || s.symbol || "—")}</strong><span class="symbol-sub">${escapeHtml(s.symbol || "")}</span></td>
      <td>${directionTag(s.direction, s.triggered)}</td>
      <td>${escapeHtml(safeVal(det.entry_price))}</td>
      <td>${escapeHtml(safeVal(s.price))}</td>
      <td>${escapeHtml(safeVal(det.ma20_5m))}</td>
      <td>${escapeHtml(safeVal(det.ma30_5m))}</td>
      <td>${escapeHtml(safeVal(det.ma60_5m))}</td>
      <td>${levelTag}</td>
      <td>${escapeHtml(det.pnl_pct != null ? `${Number(det.pnl_pct) >= 0 ? "+" : ""}${det.pnl_pct}%` : "—")}</td>
      <td class="pos-row-actions">
        <button class="detail-btn" type="button" data-index="${idx}">详情</button>
        <button class="pos-remove-btn" type="button" data-remove-idx="${idx}" title="移出止损监控" aria-label="移出">×</button>
      </td>
    </tr>`;
  });
  html += `</tbody></table>`;
  host.innerHTML = html;
  host.onclick = (e) => {
    const removeBtn = e.target.closest("[data-remove-idx]");
    if (removeBtn && host.contains(removeBtn)) {
      const idx = Number(removeBtn.dataset.removeIdx);
      if (!Number.isNaN(idx)) removePositionStop(signals[idx]);
      return;
    }
    const target = e.target.closest("[data-index]");
    if (!target || !host.contains(target)) return;
    const index = Number(target.dataset.index);
    if (!Number.isNaN(index)) showDetail(signals[index]);
  };
}

function renderSignals(slug) {
  if (slug === ALL_CONTRACTS_TAB) {
    renderAllContracts();
    return;
  }

  const host = $("signalTableHost");

  if (!scanData || !scanData.results) {
    if (slug === POSITION_STOP_SLUG && positionStopsList.length) {
      renderPositionStopSignals(host, getPositionStopDisplaySignals());
      return;
    }
    host.innerHTML = `<div class="empty-state"><strong>还没有扫描结果</strong><span>点击扫描信号，系统会读取监控品种并应用当前策略。</span></div>`;
    return;
  }

  const rawSignals = scanData.results[slug] || [];
  if (slug === POSITION_STOP_SLUG) {
    const displaySignals = getPositionStopDisplaySignals();
    if (displaySignals.length === 0) {
      host.innerHTML = `<div class="empty-state"><strong>暂无止损监控仓位</strong><span>在「全部合约」列表中右键合约，选择「加入做多止损」或「加入做空止损」。</span></div>`;
      return;
    }
    renderPositionStopSignals(host, displaySignals);
    return;
  }
  if (rawSignals.length === 0) {
    host.innerHTML = `<div class="empty-state"><strong>该策略暂无数据</strong><span>可能是品种列表为空，或数据采集尚未完成。</span></div>`;
    return;
  }

  const reg = loadAlertRegistry();
  const signals = getSignals(slug);
  if (signals.length === 0) {
    const emptyHint = hasRetainPolicy(slug)
      ? "本策略保留窗口内暂无触发"
      : "近期暂无触发信号";
    host.innerHTML = `<div class="empty-state"><strong>${emptyHint}</strong><span>各周期汇总请查看策略栏下方「近期触发」卡片。</span></div>`;
    return;
  }

  let html = `<table class="signal-table">
    <thead><tr>
      <th>提醒时间</th>
      <th>信号</th>
      <th>合约</th>
      <th>方向</th>
      <th>强度</th>
      <th title="相对昨结算/昨收的日涨跌幅，来自实时行情">日涨跌</th>
      <th>价格</th>
      <th>原因</th>
      <th>触发收益</th>
      <th>操作</th>
    </tr></thead><tbody>`;

  signals.forEach((s, idx) => {
    const rowSlug = resolveSignalSlug(s, slug);
    const basisHint = s.change_pct_basis ? ` (${s.change_pct_basis})` : "";
    const alertAt = formatSignalAlertTime(rowSlug, s.symbol, s, reg);
    const entry = reg[alertRegistryKey(rowSlug, s.symbol)];
    const triggerPrice = entry?.triggerPrice ?? entry?.snapshot?.price;
    const sumCell = summaryCellRender(s);
    html += `<tr class="${signalRowClass(s, rowSlug)}" data-index="${idx}">
      <td class="time-cell">${escapeHtml(alertAt)}</td>
      <td>${triggerTag(s, rowSlug)}</td>
      <td><strong>${escapeHtml(s.contract_name || s.symbol || "—")}</strong><span class="symbol-sub">${escapeHtml(s.symbol || "")}</span></td>
      <td>${directionTag(s.direction, s.triggered)}</td>
      <td>${strengthHtml(s.confidence)}</td>
      <td>${escapeHtml(formatPct(s.change_pct) + (s.change_pct != null ? basisHint : ""))}</td>
      <td>${escapeHtml(safeVal(s.price))}</td>
      <td class="${sumCell.class}">${sumCell.html}</td>
      ${formatTriggerReturnHtml(s.direction, triggerPrice, s.price)}
      <td><button class="detail-btn" type="button" data-index="${idx}">详情</button></td>
    </tr>`;
  });

  html += `</tbody></table><div class="mobile-card-list">`;
  signals.forEach((s, idx) => {
    const rowSlug = resolveSignalSlug(s, slug);
    const basisHint = s.change_pct_basis ? ` (${s.change_pct_basis})` : "";
    const alertAt = formatSignalAlertTime(rowSlug, s.symbol, s, reg);
    const cardSum = summaryCellRender(s, "signal-card-summary");
    html += `<article class="signal-card ${signalRowClass(s, rowSlug)}" data-index="${idx}">
      <div class="signal-card-head">
        <div class="signal-card-title">
          <strong>${escapeHtml(s.contract_name || s.symbol || "—")}</strong>
          <span class="symbol-sub">${escapeHtml(s.symbol || "")}</span>
          <span class="symbol-sub">提醒 ${escapeHtml(alertAt)}</span>
        </div>
        ${triggerTag(s, rowSlug)}
      </div>
      <div class="signal-card-grid">
        <div><span>方向</span>${directionTag(s.direction, s.triggered)}</div>
        <div><span>强度</span><strong>${escapeHtml(String(s.confidence || "—"))}</strong></div>
        <div><span>日涨跌</span><strong>${escapeHtml(formatPct(s.change_pct) + (s.change_pct != null ? basisHint : ""))}</strong></div>
        <div><span>价格</span><strong>${escapeHtml(safeVal(s.price))}</strong></div>
      </div>
      <p class="${cardSum.class}">${cardSum.html}</p>
      <button class="detail-btn" type="button" data-index="${idx}">查看详情</button>
    </article>`;
  });
  html += `</div>`;

  host.innerHTML = html;
  host.onclick = (e) => {
    const target = e.target.closest("[data-index]");
    if (!target || !host.contains(target)) return;
    const index = Number(target.dataset.index);
    if (!Number.isNaN(index)) showDetail(signals[index]);
  };
}

function createDemoTimeline() {
  const today = new Date().toISOString().slice(0, 10);
  return {
    ok: true,
    enabled: true,
    date: today,
    sessions: [
      { id: "morning1", label: "上午一", start: "09:00", end: "10:15", duration_minutes: 75 },
      { id: "morning2", label: "上午二", start: "10:30", end: "11:30", duration_minutes: 60 },
      { id: "afternoon", label: "下午", start: "13:30", end: "15:00", duration_minutes: 90 },
      { id: "night", label: "夜盘", start: "21:00", end: "23:00", duration_minutes: 120 },
    ],
    total_duration_minutes: 345,
    horizons: [5, 15, 30, 60, 90, 120],
    now_marker: { session_id: "morning1", session_pct: 0.45 },
    events: [
      {
        id: 1,
        ts: `${today} 10:15:00`,
        time: "10:15",
        session_id: "morning1",
        session_pct: 0.5,
        strategy_slug: "guillotine_enhanced",
        strategy_name: "断头铡刀·增强版",
        contract_name: "焦煤主连",
        symbol: "DCE.jm2609",
        direction: "做空",
        trigger_price: 1126.5,
        summary: "ATR 扩张且跌破支撑",
      },
      {
        id: 2,
        ts: `${today} 14:05:00`,
        time: "14:05",
        session_id: "afternoon",
        session_pct: 0.39,
        strategy_slug: "sharp_drop_volume_5m",
        strategy_name: "急跌放量·5分钟",
        contract_name: "沪银主连",
        symbol: "SHFE.ag2608",
        direction: "做空",
        trigger_price: 8236,
        summary: "15min 急跌放量",
      },
    ],
  };
}

async function loadTimeline() {
  if (isFilePreview) return;
  try {
    const res = await fetch("/api/trigger-timeline");
    const data = await parseJsonResponse(res);
    if (data.ok) {
      timelineData = data;
      renderTimeline(data);
      if (data.enabled) {
        const reg = loadAlertRegistry();
        if (hydrateAlertRegistryFromTimeline(reg, data.events || [])) {
          saveAlertRegistry(reg);
        }
        if (scanData) {
          syncAlertRegistry(scanData);
          refreshTriggerDisplayFromRegistry();
        }
      }
    }
  } catch (e) {
    console.warn("加载时间线失败", e);
    const host = $("timelineTrack");
    if (host) {
      host.innerHTML = `<div class="timeline-empty meta-text">时间线加载失败</div>`;
    }
  }
}

function timelineEventInLane(ev, lane) {
  if (lane === "long") return isLongDirection(ev.direction);
  if (lane === "short") return isShortDirection(ev.direction);
  return false;
}

function renderTimelineLaneSegments(sessions, eventsBySession, lane, nowSess, nowMarker, showLabels = true) {
  let html = "";
  sessions.forEach((sess) => {
    const isActive = sess.id === nowSess;
    const laneEvents = (eventsBySession[sess.id] || []).filter((ev) => timelineEventInLane(ev, lane));
    const compactCls = showLabels ? "" : " timeline-segment-compact";
    html += `<div class="timeline-segment${compactCls}${isActive ? " active" : ""}" data-session="${escapeHtml(sess.id)}">`;
    if (showLabels) {
      html += `<span class="timeline-segment-label">${escapeHtml(sess.label)}<span class="timeline-segment-range">${escapeHtml(sess.start)}–${escapeHtml(sess.end)}</span></span>`;
    }
    html += `<div class="timeline-segment-bar"></div>`;

    if (isActive && nowMarker) {
      const pct = Math.max(0, Math.min(100, nowMarker.session_pct * 100));
      html += `<span class="timeline-now" style="left:calc(6px + (100% - 12px) * ${pct / 100})" title="当前时刻"></span>`;
    }

    laneEvents.forEach((ev) => {
      const pct = Math.max(2, Math.min(98, (ev.session_pct || 0) * 100));
      const periodKey = timelineBarPeriodKey(ev.strategy_slug);
      const periodText = timelinePeriodLabel(periodKey);
      const title = `${ev.time}${periodText ? ` [${periodText}]` : ""} ${ev.contract_name || ev.symbol} · ${ev.strategy_name || ""}`;
      html += `<button type="button" class="${timelineMarkerClasses(ev)}" style="left:calc(6px + (100% - 12px) * ${pct / 100})" data-event-id="${ev.id}" title="${escapeHtml(title)}" aria-label="${escapeHtml(title)}">${timelineMarkerGlyph(periodKey)}</button>`;
    });

    html += `</div>`;
  });
  return html;
}

function renderTimeline(data) {
  const host = $("timelineTrack");
  const dateEl = $("timelineDate");
  if (!host) return;

  if (!data?.enabled) {
    host.innerHTML = `<div class="timeline-empty meta-text">触发追踪未启用（config.yaml → trigger_tracking.enabled）</div>`;
    return;
  }

  const sessions = data.sessions || [];
  if (sessions.length === 0) {
    host.innerHTML = `<div class="timeline-empty meta-text">未配置交易时段</div>`;
    return;
  }

  if (dateEl) {
    dateEl.textContent = `${data.date || "今日"} 触发时间线`;
  }
  renderTimelineLegend();

  const eventsBySession = {};
  (data.events || []).forEach((ev) => {
    if (!eventsBySession[ev.session_id]) eventsBySession[ev.session_id] = [];
    eventsBySession[ev.session_id].push(ev);
  });

  const nowSess = data.now_marker?.session_id;
  const nowMarker = data.now_marker;
  const lanes = [
    { id: "long", label: "做多", className: "timeline-lane-long" },
    { id: "short", label: "做空", className: "timeline-lane-short" },
  ];

  let html = `<div class="timeline-lanes">`;
  lanes.forEach((lane, laneIdx) => {
    html += `<div class="timeline-lane ${lane.className}">`;
    html += `<span class="timeline-lane-label">${lane.label}</span>`;
    html += `<div class="timeline-lane-track">`;
    html += renderTimelineLaneSegments(
      sessions,
      eventsBySession,
      lane.id,
      nowSess,
      nowMarker,
      laneIdx === 0,
    );
    html += `</div></div>`;
  });
  html += `</div>`;

  if ((data.events || []).length === 0) {
    html += `<div class="timeline-empty meta-text timeline-empty-overlay">今日暂无触发记录</div>`;
  }

  host.innerHTML = html;
  host.style.position = "relative";

  host.querySelectorAll(".timeline-marker").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.dataset.eventId);
      if (!Number.isNaN(id)) showTriggerDetail(id, btn);
    });
  });
}

function formatHorizonLabel(minutes) {
  if (minutes < 60) return `${minutes}分钟`;
  if (minutes === 60) return "1小时";
  if (minutes === 90) return "1.5小时";
  if (minutes === 120) return "2小时";
  return `${minutes}分钟`;
}

function resolveValidationReturnPct(pct, direction, triggerPrice, validationPrice) {
  const computed = computeTriggerReturnPct(direction, triggerPrice, validationPrice);
  if (computed != null && !Number.isNaN(computed)) return computed;
  if (pct == null || Number.isNaN(Number(pct))) return null;
  const raw = Number(pct);
  if (isShortDirection(direction)) return -raw;
  if (isLongDirection(direction)) return raw;
  return raw;
}

function formatValidationChange(pct, direction, triggerPrice, validationPrice) {
  const v = resolveValidationReturnPct(pct, direction, triggerPrice, validationPrice);
  return formatReturnPctSpan(v) || "—";
}

async function showTriggerDetail(eventId, anchorEl) {
  let ev = (timelineData?.events || []).find((e) => e.id === eventId);

  if (!isFilePreview) {
    try {
      const res = await fetch(`/api/trigger-events/${eventId}`);
      const data = await parseJsonResponse(res);
      if (data.ok && data.event) ev = data.event;
    } catch (e) {
      console.warn("加载触发详情失败", e);
    }
  }

  if (!ev) {
    showToast("无法加载触发详情", "error");
    return;
  }

  $("triggerTitle").textContent = `${ev.contract_name || ev.symbol} · ${ev.time || ""}`;

  let html = `<dl class="detail-dl">`;
  const rows = [
    ["策略", ev.strategy_name || ev.strategy_slug, false],
    ["合约", ev.symbol, false],
    ["方向", directionTag(ev.direction, true), true],
    ["触发价", safeVal(ev.trigger_price), false],
    ["触发时刻", ev.ts, false],
    ["摘要", ev.summary, false],
  ];
  rows.forEach(([k, v, rawHtml]) => {
    const valueHtml = rawHtml ? v : escapeHtml(String(v ?? "—"));
    html += `<dt>${escapeHtml(k)}</dt><dd>${valueHtml}</dd>`;
  });
  html += `</dl>`;

  const vals = ev.validations || [];
  if (vals.length > 0) {
    html += `<h3 class="detail-subhead">事后验证</h3><table class="validation-table"><thead><tr><th>时点</th><th>价格</th><th>策略收益</th><th>状态</th></tr></thead><tbody>`;
    vals.forEach((v) => {
      const status =
        v.status === "done"
          ? "完成"
          : v.status === "missed"
            ? "缺数据"
            : v.status === "stale"
              ? "快照过期"
              : "待验证";
      const statusCls = v.status === "done" ? "" : "pending";
      html += `<tr>
        <td>${escapeHtml(formatHorizonLabel(v.horizon_minutes))}</td>
        <td>${escapeHtml(safeVal(v.price))}</td>
        <td>${formatValidationChange(v.change_from_trigger_pct, ev.direction, ev.trigger_price, v.price)}</td>
        <td class="${statusCls}">${escapeHtml(status)}</td>
      </tr>`;
    });
    html += `</tbody></table>`;
  } else if (!isFilePreview) {
    html += `<p class="meta-text" style="margin-top:10px">验证任务将在触发后 5/15/30/60/90/120 分钟自动执行</p>`;
  }

  $("triggerContent").innerHTML = html;
  $("triggerBackdrop").style.display = "block";
  $("triggerPopover").style.display = "block";
  positionTriggerPopover(anchorEl);
}

function positionTriggerPopover(anchorEl) {
  const panel = $("triggerPopover");
  const margin = 8;
  const rect = anchorEl?.getBoundingClientRect?.();
  const panelW = panel.offsetWidth || 380;
  const panelH = panel.offsetHeight || 320;
  const viewportW = window.innerWidth;
  const viewportH = window.innerHeight;

  let top = margin;
  let left = margin;
  if (rect) {
    top = rect.bottom + margin;
    left = rect.left + rect.width / 2 - panelW / 2;
    if (top + panelH > viewportH - margin) {
      top = Math.max(margin, rect.top - panelH - margin);
    }
  }

  left = Math.max(margin, Math.min(left, viewportW - panelW - margin));
  top = Math.max(margin, Math.min(top, viewportH - panelH - margin));
  panel.style.top = `${Math.round(top)}px`;
  panel.style.left = `${Math.round(left)}px`;
}

function closeTriggerPopover() {
  if ($("triggerPopover")) $("triggerPopover").style.display = "none";
  if ($("triggerBackdrop")) $("triggerBackdrop").style.display = "none";
}

function appendTabBadge(btn, count, kind) {
  if (count <= 0) return;
  const badge = document.createElement("span");
  badge.className = `badge badge-${kind}`;
  badge.textContent = formatBadgeCount(count);
  badge.title = `当前 ${count} 个触发信号`;
  btn.appendChild(badge);
}

function updateTabBadges() {
  if (!scanData || !scanData.results) return;
  const reg = loadAlertRegistry();

  document.querySelectorAll("#strategyTabs .tab-btn").forEach((btn) => {
    const slug = btn.dataset.slug;
    if (!slug || slug === ALL_CONTRACTS_TAB) return;
    btn.querySelectorAll(".badge").forEach((b) => b.remove());
    if (hasRetainPolicy(slug)) {
      const rows = collectDisplayTriggersForSlug(slug, reg);
      const triggered = rows.filter((s) => {
        const rowSlug = s._listSlug || slug;
        return effectiveSignalState(s, rowSlug, reg) === "triggered";
      }).length;
      appendTabBadge(btn, triggered, "trigger");
    } else {
      appendTabBadge(btn, countLiveTriggered(scanData.results[slug] || []), "trigger");
    }
  });
}

function showDetail(signal) {
  if (!signal) return;
  $("detailTitle").textContent = signal.contract_name || signal.symbol || "合约明细";
  const basisHint = signal.change_pct_basis ? ` (${signal.change_pct_basis})` : "";
  const items = [
    ["合约代码", signal.symbol || "—", false],
    ["方向", directionTag(signal.direction, signal.triggered), true],
    ["信号状态", (() => {
      const st = effectiveSignalState(signal, signal.strategy_slug || currentTab, loadAlertRegistry());
      if (st === "triggered") return "触发";
      return "未触发";
    })(), false],
    ["价格", safeVal(signal.price), false],
    ["日涨跌", formatPct(signal.change_pct) + (signal.change_pct != null ? basisHint : ""), false],
    ["强度", signal.confidence || "—", false],
    ["提醒时间", formatSignalAlertTime(signal.strategy_slug || currentTab, signal.symbol, signal), false],
    ["扫描时间", signal.scan_time || scanData?.scan_time || "—", false],
  ];

  const detailEntries = signal.details && typeof signal.details === "object"
    ? Object.entries(signal.details).slice(0, 12)
    : [];

  const showRemove = signal.strategy_slug === POSITION_STOP_SLUG || currentTab === POSITION_STOP_SLUG;
  const removeBtn = showRemove
    ? `<div class="detail-actions"><button type="button" class="btn-danger btn-small" id="detailRemoveStopBtn">移出止损监控</button></div>`
    : "";
  const sumCell = summaryCellRender(signal, "detail-summary");

  $("detailContent").innerHTML = `
    <div class="detail-grid">
      ${items.map(([label, value, rawHtml]) => `<div class="detail-item"><span class="label">${escapeHtml(label)}</span><span class="value">${rawHtml ? value : escapeHtml(value)}</span></div>`).join("")}
      ${detailEntries.map(([label, value]) => `<div class="detail-item"><span class="label">${escapeHtml(label)}</span><span class="value">${escapeHtml(value)}</span></div>`).join("")}
    </div>
    <div class="${sumCell.class}">${sumCell.html}</div>
    ${removeBtn}
  `;
  const rm = $("detailRemoveStopBtn");
  if (rm) rm.addEventListener("click", () => removePositionStop(signal));
  $("detailPanel").style.display = "block";
  $("detailPanel").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function closeDetail() {
  $("detailPanel").style.display = "none";
}

function startAutoRefresh() {
  stopAutoRefresh();
  if (!isMarketActive()) {
    $("refreshCountdown").textContent = "休市";
    return;
  }
  resetCountdown();
  autoRefreshTimer = setInterval(() => {
    if (!isMarketActive()) {
      syncAutoRefreshWithSession();
      return;
    }
    runScan();
  }, AUTO_REFRESH_SECONDS * 1000);
  countdownTimer = setInterval(() => {
    if (!isMarketActive()) {
      $("refreshCountdown").textContent = "休市";
      return;
    }
    secondsUntilRefresh = Math.max(0, secondsUntilRefresh - 1);
    $("refreshCountdown").textContent = `${secondsUntilRefresh}s`;
    if (scanData) {
      const info = $("scanInfo");
      const first = info.querySelector("span:first-child")?.innerHTML || "";
      info.innerHTML = `${first ? `<span>${first}</span>` : ""}<span>下次刷新约 ${secondsUntilRefresh}s 后</span>`;
    }
  }, 1000);
}

function syncAutoRefreshWithSession() {
  const wantsRefresh = $("autoRefresh")?.checked;
  const active = isMarketActive();
  if (wantsRefresh && active) {
    if (!autoRefreshTimer) startAutoRefresh();
    return;
  }
  if (autoRefreshTimer) stopAutoRefresh();
  if (wantsRefresh && !active) {
    $("refreshCountdown").textContent = "休市";
    if (scanData) {
      setScanInfo(
        scanData.scan_time ? `上次扫描 ${scanData.scan_time}` : marketIdleLabel(),
        `自动刷新已暂停（${marketIdleLabel()}；开市时段：${tradingSessionHint()}）`
      );
    }
  }
}

function stopAutoRefresh() {
  if (autoRefreshTimer) clearInterval(autoRefreshTimer);
  if (countdownTimer) clearInterval(countdownTimer);
  autoRefreshTimer = null;
  countdownTimer = null;
  $("refreshCountdown").textContent = "关闭";
  secondsUntilRefresh = AUTO_REFRESH_SECONDS;
}

function resetCountdown() {
  secondsUntilRefresh = AUTO_REFRESH_SECONDS;
  $("refreshCountdown").textContent = `${secondsUntilRefresh}s`;
}

function toggleAutoRefresh() {
  if ($("autoRefresh").checked) {
    if (isMarketActive()) {
      startAutoRefresh();
      setScanInfo("自动刷新已开启", `交易时段内每 ${AUTO_REFRESH_SECONDS}s 刷新`);
    } else {
      $("refreshCountdown").textContent = "休市";
      setScanInfo(marketIdleLabel(), `开市后将自动刷新（${tradingSessionHint()}）`);
    }
  } else {
    stopAutoRefresh();
    if (scanData) setScanInfo("自动刷新已关闭", "需要更新时可手动扫描");
  }
}

function openAddStrategyModal() {
  $("newStrategySlug").value = "";
  $("newStrategyName").value = "";
  $("newStrategyDesc").value = "";
  $("newStrategyParams").value = "";
  $("addStrategyStatus").textContent = "";
  $("addStrategyStatus").className = "editor-status";
  $("addStrategyOverlay").style.display = "flex";
  $("newStrategySlug").focus();
}

function closeAddStrategyModal() {
  $("addStrategyOverlay").style.display = "none";
}

async function createStrategy() {
  const slug = $("newStrategySlug").value.trim().toLowerCase();
  const name = $("newStrategyName").value.trim() || slug;
  const description = $("newStrategyDesc").value.trim();
  const params_yaml = $("newStrategyParams").value.trim();

  if (!slug) {
    $("addStrategyStatus").textContent = "请填写策略标识";
    $("addStrategyStatus").className = "editor-status error";
    return;
  }

  if (isFilePreview) {
    if (strategies[slug]) {
      $("addStrategyStatus").textContent = "该策略标识已存在";
      $("addStrategyStatus").className = "editor-status error";
      return;
    }
    strategies[slug] = { name, description: description || "静态预览策略" };
    scanData.results[slug] = [];
    $("strategyCount").textContent = Object.keys(strategies).length;
    currentTab = slug;
    buildTabs();
    closeAddStrategyModal();
    showToast(`已在预览中创建策略「${name}」`, "success");
    return;
  }

  $("confirmAddBtn").disabled = true;
  $("addStrategyStatus").textContent = "创建中...";
  $("addStrategyStatus").className = "editor-status";

  if (serverApiVersion < 2) {
    $("addStrategyStatus").textContent = "服务端未更新，请先重启 python dashboard/server.py";
    $("addStrategyStatus").className = "editor-status error";
    showServerOutdatedBanner();
    $("confirmAddBtn").disabled = false;
    return;
  }

  try {
    const res = await fetch("/api/strategies", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ slug, name, description, params_yaml }),
    });
    const data = await parseJsonResponse(res);
    if (data.ok) {
      strategies = data.strategies || strategies;
      $("strategyCount").textContent = Object.keys(strategies).length;
      currentTab = data.slug;
      buildTabs();
      closeAddStrategyModal();
      showToast(`策略「${name}」已创建`, "success");
      openEditor(data.slug);
      runScan();
    } else {
      $("addStrategyStatus").textContent = data.error || "创建失败";
      $("addStrategyStatus").className = "editor-status error";
    }
  } catch (e) {
    $("addStrategyStatus").textContent = e.message;
    $("addStrategyStatus").className = "editor-status error";
  } finally {
    $("confirmAddBtn").disabled = false;
  }
}

function showServerOutdatedBanner() {
  let el = document.getElementById("serverOutdatedBanner");
  if (!el) {
    el = document.createElement("div");
    el.id = "serverOutdatedBanner";
    el.className = "outdated-banner";
    el.innerHTML =
      "看板服务版本过旧，无法添加/删除策略。请在项目目录重新运行：" +
      "<code>python dashboard/server.py</code> 后按 Ctrl+F5 刷新页面。";
    document.querySelector(".shell")?.prepend(el);
  }
}

async function openParamsModal(slug) {
  paramsSlug = slug;
  const s = strategies[slug] || {};
  $("paramsTitle").textContent = `${s.name || slug} · 参数`;
  $("paramsPath").textContent = `config.yaml -> strategies.${slug}`;
  $("paramsEditor").value = "";
  $("paramsStatus").textContent = "";
  $("paramsStatus").className = "editor-status";
  $("paramsOverlay").style.display = "flex";

  if (isFilePreview) {
    $("paramsEditor").value = "fast_ma: 5\nslow_ma: 10\nmin_volume_ratio: 0.8\n";
    $("paramsStatus").textContent = "预览模式不会写入 config.yaml";
    $("paramsEditor").focus();
    return;
  }

  try {
    const res = await fetch(`/api/strategy/${encodeURIComponent(slug)}/config`);
    const data = await parseJsonResponse(res);
    if (data.ok) {
      $("paramsEditor").value = data.params_yaml || "";
      $("paramsEditor").focus();
    } else {
      $("paramsStatus").textContent = data.error || "加载失败";
      $("paramsStatus").className = "editor-status error";
    }
  } catch (e) {
    $("paramsStatus").textContent = e.message;
    $("paramsStatus").className = "editor-status error";
  }
}

function closeParamsModal() {
  $("paramsOverlay").style.display = "none";
  paramsSlug = null;
}

async function saveStrategyParams() {
  if (!paramsSlug) return;
  const params_yaml = $("paramsEditor").value.trim();

  if (isFilePreview) {
    $("paramsStatus").textContent = "预览模式已模拟保存";
    $("paramsStatus").className = "editor-status success";
    showToast("预览模式已模拟保存参数", "success");
    closeParamsModal();
    return;
  }

  $("saveParamsBtn").disabled = true;
  $("paramsStatus").textContent = "保存中...";
  $("paramsStatus").className = "editor-status";

  try {
    const res = await fetch(`/api/strategy/${encodeURIComponent(paramsSlug)}/config`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ params_yaml }),
    });
    const data = await parseJsonResponse(res);
    if (data.ok) {
      $("paramsStatus").textContent = "已保存";
      $("paramsStatus").className = "editor-status success";
      showToast("策略参数已写入 config.yaml", "success");
      closeParamsModal();
    } else {
      $("paramsStatus").textContent = data.error || "保存失败";
      $("paramsStatus").className = "editor-status error";
    }
  } catch (e) {
    $("paramsStatus").textContent = e.message;
    $("paramsStatus").className = "editor-status error";
  } finally {
    $("saveParamsBtn").disabled = false;
  }
}

function openDeleteModal(slug, name) {
  pendingDeleteSlug = slug;
  $("deleteTitle").textContent = `删除策略「${name}」`;
  $("deletePath").textContent = `${slug}.py + config.yaml`;
  $("deleteConfirmInput").value = "";
  $("deleteHint").textContent = `请输入 ${slug} 后才能删除`;
  $("deleteStatus").textContent = "";
  $("deleteStatus").className = "editor-status";
  $("deleteOverlay").style.display = "flex";
  updateDeleteConfirmState();
  $("deleteConfirmInput").focus();
}

function closeDeleteModal() {
  $("deleteOverlay").style.display = "none";
  pendingDeleteSlug = null;
}

function updateDeleteConfirmState() {
  $("confirmDeleteBtn").disabled = $("deleteConfirmInput").value.trim() !== pendingDeleteSlug;
}

async function confirmDeleteStrategy() {
  if (!pendingDeleteSlug || $("deleteConfirmInput").value.trim() !== pendingDeleteSlug) return;
  const slug = pendingDeleteSlug;
  const name = strategies[slug]?.name || slug;

  if (isFilePreview) {
    delete strategies[slug];
    delete scanData.results[slug];
    $("strategyCount").textContent = Object.keys(strategies).length;
    currentTab = Object.keys(strategies)[0] || "";
    buildTabs();
    closeDeleteModal();
    showToast(`已在预览中删除策略「${name}」`, "success");
    return;
  }

  $("confirmDeleteBtn").disabled = true;
  $("deleteStatus").textContent = "删除中...";

  try {
    const res = await fetch(`/api/strategy/${encodeURIComponent(slug)}/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const data = await parseJsonResponse(res);
    if (data.ok) {
      strategies = data.strategies || {};
      $("strategyCount").textContent = Object.keys(strategies).length;
      if (editorSlug === slug) closeEditor(true);
      const keys = Object.keys(strategies);
      currentTab = keys[0] || "";
      buildTabs();
      closeDeleteModal();
      if (keys.length > 0) renderSignals(currentTab);
      else $("signalTableHost").innerHTML = `<div class="empty-state"><strong>暂无策略</strong><span>添加策略后即可开始监控。</span></div>`;
      showToast(`已删除策略「${name}」`, "success");
      runScan();
    } else {
      $("deleteStatus").textContent = data.error || "删除失败";
      $("deleteStatus").className = "editor-status error";
      updateDeleteConfirmState();
    }
  } catch (e) {
    $("deleteStatus").textContent = e.message;
    $("deleteStatus").className = "editor-status error";
    updateDeleteConfirmState();
  }
}

function openEditor(slug) {
  editorSlug = slug;
  editorOriginalCode = "";
  editorDirty = false;
  const s = strategies[slug] || {};
  const name = s.name || slug;
  $("editorTitle").textContent = `编辑 ${name}`;
  $("editorPath").textContent = "加载中...";
  $("editorModified").textContent = "最后修改: --";
  $("codeEditor").value = "// 加载中...";
  $("codeEditor").disabled = true;
  $("editorStatus").textContent = "";
  $("editorStatus").className = "editor-status";
  $("editorOverlay").style.display = "flex";
  updateEditorDirtyState();

  if (isFilePreview) {
    editorOriginalCode = `class ${slug.split("_").map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join("")}Strategy:\n    \"\"\"${s.description || "静态预览策略"}\"\"\"\n\n    def compute(self, symbol, contract_name, kline_data):\n        # 这里展示策略编辑器的预览状态\n        return None\n`;
    $("codeEditor").value = editorOriginalCode;
    $("editorPath").textContent = `src/quant_strategies/strategies/${slug}.py`;
    $("editorModified").textContent = `最后修改: ${new Date().toLocaleString("zh-CN")}`;
    $("editorStatus").textContent = "预览模式不会写入文件";
    $("codeEditor").disabled = false;
    $("codeEditor").focus();
    return;
  }

  fetch(`/api/strategy/${encodeURIComponent(slug)}/source`)
    .then((r) => parseJsonResponse(r))
    .then((data) => {
      if (data.ok) {
        editorOriginalCode = data.code || "";
        $("codeEditor").value = editorOriginalCode;
        $("editorPath").textContent = data.file_path || "";
        const modTime = data.modified ? new Date(data.modified).toLocaleString("zh-CN") : "--";
        $("editorModified").textContent = `最后修改: ${modTime}`;
        editorDirty = false;
        updateEditorDirtyState();
      } else {
        $("codeEditor").value = `// 加载失败: ${data.error || "未知错误"}`;
        $("editorStatus").textContent = "加载失败";
        $("editorStatus").className = "editor-status error";
      }
    })
    .catch((err) => {
      $("codeEditor").value = `// 网络错误: ${err.message}`;
      $("editorStatus").textContent = "网络错误";
      $("editorStatus").className = "editor-status error";
    })
    .finally(() => {
      $("codeEditor").disabled = false;
      $("codeEditor").focus();
    });
}

function updateEditorDirtyState() {
  if (!editorSlug) return;
  if (editorDirty) {
    $("editorStatus").textContent = "有未保存修改";
    $("editorStatus").className = "editor-status";
  } else if ($("editorStatus").textContent === "有未保存修改") {
    $("editorStatus").textContent = "";
  }
}

function requestCloseEditor() {
  if (editorDirty && !confirm("有未保存修改，确定关闭编辑器吗？")) return;
  closeEditor(true);
}

function closeEditor(force = false) {
  if (!force && editorDirty && !confirm("有未保存修改，确定关闭编辑器吗？")) return;
  $("editorOverlay").style.display = "none";
  editorSlug = null;
  editorOriginalCode = "";
  editorDirty = false;
  $("editorStatus").textContent = "";
  $("editorStatus").className = "editor-status";
}

async function saveEditor() {
  if (!editorSlug) return;
  const code = $("codeEditor").value;
  const slug = editorSlug;

  $("editorStatus").textContent = "保存中...";
  $("editorStatus").className = "editor-status";
  $("saveBtn").disabled = true;

  try {
    const res = await fetch(`/api/strategy/${encodeURIComponent(slug)}/source`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
    });
    const data = await parseJsonResponse(res);
    if (data.ok) {
      editorOriginalCode = code;
      editorDirty = false;
      $("editorStatus").textContent = "保存成功";
      $("editorStatus").className = "editor-status success";
      $("editorModified").textContent = `最后修改: ${new Date().toLocaleString("zh-CN")}`;
      showToast(data.reload_signaled ? "策略已保存并等待重载" : "策略保存成功", "success");
      refreshStrategies();
    } else {
      $("editorStatus").textContent = `保存失败: ${data.error || "未知错误"}`;
      $("editorStatus").className = "editor-status error";
      showToast("保存失败", "error");
    }
  } catch (err) {
    $("editorStatus").textContent = `网络错误: ${err.message}`;
    $("editorStatus").className = "editor-status error";
    showToast("网络错误", "error");
  } finally {
    $("saveBtn").disabled = false;
  }
}

function reloadStrategies() {
  if (isFilePreview) {
    showToast("预览模式已模拟重载", "success");
    return;
  }

  const statusTarget = $("editorOverlay").style.display === "flex" ? $("editorStatus") : null;
  if (statusTarget) {
    statusTarget.textContent = "正在重载...";
    statusTarget.className = "editor-status";
  }
  $("reloadBtn").disabled = true;

  fetch("/api/worker/reload", { method: "POST" })
    .then((r) => parseJsonResponse(r))
    .then((data) => {
      if (data.ok) {
        if (statusTarget) {
          statusTarget.textContent = "策略已重载";
          statusTarget.className = "editor-status success";
        }
        showToast("策略已成功重载", "success");
      } else {
        if (statusTarget) {
          statusTarget.textContent = `重载失败: ${data.error || "未知错误"}`;
          statusTarget.className = "editor-status error";
        }
        showToast("重载失败", "error");
      }
    })
    .catch((err) => {
      if (statusTarget) {
        statusTarget.textContent = `网络错误: ${err.message}`;
        statusTarget.className = "editor-status error";
      }
      showToast("网络错误", "error");
    })
    .finally(() => {
      $("reloadBtn").disabled = false;
    });
}

async function parseJsonResponse(res) {
  const text = await res.text();
  try {
    return JSON.parse(text);
  } catch {
    if (text.trim().startsWith("<")) {
      throw new Error(
        res.status === 501
          ? "服务端不支持该接口，请重启 python dashboard/server.py"
          : `服务端返回了网页而非 JSON (HTTP ${res.status})，请重启看板服务`
      );
    }
    throw new Error(text.slice(0, 120) || `HTTP ${res.status}`);
  }
}

let toastTimer = null;

function showToast(msg, type = "success") {
  const el = $("toast");
  el.textContent = msg;
  el.className = `toast ${type}`;
  el.style.display = "block";
  clearTimeout(toastTimer);
  void el.offsetWidth;
  el.classList.add("show");
  toastTimer = setTimeout(() => {
    el.classList.remove("show");
    setTimeout(() => { el.style.display = "none"; }, 300);
  }, 3000);
}

function handleKeyboard(e) {
  if ((e.ctrlKey || e.metaKey) && e.key === "s") {
    if ($("editorOverlay").style.display === "flex") {
      e.preventDefault();
      saveEditor();
    }
  }
  if (e.key === "Escape") {
    if ($("triggerPopover")?.style.display === "block") closeTriggerPopover();
    else if ($("strategyMenu")?.style.display === "block") closeStrategyMenu();
    else if ($("deleteOverlay").style.display === "flex") closeDeleteModal();
    else if ($("paramsOverlay").style.display === "flex") closeParamsModal();
    else if ($("addStrategyOverlay").style.display === "flex") closeAddStrategyModal();
    else if ($("sectorPulseOverlay")?.style.display === "flex") closeSectorPulseModal();
    else if ($("editorOverlay").style.display === "flex") requestCloseEditor();
  }
}

document.addEventListener("DOMContentLoaded", init);

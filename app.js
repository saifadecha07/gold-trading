
// ── Toast Notification ────────────────────────────────────────────────────────
function showToast(message, type = 'error') {
  const container = document.getElementById('toastContainer');
  if (!container) return;
  const toast = document.createElement('div');
  toast.className = `toast ${type}`;
  let icon = 'ℹ️';
  if (type === 'error') icon = '❌';
  if (type === 'success') icon = '✅';
  if (type === 'warning') icon = '⚠️';
  toast.innerHTML = `<span>${icon}</span> <span>${message}</span>`;
  container.appendChild(toast);
  
  setTimeout(() => toast.classList.add('show'), 10);
  
  setTimeout(() => {
    toast.classList.remove('show');
    setTimeout(() => toast.remove(), 300);
  }, 3000);
}

// ── Config──────────────────────────────────────────────────────────────────
const API = "";          // same origin
let currentTF  = "4H";
let sparklines = {};
let marketData = null;

const TF_TV_MAP = { "30M": "30", "1H": "60", "4H": "240", "D1": "D", "W1": "W" };

// ── Dashboard TradingView chart ──────────────────────────────────────────────
function initDashTvChart(tvInterval) {
  const wrap = document.getElementById("dashTvContainer");
  if (!wrap) return;
  wrap.innerHTML = `
    <div class="tradingview-widget-container" style="height:100%">
      <div class="tradingview-widget-container__widget" style="height:calc(100% - 26px);width:100%"></div>
      <div style="font-size:11px;color:#aaa;padding-top:4px;text-align:right;">
        <a href="https://www.tradingview.com/" rel="noopener" target="_blank" style="color:#aaa;">TradingView</a>
      </div>
    </div>`;
  const s = document.createElement("script");
  s.type     = "text/javascript";
  s.src      = "https://s3.tradingview.com/external-embedding/embed-widget-advanced-chart.js";
  s.async    = true;
  s.textContent = JSON.stringify({
    autosize: true,
    symbol: "OANDA:XAUUSD",
    interval: tvInterval || "240",
    timezone: "Asia/Bangkok",
    theme: "light",
    style: "1",
    locale: "th",
    allow_symbol_change: false,
    hide_side_toolbar: false,
    studies: ["RSI@tv-basicstudies", "MAExp@tv-basicstudies"],
    support_host: "https://www.tradingview.com"
  });
  wrap.querySelector(".tradingview-widget-container").appendChild(s);
}

// ── Sparkline helper ─────────────────────────────────────────────────────────
function makeSparkline(id, values, color, fill = false) {
  const el = document.getElementById(id);
  if (!el) return;
  const ctx = el.getContext("2d");
  if (sparklines[id]) { sparklines[id].destroy(); }
  const clean = (values || []).filter(v => v != null);
  sparklines[id] = new Chart(ctx, {
    type: "line",
    data: {
      labels: clean.map((_, i) => i),
      datasets: [{
        data: clean, borderColor: color, borderWidth: 2,
        pointRadius: 0, fill: fill,
        backgroundColor: fill ? color.replace(")", ",.15)").replace("rgb","rgba") : "transparent",
        tension: 0.4,
      }]
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: false }, tooltip: { enabled: false } },
      scales: { x: { display: false }, y: { display: false } },
      animation: false,
    }
  });
}

// ── Update DOM from market data ──────────────────────────────────────────────
function applyMarket(d) {
  marketData = d;
  document.getElementById("updatedAt").textContent = d.updated_at || "--:--:--";

  // Prices
  const p = d.prices;
  document.getElementById("xauusd").textContent = p.xauusd?.toLocaleString("en-US", { minimumFractionDigits: 3 }) ?? "—";
  const chg = p.xauusd_change ?? 0;
  const chgEl = document.getElementById("xauusdChange");
  const chgIcon = document.getElementById("xauusdChangeIcon");
  const chgVal  = document.getElementById("xauusdChangeVal");
  chgEl.className = "stat-change " + (chg >= 0 ? "up" : "down");
  chgIcon.textContent = chg >= 0 ? "▲" : "▼";
  chgVal.textContent  = (chg >= 0 ? "+" : "") + chg.toFixed(3);

  // USD/THB
  const usdthb = d.macro?.usd_thb;
  document.getElementById("usdthb").textContent = typeof usdthb === "number" ? usdthb.toFixed(2) : usdthb ?? "—";
  const roc = d.macro?.roc_usd_thb ?? 0;
  const usdDir = document.getElementById("usdthbDir");
  const usdLbl = document.getElementById("usdthbLabel");
  const usdChgEl = document.getElementById("usdthbChange");
  if (typeof roc === "number" && roc > 0) {
    usdDir.textContent = "▲"; usdLbl.textContent = "บาทอ่อนค่า";
    usdChgEl.className = "stat-change down";
  } else {
    usdDir.textContent = "▼"; usdLbl.textContent = "บาทแข็งค่า";
    usdChgEl.className = "stat-change up";
  }

  // Gold Now
  document.getElementById("goldNow").textContent = p.gold_now_thb ? p.gold_now_thb.toLocaleString("th-TH") + " บาท" : "—";
  document.getElementById("buyBack").textContent  = p.buy_back_thb ? p.buy_back_thb.toLocaleString("th-TH") + " บาท" : "—";

  // Indicators
  const ind = d.indicators;

  // MA
  const isGolden = ind.ma_signal === "Golden Cross";
  document.getElementById("maSignal").textContent = isGolden ? "Golden Cross ↗" : "Death Cross ↘";
  document.getElementById("maSignal").style.color = isGolden ? "#22c55e" : "#ef4444";
  document.getElementById("maBorder").className = "ind-border " + (isGolden ? "border-green" : "border-red");
  document.getElementById("maDetail").textContent = `EMA14 (${ind.ema14}) ${isGolden ? ">" : "<"} EMA30 (${ind.ema30})`;

  // RSI
  const rsi = ind.rsi;
  document.getElementById("rsiVal").textContent = rsi ?? "—";
  document.getElementById("rsiLabel").textContent = rsi >= 70 ? "ซื้อมากเกิน (Overbought)" : rsi <= 30 ? "ขายมากเกิน (Oversold)" : "เป็นกลาง";

  // MACD
  const macdH = ind.macd_histogram;
  document.getElementById("macdVal").textContent = macdH != null ? macdH.toFixed(2) : "—";
  document.getElementById("macdLabel").textContent = `Histogram ${macdH >= 0 ? "บวก (Buy)" : "ลบ (Sell)"}`;
  document.getElementById("macdVal").style.color = macdH >= 0 ? "#22c55e" : "#ef4444";

  // ATR
  document.getElementById("atrVal").textContent = ind.atr ?? "—";

  // Fibonacci
  document.getElementById("fiboVal").textContent = (ind.fibo_pct ?? "—") + "%";
  document.getElementById("fiboDetail").textContent = `High:${ind.fibo_high} Low:${ind.fibo_low}`;

  // BB
  const bb = ind.bb_status;
  document.getElementById("bbStatus").textContent = bb;
  document.getElementById("bbStatus").style.color = bb === "Upper Band" ? "#ef4444" : bb === "Lower Band" ? "#22c55e" : "#3b82f6";
  document.getElementById("bbLabel").textContent = bb === "กลาง Band" ? "ปกติ" : bb === "Upper Band" ? "แนวต้านบน" : "แนวรับล่าง";

  // Macro
  const m = d.macro;
  document.getElementById("dxyVal").textContent = typeof m.dxy === "number" ? m.dxy.toFixed(2) : m.dxy ?? "—";
  document.getElementById("dxySignal").textContent = "ปรับเพิ่มขึ้น ↑";

  document.getElementById("us10yVal").textContent = typeof m.us10y === "number" ? m.us10y.toFixed(2) + "%" : m.us10y ?? "—";
  document.getElementById("us10ySignal").textContent = "ปรับลดลง ↓";

  const vix = m.vix;
  document.getElementById("vixVal").textContent = typeof vix === "number" ? vix.toFixed(1) : vix ?? "—";
  document.getElementById("vixSignal").textContent = vix > 25 ? "กังวลสูง (Safe Haven)" : "ตลาดสงบ";
  document.getElementById("vixSignal").className = "macro-signal " + (vix > 25 ? "signal-warn" : "signal-safe");

  document.getElementById("usdthbMacro").textContent = typeof m.usd_thb === "number" ? m.usd_thb.toFixed(2) : m.usd_thb ?? "—";
  const macroRoc = m.roc_usd_thb;
  const macroSigEl = document.getElementById("usdthbMacroSignal");
  if (typeof macroRoc === "number" && macroRoc > 0) {
    macroSigEl.textContent = "กดดันราคาทองไทย ↓"; macroSigEl.className = "macro-signal signal-up";
  } else {
    macroSigEl.textContent = "หนุนราคาทองไทย ↑"; macroSigEl.className = "macro-signal signal-down";
  }

  // ROC (14)
  const roc14 = ind.roc14;
  const rocEl  = document.getElementById("rocVal");
  const rocSub = document.getElementById("rocSub");
  if (roc14 != null) {
    rocEl.textContent = (roc14 >= 0 ? "+" : "") + roc14.toFixed(2) + "%";
    rocEl.style.color = roc14 >= 0 ? "#16a34a" : "#dc2626";
    rocSub.textContent = roc14 >= 0 ? "โมเมนตัมบวก (Buy)" : "โมเมนตัมลบ (Sell)";
  }

  // Sparklines from chart data (use close prices for MA sparkline)
  const closeVals = d.chart?.close ?? [];
  makeSparkline("sparkMA",   closeVals, "rgb(239,68,68)", true);
  makeSparkline("sparkRSI",  closeVals.map(() => rsi), "rgb(245,158,11)", true);
  makeSparkline("sparkMACD", closeVals, "rgb(59,130,246)", false);
  makeSparkline("sparkATR",  closeVals, "rgb(139,92,246)", true);
  makeSparkline("sparkROC",  closeVals, "rgb(168,85,247)", false);
}

// ── Fetch market data ────────────────────────────────────────────────────────
async function loadMarket() {
  try {
    const res  = await fetch(`${API}/api/market?tf=${currentTF}`);
    const json = await res.json();
    if (json.ok) {
      applyMarket(json.data);
    } else {
      showToast("เกิดข้อผิดพลาดในการดึงข้อมูลตลาด", "error"); console.error("[/api/market ERROR]", json.error);
      console.error("[/api/market TRACE]", json.trace);
    }
  } catch(e) {
    showToast("เชื่อมต่อเซิร์ฟเวอร์ไม่ได้ (Market)", "error"); console.error("Market fetch error", e);
  }
}

// ── Macro sparklines ─────────────────────────────────────────────────────────
async function loadMacroSparklines() {
  try {
    const res  = await fetch(`${API}/api/macro-sparklines`);
    const json = await res.json();
    if (!json.ok) return;
    const d = json.data;
    makeSparkline("sparkDXY",    d.dxy,    "rgb(239,68,68)",  true);
    makeSparkline("sparkUS10Y",  d.us10y,  "rgb(245,158,11)", true);
    makeSparkline("sparkVIX",    d.vix,    "rgb(59,130,246)", true);
    makeSparkline("sparkUSDTHB", d.usdthb, "rgb(139,92,246)", true);
  } catch(e) {
    showToast("เชื่อมต่อเซิร์ฟเวอร์ไม่ได้ (Macro)", "error"); console.error("Macro sparklines error", e);
  }
}

// ── News ─────────────────────────────────────────────────────────────────────
function renderNewsItems(items, elId) {
  const el = document.getElementById(elId);
  if (!items || items.length === 0) {
    el.innerHTML = '<div style="color:#ccc;font-size:13px;">ไม่มีข้อมูล</div>'; return;
  }
  el.innerHTML = items.map(n => {
    let sentHtml = "";
    if (n.sentiment) {
      const cls = n.sentiment.toLowerCase().includes("bull") ? "sentiment-bull"
                : n.sentiment.toLowerCase().includes("bear") ? "sentiment-bear" : "sentiment-neut";
      sentHtml = `<span class="${cls}">[${n.sentiment}]</span> `;
    }
    return `<div class="news-item">
      <a href="${n.url}" target="_blank" rel="noopener">${n.title}</a>
      <div class="news-meta">${sentHtml}${n.source} — ${n.date}</div>
    </div>`;
  }).join("");
}

async function loadNews() {
  try {
    const res  = await fetch(`${API}/api/news`);
    const json = await res.json();
    if (!json.ok) return;
    renderNewsItems(json.data.finnhub, "newsFinnhub");
    renderNewsItems(json.data.yahoo,   "newsYahoo");
  } catch(e) { showToast("เชื่อมต่อเซิร์ฟเวอร์ไม่ได้ (News)", "error"); console.error("News error", e); }
}

// ── Reasoning toggle ──────────────────────────────────────────────────────────
function toggleRsn(id) {
  const el = document.getElementById(id);
  const btn = el.nextElementSibling;
  if (!el || !btn) return;
  const full = el.dataset.full;
  if (btn.textContent === "แสดงทั้งหมด") {
    el.textContent = full;
    btn.textContent = "ย่อ";
  } else {
    el.textContent = full.slice(0, 120) + "…";
    btn.textContent = "แสดงทั้งหมด";
  }
}

// ── Trade History ─────────────────────────────────────────────────────────────
let _allTrades = [];
let _historyExpanded = false;

function _renderHistoryRows(trades) {
  const tbody = document.getElementById("historyBody");
  if (!trades.length) {
    tbody.innerHTML = '<tr><td colspan="6" style="color:#ccc;text-align:center;padding:20px;">ยังไม่มีประวัติ</td></tr>';
    return;
  }
  tbody.innerHTML = trades.map((t, idx) => {
    const cls = t.action === "BUY" ? "action-buy" : t.action === "SELL" ? "action-sell" : "action-hold";
    const ts  = _toThaiTime(t.timestamp);
    const rsn = t.reasoning ?? "";
    const short = rsn.length > 120 ? rsn.slice(0, 120) + "…" : rsn;
    const hasMore = rsn.length > 120;
    const rid = `rsn-${idx}`;
    const escapedFull = rsn.replace(/&/g,"&amp;").replace(/"/g,"&quot;");
    const escapedShort = short.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
    return `<tr>
      <td>${ts}</td>
      <td><span class="${cls}">${t.action}</span></td>
      <td>${t.stop_loss_price ?? "—"}</td>
      <td>${t.take_profit_price ?? "—"}</td>
      <td>${t.confidence_score != null ? (t.confidence_score * 100).toFixed(0) + "%" : "—"}</td>
      <td>
        <div class="reasoning-text" id="${rid}" data-full="${escapedFull}">${escapedShort}</div>
        ${hasMore ? `<span class="reasoning-toggle" onclick="toggleRsn('${rid}')">แสดงทั้งหมด</span>` : ""}
      </td>
    </tr>`;
  }).join("");
}

function toggleHistoryExpand() {
  _historyExpanded = !_historyExpanded;
  const btn = document.getElementById("historyToggleBtn");
  _renderHistoryRows(_historyExpanded ? _allTrades : _allTrades.slice(0, 5));
  btn.textContent = _historyExpanded ? "▲ ย่อลง" : "▼ ดูทั้งหมด";
}

async function loadHistory() {
  try {
    const res  = await fetch(`${API}/api/history`);
    const json = await res.json();
    if (!json.ok) return;
    _allTrades = (json.data.trades || []).slice().reverse();
    _historyExpanded = false;
    const showMore = document.getElementById("historyShowMore");
    const btn = document.getElementById("historyToggleBtn");
    if (_allTrades.length > 5) {
      showMore.style.display = "block";
      btn.textContent = "▼ ดูทั้งหมด";
    } else {
      showMore.style.display = "none";
    }
    _renderHistoryRows(_allTrades.slice(0, 5));
  } catch(e) { showToast("เชื่อมต่อเซิร์ฟเวอร์ไม่ได้ (History)", "error"); console.error("History error", e); }
}

// ── Timezone helper: UTC → Asia/Bangkok (UTC+7) ──────────────────────────────
function _toThaiTime(utcStr) {
  if (!utcStr) return "—";
  const iso = utcStr.includes("T") ? utcStr : utcStr.replace(" ", "T");
  const d = new Date(iso.includes("Z") || iso.includes("+") ? iso : iso + "Z");
  return d.toLocaleString("sv-SE", { timeZone: "Asia/Bangkok" });
}

// ── Latest Decision (auto) ────────────────────────────────────────────────────
let _lastDecisionId = null;

function _formatCountdown(isoStr) {
  if (!isoStr) return "";
  const diff = Math.round((new Date(isoStr) - Date.now()) / 1000);
  if (diff <= 0) return "กำลังวิเคราะห์...";
  const h = Math.floor(diff / 3600);
  const m = Math.floor((diff % 3600) / 60);
  const s = diff % 60;
  return `${String(h).padStart(2,"0")}:${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")}`;
}

let _nextRunIso = null;
setInterval(() => {
  const el = document.getElementById("recNextRun");
  if (el && _nextRunIso) el.textContent = `วิเคราะห์ครั้งถัดไป (30 นาที): ${_formatCountdown(_nextRunIso)}`;
}, 1000);

async function loadLatestDecision() {
  try {
    const res  = await fetch(`${API}/api/latest-decision`);
    if (!res.ok) {
      document.getElementById("recSub").textContent = "เกิดข้อผิดพลาด — ลองใหม่อีกครั้ง"; showToast("เกิดข้อผิดพลาดในการดึงข้อมูล AI", "error");
      return;
    }
    const json = await res.json();
    if (!json.ok) {
      document.getElementById("recSub").textContent = "เกิดข้อผิดพลาด — ลองใหม่อีกครั้ง"; showToast("เกิดข้อผิดพลาดในการดึงข้อมูล AI", "error");
      return;
    }
    const { decision: d, next_run_at, agent_status } = json.data;
    _nextRunIso = next_run_at;

    // ── แสดงสถานะ Gemini ──
    const recUpdatedEl = document.getElementById("recUpdated");
    if (agent_status?.state === "running") {
      document.getElementById("recSub").innerHTML =
        `<span style="color:#d4a017;">⏳ กำลังถาม Gemini... รอคำตอบอยู่</span>`;
      recUpdatedEl.textContent = "";
      // poll เร็วขึ้นทุก 5 วินาทีจนกว่าจะเสร็จ
      setTimeout(loadLatestDecision, 5000);
      return;
    }
    if (agent_status?.state === "error") {
      document.getElementById("recSub").innerHTML =
        `<span style="color:#dc2626;">❌ Gemini ตอบไม่สำเร็จ</span>`;
      recUpdatedEl.textContent = agent_status.error ?? "";
      return;
    }
    if (agent_status?.state === "success" && !d) {
      document.getElementById("recSub").textContent = "✅ Gemini ตอบสำเร็จ — กำลังโหลดผล...";
      return;
    }

    if (!d) {
      document.getElementById("recSub").textContent = "ยังไม่มีผลวิเคราะห์ — รอรอบแรก";
      return;
    }

    // Update badge
    const badge = document.getElementById("recBadge");
    badge.textContent = d.action;
    badge.className   = `rec-badge rec-${d.action}`;
    document.getElementById("recSub").textContent =
      `Confidence: ${d.confidence_score != null ? (d.confidence_score * 100).toFixed(0) + "%" : "—"}`;
    recUpdatedEl.textContent = `อัปเดตล่าสุด: ${_toThaiTime(d.timestamp)}`;

    // If new decision arrived, show modal
    if (d.id && d.id !== _lastDecisionId) {
      _lastDecisionId = d.id;
      document.getElementById("modalAction").textContent = d.action;
      document.getElementById("modalAction").style.color =
        d.action === "BUY" ? "#16a34a" : d.action === "SELL" ? "#dc2626" : "#d4a017";
      document.getElementById("modalSL").textContent      = d.stop_loss_price ?? "—";
      document.getElementById("modalTP").textContent      = d.take_profit_price ?? "—";
      document.getElementById("modalConf").textContent    =
        d.confidence_score != null ? (d.confidence_score * 100).toFixed(0) + "%" : "—";
      document.getElementById("modalReasoning").textContent = d.reasoning ?? "";
      document.getElementById("decisionOverlay").classList.add("show");
      loadHistory();
    }
  } catch(e) {
    console.error("Latest decision error", e);
    document.getElementById("recSub").textContent = "ไม่สามารถเชื่อมต่อ — กำลังลองใหม่..."; showToast("ไม่สามารถเชื่อมต่อระบบ AI ได้", "error");
  }
}

// ── Timeframe buttons ─────────────────────────────────────────────────────────
document.querySelectorAll(".tf-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tf-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    currentTF = btn.dataset.tf;
    loadMarket();
    initDashTvChart(TF_TV_MAP[currentTF] || "240");
  });
});

// ── Close modal on overlay click ──────────────────────────────────────────────
document.getElementById("decisionOverlay").addEventListener("click", function(e) {
  if (e.target === this) this.classList.remove("show");
});

// ── Init ──────────────────────────────────────────────────────────────────────
(async function init() {
  initDashTvChart("240");   // โหลด TradingView กราฟหลักก่อนเลย
  await loadMarket();
  loadMacroSparklines();
  loadNews();
  loadHistory();
  loadLatestDecision();
  // Auto-refresh market every 30 seconds
  setInterval(loadMarket, 1_800_000);
  setInterval(loadNews, 1_800_000);
  setInterval(loadLatestDecision, 120_000);
})();
// ── Tab switching ─────────────────────────────────────────────────────────────
function switchTab(name, btn) {
  document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
  document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
  document.getElementById("tab" + name).classList.add("active");
  btn.classList.add("active");
  if (name === "Portfolio")   loadPortfolio();
  if (name === "Transaction") { setDefaultTxnTime(); autoFillPrice(); loadTransactions(); }
  if (name === "GoldChart")   { initTvChart(); loadPredictionAccuracy(); }
}

// ── Portfolio cash ────────────────────────────────────────────────────────────
async function loadCash() {
  try {
    const res  = await fetch(`${API}/api/portfolio/cash`);
    const json = await res.json();
    if (!json.ok) return;
    const val   = json.data.cash_balance || 0;
    const valEl = document.getElementById("pfCashVal");
    if (valEl) valEl.textContent = val > 0 ? val.toLocaleString("th-TH") : "0";
  } catch(e) { showToast("ดึงข้อมูลเงินสดผิดพลาด", "error"); console.error("loadCash error", e); }
}

// ── Portfolio ─────────────────────────────────────────────────────────────────
async function loadPortfolio() {
  loadCash();
  try {
    const res  = await fetch(`${API}/api/portfolio`);
    const json = await res.json();
    if (!json.ok) return;
    const d = json.data;

    // ทองที่มี
    const goldEl  = document.getElementById("pfGold");
    const goldSub = document.getElementById("pfGoldSub");
    goldEl.textContent = d.total_gold > 0 ? d.total_gold.toFixed(4) : "0";
    if (goldSub && d.current_gold_thb && d.total_gold > 0)
      goldSub.textContent = `บาทน้ำหนัก · ราคาปัจจุบัน ${d.current_gold_thb.toLocaleString("th-TH")} บาท`;
    else if (goldSub)
      goldSub.textContent = "บาทน้ำหนัก";

    // กำไร / ขาดทุน
    const pnlEl    = document.getElementById("pfPnL");
    const pnlPctEl = document.getElementById("pfPnLPct");
    if (d.pnl_thb != null) {
      pnlEl.textContent    = (d.pnl_thb >= 0 ? "+" : "") + d.pnl_thb.toLocaleString("th-TH") + " บาท";
      pnlEl.className      = "pf-stat-big " + (d.pnl_thb >= 0 ? "pf-profit" : "pf-loss");
      pnlPctEl.textContent = (d.pnl_pct >= 0 ? "+" : "") + d.pnl_pct.toFixed(2) + "%";
    } else {
      pnlEl.textContent    = "—";
      pnlEl.className      = "pf-stat-big pf-neutral";
      pnlPctEl.textContent = "ยังไม่มี position";
    }
  } catch(e) { showToast("ดึงข้อมูลพอร์ตโฟลิโอผิดพลาด", "error"); console.error("Portfolio error", e); }
}

// ── Transactions ──────────────────────────────────────────────────────────────
function autoFillPrice() {
  const type    = document.getElementById("txnType").value;
  const priceEl = document.getElementById("txnPrice");
  const hintEl  = document.getElementById("txnPriceHint");
  if (!marketData) return;
  const p = type === "BUY" ? marketData.prices.gold_now_thb : marketData.prices.buy_back_thb;
  if (p) {
    priceEl.value = p;
    if (hintEl) hintEl.textContent = `${p.toLocaleString("th-TH")} บาท (ราคาปัจจุบันจากระบบ — ใส่ราคาจริงที่ซื้อ/ขายได้เลย)`;
    txnCalcFrom("price");
  }
}

// คำนวณ field ที่สามจาก 2 field ที่มี
function txnCalcFrom(changedField) {
  const wEl = document.getElementById("txnWeight");
  const pEl = document.getElementById("txnPrice");
  const tEl = document.getElementById("txnTotal");
  const sumEl = document.getElementById("txnSummary");

  const w = parseFloat(wEl.value);
  const p = parseFloat(pEl.value);
  const t = parseFloat(tEl.value);

  if (changedField === "weight" && !isNaN(w) && !isNaN(p) && p > 0) {
    tEl.value = Math.round(w * p);
  } else if (changedField === "total" && !isNaN(t) && !isNaN(p) && p > 0) {
    wEl.value = (t / p).toFixed(4);
  } else if (changedField === "price") {
    if (!isNaN(w) && w > 0) {
      tEl.value = Math.round(w * p);
    } else if (!isNaN(t) && t > 0 && !isNaN(p) && p > 0) {
      wEl.value = (t / p).toFixed(4);
    }
  }

  // อัปเดต summary
  const wFinal = parseFloat(wEl.value);
  const pFinal = parseFloat(pEl.value);
  const tFinal = parseFloat(tEl.value);
  if (!isNaN(wFinal) && !isNaN(pFinal) && !isNaN(tFinal) && wFinal > 0 && pFinal > 0) {
    sumEl.innerHTML = `<span style="color:#c8a84b; font-weight:700;">${wFinal.toFixed(4)} บาทน้ำหนัก</span> × <span style="font-weight:600;">${pFinal.toLocaleString("th-TH")} บาท</span> = <span style="color:#1a1a2e; font-weight:800;">${Math.round(tFinal).toLocaleString("th-TH")} บาท</span>`;
  } else {
    sumEl.textContent = "";
  }
}

function setDefaultTxnTime() {
  const el = document.getElementById("txnTimestamp");
  if (!el) return;
  const now = new Date();
  now.setMinutes(now.getMinutes() - now.getTimezoneOffset());
  el.value = now.toISOString().slice(0, 16);
}

async function loadTransactions() {
  try {
    const res  = await fetch(`${API}/api/transactions`);
    const json = await res.json();
    if (!json.ok) return;
    const txns  = json.data.transactions || [];
    const tbody = document.getElementById("txnBody");
    if (!txns.length) {
      tbody.innerHTML = '<tr><td colspan="7" style="color:#ccc;text-align:center;padding:20px;">ยังไม่มีรายการ</td></tr>';
      return;
    }
    tbody.innerHTML = txns.map(t => {
      const cls   = t.type === "BUY" ? "action-buy" : "action-sell";
      const label = t.type === "BUY" ? "ซื้อ" : "ขาย";
      const total = Math.round(t.gold_weight * t.price_per_unit).toLocaleString("th-TH");
      const ts    = t.timestamp ? t.timestamp.replace("T", " ").slice(0, 16) : "—";
      return `<tr>
        <td>${ts}</td>
        <td><span class="${cls}">${label}</span></td>
        <td>${t.gold_weight}</td>
        <td>${Number(t.price_per_unit).toLocaleString("th-TH")}</td>
        <td>${total}</td>
        <td>${t.note || "—"}</td>
        <td><button class="txn-delete" onclick="deleteTransaction(${t.id})">ลบ</button></td>
      </tr>`;
    }).join("");
  } catch(e) { showToast("ดึงข้อมูลประวัติการทำรายการผิดพลาด", "error"); console.error("Transactions error", e); }
}

async function submitTransaction() {
  const ts     = document.getElementById("txnTimestamp").value;
  const type   = document.getElementById("txnType").value;
  const weight = parseFloat(document.getElementById("txnWeight").value);
  const price  = parseFloat(document.getElementById("txnPrice").value);
  const note   = document.getElementById("txnNote").value.trim();
  const msgEl  = document.getElementById("txnFormMsg");

  if (!ts) {
    msgEl.style.color = "#ef4444";
    msgEl.textContent = "กรุณาเลือกวันที่/เวลาครับ";
    return;
  }
  if (isNaN(weight) || weight <= 0) {
    msgEl.style.color = "#ef4444";
    msgEl.textContent = "กรุณากรอกน้ำหนักทองให้ถูกต้องครับ";
    return;
  }
  if (isNaN(price) || price <= 0) {
    msgEl.style.color = "#ef4444";
    msgEl.textContent = "กรุณากรอกราคา/บาทน้ำหนักให้ถูกต้องครับ";
    return;
  }
  try {
    const res  = await fetch(`${API}/api/transactions`, {
      method:  "POST",
      headers: { "Content-Type": "application/json" },
      body:    JSON.stringify({ timestamp: ts, type, gold_weight: weight, price_per_unit: price, note }),
    });
    const json = await res.json();
    if (json.ok) {
      msgEl.style.color = "#22c55e";
      msgEl.textContent = "บันทึกสำเร็จ!"; showToast("บันทึกรายการสำเร็จ", "success");
      document.getElementById("txnWeight").value = "";
      document.getElementById("txnPrice").value  = "";
      document.getElementById("txnTotal").value  = "";
      document.getElementById("txnNote").value   = "";
      document.getElementById("txnSummary").textContent = "";
      setDefaultTxnTime();
      autoFillPrice();
      loadTransactions();
      loadPortfolio();
    } else {
      msgEl.style.color = "#ef4444";
      msgEl.textContent = "เกิดข้อผิดพลาด: " + json.error; showToast(json.error, "error");
    }
  } catch(e) {
    msgEl.style.color = "#ef4444";
    msgEl.textContent = "เกิดข้อผิดพลาด"; showToast("ไม่สามารถบันทึกรายการได้", "error");
  }
}

async function deleteTransaction(id) {
  if (!confirm("ต้องการลบรายการนี้ใช่ไหม?")) return;
  try {
    const res  = await fetch(`${API}/api/transactions/${id}`, { method: "DELETE" });
    const json = await res.json();
    if (json.ok) { loadTransactions(); loadPortfolio(); showToast("ลบรายการสำเร็จ", "success"); }
  } catch(e) { showToast("ลบรายการผิดพลาด", "error"); console.error("Delete error", e); }
}

// ── TradingView chart (init once) ────────────────────────────────────────────
let _tvLoaded = false;
function initTvChart() {
  if (_tvLoaded) return;
  _tvLoaded = true;
  const wrap = document.getElementById("tvWidgetContainer");
  wrap.innerHTML = `
    <div class="tradingview-widget-container" style="height:100%">
      <div class="tradingview-widget-container__widget" style="height:calc(100% - 30px);width:100%"></div>
      <div class="tradingview-widget-copyright" style="font-size:11px;color:#aaa;padding-top:4px;">
        <a href="https://www.tradingview.com/" rel="noopener" target="_blank">TradingView</a>
      </div>
    </div>`;
  const s = document.createElement("script");
  s.type  = "text/javascript";
  s.src   = "https://s3.tradingview.com/external-embedding/embed-widget-advanced-chart.js";
  s.async = true;
  s.textContent = JSON.stringify({
    autosize: true,
    symbol: "OANDA:XAUUSD",
    interval: "240",
    timezone: "Asia/Bangkok",
    theme: "light",
    style: "1",
    locale: "th",
    allow_symbol_change: true,
    hide_side_toolbar: false,
    studies: ["RSI@tv-basicstudies", "MAExp@tv-basicstudies"],
    support_host: "https://www.tradingview.com"
  });
  wrap.querySelector(".tradingview-widget-container").appendChild(s);
}

// ── Prediction accuracy ───────────────────────────────────────────────────────
let _predChart = null;

async function loadPredictionAccuracy() {
  // sync Thai gold price from market data (already loaded)
  if (marketData) {
    const p = marketData.prices;
    const gcBuy  = document.getElementById("gcGoldBuy");
    const gcSell = document.getElementById("gcGoldSell");
    if (gcBuy  && p.gold_now_thb)  gcBuy.textContent  = p.gold_now_thb.toLocaleString("th-TH") + " บาท";
    if (gcSell && p.buy_back_thb)  gcSell.textContent = p.buy_back_thb.toLocaleString("th-TH") + " บาท";
  }

  try {
    const res  = await fetch(`${API}/api/prediction-accuracy`);
    const json = await res.json();
    if (!json.ok) return;
    const { trades, summary } = json.data;

    // Stats cards
    const accEl  = document.getElementById("gcAccuracy");
    const accSub = document.getElementById("gcAccSub");
    if (summary.accuracy_pct != null) {
      accEl.textContent  = summary.accuracy_pct + "%";
      accEl.style.color  = summary.accuracy_pct >= 60 ? "#16a34a" : summary.accuracy_pct >= 40 ? "#f59e0b" : "#dc2626";
      accSub.textContent = `จาก ${summary.correct}/${summary.actionable} รายการ (BUY/SELL)`;
    } else {
      accEl.textContent  = "N/A";
      accSub.textContent = "ยังไม่มีข้อมูลเพียงพอ";
    }

    // Last result card
    const lastEl  = document.getElementById("gcLastResult");
    const lastAct = document.getElementById("gcLastAction");
    const last = trades.find(t => t.action !== "HOLD" && t.is_correct !== null);
    if (last) {
      lastEl.textContent  = last.is_correct ? "✓ ถูก" : "✗ ผิด";
      lastEl.style.color  = last.is_correct ? "#16a34a" : "#dc2626";
      lastAct.textContent = `${last.action} · ${_toThaiTime(last.timestamp).slice(0,10)}`;
    }

    // Table
    const tbody = document.getElementById("predTableBody");
    if (!trades.length) {
      tbody.innerHTML = '<tr><td colspan="7" style="color:#ccc;text-align:center;padding:20px;">ยังไม่มีข้อมูล</td></tr>';
    } else {
      tbody.innerHTML = trades.slice(0, 20).map(t => {
        const acCls  = t.action === "BUY" ? "action-buy" : t.action === "SELL" ? "action-sell" : "action-hold";
        const pct    = t.pct_change != null ? (t.pct_change >= 0 ? "+" : "") + t.pct_change.toFixed(3) + "%" : "—";
        const pctClr = t.pct_change > 0 ? "#16a34a" : t.pct_change < 0 ? "#dc2626" : "#888";
        let resultHtml = '<span class="correct-na">—</span>';
        if (t.is_correct === true)       resultHtml = '<span class="correct-yes">✓ ถูก</span>';
        else if (t.is_correct === false) resultHtml = '<span class="correct-no">✗ ผิด</span>';
        const conf = t.confidence != null ? (t.confidence * 100).toFixed(0) + "%" : "—";
        return `<tr>
          <td>${_toThaiTime(t.timestamp)}</td>
          <td><span class="${acCls}">${t.action}</span></td>
          <td>${conf}</td>
          <td>${t.price_at ?? "—"}</td>
          <td>${t.price_next ?? "—"}</td>
          <td style="color:${pctClr};font-weight:600;">${pct}</td>
          <td>${resultHtml}</td>
        </tr>`;
      }).join("");
    }

    // Prediction vs Actual chart (price at decision vs next day)
    const actionable = trades.filter(t => t.action !== "HOLD" && t.price_at != null);
    if (actionable.length > 0) {
      const labels   = actionable.map(t => _toThaiTime(t.timestamp).slice(0, 10));
      const priceAt  = actionable.map(t => t.price_at);
      const priceNxt = actionable.map(t => t.price_next);
      const colors   = actionable.map(t =>
        t.is_correct === true  ? "rgba(22,163,74,0.7)"  :
        t.is_correct === false ? "rgba(220,38,38,0.7)"  : "rgba(200,168,75,0.6)"
      );

      const ctx = document.getElementById("predChart").getContext("2d");
      if (_predChart) _predChart.destroy();
      _predChart = new Chart(ctx, {
        type: "bar",
        data: {
          labels,
          datasets: [
            {
              label: "ราคา ณ เวลาทำนาย (USD)",
              data: priceAt,
              backgroundColor: "rgba(200,168,75,0.35)",
              borderColor: "#c8a84b", borderWidth: 1.5, borderRadius: 4,
              order: 2,
            },
            {
              label: "ราคาวันถัดไป (USD)",
              data: priceNxt,
              backgroundColor: colors,
              borderColor: colors.map(c => c.replace("0.7", "1").replace("0.6","1")),
              borderWidth: 1.5, borderRadius: 4,
              order: 1,
            },
          ]
        },
        options: {
          responsive: true, maintainAspectRatio: false,
          interaction: { mode: "index", intersect: false },
          plugins: {
            legend: { labels: { font: { size: 12 }, color: "#555" } },
            tooltip: {
              callbacks: {
                afterLabel: (ctx) => {
                  const t = actionable[ctx.dataIndex];
                  if (!t) return "";
                  return t.action + (t.is_correct === true ? " ✓" : t.is_correct === false ? " ✗" : "");
                }
              }
            }
          },
          scales: {
            x: { ticks: { font: { size: 10 }, maxRotation: 45, color: "#999" }, grid: { display: false } },
            y: { ticks: { font: { size: 11 }, color: "#999", callback: v => "$" + v.toFixed(0) }, grid: { color: "rgba(0,0,0,0.04)" } },
          },
          animation: false,
        }
      });
    }
  } catch(e) { showToast("ดึงข้อมูลความแม่นยำผิดพลาด", "error"); console.error("Prediction accuracy error", e); }
}
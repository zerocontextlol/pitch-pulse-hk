const TEMPO_MAP = {
  "high-tempo": "快節奏 / 偏大",
  balanced: "均衡節奏",
  "low-tempo": "保守節奏 / 偏細",
};
const MARKET_ORDER = ["FHL", "HIL", "FCH", "CHL"];

let allPicks = [];
let allMatches = [];
let activeFilter = "ALL";
let expandedIds = new Set();
let expandAll = false;

function formatMarketCell(m, rec) {
  if (!m || !m.line) return '<span class="ou-odds">—</span>';
  const hi = m.high_odds ? m.high_odds.toFixed(2) : "—";
  const lo = m.low_odds ? m.low_odds.toFixed(2) : "—";
  const tag = rec
    ? `<span class="ou-rec-tag ${rec.direction === "大" ? "high" : "low"}">${rec.direction}</span>`
    : "";
  return `
    <div class="ou-cell">
      <span class="ou-line">[${m.line}]${tag}</span>
      <span class="ou-odds">大 ${hi} / 細 ${lo}</span>
    </div>
  `;
}

function renderPicks() {
  const grid = document.getElementById("picksGrid");
  const filtered = allPicks.filter((p) => {
    if (activeFilter === "ALL") return true;
    if (activeFilter === "GOALS") return p.market === "FHL" || p.market === "HIL";
    if (activeFilter === "CORNERS") return p.market === "FCH" || p.market === "CHL";
    return p.market === activeFilter;
  });

  if (!filtered.length) {
    grid.innerHTML = '<p class="report-summary">此分類暫時未有精選項目。</p>';
    return;
  }

  grid.innerHTML = filtered
    .map((p) => {
      const isGoals = p.market === "FHL" || p.market === "HIL";
      const dirClass = p.direction === "大" ? "dir-high" : "dir-low";
      const fair = p.fair_prob ? `${p.fair_prob}%` : "—";
      return `
        <article class="pick-card">
          <div class="pick-top">
            <span class="pick-market ${isGoals ? "goals" : "corners"}">${p.market_ch} (${p.market})</span>
            <span class="pick-conf">${p.confidence || "WATCH"}</span>
          </div>
          <div>
            <div class="pick-match">${p.match}</div>
            <div class="pick-meta">${p.front_end_id} · ${p.tournament || ""} · ${p.kickoff_hkt || ""}</div>
          </div>
          <div class="pick-line-row">
            <span class="${dirClass}">${p.direction} [${p.line}]</span>
            <span>參考 <strong>${p.odds ?? "—"}</strong> · 去水 ${fair}</span>
          </div>
          ${p.context_tag ? `<div class="pick-meta">盤口參考：${p.context_tag}</div>` : ""}
          <p class="pick-thesis">${p.thesis || ""}</p>
          <p class="pick-risk">風險留意：${p.invalidation || "留意臨場陣容與比賽節奏變化"}</p>
        </article>
      `;
    })
    .join("");
}

function formatContextCell(ctx) {
  if (!ctx || (!ctx.HDC && !ctx.HAD)) return '<span class="ou-odds">—</span>';
  const hdc = ctx.HDC?.line ? `讓 [${ctx.HDC.line}]` : "—";
  const had =
    ctx.HAD?.home_prob != null
      ? `主${ctx.HAD.home_prob}% · 和${ctx.HAD.draw_prob}% · 客${ctx.HAD.away_prob}%`
      : "";
  return `
    <div class="ou-cell">
      <span class="ou-line">${hdc}</span>
      <span class="ou-odds">${had}</span>
    </div>
  `;
}

function renderAnalysisDrawer(m) {
  const analysis = m.analysis || {};
  const recs = analysis.recommendations || {};
  const cards = MARKET_ORDER.map((code) => {
    const r = recs[code];
    if (!r) return "";
    const dirClass = r.direction === "大" ? "dir-high" : "dir-low";
    return `
      <div class="analysis-mini-card">
        <div class="analysis-mini-head">
          <span>${r.market_ch} (${code})</span>
          <span>${r.confidence}</span>
        </div>
        <div class="analysis-mini-main ${dirClass}">
          ${r.direction} [${r.line}] <span style="color:#cbd5e1;font-weight:500;">@ ${r.odds}</span>
        </div>
        <div class="analysis-mini-reason">${r.reason}</div>
      </div>
    `;
  }).join("");

  const summary = analysis.summary || "暫無單場摘要。";
  return `
    <tr class="analysis-row" data-parent="${m.front_end_id}">
      <td colspan="7">
        <div class="analysis-box">
          <div class="analysis-summary"><strong>單場分析：</strong>${summary}</div>
          <div class="analysis-grid">${cards || '<span class="match-sub">未有四大項目賠率</span>'}</div>
        </div>
      </td>
    </tr>
  `;
}

function renderMatches(query = "") {
  const body = document.getElementById("matchesBody");
  const q = query.trim().toLowerCase();
  const rows = allMatches.filter((m) => {
    if (!q) return true;
    return [
      m.front_end_id,
      m.home_ch,
      m.home_en,
      m.away_ch,
      m.away_en,
      m.tournament_ch,
      m.tournament_en,
    ]
      .join(" ")
      .toLowerCase()
      .includes(q);
  });

  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="7" class="match-sub">找不到符合條件的賽事。</td></tr>';
    return;
  }

  body.innerHTML = rows
    .map((m) => {
      const isOpen = expandAll || expandedIds.has(m.front_end_id);
      const recs = m.analysis?.recommendations || {};
      const liveBadge = m.live
        ? `<span class="live-tag">進行中 ${m.live.home_score ?? 0}:${m.live.away_score ?? 0}</span>`
        : "";
      const avgG = m.metrics?.proj_ft_goals != null ? `${m.metrics.proj_ft_goals} 球` : "—";
      const avgC = m.metrics?.proj_ft_corners != null ? `${m.metrics.proj_ft_corners} 角` : "—";
      const sigHint = m.market_signals?.length
        ? `<div class="match-sub" style="color:#7dd3fc;">${m.market_signals[0]}</div>`
        : "";
      const mainRow = `
        <tr class="match-row" data-id="${m.front_end_id}" title="點擊展開 / 收合單場分析">
          <td>
            <div class="match-title"><span class="row-caret">${isOpen ? "▼" : "▶"}</span>${m.home_ch} vs ${m.away_ch}${liveBadge}</div>
            <div class="match-sub">${m.front_end_id} · ${m.tournament_ch} · ${m.kickoff_hkt}</div>
            ${sigHint}
          </td>
          <td>${formatContextCell(m.context)}</td>
          <td>${formatMarketCell(m.markets?.FHL, recs.FHL)}</td>
          <td>${formatMarketCell(m.markets?.HIL, recs.HIL)}</td>
          <td>${formatMarketCell(m.markets?.FCH, recs.FCH)}</td>
          <td>${formatMarketCell(m.markets?.CHL, recs.CHL)}</td>
          <td>
            <div class="ou-cell">
              <span class="ou-line">${avgG} / ${avgC}</span>
              <span class="ou-odds">近 14 日樣本</span>
            </div>
          </td>
        </tr>
      `;
      return mainRow + (isOpen ? renderAnalysisDrawer(m) : "");
    })
    .join("");
}

async function loadData(isManual = false) {
  const refreshBtns = [
    document.getElementById("refreshBtn"),
    document.getElementById("fabRefreshBtn"),
  ].filter(Boolean);
  const updatedEl = document.getElementById("updatedAt");
  refreshBtns.forEach((b) => {
    b.disabled = true;
    b.classList.add("loading");
  });
  try {
    const bust = `?t=${Date.now()}`;
    const [latestRes, histRes] = await Promise.all([
      fetch(`data/latest.json${bust}`, { cache: "no-store" }),
      fetch(`data/history.json${bust}`, { cache: "no-store" }),
    ]);
    const latest = await latestRes.json();
    const history = histRes.ok ? await histRes.json() : [];

    updatedEl.textContent = isManual
      ? `已更新：${latest.updated_at_hkt || "—"}`
      : `更新：${latest.updated_at_hkt || "—"}`;
    const s = latest.summary || {};
    document.getElementById("kpiMatches").textContent = s.total_matches ?? 0;
    document.getElementById("kpiTier1").textContent = `焦點聯賽 ${s.tier1_matches ?? 0} 場`;
    document.getElementById("kpiGoals").textContent =
      s.avg_fhl != null && s.avg_hil != null ? `${s.avg_fhl} / ${s.avg_hil}` : "—";
    document.getElementById("kpiCorners").textContent =
      s.avg_fch != null && s.avg_chl != null ? `${s.avg_fch} / ${s.avg_chl}` : "—";
    document.getElementById("kpiShifts").textContent = s.shifts_count ?? 0;

    const r = latest.report || {};
    const tempo = r.tempo_outlook || "balanced";
    document.getElementById("kpiTempo").textContent = TEMPO_MAP[tempo] || tempo;
    document.getElementById("reportSource").textContent =
      (r.source || "").startsWith("gemini") ? `AI 分析 · ${r.source}` : "量化模型掃描";
    document.getElementById("reportHeadline").textContent = r.headline || "PitchPulse HK 數據報告";
    document.getElementById("reportSummary").textContent = r.executive_summary || "";
    const chip = document.getElementById("tempoChip");
    chip.textContent = TEMPO_MAP[tempo] || tempo;
    chip.className = `tempo-chip ${tempo}`;

    document.getElementById("driversList").innerHTML = (r.key_drivers || [])
      .map((d) => `<li>${d}</li>`)
      .join("");
    if (r.risk_watch) document.getElementById("riskWatch").textContent = r.risk_watch;

    allPicks = r.picks || [];
    allMatches = latest.matches || [];
    renderPicks();
    renderMatches(document.getElementById("searchInput").value || "");

    const shifts = latest.shifts || [];
    const shiftsSection = document.getElementById("shiftsSection");
    if (shifts.length) {
      shiftsSection.hidden = false;
      document.getElementById("shiftsList").innerHTML = shifts
        .map(
          (sh) =>
            `<div class="shift-item"><strong>${sh.front_end_id}</strong> ${sh.match} · ${sh.market_ch}：${sh.detail}</div>`
        )
        .join("");
    } else {
      shiftsSection.hidden = true;
    }

    const histEl = document.getElementById("historyList");
    histEl.innerHTML = history
      .slice(-8)
      .reverse()
      .map(
        (h) => `
          <div class="history-row">
            <span>${h.headline || ""}（均線 ${h.avg_hil ?? "—"} 球 / ${h.avg_chl ?? "—"} 角）</span>
            <span class="history-time">${h.updated_at_hkt || ""}</span>
          </div>
        `
      )
      .join("");
  } catch (err) {
    document.getElementById("reportHeadline").textContent = "未能載入 data/latest.json";
    document.getElementById("reportSummary").textContent = String(err);
  } finally {
    refreshBtns.forEach((b) => {
      b.disabled = false;
      b.classList.remove("loading");
    });
  }
}

document.getElementById("pickFilters").addEventListener("click", (e) => {
  const btn = e.target.closest(".tab");
  if (!btn) return;
  document.querySelectorAll("#pickFilters .tab").forEach((t) => t.classList.remove("active"));
  btn.classList.add("active");
  activeFilter = btn.dataset.market;
  renderPicks();
});

document.getElementById("searchInput").addEventListener("input", (e) => {
  renderMatches(e.target.value);
});

document.getElementById("matchesBody").addEventListener("click", (e) => {
  const row = e.target.closest("tr.match-row");
  if (!row) return;
  const id = row.dataset.id;
  if (expandAll) {
    expandAll = false;
    document.getElementById("expandAllBtn").textContent = "全部展開分析";
    expandedIds = new Set(allMatches.map((m) => m.front_end_id).filter((x) => x !== id));
  } else if (expandedIds.has(id)) {
    expandedIds.delete(id);
  } else {
    expandedIds.add(id);
  }
  renderMatches(document.getElementById("searchInput").value || "");
});

document.getElementById("expandAllBtn").addEventListener("click", () => {
  expandAll = !expandAll;
  if (!expandAll) expandedIds.clear();
  document.getElementById("expandAllBtn").textContent = expandAll ? "全部收合分析" : "全部展開分析";
  renderMatches(document.getElementById("searchInput").value || "");
});

document.getElementById("refreshBtn").addEventListener("click", () => loadData(true));
document.getElementById("fabRefreshBtn").addEventListener("click", () => loadData(true));

loadData(false);

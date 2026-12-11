"use strict";

(() => {
  const SCHEME_KEY = "b3-market-radar-scheme";
  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

  const state = {
    snapshot: null,
    drift: [],
    snapshots: [],
    briefs: [],
    activeBrief: null,
    activeStream: null,
    pollTimer: null,
    streamBuffer: "",
    searchOverride: null,
  };

  const $ = (id) => document.getElementById(id);

  // ---------- Safe SVG & Markdown DOM Rendering ----------

  const ALLOWED_SVG_TAGS = new Set([
    "svg", "g", "rect", "line", "polyline", "polygon", "path",
    "circle", "ellipse", "text", "tspan", "title", "desc", "defs", "clipPath",
  ]);
  const ALLOWED_SVG_ATTRS = new Set([
    "viewBox", "width", "height", "xmlns", "role", "aria-label", "class", "id",
    "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "d", "points",
    "fill", "fill-opacity", "stroke", "stroke-width", "stroke-dasharray",
    "stroke-linecap", "stroke-linejoin", "stroke-opacity", "opacity",
    "font-size", "font-family", "font-weight", "text-anchor",
    "dominant-baseline", "letter-spacing", "transform", "clip-path",
  ]);

  function renderSafeSvg(container, svgMarkup) {
    container.replaceChildren();
    if (!svgMarkup || !svgMarkup.includes("<svg")) {
      const p = document.createElement("p");
      p.className = "empty-cell";
      p.textContent = "No vector chart available yet.";
      container.appendChild(p);
      return;
    }
    const parser = new DOMParser();
    const parsed = parser.parseFromString(svgMarkup, "image/svg+xml");
    const root = parsed.documentElement;
    if (!root || root.tagName.toLowerCase() !== "svg" || parsed.querySelector("parsererror")) {
      return;
    }
    const SVG_NS = "http://www.w3.org/2000/svg";
    function cloneNode(node) {
      if (node.nodeType === Node.TEXT_NODE) {
        return document.createTextNode(node.textContent || "");
      }
      if (node.nodeType !== Node.ELEMENT_NODE) return null;
      const tag = node.localName;
      if (!ALLOWED_SVG_TAGS.has(tag)) return null;
      const el = document.createElementNS(SVG_NS, tag);
      for (const attr of node.attributes) {
        const name = attr.name;
        const val = attr.value.trim();
        if (name.toLowerCase().startsWith("on") || !ALLOWED_SVG_ATTRS.has(name)) continue;
        if (/javascript:|data:/i.test(val)) continue;
        el.setAttribute(name, val);
      }
      for (const child of node.childNodes) {
        const clean = cloneNode(child);
        if (clean) el.appendChild(clean);
      }
      return el;
    }
    const cleanRoot = cloneNode(root);
    if (cleanRoot) {
      const isDark = document.documentElement.dataset.theme === "dark";
      const darkBg = new Set(["#0b0f1e", "#0d1328", "#11172f", "#0b1020"]);
      cleanRoot.querySelectorAll("*").forEach((el) => {
        const fill = (el.getAttribute("fill") || "").trim().toLowerCase();
        const stroke = (el.getAttribute("stroke") || "").trim().toLowerCase();
        if (!isDark && darkBg.has(fill)) {
          el.setAttribute("fill", "#fafafa");
          if (!el.getAttribute("stroke")) el.setAttribute("stroke", "#e4e4e7");
        } else if (!isDark && (fill === "#d9d9d9" || fill === "#ffffff")) {
          el.setAttribute("fill", "#111114");
        } else if (!isDark && fill === "#9496a8") {
          el.setAttribute("fill", "#71717a");
        } else if (!isDark && stroke === "#535c89") {
          el.setAttribute("stroke", "#d4d4d8");
        } else if (isDark && (fill === "#fafafa" || darkBg.has(fill))) {
          if (el.tagName.toLowerCase() === "rect") {
            el.setAttribute("fill", "#1b1c20");
            el.setAttribute("stroke", "#34353a");
          }
        } else if (isDark && fill === "#111114") {
          el.setAttribute("fill", "#f4f4f6");
        } else if (isDark && (fill === "#3f3f46" || fill === "#52525b")) {
          el.setAttribute("fill", "#a2a6ae");
        } else if (isDark && stroke === "#d4d4d8") {
          el.setAttribute("stroke", "#34353a");
        }
      });
      container.appendChild(cleanRoot);
    }
  }

  function appendInlineMarkdown(parent, text) {
    const tokenRe = /(`[^`]+`|\*\*[^*]+\*\*)/g;
    let last = 0;
    let match;
    while ((match = tokenRe.exec(text)) !== null) {
      if (match.index > last) {
        parent.appendChild(document.createTextNode(text.slice(last, match.index)));
      }
      const token = match[0];
      if (token.startsWith("`")) {
        const code = document.createElement("code");
        code.textContent = token.slice(1, -1);
        parent.appendChild(code);
      } else if (token.startsWith("**")) {
        const strong = document.createElement("strong");
        strong.textContent = token.slice(2, -2);
        parent.appendChild(strong);
      }
      last = match.index + token.length;
    }
    if (last < text.length) {
      parent.appendChild(document.createTextNode(text.slice(last)));
    }
  }

  function renderSafeMarkdown(container, markdownText) {
    container.replaceChildren();
    if (!markdownText || !markdownText.trim()) {
      const p = document.createElement("p");
      p.className = "empty-cell";
      p.textContent = "Submit a question above or select a saved brief from the left rail.";
      container.appendChild(p);
      return;
    }

    const lines = markdownText.replace(/\r\n/g, "\n").split("\n");
    let idx = 0;
    while (idx < lines.length) {
      const line = lines[idx].trim();
      if (!line) {
        idx += 1;
        continue;
      }

      if (line.startsWith("### ")) {
        const h3 = document.createElement("h3");
        appendInlineMarkdown(h3, line.slice(4));
        container.appendChild(h3);
        idx += 1;
        continue;
      }
      if (line.startsWith("## ") || line.startsWith("# ")) {
        const h2 = document.createElement("h2");
        appendInlineMarkdown(h2, line.replace(/^#+\s+/, ""));
        container.appendChild(h2);
        idx += 1;
        continue;
      }

      if (line.startsWith("|") && idx + 1 < lines.length && /^\|\s*[-:]+/.test(lines[idx + 1].trim())) {
        const table = document.createElement("table");
        const thead = document.createElement("thead");
        const tbody = document.createElement("tbody");
        const headRow = document.createElement("tr");
        const headers = line.split("|").slice(1, -1).map((c) => c.trim());
        for (const h of headers) {
          const th = document.createElement("th");
          appendInlineMarkdown(th, h);
          headRow.appendChild(th);
        }
        thead.appendChild(headRow);
        idx += 2;
        while (idx < lines.length && lines[idx].trim().startsWith("|")) {
          const cells = lines[idx].trim().split("|").slice(1, -1).map((c) => c.trim());
          const tr = document.createElement("tr");
          for (const c of cells) {
            const td = document.createElement("td");
            appendInlineMarkdown(td, c);
            tr.appendChild(td);
          }
          tbody.appendChild(tr);
          idx += 1;
        }
        table.append(thead, tbody);
        container.appendChild(table);
        continue;
      }

      if (/^[-*]\s+/.test(line)) {
        const ul = document.createElement("ul");
        while (idx < lines.length && /^[-*]\s+/.test(lines[idx].trim())) {
          const li = document.createElement("li");
          appendInlineMarkdown(li, lines[idx].trim().replace(/^[-*]\s+/, ""));
          ul.appendChild(li);
          idx += 1;
        }
        container.appendChild(ul);
        continue;
      }

      const p = document.createElement("p");
      appendInlineMarkdown(p, line);
      container.appendChild(p);
      idx += 1;
    }
  }

  // ---------- Formatters ----------

  function fmtPct(val, digits = 1, signed = false) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    const num = Number(val);
    const prefix = signed && num > 0 ? "+" : "";
    return `${prefix}${num.toFixed(digits)}%`;
  }

  function fmtProb(prob) {
    if (prob === null || prob === undefined || Number.isNaN(Number(prob))) return "—";
    return `${(Number(prob) * 100).toFixed(1)}%`;
  }

  function fmtUsd(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    const n = Number(val);
    if (Math.abs(n) >= 1e9) return `$${(n / 1e9).toFixed(2)}B`;
    if (Math.abs(n) >= 1e6) return `$${(n / 1e6).toFixed(2)}M`;
    if (Math.abs(n) >= 1e3) return `$${(n / 1e3).toFixed(1)}K`;
    if (Math.abs(n) >= 1) return `$${n.toFixed(2)}`;
    return `$${n.toPrecision(4)}`;
  }

  function fmtTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function showAlert(title, message) {
    $("alert-title").textContent = title;
    $("alert-message").textContent = message;
    $("alert-banner").hidden = false;
  }

  function clearAlert() {
    $("alert-banner").hidden = true;
  }

  // ---------- Color Scheme Toggle (B3IQ Light Zinc default + Dark Zinc toggle) ----------

  function applySchemeMeta(scheme) {
    const theme = scheme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = theme;
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.content = theme;
  }

  function toggleTheme() {
    const rendered = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
    const target = rendered === "dark" ? "light" : "dark";
    try { localStorage.setItem(SCHEME_KEY, target); } catch (_) {}
    applySchemeMeta(target);
    if (state.snapshot) {
      renderFundingView(state.snapshot, $("funding-filter").value);
    }
    if (state.activeBrief?.chart_svg) {
      renderSafeSvg($("brief-chart-slot"), state.activeBrief.chart_svg);
    }
    if (state.drift.length >= 2) {
      renderDriftSvg(state.drift);
    }
  }

  window.addEventListener("storage", (event) => {
    if (event.key === SCHEME_KEY) {
      applySchemeMeta(event.newValue || "light");
    }
  });

  // ---------- Accessible Tabs ----------

  function setupTabs() {
    const tabs = [...document.querySelectorAll('[role="tab"]')];
    const panels = [...document.querySelectorAll('[role="tabpanel"]')];

    function activateTab(tab, focusTab = false) {
      const targetId = tab.dataset.panel;
      for (const t of tabs) {
        const active = t === tab;
        t.setAttribute("aria-selected", String(active));
        t.tabIndex = active ? 0 : -1;
      }
      for (const p of panels) {
        const show = p.id === targetId;
        if (show) {
          p.removeAttribute("hidden");
          p.tabIndex = 0;
        } else {
          p.setAttribute("hidden", "until-found");
          p.removeAttribute("tabindex");
        }
      }
      if (focusTab) tab.focus();
    }

    for (const tab of tabs) {
      tab.addEventListener("click", () => activateTab(tab, false));
      tab.addEventListener("keydown", (e) => {
        const idx = tabs.indexOf(tab);
        let next = null;
        if (e.key === "ArrowRight") next = tabs[(idx + 1) % tabs.length];
        else if (e.key === "ArrowLeft") next = tabs[(idx - 1 + tabs.length) % tabs.length];
        else if (e.key === "Home") next = tabs[0];
        else if (e.key === "End") next = tabs[tabs.length - 1];
        if (next) {
          e.preventDefault();
          activateTab(next, true);
        }
      });
    }

    for (const panel of panels) {
      panel.addEventListener("beforematch", () => {
        const owner = tabs.find((t) => t.dataset.panel === panel.id);
        if (owner) activateTab(owner, false);
      });
    }

    return { activateTab };
  }

  // ---------- Sortable Tables (Invoker commands + moveBefore fallback) ----------

  function setupSortableTable(table) {
    const tbody = table.tBodies[0];
    const statusEl = $("sort-status");

    function sortBy(button) {
      const th = button.closest("th");
      if (!th || !tbody) return;
      const rows = [...tbody.rows].filter((r) => r.cells.length > 1);
      if (!rows.length) return;

      const direction = th.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
      for (const header of table.tHead.rows[0].cells) header.removeAttribute("aria-sort");
      th.setAttribute("aria-sort", direction);

      const index = th.cellIndex;
      const type = th.dataset.type || "text";
      const factor = direction === "ascending" ? 1 : -1;

      const keyed = rows.map((row) => {
        const cell = row.cells[index];
        const raw = cell?.dataset.value ?? cell?.textContent?.trim() ?? "";
        const num = type === "number" ? Number(raw) : 0;
        return { row, raw, num: Number.isFinite(num) ? num : -Infinity };
      });

      keyed.sort((a, b) =>
        factor * (type === "number" ? a.num - b.num : collator.compare(a.raw, b.raw))
      );

      for (const item of keyed) {
        if (typeof tbody.moveBefore === "function") {
          tbody.moveBefore(item.row, null);
        } else {
          tbody.appendChild(item.row);
        }
      }

      if (statusEl) {
        statusEl.textContent = `Sorted by ${button.textContent.trim()}, ${direction}, ${keyed.length} rows`;
      }
    }

    table.addEventListener("command", (event) => {
      if (event.command === "--sort" && event.source) sortBy(event.source);
    });

    if (!("commandForElement" in HTMLButtonElement.prototype)) {
      for (const btn of table.tHead.querySelectorAll('button[command="--sort"]')) {
        btn.addEventListener("click", () => sortBy(btn));
      }
    }
  }

  // ---------- Dialog Light-Dismiss Fallback (Safari) ----------

  function setupDialogFallback() {
    if ("closedBy" in HTMLDialogElement.prototype) return;
    const outside = (e, dialog) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
      let pressedOutside = false;
      dialog.addEventListener("pointerdown", (e) => { pressedOutside = outside(e, dialog); });
      dialog.addEventListener("pointerup", (e) => {
        if (pressedOutside && outside(e, dialog)) dialog.close();
      });
    }
  }

  // ---------- Renderers ----------

  function makeSignalPill(signal) {
    const span = document.createElement("span");
    if (signal === "buy_polymarket_sell_kalshi") {
      span.className = "status-pill status-pill--blue";
      span.textContent = "BUY POLY / SELL KALSHI";
    } else if (signal === "buy_kalshi_sell_polymarket") {
      span.className = "status-pill status-pill--ok";
      span.textContent = "BUY KALSHI / SELL POLY";
    } else {
      span.className = "status-pill status-pill--muted";
      span.textContent = "NO NET EDGE";
    }
    return span;
  }

  function renderTicker(snap) {
    const box = $("ticker-items");
    box.replaceChildren();
    if (!snap) return;

    const addChip = (label, val, tone = "") => {
      const el = document.createElement("span");
      el.className = "ticker-chip";
      const l = document.createElement("span");
      l.className = "ticker-chip__label";
      l.textContent = label;
      const v = document.createElement("span");
      v.className = `ticker-chip__val${tone ? ` ticker-chip__val--${tone}` : ""}`;
      v.textContent = val;
      el.append(l, v);
      box.appendChild(el);
    };

    const rates = snap.fx?.rates || {};
    for (const sym of ["EUR", "GBP", "JPY", "CHF"]) {
      if (rates[sym] !== undefined) {
        addChip(`USD/${sym}`, Number(rates[sym]).toFixed(sym === "JPY" ? 2 : 4));
      }
    }

    const funding = snap.funding || [];
    for (const row of funding.slice(0, 4)) {
      const tone = row.annualized_apr_pct >= 0 ? "pos" : "neg";
      addChip(`HL:${row.coin}`, `${fmtPct(row.annualized_apr_pct, 1, true)} APR`, tone);
    }

    const vault = (snap.morpho_vaults || [])[0];
    if (vault) {
      addChip(`MORPHO:${vault.asset}`, `${fmtPct(vault.net_apy_pct, 2)} APY`, "pos");
    }

    $("last-scan-time").textContent = `SCAN ${fmtTime(snap.created_at)}`;
    $("snapshot-id-pill").textContent = `SNAPSHOT ${snap.id || "—"}`;
  }

  function renderKpis(snap) {
    if (!snap) return;
    const sum = snap.summary || {};
    const latestMeta = state.snapshots[0] || {};

    const setDelta = (elId, val, unit) => {
      const el = $(elId);
      if (val === null || val === undefined) {
        el.textContent = "—";
        el.className = "delta-badge";
        return;
      }
      const n = Number(val);
      el.textContent = `${n > 0 ? "+" : ""}${n.toFixed(2)}${unit}`;
      el.className = `delta-badge ${n >= 0 ? "delta-badge--pos" : "delta-badge--neg"}`;
    };

    $("kpi-spread-value").textContent = sum.top_spread_pp != null ? `${Number(sum.top_spread_pp).toFixed(1)} pp` : "0.0 pp";
    $("kpi-spread-sub").textContent = `${sum.divergence_count || 0} matched (${sum.actionable_divergences || 0} net positive)`;
    setDelta("kpi-spread-delta", latestMeta.delta_spread_pp, "pp");

    $("kpi-funding-value").textContent = sum.top_funding_apr != null ? `${sum.top_funding_coin} ${fmtPct(sum.top_funding_apr, 1, true)}` : "—";
    const firstFunding = (snap.funding || [])[0];
    $("kpi-funding-sub").textContent = firstFunding?.net_carry_vs_morpho_pct != null
      ? `Net vs Morpho: ${fmtPct(firstFunding.net_carry_vs_morpho_pct, 1, true)} APR`
      : "Hourly predicted rate annualized";
    setDelta("kpi-funding-delta", latestMeta.delta_funding_apr, "%");

    $("kpi-morpho-value").textContent = sum.best_morpho_apy != null ? fmtPct(sum.best_morpho_apy, 2) : "—";
    const topVault = (snap.morpho_vaults || [])[0];
    $("kpi-morpho-sub").textContent = topVault
      ? `${topVault.name} · TVL ${fmtUsd(topVault.tvl_usd)}`
      : "Ethereum mainnet MetaMorpho net yield";
    setDelta("kpi-morpho-delta", latestMeta.delta_morpho_apy, "%");

    const ok = sum.packs_ok || 0;
    const total = ok + (sum.packs_failed || 0);
    const badge = $("kpi-packs-badge");
    badge.textContent = `${ok}/${total || 8} CALLS`;
    badge.className = `status-pill ${sum.packs_failed ? "status-pill--warn" : "status-pill--ok"}`;
    $("kpi-packs-value").textContent = `${snap.duration_ms ? `${Math.round(snap.duration_ms)} ms` : "0 keys"}`;
    $("kpi-packs-sub").textContent = `${snap.source_mode === "demo" ? "DEMO_MODE=1 fixture" : "Keyless B3IQ Action Packs"} · 0 external secrets`;
  }

  function renderSpreadsView(data) {
    const divergences = data.divergences || [];
    const poly = data.polymarket_markets || [];
    const kalshi = data.kalshi_markets || [];

    $("count-spreads").textContent = String(divergences.length);
    $("poly-count").textContent = `${poly.length} markets`;
    $("kalshi-count").textContent = `${kalshi.length} markets`;

    const tbody = $("tbody-spreads");
    tbody.replaceChildren();
    if (!divergences.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 8;
      td.className = "empty-cell";
      td.textContent = "No matched Polymarket ↔ Kalshi pairs above similarity threshold. Try a targeted cross-venue search (e.g. 'fed' or 'bitcoin').";
      tr.appendChild(td);
      tbody.appendChild(tr);
    } else {
      for (const row of divergences) {
        const tr = document.createElement("tr");

        const tdTitle = document.createElement("td");
        tdTitle.className = "cell-title";
        tdTitle.dataset.value = row.polymarket_title;
        const mainText = document.createElement("div");
        mainText.textContent = row.polymarket_title;
        const subText = document.createElement("span");
        subText.className = "cell-sub";
        subText.textContent = `Kalshi [${row.kalshi_ticker}]: ${row.kalshi_title}`;
        tdTitle.append(mainText, subText);

        const tdPoly = document.createElement("td");
        tdPoly.className = "num";
        tdPoly.dataset.value = String(row.polymarket_prob);
        tdPoly.textContent = fmtProb(row.polymarket_prob);

        const tdKalshi = document.createElement("td");
        tdKalshi.className = "num";
        tdKalshi.dataset.value = String(row.kalshi_prob);
        tdKalshi.textContent = fmtProb(row.kalshi_prob);

        const tdSpread = document.createElement("td");
        tdSpread.className = `num ${row.spread_pp >= 0 ? "val-pos" : "val-neg"}`;
        tdSpread.dataset.value = String(row.abs_spread_pp);
        tdSpread.textContent = `${row.spread_pp > 0 ? "+" : ""}${row.spread_pp.toFixed(1)} pp`;

        const tdNet = document.createElement("td");
        tdNet.className = `num ${row.net_edge_pp > 0 ? "val-accent" : ""}`;
        tdNet.dataset.value = String(row.net_edge_pp);
        tdNet.textContent = `${row.net_edge_pp.toFixed(1)} pp`;

        const tdLiq = document.createElement("td");
        tdLiq.className = "num";
        tdLiq.dataset.value = String(row.liquidity_weighted_edge_pp);
        tdLiq.textContent = `${row.liquidity_weighted_edge_pp.toFixed(2)} pp`;

        const tdSig = document.createElement("td");
        tdSig.dataset.value = row.signal;
        tdSig.appendChild(makeSignalPill(row.signal));

        const tdScore = document.createElement("td");
        tdScore.className = "num";
        tdScore.dataset.value = String(row.match_score);
        tdScore.textContent = `${Math.round(row.match_score * 100)}%`;

        tr.append(tdTitle, tdPoly, tdKalshi, tdSpread, tdNet, tdLiq, tdSig, tdScore);
        tbody.appendChild(tr);
      }
    }

    const polyBody = $("tbody-poly");
    polyBody.replaceChildren();
    if (!poly.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 4;
      td.className = "empty-cell";
      td.textContent = "No Polymarket contracts returned.";
      tr.appendChild(td);
      polyBody.appendChild(tr);
    } else {
      for (const m of poly.slice(0, 15)) {
        const tr = document.createElement("tr");
        const tdQ = document.createElement("td");
        tdQ.className = "cell-title";
        tdQ.dataset.value = m.title;
        if (m.url && /^https:\/\//.test(m.url)) {
          const a = document.createElement("a");
          a.className = "cell-link";
          a.href = m.url;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.textContent = m.title;
          tdQ.appendChild(a);
        } else {
          tdQ.textContent = m.title;
        }
        const tdP = document.createElement("td");
        tdP.className = "num";
        tdP.dataset.value = String(m.yes_prob);
        tdP.textContent = fmtProb(m.yes_prob);
        const tdV = document.createElement("td");
        tdV.className = "num";
        tdV.dataset.value = String(m.volume_24h || 0);
        tdV.textContent = fmtUsd(m.volume_24h);
        const tdL = document.createElement("td");
        tdL.className = "num";
        tdL.dataset.value = String(m.liquidity || 0);
        tdL.textContent = fmtUsd(m.liquidity);
        tr.append(tdQ, tdP, tdV, tdL);
        polyBody.appendChild(tr);
      }
    }

    const kalshiBody = $("tbody-kalshi");
    kalshiBody.replaceChildren();
    if (!kalshi.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 4;
      td.className = "empty-cell";
      td.textContent = "No Kalshi contracts returned.";
      tr.appendChild(td);
      kalshiBody.appendChild(tr);
    } else {
      for (const m of kalshi.slice(0, 15)) {
        const tr = document.createElement("tr");
        const tdT = document.createElement("td");
        tdT.className = "cell-title";
        tdT.dataset.value = m.title;
        const name = document.createElement("div");
        name.textContent = m.title;
        const tick = document.createElement("span");
        tick.className = "cell-sub";
        tick.textContent = m.ticker;
        tdT.append(name, tick);
        const tdP = document.createElement("td");
        tdP.className = "num";
        tdP.dataset.value = String(m.yes_prob);
        tdP.textContent = fmtProb(m.yes_prob);
        const tdV = document.createElement("td");
        tdV.className = "num";
        tdV.dataset.value = String(m.volume || 0);
        tdV.textContent = Number(m.volume || 0).toLocaleString();
        const tdO = document.createElement("td");
        tdO.className = "num";
        tdO.dataset.value = String(m.open_interest || 0);
        tdO.textContent = Number(m.open_interest || 0).toLocaleString();
        tr.append(tdT, tdP, tdV, tdO);
        kalshiBody.appendChild(tr);
      }
    }
  }

  function renderFundingView(snap, filterText = "") {
    const allRows = snap?.funding || [];
    const q = filterText.trim().toLowerCase();
    const rows = q ? allRows.filter((r) => r.coin.toLowerCase().includes(q)) : allRows;
    $("count-funding").textContent = String(allRows.length);

    renderSafeSvg($("funding-chart-slot"), snap?.chart_svg || "");

    const tbody = $("tbody-funding");
    tbody.replaceChildren();
    if (!rows.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 9;
      td.className = "empty-cell";
      td.textContent = q ? `No Hyperliquid perps matching "${filterText}".` : "No funding rows available.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const r of rows.slice(0, 60)) {
      const tr = document.createElement("tr");

      const tdCoin = document.createElement("td");
      tdCoin.className = "cell-title tabular";
      tdCoin.dataset.value = r.coin;
      tdCoin.textContent = r.coin;

      const tdMid = document.createElement("td");
      tdMid.className = "num";
      tdMid.dataset.value = String(r.mid_price ?? -1);
      tdMid.textContent = r.mid_price != null ? fmtUsd(r.mid_price) : "—";

      const tdRate = document.createElement("td");
      tdRate.className = "num";
      tdRate.dataset.value = String(r.funding_rate_pct);
      tdRate.textContent = `${r.funding_rate_pct > 0 ? "+" : ""}${r.funding_rate_pct.toFixed(4)}%`;

      const tdApr = document.createElement("td");
      tdApr.className = `num ${r.annualized_apr_pct >= 0 ? "val-pos" : "val-neg"}`;
      tdApr.dataset.value = String(r.annualized_apr_pct);
      tdApr.textContent = fmtPct(r.annualized_apr_pct, 2, true);

      const tdBin = document.createElement("td");
      tdBin.className = "num";
      tdBin.dataset.value = String(r.binance_apr_pct ?? -9999);
      tdBin.textContent = fmtPct(r.binance_apr_pct, 2, true);

      const tdByb = document.createElement("td");
      tdByb.className = "num";
      tdByb.dataset.value = String(r.bybit_apr_pct ?? -9999);
      tdByb.textContent = fmtPct(r.bybit_apr_pct, 2, true);

      const tdCex = document.createElement("td");
      tdCex.className = "num";
      tdCex.dataset.value = String(r.hl_vs_cex_apr_pct ?? -9999);
      tdCex.textContent = fmtPct(r.hl_vs_cex_apr_pct, 2, true);

      const tdCarry = document.createElement("td");
      tdCarry.className = `num ${(r.net_carry_vs_morpho_pct ?? 0) > 0 ? "val-accent" : ""}`;
      tdCarry.dataset.value = String(r.net_carry_vs_morpho_pct ?? -9999);
      tdCarry.textContent = fmtPct(r.net_carry_vs_morpho_pct, 2, true);

      const tdDir = document.createElement("td");
      tdDir.dataset.value = r.direction;
      const pill = document.createElement("span");
      pill.className = `status-pill ${
        r.direction === "positive_carry" ? "status-pill--ok"
        : r.direction === "negative_carry" ? "status-pill--err"
        : "status-pill--muted"
      }`;
      pill.textContent = r.direction.replace("_", " ");
      tdDir.appendChild(pill);

      tr.append(tdCoin, tdMid, tdRate, tdApr, tdBin, tdByb, tdCex, tdCarry, tdDir);
      tbody.appendChild(tr);
    }
  }

  function renderDefiView(snap) {
    const vaults = snap?.morpho_vaults || [];
    const pairs = snap?.dex?.pairs || [];
    const boosted = snap?.dex?.boosted || [];

    $("count-defi").textContent = String(vaults.length + pairs.length);
    $("morpho-count").textContent = `${vaults.length} vaults`;
    $("dex-pairs-count").textContent = `${pairs.length} pairs`;
    $("dex-boosted-count").textContent = `${boosted.length} tokens`;

    const mBody = $("tbody-morpho");
    mBody.replaceChildren();
    if (!vaults.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "empty-cell";
      td.textContent = "No Morpho vaults returned.";
      tr.appendChild(td);
      mBody.appendChild(tr);
    } else {
      for (const v of vaults) {
        const tr = document.createElement("tr");
        const tdN = document.createElement("td");
        tdN.className = "cell-title";
        tdN.dataset.value = v.name;
        tdN.textContent = `${v.name} (${v.asset})`;
        const tdC = document.createElement("td");
        tdC.dataset.value = v.chain_name;
        tdC.textContent = v.chain_name;
        const tdG = document.createElement("td");
        tdG.className = "num";
        tdG.dataset.value = String(v.apy_pct);
        tdG.textContent = fmtPct(v.apy_pct, 2);
        const tdNet = document.createElement("td");
        tdNet.className = "num val-pos";
        tdNet.dataset.value = String(v.net_apy_pct);
        tdNet.textContent = fmtPct(v.net_apy_pct, 2);
        const tdTvl = document.createElement("td");
        tdTvl.className = "num";
        tdTvl.dataset.value = String(v.tvl_usd ?? 0);
        tdTvl.textContent = fmtUsd(v.tvl_usd);
        const tdAddr = document.createElement("td");
        tdAddr.className = "mono-dim";
        tdAddr.textContent = v.address ? `${v.address.slice(0, 8)}…${v.address.slice(-6)}` : "—";
        tr.append(tdN, tdC, tdG, tdNet, tdTvl, tdAddr);
        mBody.appendChild(tr);
      }
    }

    const pBody = $("tbody-dex-pairs");
    pBody.replaceChildren();
    if (!pairs.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "empty-cell";
      td.textContent = "No DEX Screener pairs returned.";
      tr.appendChild(td);
      pBody.appendChild(tr);
    } else {
      for (const p of pairs.slice(0, 15)) {
        const tr = document.createElement("tr");
        const tdSym = document.createElement("td");
        tdSym.className = "cell-title";
        tdSym.dataset.value = p.symbol;
        if (p.url && /^https:\/\//.test(p.url)) {
          const a = document.createElement("a");
          a.className = "cell-link";
          a.href = p.url;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.textContent = p.symbol;
          tdSym.appendChild(a);
        } else {
          tdSym.textContent = p.symbol;
        }
        const tdDex = document.createElement("td");
        tdDex.dataset.value = `${p.chain_id} ${p.dex_id}`;
        tdDex.textContent = `${p.chain_id} · ${p.dex_id}`;
        const tdPx = document.createElement("td");
        tdPx.className = "num";
        tdPx.dataset.value = String(p.price_usd ?? 0);
        tdPx.textContent = fmtUsd(p.price_usd);
        const tdChg = document.createElement("td");
        const chg = p.price_change_24h_pct;
        tdChg.className = `num ${chg != null ? (chg >= 0 ? "val-pos" : "val-neg") : ""}`;
        tdChg.dataset.value = String(chg ?? -9999);
        tdChg.textContent = fmtPct(chg, 2, true);
        const tdVol = document.createElement("td");
        tdVol.className = "num";
        tdVol.dataset.value = String(p.volume_24h || 0);
        tdVol.textContent = fmtUsd(p.volume_24h);
        const tdLiq = document.createElement("td");
        tdLiq.className = "num";
        tdLiq.dataset.value = String(p.liquidity_usd || 0);
        tdLiq.textContent = fmtUsd(p.liquidity_usd);
        tr.append(tdSym, tdDex, tdPx, tdChg, tdVol, tdLiq);
        pBody.appendChild(tr);
      }
    }

    const bBody = $("tbody-dex-boosted");
    bBody.replaceChildren();
    if (!boosted.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 3;
      td.className = "empty-cell";
      td.textContent = "No boosted tokens returned.";
      tr.appendChild(td);
      bBody.appendChild(tr);
    } else {
      for (const b of boosted.slice(0, 15)) {
        const tr = document.createElement("tr");
        const tdChain = document.createElement("td");
        tdChain.className = "tabular";
        tdChain.dataset.value = b.chain_id;
        tdChain.textContent = b.chain_id;
        const tdTok = document.createElement("td");
        const shortAddr = b.token_address.length > 16
          ? `${b.token_address.slice(0, 8)}…${b.token_address.slice(-6)}`
          : b.token_address;
        const head = document.createElement("div");
        head.className = "tabular";
        head.textContent = shortAddr;
        const desc = document.createElement("span");
        desc.className = "cell-sub";
        desc.textContent = b.description || "Paid DEX Screener boost listing";
        tdTok.append(head, desc);
        const tdAmt = document.createElement("td");
        tdAmt.className = "num";
        tdAmt.dataset.value = String(b.total_amount || b.amount || 0);
        tdAmt.textContent = String(Math.round(b.total_amount || b.amount || 0));
        tr.append(tdChain, tdTok, tdAmt);
        bBody.appendChild(tr);
      }
    }
  }

  function renderDriftSvg(driftSeries) {
    const slot = $("drift-chart-slot");
    $("drift-count").textContent = `${driftSeries.length} snapshots`;
    if (driftSeries.length < 2) {
      slot.replaceChildren();
      const p = document.createElement("p");
      p.className = "empty-cell";
      p.textContent = "Capture 2+ scans to plot historical Hyperliquid funding & Morpho APY drift.";
      slot.appendChild(p);
      return;
    }

    const w = 720;
    const h = 150;
    const padL = 44;
    const padR = 16;
    const padT = 26;
    const padB = 24;
    const fundingVals = driftSeries.map((d) => Number(d.top_funding_apr ?? 0));
    const morphoVals = driftSeries.map((d) => Number(d.best_morpho_apy ?? 0));
    const all = [...fundingVals, ...morphoVals];
    const minV = Math.min(0, ...all);
    const maxV = Math.max(10, ...all) * 1.1;
    const span = Math.max(1, maxV - minV);

    const xOf = (i) => padL + (i / (driftSeries.length - 1)) * (w - padL - padR);
    const yOf = (v) => padT + (1 - (v - minV) / span) * (h - padT - padB);

    const ptsFunding = fundingVals.map((v, i) => `${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}`).join(" ");
    const ptsMorpho = morphoVals.map((v, i) => `${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}`).join(" ");

    const isDark = document.documentElement.dataset.theme === "dark";
    const bgFill = isDark ? "#1b1c20" : "#fafafa";
    const bgStroke = isDark ? "#34353a" : "#e4e4e7";
    const labelFill = isDark ? "#a2a6ae" : "#71717a";
    const gridStroke = isDark ? "#34353a" : "#d4d4d8";
    const hlStroke = isDark ? "#4c82ff" : "#306aff";
    const morphoStroke = isDark ? "#4ade80" : "#00c85a";

    const svg = [
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" role="img" aria-label="Historical Funding and Morpho APY Drift">`,
      `<rect x="0.5" y="0.5" width="${w - 1}" height="${h - 1}" rx="8" fill="${bgFill}" stroke="${bgStroke}"/>`,
      `<text x="14" y="17" fill="${labelFill}" font-size="10" font-weight="600" font-family="ui-monospace, monospace">PEAK HL FUNDING APR (BLUE) VS MORPHO USDC APY (GREEN)</text>`,
      `<line x1="${padL}" y1="${yOf(0).toFixed(1)}" x2="${w - padR}" y2="${yOf(0).toFixed(1)}" stroke="${gridStroke}" stroke-width="1" stroke-dasharray="3 3"/>`,
      `<polyline fill="none" stroke="${hlStroke}" stroke-width="2" points="${ptsFunding}"/>`,
      `<polyline fill="none" stroke="${morphoStroke}" stroke-width="2" points="${ptsMorpho}"/>`,
      `<text x="6" y="${padT + 4}" fill="${labelFill}" font-size="10" font-family="ui-monospace, monospace">${maxV.toFixed(0)}%</text>`,
      `<text x="6" y="${h - padB}" fill="${labelFill}" font-size="10" font-family="ui-monospace, monospace">${minV.toFixed(0)}%</text>`,
      `</svg>`,
    ].join("");
    renderSafeSvg(slot, svg);
  }

  function renderInspectorDialog() {
    renderDriftSvg(state.drift);

    const calls = state.snapshot?.pack_calls || [];
    $("trace-pack-count").textContent = `${calls.length} calls`;
    const grid = $("trace-pack-list");
    grid.replaceChildren();
    if (!calls.length) {
      const p = document.createElement("p");
      p.className = "empty-cell";
      p.textContent = "No Action Pack calls recorded yet.";
      grid.appendChild(p);
    } else {
      for (const c of calls) {
        const div = document.createElement("div");
        div.className = "trace-item";
        const left = document.createElement("span");
        left.textContent = c.ref || `${c.pack}/${c.action}`;
        const right = document.createElement("span");
        right.className = c.status === "ok" ? "val-pos" : "val-neg";
        right.textContent = c.status === "ok" ? `${Math.round(c.duration_ms || 0)}ms` : (c.error || "ERR");
        div.append(left, right);
        grid.appendChild(div);
      }
    }

    const list = $("snapshot-history-list");
    list.replaceChildren();
    if (!state.snapshots.length) {
      const li = document.createElement("li");
      li.className = "empty-cell";
      li.textContent = "No snapshots stored in SQLite yet.";
      list.appendChild(li);
    } else {
      for (const s of state.snapshots) {
        const li = document.createElement("li");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "snapshot-list__btn";
        const left = document.createElement("span");
        left.textContent = `${s.id} · ${fmtTime(s.created_at)} · ${s.source_mode.toUpperCase()}`;
        const right = document.createElement("span");
        right.textContent = `Spread ${s.top_spread_pp != null ? `${s.top_spread_pp.toFixed(1)}pp` : "—"} · HL ${s.top_funding_apr != null ? fmtPct(s.top_funding_apr, 1, true) : "—"} · Morpho ${s.best_morpho_apy != null ? fmtPct(s.best_morpho_apy, 2) : "—"}`;
        btn.append(left, right);
        btn.addEventListener("click", async () => {
          await loadSnapshotById(s.id);
          $("inspector-dialog").close();
        });
        li.appendChild(btn);
        list.appendChild(li);
      }
    }
  }

  function renderSnapshot(snap) {
    state.snapshot = snap;
    state.searchOverride = null;
    $("btn-clear-search").hidden = true;
    renderTicker(snap);
    renderKpis(snap);
    renderSpreadsView(snap);
    renderFundingView(snap, $("funding-filter").value);
    renderDefiView(snap);
  }

  // ---------- Briefs & Live SSE Quant Copilot ----------

  function appendTimelineRow(tag, text, rightText = "", variant = "") {
    const list = $("brief-timeline");
    const empty = list.querySelector(".timeline-empty");
    if (empty) empty.remove();

    const li = document.createElement("li");
    li.className = "timeline-item";
    const left = document.createElement("div");
    left.className = "timeline-item__left";
    const badge = document.createElement("span");
    badge.className = `timeline-tag${variant ? ` timeline-tag--${variant}` : ""}`;
    badge.textContent = tag;
    const msg = document.createElement("span");
    msg.textContent = text;
    left.append(badge, msg);

    const right = document.createElement("span");
    right.className = "mono-dim";
    right.textContent = rightText;
    li.append(left, right);
    list.appendChild(li);
  }

  function renderBriefList() {
    $("count-briefs").textContent = String(state.briefs.length);
    const list = $("brief-history-list");
    list.replaceChildren();
    if (!state.briefs.length) {
      const li = document.createElement("li");
      li.className = "empty-cell";
      li.textContent = "No briefs saved yet.";
      list.appendChild(li);
      return;
    }
    for (const b of state.briefs) {
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "brief-list__btn";
      if (state.activeBrief && state.activeBrief.id === b.id) {
        btn.setAttribute("aria-current", "true");
      }
      const q = document.createElement("span");
      q.className = "brief-list__q";
      q.textContent = b.question;
      const meta = document.createElement("span");
      meta.className = "brief-list__meta";
      const left = document.createElement("span");
      left.textContent = fmtTime(b.created_at);
      const right = document.createElement("span");
      right.textContent = b.status.toUpperCase();
      meta.append(left, right);
      btn.append(q, meta);
      btn.addEventListener("click", () => loadBriefById(b.id));
      li.appendChild(btn);
      list.appendChild(li);
    }
  }

  function renderBriefDetail(brief) {
    state.activeBrief = brief;
    $("brief-question").value = brief.question || "";
    $("brief-model-tag").textContent = `${brief.model || "b3os/default"} · ${brief.id}`;
    const pill = $("brief-status-pill");
    pill.textContent = (brief.status || "idle").toUpperCase();
    pill.className = `status-pill ${
      brief.status === "completed" ? "status-pill--ok"
      : brief.status === "failed" ? "status-pill--err"
      : "status-pill--blue"
    }`;

    const timeline = $("brief-timeline");
    timeline.replaceChildren();
    const events = brief.events || [];
    if (!events.length) {
      const li = document.createElement("li");
      li.className = "timeline-empty";
      li.textContent = "No timeline events recorded.";
      timeline.appendChild(li);
    } else {
      for (const ev of events) {
        renderSseTimelineEvent(ev.event_type, ev.payload);
      }
    }

    if (brief.chart_svg) {
      $("brief-chart-wrap").hidden = false;
      renderSafeSvg($("brief-chart-slot"), brief.chart_svg);
    } else {
      $("brief-chart-wrap").hidden = true;
    }

    renderSafeMarkdown($("brief-markdown"), brief.answer_markdown || "");
    $("sandbox-stdout").textContent = brief.quant_stdout || (brief.quant_stderr || "No stdout captured.");
    $("sandbox-code").textContent = brief.quant_code || "Sandbox execution disabled for this brief.";
    const sbMeta = brief.metrics?.sandbox;
    $("sandbox-meta-label").textContent = sbMeta
      ? `${sbMeta.sandbox_id || "sandbox"} · ${sbMeta.duration_ms ? `${Math.round(sbMeta.duration_ms)}ms` : sbMeta.status}`
      : (brief.include_quant_sandbox ? "code-interpreter" : "Skipped");

    $("btn-export-brief-md").disabled = !brief.answer_markdown;
    $("btn-export-brief-json").disabled = false;
    renderBriefList();
  }

  function renderSseTimelineEvent(type, data) {
    if (type === "status") {
      appendTimelineRow(data.stage || "status", data.message || "", "");
    } else if (type === "pack_call") {
      const ok = data.status === "ok";
      appendTimelineRow(
        "pack",
        data.ref || data.key || "action",
        ok ? `${Math.round(data.duration_ms || 0)}ms` : (data.error || "error"),
        ok ? "ok" : "err"
      );
    } else if (type === "sandbox") {
      const phase = data.phase || "run";
      const ok = phase !== "error" && data.status !== "error";
      appendTimelineRow(
        `sandbox:${phase}`,
        data.message || `code-interpreter (${data.sandbox_id || "ephemeral"}, egress: deny)`,
        data.duration_ms ? `${Math.round(data.duration_ms)}ms` : (data.error || ""),
        phase === "completed" && ok ? "ok" : (ok ? "" : "err")
      );
    } else if (type === "error") {
      appendTimelineRow("error", data.message || "Unknown error", "", "err");
    }
  }

  function closeActiveStream() {
    if (state.activeStream) {
      state.activeStream.close();
      state.activeStream = null;
    }
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function connectBriefStream(briefId) {
    closeActiveStream();
    state.streamBuffer = "";
    let finalized = false;

    const finalizeBrief = (briefObj) => {
      if (finalized) return;
      finalized = true;
      closeActiveStream();
      $("btn-run-brief").disabled = false;
      $("btn-run-brief").textContent = "Run Quant Brief";
      if (briefObj) {
        renderBriefDetail(briefObj);
      }
      void refreshBriefList().then(() => {
        if (!briefObj && (!state.activeBrief || state.activeBrief.id !== briefId)) {
          void loadBriefById(briefId);
        }
      });
    };

    const es = new EventSource(`./api/briefs/${encodeURIComponent(briefId)}/stream`);
    state.activeStream = es;

    const handle = (type) => (event) => {
      let data = {};
      try { data = JSON.parse(event.data); } catch (_) {}

      if (type === "status" || type === "pack_call" || type === "sandbox" || type === "error") {
        renderSseTimelineEvent(type, data);
        if (type === "error") {
          showAlert("Quant Brief Error", data.message || "Failed to generate brief");
        }
      } else if (type === "chart" && data.svg) {
        $("brief-chart-wrap").hidden = false;
        renderSafeSvg($("brief-chart-slot"), data.svg);
      } else if (type === "delta" && data.text) {
        state.streamBuffer += data.text;
        renderSafeMarkdown($("brief-markdown"), state.streamBuffer);
      } else if (type === "brief") {
        renderBriefDetail(data);
      } else if (type === "done") {
        finalizeBrief(state.activeBrief && state.activeBrief.id === briefId && state.activeBrief.answer_markdown ? state.activeBrief : null);
      }
    };

    for (const evType of ["status", "pack_call", "sandbox", "chart", "delta", "brief", "error", "done"]) {
      es.addEventListener(evType, handle(evType));
    }

    es.onerror = () => {
      if (es.readyState === EventSource.CLOSED && finalized) {
        closeActiveStream();
        $("btn-run-brief").disabled = false;
        $("btn-run-brief").textContent = "Run Quant Brief";
      }
    };

    // Lightweight polling fallback guarantees live brief completion behind SSE-buffering proxies.
    state.pollTimer = setInterval(async () => {
      if (finalized) return;
      try {
        const brief = await apiJson(`./api/briefs/${encodeURIComponent(briefId)}`, { method: "GET" });
        if (brief.chart_svg && $("brief-chart-wrap").hidden) {
          $("brief-chart-wrap").hidden = false;
          renderSafeSvg($("brief-chart-slot"), brief.chart_svg);
        }
        if (brief.status === "completed" || brief.status === "failed") {
          if (brief.status === "failed" && brief.error) {
            showAlert("Quant Brief Error", brief.error);
          }
          finalizeBrief(brief);
        }
      } catch (_) {
        // ignore transient poll failures while SSE is active
      }
    }, 1200);
  }

  // ---------- API Calls (strictly relative ./ paths) ----------

  async function apiJson(path, options = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await res.text();
    let payload = {};
    try { payload = text ? JSON.parse(text) : {}; } catch { payload = { detail: text }; }
    if (!res.ok) {
      const msg = payload.message || payload.detail || payload.error || `HTTP ${res.status}`;
      throw new Error(msg);
    }
    return payload;
  }

  async function loadHealth() {
    try {
      const h = await apiJson("./healthz", { method: "GET" });
      const pill = $("mode-pill");
      if (h.mode === "demo") {
        pill.textContent = "DEMO MODE";
        pill.className = "status-pill status-pill--warn";
      } else {
        pill.textContent = "LIVE · KEYLESS";
        pill.className = "status-pill status-pill--ok";
      }
    } catch (err) {
      $("mode-pill").textContent = "OFFLINE";
      $("mode-pill").className = "status-pill status-pill--err";
      showAlert("Health Check Failed", err.message);
    }
  }

  async function refreshSnapshotHistory() {
    try {
      const data = await apiJson("./api/snapshots?limit=25", { method: "GET" });
      state.snapshots = data.snapshots || [];
      state.drift = data.drift || [];
    } catch (_) {}
  }

  async function loadLatestSnapshot() {
    try {
      const data = await apiJson("./api/snapshots/latest", { method: "GET" });
      state.drift = data.drift || [];
      await refreshSnapshotHistory();
      if (data.snapshot) {
        renderSnapshot(data.snapshot);
      }
    } catch (_) {}
  }

  async function loadSnapshotById(id) {
    try {
      const snap = await apiJson(`./api/snapshots/${encodeURIComponent(id)}`, { method: "GET" });
      renderSnapshot(snap);
    } catch (err) {
      showAlert("Snapshot Load Error", err.message);
    }
  }

  async function runLiveScan() {
    clearAlert();
    const btn = $("btn-scan");
    const lbl = $("btn-scan-label");
    btn.disabled = true;
    btn.classList.add("is-loading");
    lbl.textContent = "Scanning 6 Packs…";
    try {
      const feeBps = Number($("fee-bps-input").value || 150);
      const snap = await apiJson("./api/scan", {
        method: "POST",
        body: JSON.stringify({ fee_bps: feeBps }),
      });
      await refreshSnapshotHistory();
      renderSnapshot(snap);
    } catch (err) {
      showAlert("Live Scan Failed", err.message);
    } finally {
      btn.disabled = false;
      btn.classList.remove("is-loading");
      lbl.textContent = "Refresh Live Scan";
    }
  }

  async function runSearch(query) {
    clearAlert();
    const btn = $("btn-search");
    btn.disabled = true;
    btn.textContent = "Searching…";
    try {
      const feeBps = Number($("fee-bps-input").value || 150);
      const res = await apiJson("./api/search", {
        method: "POST",
        body: JSON.stringify({ query, fee_bps: feeBps }),
      });
      state.searchOverride = res;
      $("btn-clear-search").hidden = false;
      $("spreads-meta").textContent = `Search results for "${query}" (${res.divergences.length} matched)`;
      renderSpreadsView(res);
    } catch (err) {
      showAlert("Cross-Venue Search Failed", err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Cross-Venue Search";
    }
  }

  async function triggerRoutine() {
    clearAlert();
    const btn = $("btn-routine");
    btn.disabled = true;
    btn.textContent = "Running Routine…";
    try {
      const res = await apiJson("./api/routine/pulse", {
        method: "POST",
        body: JSON.stringify({ fx_base: "USD", market_limit: 20 }),
      });
      const status = res.status || "submitted";
      showAlert("Routine market-pulse", `Status: ${status}${res.id ? ` (run ${res.id})` : ""}`);
      $("alert-banner").style.borderColor = "var(--b3-blue)";
      $("alert-banner").style.background = "var(--accent-soft)";
    } catch (err) {
      $("alert-banner").style.borderColor = "";
      $("alert-banner").style.background = "";
      showAlert("Routine Failed", err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Run Routine";
    }
  }

  async function refreshBriefList(opts = {}) {
    try {
      const data = await apiJson("./api/briefs?limit=25", { method: "GET" });
      state.briefs = data.briefs || [];
      renderBriefList();
      if (opts.autoLoadLatest && !state.activeBrief) {
        const latestCompleted = state.briefs.find((b) => b.status === "completed");
        if (latestCompleted) {
          await loadBriefById(latestCompleted.id);
        }
      }
      return state.briefs;
    } catch (_) {
      return [];
    }
  }

  async function loadBriefById(id) {
    closeActiveStream();
    try {
      const brief = await apiJson(`./api/briefs/${encodeURIComponent(id)}`, { method: "GET" });
      renderBriefDetail(brief);
    } catch (err) {
      showAlert("Brief Load Failed", err.message);
    }
  }

  async function submitBrief(question) {
    clearAlert();
    const includeSandbox = $("chk-sandbox").checked;
    const feeBps = Number($("brief-fee-bps").value || 150);
    const kellyScale = Number($("brief-kelly-scale").value || 0.5);

    $("btn-run-brief").disabled = true;
    $("btn-run-brief").textContent = "Streaming…";
    $("brief-status-pill").textContent = "RUNNING";
    $("brief-status-pill").className = "status-pill status-pill--blue";
    $("brief-timeline").replaceChildren();
    $("brief-chart-wrap").hidden = true;
    renderSafeMarkdown($("brief-markdown"), "Fetching live Action Packs and preparing quantitative verification…");

    try {
      const created = await apiJson("./api/briefs", {
        method: "POST",
        body: JSON.stringify({
          question,
          include_quant_sandbox: includeSandbox,
          fee_bps: feeBps,
          kelly_scale: kellyScale,
        }),
      });
      state.activeBrief = created.brief;
      await refreshBriefList();
      connectBriefStream(created.id);
    } catch (err) {
      $("btn-run-brief").disabled = false;
      $("btn-run-brief").textContent = "Run Quant Brief";
      $("brief-status-pill").textContent = "ERROR";
      $("brief-status-pill").className = "status-pill status-pill--err";
      showAlert("Quant Brief Error", err.message);
    }
  }

  function downloadFile(filename, content, mime) {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  // ---------- Wire Events & Bootstrap ----------

  function init() {
    setupTabs();
    setupDialogFallback();
    for (const table of document.querySelectorAll("table.data-table")) {
      setupSortableTable(table);
    }

    $("btn-theme").addEventListener("click", toggleTheme);
    $("btn-scan").addEventListener("click", runLiveScan);
    $("btn-routine").addEventListener("click", triggerRoutine);
    $("btn-alert-close").addEventListener("click", clearAlert);

    $("btn-inspector").addEventListener("click", async () => {
      await refreshSnapshotHistory();
      renderInspectorDialog();
      $("inspector-dialog").showModal();
    });

    $("btn-export-snapshot").addEventListener("click", () => {
      if (!state.snapshot) {
        showAlert("Export Unavailable", "Run a live scan before exporting snapshot JSON.");
        return;
      }
      downloadFile(
        `b3-market-radar-${state.snapshot.id || "snapshot"}.json`,
        JSON.stringify(state.snapshot, null, 2),
        "application/json"
      );
    });

    $("search-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const q = $("search-input").value.trim();
      if (!q) return;
      runSearch(q);
    });

    $("btn-clear-search").addEventListener("click", () => {
      $("search-input").value = "";
      $("btn-clear-search").hidden = true;
      $("spreads-meta").textContent = "Deterministic title alignment + fee-adjusted edge";
      if (state.snapshot) renderSpreadsView(state.snapshot);
    });

    $("funding-filter").addEventListener("input", (e) => {
      if (state.snapshot) renderFundingView(state.snapshot, e.target.value);
    });

    $("brief-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const q = $("brief-question").value.trim();
      if (q.length < 3) {
        showAlert("Question Required", "Enter a quantitative question (at least 3 characters).");
        return;
      }
      submitBrief(q);
    });

    for (const chip of document.querySelectorAll(".chip[data-prompt]")) {
      chip.addEventListener("click", () => {
        $("brief-question").value = chip.dataset.prompt || "";
        $("brief-question").focus();
      });
    }

    $("btn-new-brief").addEventListener("click", () => {
      closeActiveStream();
      state.activeBrief = null;
      $("brief-question").value = "";
      $("brief-question").focus();
      $("brief-timeline").replaceChildren();
      const li = document.createElement("li");
      li.className = "timeline-empty";
      li.textContent = "Ready for a new quantitative brief.";
      $("brief-timeline").appendChild(li);
      $("brief-chart-wrap").hidden = true;
      renderSafeMarkdown($("brief-markdown"), "");
      $("btn-export-brief-md").disabled = true;
      $("btn-export-brief-json").disabled = true;
      renderBriefList();
    });

    $("btn-export-brief-md").addEventListener("click", () => {
      if (!state.activeBrief?.answer_markdown) return;
      downloadFile(
        `b3-market-brief-${state.activeBrief.id}.md`,
        state.activeBrief.answer_markdown,
        "text/markdown"
      );
    });

    $("btn-export-brief-json").addEventListener("click", () => {
      if (!state.activeBrief) return;
      downloadFile(
        `b3-market-brief-${state.activeBrief.id}.json`,
        JSON.stringify(state.activeBrief, null, 2),
        "application/json"
      );
    });

    // Global keyboard shortcuts (when not typing in inputs)
    document.addEventListener("keydown", (e) => {
      const tag = document.activeElement?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "r" || e.key === "R") {
        e.preventDefault();
        runLiveScan();
      } else if (e.key === "t" || e.key === "T") {
        e.preventDefault();
        $("btn-inspector").click();
      }
    });

    loadHealth();
    loadLatestSnapshot();
    refreshBriefList({ autoLoadLatest: true });
  }

  document.addEventListener("DOMContentLoaded", init);
})();

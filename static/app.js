"use strict";

(() => {
  const SCHEME_KEY = "b3-market-radar-scheme";
  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
  const SVG_NS = "http://www.w3.org/2000/svg";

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
    hasAutoSelectedTab: false,
    tabsController: null,
    mode: "live",
    scanError: false,
    scanInFlight: false,
    searchSeq: 0,
    searchInFlightQuery: null,
    searchAbort: null,
    briefLoadSeq: 0,
    snapshotLoadSeq: 0,
    lastUpdated: "",
    filterText: "",
  };

  const $ = (id) => document.getElementById(id);

  // ---------- Small SVG Icon Helpers (12px for pills) ----------

  function makeCircleCheckSvg() {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "12");
    svg.setAttribute("height", "12");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.1");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const c = document.createElementNS(SVG_NS, "circle");
    c.setAttribute("cx", "12");
    c.setAttribute("cy", "12");
    c.setAttribute("r", "10");
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", "m9 12 2 2 4-4");
    svg.append(c, p);
    return svg;
  }

  function makeAlertCircleSvg() {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "12");
    svg.setAttribute("height", "12");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.1");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const c = document.createElementNS(SVG_NS, "circle");
    c.setAttribute("cx", "12");
    c.setAttribute("cy", "12");
    c.setAttribute("r", "10");
    const l1 = document.createElementNS(SVG_NS, "line");
    l1.setAttribute("x1", "12");
    l1.setAttribute("x2", "12");
    l1.setAttribute("y1", "8");
    l1.setAttribute("y2", "12");
    const l2 = document.createElementNS(SVG_NS, "line");
    l2.setAttribute("x1", "12");
    l2.setAttribute("x2", "12.01");
    l2.setAttribute("y1", "16");
    l2.setAttribute("y2", "16");
    svg.append(c, l1, l2);
    return svg;
  }

  function setPillContent(el, { text, tone = "quiet", liveDot = false, icon = null }) {
    el.replaceChildren();
    el.className = "b3-pill";
    el.dataset.tone = tone;
    if (liveDot) {
      const dot = document.createElement("span");
      dot.className = "b3-live-dot";
      dot.setAttribute("aria-hidden", "true");
      el.appendChild(dot);
    } else if (icon === "check") {
      el.appendChild(makeCircleCheckSvg());
    } else if (icon === "alert") {
      el.appendChild(makeAlertCircleSvg());
    }
    el.appendChild(document.createTextNode(text));
  }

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
          el.setAttribute("fill", "#3f3f46");
        } else if (!isDark && fill === "#9496a8") {
          el.setAttribute("fill", "#71717a");
        } else if (!isDark && stroke === "#535c89") {
          el.setAttribute("stroke", "#d4d4d8");
        } else if (isDark && (fill === "#fafafa" || darkBg.has(fill))) {
          if (el.tagName.toLowerCase() === "rect") {
            el.setAttribute("fill", "#1b1c20");
            el.setAttribute("stroke", "#34353a");
          }
        } else if (isDark && (fill === "#111114" || fill === "#3f3f46")) {
          el.setAttribute("fill", "#eeeef0");
        } else if (isDark && (fill === "#52525b" || fill === "#71717a")) {
          el.setAttribute("fill", "#a2a6ae");
        } else if (isDark && (stroke === "#d4d4d8" || stroke === "#e4e4e7")) {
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
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function fmtCount(val) {
    if (val === null || val === undefined || val === "" || Number.isNaN(Number(val))) return "—";
    const n = Number(val);
    if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
    if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
    return n.toLocaleString("en-US");
  }

  function readFeeBps(inputId = "fee-bps-input", fallback = 150) {
    const raw = $(inputId)?.value;
    if (raw === undefined || raw === null || String(raw).trim() === "") return fallback;
    const n = Number(raw);
    return Number.isFinite(n) ? Math.max(0, n) : fallback;
  }

  function fmtDurationMs(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    return `${Math.round(Number(val)).toLocaleString("en-US")} ms`;
  }

  function showAlert(title, message, tone = "error") {
    const banner = $("alert-banner");
    $("alert-title").textContent = title;
    $("alert-message").textContent = message;
    if (tone === "info") {
      banner.dataset.tone = "info";
    } else {
      delete banner.dataset.tone;
    }
    banner.hidden = false;
  }

  function clearAlert() {
    $("alert-banner").hidden = true;
  }

  // ---------- Color Scheme Toggle ----------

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
      renderFundingView(state.snapshot, state.filterText);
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

  function syncPrimaryCtaForTab(panelId) {
    const scanBtn = $("btn-scan");
    if (!scanBtn) return;
    // Keep strictly ONE brand primary CTA visible per view.
    if (panelId === "panel-copilot") {
      scanBtn.classList.remove("b3-btn-brand");
      scanBtn.classList.add("b3-btn-raised");
    } else {
      scanBtn.classList.remove("b3-btn-raised");
      scanBtn.classList.add("b3-btn-brand");
    }
  }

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
      syncPrimaryCtaForTab(targetId);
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

  // ---------- Sortable Tables (Invoker commands + clean fallback) ----------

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
      setPillContent(span, { text: "Buy Poly / Sell Kalshi", tone: "brand" });
    } else if (signal === "buy_kalshi_sell_polymarket") {
      setPillContent(span, { text: "Buy Kalshi / Sell Poly", tone: "success" });
    } else {
      setPillContent(span, { text: "No net edge", tone: "quiet" });
    }
    return span;
  }

  function updateTabBadge(elId, count) {
    const el = $(elId);
    if (!el) return;
    const n = Number(count || 0);
    el.textContent = String(n);
    el.hidden = n <= 0;
  }

  function renderStatusInline() {
    const wrap = $("status-inline");
    const txt = $("status-text");
    if (!wrap || !txt) return;
    if (state.mode === "offline") {
      wrap.dataset.tone = "error";
      wrap.title = "Service offline";
      txt.textContent = "Offline";
      return;
    }
    if (state.scanError) {
      wrap.dataset.tone = "error";
      wrap.title = "Latest market scan failed";
      txt.textContent = state.lastUpdated ? `Scan error · ${state.lastUpdated}` : "Scan error";
      return;
    }
    const sum = state.snapshot?.summary;
    const ok = Number(sum?.packs_ok || 0);
    const failed = Number(sum?.packs_failed || 0);
    const total = ok + failed;
    const isDemo = state.mode === "demo";
    if (failed > 0 && total > 0) {
      wrap.dataset.tone = "warning";
      wrap.title = `Degraded feed health: ${ok}/${total} feeds responding`;
      const label = isDemo ? `Demo ${ok}/${total}` : `Degraded ${ok}/${total}`;
      txt.textContent = state.lastUpdated ? `${label} · ${state.lastUpdated}` : label;
      return;
    }
    wrap.dataset.tone = isDemo ? "warning" : "live";
    wrap.title = total > 0 ? `All ${ok}/${total} feeds responding` : "Feed status";
    const label = isDemo ? "Demo" : "Live";
    txt.textContent = state.lastUpdated ? `${label} · ${state.lastUpdated}` : label;
  }

  function renderTicker(snap) {
    const box = $("ticker-items");
    if (box) box.replaceChildren();
    if (!snap) return;

    const addItem = (label, val, tone = "") => {
      if (!box) return;
      const el = document.createElement("span");
      el.className = "fx-item";
      const l = document.createElement("span");
      l.className = "fx-item__label";
      l.textContent = label;
      const v = document.createElement("span");
      v.className = `fx-item__val${tone ? ` fx-item__val--${tone}` : ""}`;
      v.textContent = val;
      el.append(l, v);
      box.appendChild(el);
    };

    const rates = snap.fx?.rates || {};
    for (const sym of ["EUR", "GBP", "JPY", "CHF"]) {
      if (rates[sym] !== undefined) {
        addItem(`USD/${sym}`, Number(rates[sym]).toFixed(sym === "JPY" ? 2 : 4));
      }
    }

    const vault = (snap.morpho_vaults || [])[0];
    if (vault) {
      addItem(`Morpho ${vault.asset}`, `${fmtPct(vault.net_apy_pct, 2)}`, "pos");
    }

    const funding = snap.funding || [];
    for (const row of funding.slice(0, 3)) {
      const tone = row.annualized_apr_pct >= 0 ? "pos" : "neg";
      addItem(`HL ${row.coin}`, `${fmtPct(row.annualized_apr_pct, 1, true)}`, tone);
    }

    state.lastUpdated = fmtTime(snap.created_at);
    renderStatusInline();
  }

  function renderKpis(snap) {
    if (!snap) return;
    const sum = snap.summary || {};
    const latestMeta = state.snapshots.find((s) => s.id === snap.id) || state.snapshots[0] || {};
    const poly = snap.polymarket_markets || [];
    const kalshi = snap.kalshi_markets || [];
    const divergences = snap.divergences || [];
    const funding = snap.funding || [];
    const vaults = snap.morpho_vaults || [];
    const dexPairs = snap.dex?.pairs || [];
    const dexBoosted = snap.dex?.boosted || [];

    const setDelta = (elId, val, unit, { maxAbs = Infinity } = {}) => {
      const el = $(elId);
      const n = Number(val);
      if (
        val === null ||
        val === undefined ||
        Number.isNaN(n) ||
        Math.abs(n) < 0.01 ||
        Math.abs(n) > maxAbs
      ) {
        el.textContent = "";
        el.removeAttribute("title");
        el.hidden = true;
        return;
      }
      el.textContent = `${n > 0 ? "+" : ""}${n.toFixed(2)}${unit}`;
      el.className = `delta-badge ${n >= 0 ? "delta-badge--pos" : "delta-badge--neg"}`;
      el.title = "Change vs previous scan";
      el.hidden = false;
    };

    // Slot 1: Top spread (or Active markets when no direct overlap)
    if (divergences.length > 0 && sum.top_spread_pp != null) {
      $("kpi-spread-label").textContent = "Top spread";
      $("kpi-spread-value").textContent = `${Number(sum.top_spread_pp).toFixed(1)} pp`;
      $("kpi-spread-sub").textContent = `${sum.divergence_count || divergences.length} matched · ${sum.actionable_divergences || 0} net positive`;
      // Suppress discontinuous matcher-upgrade deltas (> 30 pp) so unexplained crimson jumps never alarm users.
      setDelta("kpi-spread-delta", latestMeta.delta_spread_pp, " pp", { maxAbs: 30 });
    } else {
      const totalMarkets = poly.length + kalshi.length;
      $("kpi-spread-label").textContent = "Active markets";
      $("kpi-spread-value").textContent = `${totalMarkets} tracked`;
      $("kpi-spread-sub").textContent = `${poly.length} Polymarket · ${kalshi.length} Kalshi open`;
      setDelta("kpi-spread-delta", null, "");
    }

    // Slot 2: Peak Hyperliquid funding (or Polymarket 24h vol when Hyperliquid upstream is unavailable)
    if (funding.length > 0 && sum.top_funding_apr != null) {
      const firstFunding = funding[0];
      $("kpi-funding-label").textContent = "Peak perp funding";
      $("kpi-funding-value").textContent = `${sum.top_funding_coin} ${fmtPct(sum.top_funding_apr, 1, true)}`;
      $("kpi-funding-sub").textContent = firstFunding?.net_carry_vs_morpho_pct != null
        ? `Net vs Morpho: ${fmtPct(firstFunding.net_carry_vs_morpho_pct, 1, true)} APR`
        : "Hyperliquid hourly rate annualized";
      $("kpi-funding-sub").removeAttribute("title");
      setDelta("kpi-funding-delta", latestMeta.delta_funding_apr, "%");
    } else if (poly.length > 0 && (poly[0].volume_24h || 0) > 0) {
      $("kpi-funding-label").textContent = "Polymarket 24h vol";
      $("kpi-funding-value").textContent = fmtUsd(poly[0].volume_24h);
      $("kpi-funding-sub").textContent = poly[0].title;
      $("kpi-funding-sub").title = poly[0].title;
      setDelta("kpi-funding-delta", null, "");
    } else {
      $("kpi-funding-label").textContent = "DEX liquidity pools";
      $("kpi-funding-value").textContent = `${dexPairs.length} pools`;
      $("kpi-funding-sub").textContent = `${dexBoosted.length} promoted tokens tracked`;
      $("kpi-funding-sub").removeAttribute("title");
      setDelta("kpi-funding-delta", null, "");
    }

    // Slot 3: Best Morpho APY
    const topVault = vaults[0];
    $("kpi-morpho-label").textContent = "Best Morpho APY";
    $("kpi-morpho-value").textContent = sum.best_morpho_apy != null ? fmtPct(sum.best_morpho_apy, 2) : "—";
    $("kpi-morpho-sub").textContent = topVault
      ? `${topVault.name} · ${fmtUsd(topVault.tvl_usd)} TVL`
      : "Ethereum mainnet MetaMorpho net yield";
    setDelta("kpi-morpho-delta", latestMeta.delta_morpho_apy, "%");

    // Slot 4: Scan latency (feed count integrated cleanly into subtext, zero corner pill)
    const ok = sum.packs_ok || 0;
    const failed = sum.packs_failed || 0;
    const total = ok + failed;
    const subEl = $("kpi-packs-sub");
    $("kpi-packs-label").textContent = "Scan latency";
    $("kpi-packs-value").textContent = snap.duration_ms ? fmtDurationMs(snap.duration_ms) : "—";
    const subParts = [];
    if (total > 0) subParts.push(`${ok}/${total} feeds`);
    subParts.push(`${vaults.length} ${vaults.length === 1 ? "vault" : "vaults"}`);
    if (snap.source_mode === "demo") subParts.push("demo");
    subEl.textContent = subParts.join(" · ");
    if (failed > 0) {
      const failedRefs = (snap.pack_calls || [])
        .filter((c) => c.status !== "ok")
        .map((c) => c.ref || `${c.pack}/${c.action}`)
        .join(", ");
      subEl.title = `Partial feed availability (${failedRefs} temporarily unavailable)`;
    } else {
      subEl.title = `${dexPairs.length} DEX pools responding`;
    }
  }

  function renderSpreadsView(data, { searchQuery = "", filterText = "" } = {}) {
    if (!data) return;
    const allDivergences = data.divergences || [];
    const allPoly = data.polymarket_markets || [];
    const allKalshi = data.kalshi_markets || [];

    updateTabBadge("count-spreads", allDivergences.length > 0 ? allDivergences.length : allPoly.length + allKalshi.length);

    const q = filterText.trim().toLowerCase();
    const feePct = readFeeBps("fee-bps-input", 150) / 100;
    const divergences = q
      ? allDivergences.filter((row) =>
          `${row.polymarket_title || ""} ${row.kalshi_title || ""} ${row.kalshi_ticker || ""}`.toLowerCase().includes(q)
        )
      : allDivergences;
    const poly = q
      ? allPoly.filter((m) => (m.title || "").toLowerCase().includes(q))
      : allPoly;
    const kalshi = q
      ? allKalshi.filter((m) => `${m.title || ""} ${m.ticker || ""}`.toLowerCase().includes(q))
      : allKalshi;

    $("poly-count").textContent = `${poly.length} ${poly.length === 1 ? "market" : "markets"}`;
    $("kalshi-count").textContent = `${kalshi.length} ${kalshi.length === 1 ? "contract" : "contracts"}`;

    const emptyWell = $("spreads-empty-well");
    const tableWrap = $("spreads-table-wrap");
    const tbody = $("tbody-spreads");
    tbody.replaceChildren();

    if (!divergences.length) {
      tableWrap.hidden = true;
      emptyWell.hidden = false;
      const activeQ = searchQuery || filterText.trim();
      $("spreads-empty-text").textContent = activeQ
        ? `No overlapping contracts matched "${activeQ}". Press Enter to query venues or try:`
        : "No direct Polymarket–Kalshi overlap in top list. Try a topic search:";
    } else {
      emptyWell.hidden = true;
      tableWrap.hidden = false;
      for (const row of divergences) {
        const absSpread = Math.abs(Number(row.spread_pp || 0));
        const netEdge = Math.max(0, Number((absSpread - feePct).toFixed(2)));
        const sig = netEdge > 0
          ? (row.spread_pp > 0 ? "buy_polymarket_sell_kalshi" : "buy_kalshi_sell_polymarket")
          : "no_edge";
        let liqWeight;
        if (row.liquidity_weight != null && Number.isFinite(Number(row.liquidity_weight))) {
          liqWeight = Number(row.liquidity_weight);
        } else {
          const origNet = Number(row.net_edge_pp || 0);
          if (origNet > 0 && row.liquidity_weighted_edge_pp != null) {
            liqWeight = Number(row.liquidity_weighted_edge_pp) / origNet;
          } else {
            const polyDepth = Number(row.polymarket_liquidity || row.polymarket_volume_24h || 0);
            const kalshiDepth = Number(row.kalshi_open_interest || row.kalshi_volume || 0);
            const depths = [polyDepth, kalshiDepth].filter((v) => v > 0);
            const minDepth = depths.length ? Math.min(...depths) : 0;
            liqWeight = minDepth > 0 ? Math.min(1.0, Math.log10(minDepth + 1.0) / 6.0) : 0.25;
          }
        }
        const liqEdge = netEdge > 0 ? Number((netEdge * liqWeight).toFixed(2)) : 0;

        const tr = document.createElement("tr");

        const tdTitle = document.createElement("td");
        tdTitle.className = "cell-title";
        tdTitle.dataset.value = row.polymarket_title;
        tdTitle.title = `${row.polymarket_title}\nKalshi (${row.kalshi_ticker}): ${row.kalshi_title}`;
        const mainText = document.createElement("div");
        mainText.className = "title-clamp";
        mainText.textContent = row.polymarket_title;
        const subText = document.createElement("span");
        subText.className = "cell-sub";
        subText.textContent = `Kalshi: ${row.kalshi_title}`;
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
        tdSpread.dataset.value = String(absSpread);
        tdSpread.textContent = `${row.spread_pp > 0 ? "+" : ""}${row.spread_pp.toFixed(1)} pp`;

        const tdNet = document.createElement("td");
        tdNet.className = `num ${netEdge > 0 ? "val-accent" : ""}`;
        tdNet.dataset.value = String(netEdge);
        tdNet.textContent = `${netEdge.toFixed(1)} pp`;

        const tdLiq = document.createElement("td");
        tdLiq.className = "num";
        tdLiq.dataset.value = String(liqEdge);
        tdLiq.textContent = `${liqEdge.toFixed(2)} pp`;

        const tdSig = document.createElement("td");
        tdSig.dataset.value = sig;
        tdSig.appendChild(makeSignalPill(sig));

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
      td.textContent = "No active Polymarket contracts returned.";
      tr.appendChild(td);
      polyBody.appendChild(tr);
    } else {
      for (const m of poly.slice(0, 15)) {
        const tr = document.createElement("tr");
        const tdQ = document.createElement("td");
        tdQ.className = "cell-title";
        tdQ.dataset.value = m.title;
        tdQ.title = m.title;
        if (m.url && /^https:\/\//.test(m.url)) {
          const a = document.createElement("a");
          a.className = "cell-link title-clamp";
          a.href = m.url;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.textContent = m.title;
          tdQ.appendChild(a);
        } else {
          const div = document.createElement("div");
          div.className = "title-clamp";
          div.textContent = m.title;
          tdQ.appendChild(div);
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
      td.textContent = "No active single-event Kalshi contracts returned. Try a topic search above.";
      tr.appendChild(td);
      kalshiBody.appendChild(tr);
    } else {
      for (const m of kalshi.slice(0, 15)) {
        const tr = document.createElement("tr");
        const tdT = document.createElement("td");
        tdT.className = "cell-title";
        tdT.dataset.value = m.title;
        // Move raw Kalshi ticker into secondary hover metadata instead of noisy stacked text
        tdT.title = m.ticker ? `${m.title} (${m.ticker})` : m.title;
        if (m.url && /^https:\/\//.test(m.url)) {
          const a = document.createElement("a");
          a.className = "cell-link title-clamp";
          a.href = m.url;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.textContent = m.title;
          tdT.appendChild(a);
        } else {
          const div = document.createElement("div");
          div.className = "title-clamp";
          div.textContent = m.title;
          tdT.appendChild(div);
        }
        const tdP = document.createElement("td");
        tdP.className = "num";
        tdP.dataset.value = String(m.yes_prob);
        tdP.textContent = fmtProb(m.yes_prob);
        const tdV = document.createElement("td");
        tdV.className = "num";
        tdV.dataset.value = m.volume != null ? String(m.volume) : "-1";
        tdV.textContent = fmtCount(m.volume);
        if (m.volume == null && m.series_volume != null) {
          tdV.title = `Per-contract volume omitted by search (series total: ${fmtCount(m.series_volume)})`;
        }
        const tdO = document.createElement("td");
        tdO.className = "num";
        tdO.dataset.value = m.open_interest != null ? String(m.open_interest) : "-1";
        tdO.textContent = fmtCount(m.open_interest);
        if (m.open_interest == null) {
          tdO.title = "Open interest not provided by search endpoint";
        }
        tr.append(tdT, tdP, tdV, tdO);
        kalshiBody.appendChild(tr);
      }
    }
  }

  function renderFundingView(snap, filterText = "") {
    const allRows = snap?.funding || [];
    updateTabBadge("count-funding", allRows.length);

    const emptyWell = $("funding-empty-well");
    const content = $("funding-content");
    if (!allRows.length) {
      emptyWell.hidden = false;
      content.hidden = true;
      return;
    }
    emptyWell.hidden = true;
    content.hidden = false;

    const q = filterText.trim().toLowerCase();
    const rows = q ? allRows.filter((r) => r.coin.toLowerCase().includes(q)) : allRows;

    renderSafeSvg($("funding-chart-slot"), snap?.chart_svg || "");

    const tbody = $("tbody-funding");
    tbody.replaceChildren();
    if (!rows.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 9;
      td.className = "empty-cell";
      td.textContent = `No Hyperliquid perps matching "${filterText}".`;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const r of rows.slice(0, 60)) {
      const tr = document.createElement("tr");

      const tdCoin = document.createElement("td");
      tdCoin.className = "cell-title";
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
      const dirLabel =
        r.direction === "positive_carry" ? "Positive carry"
        : r.direction === "negative_carry" ? "Negative carry"
        : "Neutral";
      const dirTone =
        r.direction === "positive_carry" ? "success"
        : r.direction === "negative_carry" ? "error"
        : "quiet";
      setPillContent(pill, { text: dirLabel, tone: dirTone });
      tdDir.appendChild(pill);

      tr.append(tdCoin, tdMid, tdRate, tdApr, tdBin, tdByb, tdCex, tdCarry, tdDir);
      tbody.appendChild(tr);
    }
  }

  function renderDefiView(snap, filterText = "") {
    const allVaults = snap?.morpho_vaults || [];
    const allPairs = snap?.dex?.pairs || [];
    const allBoosted = snap?.dex?.boosted || [];

    updateTabBadge("count-defi", allVaults.length + allPairs.length);

    const q = filterText.trim().toLowerCase();
    const vaults = q
      ? allVaults.filter((v) => `${v.name || ""} ${v.asset || ""} ${v.chain_name || ""}`.toLowerCase().includes(q))
      : allVaults;
    const pairs = q
      ? allPairs.filter((p) => `${p.symbol || ""} ${p.dex_id || ""} ${p.chain_id || ""}`.toLowerCase().includes(q))
      : allPairs;
    const boosted = q
      ? allBoosted.filter((b) => `${b.chain_id || ""} ${b.description || ""} ${b.token_address || ""}`.toLowerCase().includes(q))
      : allBoosted;

    $("morpho-count").textContent = `${vaults.length} ${vaults.length === 1 ? "vault" : "vaults"}`;
    $("dex-pairs-count").textContent = `${pairs.length} ${pairs.length === 1 ? "pair" : "pairs"}`;
    $("dex-boosted-count").textContent = `${boosted.length} ${boosted.length === 1 ? "token" : "tokens"}`;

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
        tdC.textContent = v.chain_name.charAt(0).toUpperCase() + v.chain_name.slice(1);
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
        tdAddr.className = "mono";
        tdAddr.style.fontSize = "12px";
        tdAddr.style.color = "var(--app-stext)";
        tdAddr.textContent = v.address ? `${v.address.slice(0, 8)}…${v.address.slice(-6)}` : "—";
        tdAddr.title = v.address || "";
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
        tdChain.dataset.value = b.chain_id;
        tdChain.textContent = b.chain_id;
        const tdTok = document.createElement("td");
        const shortAddr = b.token_address.length > 16
          ? `${b.token_address.slice(0, 8)}…${b.token_address.slice(-6)}`
          : b.token_address;
        const head = document.createElement("div");
        head.className = "mono";
        head.style.fontSize = "12px";
        head.textContent = shortAddr;
        const desc = document.createElement("span");
        desc.className = "cell-sub";
        desc.textContent = b.description || "Paid DEX Screener boost listing";
        tdTok.append(head, desc);
        const tdAmt = document.createElement("td");
        tdAmt.className = "num";
        tdAmt.dataset.value = String(b.total_amount || b.amount || 0);
        tdAmt.textContent = fmtCount(b.total_amount || b.amount || 0);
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
      p.textContent = "Capture 2+ scans to plot historical funding and Morpho APY drift.";
      slot.appendChild(p);
      return;
    }

    const w = 720;
    const h = 150;
    const padL = 44;
    const padR = 16;
    const padT = 28;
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
    const hlStroke = isDark ? "#5693ff" : "#306aff";
    const morphoStroke = isDark ? "#4ade80" : "#00c85a";

    const svg = [
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" role="img" aria-label="Historical funding and Morpho APY drift">`,
      `<rect x="0.5" y="0.5" width="${w - 1}" height="${h - 1}" rx="8" fill="${bgFill}" stroke="${bgStroke}"/>`,
      `<text x="14" y="18" fill="${labelFill}" font-size="11" font-weight="500" font-family="Manrope App, ui-sans-serif, system-ui, sans-serif">Peak funding APR (blue) vs Morpho USDC APY (green)</text>`,
      `<line x1="${padL}" y1="${yOf(0).toFixed(1)}" x2="${w - padR}" y2="${yOf(0).toFixed(1)}" stroke="${gridStroke}" stroke-width="1" stroke-dasharray="3 3"/>`,
      `<polyline fill="none" stroke="${hlStroke}" stroke-width="2" points="${ptsFunding}"/>`,
      `<polyline fill="none" stroke="${morphoStroke}" stroke-width="2" points="${ptsMorpho}"/>`,
      `<text x="6" y="${padT + 4}" fill="${labelFill}" font-size="10.5" font-family="Manrope App, ui-sans-serif, system-ui, sans-serif">${maxV.toFixed(0)}%</text>`,
      `<text x="6" y="${h - padB}" fill="${labelFill}" font-size="10.5" font-family="Manrope App, ui-sans-serif, system-ui, sans-serif">${minV.toFixed(0)}%</text>`,
      `</svg>`,
    ].join("");
    renderSafeSvg(slot, svg);
  }

  function renderInspectorDialog() {
    const driftSeries = Array.isArray(state.drift) ? state.drift : [];
    renderDriftSvg(driftSeries);

    const calls = state.snapshot?.pack_calls || [];
    $("trace-pack-count").textContent = `${calls.length} calls`;
    const grid = $("trace-pack-list");
    grid.replaceChildren();
    if (!calls.length) {
      const p = document.createElement("p");
      p.className = "empty-cell";
      p.textContent = "No action pack calls recorded yet.";
      grid.appendChild(p);
    } else {
      for (const c of calls) {
        const div = document.createElement("div");
        div.className = "trace-item";
        const left = document.createElement("span");
        left.className = "trace-item__ref";
        left.textContent = c.ref || `${c.pack}/${c.action}`;
        const right = document.createElement("span");
        right.className = c.status === "ok" ? "val-pos tabular-nums" : "val-neg";
        right.textContent = c.status === "ok" ? fmtDurationMs(c.duration_ms || 0) : "Unavailable";
        right.title = c.error || "";
        div.append(left, right);
        grid.appendChild(div);
      }
    }

    const list = $("snapshot-history-list");
    list.replaceChildren();
    const snapshots = Array.isArray(state.snapshots) ? state.snapshots : [];
    if (!snapshots.length) {
      const li = document.createElement("li");
      li.className = "empty-cell";
      li.textContent = "No snapshots saved yet.";
      list.appendChild(li);
    } else {
      for (const s of snapshots) {
        const li = document.createElement("li");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "snapshot-list__btn";
        const left = document.createElement("span");
        left.textContent = `${fmtTime(s.created_at)} · ${s.source_mode === "demo" ? "Demo" : "Live"}`;
        const right = document.createElement("span");
        right.style.color = "var(--app-stext)";
        const parts = [];
        if (s.top_spread_pp != null && Number.isFinite(Number(s.top_spread_pp))) {
          parts.push(`Spread ${Number(s.top_spread_pp).toFixed(1)} pp`);
        }
        if (s.top_funding_apr != null) parts.push(`HL ${fmtPct(s.top_funding_apr, 1, true)}`);
        if (s.best_morpho_apy != null) parts.push(`Morpho ${fmtPct(s.best_morpho_apy, 2)}`);
        right.textContent = parts.join(" · ") || "Snapshot captured";
        btn.append(left, right);
        btn.addEventListener("click", async () => {
          $("inspector-dialog").close();
          await loadSnapshotById(s.id);
        });
        li.appendChild(btn);
        list.appendChild(li);
      }
    }
  }

  function applyLiveFilter(rawText) {
    state.filterText = String(rawText || "");
    const activeData = state.searchOverride || state.snapshot;
    if (activeData) {
      renderSpreadsView(activeData, {
        searchQuery: state.searchOverride?.query || "",
        filterText: state.searchOverride ? "" : state.filterText,
      });
    }
    if (state.snapshot) {
      renderDefiView(state.snapshot, state.filterText);
      renderFundingView(state.snapshot, state.filterText);
    }
  }

  function cancelInFlightSearch() {
    state.searchSeq += 1;
    state.searchInFlightQuery = null;
    if (state.searchAbort) {
      state.searchAbort.abort();
      state.searchAbort = null;
    }
    setTopicChipsDisabled(false);
    const input = $("search-input");
    if (input) input.removeAttribute("aria-busy");
  }

  function setTopicChipsDisabled(disabled) {
    for (const chip of document.querySelectorAll(".topic-chip[data-topic]")) {
      chip.disabled = Boolean(disabled);
    }
  }

  function renderSnapshot(snap) {
    cancelInFlightSearch();
    state.scanError = false;
    state.snapshot = snap;
    state.searchOverride = null;
    $("btn-clear-search").hidden = true;
    renderTicker(snap);
    renderKpis(snap);
    renderSpreadsView(snap, { filterText: state.filterText });
    renderDefiView(snap, state.filterText);
    renderFundingView(snap, state.filterText);

    // On first load, if prediction books are empty while DeFi vaults are populated, land on DeFi tab.
    if (!state.hasAutoSelectedTab && state.tabsController) {
      state.hasAutoSelectedTab = true;
      const polyCount = (snap.polymarket_markets || []).length;
      const kalshiCount = (snap.kalshi_markets || []).length;
      const defiCount = (snap.morpho_vaults || []).length + (snap.dex?.pairs || []).length;
      if (polyCount === 0 && kalshiCount === 0 && defiCount > 0) {
        state.tabsController.activateTab($("tab-defi"), false);
      }
    }
  }

  // ---------- Briefs & Live SSE Quant Copilot ----------

  function appendTimelineRow(tag, text, rightText = "", tone = "brand") {
    const list = $("brief-timeline");
    const empty = list.querySelector(".timeline-empty");
    if (empty) empty.remove();

    const li = document.createElement("li");
    li.className = "timeline-item";
    const left = document.createElement("div");
    left.className = "timeline-item__left";
    const badge = document.createElement("span");
    setPillContent(badge, { text: tag, tone });
    const msg = document.createElement("span");
    msg.textContent = text;
    left.append(badge, msg);

    const right = document.createElement("span");
    right.className = "b3-label tabular-nums";
    right.textContent = rightText;
    li.append(left, right);
    list.appendChild(li);
  }

  function renderBriefList() {
    updateTabBadge("count-briefs", state.briefs.length);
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
      btn.className = "b3-nav-item brief-list__btn";
      if (state.activeBrief && state.activeBrief.id === b.id) {
        btn.classList.add("active");
        btn.setAttribute("aria-current", "page");
      }
      const q = document.createElement("span");
      q.className = "brief-list__q";
      q.textContent = b.question;
      const meta = document.createElement("span");
      meta.className = "brief-list__meta";
      const left = document.createElement("span");
      left.textContent = fmtTime(b.created_at);
      const right = document.createElement("span");
      right.textContent =
        b.status === "completed" ? "Ready"
        : b.status === "failed" ? "Failed"
        : b.status === "queued" ? "Queued"
        : "Running";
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
    $("brief-meta-tag").textContent = brief.created_at ? `Generated ${fmtTime(brief.created_at)}` : "";

    const pill = $("brief-status-pill");
    if (brief.status === "completed") {
      setPillContent(pill, { text: "Ready", tone: "success", icon: "check" });
    } else if (brief.status === "failed") {
      setPillContent(pill, { text: "Failed", tone: "error", icon: "alert" });
    } else if (brief.status === "queued") {
      setPillContent(pill, { text: "Queued", tone: "brand" });
    } else {
      setPillContent(pill, { text: "Running", tone: "brand" });
    }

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
    $("sandbox-code").textContent = brief.quant_code || "Sandbox execution skipped for this brief.";
    const sbMeta = brief.metrics?.sandbox;
    const isLocalFallback = sbMeta?.fallback || sbMeta?.verification_mode === "local_python_fallback";
    if (isLocalFallback) {
      $("sandbox-meta-label").textContent = sbMeta?.duration_ms
        ? `Local Python fallback · Verified in ${fmtDurationMs(sbMeta.duration_ms)}`
        : "Local Python fallback";
    } else if (sbMeta?.duration_ms) {
      $("sandbox-meta-label").textContent = `Verified in ${fmtDurationMs(sbMeta.duration_ms)}`;
    } else {
      $("sandbox-meta-label").textContent = brief.include_quant_sandbox ? "Isolated Python" : "Skipped";
    }

    $("btn-export-brief-md").disabled = !brief.answer_markdown;
    $("btn-export-brief-json").disabled = false;
    renderBriefList();
  }

  function setBriefRunButtonBusy(busy) {
    const btn = $("btn-run-brief");
    if (!btn) return;
    btn.disabled = Boolean(busy);
    btn.textContent = busy ? "Streaming…" : "Run quant brief";
  }

  function renderSseTimelineEvent(type, data) {
    if (type === "status") {
      const stage = data.stage ? data.stage.charAt(0).toUpperCase() + data.stage.slice(1) : "Status";
      appendTimelineRow(stage, data.message || "", "", "brand");
    } else if (type === "pack_call") {
      const ok = data.status === "ok";
      appendTimelineRow(
        "Feed",
        data.ref || data.key || "action",
        ok ? fmtDurationMs(data.duration_ms || 0) : "Unavailable",
        ok ? "success" : "error"
      );
    } else if (type === "sandbox") {
      const phase = data.phase || "run";
      const ok = phase !== "error" && data.status !== "error";
      const tone =
        phase === "fallback" ? "warning"
        : phase === "completed" && ok ? "success"
        : (ok ? "brand" : "error");
      appendTimelineRow(
        phase === "fallback" ? "Fallback" : "Sandbox",
        data.message || "Isolated Python verification",
        data.duration_ms ? fmtDurationMs(data.duration_ms) : "",
        tone
      );
    } else if (type === "error") {
      appendTimelineRow("Error", data.message || "Unknown error", "", "error");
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

  function connectBriefStream(briefId, { seq = state.briefLoadSeq } = {}) {
    closeActiveStream();
    state.streamBuffer = "";
    let finalized = false;
    const seenEventIds = new Set();

    const isStale = () => seq !== state.briefLoadSeq;

    const finalizeBrief = (briefObj) => {
      if (finalized) return;
      finalized = true;
      closeActiveStream();
      if (isStale()) return;
      setBriefRunButtonBusy(false);
      if (briefObj) {
        renderBriefDetail(briefObj);
      }
      void refreshBriefList().then(() => {
        if (isStale()) return;
        if (!briefObj && (!state.activeBrief || state.activeBrief.id !== briefId || !state.activeBrief.answer_markdown)) {
          void loadBriefById(briefId);
        }
      });
    };

    const es = new EventSource(`./api/briefs/${encodeURIComponent(briefId)}/stream`);
    state.activeStream = es;

    const handle = (type) => (event) => {
      if (isStale()) {
        closeActiveStream();
        return;
      }
      if (event.lastEventId) {
        if (seenEventIds.has(event.lastEventId)) return;
        seenEventIds.add(event.lastEventId);
      }
      let data = {};
      try { data = JSON.parse(event.data); } catch (_) {}

      if (type === "status" || type === "pack_call" || type === "sandbox" || type === "error") {
        renderSseTimelineEvent(type, data);
        if (type === "error") {
          showAlert("Quant brief error", data.message || "Failed to generate brief");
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
      if (isStale()) {
        closeActiveStream();
        return;
      }
      if (es.readyState === EventSource.CLOSED && finalized) {
        closeActiveStream();
        setBriefRunButtonBusy(false);
      }
    };

    state.pollTimer = setInterval(async () => {
      if (finalized || isStale()) {
        if (isStale()) closeActiveStream();
        return;
      }
      try {
        const brief = await apiJson(`./api/briefs/${encodeURIComponent(briefId)}`, { method: "GET" });
        if (finalized || isStale()) return;
        if (brief.chart_svg && $("brief-chart-wrap").hidden) {
          $("brief-chart-wrap").hidden = false;
          renderSafeSvg($("brief-chart-slot"), brief.chart_svg);
        }
        if (brief.status === "completed" || brief.status === "failed") {
          if (brief.status === "failed" && brief.error) {
            showAlert("Quant brief error", brief.error);
          }
          finalizeBrief(brief);
        }
      } catch (_) {}
    }, 1200);
  }

  // ---------- API Calls (strictly relative ./ paths) ----------

  async function apiJson(path, options = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await res.text();
    if (!res.ok) {
      let errPayload = {};
      try { errPayload = text ? JSON.parse(text) : {}; } catch { errPayload = { detail: text }; }
      const msg = errPayload.message || errPayload.detail || errPayload.error || `HTTP ${res.status}`;
      throw new Error(msg);
    }
    if (!text) return {};
    try {
      return JSON.parse(text);
    } catch {
      throw new Error(`Invalid JSON response (HTTP ${res.status})`);
    }
  }

  async function loadHealth() {
    try {
      const h = await apiJson("./healthz", { method: "GET" });
      state.mode = h.mode === "demo" ? "demo" : "live";
      renderStatusInline();
    } catch (err) {
      state.mode = "offline";
      renderStatusInline();
      showAlert("Service offline", err.message);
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
      } else {
        await runLiveScan();
      }
    } catch (err) {
      state.scanError = true;
      renderStatusInline();
      showAlert("Snapshot load error", err?.message || "Unable to load latest market snapshot.");
    }
  }

  async function loadSnapshotById(id) {
    const seq = ++state.snapshotLoadSeq;
    try {
      const snap = await apiJson(`./api/snapshots/${encodeURIComponent(id)}`, { method: "GET" });
      if (seq !== state.snapshotLoadSeq) return;
      renderSnapshot(snap);
    } catch (err) {
      if (seq !== state.snapshotLoadSeq) return;
      showAlert("Snapshot load error", err.message);
    }
  }

  async function runLiveScan() {
    if (state.scanInFlight) return;
    state.scanInFlight = true;
    clearAlert();
    const btn = $("btn-scan");
    const retryBtn = $("btn-retry-funding");
    const lbl = $("btn-scan-label");
    btn.disabled = true;
    if (retryBtn) retryBtn.disabled = true;
    btn.classList.add("is-loading");
    lbl.textContent = "Scanning…";
    try {
      const feeBps = readFeeBps("fee-bps-input", 150);
      const snap = await apiJson("./api/scan", {
        method: "POST",
        body: JSON.stringify({ fee_bps: feeBps }),
      });
      state.scanError = false;
      await refreshSnapshotHistory();
      renderSnapshot(snap);
    } catch (err) {
      state.scanError = true;
      renderStatusInline();
      showAlert("Scan failed", err.message);
    } finally {
      state.scanInFlight = false;
      btn.disabled = false;
      if (retryBtn) retryBtn.disabled = false;
      btn.classList.remove("is-loading");
      lbl.textContent = "Refresh";
    }
  }

  async function runSearch(query) {
    const cleaned = String(query || "").trim();
    if (!cleaned) return;
    if (state.searchAbort && state.searchInFlightQuery === cleaned) return;
    if (state.searchAbort) {
      state.searchAbort.abort();
    }
    const seq = ++state.searchSeq;
    const controller = new AbortController();
    state.searchAbort = controller;
    state.searchInFlightQuery = cleaned;
    clearAlert();
    setTopicChipsDisabled(true);
    const input = $("search-input");
    if (input) input.setAttribute("aria-busy", "true");
    try {
      const feeBps = readFeeBps("fee-bps-input", 150);
      const res = await apiJson("./api/search", {
        method: "POST",
        body: JSON.stringify({ query: cleaned, fee_bps: feeBps }),
        signal: controller.signal,
      });
      if (seq !== state.searchSeq) return;
      state.searchOverride = { ...res, query: cleaned };
      $("btn-clear-search").hidden = false;
      if (state.tabsController) {
        state.tabsController.activateTab($("tab-spreads"), false);
      }
      renderSpreadsView(res, { searchQuery: cleaned });
    } catch (err) {
      if (err?.name === "AbortError" || seq !== state.searchSeq) return;
      showAlert("Venue search failed", err.message);
    } finally {
      if (seq === state.searchSeq) {
        state.searchAbort = null;
        state.searchInFlightQuery = null;
        setTopicChipsDisabled(false);
        if (input) input.removeAttribute("aria-busy");
      }
    }
  }

  async function triggerRoutine() {
    clearAlert();
    const btn = $("btn-routine");
    btn.disabled = true;
    try {
      const res = await apiJson("./api/routine/pulse", {
        method: "POST",
        body: JSON.stringify({ fx_base: "USD", market_limit: 20 }),
      });
      const status = res.status || "submitted";
      $("inspector-dialog").close();
      showAlert("Routine market-pulse", `Status: ${status}`, "info");
    } catch (err) {
      showAlert("Routine failed", err.message);
    } finally {
      btn.disabled = false;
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
    const seq = ++state.briefLoadSeq;
    closeActiveStream();
    setBriefRunButtonBusy(false);
    try {
      const brief = await apiJson(`./api/briefs/${encodeURIComponent(id)}`, { method: "GET" });
      if (seq !== state.briefLoadSeq) return;
      renderBriefDetail(brief);
      if (brief.status === "running" || brief.status === "queued") {
        setBriefRunButtonBusy(true);
        $("brief-timeline").replaceChildren();
        connectBriefStream(brief.id, { seq });
      }
    } catch (err) {
      if (seq !== state.briefLoadSeq) return;
      showAlert("Brief load failed", err.message);
    }
  }

  async function submitBrief(question) {
    const seq = ++state.briefLoadSeq;
    closeActiveStream();
    clearAlert();
    const includeSandbox = $("chk-sandbox").checked;
    const feeBps = readFeeBps("brief-fee-bps", 150);
    const kellyScale = Number($("brief-kelly-scale").value || 0.5);

    setBriefRunButtonBusy(true);
    setPillContent($("brief-status-pill"), { text: "Running", tone: "brand" });
    $("brief-meta-tag").textContent = "";
    $("brief-timeline").replaceChildren();
    $("brief-chart-wrap").hidden = true;
    $("brief-chart-slot").replaceChildren();
    $("sandbox-stdout").textContent = "Awaiting Python verification…";
    $("sandbox-code").textContent = "Generating verification script…";
    $("sandbox-meta-label").textContent = includeSandbox ? "Running…" : "Skipped";
    $("btn-export-brief-md").disabled = true;
    $("btn-export-brief-json").disabled = true;
    renderSafeMarkdown($("brief-markdown"), "Fetching live feeds and preparing quantitative verification…");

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
      if (seq !== state.briefLoadSeq) {
        void refreshBriefList();
        return;
      }
      state.activeBrief = created.brief;
      await refreshBriefList();
      if (seq !== state.briefLoadSeq) return;
      connectBriefStream(created.id, { seq });
    } catch (err) {
      if (seq !== state.briefLoadSeq) return;
      setBriefRunButtonBusy(false);
      setPillContent($("brief-status-pill"), { text: "Failed", tone: "error", icon: "alert" });
      showAlert("Quant brief error", err.message);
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
    state.tabsController = setupTabs();
    setupDialogFallback();
    for (const table of document.querySelectorAll("table.data-table")) {
      setupSortableTable(table);
    }

    $("btn-theme").addEventListener("click", toggleTheme);
    $("btn-scan").addEventListener("click", runLiveScan);
    $("btn-retry-funding").addEventListener("click", runLiveScan);
    $("btn-routine").addEventListener("click", triggerRoutine);
    $("btn-alert-close").addEventListener("click", clearAlert);

    $("btn-inspector").addEventListener("click", () => {
      const dialog = $("inspector-dialog");
      if (!dialog) return;
      renderInspectorDialog();
      if (!dialog.open) {
        if (typeof dialog.showModal === "function") {
          dialog.showModal();
        } else {
          dialog.setAttribute("open", "");
        }
      }
      void refreshSnapshotHistory().then(() => {
        if (dialog.open) renderInspectorDialog();
      });
    });

    $("btn-export-snapshot").addEventListener("click", () => {
      if (!state.snapshot) {
        showAlert("Export unavailable", "Run a scan before exporting snapshot JSON.");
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
      if (!q) {
        cancelInFlightSearch();
        state.searchOverride = null;
        state.filterText = "";
        $("btn-clear-search").hidden = true;
        if (state.snapshot) renderSnapshot(state.snapshot);
        return;
      }
      runSearch(q);
    });

    $("search-input").addEventListener("input", (e) => {
      const val = e.target.value;
      if (!val.trim() && (state.searchOverride || state.searchAbort)) {
        cancelInFlightSearch();
        state.searchOverride = null;
        $("btn-clear-search").hidden = true;
      }
      applyLiveFilter(val);
    });

    const handleFeeChange = () => {
      if (state.searchOverride) {
        renderSpreadsView(state.searchOverride, { searchQuery: state.searchOverride.query || "" });
      } else if (state.snapshot) {
        renderSpreadsView(state.snapshot, { filterText: state.filterText });
      }
    };
    $("fee-bps-input").addEventListener("input", handleFeeChange);
    $("fee-bps-input").addEventListener("change", handleFeeChange);

    for (const chip of document.querySelectorAll(".topic-chip[data-topic]")) {
      chip.addEventListener("click", () => {
        const topic = chip.dataset.topic || "";
        if (!topic) return;
        $("search-input").value = topic;
        state.filterText = topic;
        runSearch(topic);
      });
    }

    $("btn-clear-search").addEventListener("click", () => {
      cancelInFlightSearch();
      $("search-input").value = "";
      state.filterText = "";
      state.searchOverride = null;
      $("btn-clear-search").hidden = true;
      if (state.snapshot) {
        renderSpreadsView(state.snapshot);
        renderDefiView(state.snapshot);
        renderFundingView(state.snapshot);
      }
    });

    $("brief-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const q = $("brief-question").value.trim();
      if (q.length < 3) {
        showAlert("Question required", "Enter a quantitative question (at least 3 characters).");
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
      state.briefLoadSeq += 1;
      closeActiveStream();
      setBriefRunButtonBusy(false);
      state.activeBrief = null;
      state.streamBuffer = "";
      $("brief-question").value = "";
      $("brief-question").focus();
      setPillContent($("brief-status-pill"), { text: "Idle", tone: "quiet" });
      $("brief-meta-tag").textContent = "";
      $("brief-timeline").replaceChildren();
      const li = document.createElement("li");
      li.className = "timeline-empty";
      li.textContent = "Ready for a new quantitative brief.";
      $("brief-timeline").appendChild(li);
      $("brief-chart-wrap").hidden = true;
      $("brief-chart-slot").replaceChildren();
      renderSafeMarkdown($("brief-markdown"), "");
      $("sandbox-stdout").textContent = "No stdout captured yet.";
      $("sandbox-code").textContent = "No script executed yet.";
      $("sandbox-meta-label").textContent = "No run yet";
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

    document.addEventListener("keydown", (e) => {
      const tag = document.activeElement?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "r" || e.key === "R") {
        e.preventDefault();
        if (!state.scanInFlight) {
          runLiveScan();
        }
      } else if (e.key === "t" || e.key === "T") {
        e.preventDefault();
        const dialog = $("inspector-dialog");
        if (dialog?.open) {
          dialog.close();
        } else {
          $("btn-inspector").click();
        }
      }
    });

    loadHealth();
    loadLatestSnapshot();
    refreshBriefList({ autoLoadLatest: true });
  }

  document.addEventListener("DOMContentLoaded", init);
})();

/* Dumroo Clinical Research Atlas — Application Logic
 * Pure vanilla JS, hash-routed views, accessible searchable comboboxes,
 * race-free query execution, strict exact preset matching, and zero hardcoded dataset numbers.
 */
(function () {
  "use strict";

  const ROUTES = ["overview", "pipeline", "quality", "cohort", "query", "privacy"];

  const OP_LABELS = {
    gt: "> greater than",
    gte: "≥ greater or equal",
    lt: "< less than",
    lte: "≤ less or equal",
    eq: "= equal to",
  };

  const STUDY_COMPARISON_PRESET = {
    condition: "44054006",
    drug: "metformin",
    lab: "4548-4",
    op: "gt",
    value: "5.7",
  };

  const state = {
    route: "overview",
    dashboard: null,
    dashboardError: null,
    options: null,
    ruleActionFilter: "all",
    ruleTableFilter: "all",
    showZeroRules: false,
    dateShiftFocus: "unshifted",

    // Query builder state
    customMode: { condition: false, drug: false, lab: false },
    selected: { condition: "", drug: "", lab: "" },
    highlighted: { condition: -1, drug: -1, lab: -1 },
    filteredLists: { condition: [], drug: [], lab: [] },
    activePreset: null, // "supported" | "difference" | "suppressed" | null
    lastResultExists: false,
    queryTimer: null,
    queryAbort: null,
    lastRequestId: 0,
  };

  const $ = (id) => document.getElementById(id);
  const fmtRule = (k) => window.AtlasFormat?.formatRuleName(k) || String(k || "");
  const lookupAction = (reason, rules) => window.AtlasFormat?.lookupRuleAction(reason, rules) || null;

  function setText(id, text) {
    const node = $(id);
    if (node) node.textContent = text;
  }

  function fmtInt(n) {
    if (n === null || n === undefined || !Number.isFinite(Number(n))) return "—";
    return Math.round(Number(n)).toLocaleString("en-US");
  }

  function fmtPct(n, digits = 1) {
    if (n === null || n === undefined || !Number.isFinite(Number(n))) return "—";
    return `${Number(n).toFixed(digits)}%`;
  }

  function titleCase(s) {
    const str = String(s ?? "");
    return str ? str.charAt(0).toUpperCase() + str.slice(1) : "—";
  }

  function shortBuildId(id) {
    if (!id) return "";
    return `build ${String(id).slice(0, 8)}`;
  }

  function iconSvg(name) {
    const paths = {
      shield:
        '<path d="M12 3l8 3.6v5.2c0 4.6-3.2 8.2-8 9.7-4.8-1.5-8-5.1-8-9.7V6.6L12 3z" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round"/><path d="M9.2 12.2l1.9 1.9 3.8-4" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>',
      lock:
        '<rect x="5" y="11" width="14" height="9" rx="2" stroke="currentColor" stroke-width="1.9"/><path d="M8 11V8a4 4 0 018 0v3" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/>',
      alert:
        '<path d="M12 9v4m0 4h.01M10.3 3.9L2.4 18a2 2 0 001.7 3h15.8a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>',
      info:
        '<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="1.9"/><path d="M12 10.5v5.2M12 7.5h.01" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
      xcircle:
        '<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="1.9"/><path d="M15 9l-6 6m0-6l6 6" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/>',
      check:
        '<path d="M20 6L9 17l-5-5" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>',
    };
    return `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">${paths[name] || paths.info}</svg>`;
  }

  function showBanner(kind, title, text) {
    const el = $("globalBanner");
    if (!el) return;
    el.className = `banner ${kind === "danger" ? "banner-danger" : "banner-warn"}`;
    el.innerHTML = iconSvg(kind === "danger" ? "xcircle" : "alert");
    const body = document.createElement("div");
    const strong = document.createElement("strong");
    strong.textContent = title;
    const span = document.createElement("span");
    span.textContent = text;
    body.append(strong, span);
    el.appendChild(body);
    el.classList.remove("hidden");
  }

  function hideBanner() {
    const el = $("globalBanner");
    if (el) el.classList.add("hidden");
  }

  function numberWord(n) {
    const words = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"];
    return n >= 0 && n < words.length ? words[n] : fmtInt(n);
  }

  /* ── Hash Routing ─────────────────────────────────────────── */
  function parseRouteFromHash() {
    const raw = (window.location.hash || "").replace(/^#\/?/, "").toLowerCase().trim();
    if (ROUTES.includes(raw)) return raw;
    return "overview";
  }

  function activateRoute(route, { updateHash = false } = {}) {
    const target = ROUTES.includes(route) ? route : "overview";
    state.route = target;

    document.querySelectorAll(".view").forEach((v) => {
      v.classList.toggle("is-active", v.dataset.view === target);
    });
    document.querySelectorAll(".nav-tab").forEach((tab) => {
      const isCurrent = tab.dataset.route === target;
      tab.classList.toggle("is-active", isCurrent);
      if (isCurrent) tab.setAttribute("aria-current", "page");
      else tab.removeAttribute("aria-current");
    });

    if (updateHash && window.location.hash !== `#/${target}`) {
      window.location.hash = `#/${target}`;
    }

    window.scrollTo({ top: 0, behavior: "instant" });
  }

  /* ── API Loading ──────────────────────────────────────────── */
  async function loadAll() {
    const refreshBtn = $("refreshBtn");
    if (refreshBtn) {
      refreshBtn.disabled = true;
      refreshBtn.classList.add("is-spinning");
    }
    hideBanner();

    const [dashRes, optRes] = await Promise.allSettled([
      fetch("/api/dashboard", { headers: { Accept: "application/json" } }),
      fetch("/api/options", { headers: { Accept: "application/json" } }),
    ]);

    state.dashboard = null;
    state.dashboardError = null;

    if (dashRes.status === "fulfilled") {
      if (dashRes.value.ok) {
        try {
          state.dashboard = await dashRes.value.json();
        } catch (_err) {
          state.dashboardError = { status: dashRes.value.status, detail: "Invalid JSON response." };
        }
      } else {
        let detail = "";
        try {
          const errJson = await dashRes.value.json();
          detail = errJson?.detail || "";
        } catch (_e) {
          detail = "";
        }
        state.dashboardError = {
          status: dashRes.value.status,
          detail: detail || `HTTP ${dashRes.value.status}`,
        };
      }
    } else {
      state.dashboardError = { status: 0, detail: "Network error reaching /api/dashboard." };
    }

    if (optRes.status === "fulfilled" && optRes.value.ok) {
      try {
        state.options = await optRes.value.json();
      } catch (_err) {
        state.options = null;
      }
    } else {
      state.options = null;
    }

    if (state.dashboard) {
      renderAll(state.dashboard);
    } else {
      renderErrorState(state.dashboardError);
    }

    populateOptions(state.options);

    const optNotice = $("optionsNotice");
    if (optNotice) {
      if (!state.options) {
        optNotice.className = "banner banner-warn";
        optNotice.innerHTML = `${iconSvg("alert")}<div><strong>Filter options unavailable</strong><span>Could not load /api/options. Custom code entry remains available.</span></div>`;
        optNotice.classList.remove("hidden");
      } else {
        optNotice.classList.add("hidden");
      }
    }

    if (refreshBtn) {
      refreshBtn.disabled = false;
      refreshBtn.classList.remove("is-spinning");
    }
  }

  function renderErrorState(err) {
    const status = err?.status || 0;
    const isMismatch = status === 409;
    const isUnavailable = status === 503;

    const title = isMismatch
      ? "Dashboard build mismatch — verification withheld"
      : isUnavailable
        ? "Dashboard metadata unavailable"
        : "Could not load dashboard metadata";

    const msg = isMismatch
      ? "The metadata sidecar does not match the database build ID. Re-run or re-point the server to matching artifacts. Verification and aggregate summaries are withheld."
      : isUnavailable
        ? "This output directory is missing readable dashboard metadata (HTTP 503). Verification is withheld."
        : `Request to /api/dashboard failed (${err?.detail || "unknown error"}). Verification is withheld.`;

    showBanner(isMismatch ? "danger" : "warn", title, msg);

    const numEl = $("overviewHeroNum");
    if (numEl) {
      numEl.className = "hero-number is-suppressed";
      numEl.textContent = "Withheld";
    }
    setText("overviewHeroUnit", "");
    setText("overviewHeadlineTail", title);
    setText("overviewSubline", "Verified dashboard counts are unavailable.");
    setText("evVerifyVal", "Withheld");
    setText("evVerifyNote", isMismatch ? "Build ID mismatch (HTTP 409)" : "Metadata unavailable");
    setText("evIntakeVal", "—");
    setText("evIntakeNote", "Unavailable");
    setText("evShiftVal", "—");
    setText("evShiftNote", "Unavailable");
    setText("evScanVal", "Unavailable");
    setText("evScanNote", "No scan receipt");
    setText("cohortBuildTag", "");
    setText("footerBuildId", "");

    const flow = $("heroFlowChart");
    if (flow) {
      flow.innerHTML = `<p class="not-measured-box" style="margin:0"><strong>Flow unavailable.</strong> ${msg}</p>`;
    }

    renderStageRail([], 10);
    renderIntakeTable([]);
    window.AtlasCharts.renderSourceCompositionBar($("sourceCompositionBar"), []);
    window.AtlasCharts.renderExclusionSplitBar($("exclusionSplitChart"), [], 0, []);
    renderRules([]);
    renderQuality({ tables: [], quality: {}, rejections: [], rules: [] });
    renderCohort({ research: {}, date_shift: null, min_count: 10 }, 10);
    renderPrivacy(null, 10);
  }

  function renderAll(data) {
    const minCount = Number.isFinite(Number(data.min_count)) ? Number(data.min_count) : 10;
    const buildLabel = shortBuildId(data.build_id);

    setText("overviewThresholdLabel", `Suppression < ${minCount} patients`);
    setText("cohortBuildTag", buildLabel);
    setText("footerBuildId", buildLabel);
    setText("privacyThresholdInline", String(minCount));
    setText(
      "differencingWarning",
      `This server blocks small pairwise differences across counts and the dashboard funnel. Restarts, separate workers and combinations of three or more queries can still expose small groups. Example of a subtraction checked here:`
    );

    renderOverview(data, minCount);
    renderPipeline(data, minCount);
    renderQuality(data);
    renderCohort(data, minCount);
    renderPrivacy(data.privacy || null, minCount);
  }

  /* ── View 1: Overview ─────────────────────────────────────── */
  function renderOverview(data, minCount) {
    const tables = Array.isArray(data.tables) ? data.tables : [];
    const funnel = Array.isArray(data.research?.funnel) ? data.research.funnel : [];
    const ver = data.research?.verification || null;
    const ds = data.date_shift || null;
    const scan = data.privacy?.scan || { status: "unavailable" };

    const denomStep =
      funnel.find((f) => f.key === "diabetes") ||
      (funnel.length >= 2 ? funnel[funnel.length - 2] : null);
    const finalStep =
      funnel.find((f) => f.key === "hba1c") ||
      (funnel.length >= 1 ? funnel[funnel.length - 1] : null);

    const numEl = $("overviewHeroNum");
    const unitEl = $("overviewHeroUnit");
    const tailEl = $("overviewHeadlineTail");

    const finalSuppressed =
      !finalStep ||
      finalStep.suppressed ||
      finalStep.count === null ||
      finalStep.count === undefined;
    const denomSuppressed =
      !denomStep ||
      denomStep.suppressed ||
      denomStep.count === null ||
      denomStep.count === undefined;

    if (finalSuppressed) {
      if (numEl) {
        numEl.className = "hero-number is-suppressed";
        numEl.textContent = "Withheld";
      }
      if (unitEl) unitEl.textContent = "";
      if (tailEl) tailEl.textContent = `Primary cohort count withheld for privacy.`;
      setText(
        "overviewSubline",
        "Derived percentages, complements, and cohort marks are hidden to protect small-cell privacy."
      );
    } else {
      const nFinal = Number(finalStep.count);
      if (numEl) {
        numEl.className = "hero-number";
        numEl.textContent = fmtInt(nFinal);
      }
      if (unitEl) unitEl.textContent = "patients";
      if (tailEl) {
        tailEl.innerHTML = 'had HbA1c <span class="nowrap">above 5.7%</span> after starting metformin.';
      }
      if (!denomSuppressed && Number(denomStep.count) > 0) {
        const nDenom = Number(denomStep.count);
        const pct = (nFinal / nDenom) * 100;
        setText(
          "overviewSubline",
          `Of ${fmtInt(nDenom)} patients with diabetes aged 18+ at first metformin, ${fmtPct(pct)} had a qualifying result on a later calendar day.`
        );
      } else {
        setText(
          "overviewSubline",
          "Denominator step is unavailable or suppressed below the privacy threshold."
        );
      }
    }

    window.AtlasCharts.renderHeroFlowIllustration($("heroFlowChart"), data);

    // Evidence strip (concise medium-weight sans values)
    const isVerified = Boolean(ver && ver.verified === true && ver.match === true);
    const evVerifyVal = $("evVerifyVal");
    if (isVerified) {
      if (evVerifyVal) {
        evVerifyVal.className = "evidence-value is-ok";
        evVerifyVal.textContent = "DuckDB = pandas = raw SQL";
      }
      setText("evVerifyNote", "DuckDB and pandas matched patient sets; raw SQL confirmed the total.");
    } else if (ver && ver.match === false) {
      if (evVerifyVal) {
        evVerifyVal.className = "evidence-value is-rust";
        evVerifyVal.textContent = "Count mismatch";
      }
      setText("evVerifyNote", "Verification badge withheld — review cohort cross-check.");
    } else if (ver && ver.suppressed) {
      if (evVerifyVal) {
        evVerifyVal.className = "evidence-value is-warn";
        evVerifyVal.textContent = `Withheld for privacy`;
      }
      setText("evVerifyNote", "Counts below threshold are not displayed.");
    } else {
      if (evVerifyVal) {
        evVerifyVal.className = "evidence-value is-warn";
        evVerifyVal.textContent = "Unavailable";
      }
      setText("evVerifyNote", "Verification metadata missing for this run.");
    }

    const totalInput = tables.reduce((s, t) => s + Number(t.input || 0), 0);
    const totalAccepted = tables.reduce((s, t) => s + Number(t.accepted || 0), 0);
    const totalRejected = tables.reduce((s, t) => s + Number(t.rejected || 0), 0);
    setText("evIntakeVal", tables.length ? `${fmtInt(totalAccepted)} accepted` : "—");
    setText(
      "evIntakeNote",
      tables.length
        ? `${fmtInt(totalInput)} source rows · ${fmtInt(totalRejected)} excluded`
        : "No intake counts available"
    );

    const evShiftVal = $("evShiftVal");
    if (ds && ds.available) {
      if (ds.suppressed || ds.unshifted_count === null || ds.shifted_count === null) {
        if (evShiftVal) evShiftVal.className = "evidence-value is-warn";
        setText("evShiftVal", "Withheld");
        setText("evShiftNote", "At least one count is below threshold.");
      } else {
        if (evShiftVal) {
          evShiftVal.className =
            ds.match === true ? "evidence-value is-ok" : "evidence-value is-rust";
        }
        setText("evShiftVal", ds.match === true ? "Count unchanged" : "Counts differ");
        setText(
          "evShiftNote",
          `${fmtInt(ds.unshifted_count)} unshifted / ${fmtInt(ds.shifted_count)} shifted · published: ${ds.output_shifted ? "shifted" : "unshifted"}`
        );
      }
    } else {
      if (evShiftVal) evShiftVal.className = "evidence-value is-warn";
      setText("evShiftVal", "Unavailable");
      setText("evShiftNote", "No date-shift comparison recorded.");
    }

    const evScanVal = $("evScanVal");
    if (scan.status === "passed") {
      if (evScanVal) evScanVal.className = "evidence-value is-ok";
      setText("evScanVal", "No checked tokens matched");
      setText(
        "evScanNote",
        `${fmtInt(scan.files_checked)} files · ${fmtInt(scan.identifiers_checked)} tokens scanned`
      );
    } else if (scan.status === "failed") {
      if (evScanVal) evScanVal.className = "evidence-value is-rust";
      setText("evScanVal", `${fmtInt(scan.identifiers_found)} matches found`);
      setText("evScanNote", "Review privacy receipt before sharing.");
    } else {
      if (evScanVal) evScanVal.className = "evidence-value is-warn";
      setText("evScanVal", "Unavailable");
      setText("evScanNote", "No scan summary recorded.");
    }
  }

  /* ── View 2: Pipeline ─────────────────────────────────────── */
  function renderPipeline(data, minCount) {
    const tables = Array.isArray(data.tables) ? data.tables : [];
    const rejections = Array.isArray(data.rejections) ? data.rejections : [];
    const rules = Array.isArray(data.rules) ? data.rules : [];

    const totalInput = tables.reduce((s, t) => s + Number(t.input || 0), 0);
    const totalExcluded = tables.reduce((s, t) => s + Number(t.rejected || 0), 0);

    // Dynamic editorial lead summarizing dominant table & exclusions
    const leadEl = $("pipelineLead");
    if (leadEl && tables.length > 0 && totalInput > 0) {
      const topTable = [...tables].sort((a, b) => Number(b.input || 0) - Number(a.input || 0))[0];
      const topShare = (Number(topTable.input || 0) / totalInput) * 100;
      const exclTables = tables.filter((t) => Number(t.rejected || 0) > 0);
      if (totalExcluded === 0) {
        leadEl.textContent = `${titleCase(topTable.table)} supplied ${fmtPct(topShare)} of rows with zero exclusions across all tables.`;
      } else if (exclTables.length === 1 && exclTables[0].table === topTable.table) {
        leadEl.textContent = `${titleCase(topTable.table)} supplied ${fmtPct(topShare)} of rows and accounted for all ${fmtInt(totalExcluded)} exclusions.`;
      } else {
        leadEl.textContent = `${titleCase(topTable.table)} supplied ${fmtPct(topShare)} of rows; ${fmtInt(totalExcluded)} rows were excluded across ${exclTables.length} tables.`;
      }
    }

    setText(
      "intakeTotalMeta",
      tables.length ? `${fmtInt(totalInput)} total source rows` : "Unavailable"
    );

    renderStageRail(data.stages || [], minCount);
    window.AtlasCharts.renderSourceCompositionBar($("sourceCompositionBar"), tables);
    renderIntakeTable(tables);
    window.AtlasCharts.renderExclusionSplitBar(
      $("exclusionSplitChart"),
      rejections,
      totalExcluded,
      rules
    );

    const exclTablesFromRules = [
      ...new Set(
        rules
          .filter(
            (r) =>
              (r.action === "rejected" || r.action === "removed") &&
              Number(r.rows || 0) > 0
          )
          .map((r) => String(r.table || "").toLowerCase())
          .filter(Boolean)
      ),
    ];
    const callout = $("exclusionCallout");
    if (callout) {
      if (totalExcluded === 0) {
        callout.textContent = "No rows were rejected or removed during ingestion.";
      } else if (exclTablesFromRules.length === 1) {
        callout.textContent = `All ${fmtInt(totalExcluded)} exclusions occurred in ${exclTablesFromRules[0]}. Rust marks rejected validation failures; slate marks removed exact duplicates.`;
      } else {
        callout.textContent = "Rust marks rejected validation failures; slate marks removed exact duplicates.";
      }
    }

    populateRuleTableFilter(rules);
    renderRules(rules);
  }

  function renderStageRail(stages, minCount) {
    const rail = $("stageRail");
    if (!rail) return;
    rail.innerHTML = "";
    if (!Array.isArray(stages) || stages.length === 0) {
      rail.innerHTML = `<div class="stage-node" style="grid-column:1/-1;color:var(--ink-muted)">Pipeline stage metadata is unavailable.</div>`;
      return;
    }

    stages.forEach((s, i) => {
      const node = document.createElement("div");
      node.className = `stage-node ${s.key === "query" ? "stage-query" : ""}`;
      node.setAttribute("role", "listitem");

      const head = document.createElement("div");
      head.className = "stage-node-head";
      const lbl = document.createElement("span");
      lbl.className = "stage-node-label";
      lbl.textContent = s.label || titleCase(s.key);
      if (s.key === "query") {
        const shift = document.createElement("span");
        shift.className = "unit-shift-pill";
        shift.textContent = "rows → patients";
        lbl.appendChild(shift);
      }

      const arrow = document.createElement("span");
      arrow.className = "stage-node-arrow";
      arrow.textContent = i < stages.length - 1 ? `0${i + 1} →` : `0${i + 1}`;
      head.append(lbl, arrow);

      const num = document.createElement("div");
      const suppressed =
        Boolean(s.suppressed) || (s.key === "query" && (s.rows === null || s.rows === undefined));
      if (suppressed) {
        num.className = "stage-node-num is-suppressed";
        num.textContent = `Withheld for privacy`;
      } else {
        num.className = "stage-node-num";
        num.textContent = fmtInt(s.rows);
        const unit = document.createElement("span");
        unit.className = "stage-node-unit";
        unit.textContent = s.key === "query" ? "patients" : "rows";
        num.appendChild(unit);
      }

      const desc = document.createElement("div");
      desc.className = "stage-node-desc";
      desc.textContent =
        s.key === "query"
          ? "Patients meeting the HbA1c criterion"
          : s.description || "";

      node.append(head, num, desc);
      rail.appendChild(node);
    });
  }

  function renderIntakeTable(tables) {
    const tbody = $("intakeTableBody");
    if (!tbody) return;
    tbody.innerHTML = "";
    if (!Array.isArray(tables) || tables.length === 0) {
      tbody.innerHTML = `<tr><td colspan="6" style="color:var(--ink-muted)">No intake rows available.</td></tr>`;
      return;
    }

    const totalInput = tables.reduce((s, t) => s + Number(t.input || 0), 0);
    const maxInput = Math.max(1, ...tables.map((t) => Number(t.input || 0)));

    tables.forEach((t) => {
      const inp = Number(t.input || 0);
      const acc = Number(t.accepted || 0);
      const rej = Number(t.rejected || 0);
      const share = totalInput > 0 ? (inp / totalInput) * 100 : 0;

      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      tdName.style.fontWeight = "700";
      tdName.textContent = titleCase(t.table);

      const tdBar = document.createElement("td");
      tdBar.className = "vol-bar-cell";
      const track = document.createElement("div");
      track.className = "vol-track-shared";
      const fill = document.createElement("div");
      fill.className = "vol-fill-shared";
      fill.style.width = `${inp > 0 ? Math.max(1.5, (inp / maxInput) * 100) : 0}%`;
      track.appendChild(fill);
      tdBar.appendChild(track);

      const tdIn = document.createElement("td");
      tdIn.className = "num";
      tdIn.textContent = fmtInt(inp);

      const tdAcc = document.createElement("td");
      tdAcc.className = "num";
      tdAcc.textContent = fmtInt(acc);

      const tdRej = document.createElement("td");
      tdRej.className = "num";
      if (rej > 0) {
        tdRej.style.color = "var(--rust)";
        tdRej.style.fontWeight = "700";
      }
      tdRej.textContent = fmtInt(rej);

      const tdShare = document.createElement("td");
      tdShare.className = "num";
      tdShare.style.color = "var(--ink-muted)";
      tdShare.textContent = fmtPct(share);

      tr.append(tdName, tdBar, tdIn, tdAcc, tdRej, tdShare);
      tbody.appendChild(tr);
    });
  }

  function populateRuleTableFilter(rules) {
    const sel = $("ruleTableFilter");
    if (!sel) return;
    const prev = state.ruleTableFilter;
    const tbls = [...new Set(rules.map((r) => r.table).filter(Boolean))].sort();
    sel.innerHTML = '<option value="all">All tables</option>';
    tbls.forEach((t) => {
      const opt = document.createElement("option");
      opt.value = t;
      opt.textContent = titleCase(t);
      sel.appendChild(opt);
    });
    sel.value = tbls.includes(prev) ? prev : "all";
    state.ruleTableFilter = sel.value;
  }

  function renderRules(rules) {
    const list = Array.isArray(rules) ? rules : [];
    const activeCount = list.filter((r) => Number(r.rows || 0) > 0).length;
    const zeroCount = list.length - activeCount;

    const grouped = new Map();
    list
      .filter((r) => Number(r.rows || 0) > 0)
      .forEach((r) => {
        const key = `${r.action}::${r.rule}`;
        const entry = grouped.get(key) || {
          rule: r.rule,
          action: r.action,
          totalRows: 0,
          tables: [],
        };
        entry.totalRows += Number(r.rows || 0);
        entry.tables.push({ table: r.table, rows: Number(r.rows || 0) });
        grouped.set(key, entry);
      });

    const priorityOrder = { rejected: 0, removed: 1, transformed: 2 };
    const allGrouped = [...grouped.values()].sort((a, b) => {
      const aExcl = a.action !== "transformed" ? 1 : 0;
      const bExcl = b.action !== "transformed" ? 1 : 0;
      if (aExcl !== bExcl) return bExcl - aExcl;
      if (b.totalRows !== a.totalRows) return b.totalRows - a.totalRows;
      return (priorityOrder[a.action] ?? 9) - (priorityOrder[b.action] ?? 9);
    });
    const top5 = allGrouped.slice(0, 5);

    setText(
      "rulesSummaryMeta",
      `${fmtInt(activeCount)} active table-rule entries of ${fmtInt(list.length)} evaluated`
    );
    setText(
      "rulesGroupedMeta",
      `Showing ${fmtInt(top5.length)} grouped rows of ${fmtInt(allGrouped.length)} distinct active rules`
    );
    setText("showZeroRulesLabel", `Show ${fmtInt(zeroCount)} with no changes`);
    setText(
      "fullAuditSummary",
      `Open full rule audit (${fmtInt(activeCount)} active entries, ${fmtInt(zeroCount)} unchanged)`
    );

    const topBody = $("topRulesBody");
    if (topBody) {
      topBody.innerHTML = "";
      if (top5.length === 0) {
        topBody.innerHTML = `<tr><td colspan="4" style="color:var(--ink-muted)">No active rule records available.</td></tr>`;
      } else {
        top5.forEach((g) => {
          const tr = document.createElement("tr");

          const tdRule = document.createElement("td");
          const humanSpan = document.createElement("span");
          humanSpan.className = "rule-human";
          humanSpan.textContent = fmtRule(g.rule);
          tdRule.appendChild(humanSpan);

          const tdAct = document.createElement("td");
          const badge = document.createElement("span");
          badge.className = `action-tag action-${g.action}`;
          badge.textContent = g.action;
          tdAct.appendChild(badge);

          const tdTbls = document.createElement("td");
          const chipWrap = document.createElement("div");
          chipWrap.className = "table-chips";
          g.tables
            .sort((a, b) => b.rows - a.rows)
            .forEach((t) => {
              const chip = document.createElement("span");
              chip.className = "tiny-table-tag";
              chip.textContent = `${titleCase(t.table)}: ${fmtInt(t.rows)}`;
              chipWrap.appendChild(chip);
            });
          tdTbls.appendChild(chipWrap);

          const tdRows = document.createElement("td");
          tdRows.className = "num";
          tdRows.style.fontWeight = "700";
          tdRows.textContent = fmtInt(g.totalRows);

          tr.append(tdRule, tdAct, tdTbls, tdRows);
          topBody.appendChild(tr);
        });
      }
    }

    const auditBody = $("auditRulesBody");
    if (!auditBody) return;
    auditBody.innerHTML = "";

    const filtered = list
      .filter((r) => {
        if (!state.showZeroRules && Number(r.rows || 0) === 0) return false;
        if (state.ruleActionFilter !== "all" && r.action !== state.ruleActionFilter) return false;
        if (state.ruleTableFilter !== "all" && r.table !== state.ruleTableFilter) return false;
        return true;
      })
      .sort((a, b) => Number(b.rows || 0) - Number(a.rows || 0));

    if (filtered.length === 0) {
      auditBody.innerHTML = `<tr><td colspan="5" style="color:var(--ink-muted)">No rules match the current filter.</td></tr>`;
      return;
    }

    filtered.forEach((r) => {
      const tr = document.createElement("tr");
      const tdT = document.createElement("td");
      tdT.textContent = titleCase(r.table);
      const tdLabel = document.createElement("td");
      tdLabel.textContent = fmtRule(r.rule);
      const tdRaw = document.createElement("td");
      tdRaw.className = "mono";
      tdRaw.style.color = "var(--ink-muted)";
      tdRaw.textContent = r.rule;
      const tdA = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = `action-tag action-${r.action}`;
      badge.textContent = r.action;
      tdA.appendChild(badge);
      const tdN = document.createElement("td");
      tdN.className = "num";
      tdN.style.fontWeight = Number(r.rows || 0) > 0 ? "700" : "400";
      tdN.style.color = Number(r.rows || 0) > 0 ? "var(--ink)" : "var(--ink-muted)";
      tdN.textContent = fmtInt(r.rows);
      tr.append(tdT, tdLabel, tdRaw, tdA, tdN);
      auditBody.appendChild(tr);
    });
  }

  /* ── View 3: Data Quality ─────────────────────────────────── */
  function renderQuality(data) {
    const quality = data?.quality || {};
    const rules = Array.isArray(data?.rules) ? data.rules : [];

    // 1. Required-field presence: calm single line when 100%, auto-expanded table on any exception
    const reqSlot = $("requiredCompletenessSlot");
    if (reqSlot) {
      reqSlot.innerHTML = "";
      const req = quality.required_completeness;
      if (Array.isArray(req) && req.length > 0) {
        const exceptions = req.filter((r) => Number(r.missing_rows || 0) > 0);
        const totalRows = req.reduce((s, r) => s + Number(r.rows || 0), 0);
        if (exceptions.length === 0) {
          const bar = document.createElement("div");
          bar.className = "req-pass-bar";
          bar.innerHTML = `
            <div class="req-pass-title">
              ${iconSvg("check")}
              <span>All ${numberWord(req.length)} input tables passed required-field presence checks</span>
            </div>
            <span class="req-pass-note">${fmtInt(totalRows)} input rows checked (incl. duplicates) · presence after trimming, medication code or description suffices</span>
          `;
          reqSlot.appendChild(bar);
        } else {
          const box = document.createElement("div");
          box.className = "req-exception-box";
          box.innerHTML = `<strong>${exceptions.length} table${exceptions.length === 1 ? "" : "s"} had missing required fields</strong>`;
          const table = document.createElement("table");
          table.className = "atlas-table";
          table.innerHTML =
            '<thead><tr><th>Table</th><th class="num">Present</th><th class="num">Missing req.</th><th class="num">Pct</th></tr></thead>';
          const tbody = document.createElement("tbody");
          req.forEach((r) => {
            const tr = document.createElement("tr");
            tr.innerHTML = `
              <td style="font-weight:700">${titleCase(r.table)}</td>
              <td class="num">${fmtInt(r.complete_rows)} / ${fmtInt(r.rows)}</td>
              <td class="num" style="${Number(r.missing_rows) > 0 ? "color:var(--rust);font-weight:700" : ""}">${fmtInt(r.missing_rows)}</td>
              <td class="num">${r.completeness_pct === null || r.completeness_pct === undefined ? "N/A" : fmtPct(r.completeness_pct)}</td>
            `;
            tbody.appendChild(tr);
          });
          table.appendChild(tbody);
          box.appendChild(table);
          reqSlot.appendChild(box);
        }
      } else {
        reqSlot.innerHTML = `<div class="not-measured-box"><strong>Required-field presence not measured by this backend build.</strong></div>`;
      }
    }

    // 2. HbA1c before/after (promoted prominently above laptop fold!)
    const hba1c = quality.hba1c_units || {};
    const before = Array.isArray(hba1c.before) ? hba1c.before : [];
    const after = Array.isArray(hba1c.after) ? hba1c.after : [];
    const map = new Map();
    before.forEach((d) => {
      const u = d.unit && String(d.unit).trim() ? String(d.unit).trim() : "Missing";
      const e = map.get(u) || { unit: u, before: 0, after: 0 };
      e.before += Number(d.rows || 0);
      map.set(u, e);
    });
    after.forEach((d) => {
      const u = d.unit && String(d.unit).trim() ? String(d.unit).trim() : "Missing";
      const e = map.get(u) || { unit: u, before: 0, after: 0 };
      e.after += Number(d.rows || 0);
      map.set(u, e);
    });
    const unitRows = [...map.values()].sort(
      (a, b) => Math.max(b.before, b.after) - Math.max(a.before, a.after)
    );
    const totalBefore = unitRows.reduce((s, u) => s + u.before, 0);
    const totalAfter = unitRows.reduce((s, u) => s + u.after, 0);
    const excls = Array.isArray(hba1c.exclusions) ? hba1c.exclusions : null;

    if (unitRows.length === 0) {
      setText("hba1cHeadline", "HbA1c unit counts are unavailable.");
    } else if (excls && excls.length === 1) {
      const ex = excls[0];
      const act = lookupAction(ex.reason, rules);
      const verb = act === "rejected" ? "rejected" : act === "removed" ? "removed" : "excluded";
      setText(
        "hba1cHeadline",
        `${fmtInt(totalBefore)} HbA1c rows → ${fmtInt(totalAfter)} accepted · ${numberWord(Number(ex.rows))} ${fmtRule(ex.reason).toLowerCase()} ${verb}`
      );
    } else if (totalBefore === totalAfter) {
      setText(
        "hba1cHeadline",
        `${fmtInt(totalBefore)} HbA1c rows → ${fmtInt(totalAfter)} accepted · no rows excluded`
      );
    } else {
      setText(
        "hba1cHeadline",
        `${fmtInt(totalBefore)} HbA1c rows → ${fmtInt(totalAfter)} accepted · ${fmtInt(totalBefore - totalAfter)} excluded`
      );
    }

    window.AtlasCharts.renderHbA1cChart($("hba1cChartSlot"), unitRows);

    const exclSlot = $("hba1cExclusionsSlot");
    if (exclSlot) {
      exclSlot.innerHTML = "";
      if (excls && excls.length > 0) {
        const line = document.createElement("div");
        line.className = "hba1c-excl-line";
        excls.forEach((e) => {
          const act = lookupAction(e.reason, rules) || "excluded";
          const chip = document.createElement("span");
          chip.className = `action-tag action-${act === "rejected" || act === "removed" ? act : "transformed"}`;
          chip.textContent = `${fmtInt(e.rows)} ${fmtRule(e.reason).toLowerCase()} (${act})`;
          line.appendChild(chip);
        });
        exclSlot.appendChild(line);
      }
    }

    // 3. Unit normalization split ("mapped to Missing" vs "other unit changes")
    const unitConvs = Array.isArray(quality.unit_conversions) ? quality.unit_conversions : [];
    const breakdown = Array.isArray(quality.conversion_breakdown)
      ? quality.conversion_breakdown
      : [];
    const normTotal = unitConvs.reduce((s, u) => s + Number(u.rows || 0), 0);
    if (breakdown.length > 0) {
      const toMiss = breakdown
        .filter((r) => String(r.target_unit || "Missing") === "Missing")
        .reduce((s, r) => s + Number(r.rows || 0), 0);
      const other = breakdown
        .filter((r) => String(r.target_unit || "Missing") !== "Missing")
        .reduce((s, r) => s + Number(r.rows || 0), 0);
      setText(
        "unitNormHeadline",
        `${fmtInt(toMiss + other)} unit changes: ${fmtInt(toMiss)} mapped to Missing · ${fmtInt(other)} other`
      );
    } else {
      setText(
        "unitNormHeadline",
        unitConvs.length
          ? `${fmtInt(normTotal)} observation unit changes recorded.`
          : "No unit changes reported."
      );
    }
    window.AtlasCharts.renderConversionSplitAndTable(
      $("conversionSplitSlot"),
      $("conversionBreakdownSlot"),
      breakdown
    );

    // 4. Rows with no blank fields chart
    window.AtlasCharts.renderNoBlanksChart($("noBlanksChart"), quality.completeness);

    // 5. Exact duplicates removed chart (visible!)
    window.AtlasCharts.renderDuplicatesChart($("duplicatesChartSlot"), quality.duplicates);

    // 6. Optional missingness by field (collapsed detail)
    const optSlot = $("optionalMissingSlot");
    const optSummary = $("optionalMissingSummary");
    if (optSlot) {
      optSlot.innerHTML = "";
      const opt = quality.optional_missingness;
      if (Array.isArray(opt) && opt.length > 0) {
        const topOpt = [...opt].sort((a, b) => Number(b.missing_pct || 0) - Number(a.missing_pct || 0))[0];
        if (optSummary) {
          optSummary.textContent = `Field-level optional blanks (${opt.length} fields · highest: ${topOpt.table}.${topOpt.field} ${fmtPct(topOpt.missing_pct)})`;
        }
        const table = document.createElement("table");
        table.className = "atlas-table";
        table.innerHTML =
          '<thead><tr><th>Table</th><th>Field</th><th class="num">Missing</th><th class="num">Input rows</th><th class="num">Missing %</th></tr></thead>';
        const tbody = document.createElement("tbody");
        opt
          .slice()
          .sort((a, b) => Number(b.missing_pct || 0) - Number(a.missing_pct || 0))
          .forEach((o) => {
            const tr = document.createElement("tr");
            tr.innerHTML = `
              <td>${titleCase(o.table)}</td>
              <td class="mono">${o.field}</td>
              <td class="num">${fmtInt(o.missing_rows)}</td>
              <td class="num">${fmtInt(o.rows)}</td>
              <td class="num">${o.missing_pct === null || o.missing_pct === undefined ? "N/A" : fmtPct(o.missing_pct)}</td>
            `;
            tbody.appendChild(tr);
          });
        table.appendChild(tbody);
        optSlot.appendChild(table);
      } else {
        if (optSummary) optSummary.textContent = "Optional missingness by field (not measured)";
        optSlot.innerHTML = `<div class="not-measured-box"><strong>Not measured by this backend build.</strong></div>`;
      }
    }
  }

  /* ── View 4: Research Cohort ──────────────────────────────── */
  function renderCohort(data, minCount) {
    const funnel = Array.isArray(data?.research?.funnel) ? data.research.funnel : [];
    const ver = data?.research?.verification || null;
    const ds = data?.date_shift || null;

    // 1. Always-visible exact four-step cohort strip
    const stepsStrip = $("cohortStepsStrip");
    if (stepsStrip) {
      stepsStrip.innerHTML = "";
      funnel.forEach((step, idx) => {
        const isSuppressed =
          Boolean(step.suppressed) ||
          step.count === null ||
          step.count === undefined ||
          !Number.isFinite(Number(step.count));
        const item = document.createElement("div");
        item.className = `cohort-step-item ${idx === funnel.length - 1 ? "is-final" : ""}`;
        item.setAttribute("role", "listitem");

        const top = document.createElement("div");
        top.className = "cohort-step-top";
        top.innerHTML = `<span class="cohort-step-idx">0${idx + 1}</span><span>${step.label || step.key}</span>`;

        const num = document.createElement("div");
        num.className = `cohort-step-num ${isSuppressed ? "is-suppressed" : ""}`;
        num.textContent = isSuppressed ? `Withheld for privacy` : fmtInt(step.count);

        const sub = document.createElement("div");
        sub.className = "cohort-step-sub";
        const first = funnel[0];
        const prev = idx > 0 ? funnel[idx - 1] : null;
        if (isSuppressed) {
          sub.textContent = "Count and rate hidden";
        } else if (idx === 0) {
          sub.textContent = "Full synthetic population";
        } else if (prev && !prev.suppressed && prev.count !== null && Number(prev.count) > 0) {
          if (Number(step.count) === Number(prev.count)) {
            sub.textContent = `100.0% of previous step`;
          } else {
            sub.textContent = `${fmtPct((Number(step.count) / Number(prev.count)) * 100)} of previous step`;
          }
        } else if (first && !first.suppressed && first.count !== null && Number(first.count) > 0) {
          sub.textContent = `${fmtPct((Number(step.count) / Number(first.count)) * 100)} of all`;
        } else {
          sub.textContent = "";
        }

        item.append(top, num, sub);
        stepsStrip.appendChild(item);
      });
    }

    // 2. Two-scale honest attrition: full-population strip + "Among those N" dot matrix
    const allStep = funnel.find((f) => f.key === "patients") || funnel[0] || null;
    const metStep = funnel.find((f) => f.key === "adult_metformin") || null;
    const denom =
      funnel.find((f) => f.key === "diabetes") ||
      (funnel.length >= 2 ? funnel[funnel.length - 2] : null);
    const fin =
      funnel.find((f) => f.key === "hba1c") ||
      (funnel.length >= 1 ? funnel[funnel.length - 1] : null);

    const allOk = allStep && !allStep.suppressed && allStep.count !== null && allStep.count !== undefined;
    const metOk = metStep && !metStep.suppressed && metStep.count !== null && metStep.count !== undefined;
    const denomOk = denom && !denom.suppressed && denom.count !== null && denom.count !== undefined;
    const finOk = fin && !fin.suppressed && fin.count !== null && fin.count !== undefined;

    window.AtlasCharts.renderPopulationStrip(
      $("cohortPopulationStrip"),
      denomOk ? denom.count : null,
      allOk ? allStep.count : null,
      minCount
    );

    const detailFrame = $("cohortDetailFrame");
    if (detailFrame) {
      if (!denomOk || !finOk || denom.count - fin.count < minCount) {
        setText("cohortDetailTitle", "Among eligible patients");
        setText("cohortDetailNote", `Withheld for privacy.`);
        setText("cohortDetailKpi", "Withheld");
        $("cohortDotsSlot").innerHTML = `<p class="not-measured-box" style="margin:0">Aggregate marks, percentages, and complements are hidden.</p>`;
        setText("cohortDetailFoot", "");
      } else {
        const nDenom = Number(denom.count);
        const nFin = Number(fin.count);
        const others = nDenom - nFin;
        const pct = nDenom > 0 ? (nFin / nDenom) * 100 : 0;

        setText("cohortDetailTitle", `Among those ${fmtInt(nDenom)}`);
        if (metOk && Number(metStep.count) === nDenom) {
          setText(
            "cohortDetailNote",
            `All ${fmtInt(nDenom)} also had a diabetes diagnosis. ${fmtInt(nFin)} had HbA1c > 5.7% on a later calendar day.`
          );
        } else {
          setText(
            "cohortDetailNote",
            `${fmtInt(nFin)} had HbA1c > 5.7% on a calendar day after first metformin.`
          );
        }
        setText("cohortDetailKpi", fmtPct(pct));

        const meta = window.AtlasCharts.renderDotMatrix($("cohortDotsSlot"), nFin, nDenom);
        setText(
          "cohortDetailFoot",
          meta?.scaled
            ? `${fmtInt(nFin)} qualifying · ${fmtInt(others)} others — scaled to ${meta.renderTotal} marks (1 mark ≈ ${meta.approxPerMark.toFixed(1)} patients), 25-column grid`
            : `${fmtInt(nFin)} qualifying · ${fmtInt(others)} others · 25-column aggregate grid, no individual mapping`
        );
      }
    }

    // 3. Compact Verification panel (one seal + method list)
    const seal = $("cohortVerifySeal");
    const isVerified = Boolean(ver && ver.verified === true && ver.match === true);
    const isSuppressed = Boolean(ver && ver.suppressed === true);
    const hasMismatch = Boolean(ver && ver.match === false);

    if (seal) {
      seal.className = "verify-seal";
      if (isVerified) {
        seal.classList.add("is-verified");
        seal.innerHTML = `${iconSvg("shield")}<span>DuckDB = pandas = raw SQL</span>`;
        setText("verPandasNote", "Independent check · patient set matched");
        setText("verRawSqlNote", "CSV check · total confirmed (shares helpers)");
      } else if (hasMismatch) {
        seal.classList.add("is-failed");
        seal.innerHTML = `${iconSvg("xcircle")}<span>Verification mismatch — badge withheld</span>`;
        setText("verPandasNote", "Independent check · review disagreement");
        setText("verRawSqlNote", "CSV check · total only (shares helpers)");
      } else if (isSuppressed) {
        seal.classList.add("is-suppressed");
        seal.innerHTML = `${iconSvg("lock")}<span>Count withheld for privacy</span>`;
        setText("verPandasNote", "Independent check · suppressed");
        setText("verRawSqlNote", "CSV check · suppressed");
      } else {
        seal.innerHTML = `${iconSvg("info")}<span>Verification unavailable</span>`;
      }
    }

    [
      ["verDuckVal", ver?.duckdb],
      ["verPandasVal", ver?.pandas],
      ["verRawSqlVal", ver?.raw_sql],
    ].forEach(([id, val]) => {
      const node = $(id);
      if (!node) return;
      if (!ver) {
        node.className = "method-val";
        node.textContent = "—";
      } else if (isSuppressed || val === null || val === undefined) {
        node.className = "method-val is-suppressed";
        node.textContent = isSuppressed ? "Withheld" : "—";
      } else {
        node.className = "method-val";
        node.textContent = fmtInt(val);
      }
    });

    // 4. Date-shifting comparison
    const uCard = $("shiftUnshiftedCard");
    const sCard = $("shiftShiftedCard");
    const uVal = $("shiftUnshiftedVal");
    const sVal = $("shiftShiftedVal");
    const uTag = $("unshiftedPubTag");
    const sTag = $("shiftedPubTag");
    const chip = $("shiftOutcomeChip");

    if (!ds || !ds.available) {
      if (uCard) uCard.disabled = true;
      if (sCard) sCard.disabled = true;
      setText("shiftUnshiftedVal", "—");
      setText("shiftShiftedVal", "—");
      uTag?.classList.add("hidden");
      sTag?.classList.add("hidden");
      if (chip) {
        chip.className = "meta-chip";
        chip.textContent = "Unavailable";
      }
      return;
    }

    if (uCard) uCard.disabled = false;
    if (sCard) sCard.disabled = false;
    state.dateShiftFocus = ds.output_shifted ? "shifted" : "unshifted";
    updateDateShiftFocusUI();

    uTag?.classList.toggle("hidden", Boolean(ds.output_shifted));
    sTag?.classList.toggle("hidden", !ds.output_shifted);

    if (uVal) {
      if (ds.unshifted_count === null || ds.unshifted_count === undefined) {
        uVal.className = "shift-card-val is-suppressed";
        uVal.textContent = `Withheld for privacy`;
      } else {
        uVal.className = "shift-card-val";
        uVal.textContent = fmtInt(ds.unshifted_count);
      }
    }
    if (sVal) {
      if (ds.shifted_count === null || ds.shifted_count === undefined) {
        sVal.className = "shift-card-val is-suppressed";
        sVal.textContent = `Withheld for privacy`;
      } else {
        sVal.className = "shift-card-val";
        sVal.textContent = fmtInt(ds.shifted_count);
      }
    }

    if (chip) {
      if (ds.match === true) {
        chip.className = "meta-chip meta-chip-ok";
        chip.textContent = "Count unchanged";
      } else if (ds.match === false) {
        chip.className = "meta-chip meta-chip-rust";
        chip.textContent = "Counts differ";
      } else {
        chip.className = "meta-chip";
        chip.textContent = "Not compared";
      }
    }
  }

  function updateDateShiftFocusUI() {
    const uCard = $("shiftUnshiftedCard");
    const sCard = $("shiftShiftedCard");
    const shifted = state.dateShiftFocus === "shifted";
    uCard?.classList.toggle("is-active", !shifted);
    sCard?.classList.toggle("is-active", shifted);
    uCard?.setAttribute("aria-checked", String(!shifted));
    sCard?.setAttribute("aria-checked", String(shifted));
  }

  /* ── View 5: Aggregate Query Builder ──────────────────────── */
  function dedupOptionLabel(opt) {
    const val = String(opt.value || "").trim();
    const lbl = String(opt.label || "").trim();
    if (!lbl || lbl.toLowerCase() === val.toLowerCase()) {
      return { display: lbl || val, showCode: false };
    }
    return { display: lbl, showCode: true };
  }

  function sortOptionsCleanly(items) {
    return [...items].sort((a, b) => {
      const aNamed = a.label && a.label.toLowerCase() !== String(a.value).toLowerCase() && !/^\d/.test(a.label);
      const bNamed = b.label && b.label.toLowerCase() !== String(b.value).toLowerCase() && !/^\d/.test(b.label);
      if (aNamed !== bNamed) return aNamed ? -1 : 1;
      return String(a.label || a.value).localeCompare(String(b.label || b.value), "en", {
        sensitivity: "base",
      });
    });
  }

  function populateOptions(options) {
    const opSel = $("qOpSelect");
    if (opSel) {
      const ops =
        Array.isArray(options?.operators) && options.operators.length
          ? options.operators
          : ["gt", "gte", "lt", "lte", "eq"];
      const prev = opSel.value;
      opSel.innerHTML = "";
      ops.forEach((op) => {
        const opt = document.createElement("option");
        opt.value = op;
        opt.textContent = OP_LABELS[op] || op;
        opSel.appendChild(opt);
      });
      opSel.value = ops.includes(prev) ? prev : ops[0];
    }

    if (options) {
      state.options = {
        ...options,
        conditions: sortOptionsCleanly(options.conditions || []),
        drugs: sortOptionsCleanly(options.drugs || []),
        labs: sortOptionsCleanly(options.labs || []),
      };
    }

    syncLabControls();
    updateRequestPreview();
  }

  function getOptionListForField(field) {
    if (!state.options) return [];
    if (field === "condition") return state.options.conditions || [];
    if (field === "drug") return state.options.drugs || [];
    if (field === "lab") return state.options.labs || [];
    return [];
  }

  function renderComboList(field, queryText) {
    const cap = titleCase(field);
    const listEl = $(`q${cap}List`);
    const inputEl = $(`q${cap}Search`);
    if (!listEl || !inputEl) return;

    const all = getOptionListForField(field);
    const q = String(queryText || "").trim().toLowerCase();
    const matches = all.filter((o) => {
      if (!q) return true;
      return (
        String(o.label || "").toLowerCase().includes(q) ||
        String(o.value || "").toLowerCase().includes(q)
      );
    });

    state.filteredLists[field] = matches.slice(0, 60);
    state.highlighted[field] = state.filteredLists[field].length > 0 ? 0 : -1;
    listEl.innerHTML = "";

    if (state.filteredLists[field].length === 0) {
      const li = document.createElement("li");
      li.className = "combobox-empty";
      li.textContent = all.length === 0 ? "Options unavailable — use Custom code." : "No matching options.";
      listEl.appendChild(li);
    } else {
      state.filteredLists[field].forEach((opt, idx) => {
        const li = document.createElement("li");
        li.className = `combobox-option ${idx === 0 ? "is-highlighted" : ""}`;
        li.setAttribute("role", "option");
        li.dataset.index = String(idx);

        const { display, showCode } = dedupOptionLabel(opt);
        const nameSpan = document.createElement("span");
        nameSpan.textContent = opt.unit ? `${display} [${opt.unit}]` : display;

        li.appendChild(nameSpan);
        if (showCode) {
          const codeSpan = document.createElement("span");
          codeSpan.className = "combobox-option-code";
          codeSpan.textContent = opt.value;
          li.appendChild(codeSpan);
        }

        li.addEventListener("mousedown", (e) => {
          e.preventDefault();
          selectComboOption(field, opt);
        });
        listEl.appendChild(li);
      });
    }

    listEl.classList.remove("hidden");
    inputEl.setAttribute("aria-expanded", "true");
  }

  function closeComboList(field) {
    const cap = titleCase(field);
    $(`q${cap}List`)?.classList.add("hidden");
    $(`q${cap}Search`)?.setAttribute("aria-expanded", "false");
  }

  function selectComboOption(field, opt) {
    const cap = titleCase(field);
    const inputEl = $(`q${cap}Search`);
    const clearBtn = document.querySelector(`[data-clear="${field}"]`);
    state.selected[field] = opt.value;

    const { display } = dedupOptionLabel(opt);
    if (inputEl) {
      inputEl.value = opt.unit ? `${display} [${opt.unit}]` : display;
    }
    clearBtn?.classList.remove("hidden");

    closeComboList(field);
    onQueryInputChanged(field === "lab");
  }

  function clearComboField(field) {
    const cap = titleCase(field);
    const inputEl = $(`q${cap}Search`);
    const clearBtn = document.querySelector(`[data-clear="${field}"]`);
    state.selected[field] = "";
    if (inputEl) inputEl.value = "";
    clearBtn?.classList.add("hidden");
    closeComboList(field);
    onQueryInputChanged(field === "lab");
  }

  function toggleCustomMode(field) {
    state.customMode[field] = !state.customMode[field];
    const cap = titleCase(field);
    const combo = $(`q${cap}Combo`);
    const custom = $(`q${cap}Custom`);
    const btn = $(`q${cap}ModeBtn`);
    const isCustom = state.customMode[field];

    combo?.classList.toggle("hidden", isCustom);
    custom?.classList.toggle("hidden", !isCustom);
    if (btn) btn.textContent = isCustom ? "Search list" : "Custom code";
    if (isCustom) custom?.focus();
    onQueryInputChanged(field === "lab");
  }

  function getFieldValue(field) {
    const cap = titleCase(field);
    if (state.customMode[field]) {
      return ($(`q${cap}Custom`)?.value || "").trim();
    }
    return String(state.selected[field] || "").trim();
  }

  function getSelectedLabUnit() {
    if (state.customMode.lab) return null;
    const val = state.selected.lab;
    if (!val) return null;
    const found = (state.options?.labs || []).find((l) => l.value === val);
    return found?.unit || null;
  }

  function syncLabControls() {
    const hasLab = Boolean(getFieldValue("lab"));
    const opSel = $("qOpSelect");
    const valInp = $("qValueInput");
    const hint = $("qLabUnitHint");

    if (opSel) opSel.disabled = !hasLab;
    if (valInp) valInp.disabled = !hasLab;
    if (hint) {
      const unit = getSelectedLabUnit();
      hint.textContent = !hasLab ? "Select a lab test" : unit ? `Unit: ${unit}` : "Checked server-side";
    }
  }

  function buildCountsParams() {
    const params = new URLSearchParams();
    const condition = getFieldValue("condition");
    const drug = getFieldValue("drug");
    const lab = getFieldValue("lab");
    const op = $("qOpSelect")?.value || "gt";
    const value = ($("qValueInput")?.value || "").trim();

    if (condition) params.set("condition", condition);
    if (drug) params.set("drug", drug);
    if (lab) {
      params.set("lab", lab);
      if (value !== "") {
        params.set("op", op);
        params.set("value", value);
      }
    }
    return params;
  }

  function isExactComparisonQuery(params) {
    return (
      String(params.get("condition") || "").toLowerCase() === STUDY_COMPARISON_PRESET.condition &&
      String(params.get("drug") || "").toLowerCase() === STUDY_COMPARISON_PRESET.drug &&
      String(params.get("lab") || "").toLowerCase() === STUDY_COMPARISON_PRESET.lab &&
      String(params.get("op") || "").toLowerCase() === STUDY_COMPARISON_PRESET.op &&
      Number(params.get("value")) === Number(STUDY_COMPARISON_PRESET.value)
    );
  }

  function updateRequestPreview() {
    const qs = buildCountsParams().toString();
    setText("requestPreviewPath", qs ? `/counts?${qs}` : "/counts");
  }

  function updatePresetHighlights() {
    $("exampleDifferenceBtn")?.classList.toggle("is-selected", state.activePreset === "difference");
    const btnComp = $("exampleSupportedBtn");
    const btnExt = $("exampleSuppressedBtn");
    btnComp?.classList.toggle("is-selected", state.activePreset === "supported");
    btnExt?.classList.toggle("is-selected", state.activePreset === "suppressed");
  }

  function cancelPendingQuery() {
    if (state.queryTimer) {
      clearTimeout(state.queryTimer);
      state.queryTimer = null;
    }
    if (state.queryAbort) {
      state.queryAbort.abort();
      state.queryAbort = null;
    }
    state.lastRequestId += 1;
  }

  function markResultStaleIfManual() {
    if ($("qLiveToggle")?.checked) return;
    if (!state.lastResultExists) return;
    const panel = $("queryResultPanel");
    if (!panel) return;
    panel.className = "result-panel state-stale";
    setText("resultEyebrow", "Stale result");
    setText("resultTitle", "Inputs changed — press Run query to update");
    $("resultHeroLine")?.classList.add("hidden");
    $("resultComparison")?.classList.add("hidden");
    setText("resultBody", "Previous result is hidden while inputs differ.");
  }

  function onQueryInputChanged(labChanged = false) {
    state.activePreset = null;
    updatePresetHighlights();
    if (labChanged) syncLabControls();
    updateRequestPreview();

    cancelPendingQuery();

    if ($("qLiveToggle")?.checked) {
      state.queryTimer = setTimeout(() => runQuery(), 260);
    } else {
      markResultStaleIfManual();
    }
  }

  function isSuppressionResponse(payload) {
    if (!payload || typeof payload !== "object") return false;
    if (payload.code === "suppressed" || payload.suppressed === true) return true;
    const detail = String(payload.detail || "");
    return /count suppressed|fewer than \d+ patients/i.test(detail);
  }

  async function runQuery() {
    cancelPendingQuery();
    const reqId = state.lastRequestId;

    const params = buildCountsParams();
    updateRequestPreview();
    const reqStr = params.toString() ? `GET /counts?${params.toString()}` : "GET /counts";

    if ([...params.keys()].length === 0) {
      state.lastResultExists = false;
      renderResult(
        "idle",
        "Ready",
        "Choose a filter or run a preset",
        "Select at least one condition, drug, or lab filter to query aggregate counts."
      );
      return;
    }

    const controller = new AbortController();
    state.queryAbort = controller;
    renderResult("loading", "Running query", "Checking privacy threshold…", "");

    try {
      const resp = await fetch(`/counts?${params.toString()}`, {
        headers: { Accept: "application/json" },
        signal: controller.signal,
      });

      if (reqId !== state.lastRequestId) return;

      let payload = null;
      try {
        payload = await resp.json();
      } catch (_err) {
        payload = null;
      }

      if (reqId !== state.lastRequestId) return;

      const minCount = Number.isFinite(Number(state.dashboard?.min_count))
        ? Number(state.dashboard.min_count)
        : 10;

      if (resp.status === 200 && payload && Number.isFinite(Number(payload.count))) {
        state.lastResultExists = true;
        const n = Number(payload.count);
        const studyFinal = (state.dashboard?.research?.funnel || []).find((f) => f.key === "hba1c");
        const studyDisclosed =
          studyFinal && !studyFinal.suppressed && studyFinal.count !== null && studyFinal.count !== undefined;

        let comparisonText = "";
        if (isExactComparisonQuery(params) && studyDisclosed) {
          comparisonText = `The study found ${fmtInt(studyFinal.count)}. This query skips the age and later-day requirements.`;
        }

        renderResult(
          "ok",
          `Disclosed · ≥ ${minCount} patients`,
          "",
          comparisonText
            ? ""
            : "This exploratory filter counts distinct matching patients without applying the study's age or later-day requirements.",
          {
            bigNum: fmtInt(n),
            bigPhrase: n === 1 ? "patient matched these filters" : "patients matched these filters",
            comparison: comparisonText,
            tech: `${reqStr}\nHTTP 200 OK · parameterized read-only SQL`,
          }
        );
      } else if (resp.status === 403 && isSuppressionResponse(payload)) {
        state.lastResultExists = true;
        renderResult(
          "suppressed",
          "Privacy protection",
          `Count withheld`,
          `Counts from 0 through ${minCount - 1} are intentionally withheld to reduce the risk of singling out individuals. We also withhold counts when comparison with a dashboard or previously released cohort could reveal such a small group.`,
          {
            tech: `${reqStr}\nHTTP 403 Forbidden\n${payload?.detail || `Count suppressed for privacy`}`,
          }
        );
      } else if (resp.status === 403) {
        // Non-suppression 403 stays clearly visible as access denial
        state.lastResultExists = true;
        renderResult(
          "error",
          "Access denied",
          "Request refused (HTTP 403)",
          payload?.detail || "The server refused access to this query.",
          {
            tech: `${reqStr}\nHTTP 403 Forbidden`,
          }
        );
      } else if (resp.status === 409) {
        state.lastResultExists = true;
        renderResult(
          "conflict",
          "Incompatible units",
          "Numeric threshold blocked",
          payload?.detail || "This lab code has mixed or noncanonical units.",
          { tech: `${reqStr}\nHTTP 409 Conflict` }
        );
      } else if (resp.status === 422) {
        state.lastResultExists = true;
        renderResult(
          "invalid",
          "Validation error",
          "Invalid query parameters",
          payload?.detail || "Check that numeric thresholds are finite numbers.",
          { tech: `${reqStr}\nHTTP 422 Unprocessable Entity` }
        );
      } else {
        state.lastResultExists = true;
        renderResult(
          "error",
          "Unavailable",
          "Request failed",
          payload?.detail || "Unexpected server response.",
          { tech: `${reqStr}\nHTTP ${resp.status}` }
        );
      }
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (reqId !== state.lastRequestId) return;
      state.lastResultExists = true;
      renderResult("error", "Offline", "Could not reach /counts", "Check that the local server is running.", {
        tech: `${reqStr}\nNetwork error`,
      });
    }
  }

  function renderResult(kind, eyebrow, title, body, opts = {}) {
    const panel = $("queryResultPanel");
    if (!panel) return;
    panel.className = `result-panel state-${kind}`;

    const iconWrap = $("resultIcon");
    if (iconWrap) {
      const iconName =
        kind === "ok"
          ? "shield"
          : kind === "suppressed"
            ? "lock"
            : kind === "conflict" || kind === "invalid"
              ? "alert"
              : kind === "error"
                ? "xcircle"
                : "info";
      iconWrap.innerHTML = iconSvg(iconName);
    }

    setText("resultEyebrow", eyebrow);
    const titleEl = $("resultTitle");
    if (titleEl) {
      titleEl.textContent = title || "";
      titleEl.classList.toggle("hidden", !title);
    }

    const heroLine = $("resultHeroLine");
    if (heroLine) {
      if (opts.bigNum) {
        setText("resultBigNum", opts.bigNum);
        setText("resultBigPhrase", opts.bigPhrase || "patients matched these filters");
        heroLine.classList.remove("hidden");
      } else {
        heroLine.classList.add("hidden");
      }
    }

    const compEl = $("resultComparison");
    if (compEl) {
      if (opts.comparison) {
        compEl.textContent = opts.comparison;
        compEl.classList.remove("hidden");
      } else {
        compEl.classList.add("hidden");
      }
    }

    const bodyEl = $("resultBody");
    if (bodyEl) {
      bodyEl.textContent = body || "";
      bodyEl.classList.toggle("hidden", !body);
    }

    const techDetails = $("resultTechDetails");
    const techBody = $("resultTechBody");
    if (techDetails && techBody) {
      if (opts.tech) {
        techBody.style.whiteSpace = "pre-wrap";
        techBody.textContent = opts.tech;
        techDetails.classList.remove("hidden");
      } else {
        techDetails.classList.add("hidden");
        techDetails.open = false;
      }
    }
  }

  function resetQueryBuilder() {
    cancelPendingQuery();
    state.lastResultExists = false;
    state.activePreset = null;
    updatePresetHighlights();

    ["condition", "drug", "lab"].forEach((f) => {
      const cap = titleCase(f);
      state.selected[f] = "";
      const s = $(`q${cap}Search`);
      const c = $(`q${cap}Custom`);
      const clr = document.querySelector(`[data-clear="${f}"]`);
      if (s) s.value = "";
      if (c) c.value = "";
      clr?.classList.add("hidden");
      closeComboList(f);
    });
    const valInp = $("qValueInput");
    if (valInp) valInp.value = "";
    const opSel = $("qOpSelect");
    if (opSel && opSel.options.length) opSel.selectedIndex = 0;

    syncLabControls();
    updateRequestPreview();
    renderResult(
      "idle",
      "Ready",
      "Choose a filter or run a preset",
      "Only options meeting the minimum distinct-patient threshold appear in the search lists. Use custom codes or extreme lab cutoffs to inspect refusals."
    );
  }

  // STRICT exact code matching — never substitute a partial-name match!
  function findOptionExactCode(field, code) {
    const list = getOptionListForField(field);
    return (
      list.find((o) => String(o.value || "").toLowerCase() === String(code).toLowerCase()) ||
      null
    );
  }

  function applyExample(kind) {
    resetQueryBuilder();

    const requiredFields =
      kind === "difference"
        ? [
            { field: "condition", code: STUDY_COMPARISON_PRESET.condition, label: "Diabetes (44054006)" },
            { field: "drug", code: STUDY_COMPARISON_PRESET.drug, label: "Metformin (metformin)" },
            { field: "lab", code: STUDY_COMPARISON_PRESET.lab, label: "HbA1c (4548-4)" },
          ]
        : [{ field: "lab", code: STUDY_COMPARISON_PRESET.lab, label: "HbA1c (4548-4)" }];

    const missing = requiredFields.filter((req) => !findOptionExactCode(req.field, req.code));
    if (missing.length > 0) {
      renderResult(
        "invalid",
        "Preset unavailable",
        "Required preset code not found in options",
        `Missing exact option${missing.length === 1 ? "" : "s"}: ${missing.map((m) => m.label).join(", ")}. You can still enter codes manually via Custom code.`
      );
      return;
    }

    requiredFields.forEach(({ field, code }) => {
      const opt = findOptionExactCode(field, code);
      if (state.customMode[field]) toggleCustomMode(field);
      selectComboOption(field, opt);
    });

    const opSel = $("qOpSelect");
    const valInp = $("qValueInput");
    if (opSel) opSel.value = "gt";
    if (valInp) valInp.value = { supported: "7", difference: STUDY_COMPARISON_PRESET.value, suppressed: "20" }[kind];

    state.activePreset = kind;
    updatePresetHighlights();
    syncLabControls();
    updateRequestPreview();
    runQuery();
  }

  /* ── View 6: Privacy ──────────────────────────────────────── */
  function renderPrivacy(privacy, minCount) {
    setText("privacyMethod", privacy?.method || "Unavailable");
    setText(
      "privacySaltSource",
      privacy?.salt_source ? `${titleCase(privacy.salt_source)} environment` : "Unavailable"
    );
    setText("privacyThresholdInline", String(minCount));

    const fillList = (id, items) => {
      const ul = $(id);
      if (!ul) return;
      ul.innerHTML = "";
      if (!Array.isArray(items) || items.length === 0) {
        const li = document.createElement("li");
        li.style.color = "var(--ink-muted)";
        li.textContent = "None recorded";
        ul.appendChild(li);
        return;
      }
      items.forEach((txt) => {
        const li = document.createElement("li");
        li.textContent = txt;
        ul.appendChild(li);
      });
    };
    fillList("replacedFieldsList", privacy?.replaced_fields);
    fillList("droppedFieldsList", privacy?.dropped_fields);

    const scan = privacy?.scan || { status: "unavailable" };
    const banner = $("scanBanner");
    const chip = $("scanStatusChip");
    const icon = $("scanBannerIcon");

    if (banner) {
      banner.className = "scan-receipt-hero";
      if (scan.status === "passed") {
        banner.classList.add("is-passed");
        if (icon) icon.innerHTML = iconSvg("shield");
        setText("scanBannerTitle", "No checked tokens matched");
        if (chip) {
          chip.className = "meta-chip meta-chip-ok";
          chip.textContent = "Passed";
        }
      } else if (scan.status === "failed") {
        banner.classList.add("is-failed");
        if (icon) icon.innerHTML = iconSvg("xcircle");
        setText("scanBannerTitle", "Token match detected — review required");
        if (chip) {
          chip.className = "meta-chip meta-chip-rust";
          chip.textContent = "Failed";
        }
      } else {
        if (icon) icon.innerHTML = iconSvg("alert");
        setText("scanBannerTitle", "Scan receipt unavailable");
        if (chip) {
          chip.className = "meta-chip meta-chip-warn";
          chip.textContent = "Unavailable";
        }
      }
    }

    // Single concise receipt line (replaces nested metric boxes)
    const parts = [];
    if (scan.identifiers_checked !== null && scan.identifiers_checked !== undefined) {
      parts.push(`${fmtInt(scan.identifiers_checked)} tokens checked`);
    }
    if (scan.files_checked !== null && scan.files_checked !== undefined) {
      parts.push(`${fmtInt(scan.files_checked)} files checked`);
    }
    if (
      scan.logical_tables_checked !== null &&
      scan.logical_tables_checked !== undefined &&
      Number.isFinite(Number(scan.logical_tables_checked))
    ) {
      parts.push(`${fmtInt(scan.logical_tables_checked)} logical tables`);
    }
    if (scan.identifiers_found !== null && scan.identifiers_found !== undefined) {
      parts.push(`${fmtInt(scan.identifiers_found)} matches found`);
    }
    setText(
      "scanReceiptLine",
      parts.length > 0 ? parts.join(" · ") : "No output token scan counts recorded."
    );
  }

  /* ── Events ───────────────────────────────────────────────── */
  function bindCombobox(field) {
    const cap = titleCase(field);
    const input = $(`q${cap}Search`);
    const list = $(`q${cap}List`);
    const clearBtn = document.querySelector(`[data-clear="${field}"]`);
    if (!input || !list) return;

    input.addEventListener("focus", () => {
      renderComboList(field, state.selected[field] ? "" : input.value);
    });
    input.addEventListener("input", () => {
      if (state.selected[field]) {
        state.selected[field] = "";
        clearBtn?.classList.add("hidden");
        onQueryInputChanged(field === "lab");
      }
      renderComboList(field, input.value);
    });
    input.addEventListener("blur", () => {
      setTimeout(() => closeComboList(field), 140);
    });
    input.addEventListener("keydown", (e) => {
      const items = state.filteredLists[field] || [];
      if (e.key === "Escape") {
        closeComboList(field);
        return;
      }
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (list.classList.contains("hidden")) {
          renderComboList(field, input.value);
          return;
        }
        if (items.length === 0) return;
        const delta = e.key === "ArrowDown" ? 1 : -1;
        state.highlighted[field] =
          (state.highlighted[field] + delta + items.length) % items.length;
        list.querySelectorAll(".combobox-option").forEach((li, idx) => {
          li.classList.toggle("is-highlighted", idx === state.highlighted[field]);
          if (idx === state.highlighted[field]) li.scrollIntoView({ block: "nearest" });
        });
      } else if (e.key === "Enter" && !list.classList.contains("hidden")) {
        const hi = state.highlighted[field];
        if (hi >= 0 && items[hi]) {
          e.preventDefault();
          selectComboOption(field, items[hi]);
        }
      }
    });
    clearBtn?.addEventListener("click", () => clearComboField(field));
  }

  function bindEvents() {
    window.addEventListener("hashchange", () => activateRoute(parseRouteFromHash()));

    $("refreshBtn")?.addEventListener("click", () => loadAll());

    $("traceBtn")?.addEventListener("click", () => {
      const wrap = $("heroFlowChart");
      if (!wrap) return;
      wrap.classList.remove("is-tracing");
      void wrap.offsetWidth;
      wrap.classList.add("is-tracing");
      setTimeout(() => wrap.classList.remove("is-tracing"), 720);
    });

    document.querySelectorAll("[data-action-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.ruleActionFilter = btn.dataset.actionFilter;
        document
          .querySelectorAll("[data-action-filter]")
          .forEach((b) => b.classList.toggle("is-active", b === btn));
        renderRules(state.dashboard?.rules || []);
      });
    });
    $("ruleTableFilter")?.addEventListener("change", (e) => {
      state.ruleTableFilter = e.target.value;
      renderRules(state.dashboard?.rules || []);
    });
    $("showZeroRulesToggle")?.addEventListener("change", (e) => {
      state.showZeroRules = Boolean(e.target.checked);
      renderRules(state.dashboard?.rules || []);
    });

    $("shiftUnshiftedCard")?.addEventListener("click", () => {
      state.dateShiftFocus = "unshifted";
      updateDateShiftFocusUI();
    });
    $("shiftShiftedCard")?.addEventListener("click", () => {
      state.dateShiftFocus = "shifted";
      updateDateShiftFocusUI();
    });

    ["condition", "drug", "lab"].forEach((f) => {
      bindCombobox(f);
      const cap = titleCase(f);
      $(`q${cap}ModeBtn`)?.addEventListener("click", () => toggleCustomMode(f));
      $(`q${cap}Custom`)?.addEventListener("input", () => onQueryInputChanged(f === "lab"));
    });
    $("qOpSelect")?.addEventListener("change", () => onQueryInputChanged(false));
    $("qValueInput")?.addEventListener("input", () => onQueryInputChanged(false));
    $("qLiveToggle")?.addEventListener("change", (e) => {
      if (e.target.checked) {
        onQueryInputChanged(false);
      } else {
        cancelPendingQuery();
      }
    });

    $("queryForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      runQuery();
    });
    $("queryResetBtn")?.addEventListener("click", () => resetQueryBuilder());
    $("exampleDifferenceBtn")?.addEventListener("click", () => applyExample("difference"));
    $("exampleSupportedBtn")?.addEventListener("click", () => applyExample("supported"));
    $("exampleSuppressedBtn")?.addEventListener("click", () => applyExample("suppressed"));
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    const initial = parseRouteFromHash();
    activateRoute(initial, { updateHash: !window.location.hash });
    loadAll();
  });
})();

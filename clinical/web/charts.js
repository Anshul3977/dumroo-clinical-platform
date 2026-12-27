/* Inline SVG visualizations for the Dumroo Clinical Research Atlas.
 * Zero external libraries. Zero hardcoded dataset numbers.
 * Color semantics: Rust (#A63D2F) = rejected, Slate (#4F6477) = removed/neutral, Teal (#0D6B68) = qualifying.
 * Dot matrix standard: 25 columns with subtle gap every 5 columns across Overview & Cohort.
 */
(function (global) {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  const RULE_LABELS = {
    non_numeric_observation: "Nonnumeric observation",
    duplicate: "Exact duplicate",
    patient_pseudonymized: "Patient ID pseudonymized",
    date_normalized: "Date standardized",
    encounter_pseudonymized: "Encounter ID pseudonymized",
    blank_retained: "Optional blank retained",
    drug_normalized: "Drug name standardized",
    category_retained: "Category value retained",
    unit_normalized: "Unit standardized",
    stop_before_start: "Stop before start flagged",
    suspected_globulin_mislabel: "Suspected globulin mislabel flagged",
    suspected_protein_mislabel: "Suspected protein mislabel flagged",
    missing_required_field: "Missing required field",
    invalid_date: "Invalid date",
    conflicting_patient_id: "Conflicting patient ID",
    unknown_patient: "Unknown patient reference",
    whitespace_trimmed: "Whitespace trimmed",
    date_shifted: "Date shifted",
    death_before_birth: "Death before birth flagged",
    invalid_stop_cleared: "Invalid stop date cleared",
  };

  function formatRuleName(key) {
    const raw = String(key || "").trim();
    if (!raw) return "Unknown rule";
    if (RULE_LABELS[raw]) return RULE_LABELS[raw];
    const spaced = raw.replace(/_/g, " ");
    return spaced.charAt(0).toUpperCase() + spaced.slice(1);
  }

  function formatReasonShort(reason) {
    const r = String(reason || "").toLowerCase();
    if (r === "non_numeric_observation") return "nonnumeric";
    if (r === "duplicate") return "exact duplicate";
    return formatRuleName(reason).toLowerCase();
  }

  function lookupRuleAction(reason, rules) {
    const key = String(reason || "").trim();
    if (!Array.isArray(rules) || !key) return null;
    const match = rules.find((r) => String(r.rule || "").trim() === key && r.action);
    return match ? String(match.action) : null;
  }

  function actionColor(action) {
    if (action === "rejected") return "#A63D2F"; // Rust = rejected
    if (action === "removed") return "#4F6477"; // Slate = removed
    if (action === "transformed") return "#2B547E";
    return "#6E7B88";
  }

  function el(tag, attrs, text) {
    const node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v !== null && v !== undefined) {
          node.setAttribute(k, String(v));
        }
      }
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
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

  function baseSvg(w, h, ariaLabel) {
    return el("svg", {
      viewBox: `0 0 ${w} ${h}`,
      width: "100%",
      role: "img",
      "aria-label": ariaLabel,
      style: "display:block;font-family:var(--font-sans);",
    });
  }

  function renderEmpty(container, msg) {
    if (!container) return;
    container.innerHTML = "";
    const p = document.createElement("p");
    p.className = "not-measured-box";
    p.style.margin = "0";
    p.textContent = msg;
    container.appendChild(p);
  }

  /**
   * Shared 25-column dot matrix builder with a subtle gap every 5 columns.
   * Caps at 400 marks; returns metadata so callers always label scaled grids explicitly.
   */
  const MAX_DOT_MARKS = 400;
  const DOT_COLS = 25;

  function appendGroupedDotGrid(parentGroup, filledCount, totalCount, opts) {
    const total = Math.max(0, Math.round(Number(totalCount || 0)));
    const filled = Math.min(total, Math.max(0, Math.round(Number(filledCount || 0))));
    const scaled = total > MAX_DOT_MARKS;
    const renderTotal = scaled ? MAX_DOT_MARKS : total;
    const renderFilled = scaled ? Math.round((filled / Math.max(1, total)) * MAX_DOT_MARKS) : filled;

    const cols = DOT_COLS;
    const rows = Math.max(1, Math.ceil(renderTotal / cols));
    const x = opts.x || 0;
    const y = opts.y || 0;
    const stepX = opts.stepX || 12;
    const stepY = opts.stepY || 14;
    const groupGap = opts.groupGap || 7;
    const radius = opts.radius || (scaled ? 3.0 : 3.9);

    for (let i = 0; i < renderTotal; i++) {
      const col = i % cols;
      const row = Math.floor(i / cols);
      const groupOffset = Math.floor(col / 5) * groupGap;
      const cx = x + col * stepX + groupOffset;
      const cy = y + row * stepY;
      parentGroup.appendChild(
        el("circle", {
          cx: cx.toFixed(1),
          cy: cy.toFixed(1),
          r: radius,
          fill: i < renderFilled ? "#0D6B68" : "#D1C8B6",
          class: "dot-mark",
        })
      );
    }

    const width = (cols - 1) * stepX + Math.floor((cols - 1) / 5) * groupGap;
    const height = (rows - 1) * stepY;
    return {
      scaled,
      renderTotal,
      renderFilled,
      rows,
      width,
      height,
      approxPerMark: scaled ? total / MAX_DOT_MARKS : 1,
    };
  }

  /**
   * Signature editorial branching flow illustration for the Overview frame.
   * Connects source tables -> accepted rows -> rows→patients transition -> eligible selection -> 25-col dot grid.
   */
  function renderHeroFlowIllustration(container, data) {
    if (!container) return;
    container.innerHTML = "";

    const tables = Array.isArray(data?.tables) ? data.tables : [];
    const rejections = Array.isArray(data?.rejections) ? data.rejections : [];
    const rules = Array.isArray(data?.rules) ? data.rules : [];
    const funnel = Array.isArray(data?.research?.funnel) ? data.research.funnel : [];
    const minCount = Number.isFinite(Number(data?.min_count)) ? Number(data.min_count) : 10;

    const totalInput = tables.reduce((s, t) => s + Number(t.input || 0), 0);
    const totalAccepted = tables.reduce((s, t) => s + Number(t.accepted || 0), 0);
    const totalRejected = tables.reduce((s, t) => s + Number(t.rejected || 0), 0);

    const allPatientsStep = funnel.find((f) => f.key === "patients") || funnel[0] || null;
    const denomStep =
      funnel.find((f) => f.key === "diabetes") ||
      (funnel.length >= 2 ? funnel[funnel.length - 2] : null);
    const finalStep =
      funnel.find((f) => f.key === "hba1c") ||
      (funnel.length >= 1 ? funnel[funnel.length - 1] : null);

    const patientsSuppressed =
      !allPatientsStep ||
      allPatientsStep.suppressed ||
      allPatientsStep.count === null ||
      allPatientsStep.count === undefined;
    const denomSuppressed =
      !denomStep ||
      denomStep.suppressed ||
      denomStep.count === null ||
      denomStep.count === undefined;
    const finalSuppressed =
      !finalStep ||
      finalStep.suppressed ||
      finalStep.count === null ||
      finalStep.count === undefined;

    const W = 1440;
    const H = 300;
    const aria = finalSuppressed
      ? "Schematic flow from source tables through validation into a suppressed research cohort."
      : `Schematic flow: ${fmtInt(totalInput)} source rows become ${fmtInt(totalAccepted)} accepted rows with ${fmtInt(totalRejected)} excluded, then ${fmtInt(allPatientsStep?.count)} distinct patients, narrowing to ${fmtInt(denomStep?.count)} with diabetes aged 18+ at first metformin, and ${fmtInt(finalStep?.count)} qualifying.`;
    const svg = baseSvg(W, H, aria);

    svg.appendChild(
      el(
        "text",
        {
          x: 6,
          y: 20,
          "font-size": 15,
          "font-weight": 600,
          fill: "#4E5F70",
        },
        "Schematic lineage · equal-weight strokes (not scaled to row volume)"
      )
    );

    // 1. Source table lines (4 converging ink lines)
    const srcYs = [72, 112, 152, 192];
    const srcLabels =
      tables.length === 4
        ? tables.map((t) => ({ name: titleCase(t.table), count: fmtInt(t.input) }))
        : [
            { name: "Patients", count: "—" },
            { name: "Conditions", count: "—" },
            { name: "Medications", count: "—" },
            { name: "Observations", count: "—" },
          ];
    const mergeX = 342;
    const spineY = 132;

    srcYs.forEach((sy, i) => {
      const info = srcLabels[i] || { name: `Table ${i + 1}`, count: "—" };
      svg.appendChild(
        el(
          "text",
          {
            x: 6,
            y: sy + 5,
            "font-size": 16,
            "font-weight": 700,
            fill: "#10243A",
          },
          info.name
        )
      );
      svg.appendChild(
        el(
          "text",
          {
            x: 218,
            y: sy + 5,
            "text-anchor": "end",
            "font-size": 15,
            "font-weight": 500,
            fill: "#4E5F70",
            style: "font-variant-numeric: tabular-nums;",
          },
          info.count
        )
      );
      const d = `M 236 ${sy} C 292 ${sy}, 288 ${spineY}, ${mergeX} ${spineY}`;
      svg.appendChild(
        el("path", {
          d,
          fill: "none",
          stroke: "#10243A",
          "stroke-width": 2.4,
          "stroke-linecap": "round",
          class: "trace-path",
          "stroke-dasharray": "220",
          "stroke-dashoffset": "0",
          style: "--path-len: 220;",
        })
      );
      svg.appendChild(el("circle", { cx: 236, cy: sy, r: 3.8, fill: "#10243A" }));
    });

    // 2. Main Ink Spine -> Accepted Rows
    const branchX = 418;
    const rowEndX = 594;
    svg.appendChild(
      el("path", {
        d: `M ${mergeX} ${spineY} L ${rowEndX} ${spineY}`,
        fill: "none",
        stroke: "#10243A",
        "stroke-width": 3,
        "stroke-linecap": "round",
        class: "trace-path",
        "stroke-dasharray": "280",
        "stroke-dashoffset": "0",
        style: "--path-len: 280;",
      })
    );
    svg.appendChild(el("circle", { cx: mergeX, cy: spineY, r: 5, fill: "#10243A" }));

    svg.appendChild(
      el(
        "text",
        {
          x: 506,
          y: 92,
          "text-anchor": "middle",
          "font-size": 24,
          "font-weight": 600,
          fill: "#10243A",
          style: "font-family:var(--font-serif);font-variant-numeric:tabular-nums;",
        },
        tables.length ? fmtInt(totalAccepted) : "—"
      )
    );
    svg.appendChild(
      el(
        "text",
        {
          x: 506,
          y: 114,
          "text-anchor": "middle",
          "font-size": 15,
          "font-weight": 600,
          fill: "#4E5F70",
        },
        "accepted rows"
      )
    );

    // 3. Downward Branch for Excluded Rows (rust if any rejected, slate if only removed)
    const exclY = 248;
    const exclEndX = 508;
    const hasRejected = rejections.some(
      (r) => Number(r.rows || 0) > 0 && lookupRuleAction(r.reason, rules) === "rejected"
    );
    const exclStroke = hasRejected ? "#A63D2F" : "#4F6477";
    svg.appendChild(
      el("path", {
        d: `M ${branchX} ${spineY} C ${branchX + 26} ${spineY}, ${branchX + 24} ${exclY}, ${exclEndX} ${exclY}`,
        fill: "none",
        stroke: exclStroke,
        "stroke-width": 2.4,
        "stroke-linecap": "round",
        class: "trace-branch",
        "stroke-dasharray": "240",
        "stroke-dashoffset": "0",
        style: "--path-len: 240;",
      })
    );
    svg.appendChild(el("circle", { cx: branchX, cy: spineY, r: 4.2, fill: exclStroke }));
    svg.appendChild(el("circle", { cx: exclEndX, cy: exclY, r: 4.8, fill: exclStroke }));

    const exclSummaryParts = rejections
      .filter((r) => Number(r.rows || 0) > 0)
      .slice(0, 2)
      .map((r) => `${fmtInt(r.rows)} ${formatReasonShort(r.reason)}`);
    svg.appendChild(
      el(
        "text",
        {
          x: exclEndX + 12,
          y: exclY - 2,
          "font-size": 17,
          "font-weight": 700,
          fill: exclStroke,
          style: "font-variant-numeric:tabular-nums;",
        },
        totalRejected > 0 ? `${fmtInt(totalRejected)} excluded rows` : "0 excluded rows"
      )
    );
    if (exclSummaryParts.length > 0) {
      svg.appendChild(
        el(
          "text",
          {
            x: exclEndX + 12,
            y: exclY + 20,
            "font-size": 15,
            fill: "#4E5F70",
            style: "font-variant-numeric:tabular-nums;",
          },
          exclSummaryParts.join(" · ")
        )
      );
    }

    // 4. Subtle "Rows → patients" break (no amber warning slash)
    const breakEndX = 682;
    svg.appendChild(
      el("line", {
        x1: rowEndX + 12,
        y1: spineY,
        x2: breakEndX - 12,
        y2: spineY,
        stroke: "#9A9284",
        "stroke-width": 2,
        "stroke-dasharray": "4 5",
      })
    );
    svg.appendChild(
      el(
        "text",
        {
          x: (rowEndX + breakEndX) / 2,
          y: spineY + 30,
          "text-anchor": "middle",
          "font-size": 16,
          "font-weight": 600,
          fill: "#4E5F70",
        },
        "Rows → patients"
      )
    );

    // 5. Distinct Patients -> Eligible Selection Step -> Dot Field
    const boxX = 994;
    const patientsMidX = 760;
    const arrowTipX = boxX - 14;

    svg.appendChild(
      el("path", {
        d: `M ${breakEndX} ${spineY} L ${arrowTipX} ${spineY}`,
        fill: "none",
        stroke: "#0D6B68",
        "stroke-width": 3,
        "stroke-linecap": "round",
        class: "trace-path",
        "stroke-dasharray": "310",
        "stroke-dashoffset": "0",
        style: "--path-len: 310;",
      })
    );
    svg.appendChild(el("circle", { cx: breakEndX, cy: spineY, r: 4.5, fill: "#0D6B68" }));
    // Small chevron arrow pointing into the eligible group
    svg.appendChild(
      el("path", {
        d: `M ${arrowTipX - 9} ${spineY - 6} L ${arrowTipX} ${spineY} L ${arrowTipX - 9} ${spineY + 6}`,
        fill: "none",
        stroke: "#0D6B68",
        "stroke-width": 2.6,
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
      })
    );

    const patientsText = patientsSuppressed
      ? `Withheld (<${minCount})`
      : fmtInt(allPatientsStep.count);
    svg.appendChild(
      el(
        "text",
        {
          x: patientsMidX,
          y: 92,
          "text-anchor": "middle",
          "font-size": patientsSuppressed ? 16 : 24,
          "font-weight": 600,
          fill: patientsSuppressed ? "#A63D2F" : "#10243A",
          style: "font-family:var(--font-serif);font-variant-numeric:tabular-nums;",
        },
        patientsText
      )
    );
    svg.appendChild(
      el(
        "text",
        {
          x: patientsMidX,
          y: 114,
          "text-anchor": "middle",
          "font-size": 15,
          "font-weight": 600,
          fill: "#4E5F70",
        },
        "distinct patients"
      )
    );

    // Explicit narrowing label between 3,539 and the 215 dot grid
    if (!patientsSuppressed && !denomSuppressed && Number(allPatientsStep.count) > 0) {
      const selPct = (Number(denomStep.count) / Number(allPatientsStep.count)) * 100;
      const midSelX = 910;
      svg.appendChild(el("circle", { cx: midSelX, cy: spineY, r: 4, fill: "#0D6B68" }));
      svg.appendChild(
        el(
          "text",
          {
            x: midSelX,
            y: spineY - 14,
            "text-anchor": "middle",
            "font-size": 15,
            "font-weight": 700,
            fill: "#0D6B68",
            style: "font-variant-numeric:tabular-nums;",
          },
          `${fmtPct(selPct)} selected`
        )
      );
      svg.appendChild(
        el(
          "text",
          {
            x: midSelX,
            y: spineY + 28,
            "text-anchor": "middle",
            "font-size": 15.5,
            "font-weight": 600,
            fill: "#4E5F70",
          },
          "diabetes · 18+ at"
        )
      );
      svg.appendChild(
        el(
          "text",
          {
            x: midSelX,
            y: spineY + 51,
            "text-anchor": "middle",
            "font-size": 15.5,
            "font-weight": 600,
            fill: "#4E5F70",
          },
          "first metformin"
        )
      );
    }

    // 6. Right-hand 25-column dot matrix inside frame
    const fieldGroup = el("g", { class: "trace-dots" });
    const boxY = 44;
    const boxW = 432;
    const boxH = 186;

    const hideComplement = !denomSuppressed && !finalSuppressed && denomStep.count - finalStep.count < minCount;
    if (denomSuppressed || finalSuppressed || hideComplement) {
      fieldGroup.appendChild(
        el("rect", {
          x: boxX,
          y: boxY,
          width: boxW,
          height: boxH,
          rx: 10,
          fill: "#F7E9E6",
          stroke: "#DEB1A8",
          "stroke-width": 1.5,
          "stroke-dasharray": "6 5",
        })
      );
      fieldGroup.appendChild(
        el(
          "text",
          {
            x: boxX + boxW / 2,
            y: boxY + boxH / 2 - 6,
            "text-anchor": "middle",
            "font-size": 18,
            "font-weight": 700,
            fill: "#A63D2F",
          },
          hideComplement ? "Small subgroup withheld" : `Cohort withheld (< ${minCount} patients)`
        )
      );
      fieldGroup.appendChild(
        el(
          "text",
          {
            x: boxX + boxW / 2,
            y: boxY + boxH / 2 + 20,
            "text-anchor": "middle",
            "font-size": 15,
            fill: "#4E5F70",
          },
          "Marks, percentages & complements hidden"
        )
      );
    } else {
      const total = Math.max(0, Math.round(Number(denomStep.count)));
      const filled = Math.min(total, Math.max(0, Math.round(Number(finalStep.count))));
      const others = total - filled;
      const pct = total > 0 ? (filled / total) * 100 : 0;

      // Exact label above grid per critique2 (no implied diagnosis date)
      fieldGroup.appendChild(
        el(
          "text",
          {
            x: boxX,
            y: 30,
            "font-size": 16,
            "font-weight": 700,
            fill: "#10243A",
            style: "font-variant-numeric:tabular-nums;",
          },
          `${fmtInt(total)} with diabetes · age 18+ at first metformin`
        )
      );

      fieldGroup.appendChild(
        el("rect", {
          x: boxX,
          y: boxY,
          width: boxW,
          height: boxH,
          rx: 10,
          fill: "#F6F2E9",
          stroke: "#D6CEBE",
          "stroke-width": 1.2,
        })
      );

      const stepX = 14.5;
      const groupGap = 8;
      const totalGridW = (DOT_COLS - 1) * stepX + Math.floor((DOT_COLS - 1) / 5) * groupGap;
      const startX = boxX + (boxW - totalGridW) / 2;

      const isLarge = total > 250;
      const stepY = isLarge ? 10.2 : 16.5;
      const approxRows = Math.max(1, Math.ceil(Math.min(total, MAX_DOT_MARKS) / DOT_COLS));
      const totalGridH = (approxRows - 1) * stepY;
      const startY = boxY + (boxH - totalGridH) / 2;

      const meta = appendGroupedDotGrid(fieldGroup, filled, total, {
        x: startX,
        y: startY,
        stepX,
        stepY,
        groupGap,
        radius: isLarge ? 3.2 : 4.2,
      });

      // Summary with qualifying count, complement and percentage
      fieldGroup.appendChild(
        el(
          "text",
          {
            x: boxX,
            y: 256,
            "font-size": 17,
            "font-weight": 700,
            fill: "#0D6B68",
            style: "font-variant-numeric:tabular-nums;",
          },
          `${fmtInt(filled)} qualifying`
        )
      );
      fieldGroup.appendChild(
        el(
          "text",
          {
            x: boxX + 124,
            y: 256,
            "font-size": 16,
            "font-weight": 500,
            fill: "#4E5F70",
            style: "font-variant-numeric:tabular-nums;",
          },
          `· ${fmtInt(others)} others`
        )
      );
      fieldGroup.appendChild(
        el(
          "text",
          {
            x: boxX + boxW,
            y: 256,
            "text-anchor": "end",
            "font-size": 21,
            "font-weight": 700,
            fill: "#0D6B68",
            style: "font-family:var(--font-serif);font-variant-numeric:tabular-nums;",
          },
          fmtPct(pct)
        )
      );

      fieldGroup.appendChild(
        el(
          "text",
          {
            x: boxX,
            y: 280,
            "font-size": 14.5,
            fill: "#4E5F70",
          },
          meta.scaled
            ? `Scaled to ${meta.renderTotal} marks (1 mark ≈ ${meta.approxPerMark.toFixed(1)} patients) · 25-col grid`
            : "25-column aggregate grid · no individual mapping"
        )
      );
    }

    svg.appendChild(fieldGroup);
    container.appendChild(svg);
  }

  /**
   * Reusable 25-column 5-grouped dot matrix for the Research Cohort detail panel.
   */
  function renderDotMatrix(container, filledCount, totalCount) {
    if (!container) return { scaled: false };
    container.innerHTML = "";
    const total = Math.max(0, Math.round(Number(totalCount || 0)));
    const filled = Math.min(total, Math.max(0, Math.round(Number(filledCount || 0))));
    if (total === 0) {
      renderEmpty(container, "No eligible denominator count available.");
      return { scaled: false };
    }

    const scaled = total > MAX_DOT_MARKS;
    const renderTotal = scaled ? MAX_DOT_MARKS : total;
    const rows = Math.max(1, Math.ceil(renderTotal / DOT_COLS));
    const stepX = 21;
    const stepY = rows > 10 ? 15 : 21;
    const groupGap = 14;
    const padX = 12;
    const padY = 12;
    const gridW = (DOT_COLS - 1) * stepX + Math.floor((DOT_COLS - 1) / 5) * groupGap;
    const gridH = (rows - 1) * stepY;
    const W = gridW + padX * 2;
    const H = gridH + padY * 2;

    const svg = baseSvg(
      W,
      H,
      `Aggregate fraction: ${fmtInt(filled)} qualifying of ${fmtInt(total)} eligible patients${scaled ? ` (scaled to ${MAX_DOT_MARKS} marks)` : ""}.`
    );
    const meta = appendGroupedDotGrid(svg, filled, total, {
      x: padX,
      y: padY,
      stepX,
      stepY,
      groupGap,
      radius: rows > 10 ? 4.4 : 5.8,
    });
    container.appendChild(svg);
    return meta;
  }

  /**
   * Full-population linear strip for Cohort view: shows 215 of 3,539 (6.1%) honestly on true scale.
   */
  function renderPopulationStrip(container, eligibleCount, totalCount, minCount) {
    if (!container) return;
    container.innerHTML = "";

    const totalInvalid = totalCount === null || totalCount === undefined || !Number.isFinite(Number(totalCount));
    const eligInvalid = eligibleCount === null || eligibleCount === undefined || !Number.isFinite(Number(eligibleCount));

    if (totalInvalid || eligInvalid || totalCount - eligibleCount < minCount) {
      renderEmpty(container, `Population breakdown withheld for small or unavailable groups.`);
      return;
    }

    const total = Number(totalCount);
    const elig = Number(eligibleCount);
    const pct = total > 0 ? (elig / total) * 100 : 0;

    const labelRow = document.createElement("div");
    labelRow.style.display = "flex";
    labelRow.style.alignItems = "baseline";
    labelRow.style.justifyContent = "space-between";
    labelRow.style.marginBottom = "8px";
    labelRow.style.fontVariantNumeric = "tabular-nums";

    const left = document.createElement("span");
    left.style.fontSize = "17px";
    left.style.fontWeight = "700";
    left.style.color = "var(--ink)";
    left.textContent = `${fmtInt(elig)} of ${fmtInt(total)} · ${fmtPct(pct)}`;

    const right = document.createElement("span");
    right.style.fontSize = "15px";
    right.style.color = "var(--ink-muted)";
    right.textContent = `${fmtInt(total - elig)} not in eligible group`;

    labelRow.append(left, right);
    container.appendChild(labelRow);

    const W = 720;
    const H = 34;
    const svg = baseSvg(W, H, `${fmtInt(elig)} of ${fmtInt(total)} patients (${fmtPct(pct)})`);
    svg.appendChild(
      el("rect", {
        x: 0,
        y: 3,
        width: W,
        height: 28,
        rx: 5,
        fill: "#E5DEC9",
      })
    );
    if (total > 0 && elig > 0) {
      const segW = Math.max(3, (elig / total) * W);
      svg.appendChild(
        el("rect", {
          x: 0,
          y: 3,
          width: segW,
          height: 28,
          rx: 5,
          fill: "#0D6B68",
        })
      );
    }
    container.appendChild(svg);
  }

  /**
   * Proportional horizontal composition bar for source tables (Pipeline view).
   */
  function renderSourceCompositionBar(container, tables) {
    if (!container) return;
    container.innerHTML = "";
    if (!Array.isArray(tables) || tables.length === 0) return;

    const total = tables.reduce((s, t) => s + Number(t.input || 0), 0);
    if (total <= 0) return;

    const palette = ["#9BAAB7", "#6B8296", "#3E5A74", "#10243A"];
    const sorted = [...tables].sort((a, b) => Number(a.input || 0) - Number(b.input || 0));

    const W = 800;
    const H = 18;
    const svg = baseSvg(
      W,
      H,
      sorted.map((t) => `${titleCase(t.table)} ${fmtPct((Number(t.input) / total) * 100)}`).join(", ")
    );

    let x = 0;
    sorted.forEach((t, idx) => {
      const frac = Number(t.input || 0) / total;
      const segW = Math.max(3, frac * W);
      svg.appendChild(
        el("rect", {
          x,
          y: 1,
          width: Math.max(1, segW - (idx < sorted.length - 1 ? 2 : 0)),
          height: 16,
          rx: 3,
          fill: palette[idx % palette.length],
        })
      );
      x += segW;
    });
    container.appendChild(svg);

    const leg = document.createElement("div");
    leg.className = "comp-legend";
    sorted.forEach((t, idx) => {
      const item = document.createElement("span");
      item.className = "comp-legend-item";
      const sw = document.createElement("span");
      sw.className = "comp-sw";
      sw.style.background = palette[idx % palette.length];
      const txt = document.createElement("span");
      txt.textContent = `${titleCase(t.table)} ${fmtPct((Number(t.input || 0) / total) * 100)}`;
      item.append(sw, txt);
      leg.appendChild(item);
    });
    container.appendChild(leg);
  }

  /**
   * Directly labeled exclusion split bar — color joined strictly to rule action.
   * Rust = rejected, Slate = removed.
   */
  function renderExclusionSplitBar(container, rejections, totalExcluded, rules) {
    if (!container) return;
    container.innerHTML = "";

    const active = (Array.isArray(rejections) ? rejections : []).filter(
      (r) => Number(r.rows || 0) > 0
    );
    const sum = active.reduce((s, r) => s + Number(r.rows || 0), 0);
    const total = Math.max(sum, Number(totalExcluded || 0));

    if (total === 0 || active.length === 0) {
      renderEmpty(container, "Zero rows were excluded across the source tables.");
      return;
    }

    const withAction = active.map((r) => {
      const action = lookupRuleAction(r.reason, rules) || "excluded";
      return {
        reason: r.reason,
        rows: Number(r.rows || 0),
        action,
        color: actionColor(action),
        label: formatRuleName(r.reason),
      };
    });

    const head = document.createElement("div");
    head.className = "quality-callout";
    head.textContent = `${fmtInt(total)} excluded rows`;
    container.appendChild(head);

    const W = 560;
    const H = 36;
    const svg = baseSvg(
      W,
      H,
      `Excluded row breakdown: ${withAction.map((w) => `${fmtInt(w.rows)} ${w.label}`).join(", ")}`
    );
    let x = 0;
    withAction.forEach((w, idx) => {
      const frac = w.rows / total;
      const segW = Math.max(6, frac * W);
      svg.appendChild(
        el("rect", {
          x,
          y: 4,
          width: Math.max(1, segW - (idx < withAction.length - 1 ? 3 : 0)),
          height: 28,
          rx: 5,
          fill: w.color,
        })
      );
      x += segW;
    });
    container.appendChild(svg);

    const legend = document.createElement("div");
    legend.style.marginTop = "14px";
    legend.style.display = "flex";
    legend.style.flexDirection = "column";
    legend.style.gap = "10px";

    withAction.forEach((w) => {
      const row = document.createElement("div");
      row.style.display = "flex";
      row.style.alignItems = "center";
      row.style.justifyContent = "space-between";
      row.style.gap = "12px";
      row.style.fontSize = "16px";
      row.style.fontVariantNumeric = "tabular-nums";

      const left = document.createElement("span");
      left.style.display = "inline-flex";
      left.style.alignItems = "center";
      left.style.gap = "9px";

      const sw = document.createElement("span");
      sw.style.width = "13px";
      sw.style.height = "13px";
      sw.style.borderRadius = "3px";
      sw.style.background = w.color;
      sw.style.flexShrink = "0";

      const name = document.createElement("span");
      name.style.fontWeight = "600";
      name.textContent = w.label;

      const badge = document.createElement("span");
      badge.className = `action-tag action-${w.action === "rejected" || w.action === "removed" ? w.action : "transformed"}`;
      badge.textContent = w.action;

      left.append(sw, name, badge);

      const right = document.createElement("strong");
      right.textContent = `${fmtInt(w.rows)} (${fmtPct((w.rows / total) * 100)})`;

      row.append(left, right);
      legend.appendChild(row);
    });

    container.appendChild(legend);
  }

  /**
   * Neutral horizontal bar chart for "Rows with no blank fields" (Data Quality).
   */
  function renderNoBlanksChart(container, completeness) {
    if (!container) return;
    if (!Array.isArray(completeness) || completeness.length === 0) {
      renderEmpty(container, "No-blank-field counts are unavailable for this run.");
      return;
    }

    const W = 680;
    const padL = 132;
    const padR = 218;
    const padT = 6;
    const rowH = 50;
    const barH = 18;
    const plotW = W - padL - padR;
    const H = padT + completeness.length * rowH + 28;

    const svg = baseSvg(W, H, "Accepted rows with no blank fields by table");

    [0, 50, 100].forEach((tick) => {
      const gx = padL + (plotW * tick) / 100;
      svg.appendChild(
        el("line", {
          x1: gx,
          y1: padT,
          x2: gx,
          y2: H - 28,
          stroke: "#D6CEBE",
          "stroke-width": 1,
          "stroke-dasharray": tick === 50 ? "3 3" : "none",
        })
      );
      svg.appendChild(
        el(
          "text",
          {
            x: gx,
            y: H - 6,
            "text-anchor": tick === 0 ? "start" : tick === 100 ? "end" : "middle",
            "font-size": 16,
            fill: "#4E5F70",
            style: "font-variant-numeric:tabular-nums;",
          },
          `${tick}%`
        )
      );
    });

    completeness.forEach((c, idx) => {
      const y = padT + idx * rowH;
      const pct =
        c.completeness_pct !== null &&
        c.completeness_pct !== undefined &&
        Number.isFinite(Number(c.completeness_pct))
          ? Math.max(0, Math.min(100, Number(c.completeness_pct)))
          : null;

      svg.appendChild(
        el(
          "text",
          {
            x: padL - 14,
            y: y + 15,
            "text-anchor": "end",
            "font-size": 16,
            "font-weight": 700,
            fill: "#10243A",
          },
          titleCase(c.table)
        )
      );

      svg.appendChild(
        el("rect", {
          x: padL,
          y,
          width: plotW,
          height: barH,
          rx: 4,
          fill: "#ECE6D8",
        })
      );

      if (pct !== null && pct > 0) {
        svg.appendChild(
          el("rect", {
            x: padL,
            y,
            width: Math.max(4, (pct / 100) * plotW),
            height: barH,
            rx: 4,
            fill: "#4F6477",
          })
        );
      }

      svg.appendChild(
        el(
          "text",
          {
            x: padL + plotW + 14,
            y: y + 14,
            "font-size": 16.5,
            "font-weight": 700,
            fill: "#10243A",
            style: "font-variant-numeric:tabular-nums;",
          },
          pct !== null ? fmtPct(pct) : "N/A"
        )
      );
      svg.appendChild(
        el(
          "text",
          {
            x: padL + plotW + 14,
            y: y + 37,
            "font-size": 16,
            fill: "#4E5F70",
            style: "font-variant-numeric:tabular-nums;",
          },
          `${fmtInt(c.complete_rows)} / ${fmtInt(c.rows)}`
        )
      );
    });

    container.innerHTML = "";
    container.appendChild(svg);
  }

  /**
   * Compact visible horizontal bar chart for exact duplicates removed per table.
   */
  function renderDuplicatesChart(container, duplicates) {
    if (!container) return;
    container.innerHTML = "";
    if (!Array.isArray(duplicates) || duplicates.length === 0) {
      renderEmpty(container, "Duplicate removal counts are unavailable.");
      return;
    }

    const totalDup = duplicates.reduce((s, d) => s + Number(d.rows || 0), 0);
    const maxVal = Math.max(1, ...duplicates.map((d) => Number(d.rows || 0)));

    const headline = document.createElement("div");
    headline.className = "quality-callout";
    headline.textContent =
      totalDup === 0
        ? `0 exact duplicates removed across ${duplicates.length} tables.`
        : `${fmtInt(totalDup)} exact duplicates removed`;
    container.appendChild(headline);

    const W = 680;
    const padL = 132;
    const padR = 165;
    const padT = 4;
    const rowH = 34;
    const barH = 16;
    const plotW = W - padL - padR;
    const H = padT + duplicates.length * rowH + 6;

    const svg = baseSvg(W, H, `Exact duplicates removed by table: total ${fmtInt(totalDup)}`);

    duplicates.forEach((d, idx) => {
      const y = padT + idx * rowH;
      const rows = Number(d.rows || 0);

      svg.appendChild(
        el(
          "text",
          {
            x: padL - 14,
            y: y + 14,
            "text-anchor": "end",
            "font-size": 16,
            "font-weight": 650,
            fill: "#10243A",
          },
          titleCase(d.table)
        )
      );

      svg.appendChild(
        el("rect", {
          x: padL,
          y,
          width: plotW,
          height: barH,
          rx: 4,
          fill: "#ECE6D8",
        })
      );

      if (rows > 0) {
        svg.appendChild(
          el("rect", {
            x: padL,
            y,
            width: Math.max(5, (rows / maxVal) * plotW),
            height: barH,
            rx: 4,
            fill: "#4F6477", // Slate = removed duplicate
          })
        );
      }

      svg.appendChild(
        el(
          "text",
          {
            x: padL + plotW + 14,
            y: y + 14,
            "font-size": 15.5,
            "font-weight": rows > 0 ? 700 : 500,
            fill: rows > 0 ? "#10243A" : "#4E5F70",
            style: "font-variant-numeric:tabular-nums;",
          },
          rows > 0 ? `${fmtInt(rows)} removed` : "0"
        )
      );
    });

    container.appendChild(svg);
  }

  /**
   * Visible before/after paired horizontal bar chart for HbA1c units.
   */
  function renderHbA1cChart(container, unitRows) {
    if (!container) return;
    container.innerHTML = "";
    if (!Array.isArray(unitRows) || unitRows.length === 0) {
      renderEmpty(container, "HbA1c unit counts are unavailable.");
      return;
    }

    const maxVal = Math.max(1, ...unitRows.map((u) => Math.max(u.before, u.after)));
    const W = 740;
    const padL = 70;
    const padR = 165;
    const padT = 4;
    const groupH = 56;
    const plotW = W - padL - padR;
    const H = padT + unitRows.length * groupH + 4;

    const svg = baseSvg(W, H, "HbA1c rows before and after cleaning by unit");

    unitRows.forEach((u, idx) => {
      const y = padT + idx * groupH;

      svg.appendChild(
        el(
          "text",
          {
            x: padL - 14,
            y: y + 29,
            "text-anchor": "end",
            "font-size": 16,
            "font-weight": 700,
            fill: "#10243A",
            style: "font-family:var(--font-mono);",
          },
          u.unit
        )
      );

      // Before bar
      svg.appendChild(
        el("rect", { x: padL, y: y + 4, width: plotW, height: 18, rx: 3, fill: "#ECE6D8" })
      );
      if (u.before > 0) {
        svg.appendChild(
          el("rect", {
            x: padL,
            y: y + 4,
            width: Math.max(4, (u.before / maxVal) * plotW),
            height: 18,
            rx: 3,
            fill: "#9BAAB7",
          })
        );
      }
      svg.appendChild(
        el(
          "text",
          {
            x: padL + plotW + 12,
            y: y + 18,
            "font-size": 15,
            "font-weight": 600,
            fill: "#4E5F70",
            style: "font-variant-numeric:tabular-nums;",
          },
          `${fmtInt(u.before)} input`
        )
      );

      // After bar
      svg.appendChild(
        el("rect", { x: padL, y: y + 28, width: plotW, height: 18, rx: 3, fill: "#ECE6D8" })
      );
      if (u.after > 0) {
        svg.appendChild(
          el("rect", {
            x: padL,
            y: y + 28,
            width: Math.max(4, (u.after / maxVal) * plotW),
            height: 18,
            rx: 3,
            fill: "#0D6B68",
          })
        );
      }
      svg.appendChild(
        el(
          "text",
          {
            x: padL + plotW + 12,
            y: y + 42,
            "font-size": 15,
            "font-weight": 700,
            fill: "#0D6B68",
            style: "font-variant-numeric:tabular-nums;",
          },
          `${fmtInt(u.after)} accepted`
        )
      );
    });

    container.appendChild(svg);
  }

  /**
   * Splits unit normalization changes into "Mapped to Missing" vs "Other unit changes"
   * so viewers do not assume every unit change rescaled a number.
   */
  function renderConversionSplitAndTable(splitContainer, tableContainer, rows) {
    if (!splitContainer || !tableContainer) return;
    splitContainer.innerHTML = "";
    tableContainer.innerHTML = "";

    const list = Array.isArray(rows) ? rows : [];
    if (list.length === 0) {
      tableContainer.innerHTML = `<div class="not-measured-box">Per-unit conversion breakdown is unavailable for this run.</div>`;
      return;
    }

    const toMissing = list.filter((r) => String(r.target_unit || "Missing") === "Missing");
    const otherChanges = list.filter((r) => String(r.target_unit || "Missing") !== "Missing");

    const sumMissing = toMissing.reduce((s, r) => s + Number(r.rows || 0), 0);
    const sumOther = otherChanges.reduce((s, r) => s + Number(r.rows || 0), 0);
    const total = sumMissing + sumOther;

    if (total > 0) {
      const W = 740;
      const H = 30;
      const svg = baseSvg(
        W,
        H,
        `${fmtInt(sumMissing)} mapped to Missing and ${fmtInt(sumOther)} other unit changes`
      );
      const missW = sumMissing > 0 ? Math.max(8, (sumMissing / total) * W) : 0;
      const othW = sumOther > 0 ? Math.max(8, W - missW) : 0;

      if (missW > 0) {
        svg.appendChild(
          el("rect", {
            x: 0,
            y: 3,
            width: Math.max(1, missW - (othW > 0 ? 3 : 0)),
            height: 24,
            rx: 4,
            fill: "#4F6477",
          })
        );
      }
      if (othW > 0) {
        svg.appendChild(
          el("rect", {
            x: missW,
            y: 3,
            width: Math.max(1, othW),
            height: 24,
            rx: 4,
            fill: "#0D6B68",
          })
        );
      }
      splitContainer.appendChild(svg);

      const leg = document.createElement("div");
      leg.className = "conv-split-legend";
      leg.innerHTML = `
        <span class="conv-split-item"><span class="comp-sw" style="background:#4F6477"></span><strong>${fmtInt(sumMissing)}</strong> mapped to Missing (${fmtPct((sumMissing / total) * 100)})</span>
        <span class="conv-split-item"><span class="comp-sw" style="background:#0D6B68"></span><strong>${fmtInt(sumOther)}</strong> other unit changes (${fmtPct((sumOther / total) * 100)})</span>
      `;
      splitContainer.appendChild(leg);
    }

    const sorted = [...list].sort((a, b) => Number(b.rows || 0) - Number(a.rows || 0));
    const maxVal = Math.max(1, ...sorted.map((r) => Number(r.rows || 0)));

    const table = document.createElement("table");
    table.className = "atlas-table conv-table-compact";
    table.innerHTML =
      '<thead><tr><th>Conversion</th><th>Kind</th><th class="vol-col-head">Rows</th><th class="num">Count</th></tr></thead>';
    const tbody = document.createElement("tbody");

    sorted.forEach((r) => {
      const src = String(r.source_unit || "Missing");
      const tgt = String(r.target_unit || "Missing");
      const isToMissing = tgt === "Missing";
      const srcLabel = src === "null" ? 'literal "null"' : src;

      const tr = document.createElement("tr");

      const tdConv = document.createElement("td");
      tdConv.className = "mono";
      tdConv.textContent = `${srcLabel} → ${tgt}`;

      const tdKind = document.createElement("td");
      tdKind.className = "conv-group-label";
      tdKind.textContent = isToMissing ? "Removed to Missing" : "Unit standardized";

      const tdBar = document.createElement("td");
      const track = document.createElement("div");
      track.className = "vol-track-shared";
      const fill = document.createElement("div");
      fill.className = "vol-fill-shared";
      fill.style.background = isToMissing ? "#4F6477" : "#0D6B68";
      fill.style.width = `${Math.max(2, (Number(r.rows || 0) / maxVal) * 100)}%`;
      track.appendChild(fill);
      tdBar.appendChild(track);

      const tdVal = document.createElement("td");
      tdVal.className = "num";
      tdVal.style.fontWeight = "600";
      tdVal.textContent = fmtInt(r.rows);

      tr.append(tdConv, tdKind, tdBar, tdVal);
      tbody.appendChild(tr);
    });

    table.appendChild(tbody);
    tableContainer.appendChild(table);
  }

  global.AtlasFormat = {
    formatRuleName,
    formatReasonShort,
    lookupRuleAction,
    actionColor,
  };

  global.AtlasCharts = {
    renderHeroFlowIllustration,
    renderDotMatrix,
    renderPopulationStrip,
    renderSourceCompositionBar,
    renderExclusionSplitBar,
    renderNoBlanksChart,
    renderDuplicatesChart,
    renderHbA1cChart,
    renderConversionSplitAndTable,
  };
})(window);

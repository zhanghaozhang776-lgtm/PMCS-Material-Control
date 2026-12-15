(() => {
  const PMCS = (window.PMCS = window.PMCS || {});
  const {
    state,
    ICONS,
    LOC_NAMES,
    $,
    esc,
    fmt,
    api,
    toast,
    hasPerm,
    setCrumbs,
  } = PMCS;

  const { Chip } = PMCS.ui;

  let _dashPrevLoc = null;
  let _dashPrevKpis = {};

  function isReducedMotion() {
    if (PMCS.motion && typeof PMCS.motion.prefersReducedMotion === "function") {
      return PMCS.motion.prefersReducedMotion();
    }
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  function renderDonutCard(rows) {
    const list = (rows || []).slice(0, 6);
    const palette = [
      "var(--a-blue)",
      "var(--a-lime)",
      "var(--a-purple)",
      "var(--a-pink)",
      "var(--a-amber)",
      "#06b6d4",
    ];
    const total = list.reduce((s, r) => s + Number(r.sku_cnt || 0), 0);
    const totalQty = list.reduce((s, r) => s + Number(r.total_qty || 0), 0);
    const cx = 74;
    const cy = 74;
    const rad = 52;
    const circ = 2 * Math.PI * rad;
    const reduced = isReducedMotion();
    let acc = 0;

    const arcs = list
      .map((r, i) => {
        const val = Number(r.sku_cnt || 0);
        const frac = total > 0 ? val / total : 0;
        const dash = frac * circ;
        const gap = Math.max(0, circ - dash);
        const offset = -acc * circ;
        acc += frac;
        const col = palette[i % palette.length];
        const tip = `${r.project_code || "未命名"}：${fmt(val)} 种 SKU · 剩余预留 ${fmt(r.total_qty)}`;
        const initDash = reduced ? `${dash.toFixed(2)} ${gap.toFixed(2)}` : `0 ${circ.toFixed(2)}`;
        return `<circle class="bui-donut-arc" data-donut-idx="${i}" data-dash="${dash.toFixed(2)}" data-circ="${circ.toFixed(2)}" cx="${cx}" cy="${cy}" r="${rad}" fill="none" stroke="${col}" stroke-width="18"
          stroke-dasharray="${initDash}"
          stroke-dashoffset="${offset.toFixed(2)}"
          transform="rotate(-90 ${cx} ${cy})"
          data-tip="${esc(tip)}" style="cursor:pointer;transition:opacity 150ms ease,filter 150ms ease,stroke-width 150ms ease;" />`;
      })
      .join("");

    return `
      <div class="pn" data-chart-donut>
        <div class="pn-h">
          <span class="pn-t">项目预留分布</span>
          <span class="pn-pill">总剩余 ${fmt(totalQty)} 件</span>
        </div>
        <div class="pn-v">${fmt(total)} <span class="muted" style="font-size:13px;font-weight:500;">条预留 SKU</span></div>
        ${
          list.length
            ? `<div style="display:flex;align-items:center;gap:18px;flex-wrap:wrap;">
                 <svg width="148" height="148" viewBox="0 0 148 148" style="flex:none;overflow:visible;">
                   <circle cx="${cx}" cy="${cy}" r="${rad}" fill="none" stroke="var(--a-line)" stroke-width="18"/>
                   ${arcs}
                   <text x="${cx}" y="${cy - 4}" text-anchor="middle" fill="var(--a-text-1)" font-size="18" font-weight="700" class="tabular-nums">${fmt(total)}</text>
                   <text x="${cx}" y="${cy + 14}" text-anchor="middle" fill="var(--a-text-3)" font-size="11">在管SKU</text>
                 </svg>
                 <div class="donut-legend" style="flex:1;min-width:190px;margin-top:0;">
                   ${list
                     .map(
                       (r, i) => `
                     <div class="donut-lg-item" data-donut-idx="${i}" data-tip="${esc(r.project_code)}：${fmt(r.sku_cnt)} SKU · 剩余 ${fmt(r.total_qty)}" style="cursor:pointer;transition:opacity 150ms ease;">
                       <span class="donut-lg-left">
                         <i class="dt" style="background:${palette[i % palette.length]};"></i>
                         <span>${esc(r.project_code || "-")}</span>
                       </span>
                       <b>${fmt(r.sku_cnt)} <span class="muted" style="font-weight:400;font-size:11px;">(${fmt(r.total_qty)})</span></b>
                     </div>`
                     )
                     .join("")}
                 </div>
               </div>`
            : `<div class="muted" style="padding:26px 0;text-align:center;font-size:13px;">当前库位暂无活跃项目预留</div>`
        }
      </div>`;
  }

  function renderMonthlyTrendCard(rows) {
    const list = (rows || []).slice(-8);
    const maxVal = Math.max(1, ...list.map((r) => Number(r.total_cnt || 0)));
    const w = 480;
    const h = 152;
    const padL = 28;
    const padR = 12;
    const padT = 14;
    const padB = 26;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const step = list.length ? plotW / list.length : plotW;
    const barW = Math.min(28, Math.max(12, step * 0.48));

    const gridLines = [0, 0.5, 1]
      .map((f) => {
        const y = padT + plotH * (1 - f);
        const val = Math.round(maxVal * f);
        return `
          <line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="var(--a-line)" stroke-dasharray="3 3" />
          <text x="${padL - 5}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="var(--a-text-3)" font-size="10">${val}</text>`;
      })
      .join("");

    const bars = list
      .map((r, i) => {
        const tot = Number(r.total_cnt || 0);
        const posted = Number(r.posted_cnt || 0);
        const cx = padL + step * i + step / 2;
        const totH = Math.max(2, (tot / maxVal) * plotH);
        const postH = Math.max(0, (posted / maxVal) * plotH);
        const yTot = padT + plotH - totH;
        const yPost = padT + plotH - postH;
        const lbl = (r.ym || "").slice(2);
        const tip = `${r.ym}：总领料 ${tot} 条，已过账 ${posted} 条（1001:${r.loc_1001 || 0} / 1004:${r.loc_1004 || 0}）`;
        return `
          <g class="bui-trend-group" data-trend-idx="${i}" data-tip="${esc(tip)}" style="cursor:pointer;transition:opacity 150ms ease,filter 150ms ease;">
            <rect class="bui-trend-bar" data-bar-idx="${i}" x="${(cx - barW / 2).toFixed(1)}" y="${yTot.toFixed(1)}" width="${barW.toFixed(1)}" height="${totH.toFixed(1)}" rx="5" fill="var(--a-blue-soft)" style="transform-box:fill-box;transform-origin:center bottom;" />
            <rect class="bui-trend-bar" data-bar-idx="${i}" x="${(cx - barW / 2).toFixed(1)}" y="${yPost.toFixed(1)}" width="${barW.toFixed(1)}" height="${postH.toFixed(1)}" rx="5" fill="var(--a-blue)" style="transform-box:fill-box;transform-origin:center bottom;" />
            <text x="${cx.toFixed(1)}" y="${h - 7}" text-anchor="middle" fill="var(--a-text-2)" font-size="10.5">${esc(lbl)}</text>
          </g>`;
      })
      .join("");

    const totalSum = list.reduce((s, r) => s + Number(r.total_cnt || 0), 0);
    const postedSum = list.reduce((s, r) => s + Number(r.posted_cnt || 0), 0);

    return `
      <div class="pn" data-chart-trend>
        <div class="pn-h">
          <span class="pn-t">月度 SAP 领料趋势</span>
          <span class="pn-pill">近 ${list.length} 月 · 已过账 ${totalSum ? Math.round((postedSum / totalSum) * 100) : 0}%</span>
        </div>
        <div class="pn-v">${fmt(totalSum)} <span class="muted" style="font-size:13px;font-weight:500;">条领料单（深蓝为已过账）</span></div>
        ${
          list.length
            ? `<svg class="chart" viewBox="0 0 ${w} ${h}" style="height:152px;">
                 ${gridLines}
                 ${bars}
               </svg>`
            : `<div class="muted" style="padding:26px 0;text-align:center;font-size:13px;">暂无月度领料历史</div>`
        }
      </div>`;
  }

  function renderPoDistCard(rows) {
    const list = (rows || []).slice(0, 6);
    const maxCnt = Math.max(1, ...list.map((r) => Number(r.row_cnt || 0)));
    const totalQty = list.reduce((s, r) => s + Number(r.total_qty || 0), 0);
    return `
      <div class="pn" data-chart-hbars>
        <div class="pn-h">
          <span class="pn-t">各项目采购在途分布</span>
          <span class="pn-pill">在途总量 ${fmt(totalQty)}</span>
        </div>
        ${
          list.length
            ? `<div class="bars-list" style="margin-top:10px;">
                 ${list
                   .map((r, idx) => {
                     const pct = Math.max(8, Math.round((Number(r.row_cnt || 0) / maxCnt) * 100));
                     return `
                       <div class="bar-row" data-tip="${esc(r.project_code)}：${fmt(r.row_cnt)} 条采购单，在途总数 ${fmt(r.total_qty)}" style="transition:opacity 150ms ease;">
                         <div class="bg">
                           <i class="bui-hbar-fill" data-hbar-idx="${idx}" style="width:${pct}%;transform-origin:left center;transition:filter 150ms ease,opacity 150ms ease;"></i>
                           <span>
                             <em class="bar-badge">${idx + 1}</em>
                             <b>${esc(r.project_code || "-")}</b>
                             <small class="muted" style="margin-left:auto;">在途 ${fmt(r.total_qty)}</small>
                           </span>
                         </div>
                         <span class="pc">${fmt(r.row_cnt)} 条</span>
                       </div>`;
                   })
                   .join("")}
               </div>`
            : `<div class="muted" style="padding:26px 0;text-align:center;font-size:13px;">暂无在途采购单据</div>`
        }
      </div>`;
  }

  function renderUnpostedUserCard(rows) {
    const list = (rows || []).slice(0, 6);
    const maxCnt = Math.max(1, ...list.map((r) => Number(r.cnt || 0)));
    const totalCnt = list.reduce((s, r) => s + Number(r.cnt || 0), 0);
    return `
      <div class="pn" data-chart-hbars>
        <div class="pn-h">
          <span class="pn-t">未过账卡单责任人排行</span>
          <span class="pn-pill">Top ${list.length} · 共 ${fmt(totalCnt)} 单</span>
        </div>
        ${
          list.length
            ? `<div class="bars-list" style="margin-top:10px;">
                 ${list
                   .map((r, idx) => {
                     const pct = Math.max(8, Math.round((Number(r.cnt || 0) / maxCnt) * 100));
                     return `
                       <div class="bar-row" data-tip="${esc(r.applicant_name)}：${r.cnt} 条未过账卡单，累计 ${fmt(r.total_qty)} 件" style="transition:opacity 150ms ease;">
                         <div class="bg">
                           <i class="bui-hbar-fill" data-hbar-idx="${idx}" style="width:${pct}%;background:var(--a-pink-soft);transform-origin:left center;transition:filter 150ms ease,opacity 150ms ease;"></i>
                           <span>
                             <em class="bar-badge">${idx + 1}</em>
                             <b>${esc(r.applicant_name || "未填写")}</b>
                             <small class="muted" style="margin-left:auto;">数量 ${fmt(r.total_qty)}</small>
                           </span>
                         </div>
                         <span class="pc" style="color:var(--a-pink-text);">${fmt(r.cnt)} 单</span>
                       </div>`;
                   })
                   .join("")}
               </div>`
            : `<div class="muted" style="padding:26px 0;text-align:center;font-size:13px;">当前无未过账卡单，状态良好</div>`
        }
      </div>`;
  }

  function renderKpiCard({ kpiKey, href, icon, title, rawValue, sub, chipHtml = "" }) {
    const val = Number(rawValue || 0);
    const inner = `
      <div class="kpi-ic">${icon}</div>
      <div class="kpi-k">${esc(title)}</div>
      <div class="kpi-v tabular-nums"><span data-kpi-key="${esc(kpiKey)}" data-kpi-val="${val}">${esc(fmt(val))}</span>${chipHtml}</div>
      <div class="kpi-s">${esc(sub)}</div>`;
    if (href) {
      return `<a class="stat-card" href="${esc(href)}">${inner}</a>`;
    }
    return `<div class="stat-card">${inner}</div>`;
  }

  function animateDashboardKpis(main, isSameLocRefresh) {
    const reduced = isReducedMotion();
    const els = main.querySelectorAll("[data-kpi-key]");
    els.forEach((el) => {
      const key = el.dataset.kpiKey;
      const target = Number(el.dataset.kpiVal || 0);
      const prev = isSameLocRefresh ? _dashPrevKpis[key] : undefined;
      _dashPrevKpis[key] = target;

      if (reduced) {
        el.dataset.prevVal = String(target);
        el.textContent = fmt(target);
        return;
      }

      if (isSameLocRefresh && typeof prev === "number" && prev === target) {
        el.dataset.prevVal = String(target);
        el.textContent = fmt(target);
        return;
      }

      const fromVal = isSameLocRefresh && typeof prev === "number" ? prev : 0;
      if (isSameLocRefresh && typeof prev === "number") {
        el.dataset.prevVal = String(prev);
      } else if (target === 0) {
        el.dataset.prevVal = "0";
        el.textContent = fmt(0);
        return;
      }

      if (PMCS.motion && typeof PMCS.motion.countUp === "function") {
        PMCS.motion.countUp(el, target, { duration: 320, formatter: fmt, fromVal });
      } else {
        el.textContent = fmt(target);
      }
    });
  }

  function animateDashboardCharts(main) {
    const reduced = isReducedMotion();

    // 1. Donut sweep + hover highlight
    const donutCard = main.querySelector("[data-chart-donut]");
    if (donutCard) {
      const arcs = Array.from(donutCard.querySelectorAll(".bui-donut-arc"));
      const legends = Array.from(donutCard.querySelectorAll(".donut-lg-item[data-donut-idx]"));

      if (!reduced) {
        arcs.forEach((arc) => {
          const dash = Number(arc.dataset.dash || 0);
          const circ = Number(arc.dataset.circ || 0);
          const gap = Math.max(0, circ - dash);
          const idx = Number(arc.dataset.donutIdx || 0);
          if (typeof arc.animate === "function") {
            const anim = arc.animate(
              [
                { strokeDasharray: `0px ${circ.toFixed(2)}px` },
                { strokeDasharray: `${dash.toFixed(2)}px ${gap.toFixed(2)}px` },
              ],
              {
                duration: 650,
                delay: idx * 70,
                easing: "cubic-bezier(0.22, 1, 0.36, 1)",
                fill: "both",
              }
            );
            anim.onfinish = () => {
              arc.setAttribute("stroke-dasharray", `${dash.toFixed(2)} ${gap.toFixed(2)}`);
              try { anim.cancel(); } catch (_) {}
            };
          } else {
            arc.setAttribute("stroke-dasharray", `${dash.toFixed(2)} ${gap.toFixed(2)}`);
          }
        });
      }

      const highlightArc = (idxStr) => {
        arcs.forEach((a) => {
          const active = a.dataset.donutIdx === idxStr;
          a.style.opacity = active ? "1" : "0.38";
          a.style.filter = active ? "brightness(1.08)" : "";
          a.style.strokeWidth = active ? "20.5" : "18";
        });
        legends.forEach((lg) => {
          lg.style.opacity = lg.dataset.donutIdx === idxStr ? "1" : "0.52";
        });
      };
      const resetArcs = () => {
        arcs.forEach((a) => {
          a.style.opacity = "1";
          a.style.filter = "";
          a.style.strokeWidth = "18";
        });
        legends.forEach((lg) => {
          lg.style.opacity = "1";
        });
      };
      arcs.forEach((a) => {
        a.addEventListener("mouseenter", () => highlightArc(a.dataset.donutIdx));
        a.addEventListener("mouseleave", resetArcs);
      });
      legends.forEach((lg) => {
        lg.addEventListener("mouseenter", () => highlightArc(lg.dataset.donutIdx));
        lg.addEventListener("mouseleave", resetArcs);
      });
    }

    // 2. Trend Bars scaleY from bottom baseline + hover highlight
    const trendCard = main.querySelector("[data-chart-trend]");
    if (trendCard) {
      const groups = Array.from(trendCard.querySelectorAll(".bui-trend-group"));
      const bars = Array.from(trendCard.querySelectorAll(".bui-trend-bar"));
      if (!reduced) {
        bars.forEach((bar) => {
          if (Number(bar.getAttribute("height") || 0) <= 0) return;
          const idx = Number(bar.dataset.barIdx || 0);
          if (typeof bar.animate === "function") {
            const anim = bar.animate(
              [
                { transform: "scaleY(0)", opacity: 0.4 },
                { transform: "scaleY(1)", opacity: 1 },
              ],
              {
                duration: 360,
                delay: idx * 24,
                easing: "cubic-bezier(0.22, 1, 0.36, 1)",
                fill: "both",
              }
            );
            anim.onfinish = () => {
              try { anim.cancel(); } catch (_) {}
            };
          }
        });
      }
      groups.forEach((g) => {
        g.addEventListener("mouseenter", () => {
          groups.forEach((other) => {
            const on = other === g;
            other.style.opacity = on ? "1" : "0.45";
            other.style.filter = on ? "brightness(1.08)" : "";
          });
        });
        g.addEventListener("mouseleave", () => {
          groups.forEach((other) => {
            other.style.opacity = "1";
            other.style.filter = "";
          });
        });
      });
    }

    // 3. Horizontal Bars scaleX + hover highlight
    main.querySelectorAll("[data-chart-hbars]").forEach((card) => {
      const rows = Array.from(card.querySelectorAll(".bar-row"));
      const fills = Array.from(card.querySelectorAll(".bui-hbar-fill"));
      if (!reduced) {
        fills.forEach((fill) => {
          const idx = Number(fill.dataset.hbarIdx || 0);
          if (typeof fill.animate === "function") {
            const anim = fill.animate(
              [
                { transform: "scaleX(0)" },
                { transform: "scaleX(1)" },
              ],
              {
                duration: 450,
                delay: idx * 35,
                easing: "cubic-bezier(0.22, 1, 0.36, 1)",
                fill: "both",
              }
            );
            anim.onfinish = () => {
              try { anim.cancel(); } catch (_) {}
            };
          }
        });
      }
      rows.forEach((row) => {
        row.addEventListener("mouseenter", () => {
          rows.forEach((other) => {
            const on = other === row;
            other.style.opacity = on ? "1" : "0.62";
            const bar = other.querySelector(".bui-hbar-fill");
            if (bar) bar.style.filter = on ? "brightness(0.95)" : "";
          });
        });
        row.addEventListener("mouseleave", () => {
          rows.forEach((other) => {
            other.style.opacity = "1";
            const bar = other.querySelector(".bui-hbar-fill");
            if (bar) bar.style.filter = "";
          });
        });
      });
    });
  }

  function approvalChipColor(status) {
    const s = String(status || "");
    if (s.includes("批准") || s.includes("同意")) return "lime";
    if (s.includes("拒绝") || s.includes("退回")) return "rose";
    if (s.includes("审批")) return "yellow";
    return "neutral";
  }

  async function renderDashboard() {
    setCrumbs("概览看板", "日常业务");
    const main = $("#main");
    if (!main) return;

    const isSameLocRefresh = !!main.querySelector("[data-dash-hydrated]") && _dashPrevLoc === state.storageLoc;
    main.dataset.manualEnter = "1";
    main.classList.remove("bui-view-in");

    if (!isSameLocRefresh) {
      _dashPrevKpis = {};
      main.innerHTML = `
        <div class="page-head">
          <div>
            <h1 class="page-title">概览看板</h1>
            <p class="page-sub">正在加载 ${esc(LOC_NAMES[state.storageLoc] || state.storageLoc)} 运行指标…</p>
          </div>
        </div>
        <div class="kpis">${Array(4).fill('<div class="bui-skeleton" style="height:124px;"></div>').join("")}</div>`;
    } else {
      const refBtnPre = $("#dash-refresh");
      if (refBtnPre) refBtnPre.disabled = true;
    }

    const d = await api(`/api/dashboard/summary?storage_loc=${encodeURIComponent(state.storageLoc)}`);
    if (state.route !== "dashboard" || !main.isConnected) return;

    if (d.kpi) state.kpi = d.kpi;
    if (Array.isArray(d.projects) && d.projects.length) state.projects = d.projects;
    if (Array.isArray(d.reserved_projects)) state.reservedProjects = d.reserved_projects;
    if (d.sap_defaults) state.sapDefaults = Object.assign({}, state.sapDefaults, d.sap_defaults);
    if (PMCS.renderNav) PMCS.renderNav();
    if (PMCS.syncTopbarBell) PMCS.syncTopbarBell();

    const kpi = d.kpi || {};
    const totalPick = Number(kpi.total_picking_count || 0);
    const postedPick = Number(kpi.posted_picking_count || 0);
    const postedRate = totalPick > 0 ? Math.round((postedPick / totalPick) * 100) : 0;

    const unpostedHref = hasPerm("unposted")
      ? "#unposted"
      : hasPerm("sap-picking")
      ? "#sap-picking"
      : "";
    const resvHref = hasPerm("reservations")
      ? "#reservations"
      : hasPerm("inventory")
      ? "#inventory"
      : "";
    const invHref = hasPerm("inventory") ? "#inventory" : "";
    const opsHref =
      hasPerm("borrows") && Number(kpi.pending_borrow || 0) > 0
        ? "#borrows"
        : hasPerm("audit") && Number(kpi.open_variance || 0) > 0
        ? "#audit"
        : hasPerm("sap-picking")
        ? "#sap-picking"
        : invHref;

    const recentUnposted = d.recent_unposted || [];
    const dataHealth = d.data_health || null;
    const staleSources = (dataHealth?.sources || []).filter((s) => s.is_stale);
    const fmtStaleAge = (s) => {
      if (s.hours_ago === null || s.hours_ago === undefined) return "从未同步";
      const h = Number(s.hours_ago);
      if (h >= 48) return `已 ${(h / 24).toFixed(1)} 天未刷新`;
      return `已 ${Math.round(h)} 小时未刷新`;
    };
    const staleBannerHtml = staleSources.length
      ? `<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:10px 14px;margin-bottom:14px;border-radius:var(--radius-xl);background:var(--color-status-yellow-bg);border:1px solid rgba(217,119,6,0.32);color:var(--color-status-yellow-fg);font-size:12.5px;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <b>数据源过期提醒：</b>
            <span>${staleSources.map((s) => `《${esc(s.label)}》${esc(fmtStaleAge(s))}${s.ingested_at ? `（最近：${esc(s.ingested_at.slice(0, 16))}）` : ""}`).join("；")}</span>
          </div>
          ${hasPerm("sync") ? `<a class="btn btn-xs btn-tonal" href="#sync" style="white-space:nowrap;">前往数据同步</a>` : ""}
        </div>`
      : "";

    main.innerHTML = `
      <div class="page-head" data-dash-hydrated="1">
        <div>
          <h1 class="page-title">概览看板</h1>
          <p class="page-sub">当前库位：<b>${esc(LOC_NAMES[state.storageLoc] || state.storageLoc)}</b> · 物料主数据 ${fmt(kpi.material_count)} 种 · SAP 领料过账率 ${postedRate}%</p>
        </div>
        <div class="page-actions">
          ${hasPerm("picking") ? `<button type="button" class="btn btn-primary" id="dash-new-pick">${ICONS.plus}<span>发起领料单</span></button>` : ""}
          <button type="button" class="btn" id="dash-refresh">${ICONS.refresh}<span>刷新看板</span></button>
        </div>
      </div>
      ${staleBannerHtml}

      <div class="kpis">
        ${renderKpiCard({
          kpiKey: "in_stock_sku",
          href: invHref,
          icon: ICONS.inventory,
          title: `在库物料 SKU (${state.storageLoc})`,
          rawValue: kpi.in_stock_sku,
          sub: `全库在库 ${fmt(kpi.all_in_stock_sku)} 种 · 主数据 ${fmt(kpi.material_count)}`,
        })}
        ${renderKpiCard({
          kpiKey: "reserved_sku",
          href: resvHref,
          icon: ICONS.reservations,
          title: `项目预留锁定 (${state.storageLoc})`,
          rawValue: kpi.reserved_sku,
          chipHtml: Number(kpi.shortage_reserved_sku || 0) > 0 ? Chip(`缺料 ${fmt(kpi.shortage_reserved_sku)}`, "amber", "caption") : "",
          sub: `覆盖 ${(d.reserved_projects || []).length} 个项目 · 欠料预警 ${fmt(kpi.shortage_reserved_sku)} 项`,
        })}
        ${renderKpiCard({
          kpiKey: "unposted_picking",
          href: unpostedHref,
          icon: ICONS.unposted,
          title: `SAP 未过账卡单 (${state.storageLoc})`,
          rawValue: kpi.unposted_picking,
          chipHtml: Number(kpi.unposted_picking || 0) > 0 ? Chip("防错领复核", "rose", "caption") : Chip("正常", "lime", "caption"),
          sub: `全库未过账 ${fmt(kpi.all_unposted_picking)} 条 · 提单强预警`,
        })}
        ${renderKpiCard({
          kpiKey: "open_po_rows",
          href: opsHref,
          icon: ICONS.fileText,
          title: "采购在途 / 协同待办",
          rawValue: kpi.open_po_rows,
          chipHtml:
            Number(kpi.pending_borrow || 0) > 0 || Number(kpi.open_variance || 0) > 0
              ? Chip(`借调${fmt(kpi.pending_borrow)} / 预警${fmt(kpi.open_variance)}`, "blue", "caption")
              : "",
          sub: `已放行留痕 ${fmt(kpi.permit_count)} 笔 · 在途采购行 ${fmt(kpi.open_po_rows)}`,
        })}
      </div>

      <div class="grid-2">
        ${renderDonutCard(d.proj_resv_dist)}
        ${renderMonthlyTrendCard(d.monthly_picking)}
      </div>

      <div class="grid-2">
        ${renderPoDistCard(d.po_proj_dist)}
        ${renderUnpostedUserCard(d.unposted_by_user)}
      </div>

      <div class="pn" data-dash-table>
        <div class="pn-h" style="margin-bottom:10px;">
          <h3 style="margin:0;">SAP 未过账卡单</h3>
          <span class="muted" style="font-size:12px;">最近 ${recentUnposted.length} 条</span>
          <div style="margin-left:auto;">
            ${
              unpostedHref
                ? `<a class="btn btn-sm" href="${esc(unpostedHref)}">${hasPerm("unposted") ? "查看全部" : "查看 SAP 领料"}</a>`
                : ""
            }
          </div>
        </div>
        <div class="tbl-shell">
          <div class="tbl-in">
            <table class="tbl bui-table tbl-fixed">
              <thead>
                <tr>
                  <th>SAP 领料单号</th>
                  <th>物料编码</th>
                  <th>物料描述</th>
                  <th>库位</th>
                  <th>申请人</th>
                  <th>审批状态</th>
                  <th class="col-num">数量</th>
                  <th>创建日期</th>
                </tr>
              </thead>
              <tbody>
                ${
                  recentUnposted.length
                    ? recentUnposted
                        .map(
                          (r) => `
                      <tr>
                        <td><span class="code-sap" title="${esc(r.pick_no || "-")}">${esc(r.pick_no || "-")}</span></td>
                        <td>
                          <div class="cell-stack" style="max-width:170px;" title="${esc((r.design_code || "") + " / " + (r.sap_code || ""))}">
                            <div class="cell-main mono">${esc(r.design_code || r.sap_code || "-")}</div>
                            ${r.sap_code && r.design_code && r.design_code !== r.sap_code ? `<div class="cell-sub mono">${esc(r.sap_code)}</div>` : ""}
                          </div>
                        </td>
                        <td><span class="cell-trunc" style="max-width:220px;" title="${esc(r.material_desc || "-")}">${esc(r.material_desc || "-")}</span></td>
                        <td>${Chip(r.storage_loc || "-", "neutral", "caption")}</td>
                        <td><span class="cell-trunc" style="max-width:100px;" title="${esc(r.applicant_name || "-")}">${esc(r.applicant_name || "-")}</span></td>
                        <td>${Chip(r.approval_status || "待审批", approvalChipColor(r.approval_status), "caption")}</td>
                        <td class="num tabular-nums${Number(r.pick_qty || 0) === 0 ? " num-zero" : ""}">${fmt(r.pick_qty)}</td>
                        <td class="muted tabular-nums" style="font-size:12px;">${esc(r.create_date || "-")}</td>
                      </tr>`
                        )
                        .join("")
                    : `<tr class="dt-empty-row"><td colspan="8" style="text-align:center;" class="muted">暂无未过账卡单记录</td></tr>`
                }
              </tbody>
            </table>
          </div>
        </div>
      </div>`;

    _dashPrevLoc = state.storageLoc;

    if (!isSameLocRefresh && !isReducedMotion()) {
      const head = main.querySelector(".page-head");
      const tblPn = main.querySelector("[data-dash-table]");
      if (head) head.classList.add("bui-view-in");
      if (tblPn) tblPn.classList.add("bui-view-in");
      if (PMCS.motion && typeof PMCS.motion.revealStagger === "function") {
        PMCS.motion.revealStagger(main, ".kpis .stat-card", { stepMs: 32, duration: 200, y: 6, blur: 0 });
        PMCS.motion.revealStagger(main, ".grid-2 > .pn", { stepMs: 40, duration: 200, y: 6, blur: 0 });
      }
    }

    animateDashboardKpis(main, isSameLocRefresh);
    animateDashboardCharts(main);

    const refBtn = $("#dash-refresh");
    if (refBtn) refBtn.onclick = () => renderDashboard();
    const newBtn = $("#dash-new-pick");
    if (newBtn) {
      newBtn.onclick = () => {
        if (PMCS.ops && typeof PMCS.ops.openPickingFlowModal === "function") {
          PMCS.ops.openPickingFlowModal(renderDashboard);
        } else {
          PMCS.navigate("picking");
        }
      };
    }
  }

  PMCS.views = Object.assign(PMCS.views || {}, {
    dashboard: renderDashboard,
  });
})();

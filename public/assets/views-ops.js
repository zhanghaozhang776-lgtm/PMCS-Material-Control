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
    isAdmin,
    hasPerm,
    saveUserLoc,
    getViewPref,
    setViewPref,
    setCrumbs,
    withButtonLock,
  } = PMCS;

  const {
    Chip,
    Meter,
    HelpTip,
    CellStack,
    CellTrunc,
    openRowActionMenu,
    mountSearchField,
    mountDataTable,
    mountTabs,
    openModal,
    closeModal,
    openConfirmModal,
    openPromptModal,
    openDrawer,
    closeDrawer,
    attachMaterialSuggest,
    closeAllFloatingPops,
    renderSapPickPdfButtons,
    bindSapPickPdfButtons,
    bindFileDropzone,
  } = PMCS.ui;

  function cleanSpec(s) {
    return String(s || "-").replace(/\\+/g, " / ").replace(/\s*\/\s*\/\s*/g, " / ").trim() || "-";
  }

  function isReducedMotion() {
    if (PMCS.motion && typeof PMCS.motion.prefersReducedMotion === "function") {
      return PMCS.motion.prefersReducedMotion();
    }
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  function animateCountUp(el, target, fromVal) {
    if (!el) return;
    const num = Number(target || 0);
    if (isReducedMotion()) {
      el.dataset.prevVal = String(num);
      el.textContent = fmt(num);
      return;
    }
    if (PMCS.motion && typeof PMCS.motion.countUp === "function") {
      PMCS.motion.countUp(el, num, { duration: 320, formatter: fmt, fromVal });
    } else {
      el.textContent = fmt(num);
    }
  }

  function enhanceCheckboxes(root) {
    if (!root) return;
    if (PMCS.ui && typeof PMCS.ui.enhanceCheckboxes === "function") {
      PMCS.ui.enhanceCheckboxes(root);
    }
  }

  function toggleCollapsePanel(panel, show, { duration = 300, onDone } = {}) {
    if (!panel) return;
    const seq = (panel._buiPanelSeq = (panel._buiPanelSeq || 0) + 1);
    const wantOpen =
      show === undefined ? panel.classList.contains("hidden") || panel.dataset.panelOpen === "0" : !!show;
    panel.dataset.panelOpen = wantOpen ? "1" : "0";

    if (wantOpen) {
      const wasHidden = panel.classList.contains("hidden");
      if (wasHidden) {
        panel.classList.remove("hidden");
        if (PMCS.motion && typeof PMCS.motion.collapseToggle === "function" && !isReducedMotion()) {
          panel.style.height = "0px";
          panel.style.opacity = "0";
          panel.style.overflow = "hidden";
        }
      }
      if (PMCS.motion && typeof PMCS.motion.cancelExit === "function") {
        PMCS.motion.cancelExit(panel);
      }
      if (PMCS.motion && typeof PMCS.motion.collapseToggle === "function") {
        PMCS.motion.collapseToggle(panel, true, {
          duration,
          onDone: () => {
            if (panel._buiPanelSeq === seq && typeof onDone === "function") onDone();
          },
        });
      } else {
        panel.style.height = "";
        panel.style.opacity = "";
        panel.style.overflow = "";
        if (typeof onDone === "function") onDone();
      }
    } else {
      if (panel.classList.contains("hidden")) {
        if (typeof onDone === "function") onDone();
        return;
      }
      const finishClose = () => {
        if (panel._buiPanelSeq === seq && panel.dataset.panelOpen === "0") {
          panel.classList.add("hidden");
          panel.style.height = "";
          panel.style.opacity = "";
          panel.style.overflow = "";
          if (typeof onDone === "function") onDone();
        }
      };
      if (PMCS.motion && typeof PMCS.motion.collapseToggle === "function") {
        PMCS.motion.collapseToggle(panel, false, {
          duration: Math.min(duration, 260),
          onDone: finishClose,
        });
      } else {
        finishClose();
      }
    }
  }

  const CONCRETE_LOCS = ["1001", "1004", "1010"];

  function getConcreteLoc(loc) {
    if (CONCRETE_LOCS.includes(loc)) return loc;
    const def = state.sapDefaults && state.sapDefaults.default_storage_loc;
    if (CONCRETE_LOCS.includes(def)) return def;
    return "1001";
  }

  function getProjectChoices() {
    const configured = (state.sapDefaults?.picking_projects || []).filter((x) => x && x !== "ALL");
    if (configured.length) {
      return Array.from(new Set(configured));
    }
    const set = new Set([
      ...(state.projects || []),
      ...(state.reservedProjects || []),
    ]);
    const list = Array.from(set).filter((x) => x && x !== "ALL");
    return list.length ? list : ["HB", "FB"];
  }

  function normalizeMaterialForFlow(raw) {
    if (!raw) return null;
    const mat = raw.material || raw;
    const sapCode = String(raw.sap_code || mat.sap_code || "").trim();
    const designCode = String(mat.design_code || raw.design_code || sapCode).trim();
    const materialName = String(mat.material_name || raw.material_name || "").trim();
    const unpostedCnt = Array.isArray(raw.unposted_picking)
      ? raw.unposted_picking.length
      : Number(raw.unposted_cnt || 0);
    return {
      sap_code: sapCode,
      design_code: designCode,
      code: designCode || sapCode,
      material_name: materialName,
      unit: mat.unit || raw.unit || "",
      sap_qty: Number(raw.sap_qty ?? 0),
      locked_qty: Number(raw.locked_qty ?? 0),
      unposted_qty: Number(raw.unposted_qty ?? 0),
      available_physical: Number(raw.available_physical ?? Math.max(0, Number(raw.sap_qty ?? 0) - Number(raw.locked_qty ?? 0) - Number(raw.unposted_qty ?? 0))),
      open_po_qty: Number(raw.open_po_qty ?? raw.open_po_total ?? 0),
      other_reserved: Number(raw.other_reserved ?? 0),
      own_reserved: Number(raw.own_reserved ?? 0),
      own_allocated_stock: Number(raw.own_allocated_stock ?? 0),
      free_pool: Number(raw.free_pool ?? 0),
      max_for_project: Number(raw.max_for_project ?? 0),
      unposted_cnt: unpostedCnt,
      unposted_records: Array.isArray(raw.unposted_picking) ? raw.unposted_picking : [],
    };
  }

  // ==================== 1. Material Detail Drawer ====================
  async function openMaterialDetailDrawer(sapCode, initialTab = "overview", optsOrCb = {}) {
    if (!sapCode) return;
    const opts = typeof optsOrCb === "function" ? { onDone: optsOrCb } : optsOrCb || {};
    const loc = opts.storageLoc || state.storageLoc || "1001";
    const proj = opts.projectCode || state.pickProject || getProjectChoices()[0] || "HB";

    const drawer = openDrawer({
      title: "物料台账与配额详情",
      subtitle: `SAP 编码：${sapCode} · 库位：${LOC_NAMES[loc] || loc}`,
      size: "md",
      body: `<div class="bui-skeleton" style="height:120px;margin-bottom:12px;"></div><div class="bui-skeleton" style="height:220px;"></div>`,
      footer: `<div id="mat-drawer-foot" style="display:flex;gap:8px;width:100%;justify-content:flex-end;"></div>`,
    });
    if (!drawer) return;

    try {
      const d = await api(
        `/api/materials/${encodeURIComponent(sapCode)}/detail?storage_loc=${encodeURIComponent(loc)}&project_code=${encodeURIComponent(proj)}`
      );
      if (!drawer.bodyEl || !drawer.bodyEl.isConnected) return;

      const mat = d.material || {};
      const designCode = mat.design_code || d.sap_code;
      const resv = d.reservations || [];
      const pos = d.open_pos || [];
      const unp = d.unposted_picking || [];

      const titleEl = drawer.el.querySelector(".bui-drawer-title");
      const subEl = drawer.el.querySelector(".bui-drawer-sub");
      const displayName = mat.material_name || designCode || sapCode;
      if (titleEl) {
        titleEl.innerHTML = `<span class="md-title-row"><span class="md-title-text" title="${esc(displayName)}">${esc(displayName)}</span>${mat.part_type ? Chip(mat.part_type, "neutral", "caption") : ""}</span>`;
      }
      if (subEl) {
        subEl.classList.add("mono");
        subEl.textContent = `物料编码 ${designCode} · SAP ${d.sap_code}`;
      }

      drawer.bodyEl.innerHTML = `
        <div id="mat-drawer-tabs"></div>
        <div id="mat-drawer-panel"></div>`;

      const rawSpec = cleanSpec(mat.spec || mat.brand_model || "");
      const matNameTrim = String(mat.material_name || "").trim();
      let displaySpec = rawSpec;
      if (matNameTrim && displaySpec && displaySpec !== "-") {
        if (displaySpec === matNameTrim) {
          displaySpec = "-";
        } else if (displaySpec.startsWith(matNameTrim)) {
          const stripped = displaySpec.slice(matNameTrim.length).replace(/^[\s\/\\\-_·:：,，]+/, "").trim();
          displaySpec = stripped || "-";
        }
      }
      const locBinLabel = `${LOC_NAMES[d.storage_loc] || d.storage_loc || "-"}${d.bin_loc ? ` / ${d.bin_loc}` : ""}`;

      const panelEl = $("#mat-drawer-panel");
      const renderTab = (tabId) => {
        if (!panelEl) return;
        if (tabId === "overview") {
          const totalPool = Math.max(1, Number(d.sap_qty || 0));
          const freePct = Math.round((Math.max(0, Number(d.free_pool || 0)) / totalPool) * 100);
          const unpCnt = unp.length;
          const showUnpBar = Boolean(d.has_unposted_warning || unpCnt > 0);
          const availPhys = Number(d.available_physical ?? Math.max(0, Number(d.sap_qty || 0) - Number(d.locked_qty || 0) - Number(d.unposted_qty || 0)));
          const ownAlloc = Number(d.own_allocated_stock ?? Math.max(0, Number(d.max_for_project || 0) - Number(d.free_pool || 0)));
          const ownResv = Number(d.own_reserved || 0);
          const ownPending = Number(d.own_pending_lock || 0);
          const ownShort = Math.max(0, ownResv - ownPending - ownAlloc);
          const metaParts = [
            `净现货 ${fmt(availPhys)}`,
            ownPending > 0 ? `${esc(proj)} 审锁 ${fmt(ownPending)}` : "",
            ownShort > 0 ? `现货缺口 ${fmt(ownShort)}` : "",
          ].filter(Boolean);
          panelEl.innerHTML = `
            <div class="md-sec-head">
              <span>配额与库存（单位：${esc(mat.unit || "-")}）</span>
              <span class="md-sync-at">同步于 ${esc(d.synced_at || "-")}</span>
            </div>
            <div class="quota-bar" style="margin-top:0;">
              <div class="q-box"${Number(d.sap_qty || 0) > availPhys ? ` data-tip="${esc(`SAP账面 ${fmt(d.sap_qty)} · 已占 ${fmt(Number(d.sap_qty || 0) - availPhys)}`)}"` : ""}><span>当前现货</span><b data-q-val="${availPhys}">${fmt(availPhys)}</b></div>
              <div class="q-box"><span>排队审批冻结</span><b data-q-val="${Number(d.locked_qty || 0)}">${fmt(d.locked_qty)}</b></div>
              <div class="q-box"><span>未过账占用</span><b data-q-val="${Number(d.unposted_qty || 0)}" class="${d.unposted_qty > 0 ? "num-red" : ""}">${fmt(d.unposted_qty)}</b></div>
              <div class="q-box"><span>他项目预留</span><b data-q-val="${Number(d.other_reserved || 0)}">${fmt(d.other_reserved)}</b></div>
              <div class="q-box"><span>公共池可用</span><b data-q-val="${Number(d.free_pool || 0)}" class="${Number(d.free_pool || 0) > 0 ? "num-ok" : "num-zero"}">${fmt(d.free_pool)}</b></div>
              <div class="q-box highlight"><span>${esc(proj)} 最大可领</span><b data-q-val="${Number(d.max_for_project || 0)}">${fmt(d.max_for_project)}</b></div>
            </div>
            ${metaParts.length > 1 ? `<div class="muted tabular-nums" style="font-size:12px;margin:6px 0 4px;">${metaParts.join(" · ")}</div>` : ""}
            <div class="md-pool-bar">
              ${Meter(freePct, d.max_for_project > 0 ? "success" : "warning", "公共池占比")}
            </div>
            ${
              showUnpBar
                ? `<div class="md-unposted-bar">
                     <span class="md-unposted-bar-msg">${ICONS.alert}<span>存在 ${unpCnt || 1} 笔 SAP 未过账卡单（共占 ${fmt(d.unposted_qty)}），直接提单可能报错</span></span>
                     <button type="button" class="md-unposted-goto" id="md-goto-unposted">查看卡单 →</button>
                   </div>`
                : ""
            }
            <div class="dr-kv-grid">
              <div class="dr-kv full"><small>规格型号</small><span>${esc(displaySpec)}</span></div>
              <div class="dr-kv"><small>品牌</small><span>${esc(mat.brand || "-")}</span></div>
              <div class="dr-kv"><small>存储库位 / 仓位</small><span>${esc(locBinLabel)}</span></div>
              <div class="dr-kv"><small>本项目(${esc(proj)})预留</small><b class="tabular-nums">${fmt(ownResv)}${ownPending > 0 ? ` <span class="muted" style="font-weight:400;font-size:11.5px;">(审锁 ${fmt(ownPending)})</span>` : ownResv > 0 && ownAlloc < ownResv ? ` <span class="muted" style="font-weight:400;font-size:11.5px;">(实分 ${fmt(ownAlloc)})</span>` : ""}</b></div>
              <div class="dr-kv"><small>采购在途总量</small><b class="tabular-nums">${fmt(d.open_po_total)}</b></div>
            </div>`;
          panelEl.querySelectorAll("[data-q-val]").forEach((el) => {
            const val = Number(el.dataset.qVal || 0);
            if (val > 0) animateCountUp(el, val, 0);
          });
          const gotoBtn = $("#md-goto-unposted");
          if (gotoBtn) {
            gotoBtn.onclick = () => {
              const tabBtn = $("#mat-drawer-tabs")?.querySelector('[data-tab-id="unposted"]');
              if (tabBtn) tabBtn.click();
            };
          }
        } else if (tabId === "reservations") {
          panelEl.innerHTML = resv.length
            ? `<div class="tbl-shell"><div class="tbl-in"><table class="tbl bui-table">
                <thead><tr><th>项目</th><th>P</th><th>剩余预留</th><th>审锁</th><th>实分现货</th></tr></thead>
                <tbody>
                  ${resv
                    .map(
                      (r) => {
                        const pendQ = Number(r.pending_lock_qty || 0);
                        const defQ = Number(r.borrow_deferred_qty || 0);
                        const effRem = Number(r.effective_remaining_qty ?? r.remaining_qty ?? 0);
                        const allocQ = Number(r.allocated_stock || 0);
                        const needWait = defQ > 0 && allocQ < effRem;
                        return `
                    <tr>
                      <td>${Chip(r.project_code, r.project_code === proj ? "blue" : "neutral", "caption")}</td>
                      <td class="num">P${r.priority || 1}</td>
                      <td class="num">${fmt(r.remaining_qty)}</td>
                      <td class="num ${pendQ > 0 ? "num-red" : "num-zero"}">${pendQ > 0 ? fmt(pendQ) : "-"}</td>
                      <td class="num num-ok">${fmt(allocQ)}${needWait ? ` <span class="muted" style="font-size:11px;">(待补 ${fmt(Math.min(defQ, effRem - allocQ))})</span>` : ""}</td>
                    </tr>`;
                      }
                    )
                    .join("")}
                </tbody>
              </table></div></div>`
            : `<div class="muted" style="padding:28px;text-align:center;">该物料在当前库位暂无活跃项目预留</div>`;
        } else if (tabId === "open_pos") {
          panelEl.innerHTML = pos.length
            ? `<div class="tbl-shell"><div class="tbl-in"><table class="tbl bui-table">
                <thead><tr><th>OA / 合同号</th><th>项目</th><th>未入库数</th><th>合同交期</th><th>状态 / 供应商</th></tr></thead>
                <tbody>
                  ${pos
                    .map(
                      (p) => `
                    <tr>
                      <td>
                        <span class="code-mat">${esc(p.oa_no || p.contract_no || "-")}</span>
                        ${p.contract_no && p.oa_no ? `<div class="code-des">${esc(p.contract_no)}</div>` : ""}
                      </td>
                      <td>${Chip(p.project_code || "-", "neutral", "caption")}</td>
                      <td class="num">${fmt(p.open_qty)}</td>
                      <td class="muted tabular-nums">${esc(p.contract_delivery || "-")}</td>
                      <td>
                        <div>${esc(Array.from(new Set([p.af_status, p.po_status].map((s) => (s || "").trim()).filter(Boolean))).join(" · ") || "-")}</div>
                        ${p.supplier ? `<div class="muted" style="font-size:11.5px;">${esc(p.supplier)}</div>` : ""}
                      </td>
                    </tr>`
                    )
                    .join("")}
                </tbody>
              </table></div></div>`
            : `<div class="muted" style="padding:28px;text-align:center;">当前无在途采购订单</div>`;
        } else if (tabId === "unposted") {
          panelEl.innerHTML = unp.length
            ? `<div class="tbl-shell"><div class="tbl-in"><table class="tbl bui-table">
                <thead><tr><th>SAP 领料单</th><th>申请人</th><th>审批</th><th>数量</th><th>日期</th></tr></thead>
                <tbody>
                  ${unp
                    .map(
                      (u) => `
                    <tr>
                      <td>
                        <div class="code-sap">${esc(u.pick_no || "-")}</div>
                        ${u.order_no || u.order_desc ? `<div class="muted" style="font-size:11px;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc([u.order_no, u.order_desc].filter(Boolean).join(" · "))}">${esc([u.order_no, u.order_desc].filter(Boolean).join(" · "))}</div>` : ""}
                      </td>
                      <td>${esc(u.applicant_name || "-")}</td>
                      <td>${Chip(u.approval_status || "待审批", String(u.approval_status || "").includes("批准") ? "lime" : "yellow", "caption")}</td>
                      <td class="num num-red">${fmt(u.pick_qty)}</td>
                      <td class="muted tabular-nums">${esc(u.create_date || "-")}</td>
                    </tr>`
                    )
                    .join("")}
                </tbody>
              </table></div></div>`
            : `<div class="muted" style="padding:28px;text-align:center;">当前库位无未过账卡单记录</div>`;
        }
      };

      mountTabs($("#mat-drawer-tabs"), {
        variant: "underline",
        activeId: ["overview", "reservations", "open_pos", "unposted"].includes(initialTab) ? initialTab : "overview",
        panelEl,
        tabs: [
          { id: "overview", label: "概览与配额" },
          { id: "reservations", label: "项目预留", badge: resv.length },
          { id: "open_pos", label: "采购在途", badge: pos.length },
          { id: "unposted", label: "未过账卡单", badge: unp.length },
        ],
        onChange: renderTab,
      });
      renderTab(["overview", "reservations", "open_pos", "unposted"].includes(initialTab) ? initialTab : "overview");

      const foot = $("#mat-drawer-foot");
      if (foot) {
        const canPick = hasPerm("picking");
        const canBorrow = Number(d.other_reserved || 0) > 0 && (hasPerm("borrows") || (hasPerm("picking") && state.user?.role !== "WAREHOUSE"));
        foot.innerHTML = `
          ${canBorrow ? `<button type="button" class="btn" id="md-borrow-btn">发起跨项目借调</button>` : ""}
          ${canPick ? `<button type="button" class="btn btn-primary" id="md-pick-btn">发起该物料领料</button>` : ""}`;

        if ($("#md-borrow-btn")) {
          $("#md-borrow-btn").onclick = () => {
            closeDrawer();
            openBorrowModal(
              {
                sap_code: d.sap_code,
                design_code: designCode,
                material_name: mat.material_name || "",
                to_project: proj,
                storage_loc: getConcreteLoc(loc),
              },
              opts.onDone
            );
          };
        }
        if ($("#md-pick-btn")) {
          $("#md-pick-btn").onclick = () => {
            closeDrawer();
            openPickingFlowModal(opts.onDone, { initialMaterial: d, projectCode: proj });
          };
        }
      }
    } catch (err) {
      if (drawer.bodyEl) {
        drawer.bodyEl.innerHTML = `<div class="alert-banner"><h4>加载物料详情失败</h4><p>${esc(err.message)}</p></div>`;
      }
    }
  }

  // ==================== 2. Unified Picking Flow Modal ====================
  async function openPickingFlowModal(onDone, opts = {}) {
    if (PMCS.syncSapConfig) {
      await PMCS.syncSapConfig({ force: true });
    }
    const projects = getProjectChoices();
    const rawDefProj =
      opts.projectCode && opts.projectCode !== "ALL"
        ? opts.projectCode
        : state.pickProject && state.pickProject !== "ALL"
        ? state.pickProject
        : projects[0] || "HB";
    const defProj = projects.includes(rawDefProj) ? rawDefProj : (projects[0] || rawDefProj || "HB");
    const defLoc = getConcreteLoc(opts.storageLoc || state.storageLoc);
    const plants = state.sapDefaults?.plants?.length ? state.sapDefaults.plants : ["3300"];
    const defPlant = state.sapDefaults?.default_plant || plants[0] || "3300";
    const mvTypes = state.sapDefaults?.editable_movement_types?.length
      ? state.sapDefaults.editable_movement_types
      : ["261", "201", "221", "311"];
    const defMv = state.sapDefaults?.default_movement_type || "261";
    const allowMv = state.sapDefaults?.allow_edit_movement_type !== false;
    const presetOrders = (state.sapDefaults?.picking_orders || []).filter((o) => o && o.order_no);
    const recentOrders = (state.sapDefaults?.recent_orders || []).filter((o) => o && o.order_no);
    const orderSuggestions = [];
    const _seenOrd = new Set();
    [...presetOrders, ...recentOrders].forEach((o) => {
      const k = String(o.order_no).trim();
      if (k && !_seenOrd.has(k)) {
        _seenOrd.add(k);
        orderSuggestions.push(o);
      }
    });
    const getOrdersForProject = (proj) => {
      const p = String(proj || "").trim().toUpperCase();
      const matched = orderSuggestions.filter((o) => String(o.project_code || "").trim().toUpperCase() === p);
      const others = orderSuggestions.filter((o) => String(o.project_code || "").trim().toUpperCase() !== p);
      return { matched, ordered: [...matched, ...others] };
    };
    const initOrdInfo = getOrdersForProject(defProj);
    const defOrder = (initOrdInfo.matched[0] || orderSuggestions[0])?.order_no || "";
    const todayStr = new Date().toISOString().slice(0, 10);

    const flowLines = [];
    if (opts.initialMaterial) {
      const norm = normalizeMaterialForFlow(opts.initialMaterial);
      if (norm && norm.sap_code) {
        const initQty = Number(opts.initialQty || 0);
        flowLines.push({
          ...norm,
          req_qty: initQty > 0 ? initQty : (norm.max_for_project > 0 ? Math.min(1, norm.max_for_project) : 1),
          batch_no: "",
          remark: opts.initialRemark || "",
        });
      }
    }

    const userHasSapCred = Boolean((state.user?.sap_username || "").trim() && state.user?.has_sap_pwd);
    const sapCredWarnHtml = userHasSapCred
      ? ""
      : `<div id="nf-sap-cred-warn" style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:9px 12px;margin-bottom:12px;border-radius:var(--radius-lg);background:var(--color-status-yellow-bg);border:1px solid rgba(217,119,6,0.34);color:var(--color-status-yellow-fg);font-size:12.5px;">
           <div><b>尚未绑定个人 SAP 凭证：</b>当前仅可点击「仅创建（暂不执行 SAP）」保存草稿；自动推入 SAP 提单需先绑定本人 SAP 账号与密码。</div>
           <button type="button" class="btn btn-xs btn-primary" id="nf-bind-sap-btn">立即绑定 SAP 凭证</button>
         </div>`;

    const bodyHtml = `
      ${sapCredWarnHtml}
      <div class="sap-grid">
        <label class="field">
          <span>领用项目 <b>*</b></span>
          <select id="nf-proj">
            ${projects.map((p) => `<option value="${esc(p)}" ${p === defProj ? "selected" : ""}>${esc(p)}</option>`).join("")}
          </select>
        </label>
        <label class="field">
          <span>存储地点 <b>*</b></span>
          <select id="nf-loc">
            ${CONCRETE_LOCS.map((l) => `<option value="${l}" ${l === defLoc ? "selected" : ""}>${esc(LOC_NAMES[l] || l)}</option>`).join("")}
          </select>
        </label>
        <label class="field">
          <span>工厂 <b>*</b></span>
          <select id="nf-plant">
            ${plants.map((p) => `<option value="${esc(p)}" ${p === defPlant ? "selected" : ""}>${esc(p)}</option>`).join("")}
          </select>
        </label>
        <label class="field">
          <span>移动类型 <b>*</b></span>
          <select id="nf-mv" ${allowMv ? "" : "disabled"}>
            ${mvTypes.map((m) => `<option value="${esc(m)}" ${m === defMv ? "selected" : ""}>${esc(m)}</option>`).join("")}
          </select>
        </label>
        <label class="field">
          <span>生产/内部订单号 <b>*</b></span>
          <input type="text" id="nf-order" list="nf-order-dl" value="${esc(defOrder)}" placeholder="输入或选择订单号">
          <datalist id="nf-order-dl">
            ${initOrdInfo.ordered
              .slice(0, 30)
              .map((o) => `<option value="${esc(o.order_no)}">${esc([o.project_code, o.desc || o.order_desc].filter(Boolean).join(" · "))}</option>`)
              .join("")}
          </datalist>
        </label>
        <label class="field">
          <span>特殊库存标识</span>
          <select id="nf-sp">
            <option value="">标准库存（默认空）</option>
            <option value="B">B - 客户寄售库存</option>
            <option value="E">E - 销售订单库存</option>
            <option value="Q">Q - 项目 WBS 库存</option>
          </select>
        </label>
      </div>

      <div class="sap-grid hidden" id="nf-sp-extra">
        <label class="field hidden" id="nf-f-cust"><span>客户代码 <b>*</b></span><input type="text" id="nf-cust" placeholder="特殊库存 B 必填"></label>
        <label class="field hidden" id="nf-f-so"><span>销售订单号 <b>*</b></span><input type="text" id="nf-so" placeholder="特殊库存 E 必填"></label>
        <label class="field hidden" id="nf-f-so-item"><span>行项目 <b>*</b></span><input type="text" id="nf-so-item" placeholder="如 10"></label>
        <label class="field hidden" id="nf-f-wbs"><span>WBS 元素 <b>*</b></span><input type="text" id="nf-wbs" placeholder="特殊库存 Q 必填"></label>
      </div>

      <div style="display:grid;grid-template-columns:160px 1fr;gap:12px;margin-bottom:12px;">
        <label class="field" style="margin:0;"><span>需求日期</span><input type="date" id="nf-req-date" value="${todayStr}"></label>
        <label class="field" style="margin:0;"><span>单头备注</span><input type="text" id="nf-head-remark" placeholder="选填：领料用途、机台编号等"></label>
      </div>

      <div class="cfg-box" style="margin-bottom:12px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <input type="text" id="nf-mat-q" style="flex:1;min-width:220px;" placeholder="输入物料编码 / 名称 / 规格快速联想添加（点击即可查看现货物料）…">
          <button type="button" class="btn btn-sm" id="nf-excel-btn">${ICONS.upload}<span>Excel 模板导入</span></button>
          <a class="btn btn-sm btn-ghost" id="nf-tpl-dl" href="javascript:void(0)" data-auth-href="/api/permits/import-template" data-auth-mode="download" data-auth-name="领料批量导入模板.xlsx" data-tip="下载极简 3 列领料批量导入模板（物料编码*、领料数量*、备注）">${ICONS.download}<span>下载模板</span></a>
        </div>

        <div id="nf-excel-panel" class="${opts.autoTriggerUpload ? "" : "hidden"}" style="margin-top:10px;border-top:1px solid var(--color-separator-border);padding-top:10px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;font-size:12px;">
            <span class="muted">请先填好上方申请单表头（项目、库位、工厂、订单号*等），再上传 3 列极简模板（物料编码*、领料数量*、备注）</span>
            <a class="cell-link" style="display:inline-flex;align-items:center;gap:4px;font-weight:600;flex:none;" href="javascript:void(0)" data-auth-href="/api/permits/import-template" data-auth-mode="download" data-auth-name="领料批量导入模板.xlsx">${ICONS.download}<span>下载 3 列极简模板</span></a>
          </div>
          <div class="bui-dropzone" id="nf-dropzone" style="min-height:116px;padding:14px;">
            <input type="file" accept=".xlsx,.xls" class="hidden">
            ${ICONS.upload}
            <h4>点击或拖拽上传《领料批量导入模板.xlsx》</h4>
            <p>自动沿用表头信息并严格映射 SAP 编码；保持逐行导入，重复物料将直接报错拦截以确保准确度</p>
          </div>
          <div id="nf-excel-errors" class="hidden" style="margin-top:8px;padding:9px 12px;border-radius:var(--radius-md);background:rgba(220,38,38,0.08);border:1px solid rgba(220,38,38,0.32);color:var(--color-text-error-primary);font-size:12px;line-height:1.55;max-height:130px;overflow-y:auto;"></div>
        </div>
      </div>

      <div class="tbl-shell" style="margin-bottom:12px;">
        <div class="tbl-in" style="max-height:240px;overflow-y:auto;">
          <table class="batch-mini-tbl">
            <thead>
              <tr>
                <th>物料编码 / 名称</th>
                <th>库存与可领配额</th>
                <th>卡单</th>
                <th style="width:92px;">批次</th>
                <th style="width:94px;">领料数量 *</th>
                <th style="width:120px;">行备注</th>
                <th style="width:52px;text-align:right;">操作</th>
              </tr>
            </thead>
            <tbody id="nf-lines-body"></tbody>
          </table>
        </div>
      </div>

      <div id="nf-unposted-box" class="alert-banner hidden"></div>`;

    const m = openModal({
      title: "新建领料流程单",
      subtitle: "单行与多行合并提单均生成唯一流程单号，实时校验项目预留与未过账卡单",
      size: "wide",
      body: bodyHtml,
      footer: `
        <span id="nf-summary" class="muted" style="margin-right:auto;font-size:12.5px;">共 0 项物料</span>
        <button type="button" class="btn" id="nf-cancel">取消</button>
        <button type="button" class="btn" id="nf-save-draft" data-tip="先创建领料流程单并锁定配额，暂不执行 SAP，后续可随时在列表中手动触发">仅创建（暂不执行 SAP）</button>
        <button type="button" class="btn btn-primary" id="nf-submit">提交并执行 SAP</button>`,
    });
    if (!m) return;
    if ($("#nf-bind-sap-btn")) {
      $("#nf-bind-sap-btn").onclick = () => {
        closeModal();
        if (typeof PMCS.openSapCredModal === "function") PMCS.openSapCredModal();
      };
    }

    function syncSpecialFields() {
      const sp = $("#nf-sp").value;
      const box = $("#nf-sp-extra");
      box.classList.toggle("hidden", !sp);
      $("#nf-f-cust").classList.toggle("hidden", sp !== "B");
      $("#nf-f-so").classList.toggle("hidden", sp !== "E");
      $("#nf-f-so-item").classList.toggle("hidden", sp !== "E");
      $("#nf-f-wbs").classList.toggle("hidden", sp !== "Q");
    }

    function renderFlowLines() {
      const tbody = $("#nf-lines-body");
      const sumEl = $("#nf-summary");
      const unpBox = $("#nf-unposted-box");
      if (!tbody) return;

      if (!flowLines.length) {
        tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;padding:24px;" class="muted">请通过上方搜索框联想添加，或使用 Excel 模板导入领料物料</td></tr>`;
      } else {
        const cumQtyBySap = {};
        flowLines.forEach((l) => {
          const k = l.sap_code || "";
          cumQtyBySap[k] = (cumQtyBySap[k] || 0) + Number(l.req_qty || 0);
        });
        tbody.innerHTML = flowLines
          .map((line, idx) => {
            const cumQty = cumQtyBySap[line.sap_code || ""] || 0;
            const exceed = cumQty > Number(line.max_for_project || 0) + 1e-6;
            const isDupSap = cumQty > Number(line.req_qty || 0) + 1e-6;
            const canBorrow = Number(line.max_for_project || 0) <= 0 && Number(line.other_reserved || 0) > 0 && (hasPerm("borrows") || (hasPerm("picking") && state.user?.role !== "WAREHOUSE"));
            return `
              <tr data-nf-idx="${idx}">
                <td>
                  <div class="code-mat">${esc(line.design_code || line.sap_code)}</div>
                  <div class="muted" style="font-size:11.5px;max-width:210px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(line.material_name)}">${esc(line.material_name || line.sap_code)}</div>
                </td>
                <td>
                  <div style="font-size:12px;" class="tabular-nums">
                    SAP库 <b>${fmt(line.sap_qty)}</b> · 可领 <b class="${exceed ? "num-red" : "num-ok"}">${fmt(line.max_for_project)}</b>${exceed && isDupSap ? ` <span class="num-red" style="font-size:11px;">(同料号累计 ${fmt(cumQty)} 超上限)</span>` : ""}
                  </div>
                  ${
                    Number(line.unposted_qty || 0) > 0 || Number(line.locked_qty || 0) > 0
                      ? `<div class="muted tabular-nums" style="font-size:11px;">${[
                          Number(line.unposted_qty || 0) > 0 ? `未过账占 ${fmt(line.unposted_qty)}` : "",
                          Number(line.locked_qty || 0) > 0 ? `冻结 ${fmt(line.locked_qty)}` : "",
                          `净现货 ${fmt(line.available_physical ?? Math.max(0, Number(line.sap_qty || 0) - Number(line.locked_qty || 0) - Number(line.unposted_qty || 0)))}`,
                        ].filter(Boolean).join(" · ")}</div>`
                      : ""
                  }
                  ${
                    canBorrow
                      ? `<button type="button" class="btn btn-xs" data-nf-borrow="${idx}" style="margin-top:3px;">从他项目借调 (他占 ${fmt(line.other_reserved)})</button>`
                      : line.other_reserved > 0
                      ? `<div class="muted" style="font-size:11px;">他项预留 ${fmt(line.other_reserved)}</div>`
                      : ""
                  }
                </td>
                <td>
                  ${line.unposted_cnt > 0 ? Chip(`${line.unposted_cnt} 笔卡单`, "rose", "caption") : Chip("无", "gray", "caption")}
                </td>
                <td><input type="text" data-nf-batch="${idx}" value="${esc(line.batch_no || "")}" placeholder="选填"></td>
                <td><input type="number" step="any" min="0.0001" data-nf-qty="${idx}" value="${esc(line.req_qty)}" style="${exceed ? "border-color:var(--color-text-error-primary);" : ""}"></td>
                <td><input type="text" data-nf-rem="${idx}" value="${esc(line.remark || "")}" placeholder="行备注"></td>
                <td style="text-align:right;"><button type="button" class="btn btn-xs" data-nf-del="${idx}">移除</button></td>
              </tr>`;
          })
          .join("");
      }

      const totalQty = flowLines.reduce((s, l) => s + Number(l.req_qty || 0), 0);
      if (sumEl) sumEl.textContent = `共 ${flowLines.length} 项物料 · 合计数量 ${fmt(totalQty)}`;

      const unpostedLines = flowLines.filter((l) => Number(l.unposted_cnt || 0) > 0);
      if (unpBox) {
        if (unpostedLines.length) {
          const prevAck = $("#nf-unposted-ack") ? $("#nf-unposted-ack").checked : false;
          unpBox.classList.remove("hidden");
          unpBox.innerHTML = `
            <h4>${ICONS.alert} 检测到 ${unpostedLines.length} 项物料存在 SAP 未过账卡单（无 X 标识）</h4>
            <p>直接提交同料号可能导致 SAP 建单失败或报错，请确认已核对以下物料的在途卡单：${unpostedLines.map((l) => `<b>${esc(l.design_code || l.sap_code)}</b>(${l.unposted_cnt}单)`).join("、")}</p>
            <label class="alert-ack">
              <input type="checkbox" id="nf-unposted-ack" ${prevAck ? "checked" : ""}>
              <span>我已核对上述 SAP 未过账卡单，确认仍需继续提交领料单</span>
            </label>`;
          enhanceCheckboxes(unpBox);
        } else {
          unpBox.classList.add("hidden");
          unpBox.innerHTML = "";
        }
      }

      tbody.querySelectorAll("[data-nf-qty]").forEach((inp) => {
        inp.oninput = () => {
          const i = Number(inp.dataset.nfQty);
          if (flowLines[i]) flowLines[i].req_qty = Number(inp.value || 0);
          const tot = flowLines.reduce((s, l) => s + Number(l.req_qty || 0), 0);
          if (sumEl) sumEl.textContent = `共 ${flowLines.length} 项物料 · 合计数量 ${fmt(tot)}`;
          const cumMap = {};
          flowLines.forEach((l) => {
            const k = l.sap_code || "";
            cumMap[k] = (cumMap[k] || 0) + Number(l.req_qty || 0);
          });
          tbody.querySelectorAll("[data-nf-qty]").forEach((qInp) => {
            const j = Number(qInp.dataset.nfQty);
            const fl = flowLines[j];
            if (!fl) return;
            const ex = (cumMap[fl.sap_code || ""] || 0) > Number(fl.max_for_project || 0) + 1e-6;
            qInp.style.borderColor = ex ? "var(--color-text-error-primary)" : "";
          });
        };
      });
      tbody.querySelectorAll("[data-nf-batch]").forEach((inp) => {
        inp.oninput = () => {
          const i = Number(inp.dataset.nfBatch);
          if (flowLines[i]) flowLines[i].batch_no = inp.value;
        };
      });
      tbody.querySelectorAll("[data-nf-rem]").forEach((inp) => {
        inp.oninput = () => {
          const i = Number(inp.dataset.nfRem);
          if (flowLines[i]) flowLines[i].remark = inp.value;
        };
      });
      tbody.querySelectorAll("[data-nf-del]").forEach((btn) => {
        btn.onclick = () => {
          const i = Number(btn.dataset.nfDel);
          flowLines.splice(i, 1);
          renderFlowLines();
        };
      });
      tbody.querySelectorAll("[data-nf-borrow]").forEach((btn) => {
        btn.onclick = () => {
          const line = flowLines[Number(btn.dataset.nfBorrow)];
          if (!line) return;
          const loc = $("#nf-loc").value;
          const proj = $("#nf-proj").value;
          openBorrowModal(
            {
              sap_code: line.sap_code,
              design_code: line.design_code,
              material_name: line.material_name,
              to_project: proj,
              storage_loc: loc,
            },
            () => refreshFlowLinesQuota()
          );
        };
      });
    }

    async function refreshFlowLinesQuota() {
      if (!flowLines.length) {
        renderFlowLines();
        return;
      }
      const loc = $("#nf-loc")?.value || defLoc;
      const proj = $("#nf-proj")?.value || defProj;
      await Promise.all(
        flowLines.map(async (line) => {
          try {
            const d = await api(
              `/api/materials/${encodeURIComponent(line.sap_code)}/detail?storage_loc=${encodeURIComponent(loc)}&project_code=${encodeURIComponent(proj)}`
            );
            line.sap_qty = Number(d.sap_qty ?? 0);
            line.locked_qty = Number(d.locked_qty ?? 0);
            line.unposted_qty = Number(d.unposted_qty ?? 0);
            line.available_physical = Number(d.available_physical ?? Math.max(0, Number(d.sap_qty ?? 0) - Number(d.locked_qty ?? 0) - Number(d.unposted_qty ?? 0)));
            line.other_reserved = Number(d.other_reserved ?? 0);
            line.own_reserved = Number(d.own_reserved ?? 0);
            line.own_allocated_stock = Number(d.own_allocated_stock ?? 0);
            line.free_pool = Number(d.free_pool ?? 0);
            line.max_for_project = Number(d.max_for_project ?? 0);
            if (d.material?.unit) line.unit = d.material.unit;
            line.unposted_records = d.unposted_picking || [];
            line.unposted_cnt = line.unposted_records.length;
          } catch (_) {}
        })
      );
      renderFlowLines();
    }

    function addMaterialLine(raw) {
      const norm = normalizeMaterialForFlow(raw);
      if (!norm || !norm.sap_code) return;
      const exist = flowLines.find((l) => l.sap_code === norm.sap_code);
      if (exist) {
        exist.req_qty = Number(exist.req_qty || 0) + 1;
        renderFlowLines();
        toast(`物料 ${norm.design_code} 数量已 +1`);
        return;
      }
      flowLines.push({
        ...norm,
        req_qty: norm.max_for_project > 0 ? Math.min(1, norm.max_for_project) : 1,
        batch_no: "",
        remark: "",
      });
      refreshFlowLinesQuota();
    }

    attachMaterialSuggest($("#nf-mat-q"), {
      preferPlacement: "bottom",
      showOnEmptyFocus: true,
      getLoc: () => $("#nf-loc")?.value || defLoc,
      getProj: () => $("#nf-proj")?.value || defProj,
      onSelect: (item) => {
        addMaterialLine(item);
        if ($("#nf-mat-q")) $("#nf-mat-q").value = "";
      },
    });

    const excelPanel = $("#nf-excel-panel");
    if (excelPanel) excelPanel.dataset.panelOpen = opts.autoTriggerUpload ? "1" : "0";

    $("#nf-excel-btn").onclick = () => {
      closeAllFloatingPops();
      const panel = $("#nf-excel-panel");
      if (!panel) return;
      const willOpen = panel.classList.contains("hidden") || panel.dataset.panelOpen === "0";
      toggleCollapsePanel(panel, willOpen, { duration: 300 });
    };

    bindFileDropzone($("#nf-dropzone"), async (file) => {
      const errBox = $("#nf-excel-errors");
      const showExcelErrs = (title, list) => {
        if (!errBox) return;
        if (!list || !list.length) {
          errBox.classList.add("hidden");
          errBox.innerHTML = "";
          return;
        }
        errBox.classList.remove("hidden");
        errBox.innerHTML = `<div style="font-weight:700;margin-bottom:4px;">${esc(title)}</div>` +
          list.slice(0, 15).map((m) => `<div>• ${esc(m)}</div>`).join("") +
          (list.length > 15 ? `<div class="muted">…其余 ${list.length - 15} 条未展开</div>` : "");
      };
      showExcelErrs("", []);

      const proj = $("#nf-proj").value.trim();
      const loc = $("#nf-loc").value.trim();
      const plant = $("#nf-plant").value.trim();
      const mv = $("#nf-mv").value.trim();
      const orderNo = $("#nf-order").value.trim();
      const sp = $("#nf-sp").value.trim();
      const reqDate = $("#nf-req-date").value.trim() || todayStr;
      const cust = $("#nf-cust").value.trim();
      const so = $("#nf-so").value.trim();
      const soItem = $("#nf-so-item").value.trim();
      const wbs = $("#nf-wbs").value.trim();

      // 先填表头，再导入 Excel（保证导入校验与最终 SAP 19 列完全一致）
      if (!orderNo) {
        toast("请先填写申请单表头「生产/内部订单号*」，再导入 Excel", "warn");
        $("#nf-order")?.focus();
        return;
      }
      if (sp === "B" && !cust) {
        toast("表头特殊库存为 B，请先填写「客户代码*」再导入 Excel", "warn");
        $("#nf-cust")?.focus();
        return;
      }
      if (sp === "E" && (!so || !soItem)) {
        toast("表头特殊库存为 E，请先填写「销售订单号*」和「行项目*」再导入 Excel", "warn");
        (!so ? $("#nf-so") : $("#nf-so-item"))?.focus();
        return;
      }
      if (sp === "Q" && !wbs) {
        toast("表头特殊库存为 Q，请先填写「WBS 元素*」再导入 Excel", "warn");
        $("#nf-wbs")?.focus();
        return;
      }

      const fd = new FormData();
      fd.append("file", file);
      const qs = new URLSearchParams({
        project_code: proj,
        default_order_no: orderNo,
        default_storage_loc: loc,
        default_plant: plant,
        default_movement_type: mv,
        default_special_stock: sp,
        default_customer_code: cust,
        default_sales_order: so,
        default_sales_order_item: soItem,
        default_wbs_element: wbs,
        default_req_date: reqDate,
      }).toString();

      try {
        const res = await api(`/api/permits/batch-preview-excel?${qs}`, { method: "POST", body: fd });
        const rows = res.items || [];
        if (!rows.length) {
          toast("Excel 中未解析出有效物料行", "warn");
          return;
        }

        // 检查与已有明细表之间的重复 + 文件内部重复（保持逐行导入，重复直接报错拦截，杜绝半残导入导致数量偏差）
        const existingSapSet = new Set(flowLines.map((l) => String(l.sap_code || "").trim().toUpperCase()).filter(Boolean));
        const dupErrs = [];
        const validCandidates = [];
        const rowBlockingErrs = [];

        rows.forEach((r) => {
          const rowErrs = Array.isArray(r.field_errors) ? [...r.field_errors] : [];
          const sapCode = String(r.sap_code || "").trim();
          const dispCode = r.design_code || r.code || sapCode || "(空)";
          const qty = Number(r.req_qty);
          if (r.is_duplicate) {
            dupErrs.push(`第 ${r.row_no} 行 (${dispCode})：与第 ${r.duplicate_of_row} 行物料重复`);
          } else if (sapCode && existingSapSet.has(sapCode.toUpperCase())) {
            const m = `第 ${r.row_no} 行 (${dispCode})：该物料已存在于下方明细表中，不允许重复导入`;
            dupErrs.push(m);
            rowErrs.push("与当前明细表已有物料重复");
          }
          if (!sapCode && !rowErrs.length) rowErrs.push("缺少有效 SAP 物料映射");
          if (r.mapping_found === false && !rowErrs.some((m) => m.includes("映射"))) {
            rowErrs.push("未在 AI-Material Data 主数据中找到有效 SAP 映射");
          }
          if ((!Number.isFinite(qty) || qty <= 0) && !rowErrs.some((m) => m.includes("数量"))) {
            rowErrs.push("领料数量必须为大于 0 的有效数值");
          }
          if (rowErrs.length || !sapCode || r.mapping_found === false || !Number.isFinite(qty) || qty <= 0) {
            rowBlockingErrs.push(`第 ${r.row_no} 行 (${dispCode})：${rowErrs.join("；") || "数据校验未通过"}`);
            return;
          }
          validCandidates.push({
            sap_code: sapCode,
            design_code: r.design_code || r.code || sapCode,
            material_name: r.material_name || "",
            unit: r.unit || "",
            sap_qty: Number(r.sap_qty || 0),
            max_for_project: Number(r.max_for_project || 0),
            other_reserved: 0,
            unposted_cnt: Number(r.unposted_cnt || 0),
            req_qty: qty,
            batch_no: r.batch_no || "",
            remark: r.remark || "",
          });
        });

        // 存在重复物料或阻塞错误时：若有任何重复物料则整批拒绝导入（防止只导一半导致 SAP 少领/错领！）
        if (dupErrs.length > 0) {
          showExcelErrs(`检测到 ${dupErrs.length} 处重复物料，已拦截本次导入（请删重或合并数量后重新上传）：`, [...dupErrs, ...rowBlockingErrs.filter((e) => !e.includes("重复"))]);
          toast(`导入被拦截：发现 ${dupErrs.length} 处重复物料（${dupErrs[0]}）`, "error");
          return;
        }
        if (rowBlockingErrs.length > 0) {
          showExcelErrs(`发现 ${rowBlockingErrs.length} 行异常数据，已拦截本次导入以确保与 SAP 完全一致（请修正后重新上传）：`, rowBlockingErrs);
          toast(`导入被拦截：共 ${rowBlockingErrs.length} 行数据异常（${rowBlockingErrs[0]}）`, "error");
          return;
        }

        validCandidates.forEach((item) => flowLines.push(item));
        toggleCollapsePanel($("#nf-excel-panel"), false, { duration: 260 });
        await refreshFlowLinesQuota();
        toast(`成功逐行导入 ${validCandidates.length} 条领料明细（已全部核验 SAP 编码映射）`, "ok");
      } catch (err) {
        showExcelErrs("导入失败：", [err.message || "Excel 校验未通过"]);
        toast(err.message, "error");
      }
    });

    function syncOrderOptionsForProject(proj, { autoSwitchOrder = false } = {}) {
      const dl = $("#nf-order-dl");
      const ordInp = $("#nf-order");
      const info = getOrdersForProject(proj);
      if (dl) {
        dl.innerHTML = info.ordered
          .slice(0, 30)
          .map((o) => `<option value="${esc(o.order_no)}">${esc([o.project_code, o.desc || o.order_desc].filter(Boolean).join(" · "))}</option>`)
          .join("");
      }
      if (autoSwitchOrder && ordInp) {
        const curVal = ordInp.value.trim();
        const curPreset = orderSuggestions.find((o) => String(o.order_no).trim() === curVal);
        const curBelongsOther = curPreset && curPreset.project_code && String(curPreset.project_code).trim().toUpperCase() !== String(proj || "").trim().toUpperCase();
        if (!curVal || curBelongsOther) {
          ordInp.value = info.matched[0]?.order_no || "";
        }
      }
    }

    function syncProjectFromOrder() {
      const ordVal = ($("#nf-order")?.value || "").trim();
      if (!ordVal) return;
      const hit = presetOrders.find((o) => String(o.order_no).trim() === ordVal) || orderSuggestions.find((o) => String(o.order_no).trim() === ordVal);
      const targetProj = (hit?.project_code || "").trim();
      const projSel = $("#nf-proj");
      if (!targetProj || !projSel) return;
      if (projSel.value.trim() !== targetProj) {
        const hasOpt = Array.from(projSel.options).some((opt) => opt.value === targetProj);
        if (!hasOpt) {
          const opt = document.createElement("option");
          opt.value = targetProj;
          opt.textContent = targetProj;
          projSel.appendChild(opt);
        }
        projSel.value = targetProj;
        syncOrderOptionsForProject(targetProj, { autoSwitchOrder: false });
        refreshFlowLinesQuota();
      }
    }

    $("#nf-sp").onchange = syncSpecialFields;
    $("#nf-proj").onchange = () => {
      syncOrderOptionsForProject($("#nf-proj").value.trim(), { autoSwitchOrder: true });
      refreshFlowLinesQuota();
    };
    $("#nf-order").onchange = syncProjectFromOrder;
    $("#nf-order").oninput = syncProjectFromOrder;
    $("#nf-loc").onchange = refreshFlowLinesQuota;
    $("#nf-cancel").onclick = closeModal;

    async function doSubmitFlow(autoDispatchSap) {
      if (!flowLines.length) {
        toast("请至少添加一条领料明细", "error");
        return;
      }
      const proj = $("#nf-proj").value.trim();
      const loc = getConcreteLoc($("#nf-loc").value.trim());
      const plant = $("#nf-plant").value.trim() || defPlant;
      const mv = $("#nf-mv").value.trim() || "261";
      const orderNo = $("#nf-order").value.trim();
      const sp = $("#nf-sp").value.trim();
      const reqDate = $("#nf-req-date").value.trim() || todayStr;
      const headRemark = $("#nf-head-remark").value.trim();
      const cust = $("#nf-cust").value.trim();
      const so = $("#nf-so").value.trim();
      const soItem = $("#nf-so-item").value.trim();
      const wbs = $("#nf-wbs").value.trim();

      if (!orderNo) {
        toast("请填写生产/内部订单号*", "error");
        $("#nf-order").focus();
        return;
      }
      if (sp === "B" && !cust) {
        toast("特殊库存 B 必须填写客户代码", "error");
        return;
      }
      if (sp === "E" && (!so || !soItem)) {
        toast("特殊库存 E 必须填写销售订单号和行项目", "error");
        return;
      }
      if (sp === "Q" && !wbs) {
        toast("特殊库存 Q 必须填写 WBS 元素", "error");
        return;
      }
      const INT_UNITS = new Set(["个","件","台","套","根","条","包","卷","箱","张","片","把","块","支","瓶","桶","盒","袋","副","对","组","只","粒","颗","PCS","PC","EA","SET","UNIT","ST","PCE"]);
      for (let i = 0; i < flowLines.length; i++) {
        const qNum = Number(flowLines[i].req_qty);
        if (!(qNum > 0)) {
          toast(`第 ${i + 1} 行领料数量必须大于 0`, "error");
          return;
        }
        const uStr = String(flowLines[i].unit || "").trim();
        if (INT_UNITS.has(uStr) || INT_UNITS.has(uStr.toUpperCase())) {
          if (Math.abs(qNum - Math.round(qNum)) > 1e-6) {
            toast(`第 ${i + 1} 行计量单位「${uStr}」不允许小数，请输入整数`, "error");
            return;
          }
        } else if (Math.abs(qNum * 1000 - Math.round(qNum * 1000)) > 1e-5) {
          toast(`第 ${i + 1} 行领料数量最多支持 3 位小数（SAP 精度限制）`, "error");
          return;
        }
      }

      const ackEl = $("#nf-unposted-ack");
      const ackChecked = ackEl ? ackEl.checked : false;
      const hasAnyUnposted = flowLines.some((l) => Number(l.unposted_cnt || 0) > 0);
      if (hasAnyUnposted && !ackChecked) {
        toast("存在 SAP 未过账卡单，请勾选下方确认复选框后再提交", "warn");
        return;
      }

      if (autoDispatchSap && !((state.user?.sap_username || "").trim() && state.user?.has_sap_pwd)) {
        toast("尚未绑定个人 SAP 账号与密码，无法自动推入 SAP；请先绑定 SAP 凭证或点击「仅创建（暂不执行 SAP）」", "warn");
        return;
      }

      const submitBtn = $("#nf-submit");
      const draftBtn = $("#nf-save-draft");
      if (submitBtn) submitBtn.disabled = true;
      if (draftBtn) draftBtn.disabled = true;
      if (autoDispatchSap && submitBtn) submitBtn.textContent = "提交中…";
      if (!autoDispatchSap && draftBtn) draftBtn.textContent = "保存中…";
      const clientReqId = `REQ_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
      try {
        const itemsPayload = flowLines.map((l) => ({
          project_code: proj,
          code: l.sap_code || l.design_code,
          storage_loc: loc,
          req_qty: Number(l.req_qty),
          movement_type: mv,
          special_stock: sp,
          order_no: orderNo,
          plant,
          batch_no: l.batch_no || "",
          customer_code: cust,
          req_date: reqDate,
          sales_order: so,
          sales_order_item: soItem,
          wbs_element: wbs,
          remark: l.remark || headRemark || "",
          unposted_warning_ack: ackChecked,
          auto_dispatch_sap: autoDispatchSap,
        }));

        const res = await api("/api/permits/batch-apply", {
          method: "POST",
          body: {
            items: itemsPayload,
            unposted_warning_ack: ackChecked,
            auto_dispatch_sap: autoDispatchSap,
            client_request_id: clientReqId,
          },
        });
        if (autoDispatchSap) {
          toast(`已生成领料流程单 ${res.flow_no}（共 ${res.count} 项物料）并推入 SAP 队列`, "ok");
        } else {
          toast(`已创建领料流程单 ${res.flow_no}（共 ${res.count} 项，暂未执行 SAP），可随时点击「执行 SAP」`, "ok");
        }
        closeModal();
        if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
        if (typeof onDone === "function") await onDone();
      } catch (err) {
        if (err.status === 409 && err.payload && err.payload.code === "DUPLICATE_SUBMIT") {
          toast(err.message || "5 分钟内已提交过相同领料单，已防重拦截，请先核实原单状态", "warn");
        } else if (err.status === 409 && err.payload && err.payload.warnings) {
          err.payload.warnings.forEach((w) => {
            const target = flowLines.find((l) => l.sap_code === w.sap_code);
            if (target) target.unposted_cnt = Math.max(1, (w.records || []).length);
          });
          renderFlowLines();
          toast(err.message || "存在 SAP 未过账卡单，请勾选确认后提交", "warn");
        } else if (err.payload && err.payload.code === "MISSING_SAP_CRED") {
          toast(err.message || "尚未绑定个人 SAP 凭证，请先绑定后再自动推送 SAP", "warn");
        } else {
          toast(err.message, "error");
        }
      } finally {
        if (submitBtn && submitBtn.isConnected) {
          submitBtn.disabled = false;
          submitBtn.textContent = "提交并执行 SAP";
        }
        if (draftBtn && draftBtn.isConnected) {
          draftBtn.disabled = false;
          draftBtn.textContent = "仅创建（暂不执行 SAP）";
        }
      }
    }
    $("#nf-submit").onclick = () => doSubmitFlow(true);
    if ($("#nf-save-draft")) $("#nf-save-draft").onclick = () => doSubmitFlow(false);

    syncSpecialFields();
    if (flowLines.length) {
      refreshFlowLinesQuota();
    } else {
      renderFlowLines();
    }
  }

  // ==================== 3. Inventory View ====================
  async function viewInventory() {
    setCrumbs("物料库存详情", "日常业务");
    const main = $("#main");
    if (!main) return;

    // 始终拉取最新的基础字典与「项目预留调控」项目清单（所有角色含设计师均可实时同步）
    if (PMCS.syncSapConfig) {
      await PMCS.syncSapConfig();
    }

    const pref = getViewPref("view_inventory", {});
    const reservedProjects = Array.from(new Set((state.reservedProjects || []).filter((x) => x && x !== "ALL")));
    const wantProj = pref.project_code || "ALL";
    let curProj = wantProj !== "ALL" && reservedProjects.includes(wantProj) ? wantProj : "ALL";
    let curQ = state.pickQuery || pref.q || "";
    let onlyStock = state.pickOnlyStock ? true : (pref.only_in_stock !== undefined ? !!pref.only_in_stock : false);
    let onlyTransit = !!pref.only_in_transit;
    let onlyResv = !!pref.only_reserved;
    let onlyUnp = state.pickOnlyUnposted ? true : (pref.only_unposted !== undefined ? !!pref.only_unposted : false);
    let partType = pref.part_type || "ALL";

    main.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title"><span class="page-title-row">物料库存详情 ${HelpTip("项目筛选仅列出「项目预留调控」中已配置预留的项目，选中后只展示该项目预留物料；点击物料编码查看完整档案")}</span></h1>
          <p class="page-sub">${Chip(LOC_NAMES[state.storageLoc] || state.storageLoc, "blue", "subtle")}</p>
        </div>
        <div class="page-actions">
          ${hasPerm("picking") ? `<button type="button" class="btn btn-primary" id="inv-new-pick">${ICONS.plus}<span>新建领料单</span></button>` : ""}
          <button type="button" class="btn" id="inv-ref">${ICONS.refresh}<span>刷新</span></button>
        </div>
      </div>

      <div class="toolbar">
        <div id="inv-sf-slot"></div>
        <select id="inv-proj" style="min-width:150px;" title="仅列出在「项目预留调控」中已设置预留的项目">
          <option value="ALL" ${curProj === "ALL" ? "selected" : ""}>全部物料</option>
          ${reservedProjects.map((p) => `<option value="${esc(p)}" ${p === curProj ? "selected" : ""}>预留项目：${esc(p)}</option>`).join("")}
        </select>
        <select id="inv-part" style="min-width:128px;">
          <option value="ALL">全部类型</option>
          <option value="标准件" ${partType === "标准件" ? "selected" : ""}>标准件</option>
          <option value="外购件" ${partType === "外购件" ? "selected" : ""}>外购件</option>
          <option value="外协件" ${partType === "外协件" ? "selected" : ""}>外协件</option>
          <option value="加工件" ${partType === "加工件" ? "selected" : ""}>加工件</option>
        </select>
        <label class="check"><input type="checkbox" id="inv-stock" ${onlyStock ? "checked" : ""}><span>仅看有库存</span></label>
        <label class="check"><input type="checkbox" id="inv-transit" ${onlyTransit ? "checked" : ""}><span>有在途</span></label>
        <label class="check"><input type="checkbox" id="inv-resv" ${onlyResv ? "checked" : ""}><span>有预留</span></label>
        <label class="check"><input type="checkbox" id="inv-unp" ${onlyUnp ? "checked" : ""}><span>有卡单</span></label>
        <button type="button" class="btn btn-sm btn-tonal" id="inv-go">查询</button>
        <button type="button" class="btn btn-sm" id="inv-reset">重置</button>
      </div>

      <div id="inv-dt"></div>`;

    enhanceCheckboxes(main);

    const sf = mountSearchField($("#inv-sf-slot"), {
      placeholder: "搜索物料编码 / SAP码 / 名称 / 型号…",
      value: curQ,
      width: "260px",
      onChange: (v) => {
        curQ = v.trim();
        state.pickQuery = curQ;
        setViewPref("view_inventory", { q: curQ });
      },
      onSubmit: () => loadData({ resetPage: true }),
    });

    let dt = null;
    let curItems = [];
    let invReqSeq = 0;
    const knownPartTypes = new Set(["标准件", "外购件", "外协件", "加工件"]);
    if (partType && partType !== "ALL") knownPartTypes.add(partType);

    dt = mountDataTable($("#inv-dt"), {
      stateKey: "inventory",
      serverSide: true,
      hideSearch: true,
      pageSize: 50,
      pageSizeOptions: [30, 50, 100, 200, 500],
      totalLabel: "匹配物料 SKU",
      rowKey: (r, i) => `${r.sap_code}_${i}`,
      columns: [
        {
          key: "design_code",
          label: "物料编码",
          render: (r) =>
            CellStack(
              `<button type="button" class="cell-link" data-inv-drawer="${esc(r.sap_code)}" data-tab="overview">${esc(r.design_code || r.sap_code || "-")}</button>`,
              esc(r.sap_code || "-"),
              { maxWidth: "148px", mono: true, subMono: true, title: `${r.design_code || ""} / ${r.sap_code || ""}` }
            ),
        },
        {
          key: "material_name",
          label: "物料名称",
          render: (r) => {
            const rawSpec = r.brand_model || r.spec;
            const sub = [rawSpec ? cleanSpec(rawSpec) : "", r.brand].filter(Boolean).join(" · ");
            return CellStack(esc(r.material_name || "-"), esc(sub || "-"), {
              maxWidth: "178px",
              title: [r.material_name, sub].filter(Boolean).join(" | "),
            });
          },
        },
        {
          key: "part_type",
          label: "类型",
          thClass: "hide-laptop",
          tdClass: "hide-laptop",
          filterVal: (r) => r.part_type || "(空白)",
          render: (r) => (r.part_type ? Chip(r.part_type, "neutral", "caption") : `<span class="muted">-</span>`),
        },
        {
          key: "sap_qty",
          label: "当前现货",
          thClass: "col-num",
          tdClass: "num",
          filterable: false,
          sortVal: (r) => Number(r.available_physical ?? r.sap_qty ?? 0),
          render: (r) => {
            const sapQ = Number(r.sap_qty || 0);
            const lkQ = Number(r.locked_qty || 0);
            const unpQ = Number(r.unposted_qty || 0);
            const avail = Number(r.available_physical ?? Math.max(0, sapQ - lkQ - unpQ));
            const tipAttr = (lkQ > 0 || unpQ > 0)
              ? ` data-tip="${esc(`SAP账面 ${fmt(sapQ)}${lkQ > 0 ? ` - 审锁 ${fmt(lkQ)}` : ""}${unpQ > 0 ? ` - 卡单 ${fmt(unpQ)}` : ""}`)}"`
              : "";
            return avail === 0
              ? `<span class="num num-zero"${tipAttr}>0</span>`
              : `<span${tipAttr}><span class="num">${fmt(avail)}</span> <small class="muted">${esc(r.unit || "")}</small></span>`;
          },
        },
        {
          key: "open_po_qty",
          label: "采购在途",
          thClass: "col-num",
          tdClass: "num",
          filterable: false,
          sortable: true,
          sortVal: (r) => Number(r.open_po_qty || 0),
          render: (r) =>
            Number(r.open_po_qty) > 0
              ? `<button type="button" class="link-num" data-inv-drawer="${esc(r.sap_code)}" data-tab="open_pos">${fmt(r.open_po_qty)}</button>`
              : `<span class="num num-zero">0</span>`,
        },
        {
          key: "other_reserved",
          label: "项目预留",
          thClass: "col-num",
          tdClass: "num",
          filterable: false,
          sortable: true,
          sortVal: (r) => Number(r.other_reserved || 0),
          render: (r) => {
            const v = Number(r.other_reserved || 0);
            if (v <= 0) return `<span class="num num-zero">0</span>`;
            const tip = curProj === "ALL" ? "全部项目预留合计（选项目后自动拆分）" : `非 ${curProj} 项目预留`;
            return `<span data-tip="${esc(tip)}">${Chip(fmt(v), "yellow", "caption")}</span>`;
          },
        },
        {
          key: "own_reserved",
          label: "本项目预留",
          thClass: "col-num",
          tdClass: "num",
          filterable: false,
          sortable: true,
          sortVal: (r) => Number(r.own_reserved || 0),
          render: (r) => {
            if (curProj === "ALL") return `<span class="num num-zero" data-tip="选择具体项目后显示">-</span>`;
            const ownR = Number(r.own_reserved || 0);
            if (ownR <= 0) return `<span class="num num-zero">0</span>`;
            const ownAlloc = Number(r.own_allocated_stock || 0);
            const ownPend = Number(r.own_pending_lock || 0);
            const tip = ownPend > 0
              ? `预留 ${fmt(ownR)} · 审锁 ${fmt(ownPend)} · 剩余实分 ${fmt(ownAlloc)}`
              : ownAlloc < ownR
              ? `预留 ${fmt(ownR)} · 实分 ${fmt(ownAlloc)}`
              : `预留 ${fmt(ownR)} · 现货充足`;
            return `<span data-tip="${esc(tip)}">${Chip(fmt(ownR), "blue", "caption")}</span>`;
          },
        },
        {
          key: "free_pool",
          label: "公共池可用",
          thClass: "col-num",
          tdClass: "num",
          filterable: false,
          sortable: true,
          sortVal: (r) => Number(r.free_pool || 0),
          render: (r) => {
            const fp = Number(r.free_pool || 0);
            const avail = Number(r.available_physical ?? Math.max(0, Number(r.sap_qty || 0) - Number(r.locked_qty || 0) - Number(r.unposted_qty || 0)));
            const tip = `净现货 ${fmt(avail)} · 公共池 ${fmt(fp)}`;
            return `<span class="num ${fp > 0 ? "num-ok" : "num-zero"}" data-tip="${esc(tip)}">${fmt(fp)}</span>`;
          },
        },
        {
          key: "max_for_project",
          label: "公共可领",
          thClass: "col-num",
          tdClass: "num",
          filterable: false,
          sortable: true,
          sortVal: (r) => Number(r.max_for_project || 0),
          render: (r) => {
            const maxP = Number(r.max_for_project || 0);
            const fp = Number(r.free_pool || 0);
            const ownR = Number(r.own_reserved || 0);
            const ownAlloc = Number(r.own_allocated_stock || 0);
            const ownPend = Number(r.own_pending_lock || 0);
            const isProj = curProj !== "ALL";
            if (!isProj) {
              return `<span class="num ${maxP > 0 ? "num-ok" : "num-zero"}" data-tip="公共池可领（选项目后含本项目预留）">${fmt(maxP)}</span>`;
            }
            let sub = "";
            if (ownPend > 0) {
              sub = `<span style="color:var(--color-text-warning-primary, #b45309);">审锁 ${fmt(ownPend)}</span>`;
            } else if (ownR > 0 && ownAlloc < ownR) {
              sub = `<span style="color:var(--color-text-warning-primary, #b45309);">实分 ${fmt(ownAlloc)}/${fmt(ownR)}</span>`;
            } else if (ownAlloc > 0 && fp > 0) {
              sub = `预${fmt(ownAlloc)}+公${fmt(fp)}`;
            }
            const tip = `${curProj} 可领 ${fmt(maxP)}（预留实分 ${fmt(ownAlloc)} + 公共池 ${fmt(fp)}${ownPend > 0 ? `，审锁 ${fmt(ownPend)}` : ""}）`;
            return `<div data-tip="${esc(tip)}">${CellStack(
              `<span class="num ${maxP > 0 ? "num-ok" : "num-zero"}">${fmt(maxP)}</span>`,
              sub,
              { maxWidth: "92px" }
            )}</div>`;
          },
        },
        {
          key: "unposted_cnt",
          label: "未过账卡单",
          sortVal: (r) => Number(r.unposted_cnt || 0),
          filterVal: (r) => (Number(r.unposted_cnt) > 0 ? "有卡单" : "无"),
          render: (r) =>
            Number(r.unposted_cnt) > 0
              ? `<button type="button" class="chip chip-caption chip-rose chip-click" data-inv-drawer="${esc(r.sap_code)}" data-tab="unposted">${r.unposted_cnt}单(${fmt(r.unposted_qty)})</button>`
              : `<span class="num-zero">无</span>`,
        },
        {
          key: "_ops",
          label: "操作",
          thClass: "ops",
          tdClass: "ops",
          filterable: false,
          render: (r) => `
            <div class="row-ops">
              ${hasPerm("picking") ? `<button type="button" class="btn btn-xs btn-tonal" data-inv-pick="${esc(r.sap_code)}">领料</button>` : ""}
              <button type="button" class="btn-icon-sm" data-inv-drawer="${esc(r.sap_code)}" data-tab="overview" data-tip="查看物料详情">${ICONS.eye}</button>
            </div>`,
        },
      ],
      rows: [],
      totalRows: 0,
      onQueryChange: (qState) => loadData({ queryState: qState, preserveState: true }),
      onAfterRender: (bodyEl) => {
        const effProj = curProj !== "ALL" ? curProj : (state.pickProject || getProjectChoices()[0] || "HB");
        bodyEl.querySelectorAll("[data-inv-drawer]").forEach((btn) => {
          btn.onclick = () =>
            openMaterialDetailDrawer(btn.dataset.invDrawer, btn.dataset.tab || "overview", {
              projectCode: effProj,
              storageLoc: state.storageLoc,
              onDone: () => loadData({ preserveState: true }),
            });
        });
        bodyEl.querySelectorAll("[data-inv-pick]").forEach((btn) => {
          btn.onclick = () => {
            const row = curItems.find((x) => x.sap_code === btn.dataset.invPick);
            if (row) openPickingFlowModal(() => loadData({ preserveState: true }), { initialMaterial: row, projectCode: effProj });
          };
        });
      },
    });

    async function loadData(opts = {}) {
      curQ = (sf ? sf.getValue() : curQ).trim();
      curProj = $("#inv-proj").value || "ALL";
      partType = $("#inv-part").value || "ALL";
      onlyStock = $("#inv-stock").checked;
      onlyTransit = $("#inv-transit").checked;
      onlyResv = $("#inv-resv").checked;
      onlyUnp = $("#inv-unp").checked;

      state.pickQuery = curQ;
      if (curProj !== "ALL") state.pickProject = curProj;
      state.pickOnlyStock = onlyStock;
      state.pickOnlyUnposted = onlyUnp;
      setViewPref("view_inventory", {
        q: curQ,
        project_code: curProj,
        part_type: partType,
        only_in_stock: onlyStock,
        only_in_transit: onlyTransit,
        only_reserved: onlyResv,
        only_unposted: onlyUnp,
      });

      if (opts.clearFilters && dt) dt.clearColFilters({ silent: true });
      if (opts.resetPage && dt) dt.setPage(1);
      const qst = opts.queryState || (dt ? dt.getState() : { page: 1, pageSize: 50, sortKey: "", sortDir: "desc", colFilters: {} });
      const reqId = ++invReqSeq;

      const isProjScoped = curProj !== "ALL";
      const invDtEl = $("#inv-dt");
      if (invDtEl) {
        const othLbl = invDtEl.querySelector('[data-sort-col="other_reserved"] > span:first-child');
        const maxLbl = invDtEl.querySelector('[data-sort-col="max_for_project"] > span:first-child');
        if (othLbl) othLbl.textContent = isProjScoped ? "他项预留" : "项目预留";
        if (maxLbl) maxLbl.textContent = isProjScoped ? "本项目可领" : "公共可领";
      }
      const qs = new URLSearchParams({
        q: curQ,
        storage_loc: state.storageLoc,
        project_code: isProjScoped ? curProj : "",
        only_in_stock: String(onlyStock),
        only_in_transit: String(onlyTransit),
        only_reserved: String(onlyResv),
        only_project_reserved: String(isProjScoped),
        only_unposted: String(onlyUnp),
        part_type: partType,
        page: String(opts.resetPage ? 1 : qst.page || 1),
        page_size: String(qst.pageSize || 50),
        sort_by: qst.sortKey || "",
        sort_dir: qst.sortDir || "desc",
      });
      if (qst.colFilters && Object.keys(qst.colFilters).length > 0) {
        qs.set("col_filters", JSON.stringify(qst.colFilters));
      }
      let res;
      try {
        res = await api(`/api/materials/search?${qs.toString()}`);
      } catch (err) {
        toast(err.message || "查询物料库存失败", "error");
        return;
      }
      if (reqId !== invReqSeq) return;
      const items = res.items || [];
      curItems = items;

      const ptSel = $("#inv-part");
      if (ptSel) {
        (res.part_types || []).forEach((t) => { if (t) knownPartTypes.add(t); });
        items.forEach((x) => { if (x.part_type) knownPartTypes.add(x.part_type); });
        const allPts = Array.from(knownPartTypes);
        ptSel.innerHTML = `<option value="ALL">全部类型</option>` + allPts.map((t) => `<option value="${esc(t)}" ${t === partType ? "selected" : ""}>${esc(t)}</option>`).join("");
      }

      dt.setRows(items, {
        total: res.total ?? items.length,
        page: res.page ?? (opts.resetPage ? 1 : qst.page || 1),
        facets: res.facets || undefined,
        preserveState: !!opts.preserveState,
      });
    }

    $("#inv-go").onclick = () => loadData({ resetPage: true });
    $("#inv-ref").onclick = () => loadData({ preserveState: true });
    $("#inv-proj").onchange = () => loadData({ clearFilters: true, resetPage: true });
    $("#inv-part").onchange = () => loadData({ clearFilters: true, resetPage: true });
    ["#inv-stock", "#inv-transit", "#inv-resv", "#inv-unp"].forEach((id) => {
      if ($(id)) $(id).onchange = () => loadData({ clearFilters: true, resetPage: true });
    });
    $("#inv-reset").onclick = () => {
      $("#inv-proj").value = "ALL";
      $("#inv-part").value = "ALL";
      $("#inv-stock").checked = false;
      $("#inv-transit").checked = false;
      $("#inv-resv").checked = false;
      $("#inv-unp").checked = false;
      if (sf) sf.setValue("");
      curQ = "";
      loadData({ clearFilters: true, resetPage: true });
    };
    if ($("#inv-new-pick")) {
      $("#inv-new-pick").onclick = () =>
        openPickingFlowModal(() => loadData({ preserveState: true }), {
          projectCode: curProj !== "ALL" ? curProj : (state.pickProject || getProjectChoices()[0] || "HB"),
        });
    }

    await loadData();
  }

  // ==================== 4. Picking Flows View ====================
  function groupPermitsIntoFlows(items) {
    const map = new Map();
    (items || []).forEach((it) => {
      const fkey = (it.rpa_batch_id || "").trim() || it.permit_no;
      if (!map.has(fkey)) {
        map.set(fkey, {
          flow_no: fkey,
          batchId: (it.rpa_batch_id || "").trim(),
          isBatch: !!(it.rpa_batch_id || "").trim(),
          lines: [],
        });
      }
      map.get(fkey).lines.push(it);
    });

    const flows = [];
    map.forEach((grp) => {
      const lines = grp.lines;
      const head = lines[0] || {};
      const totalQty = lines.reduce((s, x) => s + Number(x.req_qty || 0), 0);
      const rpaSt = lines.find((x) => x.rpa_status)?.rpa_status || head.rpa_status || "";
      const permitSt = head.status || "QUEUED";

      const lineRank = {
        RUNNING: 1,
        FAILED: 2,
        WAIT_APPROVAL: 3,
        QUEUED: 4,
        DRAFT: 5,
        SUCCESS: 6,
        EXPIRED: 7,
        CANCELLED: 8,
      };
      let flowStatus = "CANCELLED";
      let bestRank = 99;
      lines.forEach((ln) => {
        const lSt = String(ln.status || "QUEUED").toUpperCase();
        const lRpa = String(ln.rpa_status || "").toUpperCase();
        let eff = "QUEUED";
        if (lRpa === "RUNNING" || lSt === "RUNNING") eff = "RUNNING";
        else if (lRpa === "FAILED" || lSt === "FAILED") eff = "FAILED";
        else if (lSt === "SUCCESS" || lSt === "EXPIRED" || lSt === "CANCELLED") eff = lSt;
        else if (lSt === "DRAFT") eff = "DRAFT";
        else if (lRpa === "WAIT_APPROVAL" || (ln.sap_pick_no && (lSt === "QUEUED" || lSt === "LOCKED"))) eff = "WAIT_APPROVAL";
        else eff = "QUEUED";
        const rk = lineRank[eff] || 99;
        if (rk < bestRank) {
          bestRank = rk;
          flowStatus = eff;
        }
      });

      flows.push({
        ...grp,
        flowStatus,
        permitSt,
        rpaSt,
        totalQty,
        project_code: head.project_code || "",
        storage_loc: head.storage_loc || "",
        order_no: head.order_no || "",
        applicant_name: head.applicant_name || "",
        sap_pick_no: lines.find((x) => x.sap_pick_no)?.sap_pick_no || "",
        sap_doc_no: lines.find((x) => x.sap_doc_no)?.sap_doc_no || "",
        sap_pdf_path: lines.find((x) => x.sap_pdf_path)?.sap_pdf_path || "",
        sap_approval_status: lines.find((x) => x.sap_approval_status)?.sap_approval_status || "",
        has_pdf: lines.some((x) => !!x.has_pdf || !!x.sap_pdf_path),
        can_export_pdf: lines.some((x) => !!x.can_export_pdf),
        sap_error_msg: lines.find((x) => x.sap_error_msg)?.sap_error_msg || "",
        rpa_step_msg: head.rpa_step_msg || "",
        rpa_queue_pos: Number(head.rpa_queue_pos || 0),
        created_at: head.created_at || "",
      });
    });
    return flows;
  }

  function flowStatusChip(r) {
    const sapAppr = String(r.sap_approval_status || "").trim();
    const isApprovedPendingPost =
      !!r.sap_pick_no &&
      !["SUCCESS", "CANCELLED", "EXPIRED"].includes(r.flowStatus) &&
      (sapAppr.toUpperCase() === "APPROVED" || sapAppr === "批准" || sapAppr.includes("已批准"));
    if (isApprovedPendingPost) {
      return Chip("已批准·待过账", "ok", "caption", r.rpa_step_msg || r.sap_error_msg || "SAP 审批已通过，仓库在 SAP 过账发货同步后系统将自动核销");
    }
    const map = {
      DRAFT: ["待手动执行", "purple"],
      QUEUED: ["待 SAP 执行", "sky"],
      RUNNING: ["SAP 执行中", "blue"],
      WAIT_APPROVAL: ["已建单·待审批", "amber"],
      FAILED: ["SAP 执行失败", "red"],
      SUCCESS: ["已过账核销", "lime"],
      CANCELLED: ["已取消", "neutral"],
      EXPIRED: ["已过期", "gray"],
    };
    const [lbl, clr] = map[r.flowStatus] || [r.flowStatus, "neutral"];
    return Chip(lbl, clr, "caption", r.rpa_step_msg || r.sap_error_msg || "");
  }

  async function openUploadPermitPdfModal(flowRow, onDone) {
    const targetPermitNo = flowRow.lines[0]?.permit_no || flowRow.flow_no;
    const m = openModal({
      title: "手动补传 SAP 领料单 PDF",
      subtitle: `流程单：${flowRow.flow_no}${flowRow.sap_pick_no ? ` · SAP 单号：${flowRow.sap_pick_no}` : ""}`,
      size: "sm",
      body: `
        <div class="bui-dropzone" id="pf-pdf-dz">
          <input type="file" accept=".pdf,application/pdf" class="hidden">
          ${ICONS.upload}
          <h4>点击或拖拽上传领料单 PDF 文件</h4>
          <p>上传后将自动更新该流程单的审批状态为“批准”</p>
        </div>`,
      footer: `<button type="button" class="btn" id="pf-pdf-cancel">关闭</button>`,
    });
    if (!m) return;
    $("#pf-pdf-cancel").onclick = closeModal;
    bindFileDropzone($("#pf-pdf-dz"), async (file) => {
      const fd = new FormData();
      fd.append("file", file);
      try {
        await api(`/api/permits/${encodeURIComponent(targetPermitNo)}/upload-pdf`, {
          method: "POST",
          body: fd,
        });
        toast("领料单 PDF 补传成功", "ok");
        closeModal();
        if (typeof onDone === "function") await onDone();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  async function viewPicking() {
    setCrumbs("领料申请与提单", "日常业务");
    const main = $("#main");
    if (!main) return;

    if (PMCS.syncSapConfig) {
      await PMCS.syncSapConfig();
    }
    const projects = getProjectChoices();
    const expanded = new Set();
    let curStatus = "ALL";
    let curProj = "ALL";
    let curQ = "";
    let page = 1;
    let pageSize = Number(getViewPref("dt_picking_flows", {}).pageSize) || 50;
    let allFlows = [];

    main.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title"><span class="page-title-row">领料申请与提单 ${HelpTip("点击流程单号或查看图标可在右侧抽屉查看完整物料明细、SAP 审批进度与报错详情")}</span></h1>
        </div>
        <div class="page-actions">
          <button type="button" class="btn btn-primary" id="pf-new">${ICONS.plus}<span>新建领料单</span></button>
        </div>
      </div>

      <div id="pf-borrow-notice"></div>

      <div class="toolbar">
        <select id="pf-status" style="min-width:150px;">
          <option value="ALL">全部状态</option>
          <option value="DRAFT">待手动执行（暂未推 SAP）</option>
          <option value="QUEUED">待 SAP 执行</option>
          <option value="RUNNING">SAP 执行中</option>
          <option value="WAIT_APPROVAL">已建单·待审批</option>
          <option value="FAILED">SAP 执行失败</option>
          <option value="SUCCESS">已过账核销</option>
          <option value="EXPIRED">已过期</option>
          <option value="CANCELLED">已取消</option>
        </select>
        <select id="pf-proj" style="min-width:130px;">
          <option value="ALL">全部项目</option>
          ${projects.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("")}
        </select>
        <div id="pf-sf-slot"></div>
        <button type="button" class="btn btn-sm btn-tonal" id="pf-go">查询</button>
        <button type="button" class="btn btn-sm" id="pf-reset">重置</button>
      </div>

      <div class="dt-card" id="pf-card">
        <div class="dt-toolbar">
          <div class="dt-total"><small>领料流程单</small><b id="pf-cnt">0 条</b></div>
          <div class="dt-controls">
            <a class="btn btn-sm" id="pf-export-sap" href="javascript:void(0)" data-auth-href="/api/permits/export-sap-template?status=DRAFT,QUEUED" data-auth-mode="download" data-auth-name="SAP领料导入模板.xlsx" data-tip="导出草稿与待执行领料单为 SAP 模板">${ICONS.fileText}<span>导出 SAP 模板</span></a>
            <button type="button" class="btn btn-sm" id="pf-refresh">${ICONS.refresh}<span>刷新</span></button>
          </div>
        </div>
        <div class="dt-scroll">
          <table class="tbl bui-table tbl-fixed">
            <thead>
              <tr>
                <th style="min-width:136px;">流程单号</th>
                <th style="min-width:142px;">物料摘要</th>
                <th style="min-width:86px;">项目 / 库位</th>
                <th class="hide-laptop" style="min-width:86px;">生产订单</th>
                <th class="col-num" style="min-width:48px;">数量</th>
                <th class="hide-laptop" style="min-width:64px;">申请人</th>
                <th class="col-status-nowrap" style="min-width:112px;white-space:nowrap;">状态</th>
                <th style="min-width:118px;white-space:nowrap;">SAP 单号</th>
                <th class="ops" style="min-width:116px;">操作</th>
              </tr>
            </thead>
            <tbody id="pf-body"></tbody>
          </table>
        </div>
        <div class="dt-pager" id="pf-pager"></div>
      </div>`;

    const sf = mountSearchField($("#pf-sf-slot"), {
      placeholder: "搜索流程单 / 物料 / 订单 / 申请人…",
      width: "240px",
      onChange: (v) => { curQ = v.trim(); },
      onSubmit: () => loadData({ resetPage: true }),
    });

    const canConfirmRole = isAdmin() || state.user?.role === "WAREHOUSE";

    async function handleCancelFlow(r, triggerBtn = null) {
      const ok = await openConfirmModal({
        title: "取消领料流程单",
        message: `确定取消流程单 ${r.flow_no}（共 ${r.lines.length} 项物料）吗？`,
        detail: "取消后将立即释放该单锁定的配额。",
        confirmText: "确认取消整单",
        tone: "danger",
      });
      if (!ok) return;
      await withButtonLock(triggerBtn, async () => {
        try {
          const url = r.isBatch
            ? `/api/permits/batch/${encodeURIComponent(r.batchId)}/cancel`
            : `/api/permits/${encodeURIComponent(r.lines[0].permit_no)}/cancel`;
          await api(url, { method: "POST" });
          toast(`流程单 ${r.flow_no} 已取消`, "ok");
          closeDrawer();
          await Promise.all([loadData(), loadApprovedBorrowNotice()]);
        } catch (err) {
          toast(err.message, "error");
        }
      }, "取消中…");
    }

    async function handleDispatchFlow(r, triggerBtn = null) {
      const ok = await openConfirmModal({
        title: "立即执行 SAP 领料",
        message: `确定将流程单 ${r.flow_no}（共 ${r.lines.length} 项物料，合计 ${fmt(r.totalQty)}）立即推入 SAP 自动领料队列吗？`,
        confirmText: "立即执行",
      });
      if (!ok) return;
      await withButtonLock(triggerBtn, async () => {
        try {
          const res = await api(`/api/permits/batch/${encodeURIComponent(r.flow_no)}/dispatch-sap`, { method: "POST" });
          toast(res.message || `流程单 ${r.flow_no} 已推入 SAP 领料队列`, "ok");
          closeDrawer();
          if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
          await loadData();
        } catch (e) {
          if (e.payload && e.payload.code === "MISSING_SAP_CRED") {
            toast(e.message || "尚未绑定个人 SAP 凭证，请先点击左下角头像绑定 SAP 账号密码", "warn");
          } else {
            toast(e.message, "error");
          }
        }
      }, "提交中…");
    }

    function openPickingDetailDrawer(r) {
      const isTerminal = ["SUCCESS", "CANCELLED", "EXPIRED"].includes(r.flowStatus);
      const canCancel = isAdmin() || r.lines.every((l) => Number(l.applicant_id) === Number(state.user?.id));
      const canUploadPdf = !!(r.sap_pick_no && !r.sap_pdf_path && canConfirmRole);
      const sapNo = r.sap_pick_no || r.sap_doc_no || "";
      const sapAppr = String(r.sap_approval_status || "").trim();
      const canExportPdf = Boolean(
        r.can_export_pdf ||
        r.sap_pdf_path ||
        r.has_pdf ||
        sapAppr === "批准" ||
        sapAppr === "待打印PDF" ||
        sapAppr === "已批准" ||
        sapAppr.toUpperCase() === "APPROVED" ||
        r.flowStatus === "SUCCESS"
      );

      const bodyHtml = `
        <div class="dr-kv-grid">
          <div class="dr-kv"><small>流程单号</small><b class="mono">${esc(r.flow_no)}</b></div>
          <div class="dr-kv"><small>创建时间</small><span class="tabular-nums">${esc((r.created_at || "-").slice(0, 19))}</span></div>
          <div class="dr-kv"><small>项目 / 库位</small><div class="cell-tags">${Chip(r.project_code || "-", "blue", "caption")}${Chip(r.storage_loc || "-", "neutral", "caption")}</div></div>
          <div class="dr-kv"><small>生产订单</small><span class="mono">${esc(r.order_no || "-")}</span></div>
          <div class="dr-kv"><small>申请人</small><span>${esc(r.applicant_name || "-")}</span></div>
          <div class="dr-kv"><small>合计数量</small><b class="num tabular-nums">${fmt(r.totalQty)}（共 ${r.lines.length} 项）</b></div>
          <div class="dr-kv"><small>执行状态</small><div>${flowStatusChip(r)}${r.rpa_queue_pos > 0 && r.flowStatus === "QUEUED" ? ` <span class="muted" style="font-size:12px;">队列第 ${r.rpa_queue_pos} 位</span>` : ""}</div></div>
          <div class="dr-kv"><small>SAP 审批进度</small><span>${esc(r.sap_approval_status || "-")}</span></div>
          <div class="dr-kv full"><small>SAP 领料单号</small><div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <b class="mono">${esc(sapNo || "-")}</b>
            ${sapNo ? renderSapPickPdfButtons(sapNo, !!(r.sap_pdf_path || r.has_pdf), r.lines[0]?.plant || state.sapDefaults?.default_plant || "3300", canExportPdf, r.sap_approval_status) : ""}
          </div></div>
        </div>
        ${!isTerminal && canExportPdf && r.flowStatus !== "DRAFT" ? `<div style="margin:10px 0 6px;padding:8px 12px;border-radius:8px;background:var(--color-status-blue-bg);color:var(--color-status-blue-fg);font-size:12px;">自动核销说明：仓库在 SAP 完成过账发货并同步《物料数据汇总》后，系统将自动完成核销并核减项目预留，无需手动核销。</div>` : ""}
        ${r.sap_error_msg ? `<div class="dr-sec-title">SAP 异常详情</div><div class="dr-err-box">${esc(r.sap_error_msg)}</div>` : ""}
        <div class="dr-sec-title"><span>物料明细（共 ${r.lines.length} 项）</span></div>
        <div class="tbl-shell"><div class="tbl-in">
          <table class="batch-mini-tbl picking-detail-tbl">
            <thead><tr><th>#</th><th>物料编码 / SAP</th><th>物料名称</th><th>库位</th><th>批次</th><th>数量</th><th>备注</th></tr></thead>
            <tbody>
              ${r.lines
                .map(
                  (l, idx) => `
                <tr>
                  <td class="col-nowrap">${idx + 1}</td>
                  <td class="col-code-nowrap"><div class="code-mat">${esc(l.design_code || l.sap_code)}</div><div class="code-des">${esc(l.sap_code)}</div></td>
                  <td class="col-mat-name">${esc(l.material_name || "-")}</td>
                  <td class="col-nowrap">${esc(l.storage_loc || "-")}</td>
                  <td class="mono col-nowrap">${esc(l.batch_no || "-")}</td>
                  <td class="num col-nowrap">${fmt(l.req_qty)}</td>
                  <td class="muted">${esc(l.remark || "-")}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div></div>`;

      const canDispatch = r.flowStatus === "DRAFT" && canCancel;
      const footerHtml = `
        ${!isTerminal && canCancel ? `<button type="button" class="btn btn-sm btn-danger-outline" id="dr-pf-can" style="margin-right:auto;">取消整单</button>` : ""}
        <a class="btn btn-sm" href="javascript:void(0)" data-auth-href="/api/permits/${encodeURIComponent(r.flow_no)}/sap-excel" data-auth-mode="download" data-auth-name="${esc(r.flow_no)}_SAP导入表.xlsx">${ICONS.fileText}<span>下载 SAP 表</span></a>
        ${r.sap_pdf_path ? `<a class="btn btn-sm" href="javascript:void(0)" data-auth-href="/api/permits/${encodeURIComponent(r.flow_no)}/pdf" data-auth-mode="open" data-auth-name="${esc(r.flow_no)}.pdf">${ICONS.download}<span>查看已归档 PDF</span></a>` : ""}
        ${canUploadPdf ? `<button type="button" class="btn btn-sm" id="dr-pf-pdf">${ICONS.upload}<span>补传 PDF</span></button>` : ""}
        ${canDispatch ? `<button type="button" class="btn btn-sm btn-primary" id="dr-pf-dispatch">立即执行 SAP 领料</button>` : ""}`;

      const dr = openDrawer({
        title: `领料流程单 ${r.flow_no}`,
        subtitle: `${r.project_code || "-"} · ${r.applicant_name || "-"} · 共 ${r.lines.length} 项`,
        size: "xl",
        body: bodyHtml,
        footer: footerHtml,
      });
      if (dr && dr.bodyEl) bindSapPickPdfButtons(dr.bodyEl, loadData);
      if (dr && dr.footEl) {
        const canBtn = dr.footEl.querySelector("#dr-pf-can");
        const pdfBtn = dr.footEl.querySelector("#dr-pf-pdf");
        const dispBtn = dr.footEl.querySelector("#dr-pf-dispatch");
        if (canBtn) canBtn.onclick = () => handleCancelFlow(r, canBtn);
        if (pdfBtn) pdfBtn.onclick = () => openUploadPermitPdfModal(r, () => { closeDrawer(); loadData(); });
        if (dispBtn) dispBtn.onclick = () => handleDispatchFlow(r, dispBtn);
      }
    }

    function renderFlowsTable() {
      const filtered =
        curStatus === "ALL" ? allFlows : allFlows.filter((r) => r.flowStatus === curStatus);
      const total = filtered.length;
      const totalPages = Math.max(1, Math.ceil(total / pageSize));
      if (page > totalPages) page = totalPages;
      if (page < 1) page = 1;
      const start = (page - 1) * pageSize;
      const slice = filtered.slice(start, start + pageSize);

      if ($("#pf-cnt")) $("#pf-cnt").textContent = `${total} 条流程单`;
      const bodyEl = $("#pf-body");
      if (!bodyEl) return;

      if (!slice.length) {
        bodyEl.innerHTML = `<tr class="dt-empty-row"><td colspan="9" style="text-align:center;" class="muted">暂无匹配的领料流程单</td></tr>`;
      } else {
        bodyEl.innerHTML = slice
          .map((r) => {
            const head = r.lines[0] || {};
            const isMulti = r.lines.length > 1;
            const isTerminal = ["SUCCESS", "CANCELLED", "EXPIRED"].includes(r.flowStatus);
            const sapNo = r.sap_pick_no || r.sap_doc_no || "";
            const stTip = [
              r.rpa_queue_pos > 0 && r.flowStatus === "QUEUED" ? `队列第 ${r.rpa_queue_pos} 位` : "",
              r.sap_approval_status ? `SAP状态：${r.sap_approval_status}` : "",
              r.sap_error_msg ? `异常：${r.sap_error_msg}` : "",
            ].filter(Boolean).join(" · ");

            let primaryBtn = "";
            const canDispatchRow = r.flowStatus === "DRAFT" && (isAdmin() || r.lines.every((l) => Number(l.applicant_id) === Number(state.user?.id)));
            const rowAppr = String(r.sap_approval_status || "").trim();
            const canExportRow = Boolean(
              r.can_export_pdf ||
              r.sap_pdf_path ||
              r.has_pdf ||
              rowAppr === "批准" ||
              rowAppr === "待打印PDF" ||
              rowAppr === "已批准" ||
              rowAppr.toUpperCase() === "APPROVED" ||
              r.flowStatus === "SUCCESS"
            );
            if (canDispatchRow) {
              primaryBtn = `<button type="button" class="btn btn-xs btn-tonal" data-pf-dispatch="${esc(r.flow_no)}" data-tip="立即推入 SAP 队列执行领料">执行 SAP</button>`;
            } else if (r.sap_pdf_path) {
              primaryBtn = `<a class="btn btn-xs btn-tonal" href="javascript:void(0)" data-auth-href="/api/permits/${encodeURIComponent(r.flow_no)}/pdf" data-auth-mode="open" data-auth-name="${esc(r.flow_no)}.pdf">PDF</a>`;
            } else if (sapNo && canExportRow) {
              primaryBtn = `<button type="button" class="btn btn-xs btn-tonal" data-sap-fetch="${esc(sapNo)}" data-sap-plant="${esc(head.plant || state.sapDefaults?.default_plant || "3300")}" data-tip="调用 SAP 导出并查看 ${esc(sapNo)} PDF">导出</button>`;
            }

            return `
              <tr data-pf-row="${esc(r.flow_no)}">
                <td>
                  ${CellStack(
                    `<button type="button" class="cell-link" data-pf-view="${esc(r.flow_no)}">${esc(r.flow_no)}</button>${isMulti ? `<span class="cell-badge-cnt">${r.lines.length}项</span>` : ""}`,
                    esc((r.created_at || "").slice(5, 16)),
                    { maxWidth: "152px", mono: true, title: `${r.flow_no} · ${r.created_at || ""}` }
                  )}
                </td>
                <td>
                  ${CellStack(
                    `${esc(head.design_code || head.sap_code || "-")}${isMulti ? ` 等${r.lines.length}项` : ""}`,
                    esc(head.material_name || "-"),
                    { maxWidth: "138px", mono: true, title: `${head.design_code || head.sap_code || ""} ${head.material_name || ""}` }
                  )}
                </td>
                <td>
                  <div class="cell-tags">
                    ${Chip(r.project_code || "-", "neutral", "caption")}
                    ${Chip(r.storage_loc || "-", "neutral", "caption")}
                  </div>
                </td>
                <td class="hide-laptop">${CellTrunc(r.order_no || "-", { maxWidth: "88px", mono: true })}</td>
                <td class="num tabular-nums${Number(r.totalQty || 0) === 0 ? " num-zero" : ""}">${fmt(r.totalQty)}</td>
                <td class="hide-laptop">${CellTrunc(r.applicant_name || "-", { maxWidth: "66px" })}</td>
                <td class="col-status-nowrap">
                  <span ${stTip ? `data-tip="${esc(stTip)}"` : ""} style="cursor:${r.sap_error_msg ? "pointer" : "default"};" ${r.sap_error_msg ? `data-pf-view="${esc(r.flow_no)}"` : ""}>
                    ${flowStatusChip(r)}
                  </span>
                </td>
                <td>
                  ${sapNo
                    ? `<div class="cell-tags">
                         <span class="code-sap" title="${esc(sapNo)}">${esc(sapNo)}</span>
                         ${r.sap_pdf_path ? Chip("PDF", "lime", "caption") : ""}
                       </div>`
                    : `<span class="muted">-</span>`}
                </td>
                <td class="ops">
                  <div class="row-ops">
                    ${primaryBtn}
                    ${sapNo && canExportRow ? `<button type="button" class="btn-icon-sm" data-sap-print-paper="${esc(sapNo)}" data-sap-plant="${esc(head.plant || state.sapDefaults?.default_plant || "3300")}" data-tip="打印纸质领料单 ${esc(sapNo)}（发送至实体打印机）">${ICONS.printer}</button>` : ""}
                    <button type="button" class="btn-icon-sm" data-pf-view="${esc(r.flow_no)}" data-tip="查看明细与执行详情">${ICONS.eye}</button>
                    <button type="button" class="btn-icon-sm" data-pf-more="${esc(r.flow_no)}" data-tip="更多操作">${ICONS.more}</button>
                  </div>
                </td>
              </tr>`;
          })
          .join("");
      }

      const pagerEl = $("#pf-pager");
      if (pagerEl) {
        if (total === 0) {
          pagerEl.classList.add("hidden");
          pagerEl.innerHTML = "";
        } else {
        pagerEl.classList.remove("hidden");
        const from = total ? start + 1 : 0;
        const to = Math.min(total, start + pageSize);
        const pfSizes = [20, 50, 100, 200];
        pagerEl.innerHTML = `
          <div class="dt-pager-left">
            <span>显示第 ${from.toLocaleString()} - ${to.toLocaleString()} 条，共 ${total.toLocaleString()} 条</span>
            <label class="dt-psize">
              <span>每页</span>
              <select id="pf-psize">
                ${pfSizes.map((n) => `<option value="${n}" ${n === pageSize ? "selected" : ""}>${n} 条</option>`).join("")}
              </select>
            </label>
          </div>
          <div class="dt-pages">
            <button type="button" class="dt-pg-btn" id="pf-prev" ${page <= 1 ? "disabled" : ""}>上一页</button>
            <span style="padding:0 8px;">${page} / ${totalPages}</span>
            <button type="button" class="dt-pg-btn" id="pf-next" ${page >= totalPages ? "disabled" : ""}>下一页</button>
            ${
              totalPages > 1
                ? `<span class="dt-jump">跳至 <input type="number" min="1" max="${totalPages}" value="${page}" id="pf-jump" aria-label="跳转页码"> / ${totalPages} 页</span>`
                : ""
            }
          </div>`;
        if ($("#pf-psize")) {
          $("#pf-psize").onchange = (e) => {
            pageSize = Number(e.target.value) || 50;
            setViewPref("dt_picking_flows", { pageSize });
            page = 1;
            renderFlowsTable();
          };
        }
        if ($("#pf-prev")) $("#pf-prev").onclick = () => { if (page > 1) { page--; renderFlowsTable(); } };
        if ($("#pf-next")) $("#pf-next").onclick = () => { if (page < totalPages) { page++; renderFlowsTable(); } };
        const pfJump = $("#pf-jump");
        if (pfJump) {
          const doJump = () => {
            let np = parseInt(pfJump.value, 10);
            if (Number.isNaN(np)) { pfJump.value = String(page); return; }
            np = Math.max(1, Math.min(totalPages, np));
            if (np !== page) { page = np; renderFlowsTable(); }
            else pfJump.value = String(page);
          };
          pfJump.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); doJump(); } };
          pfJump.onchange = doJump;
        }
        }
      }

      bindSapPickPdfButtons(bodyEl, loadData);

      bodyEl.querySelectorAll("[data-pf-view]").forEach((el) => {
        el.onclick = () => {
          const r = allFlows.find((x) => x.flow_no === el.dataset.pfView);
          if (r) openPickingDetailDrawer(r);
        };
      });

      bodyEl.querySelectorAll("[data-pf-dispatch]").forEach((btn) => {
        btn.onclick = () => {
          const r = allFlows.find((x) => x.flow_no === btn.dataset.pfDispatch);
          if (r) handleDispatchFlow(r, btn);
        };
      });

      bodyEl.querySelectorAll("[data-pf-more]").forEach((btn) => {
        btn.onclick = (ev) => {
          ev.stopPropagation();
          const r = allFlows.find((x) => x.flow_no === btn.dataset.pfMore);
          if (!r) return;
          const isTerminal = ["SUCCESS", "CANCELLED", "EXPIRED"].includes(r.flowStatus);
          const canCancel = isAdmin() || r.lines.every((l) => Number(l.applicant_id) === Number(state.user?.id));
          const canUploadPdf = !!(r.sap_pick_no && !r.sap_pdf_path && canConfirmRole);
          const sapNo = r.sap_pick_no || r.sap_doc_no || "";
          const canDispatchMenu = r.flowStatus === "DRAFT" && canCancel;
          const menuAppr = String(r.sap_approval_status || "").trim();
          const canExportMenu = Boolean(
            r.can_export_pdf ||
            r.sap_pdf_path ||
            r.has_pdf ||
            menuAppr === "批准" ||
            menuAppr === "待打印PDF" ||
            menuAppr === "已批准" ||
            menuAppr.toUpperCase() === "APPROVED" ||
            r.flowStatus === "SUCCESS"
          );
          const menuItems = [
            canDispatchMenu ? { label: "立即执行 SAP 领料", icon: ICONS.send || ICONS.refresh, onClick: () => handleDispatchFlow(r) } : null,
            { label: "查看明细详情", icon: ICONS.eye, onClick: () => openPickingDetailDrawer(r) },
            r.sap_pdf_path
              ? { label: "查看 PDF", icon: ICONS.download, onClick: () => PMCS.openAuthedFile(`/api/permits/${encodeURIComponent(r.flow_no)}/pdf`, `${r.flow_no}.pdf`).catch((e) => toast(e.message, "error")) }
              : null,
            { label: "下载 SAP 表", icon: ICONS.fileText, onClick: () => PMCS.downloadAuthedFile(`/api/permits/${encodeURIComponent(r.flow_no)}/sap-excel`, `${r.flow_no}_SAP表.xlsx`).catch((e) => toast(e.message, "error")) },
            sapNo && !r.sap_pdf_path && canExportMenu
              ? {
                  label: "SAP 导出 PDF",
                  icon: ICONS.refresh,
                  onClick: () => {
                    openPickingDetailDrawer(r);
                    const b = document.querySelector(`.bui-drawer [data-sap-fetch="${CSS.escape(sapNo)}"]`);
                    if (b) b.click();
                  },
                }
              : null,
            canUploadPdf ? { label: "补传 PDF", icon: ICONS.upload, onClick: () => openUploadPermitPdfModal(r, loadData) } : null,
            !isTerminal && canCancel ? { sep: true } : null,
            !isTerminal && canCancel ? { label: "取消整单", icon: ICONS.trash, danger: true, onClick: () => handleCancelFlow(r) } : null,
          ];
          openRowActionMenu(btn, menuItems);
        };
      });
    }

    let pfReqSeq = 0;
    async function loadData() {
      const mySeq = ++pfReqSeq;
      curStatus = $("#pf-status").value;
      curProj = $("#pf-proj").value;
      curQ = (sf ? sf.getValue() : curQ).trim();
      // Query ALL when filtering RUNNING / WAIT_APPROVAL / FAILED / QUEUED because RPA status sits on sap_rpa_queue
      const apiStatus = ["SUCCESS", "CANCELLED", "EXPIRED"].includes(curStatus) ? curStatus : "ALL";
      const qs = new URLSearchParams({
        status: apiStatus,
        project_code: curProj,
        q: curQ,
        limit: "5000",
      });
      try {
        const res = await api(`/api/permits?${qs.toString()}`);
        if (mySeq !== pfReqSeq) return;
        allFlows = groupPermitsIntoFlows(res.items || []);
        page = 1;
        renderFlowsTable();
      } catch (err) {
        if (mySeq !== pfReqSeq) return;
        toast(err.message || "加载领料单列表失败", "error");
      }
    }

    const reloadPickingAndBorrow = () => Promise.all([loadData(), loadApprovedBorrowNotice()]);
    $("#pf-new").onclick = () => openPickingFlowModal(reloadPickingAndBorrow);
    $("#pf-go").onclick = loadData;
    $("#pf-refresh").onclick = reloadPickingAndBorrow;
    $("#pf-status").onchange = () => {
      curStatus = $("#pf-status").value;
      page = 1;
      loadData();
    };
    $("#pf-proj").onchange = loadData;
    $("#pf-reset").onclick = () => {
      $("#pf-status").value = "ALL";
      $("#pf-proj").value = "ALL";
      if (sf) sf.setValue("");
      curStatus = "ALL";
      curProj = "ALL";
      curQ = "";
      loadData();
    };

    // 并行加载领料单列表与待领特批借调提示（已提单自动收起）
    const loadApprovedBorrowNotice = async () => {
      try {
        const mbRes = await api("/api/borrows/my-approved?days=14");
        const mbList = mbRes.items || [];
        const noticeEl = $("#pf-borrow-notice");
        if (!noticeEl) return;
        if (!mbList.length) {
          noticeEl.innerHTML = "";
          return;
        }
        const latest = mbList[0];
        const remQty = Number(latest.remaining_borrow_qty || latest.req_qty || 1);
        noticeEl.innerHTML = `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:8px 14px;margin-bottom:12px;border-radius:var(--radius-xl);background:var(--color-status-green-bg,rgba(22,163,74,0.08));border:1px solid rgba(22,163,74,0.28);font-size:12.5px;">
            <div><b>特批借调待领：</b>${esc(latest.from_project)} → <b>${esc(latest.to_project)}</b> · <span class="mono">${esc(latest.design_code || latest.sap_code)}</span> × <b>${fmt(remQty)}</b>${mbList.length > 1 ? ` <span class="muted">（共 ${mbList.length} 笔）</span>` : ""}</div>
            <button type="button" class="btn btn-xs btn-primary" id="pf-borrow-pick-btn">去领料</button>
          </div>`;
        const bPickBtn = $("#pf-borrow-pick-btn");
        if (bPickBtn) {
          bPickBtn.onclick = async () => {
            try {
              const det = await api(`/api/materials/${encodeURIComponent(latest.sap_code)}/detail?storage_loc=${encodeURIComponent(latest.storage_loc || "1001")}&project_code=${encodeURIComponent(latest.to_project || "")}`);
              await openPickingFlowModal(reloadPickingAndBorrow, {
                projectCode: latest.to_project,
                storageLoc: latest.storage_loc || "1001",
                initialMaterial: det,
                initialQty: remQty,
                initialRemark: `特批借调#${latest.id}(${latest.from_project}→${latest.to_project})`,
              });
            } catch (e) {
              toast(e.message || "加载物料详情失败", "error");
            }
          };
        }
      } catch (_) {}
    };

    await Promise.all([loadData(), loadApprovedBorrowNotice()]);
  }

  // ==================== 5. Reservations View + Modals + Logs Drawer ====================
  async function openResvLogsDrawer() {
    const drawer = openDrawer({
      title: "项目预留变更与到货锁库日志",
      subtitle: "审计每次预留调控、领料核减、借调划转及采购到货自动锁库记录",
      size: "lg",
      body: `<div id="rl-tabs"></div><div id="rl-body"><div class="bui-skeleton" style="height:240px;"></div></div>`,
    });
    if (!drawer) return;

    let logs = [];
    let arrivals = [];
    try {
      const [r1, r2] = await Promise.all([
        api("/api/reservations/logs?limit=500"),
        api("/api/reservations/arrival-logs?limit=500"),
      ]);
      logs = r1.items || [];
      arrivals = r2.items || [];
    } catch (err) {
      if ($("#rl-body")) $("#rl-body").innerHTML = `<div class="alert-banner"><h4>加载日志失败</h4><p>${esc(err.message)}</p></div>`;
      return;
    }

    const logTone = (act) => {
      const s = String(act || "");
      if (s.includes("删除") || s.includes("清空")) return "rose";
      if (s.includes("释放")) return "amber";
      if (s.includes("新增")) return "lime";
      if (s.includes("调控") || s.includes("更新") || s.includes("调增")) return "blue";
      return "neutral";
    };

    const renderTab = (tabId) => {
      const body = $("#rl-body");
      if (!body) return;
      if (tabId === "changes") {
        body.innerHTML = logs.length
          ? `<div class="tbl-shell"><div class="tbl-in"><table class="tbl bui-table">
              <thead><tr><th>时间</th><th>项目 / 库位</th><th>SAP编码</th><th>动作</th><th>前 → 后</th><th>说明 / 操作人</th></tr></thead>
              <tbody>
                ${logs
                  .map(
                    (l) => `
                  <tr>
                    <td class="muted tabular-nums" style="font-size:11.5px;">${esc((l.created_at || "").slice(0, 16))}</td>
                    <td>${Chip(l.project_code, "blue", "caption")} <span class="muted">${esc(l.storage_loc)}</span></td>
                    <td class="code-sap">${esc(l.sap_code)}</td>
                    <td>${Chip(l.action_type || "-", logTone(l.action_type), "caption")}</td>
                    <td class="num tabular-nums">${fmt(l.before_qty)} → <b>${fmt(l.after_qty)}</b></td>
                    <td class="col-wrap">${esc(l.reason || "-")} <span class="muted">(${esc(l.operator_name || "-")})</span></td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table></div></div>`
          : `<div class="muted" style="padding:32px;text-align:center;">暂无配额变更记录</div>`;
      } else {
        body.innerHTML = arrivals.length
          ? `<div class="tbl-shell"><div class="tbl-in"><table class="tbl bui-table">
              <thead><tr><th>时间</th><th>项目 / 库位</th><th>采购/OA单号</th><th>SAP编码</th><th>到货 / 锁库</th></tr></thead>
              <tbody>
                ${arrivals
                  .map(
                    (a) => `
                  <tr>
                    <td class="muted tabular-nums" style="font-size:11.5px;">${esc((a.created_at || "").slice(0, 16))}</td>
                    <td>${Chip(a.project_code, "blue", "caption")} <span class="muted">${esc(a.storage_loc)}</span></td>
                    <td>${esc(a.oa_nos || a.oa_no || a.po_no || "-")}</td>
                    <td class="code-sap">${esc(a.sap_code)}</td>
                    <td class="num tabular-nums">到货 ${fmt(a.arrived_qty)} / 锁库 <b>${fmt(a.locked_qty)}</b></td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table></div></div>`
          : `<div class="muted" style="padding:32px;text-align:center;">暂无采购到货自动锁库记录</div>`;
      }
    };

    mountTabs($("#rl-tabs"), {
      variant: "underline",
      activeId: "changes",
      panelEl: $("#rl-body"),
      tabs: [
        { id: "changes", label: "配额变更记录", badge: logs.length },
        { id: "arrivals", label: "采购到货锁库", badge: arrivals.length },
      ],
      onChange: renderTab,
    });
    renderTab("changes");
  }

  function openResvModal(existing, onDone) {
    const projects = getProjectChoices();
    const curProj = existing?.project_code || projects[0] || "HB";
    const isCustomProj = curProj && !projects.includes(curProj);
    const curLoc = getConcreteLoc(existing?.storage_loc || state.storageLoc);

    const m = openModal({
      title: existing ? "调控项目预留配额" : "新增项目预留",
      subtitle: "按项目与库位锁定物料配额，防止公共池被其他项目误领",
      size: "md",
      body: `
        <div class="form-grid">
          <label class="field">
            <span>所属项目 <b>*</b></span>
            <select id="rm-proj-sel" ${existing ? "disabled" : ""}>
              ${projects.map((p) => `<option value="${esc(p)}" ${p === curProj ? "selected" : ""}>${esc(p)}</option>`).join("")}
              <option value="__CUSTOM__" ${isCustomProj ? "selected" : ""}>其他（自定义项目号）</option>
            </select>
            <input type="text" id="rm-proj-custom" class="${isCustomProj ? "" : "hidden"}" style="margin-top:6px;" value="${esc(isCustomProj ? curProj : "")}" placeholder="输入项目号" ${existing ? "disabled" : ""}>
          </label>
          <label class="field">
            <span>存储地点 <b>*</b></span>
            <select id="rm-loc" ${existing ? "disabled" : ""}>
              ${CONCRETE_LOCS.map((l) => `<option value="${l}" ${l === curLoc ? "selected" : ""}>${esc(LOC_NAMES[l] || l)}</option>`).join("")}
            </select>
          </label>
          <label class="field full">
            <span>物料编码 / SAP编码 <b>*</b></span>
            <input type="text" id="rm-code" value="${esc(existing?.design_code || existing?.sap_code || "")}" placeholder="输入或搜索物料编码…" ${existing ? "readonly" : ""}>
          </label>
          <label class="field">
            <span>目标预留总数 <b>*</b></span>
            <input type="number" id="rm-qty" step="any" min="0" value="${esc(existing ? existing.target_qty : 1)}">
            ${existing ? `<div class="field-hint">已核减 ${fmt(existing.consumed_qty)} · 调低至已核减数即释放剩余预留</div>` : ""}
          </label>
          <label class="field">
            <span>分配优先级（数字越小越优先）</span>
            <input type="number" id="rm-pri" min="1" max="99" value="${esc(existing?.priority || 1)}">
          </label>
          <label class="field full">
            <span>调控原因 / 备注</span>
            <input type="text" id="rm-rem" value="${esc(existing?.remark || "")}" placeholder="如：机台一期核心件备料锁定">
          </label>
        </div>`,
      footer: `
        <button type="button" class="btn" id="rm-cancel">取消</button>
        <button type="button" class="btn btn-primary" id="rm-save">保存预留</button>`,
    });
    if (!m) return;

    if (!existing) {
      attachMaterialSuggest($("#rm-code"), {
        getLoc: () => $("#rm-loc").value,
        getProj: () => ($("#rm-proj-sel").value === "__CUSTOM__" ? $("#rm-proj-custom").value : $("#rm-proj-sel").value),
        onSelect: (it) => {
          $("#rm-code").value = it.design_code || it.sap_code;
        },
      });
    }

    $("#rm-proj-sel").onchange = () => {
      $("#rm-proj-custom").classList.toggle("hidden", $("#rm-proj-sel").value !== "__CUSTOM__");
    };
    $("#rm-cancel").onclick = closeModal;
    $("#rm-save").onclick = () =>
      withButtonLock($("#rm-save"), async () => {
        const proj =
          $("#rm-proj-sel").value === "__CUSTOM__"
            ? $("#rm-proj-custom").value.trim()
            : $("#rm-proj-sel").value.trim();
        const loc = $("#rm-loc").value;
        const code = $("#rm-code").value.trim();
        const targetQty = Number($("#rm-qty").value);
        const priority = Number($("#rm-pri").value || 1);
        const remark = $("#rm-rem").value.trim();
        if (!proj || !code || Number.isNaN(targetQty) || targetQty < 0) {
          toast("请填写正确的项目号、物料编码和目标预留数", "error");
          return;
        }
        try {
          await api("/api/reservations/upsert", {
            method: "POST",
            body: {
              project_code: proj,
              code,
              storage_loc: loc,
              target_qty: targetQty,
              priority,
              remark,
              reason: existing ? "管理员调控" : "管理员新增预留",
            },
          });
          toast("项目预留已保存", "ok");
          closeModal();
          if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
          if (typeof onDone === "function") await onDone();
        } catch (err) {
          toast(err.message, "error");
        }
      }, "保存中…");
  }

  function openResvImportModal(onDone, initProject = "") {
    const projects = getProjectChoices();
    const defProj = initProject && initProject !== "ALL" && projects.includes(initProject) ? initProject : projects[0] || "HB";
    const curLoc = getConcreteLoc(state.storageLoc);
    let selectedFile = null;
    let lastPreview = null;

    const m = openModal({
      title: "批量导入项目预留（带预览校验）",
      subtitle: "支持模板导入或「导出当前预留 → Excel 修改 → 重新导入」闭环；预留数量填 0 将直接删除该预留",
      size: "lg",
      body: `
        <div class="form-grid" style="margin-bottom:10px;">
          <label class="field">
            <span>导入模式 <b>*</b></span>
            <select id="ri-mode">
              <option value="merge" selected>增量更新（仅新增/修改表格中涉及的物料）</option>
              <option value="replace_project">整项目全量覆盖（表格未列出的该项目旧预留将自动删除）</option>
            </select>
          </label>
          <label class="field">
            <span id="ri-proj-lbl">默认项目号</span>
            <select id="ri-proj">
              ${projects.map((p) => `<option value="${esc(p)}" ${p === defProj ? "selected" : ""}>${esc(p)}</option>`).join("")}
            </select>
          </label>
          <label class="field">
            <span>目标库位 <b>*</b></span>
            <select id="ri-loc">
              ${CONCRETE_LOCS.map((l) => `<option value="${l}" ${l === curLoc ? "selected" : ""}>${esc(LOC_NAMES[l] || l)}</option>`).join("")}
              <option value="BY_FILE">按表格「库位」列（适合导出全部库位后回导）</option>
            </select>
          </label>
          <div class="field" style="justify-content:flex-end;">
            <label class="check" style="margin-top:20px;">
              <input type="checkbox" id="ri-del-zero" checked>
              <span><b>预留数量为 0 时直接删除该条预留</b>（默认开启，预览与完成后均提示）</span>
            </label>
          </div>
        </div>

        <div id="ri-mode-warn" class="alert-banner hidden" style="margin-bottom:10px;">
          <h4>注意：已选择「整项目全量覆盖」模式</h4>
          <p>系统将严格以本次上传的 Excel 为准，目标项目 + 目标库位下未出现在表格中的旧预留记录将被自动删除（全量留痕）。</p>
        </div>

        <div class="bui-dropzone" id="ri-dz" style="padding:18px 16px;">
          <input type="file" accept=".xlsx,.xls" class="hidden">
          ${ICONS.upload}
          <h4 id="ri-dz-title">点击或拖拽上传 Excel 预留表进行预览校验</h4>
          <p id="ri-dz-sub">上传后先预览变更明细（新增 / 更新 / 数量=0删除 / 错误拦截），确认无误后再写入系统</p>
        </div>

        <div id="ri-preview-box" class="hidden" style="margin-top:12px;"></div>`,
      footer: `
        <a class="btn btn-sm" href="javascript:void(0)" data-auth-href="/api/reservations/template" data-auth-mode="download" data-auth-name="项目预留导入模板.xlsx" style="margin-right:auto;">${ICONS.download}<span>下载导入模板</span></a>
        <button type="button" class="btn" id="ri-close">取消</button>
        <button type="button" class="btn btn-primary" id="ri-commit" disabled>确认执行导入</button>`,
    });
    if (!m) return;
    enhanceCheckboxes(m.el);

    const modeEl = $("#ri-mode");
    const projEl = $("#ri-proj");
    const locEl = $("#ri-loc");
    const delZeroEl = $("#ri-del-zero");
    const projLbl = $("#ri-proj-lbl");
    const modeWarn = $("#ri-mode-warn");
    const previewBox = $("#ri-preview-box");
    const commitBtn = $("#ri-commit");

    const syncModeUi = () => {
      const isRep = modeEl.value === "replace_project";
      if (projLbl) projLbl.innerHTML = isRep ? "全量覆盖目标项目 <b>*</b>" : "默认项目号（表格未填时生效）";
      if (modeWarn) modeWarn.classList.toggle("hidden", !isRep);
      const byFileOpt = locEl.querySelector('option[value="BY_FILE"]');
      if (byFileOpt) {
        byFileOpt.disabled = isRep;
        if (isRep && locEl.value === "BY_FILE") locEl.value = curLoc;
      }
    };
    syncModeUi();

    const buildQuery = () =>
      new URLSearchParams({
        default_project: projEl.value,
        storage_loc: locEl.value,
        mode: modeEl.value,
        delete_on_zero: String(!!delZeroEl.checked),
      }).toString();

    const actChip = (act) => {
      if (act === "delete_zero") return Chip("数量=0删除", "rose", "bold");
      if (act === "delete_replace") return Chip("覆盖清理", "rose", "bold");
      if (act === "add") return Chip("新增", "lime", "caption");
      if (act === "update") return Chip("更新", "blue", "caption");
      if (act === "skip_zero_new") return Chip("跳过(0)", "neutral", "caption");
      return Chip(act || "-", "neutral", "caption");
    };

    const renderPreview = (res) => {
      lastPreview = res;
      const s = res.summary || {};
      const delTotal = Number(s.to_delete_zero || 0) + Number(s.to_delete_replace || 0);
      previewBox.classList.remove("hidden");

      let html = `
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:10px;padding:10px 12px;border-radius:10px;background:var(--color-surface-secondary);border:1px solid var(--color-separator-border);">
          <span style="font-weight:600;font-size:13px;">预检结果（共解析 ${res.total_rows || 0} 行）：</span>
          ${Chip(`新增 ${s.to_add || 0}`, "lime", "subtle")}
          ${Chip(`更新 ${s.to_update_changed || 0}${s.to_update_unchanged ? `（无变化 ${s.to_update_unchanged}）` : ""}`, "blue", "subtle")}
          ${Number(s.to_delete_zero || 0) > 0 ? Chip(`数量=0直接删除 ${s.to_delete_zero}`, "rose", "bold") : ""}
          ${Number(s.to_delete_replace || 0) > 0 ? Chip(`覆盖清理 ${s.to_delete_replace}`, "rose", "bold") : ""}
          ${Number(s.skipped_zero_new || 0) > 0 ? Chip(`跳过0新行 ${s.skipped_zero_new}`, "neutral", "subtle") : ""}
          ${Number(s.error_cnt || 0) > 0 ? Chip(`校验错误 ${s.error_cnt}`, "rose", "bold") : ""}
          ${Number(s.warning_cnt || 0) > 0 ? Chip(`主数据提醒 ${s.warning_cnt}`, "amber", "subtle") : ""}
        </div>`;

      if ((res.errors || []).length) {
        html += `
          <div class="alert-banner" style="margin-bottom:10px;border-color:var(--color-text-error-primary);">
            <h4 style="color:var(--color-text-error-primary);">发现 ${res.errors.length} 处校验错误，请修正表格后重新上传</h4>
            <ul style="margin:6px 0 0;padding-left:18px;font-size:12.5px;max-height:120px;overflow:auto;">
              ${res.errors.map((e) => `<li>${esc(e)}</li>`).join("")}
            </ul>
          </div>`;
      }

      if (Number(s.to_delete_zero || 0) > 0) {
        html += `
          <div class="alert-banner" style="margin-bottom:10px;background:rgba(225,29,72,0.06);border-color:rgba(225,29,72,0.35);">
            <h4 style="color:var(--color-text-error-primary);">删除提示：检测到 ${s.to_delete_zero} 条预留数量为 0 的记录</h4>
            <p>点击「确认执行导入」后，系统将直接删除这 <b>${s.to_delete_zero}</b> 条已有预留${Number(s.consumed_delete_cnt || 0) > 0 ? `（含 <b>${s.consumed_delete_cnt}</b> 条已有历史消耗记录，均保留完整变更日志）` : ""}，请核对下方标红行。</p>
          </div>`;
      }

      if (Number(s.to_delete_replace || 0) > 0) {
        html += `
          <div class="alert-banner" style="margin-bottom:10px;background:rgba(225,29,72,0.06);border-color:rgba(225,29,72,0.35);">
            <h4 style="color:var(--color-text-error-primary);">全量覆盖提示：将清理 ${s.to_delete_replace} 条表格未包含的旧预留</h4>
            <p>项目 <b>${esc(res.default_project)}</b> / 库位 <b>${esc(res.storage_loc)}</b> 下共有 ${s.to_delete_replace} 条旧记录未出现在本次表格中，确认后将被删除。</p>
          </div>`;
      }

      if ((res.warnings || []).length) {
        html += `
          <div style="margin-bottom:10px;padding:8px 12px;border-radius:8px;background:rgba(245,158,11,0.08);border:1px solid rgba(245,158,11,0.3);font-size:12px;">
            <b>主数据映射提醒（${res.warnings.length} 条）：</b>
            <div style="max-height:80px;overflow:auto;margin-top:4px;color:var(--color-text-secondary);">
              ${res.warnings.map((w) => `<div>• ${esc(w)}</div>`).join("")}
            </div>
          </div>`;
      }

      const rows = res.preview_rows || [];
      if (rows.length) {
        html += `
          <div class="tbl-shell" style="max-height:260px;overflow:auto;">
            <table class="tbl bui-table" style="font-size:12px;">
              <thead>
                <tr>
                  <th style="width:52px;">行号</th>
                  <th style="width:94px;">变更动作</th>
                  <th style="width:96px;">项目 / 库位</th>
                  <th>物料编码</th>
                  <th>原预留 → 新预留</th>
                  <th>变更说明</th>
                </tr>
              </thead>
              <tbody>
                ${rows
                  .map((r) => {
                    const isDel = r.action === "delete_zero" || r.action === "delete_replace";
                    return `<tr style="${isDel ? "background:rgba(225,29,72,0.05);" : ""}">
                      <td class="muted tabular-nums">${r.row_no ? `L${r.row_no}` : "库内"}</td>
                      <td>${actChip(r.action)}</td>
                      <td>${Chip(r.project_code, "neutral", "caption")} <span class="muted">${esc(r.storage_loc)}</span></td>
                      <td>
                        <div class="mono" style="font-weight:600;">${esc(r.design_code || r.sap_code)}</div>
                        ${r.material_name ? `<div class="muted" style="font-size:11px;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(r.material_name)}</div>` : ""}
                      </td>
                      <td class="num tabular-nums">${fmt(r.old_target)} → <b style="${isDel ? "color:var(--color-text-error-primary);" : ""}">${fmt(r.new_target)}</b></td>
                      <td class="col-wrap" style="${isDel ? "color:var(--color-text-error-primary);" : ""}">${esc(r.note || "-")}</td>
                    </tr>`;
                  })
                  .join("")}
              </tbody>
            </table>
          </div>`;
      }

      previewBox.innerHTML = html;
      commitBtn.disabled = !res.can_commit;
      commitBtn.classList.toggle("btn-danger", !!(res.can_commit && delTotal > 0));
      commitBtn.classList.toggle("btn-primary", !(res.can_commit && delTotal > 0));
      commitBtn.textContent = res.can_commit
        ? delTotal > 0
          ? `确认导入（含直接删除 ${delTotal} 条）`
          : "确认执行导入"
        : "存在校验错误，无法导入";
    };

    const runPreview = async (file) => {
      if (!file) return;
      selectedFile = file;
      $("#ri-dz-title").textContent = `已选择文件：${file.name}`;
      $("#ri-dz-sub").textContent = "正在解析并比对当前项目预留数据…";
      commitBtn.disabled = true;
      const fd = new FormData();
      fd.append("file", file);
      try {
        const res = await api(`/api/reservations/batch-import-preview?${buildQuery()}`, {
          method: "POST",
          body: fd,
        });
        $("#ri-dz-sub").textContent = "点击或拖拽可重新选择文件；修改上方参数将自动重新预检";
        renderPreview(res);
      } catch (err) {
        $("#ri-dz-sub").textContent = "点击或拖拽重新选择文件";
        previewBox.classList.remove("hidden");
        previewBox.innerHTML = `<div class="alert-banner"><h4>预检失败</h4><p>${esc(err.message)}</p></div>`;
        commitBtn.disabled = true;
        toast(err.message, "error");
      }
    };

    modeEl.onchange = () => {
      syncModeUi();
      if (selectedFile) runPreview(selectedFile);
    };
    projEl.onchange = () => {
      if (selectedFile) runPreview(selectedFile);
    };
    locEl.onchange = () => {
      if (selectedFile) runPreview(selectedFile);
    };
    delZeroEl.onchange = () => {
      if (selectedFile) runPreview(selectedFile);
    };

    $("#ri-close").onclick = closeModal;
    bindFileDropzone($("#ri-dz"), (file) => runPreview(file));

    commitBtn.onclick = () =>
      withButtonLock(
        commitBtn,
        async () => {
          if (!selectedFile || !lastPreview || !lastPreview.can_commit) return;
          const fd = new FormData();
          fd.append("file", selectedFile);
          try {
            const res = await api(`/api/reservations/batch-import?${buildQuery()}`, {
              method: "POST",
              body: fd,
            });
            const hasDel = Number(res.deleted_zero || 0) > 0 || Number(res.deleted_replace || 0) > 0;
            toast(res.message || `成功导入 ${res.imported} 条项目预留`, hasDel ? "warn" : "ok", hasDel ? 6000 : 3500);
            closeModal();
            if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
            if (typeof onDone === "function") await onDone();
          } catch (err) {
            toast(err.message, "error");
          }
        },
        "导入执行中…"
      );
  }

  function openResvBatchUpdateModal(selectedRows, onDone) {
    const ids = selectedRows.map((r) => Number(r.id)).filter((x) => Number.isFinite(x) && x > 0);
    if (!ids.length) return;
    const m = openModal({
      title: `批量调整项目预留（已选 ${ids.length} 条）`,
      subtitle: "可同时或单独批量修改目标预留数量、分配优先级及备注说明",
      size: "md",
      body: `
        <div class="form-grid">
          <label class="field">
            <span>目标预留数量调整</span>
            <select id="rbu-qmode">
              <option value="keep" selected>保持原数量不变</option>
              <option value="set">统一设为固定目标数</option>
              <option value="delta">在原目标数上统一增减（+/-）</option>
            </select>
          </label>
          <label class="field">
            <span id="rbu-qval-lbl">调整数值</span>
            <input type="number" id="rbu-qval" step="any" placeholder="请先选择调整方式" disabled>
          </label>
          <div class="field full hidden" id="rbu-delzero-wrap">
            <label class="check">
              <input type="checkbox" id="rbu-delzero" checked>
              <span><b>调整后目标预留为 0 时直接删除该记录</b>（勾选后数量降为 0 会直接删除并提示）</span>
            </label>
          </div>
          <label class="field">
            <span>分配优先级（留空不改）</span>
            <input type="number" id="rbu-pri" min="1" max="99" placeholder="不修改（1~99，越小越优先）">
          </label>
          <label class="field">
            <span>备注调整方式</span>
            <select id="rbu-rmode">
              <option value="keep" selected>保持原备注不变</option>
              <option value="replace">统一覆盖为新备注</option>
              <option value="append">在原备注后追加内容</option>
            </select>
          </label>
          <label class="field full">
            <span>备注内容</span>
            <input type="text" id="rbu-rem" placeholder="输入新的备注说明…" disabled>
          </label>
          <label class="field full">
            <span>批量调整原因（写入变更日志）</span>
            <input type="text" id="rbu-reason" value="管理员批量调控" placeholder="如：机台方案变更批量调减">
          </label>
        </div>`,
      footer: `
        <button type="button" class="btn" id="rbu-cancel">取消</button>
        <button type="button" class="btn btn-primary" id="rbu-save">确认批量调整 (${ids.length} 条)</button>`,
    });
    if (!m) return;
    enhanceCheckboxes(m.el);

    const qMode = $("#rbu-qmode");
    const qVal = $("#rbu-qval");
    const qLbl = $("#rbu-qval-lbl");
    const dzWrap = $("#rbu-delzero-wrap");
    const rMode = $("#rbu-rmode");
    const remEl = $("#rbu-rem");

    qMode.onchange = () => {
      const v = qMode.value;
      qVal.disabled = v === "keep";
      dzWrap.classList.toggle("hidden", v === "keep");
      if (v === "set") {
        qLbl.textContent = "统一目标预留数（填 0 将直接删除）";
        qVal.min = "0";
        qVal.placeholder = "如：10 或 0";
      } else if (v === "delta") {
        qLbl.textContent = "增减数量（正数增加，负数减少）";
        qVal.removeAttribute("min");
        qVal.placeholder = "如：+5 或 -3";
      } else {
        qLbl.textContent = "调整数值";
        qVal.value = "";
        qVal.placeholder = "请先选择调整方式";
      }
    };
    rMode.onchange = () => {
      remEl.disabled = rMode.value === "keep";
      if (rMode.value === "keep") remEl.value = "";
    };

    $("#rbu-cancel").onclick = closeModal;
    $("#rbu-save").onclick = () =>
      withButtonLock(
        $("#rbu-save"),
        async () => {
          const qm = qMode.value;
          const qvRaw = qVal.value.trim();
          const priRaw = $("#rbu-pri").value.trim();
          const rm = rMode.value;
          if (qm === "keep" && !priRaw && rm === "keep") {
            toast("请至少选择一项需要批量修改的字段（数量、优先级或备注）", "error");
            return;
          }
          let qtyValue = null;
          if (qm !== "keep") {
            if (!qvRaw || Number.isNaN(Number(qvRaw))) {
              toast("请输入有效的数量调整数值", "error");
              return;
            }
            qtyValue = Number(qvRaw);
            if (qm === "set" && qtyValue < 0) {
              toast("目标预留数不能为负数", "error");
              return;
            }
          }
          let priVal = null;
          if (priRaw) {
            priVal = parseInt(priRaw, 10);
            if (Number.isNaN(priVal) || priVal < 1 || priVal > 99) {
              toast("分配优先级必须为 1~99 的整数", "error");
              return;
            }
          }
          try {
            const res = await api("/api/reservations/batch-update", {
              method: "POST",
              body: {
                ids,
                qty_mode: qm,
                qty_value: qtyValue,
                delete_on_zero: !!$("#rbu-delzero").checked,
                priority: priVal,
                remark_mode: rm,
                remark: remEl.value.trim(),
                reason: $("#rbu-reason").value.trim() || "管理员批量调控",
              },
            });
            const hasDel = Number(res.deleted_zero || 0) > 0;
            toast(res.message || "批量调整完成", hasDel ? "warn" : "ok", hasDel ? 5500 : 3200);
            closeModal();
            if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
            if (typeof onDone === "function") await onDone();
          } catch (err) {
            toast(err.message, "error");
          }
        },
        "批量调整中…"
      );
  }

  function openResvProjectCleanModal(allItems, initProj, onDone) {
    const projSet = new Set(getProjectChoices());
    (allItems || []).forEach((r) => {
      if (r.project_code) projSet.add(r.project_code);
    });
    const projList = Array.from(projSet);
    const defProj = initProj && initProj !== "ALL" && projList.includes(initProj) ? initProj : projList[0] || "HB";

    const m = openModal({
      title: "按项目批量清理预留",
      subtitle: "一键清空或释放指定项目（及库位）下的全部预留记录，操作将全量写入审计日志",
      size: "md",
      body: `
        <div class="form-grid">
          <label class="field">
            <span>目标项目 <b>*</b></span>
            <select id="rpc-proj">
              ${projList.map((p) => `<option value="${esc(p)}" ${p === defProj ? "selected" : ""}>${esc(p)}</option>`).join("")}
            </select>
          </label>
          <label class="field">
            <span>库位范围 <b>*</b></span>
            <select id="rpc-loc">
              ${Object.entries(LOC_NAMES)
                .map(([k, lbl]) => `<option value="${k}" ${k === state.storageLoc ? "selected" : ""}>${esc(lbl)}</option>`)
                .join("")}
            </select>
          </label>
          <label class="field full">
            <span>清理方式 <b>*</b></span>
            <select id="rpc-mode">
              <option value="delete" selected>物理清空删除（直接移除全部预留行，便于重新批量导入）</option>
              <option value="release">仅释放剩余预留（保留记录行，剩余锁定清零）</option>
            </select>
          </label>
          <div class="field full">
            <div id="rpc-stat" style="padding:10px 12px;border-radius:8px;background:var(--color-surface-secondary);border:1px solid var(--color-separator-border);font-size:13px;">
              正在统计该范围内预留条数…
            </div>
          </div>
          <label class="field full">
            <span>清理原因（写入变更日志）</span>
            <input type="text" id="rpc-reason" placeholder="如：原批量导入有误，清空后重新导入">
          </label>
          <label class="field full">
            <span>二次确认：请输入目标项目号 <b id="rpc-expect" class="mono">${esc(defProj)}</b> <b>*</b></span>
            <input type="text" id="rpc-confirm" placeholder="输入项目号以解锁确认按钮" autocomplete="off">
          </label>
        </div>`,
      footer: `
        <button type="button" class="btn" id="rpc-cancel">取消</button>
        <button type="button" class="btn btn-danger" id="rpc-ok" disabled>确认执行清理</button>`,
    });
    if (!m) return;

    const projEl = $("#rpc-proj");
    const locEl = $("#rpc-loc");
    const modeEl = $("#rpc-mode");
    const statEl = $("#rpc-stat");
    const expectEl = $("#rpc-expect");
    const confirmInp = $("#rpc-confirm");
    const okBtn = $("#rpc-ok");
    let matchedCount = 0;

    const syncBtn = () => {
      const matched = confirmInp.value.trim().toUpperCase() === projEl.value.trim().toUpperCase();
      okBtn.disabled = !matched || matchedCount === 0;
    };

    const refreshStat = async () => {
      const p = projEl.value;
      const l = locEl.value;
      expectEl.textContent = p;
      confirmInp.value = "";
      matchedCount = 0;
      okBtn.disabled = true;
      statEl.textContent = "正在统计该范围内预留条数…";
      try {
        const res = await api(`/api/reservations?project_code=${encodeURIComponent(p)}&storage_loc=${encodeURIComponent(l)}`);
        const list = res.items || [];
        matchedCount = list.length;
        const consumedCnt = list.filter((x) => Number(x.consumed_qty || 0) > 0).length;
        const totalRem = list.reduce((acc, x) => acc + Number(x.remaining_qty || 0), 0);
        if (!matchedCount) {
          statEl.innerHTML = `<span class="muted">当前项目 <b>${esc(p)}</b>（${esc(LOC_NAMES[l] || l)}）下暂无预留记录，无需清理。</span>`;
        } else {
          statEl.innerHTML = `
            <div>将影响项目 <b>${esc(p)}</b>（${esc(LOC_NAMES[l] || l)}）下共 <b style="color:var(--color-text-error-primary);">${matchedCount}</b> 条预留记录（合计剩余锁定 <b>${fmt(totalRem)}</b>）。</div>
            ${consumedCnt > 0 ? `<div style="margin-top:4px;color:var(--color-text-error-primary);font-size:12px;">⚠️ 其中有 <b>${consumedCnt}</b> 条包含历史领料消耗记录；删除后所有记录均会自动保留在「变更日志」中。</div>` : ""}`;
        }
        syncBtn();
      } catch (err) {
        statEl.innerHTML = `<span style="color:var(--color-text-error-primary);">统计失败：${esc(err.message)}</span>`;
      }
    };

    projEl.onchange = refreshStat;
    locEl.onchange = refreshStat;
    confirmInp.oninput = syncBtn;
    $("#rpc-cancel").onclick = closeModal;

    okBtn.onclick = () =>
      withButtonLock(
        okBtn,
        async () => {
          try {
            const res = await api("/api/reservations/batch-delete", {
              method: "POST",
              body: {
                project_code: projEl.value,
                storage_loc: locEl.value,
                mode: modeEl.value,
                reason: $("#rpc-reason").value.trim(),
              },
            });
            toast(res.message || "清理完成", "ok", 4500);
            closeModal();
            if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
            if (typeof onDone === "function") await onDone();
          } catch (err) {
            toast(err.message, "error");
          }
        },
        "清理执行中…"
      );

    refreshStat();
  }

  async function viewReservations() {
    setCrumbs("项目预留调控", "日常业务");
    const main = $("#main");
    if (!main) return;

    const projects = getProjectChoices();
    let curProj = "ALL";
    let onlyShort = false;
    let dt = null;
    let curItems = [];
    const selectedKeys = new Set();

    main.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title"><span class="page-title-row">项目预留调控 ${HelpTip("管理项目专属锁定配额、批量删除与调整、Excel 导出修改后回导及齐套缺口分析")}</span></h1>
        </div>
        <div class="page-actions">
          ${isAdmin() ? `<button type="button" class="btn btn-primary" id="r-add">${ICONS.plus}<span>新增/调控预留</span></button>` : ""}
          ${isAdmin() ? `<button type="button" class="btn" id="r-imp">${ICONS.upload}<span>批量导入</span></button>` : ""}
          <button type="button" class="btn" id="r-exp">${ICONS.download}<span>导出当前预留</span></button>
          ${isAdmin() ? `<button type="button" class="btn" id="r-clean" style="color:var(--color-text-error-primary);">${ICONS.trash}<span>按项目清理</span></button>` : ""}
          ${isAdmin() ? `<a class="btn" href="javascript:void(0)" data-auth-href="/api/reservations/template" data-auth-mode="download" data-auth-name="项目预留导入模板.xlsx">${ICONS.download}<span>下载模板</span></a>` : ""}
          <button type="button" class="btn" id="r-logs">${ICONS.fileText}<span>变更日志</span></button>
        </div>
      </div>

      <div class="toolbar">
        <select id="r-proj" style="min-width:140px;">
          <option value="ALL">全部项目</option>
          ${projects.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("")}
        </select>
        <select id="r-loc" style="min-width:170px;">
          ${Object.entries(LOC_NAMES)
            .map(([k, lbl]) => `<option value="${k}" ${k === state.storageLoc ? "selected" : ""}>${esc(lbl)}</option>`)
            .join("")}
        </select>
        <label class="check"><input type="checkbox" id="r-short"><span>仅看缺料预留</span></label>
        <button type="button" class="btn btn-sm btn-tonal" id="r-go">查询</button>
      </div>

      ${
        isAdmin()
          ? `<div id="r-bulk-bar" class="hidden" style="display:none;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px;padding:10px 14px;border-radius:10px;background:var(--color-accent-50, rgba(37,99,235,0.08));border:1px solid var(--color-accent-200, rgba(37,99,235,0.28));">
              <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                <span style="font-weight:600;font-size:13px;" id="r-bulk-cnt">已勾选 0 条</span>
                <button type="button" class="btn btn-xs" id="r-bulk-all-flt">全选当前筛选结果</button>
                <button type="button" class="btn btn-xs" id="r-bulk-clear">清空勾选</button>
              </div>
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <button type="button" class="btn btn-sm btn-tonal" id="r-bulk-edit">${ICONS.edit}<span>批量调整</span></button>
                <button type="button" class="btn btn-sm" id="r-bulk-release">批量释放剩余</button>
                <button type="button" class="btn btn-sm btn-danger" id="r-bulk-del">${ICONS.trash}<span>批量删除</span></button>
              </div>
            </div>`
          : ""
      }

      <div id="r-dt"></div>`;

    enhanceCheckboxes(main);

    const getSelectedRows = () => curItems.filter((r) => selectedKeys.has(String(r.id)));

    const syncBulkBar = () => {
      const bar = $("#r-bulk-bar");
      if (!bar) return;
      const cnt = selectedKeys.size;
      bar.classList.toggle("hidden", cnt === 0);
      bar.style.display = cnt === 0 ? "none" : "flex";
      const cntEl = $("#r-bulk-cnt");
      if (cntEl) cntEl.textContent = `已勾选 ${cnt} 条预留`;
      const allFltBtn = $("#r-bulk-all-flt");
      if (allFltBtn && dt) {
        const fltCnt = dt.getFilteredRows().length;
        allFltBtn.textContent = `全选当前筛选结果 (${fltCnt} 条)`;
      }
    };

    const doDeleteRows = async (rowsToDel, triggerBtn = null, customTitle = "") => {
      if (!rowsToDel || !rowsToDel.length) return;
      const ids = rowsToDel.map((r) => Number(r.id));
      const consumedCnt = rowsToDel.filter((r) => Number(r.consumed_qty || 0) > 0).length;
      const isSingle = rowsToDel.length === 1;
      const singleDesc = isSingle
        ? `项目 ${rowsToDel[0].project_code} 对物料 ${rowsToDel[0].design_code || rowsToDel[0].sap_code}（库位 ${rowsToDel[0].storage_loc}，目标 ${fmt(rowsToDel[0].target_qty)} / 剩余 ${fmt(rowsToDel[0].remaining_qty)}）`
        : `已勾选的 ${rowsToDel.length} 条项目预留记录`;
      const detail = consumedCnt > 0
        ? `⚠️ 警告：其中包含 ${consumedCnt} 条已有历史消耗记录（consumed_qty > 0）。物理删除后记录将从预留表移除，但完整删除轨迹会自动保留在「变更日志」中。`
        : "删除后这些记录将从项目预留表中永久移除，系统会自动写入「变更日志」留痕。";
      const ok = await openConfirmModal({
        title: customTitle || (isSingle ? "删除该项目预留" : `批量删除 ${rowsToDel.length} 条预留`),
        message: `确定物理删除${singleDesc}吗？`,
        detail,
        confirmText: isSingle ? "确认删除" : `确认删除 (${rowsToDel.length} 条)`,
        tone: "danger",
      });
      if (!ok) return;
      await withButtonLock(
        triggerBtn,
        async () => {
          try {
            const res = await api("/api/reservations/batch-delete", {
              method: "POST",
              body: {
                ids,
                mode: "delete",
                reason: isSingle ? "管理员单行删除" : "管理员勾选批量删除",
              },
            });
            toast(res.message || `已删除 ${res.deleted} 条项目预留`, "ok", 4000);
            selectedKeys.clear();
            closeDrawer();
            if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
            await loadData();
          } catch (err) {
            toast(err.message, "error");
          }
        },
        "删除中…"
      );
    };

    const doBatchReleaseRows = async (rowsToRel, triggerBtn = null) => {
      if (!rowsToRel || !rowsToRel.length) return;
      const ids = rowsToRel.map((r) => Number(r.id));
      const activeCnt = rowsToRel.filter((r) => Number(r.remaining_qty || 0) > 0).length;
      const ok = await openConfirmModal({
        title: `批量释放剩余预留 (${rowsToRel.length} 条)`,
        message: `确定释放已勾选 ${rowsToRel.length} 条记录的剩余预留锁定（其中 ${activeCnt} 条当前有剩余锁定）吗？`,
        detail: "释放后保留原记录行，仅将目标预留调整至已消耗数、剩余锁定清零，库存立即回流公共池。",
        confirmText: "确认批量释放",
        tone: "danger",
      });
      if (!ok) return;
      await withButtonLock(
        triggerBtn,
        async () => {
          try {
            const res = await api("/api/reservations/batch-delete", {
              method: "POST",
              body: {
                ids,
                mode: "release",
                reason: "管理员勾选批量释放剩余",
              },
            });
            toast(res.message || `已批量释放 ${res.released} 条剩余预留`, "ok");
            selectedKeys.clear();
            if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
            await loadData();
          } catch (err) {
            toast(err.message, "error");
          }
        },
        "释放中…"
      );
    };

    async function loadData() {
      curProj = $("#r-proj").value;
      onlyShort = $("#r-short").checked;
      const qs = new URLSearchParams({
        project_code: curProj,
        storage_loc: state.storageLoc,
        only_shortage: String(onlyShort),
      });
      let res;
      try {
        res = await api(`/api/reservations?${qs.toString()}`);
      } catch (err) {
        toast(err.message || "加载项目预留失败", "error");
        return;
      }
      const items = res.items || [];
      curItems = items;
      const validIds = new Set(items.map((r) => String(r.id)));
      Array.from(selectedKeys).forEach((k) => {
        if (!validIds.has(k)) selectedKeys.delete(k);
      });

      const kitTone = (st) => (st === "现货充足" ? "lime" : st === "在途可覆盖" ? "blue" : "rose");

      if (!dt) {
        dt = mountDataTable($("#r-dt"), {
          stateKey: "reservations",
          pageSize: 30,
          totalLabel: "项目预留记录",
          searchPlaceholder: "搜索项目 / 物料编码 / 名称…",
          searchKeys: ["project_code", "design_code", "sap_code", "material_name", "remark"],
          selectable: isAdmin(),
          selectedKeys,
          onSelectionChange: () => syncBulkBar(),
          rowKey: (r) => String(r.id),
          columns: [
            {
              key: "design_code",
              label: "物料编码",
              render: (r) =>
                CellStack(
                  `<button type="button" class="cell-link" data-r-view="${esc(r.id)}">${esc(r.design_code || r.sap_code)}</button>`,
                  esc(r.sap_code || "-"),
                  { maxWidth: "152px", mono: true, subMono: true, title: `${r.design_code || ""} / ${r.sap_code || ""}` }
                ),
            },
            {
              key: "material_name",
              label: "物料名称",
              render: (r) =>
                CellStack(esc(r.material_name || "-"), esc(cleanSpec(r.brand_model || r.brand || "-")), {
                  maxWidth: "190px",
                  title: [r.material_name, cleanSpec(r.brand_model || r.brand || ""), r.remark ? `备注：${r.remark}` : ""].filter(Boolean).join(" | "),
                }),
            },
            {
              key: "project_code",
              label: "项目",
              render: (r) => Chip(r.project_code || "-", "neutral", "caption"),
            },
            {
              key: "storage_loc",
              label: "库位",
              render: (r) => Chip(r.storage_loc || "-", "neutral", "caption"),
            },
            {
              key: "remaining_qty",
              label: "锁定进度",
              sortVal: (r) => Number(r.effective_remaining_qty ?? r.remaining_qty ?? 0),
              render: (r) => {
                const tgt = Math.max(0, Number(r.target_qty || 0));
                const cons = Math.max(0, Number(r.consumed_qty || 0));
                const rem = Math.max(0, Number(r.remaining_qty || 0));
                const pend = Math.max(0, Number(r.pending_lock_qty || 0));
                const effCons = r.effective_consumed_qty !== undefined
                  ? Math.min(tgt, Math.max(0, Number(r.effective_consumed_qty || 0)))
                  : Math.min(tgt, cons + Math.min(rem, pend));
                const effRem = r.effective_remaining_qty !== undefined
                  ? Math.max(0, Number(r.effective_remaining_qty || 0))
                  : Math.max(0, rem - pend);
                const pct = tgt > 0 ? Math.min(100, (effCons / tgt) * 100) : 0;
                const tipAttr = pend > 0 ? ` data-tip="${esc(`已过账 ${fmt(cons)} · 已领未过账 ${fmt(Math.min(rem, pend))}`)}"` : "";
                return `
                  <div style="min-width:110px;max-width:136px;"${tipAttr}>
                    ${Meter(pct, effRem <= 0 ? "success" : "accent", `${fmt(effCons)}/${fmt(tgt)}`)}
                  </div>`;
              },
            },
            {
              key: "sap_qty",
              label: "当前现货",
              thClass: "col-num",
              tdClass: "num",
              sortVal: (r) => Number(r.net_physical_stock ?? r.sap_qty ?? 0),
              render: (r) => {
                const sapQ = Number(r.sap_qty || 0);
                const netQ = Number(r.net_physical_stock ?? sapQ);
                const tipAttr = sapQ > netQ ? ` data-tip="${esc(`SAP账面 ${fmt(sapQ)} · 未过账/冻结 ${fmt(sapQ - netQ)}`)}"` : "";
                return `<span class="num tabular-nums${netQ === 0 ? " num-zero" : ""}"${tipAttr}>${fmt(netQ)}</span>`;
              },
            },
            {
              key: "allocated_stock",
              label: "可分配现货",
              thTitle: "扣除SAP未过账卡单与平台冻结后，按项目优先级分给本项目的净可用现货",
              thClass: "col-num",
              tdClass: "num",
              sortVal: (r) => Number(r.allocated_stock || 0),
              render: (r) => `<span class="num tabular-nums${Number(r.allocated_stock || 0) === 0 ? " num-zero" : ""}">${fmt(r.allocated_stock)}</span>`,
            },
            {
              key: "proj_open_po",
              label: "在途",
              thClass: "col-num",
              tdClass: "num",
              sortVal: (r) => Number(r.proj_open_po || 0),
              render: (r) => `<span class="num tabular-nums${Number(r.proj_open_po || 0) === 0 ? " num-zero" : ""}">${fmt(r.proj_open_po)}</span>`,
            },
            {
              key: "kit_status",
              label: "齐套状态",
              render: (r) => {
                const parts = [
                  Number(r.shortage_vs_stock) > 0 ? `缺口 ${fmt(r.shortage_vs_stock)}` : "",
                  Number(r.borrow_deferred_qty) > 0 ? `借出待补 ${fmt(r.borrow_deferred_qty)}` : "",
                  Number(r.pending_lock_qty) > 0 ? `审锁 ${fmt(r.pending_lock_qty)}` : "",
                ].filter(Boolean);
                return Chip(r.kit_status || "-", kitTone(r.kit_status), "caption", parts.join(" · "));
              },
            },
            {
              key: "_ops",
              label: "操作",
              thClass: "ops",
              tdClass: "ops",
              filterable: false,
              render: (r) => `
                <div class="row-ops">
                  ${isAdmin() ? `<button type="button" class="btn btn-xs btn-tonal" data-r-edit="${esc(r.id)}">调控</button>` : ""}
                  <button type="button" class="btn-icon-sm" data-r-view="${esc(r.id)}" data-tip="查看预留详情">${ICONS.eye}</button>
                  ${isAdmin() ? `<button type="button" class="btn-icon-sm" data-r-more="${esc(r.id)}" data-tip="更多操作">${ICONS.more}</button>` : ""}
                </div>`,
            },
          ],
          rows: items,
          onAfterRender: (bodyEl) => {
            syncBulkBar();
            const doRelease = async (row, triggerBtn = null) => {
              const ok = await openConfirmModal({
                title: "释放项目预留",
                message: `确定释放项目 ${row.project_code} 对物料 ${row.design_code || row.sap_code}（库位 ${row.storage_loc}）的剩余预留 ${fmt(row.remaining_qty)} 吗？`,
                confirmText: "确认释放",
                tone: "danger",
              });
              if (!ok) return;
              await withButtonLock(triggerBtn, async () => {
                try {
                  await api("/api/reservations/upsert", {
                    method: "POST",
                    body: {
                      project_code: row.project_code,
                      code: row.sap_code,
                      storage_loc: row.storage_loc,
                      target_qty: Number(row.consumed_qty || 0),
                      priority: Number(row.priority || 1),
                      remark: row.remark || "",
                      reason: "管理员手动释放",
                    },
                  });
                  toast("已释放剩余预留", "ok");
                  closeDrawer();
                  if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
                  await loadData();
                } catch (err) {
                  toast(err.message, "error");
                }
              }, "释放中…");
            };
            const openResvDetail = (row) => {
              openDrawer({
                title: `预留详情 · ${row.design_code || row.sap_code}`,
                subtitle: `${row.project_code} · 库位 ${row.storage_loc}`,
                size: "md",
                body: `
                  <div class="dr-kv-grid">
                    <div class="dr-kv"><small>物料编码</small><b class="mono">${esc(row.design_code || "-")}</b></div>
                    <div class="dr-kv"><small>SAP 物料号</small><b class="mono">${esc(row.sap_code || "-")}</b></div>
                    <div class="dr-kv full"><small>物料名称 / 型号</small><span>${esc(row.material_name || "-")}${row.brand_model || row.brand ? ` · ${esc(row.brand_model || row.brand)}` : ""}</span></div>
                    <div class="dr-kv"><small>目标配额 / 已领进度</small><b class="tabular-nums">${fmt(row.target_qty)} / ${fmt(row.effective_consumed_qty ?? row.consumed_qty)}${Number(row.pending_lock_qty) > 0 ? ` <span class="muted" style="font-weight:400;font-size:11.5px;">(未过账 ${fmt(row.pending_lock_qty)})</span>` : ""}</b></div>
                    <div class="dr-kv"><small>待领余量 / 优先级</small><b class="tabular-nums">${fmt(row.effective_remaining_qty ?? row.remaining_qty)} · P${row.priority || 1}</b></div>
                    <div class="dr-kv"><small>当前现货 / 分配库存</small><span class="tabular-nums">${fmt(row.net_physical_stock ?? row.sap_qty)} / ${fmt(row.allocated_stock)}${Number(row.sap_qty || 0) > Number(row.net_physical_stock ?? row.sap_qty ?? 0) ? ` · 账面 ${fmt(row.sap_qty)}` : ""}</span></div>
                    <div class="dr-kv"><small>在途 / 到货锁库</small><span class="tabular-nums">${fmt(row.proj_open_po)} / ${fmt(row.arrived_locked_qty || 0)}${Number(row.borrow_deferred_qty) > 0 ? ` · 待补 ${fmt(row.borrow_deferred_qty)}` : ""}</span></div>
                    <div class="dr-kv"><small>齐套状态</small><div>${Chip(row.kit_status || "-", kitTone(row.kit_status), "caption")}</div></div>
                    <div class="dr-kv"><small>锁定来源 / 缺口</small><span>${esc(row.lock_source || "MANUAL")}${Number(row.shortage_vs_stock) > 0 ? ` · 缺 ${fmt(row.shortage_vs_stock)}` : ""}</span></div>
                    <div class="dr-kv full"><small>备注说明</small><span>${esc(row.remark || "无")}</span></div>
                  </div>`,
                footer: isAdmin()
                  ? `<button type="button" class="btn btn-sm btn-danger" id="dr-r-del" style="margin-right:auto;">删除该预留</button>
                     ${Number(row.remaining_qty) > 0 ? `<button type="button" class="btn btn-sm" id="dr-r-rel" style="color:var(--color-text-error-primary);">释放剩余预留</button>` : ""}
                     <button type="button" class="btn btn-sm btn-primary" id="dr-r-edit">调控配额</button>`
                  : "",
              });
              const eb = $("#dr-r-edit");
              const rb = $("#dr-r-rel");
              const db = $("#dr-r-del");
              if (eb) eb.onclick = () => { closeDrawer(); openResvModal(row, loadData); };
              if (rb) rb.onclick = () => doRelease(row, rb);
              if (db) db.onclick = () => doDeleteRows([row], db);
            };
            bodyEl.querySelectorAll("[data-r-view]").forEach((el) => {
              el.onclick = () => {
                const row = curItems.find((x) => String(x.id) === el.dataset.rView);
                if (row) openResvDetail(row);
              };
            });
            bodyEl.querySelectorAll("[data-r-edit]").forEach((btn) => {
              btn.onclick = () => {
                const row = curItems.find((x) => String(x.id) === btn.dataset.rEdit);
                if (row) openResvModal(row, loadData);
              };
            });
            bodyEl.querySelectorAll("[data-r-more]").forEach((btn) => {
              btn.onclick = (ev) => {
                ev.stopPropagation();
                const row = curItems.find((x) => String(x.id) === btn.dataset.rMore);
                if (!row) return;
                const menuItems = [
                  { label: "查看预留详情", icon: ICONS.eye, onClick: () => openResvDetail(row) },
                  { label: "调控配额", icon: ICONS.edit, onClick: () => openResvModal(row, loadData) },
                ];
                if (Number(row.remaining_qty) > 0) {
                  menuItems.push({ label: "释放剩余预留", icon: ICONS.refresh, onClick: () => doRelease(row) });
                }
                menuItems.push({ sep: true });
                menuItems.push({ label: "删除该预留", icon: ICONS.trash, danger: true, onClick: () => doDeleteRows([row]) });
                openRowActionMenu(btn, menuItems);
              };
            });
          },
        });
      } else {
        dt.setRows(items, { clearFilters: true });
      }
      syncBulkBar();
    }

    $("#r-go").onclick = loadData;
    $("#r-proj").onchange = () => {
      selectedKeys.clear();
      loadData();
    };
    $("#r-short").onchange = loadData;
    $("#r-loc").onchange = () => {
      selectedKeys.clear();
      saveUserLoc($("#r-loc").value);
      if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
      loadData();
    };
    $("#r-logs").onclick = openResvLogsDrawer;
    $("#r-exp").onclick = () =>
      withButtonLock(
        $("#r-exp"),
        async () => {
          const qs = new URLSearchParams({
            project_code: $("#r-proj").value,
            storage_loc: state.storageLoc,
            only_shortage: String($("#r-short").checked),
            q: dt ? dt.getSearch().trim() : "",
          });
          try {
            await PMCS.downloadAuthedFile(
              `/api/reservations/export?${qs.toString()}`,
              `PMCS_项目预留导出_${$("#r-proj").value}_${state.storageLoc}.xlsx`
            );
            toast("已导出当前预留 Excel（修改后可直接重新导入，预留数量改 0 即删除）", "ok", 4000);
          } catch (err) {
            toast(err.message || "导出失败", "error");
          }
        },
        "导出中…"
      );

    if ($("#r-add")) $("#r-add").onclick = () => openResvModal(null, loadData);
    if ($("#r-imp")) $("#r-imp").onclick = () => openResvImportModal(loadData, $("#r-proj").value);
    if ($("#r-clean")) $("#r-clean").onclick = () => openResvProjectCleanModal(curItems, $("#r-proj").value, loadData);

    if ($("#r-bulk-all-flt")) {
      $("#r-bulk-all-flt").onclick = () => {
        if (!dt) return;
        dt.getFilteredRows().forEach((r) => selectedKeys.add(String(r.id)));
        dt.render(false);
        syncBulkBar();
      };
    }
    if ($("#r-bulk-clear")) {
      $("#r-bulk-clear").onclick = () => {
        selectedKeys.clear();
        if (dt) dt.render(false);
        syncBulkBar();
      };
    }
    if ($("#r-bulk-edit")) {
      $("#r-bulk-edit").onclick = () => {
        const rows = getSelectedRows();
        if (!rows.length) return;
        openResvBatchUpdateModal(rows, async () => {
          selectedKeys.clear();
          await loadData();
        });
      };
    }
    if ($("#r-bulk-release")) {
      $("#r-bulk-release").onclick = () => doBatchReleaseRows(getSelectedRows(), $("#r-bulk-release"));
    }
    if ($("#r-bulk-del")) {
      $("#r-bulk-del").onclick = () => doDeleteRows(getSelectedRows(), $("#r-bulk-del"));
    }

    await loadData();
  }

  // ==================== 6. Unified Dual-Tab: SAP Picking & Unposted ====================
  async function viewSapAndUnposted(requestedTab = "unposted") {
    setCrumbs("SAP 领料与卡单", "监控协同");
    const main = $("#main");
    if (!main) return;

    const canUnposted = hasPerm("unposted");
    const canSap = hasPerm("sap-picking");
    if (!canUnposted && !canSap) {
      main.innerHTML = `<div class="pn">当前角色无权访问 SAP 领料与未过账卡单模块。</div>`;
      return;
    }

    const tabs = [];
    if (canUnposted) tabs.push({ id: "unposted", label: "未过账卡单待办" });
    if (canSap) tabs.push({ id: "sap-picking", label: "SAP 领料全量快照" });

    let activeTab =
      requestedTab === "sap-picking" && canSap
        ? "sap-picking"
        : canUnposted
        ? "unposted"
        : "sap-picking";

    main.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title"><span class="page-title-row">SAP 领料与卡单 ${HelpTip("排查未过账在途卡单与全量 SAP 领料单回执，支持一键从 SAP 导出 PDF 查看")}</span></h1>
          <p class="page-sub">${Chip(LOC_NAMES[state.storageLoc] || state.storageLoc, "blue", "subtle")}</p>
        </div>
        <div class="page-actions">
          <button type="button" class="btn" id="sp-refresh">${ICONS.refresh}<span>刷新</span></button>
        </div>
      </div>
      <div id="sp-tabs"></div>
      <div id="sp-panel"></div>`;

    async function renderUnpostedTab() {
      const panel = $("#sp-panel");
      if (!panel) return;
      let curQ = "";
      let curMinAge = 0;
      panel.innerHTML = `
        <div class="toolbar">
          <select id="unp-age" style="min-width:130px;">
            <option value="0">全部账龄</option>
            <option value="7">超 7 天（预警）</option>
            <option value="30">超 30 天（僵尸单）</option>
          </select>
          <div id="unp-sf-slot"></div>
          <button type="button" class="btn btn-sm btn-tonal" id="unp-go">查询</button>
          <button type="button" class="btn btn-sm" id="unp-reset">重置</button>
          <button type="button" class="btn btn-sm" id="unp-export" style="margin-left:auto;">${ICONS.download}<span>导出催办清单 (.xlsx)</span></button>
        </div>
        <div id="unp-summary" class="chart-chips" style="margin:0 0 12px;"></div>
        <div id="unp-dt"></div>`;

      const sf = mountSearchField($("#unp-sf-slot"), {
        placeholder: "搜索领料单 / 物料 / 申请人 / 订单…",
        width: "260px",
        onChange: (v) => { curQ = v.trim(); },
        onSubmit: () => loadUnposted(),
      });

      let dt = null;
      async function loadUnposted() {
        curQ = (sf ? sf.getValue() : curQ).trim();
        curMinAge = Number($("#unp-age")?.value || 0);
        const res = await api(
          `/api/picking/unposted?storage_loc=${encodeURIComponent(state.storageLoc)}&q=${encodeURIComponent(curQ)}&min_age_days=${curMinAge}`
        );
        const items = res.items || [];
        const sm = res.summary || { total: items.length, over_7d: 0, over_30d: 0 };

        const byUser = new Map();
        items.forEach((r) => {
          const k = r.applicant_name || "未填写";
          byUser.set(k, (byUser.get(k) || 0) + 1);
        });
        const topUsers = Array.from(byUser.entries()).sort((a, b) => b[1] - a[1]).slice(0, 4);
        const sumEl = $("#unp-summary");
        if (sumEl) {
          sumEl.innerHTML =
            `<div class="chart-chip"><div class="chart-chip-lbl"><span class="sq" style="background:var(--a-red);"></span>活跃卡单</div><b>${sm.total} 条</b></div>` +
            `<div class="chart-chip"><div class="chart-chip-lbl"><span class="sq" style="background:#dc2626;"></span>超 30 天</div><b style="color:var(--color-text-error-primary);">${sm.over_30d || 0} 条</b></div>` +
            `<div class="chart-chip"><div class="chart-chip-lbl"><span class="sq" style="background:var(--a-amber);"></span>超 7 天</div><b>${sm.over_7d || 0} 条</b></div>` +
            topUsers
              .map(
                ([u, cnt]) =>
                  `<div class="chart-chip"><div class="chart-chip-lbl"><span class="sq" style="background:var(--a-blue,#2563eb);"></span>${esc(u)}</div><b>${cnt} 单</b></div>`
              )
              .join("");
        }

        if (!dt) {
          dt = mountDataTable($("#unp-dt"), {
            stateKey: "unposted",
            pageSize: 30,
            selectable: false,
            totalLabel: "未过账卡单",
            searchPlaceholder: "结果内快速检索…",
            searchKeys: ["pick_no", "design_code", "sap_code", "master_name", "material_desc", "applicant_name", "order_no"],
            rowKey: (r, i) => `${r.pick_no}_${r.sap_code}_${i}`,
            columns: [
              { key: "pick_no", label: "SAP 领料单号", render: (r) => `<span class="code-sap" title="${esc(r.pick_no || "-")}">${esc(r.pick_no || "-")}</span>` },
              {
                key: "design_code",
                label: "物料编码",
                render: (r) =>
                  CellStack(esc(r.design_code || r.sap_code), esc(r.sap_code), {
                    maxWidth: "152px",
                    mono: true,
                    subMono: true,
                    title: `${r.design_code || ""} / ${r.sap_code || ""}`,
                  }),
              },
              {
                key: "master_name",
                label: "物料描述",
                render: (r) => CellTrunc(r.master_name || r.material_desc || "-", { maxWidth: "175px" }),
              },
              { key: "storage_loc", label: "库位", render: (r) => Chip(r.storage_loc || "-", "neutral", "caption") },
              { key: "pick_qty", label: "数量", thClass: "col-num", tdClass: "num", sortVal: (r) => Number(r.pick_qty || 0), render: (r) => `<span class="num ${Number(r.pick_qty || 0) === 0 ? "num-zero" : "num-red"}">${fmt(r.pick_qty)}</span>` },
              { key: "applicant_name", label: "申请人", render: (r) => CellTrunc(r.applicant_name || "-", { maxWidth: "88px" }) },
              {
                key: "approval_status",
                label: "审批状态",
                render: (r) => Chip(r.approval_status || "待审批", String(r.approval_status || "").includes("批准") ? "lime" : "yellow", "caption"),
              },
              {
                key: "age_days",
                label: "账龄",
                sortVal: (r) => Number(r.age_days ?? -1),
                filterVal: (r) => (r.age_level === "critical" ? "超30天" : r.age_level === "warn" ? "超7天" : "7天内"),
                render: (r) => {
                  const d = r.age_days;
                  if (d === null || d === undefined) return `<span class="muted">-</span>`;
                  const tone = r.age_level === "critical" ? "rose" : r.age_level === "warn" ? "yellow" : "neutral";
                  return Chip(`${d}天`, tone, "caption", `创建于 ${r.create_date || "-"}`);
                },
              },
              { key: "create_date", label: "创建日期", render: (r) => `<span class="muted tabular-nums" style="font-size:12px;">${esc(r.create_date || "-")}</span>` },
              {
                key: "_ops",
                label: "操作",
                thClass: "ops",
                tdClass: "ops",
                filterable: false,
                render: (r) =>
                  renderSapPickPdfButtons(
                    r.pick_no,
                    r.has_pdf,
                    r.plant || "3300",
                    Boolean(r.can_export_pdf ?? (r.approval_status === "批准" || r.posted_flag === "X")),
                    r.approval_status
                  ),
              },
            ],
            rows: items,
            onAfterRender: (bodyEl) => bindSapPickPdfButtons(bodyEl, loadUnposted),
          });
        } else {
          dt.setRows(items, { clearFilters: true });
        }
      }

      $("#unp-go").onclick = loadUnposted;
      $("#unp-age").onchange = loadUnposted;
      $("#unp-reset").onclick = () => {
        if (sf) sf.setValue("");
        curQ = "";
        curMinAge = 0;
        if ($("#unp-age")) $("#unp-age").value = "0";
        if (dt) dt.clearColFilters({ silent: true });
        loadUnposted();
      };
      $("#unp-export").onclick = async () => {
        const btn = $("#unp-export");
        await withButtonLock(btn, async () => {
          const qs = `storage_loc=${encodeURIComponent(state.storageLoc)}&q=${encodeURIComponent((sf ? sf.getValue() : curQ).trim())}&min_age_days=${Number($("#unp-age")?.value || 0)}`;
          await PMCS.downloadAuthedFile(`/api/picking/unposted/export?${qs}`, "SAP未过账卡单催办清单.xlsx");
          toast("已导出未过账卡单催办清单", "ok");
        }, "导出中…");
      };
      await loadUnposted();
    }

    async function renderSapPickingTab() {
      const panel = $("#sp-panel");
      if (!panel) return;
      let postedFilter = "ALL";
      let curQ = "";

      panel.innerHTML = `
        <div class="kpis" id="sp-kpis"></div>
        <div class="toolbar">
          <select id="sp-pf" style="min-width:165px;">
            <option value="ALL">全部记录</option>
            <option value="UNPOSTED">活跃未过账卡单</option>
            <option value="POSTED">仅已过账 (X)</option>
            <option value="NOT_POSTED_ALL">全部未标 X 记录</option>
          </select>
          <div id="sp-sf-slot"></div>
          <button type="button" class="btn btn-sm btn-tonal" id="sp-go">查询</button>
          <button type="button" class="btn btn-sm" id="sp-reset">重置</button>
        </div>
        <div id="sp-dt"></div>`;

      const sf = mountSearchField($("#sp-sf-slot"), {
        placeholder: "搜索领料单 / 物料编码 / 订单 / 申请人…",
        width: "260px",
        onChange: (v) => { curQ = v.trim(); },
        onSubmit: () => loadSap({ resetPage: true }),
      });

      const prevSpKpis = {};
      let spReqSeq = 0;
      const dt = mountDataTable($("#sp-dt"), {
        stateKey: "sap_picking",
        serverSide: true,
        hideSearch: true,
        pageSize: 50,
        pageSizeOptions: [30, 50, 100, 200, 500],
        totalLabel: "SAP 领料快照",
        rowKey: (r, i) => `${r.pick_no}_${r.sap_code}_${i}`,
        columns: [
          { key: "pick_no", label: "SAP 领料单号", render: (r) => `<span class="code-sap" title="${esc(r.pick_no || "-")}">${esc(r.pick_no || "-")}</span>` },
          {
            key: "design_code",
            label: "物料编码",
            render: (r) =>
              CellStack(esc(r.design_code || r.sap_code), esc(r.sap_code), {
                maxWidth: "158px",
                mono: true,
                subMono: true,
                title: `${r.design_code || ""} / ${r.sap_code || ""}`,
              }),
          },
          {
            key: "master_name",
            label: "物料描述",
            filterable: false,
            render: (r) => CellTrunc(r.master_name || r.material_desc || "-", { maxWidth: "190px" }),
          },
          { key: "storage_loc", label: "库位", render: (r) => Chip(r.storage_loc || "-", "neutral", "caption") },
          { key: "pick_qty", label: "数量", thClass: "col-num", tdClass: "num", filterable: false, sortVal: (r) => Number(r.pick_qty || 0), render: (r) => `<span class="num${Number(r.pick_qty || 0) === 0 ? " num-zero" : ""}">${fmt(r.pick_qty)}</span>` },
          {
            key: "posted_flag",
            label: "过账状态",
            filterVal: (r) =>
              r.deleted_flag === "X"
                ? "已删除"
                : r.posted_flag === "X"
                ? "已过账"
                : r.closed_flag === "X"
                ? "已关闭"
                : r.is_unposted_active
                ? "卡单"
                : "未过账",
            render: (r) =>
              r.deleted_flag === "X"
                ? Chip("已删除", "neutral", "caption", "SAP 已标记删除 (X)，不占库存配额")
                : r.posted_flag === "X"
                ? Chip("已过账", "lime", "caption")
                : r.closed_flag === "X"
                ? Chip("已关闭", "neutral", "caption", "SAP 已标记关闭 (X)")
                : r.is_unposted_active
                ? Chip("卡单", "rose", "caption")
                : Chip("未过账", "neutral", "caption"),
          },
          {
            key: "approval_status",
            label: "审批状态",
            filterVal: (r) => r.approval_status || "(空白)",
            render: (r) => {
              if (r.deleted_flag === "X") {
                return Chip("已删除", "neutral", "caption", r.approval_status ? `SAP 已删除（原审批状态：${r.approval_status}）` : "SAP 已删除");
              }
              if (r.closed_flag === "X" && r.posted_flag !== "X" && !String(r.approval_status || "").includes("批准")) {
                return Chip("已关闭", "neutral", "caption", r.approval_status ? `SAP 已关闭（原审批状态：${r.approval_status}）` : "SAP 已关闭");
              }
              return r.approval_status
                ? Chip(r.approval_status, String(r.approval_status).includes("批准") ? "lime" : String(r.approval_status).includes("拒") ? "rose" : "yellow", "caption")
                : `<span class="muted">-</span>`;
            },
          },
          { key: "applicant_name", label: "申请人", render: (r) => CellTrunc(r.applicant_name || "-", { maxWidth: "100px" }) },
          { key: "create_date", label: "创建日期", render: (r) => `<span class="muted tabular-nums" style="font-size:12px;">${esc(r.create_date || "-")}</span>` },
          {
            key: "_ops",
            label: "操作",
            thClass: "ops",
            tdClass: "ops",
            filterable: false,
            render: (r) =>
              renderSapPickPdfButtons(
                r.pick_no,
                r.has_pdf,
                r.plant || "3300",
                Boolean(r.can_export_pdf ?? (r.deleted_flag !== "X" && (r.approval_status === "批准" || r.posted_flag === "X"))),
                r.approval_status,
                { deletedFlag: r.deleted_flag, closedFlag: r.closed_flag }
              ),
          },
        ],
        rows: [],
        totalRows: 0,
        onQueryChange: (qState) => loadSap({ queryState: qState, preserveState: true }),
        onAfterRender: (bodyEl) => bindSapPickPdfButtons(bodyEl, () => loadSap({ preserveState: true })),
      });

      async function loadSap(opts = {}) {
        postedFilter = $("#sp-pf").value;
        curQ = (sf ? sf.getValue() : curQ).trim();
        if (opts.clearFilters) dt.clearColFilters({ silent: true });
        if (opts.resetPage) dt.setPage(1);
        const qst = opts.queryState || dt.getState();
        const reqId = ++spReqSeq;

        const qs = new URLSearchParams({
          posted_filter: postedFilter,
          storage_loc: state.storageLoc,
          q: curQ,
          page: String(opts.resetPage ? 1 : qst.page || 1),
          page_size: String(qst.pageSize || 50),
          sort_by: qst.sortKey || "",
          sort_dir: qst.sortDir || "desc",
        });
        if (qst.colFilters && Object.keys(qst.colFilters).length > 0) {
          qs.set("col_filters", JSON.stringify(qst.colFilters));
        }
        const res = await api(`/api/sap-picking/records?${qs.toString()}`);
        if (reqId !== spReqSeq) return;
        const st = res.stats || {};
        const items = res.items || [];

        const kpiEl = $("#sp-kpis");
        if (kpiEl) {
          if (!kpiEl.querySelector("[data-sp-kpi]")) {
            kpiEl.innerHTML = `
              <div class="stat-card"><div class="kpi-k">SAP 全量记录</div><div class="kpi-v tabular-nums" data-sp-kpi="total_all">0</div></div>
              <div class="stat-card"><div class="kpi-k">已过账发货 (X)</div><div class="kpi-v tabular-nums num-ok" data-sp-kpi="posted_cnt">0</div></div>
              <div class="stat-card"><div class="kpi-k">未过账活跃卡单</div><div class="kpi-v tabular-nums num-red" data-sp-kpi="unposted_cnt">0</div></div>
              <div class="stat-card"><div class="kpi-k">当前筛选命中</div><div class="kpi-v tabular-nums" data-sp-kpi="matched_cnt">0</div></div>`;
          }
          ["total_all", "posted_cnt", "unposted_cnt", "matched_cnt"].forEach((k) => {
            const el = kpiEl.querySelector(`[data-sp-kpi="${k}"]`);
            if (!el) return;
            const target = Number(st[k] || 0);
            const prev = prevSpKpis[k];
            if (prev === target) {
              el.dataset.prevVal = String(target);
              el.textContent = fmt(target);
            } else {
              if (typeof prev === "number") el.dataset.prevVal = String(prev);
              else if (target === 0) el.dataset.prevVal = "0";
              animateCountUp(el, target, typeof prev === "number" ? prev : 0);
              prevSpKpis[k] = target;
            }
          });
        }

        dt.setRows(items, {
          total: res.total ?? st.matched_cnt ?? items.length,
          page: res.page ?? (opts.resetPage ? 1 : qst.page || 1),
          facets: res.facets || undefined,
          preserveState: !!opts.preserveState,
        });
      }

      $("#sp-go").onclick = () => loadSap({ resetPage: true });
      $("#sp-pf").onchange = () => loadSap({ clearFilters: true, resetPage: true });
      $("#sp-reset").onclick = () => {
        $("#sp-pf").value = "ALL";
        postedFilter = "ALL";
        if (sf) sf.setValue("");
        curQ = "";
        loadSap({ clearFilters: true, resetPage: true });
      };
      await loadSap();
    }

    async function loadActiveTab() {
      if (activeTab === "unposted" && canUnposted) await renderUnpostedTab();
      else await renderSapPickingTab();
    }

    mountTabs($("#sp-tabs"), {
      variant: "pill",
      activeId: activeTab,
      panelEl: $("#sp-panel"),
      tabs,
      onChange: (id) => {
        activeTab = id;
        loadActiveTab();
      },
    });
    $("#sp-refresh").onclick = loadActiveTab;
    await loadActiveTab();
  }

  // ==================== 7. Borrows View & Modal ====================
  async function openBorrowModal(defaults = {}, onDone) {
    const projects = getProjectChoices();
    const defLoc = getConcreteLoc(defaults.storage_loc || state.storageLoc);
    const defToProj =
      defaults.to_project && defaults.to_project !== "ALL"
        ? defaults.to_project
        : state.pickProject && state.pickProject !== "ALL"
        ? state.pickProject
        : projects[0] || "HB";

    let selectedSap = defaults.sap_code || defaults.design_code || "";

    const m = openModal({
      title: "发起跨项目特批借调申请",
      subtitle: "向持有预留配额的项目借调物料，审批通过后将原子划转预留与到货锁库",
      size: "md",
      body: `
        <div class="form-grid">
          <label class="field full">
            <span>物料编码 / 名称检索 <b>*</b></span>
            <input type="text" id="br-mat" value="${esc(defaults.design_code || defaults.sap_code || "")}" placeholder="输入物料编码或名称，自动检索借出方项目…">
            <div id="br-mat-hint" class="field-hint">${defaults.material_name ? esc(defaults.material_name) : "选择物料后将自动加载持有可用预留的借出项目"}</div>
          </label>
          <label class="field">
            <span>存储地点 <b>*</b></span>
            <select id="br-loc">
              ${CONCRETE_LOCS.map((l) => `<option value="${l}" ${l === defLoc ? "selected" : ""}>${esc(LOC_NAMES[l] || l)}</option>`).join("")}
            </select>
          </label>
          <label class="field">
            <span>借入项目（需求方） <b>*</b></span>
            <select id="br-to">
              ${projects.map((p) => `<option value="${esc(p)}" ${p === defToProj ? "selected" : ""}>${esc(p)}</option>`).join("")}
            </select>
          </label>
          <label class="field full">
            <span>借出项目（让渡预留方） <b>*</b></span>
            <select id="br-from">
              <option value="">请先选择物料以加载可借出项目…</option>
            </select>
            <input type="text" id="br-from-custom" class="hidden" style="margin-top:6px;" placeholder="手动输入借出方项目号">
          </label>
          <label class="field">
            <span>借调数量 <b>*</b></span>
            <input type="number" id="br-qty" step="any" min="0.0001" value="1">
          </label>
          <label class="field">
            <span>后续还料采购单号 (PO)</span>
            <input type="text" id="br-po" placeholder="选填：如 PO4500123456">
          </label>
          <label class="field full">
            <span>借调原因说明</span>
            <input type="text" id="br-reason" placeholder="如：急单装配缺料，预计下周采购到货归还">
          </label>
        </div>`,
      footer: `
        <button type="button" class="btn" id="br-cancel">取消</button>
        <button type="button" class="btn btn-primary" id="br-submit">提交借调申请</button>`,
    });
    if (!m) return;

    async function loadLenderProjects() {
      const code = selectedSap || ($("#br-mat")?.value || "").trim();
      const loc = $("#br-loc")?.value || defLoc;
      const toProj = $("#br-to")?.value || defToProj;
      const fromSel = $("#br-from");
      const customInp = $("#br-from-custom");
      if (!code || !fromSel) return;

      try {
        const d = await api(
          `/api/materials/${encodeURIComponent(code)}/detail?storage_loc=${encodeURIComponent(loc)}&project_code=${encodeURIComponent(toProj)}`
        );
        const mat = d.material || {};
        if ($("#br-mat-hint")) {
          $("#br-mat-hint").textContent = `${mat.material_name || code} · SAP库 ${fmt(d.sap_qty)} · 公共池 ${fmt(d.free_pool)}`;
        }
        const lenders = (d.reservations || []).filter(
          (r) => String(r.project_code || "").toUpperCase() !== toProj.toUpperCase() && Number(r.remaining_qty || 0) > 0
        );
        if (lenders.length) {
          fromSel.innerHTML =
            lenders
              .map(
                (r) =>
                  `<option value="${esc(r.project_code)}">${esc(r.project_code)}（可借现货 ${fmt(r.allocated_stock)} / 预留 ${fmt(r.remaining_qty)}）</option>`
              )
              .join("") + `<option value="__CUSTOM__">其他（手动指定项目）</option>`;
          customInp.classList.add("hidden");
        } else {
          const otherProjects = projects.filter((p) => p.toUpperCase() !== toProj.toUpperCase());
          fromSel.innerHTML =
            `<option value="">当前库位暂无其他项目剩余预留</option>` +
            otherProjects.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("") +
            `<option value="__CUSTOM__">手动输入项目号…</option>`;
        }
      } catch (_) {}
    }

    attachMaterialSuggest($("#br-mat"), {
      getLoc: () => $("#br-loc").value,
      getProj: () => $("#br-to").value,
      onSelect: (it) => {
        selectedSap = it.sap_code;
        $("#br-mat").value = it.design_code || it.sap_code;
        loadLenderProjects();
      },
    });

    $("#br-from").onchange = () => {
      $("#br-from-custom").classList.toggle("hidden", $("#br-from").value !== "__CUSTOM__");
    };
    $("#br-loc").onchange = loadLenderProjects;
    $("#br-to").onchange = loadLenderProjects;
    $("#br-cancel").onclick = closeModal;

    $("#br-submit").onclick = () =>
      withButtonLock($("#br-submit"), async () => {
        const code = selectedSap || $("#br-mat").value.trim();
        const loc = $("#br-loc").value;
        const toProj = $("#br-to").value.trim();
        const fromProj =
          $("#br-from").value === "__CUSTOM__" ? $("#br-from-custom").value.trim() : $("#br-from").value.trim();
        const qty = Number($("#br-qty").value || 0);
        const po = $("#br-po").value.trim();
        const reason = $("#br-reason").value.trim();

        if (!code || !fromProj || !toProj || !(qty > 0)) {
          toast("请完整填写物料、借出项目、借入项目及有效数量", "error");
          return;
        }
        if (fromProj.toUpperCase() === toProj.toUpperCase()) {
          toast("借出项目与借入项目不能相同", "error");
          return;
        }
        try {
          await api("/api/borrows/apply", {
            method: "POST",
            body: {
              from_project: fromProj,
              to_project: toProj,
              code,
              storage_loc: loc,
              req_qty: qty,
              replenish_po_no: po,
              reason,
            },
          });
          toast("跨项目借调申请已提交，等待审批", "ok");
          closeModal();
          if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
          if (typeof onDone === "function") await onDone();
        } catch (err) {
          toast(err.message, "error");
        }
      }, "提交中…");

    if (selectedSap) loadLenderProjects();
  }

  async function viewBorrows() {
    setCrumbs("特批借调审批", "监控协同");
    const main = $("#main");
    if (!main) return;

    let curStatus = "ALL";
    let dt = null;
    let curItems = [];

    main.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title"><span class="page-title-row">特批借调审批 ${HelpTip("跨项目物料预留借调审批，批准后自动原子划转配额与到货锁库")}</span></h1>
        </div>
        <div class="page-actions">
          <button type="button" class="btn btn-primary" id="b-new">${ICONS.plus}<span>发起跨项目借调</span></button>
          <select id="b-status" style="width:auto;min-width:130px;height:34px;">
            <option value="ALL">全部状态</option>
            <option value="PENDING">待审批</option>
            <option value="APPROVED">已批准</option>
            <option value="REJECTED">已驳回</option>
          </select>
          <button type="button" class="btn" id="b-ref">${ICONS.refresh}<span>刷新</span></button>
        </div>
      </div>
      <div id="b-dt"></div>`;

    async function loadData() {
      curStatus = $("#b-status").value;
      let res;
      try {
        res = await api(`/api/borrows?status=${encodeURIComponent(curStatus)}`);
      } catch (err) {
        toast(err.message || "加载借调记录失败", "error");
        return;
      }
      const items = res.items || [];
      curItems = items;

      const stChip = (r) => {
        const st = typeof r === "string" ? r : r.status;
        if (st === "APPROVED") {
          if (r && r.is_picked) return Chip("已批准·已提单", "blue", "caption");
          if (r && Number(r.picked_qty || 0) > 0) return Chip(`已批准·待领 ${fmt(r.remaining_borrow_qty)}`, "lime", "caption");
          return Chip("已批准·待领料", "lime", "caption");
        }
        return st === "REJECTED" ? Chip("已驳回", "rose", "caption") : Chip("待审批", "yellow", "caption");
      };

      if (!dt) {
        dt = mountDataTable($("#b-dt"), {
          stateKey: "borrows",
          pageSize: 20,
          totalLabel: "借调申请记录",
          searchPlaceholder: "搜索项目 / 物料 / 申请人…",
          searchKeys: ["from_project", "to_project", "design_code", "sap_code", "material_name", "applicant_name", "replenish_po_no"],
          rowKey: (r) => String(r.id),
          columns: [
            {
              key: "id",
              label: "借调单号",
              render: (r) =>
                CellStack(
                  `<button type="button" class="cell-link" data-b-view="${r.id}">#${r.id}</button>`,
                  esc((r.created_at || "").slice(5, 16)),
                  { maxWidth: "120px", mono: true, title: `#${r.id} · ${r.created_at || ""}` }
                ),
            },
            {
              key: "design_code",
              label: "物料编码",
              render: (r) =>
                CellStack(esc(r.design_code || r.sap_code), esc(r.material_name || r.sap_code), {
                  maxWidth: "215px",
                  mono: true,
                  title: `${r.design_code || r.sap_code} ${r.material_name || ""}`,
                }),
            },
            {
              key: "from_project",
              label: "借调方向",
              render: (r) =>
                `<div class="cell-tags">${Chip(r.from_project, "yellow", "caption")}<span class="muted">→</span>${Chip(r.to_project, "blue", "caption")}</div>`,
            },
            { key: "storage_loc", label: "库位", render: (r) => Chip(r.storage_loc || "1001", "neutral", "caption") },
            { key: "req_qty", label: "数量", thClass: "col-num", tdClass: "num", sortVal: (r) => Number(r.req_qty || 0), render: (r) => `<span class="num${Number(r.req_qty || 0) === 0 ? " num-zero" : ""}">${fmt(r.req_qty)}</span>` },
            { key: "applicant_name", label: "申请人", render: (r) => CellTrunc(r.applicant_name || "-", { maxWidth: "100px" }) },
            { key: "replenish_po_no", label: "还料 PO", render: (r) => CellTrunc(r.replenish_po_no || "-", { maxWidth: "115px", mono: true }) },
            {
              key: "status",
              label: "审批状态",
              filterVal: (r) => (r.status === "APPROVED" ? (r.is_picked ? "已批准·已提单" : "已批准·待领料") : r.status === "REJECTED" ? "已驳回" : "待审批"),
              render: (r) => {
                const tip = [r.approver_name ? `审批人：${r.approver_name}` : "", r.approve_note ? `备注：${r.approve_note}` : ""].filter(Boolean).join(" · ");
                return `<span ${tip ? `data-tip="${esc(tip)}"` : ""}>${stChip(r)}</span>`;
              },
            },
            {
              key: "_ops",
              label: "操作",
              thClass: "ops",
              tdClass: "ops",
              filterable: false,
              render: (r) => `
                <div class="row-ops">
                  ${isAdmin() && r.status === "PENDING" ? `<button type="button" class="btn btn-xs btn-tonal" data-bact="APPROVE" data-bid="${r.id}">批准</button>` : ""}
                  ${r.status === "APPROVED" && !r.is_picked && hasPerm("picking") ? `<button type="button" class="btn btn-xs btn-tonal" data-b-pick="${r.id}">去领料</button>` : ""}
                  <button type="button" class="btn-icon-sm" data-b-view="${r.id}" data-tip="查看借调详情">${ICONS.eye}</button>
                  ${isAdmin() && r.status === "PENDING" ? `<button type="button" class="btn-icon-sm" data-b-more="${r.id}" data-tip="更多操作">${ICONS.more}</button>` : ""}
                </div>`,
            },
          ],
          rows: items,
          onAfterRender: (bodyEl) => {
            const reviewBorrow = async (row, action, triggerBtn = null) => {
              const bid = String(row.id);
              const isReject = action === "REJECT";
              const note = await openPromptModal({
                title: isReject ? "驳回跨项目借调" : "批准跨项目借调",
                message: isReject
                  ? `驳回 #${bid}（${row.from_project} → ${row.to_project}，${row.design_code || row.sap_code}）？`
                  : `批准 #${bid}（${row.from_project} → ${row.to_project} × ${fmt(row.req_qty)}）：优先由公共池补入，不足时保留 ${row.from_project} 预留待自动补回。`,
                label: isReject ? "驳回原因" : "审批备注（可选）",
                placeholder: isReject ? "请填写驳回原因" : "同意借调",
                required: isReject,
                confirmText: isReject ? "确认驳回" : "确认批准",
                tone: isReject ? "danger" : "primary",
              });
              if (note === null) return;
              await withButtonLock(triggerBtn, async () => {
                try {
                  await api(`/api/borrows/${bid}/review`, {
                    method: "POST",
                    body: { action, approve_note: note },
                  });
                  toast(isReject ? "已驳回借调申请" : "已批准并完成额度调拨", "ok");
                  closeDrawer();
                  if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
                  await loadData();
                } catch (err) {
                  toast(err.message, "error");
                }
              }, isReject ? "驳回中…" : "审批中…");
            };
            const openBorrowDetail = (row) => {
              openDrawer({
                title: `跨项目借调 #${row.id}`,
                subtitle: `${row.from_project} → ${row.to_project} · ${row.design_code || row.sap_code}`,
                size: "md",
                body: `
                  <div class="dr-kv-grid">
                    <div class="dr-kv"><small>借调单号</small><b class="mono">#${row.id}</b></div>
                    <div class="dr-kv"><small>申请时间</small><span class="tabular-nums">${esc((row.created_at || "-").slice(0, 19))}</span></div>
                    <div class="dr-kv"><small>物料编码</small><b class="mono">${esc(row.design_code || row.sap_code)}</b></div>
                    <div class="dr-kv"><small>SAP 物料号</small><span class="mono">${esc(row.sap_code || "-")}</span></div>
                    <div class="dr-kv full"><small>物料名称</small><span>${esc(row.material_name || "-")}</span></div>
                    <div class="dr-kv"><small>借调方向</small><div class="cell-tags">${Chip(row.from_project, "yellow", "caption")}<span class="muted">→</span>${Chip(row.to_project, "blue", "caption")}</div></div>
                    <div class="dr-kv"><small>库位 / 数量</small><b>${esc(row.storage_loc || "1001")} · ${fmt(row.req_qty)}</b></div>
                    <div class="dr-kv"><small>申请人</small><span>${esc(row.applicant_name || "-")}</span></div>
                    <div class="dr-kv"><small>还料 PO</small><span class="mono">${esc(row.replenish_po_no || "-")}</span></div>
                    <div class="dr-kv full"><small>借调原因</small><span>${esc(row.reason || "无")}</span></div>
                    <div class="dr-kv"><small>审批状态</small><div>${stChip(row)}</div></div>
                    <div class="dr-kv"><small>领料进度</small><span class="tabular-nums">${row.status === "APPROVED" ? `${row.is_picked ? "已提单" : "已提"} ${fmt(row.picked_qty || 0)} / ${fmt(row.req_qty)}` : "-"}</span></div>
                    <div class="dr-kv"><small>审批人</small><span>${esc(row.approver_name || "-")}</span></div>
                    ${row.approve_note ? `<div class="dr-kv full"><small>审批备注</small><span>${esc(row.approve_note)}</span></div>` : ""}
                  </div>`,
                footer:
                  isAdmin() && row.status === "PENDING"
                    ? `<button type="button" class="btn btn-sm" id="dr-b-rej" style="color:var(--color-text-error-primary);">驳回</button>
                       <button type="button" class="btn btn-sm btn-primary" id="dr-b-ok">批准借调</button>`
                    : row.status === "APPROVED" && !row.is_picked && hasPerm("picking")
                    ? `<button type="button" class="btn btn-sm btn-primary" id="dr-b-pick">去领料</button>`
                    : "",
              });
              const okBtn = $("#dr-b-ok");
              const rejBtn = $("#dr-b-rej");
              const pickBtn = $("#dr-b-pick");
              if (okBtn) okBtn.onclick = () => reviewBorrow(row, "APPROVE", okBtn);
              if (rejBtn) rejBtn.onclick = () => reviewBorrow(row, "REJECT", rejBtn);
              if (pickBtn) pickBtn.onclick = () => openPickingForBorrow(row);
            };
            const openPickingForBorrow = async (row) => {
              try {
                const det = await api(
                  `/api/materials/${encodeURIComponent(row.sap_code)}/detail?storage_loc=${encodeURIComponent(row.storage_loc || "1001")}&project_code=${encodeURIComponent(row.to_project || "")}`
                );
                closeDrawer();
                await openPickingFlowModal(() => { if (PMCS.navigate) PMCS.navigate("picking"); }, {
                  projectCode: row.to_project,
                  storageLoc: row.storage_loc || "1001",
                  initialMaterial: det,
                  initialQty: Number(row.remaining_borrow_qty || row.req_qty || 1),
                  initialRemark: `特批借调#${row.id}(${row.from_project}→${row.to_project})`,
                });
              } catch (err) {
                toast(err.message || "打开领料单失败", "error");
              }
            };
            bodyEl.querySelectorAll("[data-b-pick]").forEach((btn) => {
              btn.onclick = () => {
                const row = curItems.find((x) => String(x.id) === btn.dataset.bPick);
                if (row) openPickingForBorrow(row);
              };
            });
            bodyEl.querySelectorAll("[data-b-view]").forEach((el) => {
              el.onclick = () => {
                const row = curItems.find((x) => String(x.id) === el.dataset.bView);
                if (row) openBorrowDetail(row);
              };
            });
            bodyEl.querySelectorAll("[data-bact]").forEach((btn) => {
              btn.onclick = () => {
                const row = curItems.find((x) => String(x.id) === btn.dataset.bid);
                if (row) reviewBorrow(row, btn.dataset.bact, btn);
              };
            });
            bodyEl.querySelectorAll("[data-b-more]").forEach((btn) => {
              btn.onclick = (ev) => {
                ev.stopPropagation();
                const row = curItems.find((x) => String(x.id) === btn.dataset.bMore);
                if (!row) return;
                openRowActionMenu(btn, [
                  { label: "查看详情", icon: ICONS.eye, onClick: () => openBorrowDetail(row) },
                  { sep: true },
                  { label: "驳回申请", icon: ICONS.x, danger: true, onClick: () => reviewBorrow(row, "REJECT") },
                ]);
              };
            });
          },
        });
      } else {
        dt.setRows(items, { clearFilters: true });
      }
    }

    $("#b-new").onclick = () => openBorrowModal({}, loadData);
    $("#b-status").onchange = loadData;
    $("#b-ref").onclick = loadData;

    await loadData();
  }

  // ==================== 8. Audit & Variance View ====================
  async function viewAudit() {
    setCrumbs("领料留痕与预警", "监控协同");
    const main = $("#main");
    if (!main) return;

    let activeTab = "variance";
    let alerts = [];
    let trails = [];
    let trailsTotal = 0;
    let trailsFacets = {};
    let trailsReqSeq = 0;
    let trailsDt = null;
    let tabsCtrl = null;

    main.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title"><span class="page-title-row">领料留痕与预警 ${HelpTip("监控未经平台放行的 SAP 库存异常减少及全链路领料快照留痕")}</span></h1>
        </div>
        <div class="page-actions">
          <button type="button" class="btn" id="au-ref">${ICONS.refresh}<span>刷新</span></button>
        </div>
      </div>
      <div id="au-tabs"></div>
      <div id="au-panel"></div>`;

    async function loadTrailsPage(qState) {
      const qst = qState || (trailsDt ? trailsDt.getState() : { page: 1, pageSize: 50, sortKey: "", sortDir: "desc", searchVal: "", colFilters: {} });
      const reqId = ++trailsReqSeq;
      const qs = new URLSearchParams({
        q: qst.searchVal || "",
        page: String(qst.page || 1),
        page_size: String(qst.pageSize || 50),
        sort_by: qst.sortKey || "",
        sort_dir: qst.sortDir || "desc",
      });
      if (qst.colFilters && Object.keys(qst.colFilters).length > 0) {
        qs.set("col_filters", JSON.stringify(qst.colFilters));
      }
      const r2 = await api(`/api/audit/trails?${qs.toString()}`);
      if (reqId !== trailsReqSeq) return;
      trails = r2.items || [];
      trailsTotal = Number(r2.total ?? trails.length);
      trailsFacets = r2.facets || {};
      const tBadge = $("#au-tabs [data-tab-id='trails'] .bui-tab-badge");
      if (tBadge) tBadge.textContent = String(trailsTotal);
      if (trailsDt) {
        trailsDt.setRows(trails, {
          total: trailsTotal,
          page: r2.page ?? (qst.page || 1),
          facets: trailsFacets,
          preserveState: true,
        });
      }
    }

    async function fetchAll() {
      const [r1, r2] = await Promise.all([
        api("/api/alerts/variance"),
        api("/api/audit/trails?page=1&page_size=50"),
      ]);
      alerts = r1.items || [];
      trails = r2.items || [];
      trailsTotal = Number(r2.total ?? trails.length);
      trailsFacets = r2.facets || {};
      const openCnt = alerts.filter((a) => a.alert_status === "OPEN").length;

      if (!tabsCtrl) {
        tabsCtrl = mountTabs($("#au-tabs"), {
          variant: "pill",
          activeId: activeTab,
          panelEl: $("#au-panel"),
          tabs: [
            { id: "variance", label: "库存异常减量预警", badge: openCnt || "" },
            { id: "trails", label: "全链路领料留痕总表", badge: trailsTotal },
          ],
          onChange: (id) => {
            activeTab = id;
            renderPanel();
          },
        });
      } else {
        const vBadge = $("#au-tabs [data-tab-id='variance'] .bui-tab-badge");
        if (vBadge) vBadge.textContent = openCnt ? String(openCnt) : "";
        const tBadge = $("#au-tabs [data-tab-id='trails'] .bui-tab-badge");
        if (tBadge) tBadge.textContent = String(trailsTotal);
      }
      renderPanel();
    }

    function renderPanel() {
      const panel = $("#au-panel");
      if (!panel) return;

      if (activeTab === "variance") {
        const openAlerts = alerts.filter((a) => a.alert_status === "OPEN");
        let selectedIds = new Set();
        panel.innerHTML = `
          ${
            isAdmin() && openAlerts.length
              ? `<div class="toolbar" style="margin-bottom:10px;justify-content:space-between;">
                   <span class="muted" style="font-size:12.5px;">当前有 <b>${openAlerts.length}</b> 条未处理库存异动预警，勾选后可批量核查销警</span>
                   <div style="display:flex;gap:8px;align-items:center;">
                     <button type="button" class="btn btn-sm btn-tonal" id="au-batch-sel" disabled>批量销警选中 (0)</button>
                     <button type="button" class="btn btn-sm" id="au-batch-all">全部未处理一键销警 (${openAlerts.length})</button>
                   </div>
                 </div>`
              : ""
          }
          <div id="au-var-dt"></div>`;
        const doBatchResolve = async (ids, label) => {
          const openTargetIds = ids.filter((id) => openAlerts.some((a) => Number(a.id) === Number(id)));
          if (!openTargetIds.length) {
            toast("所选记录中没有未处理预警", "warn");
            return;
          }
          const note = await openPromptModal({
            title: "批量核查销警",
            message: `确认将 ${label}（共 ${openTargetIds.length} 条未处理预警）标记为已核查？`,
            label: "核查处理说明",
            defaultValue: "已核实为正常 SAP 发料/盘点差异",
            required: true,
            confirmText: "确认批量销警",
          });
          if (note === null) return;
          try {
            const res = await api("/api/alerts/variance/batch-resolve", {
              method: "POST",
              body: { ids: openTargetIds, handled_note: note },
            });
            toast(`已批量销警 ${res.resolved_count ?? openTargetIds.length} 条预警`, "ok");
            if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
            await fetchAll();
          } catch (err) {
            toast(err.message, "error");
          }
        };
        if ($("#au-batch-sel")) {
          $("#au-batch-sel").onclick = () => doBatchResolve(Array.from(selectedIds).map(Number), "已勾选预警");
        }
        if ($("#au-batch-all")) {
          $("#au-batch-all").onclick = () => doBatchResolve(openAlerts.map((a) => Number(a.id)), "全部未处理预警");
        }
        mountDataTable($("#au-var-dt"), {
          stateKey: "audit_variance",
          pageSize: 20,
          selectable: isAdmin(),
          onSelectionChange: (selSet) => {
            selectedIds = new Set(selSet || []);
            const openSelCnt = Array.from(selectedIds).filter((id) => openAlerts.some((a) => String(a.id) === String(id))).length;
            const bSel = $("#au-batch-sel");
            if (bSel) {
              bSel.disabled = openSelCnt === 0;
              bSel.textContent = `批量销警选中 (${openSelCnt})`;
            }
          },
          totalLabel: "异常减量预警",
          searchPlaceholder: "搜索物料编码 / 名称 / 库位…",
          searchKeys: ["design_code", "sap_code", "material_name", "storage_loc", "handled_note"],
          rowKey: (r) => String(r.id),
          columns: [
            {
              key: "design_code",
              label: "物料编码",
              render: (r) =>
                CellStack(esc(r.design_code || r.sap_code), esc(r.sap_code), {
                  maxWidth: "170px",
                  mono: true,
                  subMono: true,
                  title: `${r.design_code || ""} / ${r.sap_code || ""}`,
                }),
            },
            { key: "material_name", label: "物料名称", render: (r) => CellTrunc(r.material_name || "-", { maxWidth: "200px" }) },
            { key: "storage_loc", label: "库位", render: (r) => Chip(r.storage_loc || "-", "neutral", "caption") },
            { key: "prev_qty", label: "上期", thClass: "col-num", tdClass: "num", sortVal: (r) => Number(r.prev_qty || 0), render: (r) => `<span class="num${Number(r.prev_qty || 0) === 0 ? " num-zero" : ""}">${fmt(r.prev_qty)}</span>` },
            { key: "platform_issued_qty", label: "平台领料", thClass: "col-num", tdClass: "num", sortVal: (r) => Number(r.platform_issued_qty || 0), render: (r) => `<span class="num${Number(r.platform_issued_qty || 0) === 0 ? " num-zero" : ""}">${fmt(r.platform_issued_qty)}</span>` },
            { key: "curr_qty", label: "本期", thClass: "col-num", tdClass: "num", sortVal: (r) => Number(r.curr_qty || 0), render: (r) => `<span class="num${Number(r.curr_qty || 0) === 0 ? " num-zero" : ""}">${fmt(r.curr_qty)}</span>` },
            { key: "unexplained_drop", label: "异常减少", thClass: "col-num", tdClass: "num", sortVal: (r) => Number(r.unexplained_drop || 0), render: (r) => `<span class="num ${Number(r.unexplained_drop || 0) === 0 ? "num-zero" : "num-red"}">${Number(r.unexplained_drop || 0) === 0 ? "0" : "-" + fmt(r.unexplained_drop)}</span>` },
            { key: "detected_at", label: "发现时间", render: (r) => `<span class="muted tabular-nums" style="font-size:12px;">${esc((r.detected_at || "").slice(5, 16))}</span>` },
            {
              key: "alert_status",
              label: "状态",
              filterVal: (r) => (r.alert_status === "OPEN" ? "未处理" : "已核查"),
              render: (r) => (r.alert_status === "OPEN" ? Chip("未处理", "rose", "caption") : Chip("已核查", "lime", "caption", r.handled_note || "")),
            },
            {
              key: "_ops",
              label: "操作",
              thClass: "ops",
              tdClass: "ops",
              filterable: false,
              render: (r) => `
                <div class="row-ops">
                  ${isAdmin() && r.alert_status === "OPEN" ? `<button type="button" class="btn btn-xs btn-tonal" data-au-res="${r.id}">销警</button>` : ""}
                  <button type="button" class="btn-icon-sm" data-au-view="${r.id}" data-tip="查看预警详情">${ICONS.eye}</button>
                </div>`,
            },
          ],
          rows: alerts,
          onAfterRender: (bodyEl) => {
            bodyEl.querySelectorAll("[data-au-view]").forEach((btn) => {
              btn.onclick = () => {
                const row = alerts.find((x) => String(x.id) === btn.dataset.auView);
                if (!row) return;
                openDrawer({
                  title: `库存异常预警 #${row.id}`,
                  subtitle: `${row.design_code || row.sap_code} · 库位 ${row.storage_loc || "-"}`,
                  size: "md",
                  body: `
                    <div class="dr-kv-grid">
                      <div class="dr-kv"><small>发现时间</small><span class="tabular-nums">${esc(row.detected_at || "-")}</span></div>
                      <div class="dr-kv"><small>状态</small><div>${row.alert_status === "OPEN" ? Chip("未处理", "rose", "caption") : Chip("已核查", "lime", "caption")}</div></div>
                      <div class="dr-kv"><small>物料编码</small><b class="mono">${esc(row.design_code || "-")}</b></div>
                      <div class="dr-kv"><small>SAP 物料号</small><b class="mono">${esc(row.sap_code || "-")}</b></div>
                      <div class="dr-kv full"><small>物料名称</small><span>${esc(row.material_name || "-")}</span></div>
                      <div class="dr-kv"><small>上期 / 平台领料</small><span class="tabular-nums">${fmt(row.prev_qty)} / ${fmt(row.platform_issued_qty)}</span></div>
                      <div class="dr-kv"><small>本期 / 异常减少</small><b class="num-red tabular-nums">${fmt(row.curr_qty)} / -${fmt(row.unexplained_drop)}</b></div>
                      <div class="dr-kv full"><small>核查处理说明</small><span>${esc(row.handled_note || "待核查")}</span></div>
                    </div>`,
                });
              };
            });
            bodyEl.querySelectorAll("[data-au-res]").forEach((btn) => {
              btn.onclick = async () => {
                const aid = btn.dataset.auRes;
                const row = alerts.find((x) => String(x.id) === aid);
                if (!row) return;
                const note = await openPromptModal({
                  title: "核查并销警",
                  message: `物料 ${row.design_code || row.sap_code}（库位 ${row.storage_loc}）异常减少 ${fmt(row.unexplained_drop)}。请填写核查结果说明：`,
                  label: "核查处理说明",
                  defaultValue: "已线下核对盘点/领料差异",
                  required: true,
                  confirmText: "确认销警",
                });
                if (note === null) return;
                try {
                  await api(`/api/alerts/variance/${aid}/resolve`, {
                    method: "POST",
                    body: { handled_note: note },
                  });
                  toast("已核查销警", "ok");
                  if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
                  await fetchAll();
                } catch (err) {
                  toast(err.message, "error");
                }
              };
            });
          },
        });
      } else {
        trailsDt = mountDataTable(panel, {
          stateKey: "audit_trails",
          serverSide: true,
          pageSize: 50,
          pageSizeOptions: [30, 50, 100, 200, 500],
          totalLabel: "领料放行留痕",
          searchPlaceholder: "搜索单号 / 物料 / 申请人 / SAP单号…",
          rowKey: (r, i) => `${r.permit_no}_${r.sap_code}_${i}`,
          columns: [
            {
              key: "permit_no",
              label: "放行单号",
              render: (r) =>
                CellStack(esc(r.permit_no), esc((r.created_at || "").slice(5, 16)), {
                  maxWidth: "165px",
                  mono: true,
                  title: `${r.permit_no} · ${r.created_at || ""}`,
                }),
            },
            {
              key: "project_code",
              label: "项目 / 库位",
              render: (r) => `<div class="cell-tags">${Chip(r.project_code || "-", "neutral", "caption")}${Chip(r.storage_loc || "-", "neutral", "caption")}</div>`,
            },
            { key: "applicant_name", label: "申请人", render: (r) => CellTrunc(r.applicant_name || "-", { maxWidth: "100px" }) },
            {
              key: "design_code",
              label: "物料编码",
              render: (r) =>
                CellStack(esc(r.design_code || r.sap_code), esc(r.sap_code), {
                  maxWidth: "170px",
                  mono: true,
                  subMono: true,
                  title: `${r.design_code || ""} / ${r.sap_code || ""}`,
                }),
            },
            { key: "material_name", label: "物料名称", filterable: false, render: (r) => CellTrunc(r.material_name || "-", { maxWidth: "200px" }) },
            { key: "req_qty", label: "数量", thClass: "col-num", tdClass: "num", filterable: false, sortVal: (r) => Number(r.req_qty || 0), render: (r) => `<span class="num${Number(r.req_qty || 0) === 0 ? " num-zero" : ""}">${fmt(r.req_qty)}</span>` },
            {
              key: "snap_sap_qty",
              label: "快照(SAP/池)",
              filterable: false,
              render: (r) => `<span class="tabular-nums">${fmt(r.snap_sap_qty)} / ${fmt(r.snap_free_qty)}</span>`,
            },
            {
              key: "had_unposted_warning",
              label: "卡单预警",
              filterVal: (r) => (r.had_unposted_warning ? "有卡单" : "正常"),
              render: (r) => (r.had_unposted_warning ? Chip("有卡单", "rose", "caption") : Chip("正常", "gray", "caption")),
            },
            {
              key: "exec_status",
              label: "状态",
              render: (r) => Chip(r.exec_status || "-", r.exec_status === "SUCCESS" ? "lime" : r.exec_status === "CANCELLED" ? "neutral" : "blue", "caption"),
            },
            { key: "sap_doc_no", label: "SAP 单号", filterable: false, render: (r) => CellTrunc(r.sap_doc_no || "-", { maxWidth: "120px", mono: true }) },
          ],
          rows: trails,
          totalRows: trailsTotal,
          facets: trailsFacets,
          onQueryChange: (qState) => loadTrailsPage(qState),
        });
        const initSt = trailsDt.getState();
        if (initSt.searchVal || initSt.sortKey || Object.keys(initSt.colFilters || {}).length > 0 || initSt.pageSize !== 50) {
          loadTrailsPage(initSt);
        }
      }
    }

    $("#au-ref").onclick = fetchAll;
    await fetchAll();
  }

  // ==================== 9. General PDF Print Approval & Traceability Center (文件打印申请) ====================
  function _fmtFileSize(bytes) {
    const n = Number(bytes || 0);
    if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
    if (n >= 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${n} B`;
  }

  function _printApprovalChip(status) {
    if (status === "PENDING") return Chip("待审批", "amber", "bold");
    if (status === "APPROVED") return Chip("已批准", "lime", "bold");
    if (status === "REJECTED") return Chip("已驳回", "rose", "caption");
    if (status === "CANCELLED") return Chip("已取消", "neutral", "caption");
    return Chip(status || "-", "neutral", "caption");
  }

  function _printJobChip(row) {
    const st = String(row.print_status || "NONE").toUpperCase();
    const cnt = Number(row.print_count || 0);
    const totalF = Number(row.file_count || (row.files ? row.files.length : 1) || 1);
    const doneF = Number(row.printed_files ?? (cnt > 0 ? totalF : 0));
    const failF = Number(row.failed_files || 0);
    const tipParts = [];
    if (totalF > 1) tipParts.push(`附件进度：已出纸 ${doneF}/${totalF}${failF > 0 ? ` · 失败 ${failF}` : ""}`);
    if (row.last_printer) tipParts.push(`打印机：${row.last_printer}`);
    if (row.last_printed_by) tipParts.push(`打印人：${row.last_printed_by}`);
    if (row.last_printed_at) tipParts.push(`时间：${row.last_printed_at}`);
    if (row.last_print_error) tipParts.push(`异常：${row.last_print_error}`);
    const tip = tipParts.join(" · ");
    if (st === "QUEUED") return Chip(totalF > 1 ? `排队出纸 ${doneF}/${totalF}` : "排队出纸中…", "blue", "subtle", row.live_message || tip);
    if (st === "RUNNING") return Chip(totalF > 1 ? `出纸中 ${doneF}/${totalF}` : "正在出纸…", "blue", "bold", row.live_message || tip);
    if (st === "FAILED") return Chip(totalF > 1 && failF > 0 ? `部分失败 (${doneF}/${totalF})` : "出纸失败", "rose", "caption", tip || "打印失败，点击详情查看原因");
    if (st === "PARTIAL") return Chip(`部分出纸 ${doneF}/${totalF}`, "amber", "subtle", tip);
    if (cnt > 0 || st === "PRINTED") {
      const lbl = totalF > 1 ? `已全出纸${cnt > 1 ? ` ${cnt}轮` : ` (${totalF}份)`}` : `已出纸 ${Math.max(1, cnt)} 次`;
      return Chip(lbl, "lime", "subtle", tip);
    }
    if (row.status === "APPROVED") return Chip("待打印", "neutral", "caption", "已批准，可点击打印纸质单");
    return `<span class="muted">-</span>`;
  }

  function _printFileChip(f) {
    const st = String(f.print_status || "NONE").toUpperCase();
    const cnt = Number(f.print_count || 0);
    const tip = [
      f.last_printer ? `打印机：${f.last_printer}` : "",
      f.last_printed_by ? `打印人：${f.last_printed_by}` : "",
      f.last_printed_at ? `时间：${f.last_printed_at}` : "",
      f.last_print_error ? `异常：${f.last_print_error}` : "",
    ].filter(Boolean).join(" · ");
    if (st === "QUEUED") return Chip("排队中", "blue", "subtle", tip);
    if (st === "RUNNING") return Chip("出纸中", "blue", "bold", tip);
    if (st === "FAILED") return Chip("出纸失败", "rose", "caption", tip);
    if (cnt > 0 || st === "PRINTED") return Chip(`已出纸 ${Math.max(1, cnt)} 次`, "lime", "subtle", tip);
    return Chip("未出纸", "neutral", "caption", tip);
  }

  function openNewPrintReqModal(limits, onDone) {
    const projects = getProjectChoices();
    const maxFiles = limits?.max_files || (isAdmin() ? 20 : 10);
    const maxMb = limits?.max_mb || (isAdmin() ? 50 : 20);
    const maxPages = limits?.max_pages || (isAdmin() ? 200 : 50);
    const maxCopies = limits?.max_copies || 5;
    let pickedList = []; // [{ file, copies }]

    const m = openModal({
      title: "新建文件打印申请（支持多 PDF）",
      subtitle: "一次可上传多个 PDF 打包成一个申请单，管理员整单审核通过后按顺序全部出纸并全程留痕",
      size: "lg",
      body: `
        <div class="bui-dropzone" id="pr-dz" style="padding:16px;margin-bottom:12px;cursor:pointer;">
          <input type="file" id="pr-file-inp" accept=".pdf,application/pdf" multiple class="hidden">
          ${ICONS.upload}
          <h4 id="pr-dz-title">点击或拖拽添加一个或多个 PDF 文件（可多次追加）</h4>
          <p id="pr-dz-sub">仅限 .pdf · 最多 ${maxFiles} 个文件 · 单文件 ≤ ${maxMb} MB · 整单合计 ≤ ${maxPages} 页${isAdmin() ? "" : "（超大文件请联系管理员）"}</p>
        </div>

        <div id="pr-file-list-wrap" class="hidden" style="margin-bottom:12px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <span id="pr-file-summary" style="font-size:12.5px;font-weight:600;"></span>
            <div style="display:flex;align-items:center;gap:6px;">
              <span class="muted" style="font-size:12px;">统一份数：</span>
              <input type="number" id="pr-batch-copies" min="1" max="${maxCopies}" value="1" style="width:58px;height:28px;padding:2px 6px;font-size:12px;">
              <button type="button" class="btn btn-xs btn-tonal" id="pr-apply-copies">应用到全部</button>
              <button type="button" class="btn btn-xs" id="pr-clear-files">清空</button>
            </div>
          </div>
          <div class="tbl-shell" style="max-height:190px;overflow:auto;">
            <table class="tbl bui-table" style="font-size:12px;">
              <thead>
                <tr>
                  <th style="width:46px;">顺序</th>
                  <th>PDF 文件名</th>
                  <th style="width:86px;">大小</th>
                  <th style="width:92px;">份数 (1~${maxCopies})</th>
                  <th style="width:54px;">操作</th>
                </tr>
              </thead>
              <tbody id="pr-file-tbody"></tbody>
            </table>
          </div>
        </div>

        <div class="form-grid">
          <label class="field full">
            <span>申请标题 <b>*</b></span>
            <input type="text" id="pr-title" maxlength="80" placeholder="添加 PDF 后自动带出，也可自行修改（如：HB 机台装配工艺资料包）">
          </label>
          <label class="field">
            <span>关联项目（选填）</span>
            <select id="pr-proj">
              <option value="">不关联特定项目</option>
              ${projects.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("")}
            </select>
          </label>
          <label class="field">
            <span>默认份数（新增文件默认份数）</span>
            <input type="number" id="pr-copies" min="1" max="${maxCopies}" value="1">
          </label>
          <label class="field full">
            <span>打印用途 / 审批说明</span>
            <input type="text" id="pr-purpose" maxlength="300" placeholder="如：HB 机台装配工艺图纸、外协件检验清单等（便于管理员快速审核）">
          </label>
        </div>`,
      footer: `
        <button type="button" class="btn" id="pr-cancel">取消</button>
        <button type="button" class="btn btn-primary" id="pr-submit" disabled>提交打印申请</button>`,
    });
    if (!m) return;

    const dz = $("#pr-dz");
    const fileInp = $("#pr-file-inp");
    const listWrap = $("#pr-file-list-wrap");
    const tbody = $("#pr-file-tbody");
    const summaryEl = $("#pr-file-summary");
    const titleEl = $("#pr-title");
    const defCopiesEl = $("#pr-copies");
    const batchCopiesEl = $("#pr-batch-copies");
    const submitBtn = $("#pr-submit");

    const renderFileList = () => {
      if (!pickedList.length) {
        listWrap.classList.add("hidden");
        submitBtn.disabled = true;
        submitBtn.textContent = "提交打印申请";
        return;
      }
      listWrap.classList.remove("hidden");
      submitBtn.disabled = false;
      submitBtn.textContent = `提交打印申请（${pickedList.length} 个 PDF）`;
      const totalBytes = pickedList.reduce((acc, x) => acc + Number(x.file.size || 0), 0);
      summaryEl.textContent = `已添加 ${pickedList.length}/${maxFiles} 个 PDF（合计 ${_fmtFileSize(totalBytes)}，将按下方顺序依次出纸）`;
      tbody.innerHTML = pickedList
        .map(
          (item, idx) => `
          <tr>
            <td class="muted tabular-nums">#${idx + 1}</td>
            <td style="font-weight:500;max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(item.file.name)}">${esc(item.file.name)}</td>
            <td class="muted tabular-nums">${_fmtFileSize(item.file.size)}</td>
            <td><input type="number" class="pr-item-cp" data-idx="${idx}" min="1" max="${maxCopies}" value="${item.copies}" style="width:64px;height:26px;padding:2px 6px;font-size:12px;"></td>
            <td><button type="button" class="btn-icon-sm" data-pr-rm="${idx}" title="移除该文件">${ICONS.x}</button></td>
          </tr>`
        )
        .join("");

      tbody.querySelectorAll(".pr-item-cp").forEach((inp) => {
        inp.onchange = () => {
          const i = Number(inp.dataset.idx);
          let v = parseInt(inp.value || "1", 10);
          if (Number.isNaN(v) || v < 1) v = 1;
          if (v > maxCopies) v = maxCopies;
          inp.value = String(v);
          if (pickedList[i]) pickedList[i].copies = v;
        };
      });
      tbody.querySelectorAll("[data-pr-rm]").forEach((btn) => {
        btn.onclick = () => {
          const i = Number(btn.dataset.prRm);
          pickedList.splice(i, 1);
          renderFileList();
        };
      });
    };

    const addFiles = (rawFiles) => {
      const arr = Array.from(rawFiles || []);
      if (!arr.length) return;
      const defCp = Math.max(1, Math.min(maxCopies, parseInt(defCopiesEl.value || "1", 10) || 1));
      let skippedNonPdf = 0;
      let skippedBig = 0;
      let skippedDup = 0;
      let skippedLimit = 0;

      for (const f of arr) {
        if (!String(f.name || "").toLowerCase().endsWith(".pdf")) {
          skippedNonPdf += 1;
          continue;
        }
        if (f.size > maxMb * 1024 * 1024) {
          skippedBig += 1;
          continue;
        }
        if (pickedList.some((x) => x.file.name === f.name && x.file.size === f.size)) {
          skippedDup += 1;
          continue;
        }
        if (pickedList.length >= maxFiles) {
          skippedLimit += 1;
          continue;
        }
        pickedList.push({ file: f, copies: defCp });
      }
      if (skippedNonPdf) toast(`已忽略 ${skippedNonPdf} 个非 PDF 文件（仅支持 .pdf）`, "warn");
      if (skippedBig) toast(`有 ${skippedBig} 个文件超过 ${maxMb} MB 上限${isAdmin() ? "" : "，超大文件请联系管理员"}`, "error", 5000);
      if (skippedDup) toast(`已自动跳过 ${skippedDup} 个重复文件`, "info");
      if (skippedLimit) toast(`单次最多上传 ${maxFiles} 个 PDF，超出的 ${skippedLimit} 个文件未加入`, "warn");

      if (pickedList.length && !titleEl.value.trim()) {
        const base = pickedList[0].file.name.replace(/\.pdf$/i, "").slice(0, 60);
        titleEl.value = pickedList.length > 1 ? `${base} 等 ${pickedList.length} 个文件` : base;
      }
      renderFileList();
    };

    dz.onclick = (e) => {
      if (e.target !== fileInp) fileInp.click();
    };
    fileInp.onchange = () => {
      addFiles(fileInp.files);
      fileInp.value = "";
    };
    dz.ondragover = (e) => {
      e.preventDefault();
      dz.classList.add("drag");
    };
    dz.ondragleave = () => dz.classList.remove("drag");
    dz.ondrop = (e) => {
      e.preventDefault();
      dz.classList.remove("drag");
      addFiles(e.dataTransfer?.files);
    };

    $("#pr-apply-copies").onclick = () => {
      let v = parseInt(batchCopiesEl.value || "1", 10);
      if (Number.isNaN(v) || v < 1) v = 1;
      if (v > maxCopies) v = maxCopies;
      batchCopiesEl.value = String(v);
      defCopiesEl.value = String(v);
      pickedList.forEach((x) => { x.copies = v; });
      renderFileList();
      toast(`已将全部 ${pickedList.length} 个 PDF 份数设为 ${v} 份`, "ok");
    };
    $("#pr-clear-files").onclick = () => {
      pickedList = [];
      renderFileList();
    };

    $("#pr-cancel").onclick = closeModal;
    submitBtn.onclick = () =>
      withButtonLock(
        submitBtn,
        async () => {
          if (!pickedList.length) {
            toast("请至少添加一个需要打印的 PDF 文件", "error");
            return;
          }
          const title = titleEl.value.trim();
          if (!title) {
            toast("请填写申请标题", "error");
            return;
          }
          const fd = new FormData();
          pickedList.forEach((item) => fd.append("files", item.file));
          fd.append("copies_json", JSON.stringify(pickedList.map((x) => x.copies)));
          fd.append("copies", String(pickedList[0].copies || 1));
          fd.append("title", title);
          fd.append("project_code", $("#pr-proj").value);
          fd.append("purpose", $("#pr-purpose").value.trim());
          try {
            const res = await api("/api/print-requests", { method: "POST", body: fd });
            toast(res.message || "打印申请已提交", "ok", 4500);
            closeModal();
            if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
            if (typeof onDone === "function") await onDone();
          } catch (err) {
            toast(err.message || "提交失败", "error", 5500);
          }
        },
        "上传并提交中…"
      );
  }

  async function viewPrintCenter() {
    setCrumbs("文件打印申请", "日常业务");
    const main = $("#main");
    if (!main) return;

    const projects = getProjectChoices();
    let curStatus = "ALL";
    let curProj = "ALL";
    let dt = null;
    let curItems = [];
    let curLimits = null;
    let robotOnline = false;
    const activePollTimers = new Map();

    const clearAllPolls = () => {
      activePollTimers.forEach((t) => clearInterval(t));
      activePollTimers.clear();
    };

    main.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title"><span class="page-title-row">文件打印申请 ${HelpTip("设计师可一次上传多个 PDF 文件发起打印申请，管理员逐份预览并整单审核通过后按顺序自动出纸，全链路留痕可追溯")}</span></h1>
        </div>
        <div class="page-actions">
          <span id="pr-robot-badge"></span>
          <button type="button" class="btn btn-primary" id="pr-new">${ICONS.plus}<span>新建打印申请</span></button>
          <button type="button" class="btn" id="pr-ref">${ICONS.refresh}<span>刷新</span></button>
        </div>
      </div>

      <div class="toolbar">
        <select id="pr-status" style="min-width:140px;">
          <option value="ALL">全部审批状态</option>
          <option value="PENDING">待审批</option>
          <option value="APPROVED">已批准</option>
          <option value="REJECTED">已驳回</option>
          <option value="CANCELLED">已取消</option>
        </select>
        <select id="pr-proj" style="min-width:140px;">
          <option value="ALL">全部项目</option>
          ${projects.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("")}
        </select>
        <button type="button" class="btn btn-sm btn-tonal" id="pr-go">查询</button>
      </div>

      <div id="pr-dt"></div>`;

    const pollPrintJob = (requestNo) => {
      if (activePollTimers.has(requestNo)) return;
      let tries = 0;
      const timer = setInterval(async () => {
        tries += 1;
        if (!document.getElementById("pr-dt") || tries > 120) {
          clearInterval(timer);
          activePollTimers.delete(requestNo);
          return;
        }
        try {
          const st = await api(`/api/print-requests/${encodeURIComponent(requestNo)}/print-status`);
          const s = String(st.status || "").toUpperCase();
          if (s === "PRINTED") {
            clearInterval(timer);
            activePollTimers.delete(requestNo);
            const cntTxt = Number(st.total_files || 1) > 1 ? `全部 ${st.total_files} 个 PDF ` : "";
            toast(`文件 ${requestNo} ${cntTxt}已成功发送至实体打印机「${st.printer_name || "内网打印机"}」出纸`, "ok", 5000);
            await loadData();
          } else if (s === "FAILED") {
            clearInterval(timer);
            activePollTimers.delete(requestNo);
            toast(`文件 ${requestNo} 有附件出纸失败（已完成 ${st.printed_files || 0}/${st.total_files || 1}）：${st.error || "请点击详情重打失败文件"}`, "error", 6500);
            await loadData();
          }
        } catch (_) {}
      }, 1500);
      activePollTimers.set(requestNo, timer);
    };

    const triggerPrint = async (row, triggerBtn = null, singleFile = null) => {
      const totalF = Number(row.file_count || (row.files ? row.files.length : 1) || 1);
      const isSingleSub = !!singleFile;
      const isReprint = isSingleSub
        ? Number(singleFile.print_count || 0) >= 1
        : Number(row.print_count || 0) >= 1;
      const titleTxt = isSingleSub
        ? `${isReprint ? "补打" : "打印"}单份附件 · ${row.request_no} #${singleFile.file_seq}`
        : isReprint
        ? `整单补打纸质文件 · ${row.request_no}`
        : `打印纸质文件 · ${row.request_no}`;
      const msgTxt = isSingleSub
        ? `确定将附件 #${singleFile.file_seq}《${singleFile.file_name}》（${singleFile.page_count ? `${singleFile.page_count} 页 · ` : ""}${singleFile.copies} 份）发送至内网实体打印机出纸吗？`
        : totalF > 1
        ? `确定将已批准申请单《${row.title}》下的全部 ${totalF} 个 PDF（共 ${row.page_count || "?"} 页）按顺序发送至内网实体打印机出纸吗？`
        : `确定将已批准文件《${row.title}》（${row.page_count ? `${row.page_count} 页 · ` : ""}${row.copies} 份）发送至内网实体打印机出纸吗？`;
      const ok = await openConfirmModal({
        title: titleTxt,
        message: msgTxt,
        detail: isReprint
          ? "本次为管理员补打操作，系统将自动累计打印次数并写入完整审计日志。"
          : "出纸结果与打印人将自动留痕；多文件会按顺序依次出纸，请及时到打印机取件。",
        confirmText: isReprint ? "确认补打" : "确认立即打印",
      });
      if (!ok) return;
      await withButtonLock(
        triggerBtn,
        async () => {
          try {
            const url = isSingleSub
              ? `/api/print-requests/${encodeURIComponent(row.request_no)}/print?file_id=${encodeURIComponent(singleFile.id)}`
              : `/api/print-requests/${encodeURIComponent(row.request_no)}/print`;
            const res = await api(url, { method: "POST" });
            toast(res.message || "已下发至内网实体打印机", "ok", 4500);
            closeDrawer();
            await loadData();
            pollPrintJob(row.request_no);
          } catch (err) {
            toast(err.message || "下发打印失败", "error", 5500);
          }
        },
        "下发中…"
      );
    };

    const doCancel = async (row, triggerBtn = null) => {
      const ok = await openConfirmModal({
        title: "取消打印申请",
        message: `确定取消打印申请 ${row.request_no}（《${row.title}》）吗？`,
        confirmText: "确认取消",
        tone: "danger",
      });
      if (!ok) return;
      await withButtonLock(
        triggerBtn,
        async () => {
          try {
            const res = await api(`/api/print-requests/${encodeURIComponent(row.request_no)}/cancel`, { method: "POST" });
            toast(res.message || "已取消申请", "ok");
            closeDrawer();
            if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
            await loadData();
          } catch (err) {
            toast(err.message || "取消失败", "error");
          }
        },
        "处理中…"
      );
    };

    const calcTotalSheets = (flist, fallbackPages, fallbackCopies) => {
      if (Array.isArray(flist) && flist.length) {
        return flist.reduce((acc, f) => acc + Number(f.page_count || 0) * Number(f.copies || 1), 0);
      }
      return Number(fallbackPages || 0) * Number(fallbackCopies || 1);
    };

    const openReviewModal = (row) => {
      const flist = Array.isArray(row.files) && row.files.length
        ? row.files
        : [{ id: 0, file_seq: 1, file_name: row.file_name, page_count: row.page_count, copies: row.copies, file_size: row.file_size }];
      const totalSheets = calcTotalSheets(flist, row.page_count, row.copies);
      const m = openModal({
        title: `审核文件打印申请 · ${row.request_no}`,
        subtitle: `申请人：${row.applicant_name}${row.applicant_dept ? ` (${row.applicant_dept})` : ""} · 提交于 ${(row.created_at || "").slice(0, 16)}`,
        size: "lg",
        body: `
          <div class="dr-kv-grid" style="margin-bottom:12px;">
            <div class="dr-kv full"><small>申请标题</small><b>${esc(row.title)}</b></div>
            <div class="dr-kv"><small>附件数 / 总页数 / 预计出纸</small><b class="tabular-nums">${flist.length} 个 PDF · 共 ${row.page_count || "?"} 页${totalSheets > 0 ? ` · <span style="color:var(--color-accent-600);">预计出纸 ${totalSheets} 张</span>` : ""}</b><div class="muted" style="font-size:11.5px;">文件合计 ${_fmtFileSize(row.file_size)}</div></div>
            <div class="dr-kv"><small>关联项目</small><div>${row.project_code ? Chip(row.project_code, "blue", "caption") : "<span class='muted'>未指定</span>"}</div></div>
            <div class="dr-kv full"><small>打印用途 / 说明</small><span>${esc(row.purpose || "无")}</span></div>
          </div>

          <div style="margin-bottom:12px;">
            <div style="font-size:12.5px;font-weight:600;margin-bottom:6px;">待审核 PDF 附件清单（共 ${flist.length} 个，建议逐份点击「在线预览」核对内容）：</div>
            <div class="tbl-shell" style="max-height:210px;overflow:auto;">
              <table class="tbl bui-table" style="font-size:12px;">
                <thead>
                  <tr>
                    <th style="width:48px;">顺序</th>
                    <th>PDF 文件名</th>
                    <th style="width:92px;">页数 × 份数</th>
                    <th style="width:78px;">大小</th>
                    <th style="width:92px;">内容核对</th>
                  </tr>
                </thead>
                <tbody>
                  ${flist
                    .map(
                      (f) => `
                    <tr>
                      <td class="muted tabular-nums">#${f.file_seq || 1}</td>
                      <td style="font-weight:500;max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(f.file_name)}">${esc(f.file_name)}</td>
                      <td class="tabular-nums">${f.page_count ? `${f.page_count}页` : "?"} × <b>${f.copies || 1}份</b></td>
                      <td class="muted tabular-nums">${_fmtFileSize(f.file_size)}</td>
                      <td>
                        <button type="button" class="btn btn-xs btn-tonal" data-prv-pdf="${esc(f.id || 0)}" data-prv-fname="${esc(f.file_name || `${row.request_no}.pdf`)}">${ICONS.eye}<span>预览</span></button>
                      </td>
                    </tr>`
                    )
                    .join("")}
                </tbody>
              </table>
            </div>
          </div>

          <label class="field">
            <span>审批意见 / 驳回原因（驳回时必填）</span>
            <input type="text" id="prv-note" maxlength="300" placeholder="通过可留空，驳回请写明原因">
          </label>`,
        footer: `
          <button type="button" class="btn btn-danger" id="prv-reject" style="margin-right:auto;">驳回</button>
          <button type="button" class="btn" id="prv-cancel">取消</button>
          <button type="button" class="btn btn-tonal" id="prv-approve-only">仅批准</button>
          <button type="button" class="btn btn-primary" id="prv-approve-print">${ICONS.printer}<span>批准并立即打印${flist.length > 1 ? `（${flist.length}份）` : ""}</span></button>`,
      });
      if (!m) return;

      m.el.querySelectorAll("[data-prv-pdf]").forEach((btn) => {
        btn.onclick = () => {
          const fid = Number(btn.dataset.prvPdf || 0);
          const url = fid > 0
            ? `/api/print-requests/${encodeURIComponent(row.request_no)}/pdf?file_id=${fid}`
            : `/api/print-requests/${encodeURIComponent(row.request_no)}/pdf`;
          PMCS.openAuthedFile(url, btn.dataset.prvFname || `${row.request_no}.pdf`).catch((e) => toast(e.message, "error"));
        };
      });
      $("#prv-cancel").onclick = closeModal;

      const submitReview = (decision, printNow, btnEl) =>
        withButtonLock(
          btnEl,
          async () => {
            const note = $("#prv-note").value.trim();
            if (decision === "REJECT" && !note) {
              toast("驳回打印申请时请填写驳回原因", "error");
              $("#prv-note").focus();
              return;
            }
            try {
              const res = await api(`/api/print-requests/${encodeURIComponent(row.request_no)}/review`, {
                method: "POST",
                body: { decision, approve_note: note, print_now: printNow },
              });
              toast(res.message || "审批已处理", res.print_dispatched || decision === "APPROVE" ? "ok" : "warn", 5000);
              closeModal();
              closeDrawer();
              if (PMCS.refreshShellMeta) PMCS.refreshShellMeta();
              await loadData();
              if (res.print_dispatched) pollPrintJob(row.request_no);
            } catch (err) {
              toast(err.message || "审批提交失败", "error");
            }
          },
          "提交中…"
        );

      $("#prv-reject").onclick = () => submitReview("REJECT", false, $("#prv-reject"));
      $("#prv-approve-only").onclick = () => submitReview("APPROVE", false, $("#prv-approve-only"));
      $("#prv-approve-print").onclick = () => submitReview("APPROVE", true, $("#prv-approve-print"));
    };

    const openDetailDrawer = async (row) => {
      const dr = openDrawer({
        title: `打印申请详情 · ${row.request_no}`,
        subtitle: `${row.title} · ${row.applicant_name}`,
        size: "lg",
        body: `<div class="bui-skeleton" style="height:260px;"></div>`,
      });
      if (!dr) return;

      let detail = row;
      let files = [];
      let logs = [];
      try {
        const res = await api(`/api/print-requests/${encodeURIComponent(row.request_no)}`);
        detail = res.item || row;
        files = res.files || [];
        logs = res.logs || [];
      } catch (err) {
        if (dr.bodyEl) dr.bodyEl.innerHTML = `<div class="alert-banner"><h4>加载失败</h4><p>${esc(err.message)}</p></div>`;
        return;
      }

      const isMine = Number(detail.applicant_id) === Number(state.user?.id);
      const hasUnprintedFile = files.some((f) => Number(f.print_count || 0) === 0);
      const anyPrintedFile = Number(detail.print_count || 0) > 0 || files.some((f) => Number(f.print_count || 0) > 0);
      const canPrintAll = detail.status === "APPROVED" && (isAdmin() || (isMine && hasUnprintedFile));
      const canCancel = (detail.status === "PENDING" && (isMine || isAdmin())) || (isAdmin() && detail.status === "APPROVED" && !anyPrintedFile);

      const logTone = (a) => {
        const s = String(a || "");
        if (s.includes("通过") || s.includes("成功")) return "lime";
        if (s.includes("驳回") || s.includes("失败")) return "rose";
        if (s.includes("打印") || s.includes("补打")) return "blue";
        if (s.includes("撤回") || s.includes("取消")) return "neutral";
        return "amber";
      };

      if (dr.bodyEl) {
        dr.bodyEl.innerHTML = `
          <div class="dr-kv-grid" style="margin-bottom:14px;">
            <div class="dr-kv"><small>打印单号</small><b class="mono">${esc(detail.request_no)}</b></div>
            <div class="dr-kv"><small>审批状态</small><div>${_printApprovalChip(detail.status)}</div></div>
            <div class="dr-kv full"><small>申请标题</small><b>${esc(detail.title)}</b></div>
            <div class="dr-kv"><small>申请人 / 部门</small><span>${esc(detail.applicant_name)}${detail.applicant_dept ? ` · ${esc(detail.applicant_dept)}` : ""}</span></div>
            <div class="dr-kv"><small>关联项目</small><div>${detail.project_code ? Chip(detail.project_code, "blue", "caption") : "<span class='muted'>未指定</span>"}</div></div>
            <div class="dr-kv"><small>附件数 / 页数 / 预计出纸</small><b class="tabular-nums">${files.length || 1} 个 PDF · 共 ${detail.page_count || "?"} 页${calcTotalSheets(files, detail.page_count, detail.copies) > 0 ? ` · 预计 ${calcTotalSheets(files, detail.page_count, detail.copies)} 张` : ""}</b><div class="muted" style="font-size:11.5px;">${_fmtFileSize(detail.file_size)}</div></div>
            <div class="dr-kv"><small>整单出纸状态</small><div>${_printJobChip(Object.assign({}, detail, { files, printed_files: files.filter((f) => Number(f.print_count || 0) > 0 || f.print_status === "PRINTED").length, failed_files: files.filter((f) => f.print_status === "FAILED").length }))}</div></div>
            <div class="dr-kv full"><small>打印用途 / 备注</small><span>${esc(detail.purpose || "无")}</span></div>
            <div class="dr-kv"><small>审批人 / 审批时间</small><span>${esc(detail.approver_name || "-")}${detail.approved_at ? ` · ${esc(detail.approved_at.slice(0, 16))}` : ""}</span></div>
            <div class="dr-kv"><small>审批意见</small><span>${esc(detail.approve_note || "-")}</span></div>
            <div class="dr-kv"><small>最近打印人 / 时间</small><span>${esc(detail.last_printed_by || "-")}${detail.last_printed_at ? ` · ${esc(detail.last_printed_at.slice(0, 16))}` : ""}</span></div>
            <div class="dr-kv"><small>使用实体打印机</small><span>${esc(detail.last_printer || "-")}</span></div>
            ${detail.last_print_error ? `<div class="dr-kv full"><small style="color:var(--color-text-error-primary);">最近打印异常</small><span style="color:var(--color-text-error-primary);">${esc(detail.last_print_error)}</span></div>` : ""}
          </div>

          <h4 style="margin:0 0 8px;font-size:13.5px;">PDF 附件明细（共 ${files.length} 个，按顺序出纸）</h4>
          <div class="tbl-shell" style="margin-bottom:16px;"><div class="tbl-in"><table class="tbl bui-table" style="font-size:12px;">
            <thead><tr><th style="width:46px;">顺序</th><th>PDF 文件名</th><th style="width:88px;">页数×份数</th><th style="width:94px;">出纸状态</th><th style="width:142px;">操作</th></tr></thead>
            <tbody>
              ${files
                .map((f) => {
                  const fBusy = ["QUEUED", "RUNNING"].includes(String(f.print_status || "").toUpperCase());
                  const canPrintOne = detail.status === "APPROVED" && !fBusy && (isAdmin() || (isMine && Number(f.print_count || 0) === 0));
                  const pdfBase = f.id
                    ? `/api/print-requests/${encodeURIComponent(detail.request_no)}/pdf?file_id=${f.id}`
                    : `/api/print-requests/${encodeURIComponent(detail.request_no)}/pdf`;
                  return `<tr>
                    <td class="muted tabular-nums">#${f.file_seq || 1}</td>
                    <td>
                      <div style="font-weight:500;max-width:210px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(f.file_name)}">${esc(f.file_name)}</div>
                      <div class="muted" style="font-size:11px;">${_fmtFileSize(f.file_size)}</div>
                    </td>
                    <td class="tabular-nums">${f.page_count ? `${f.page_count}页` : "?"} × <b>${f.copies || 1}份</b></td>
                    <td>${_printFileChip(f)}</td>
                    <td>
                      <div class="row-ops">
                        <a class="btn-icon-sm" href="javascript:void(0)" data-auth-href="${pdfBase}" data-auth-mode="open" data-auth-name="${esc(f.file_name)}" data-tip="在线预览">${ICONS.eye}</a>
                        <a class="btn-icon-sm" href="javascript:void(0)" data-auth-href="${pdfBase}${pdfBase.includes("?") ? "&" : "?"}download=true" data-auth-mode="download" data-auth-name="${esc(f.file_name)}" data-tip="下载原件">${ICONS.download}</a>
                        ${canPrintOne && f.id ? `<button type="button" class="btn btn-xs btn-tonal" data-dr-pr-one="${f.id}">${Number(f.print_count || 0) > 0 ? "补打" : "单打"}</button>` : ""}
                      </div>
                    </td>
                  </tr>`;
                })
                .join("")}
            </tbody>
          </table></div></div>

          <h4 style="margin:0 0 8px;font-size:13.5px;">全链路留痕与追溯日志（${logs.length} 条）</h4>
          ${
            logs.length
              ? `<div class="tbl-shell"><div class="tbl-in"><table class="tbl bui-table" style="font-size:12px;">
                  <thead><tr><th style="width:128px;">时间</th><th style="width:92px;">动作</th><th style="width:92px;">操作人</th><th>详情</th></tr></thead>
                  <tbody>
                    ${logs
                      .map(
                        (l) => `<tr>
                          <td class="muted tabular-nums">${esc((l.created_at || "").slice(0, 16))}</td>
                          <td>${Chip(l.action_type || "-", logTone(l.action_type), "caption")}</td>
                          <td>${esc(l.operator_name || "-")}</td>
                          <td class="col-wrap">${esc(l.detail || "-")}</td>
                        </tr>`
                      )
                      .join("")}
                  </tbody>
                </table></div></div>`
              : `<div class="muted" style="padding:18px;text-align:center;">暂无日志记录</div>`
          }`;

        dr.bodyEl.querySelectorAll("[data-dr-pr-one]").forEach((btn) => {
          btn.onclick = () => {
            const fObj = files.find((x) => String(x.id) === String(btn.dataset.drPrOne));
            if (fObj) triggerPrint(detail, btn, fObj);
          };
        });
      }

      const foot = document.createElement("div");
      foot.className = "bui-drawer-foot";
      foot.innerHTML = `
        ${canCancel ? `<button type="button" class="btn btn-sm btn-danger-outline" id="dr-pr-cancel" style="margin-right:auto;">取消申请</button>` : ""}
        ${isAdmin() && detail.status === "PENDING" ? `<button type="button" class="btn btn-sm btn-primary" id="dr-pr-review">立即审核</button>` : ""}
        ${canPrintAll ? `<button type="button" class="btn btn-sm btn-primary" id="dr-pr-print">${ICONS.printer}<span>${Number(detail.print_count || 0) > 0 ? "管理员整单补打" : files.length > 1 ? `按顺序打印全部 (${files.length}个)` : "打印纸质单"}</span></button>` : ""}`;
      if (dr.el) {
        const oldFoot = dr.el.querySelector(".bui-drawer-foot");
        if (oldFoot) oldFoot.remove();
        dr.el.appendChild(foot);
      }
      const cBtn = foot.querySelector("#dr-pr-cancel");
      const rBtn = foot.querySelector("#dr-pr-review");
      const pBtn = foot.querySelector("#dr-pr-print");
      if (cBtn) cBtn.onclick = () => doCancel(detail, cBtn);
      if (rBtn) rBtn.onclick = () => openReviewModal(Object.assign({}, detail, { files }));
      if (pBtn) pBtn.onclick = () => triggerPrint(Object.assign({}, detail, { files }), pBtn);
    };

    async function loadData() {
      curStatus = $("#pr-status").value;
      curProj = $("#pr-proj").value;
      const qs = new URLSearchParams({ status: curStatus, project_code: curProj });
      let res;
      try {
        res = await api(`/api/print-requests?${qs.toString()}`);
      } catch (err) {
        toast(err.message || "加载文件打印申请失败", "error");
        return;
      }
      curItems = res.items || [];
      curLimits = res.limits || null;
      robotOnline = !!res.robot_online;

      const rb = $("#pr-robot-badge");
      if (rb) {
        rb.innerHTML = robotOnline
          ? Chip("内网打印机在线 · 3秒出纸", "lime", "subtle", "skzb39 打印助手已连接")
          : Chip("打印助手离线", "amber", "subtle", "请先启动连接实体打印机的 SAP 自动领料助手");
      }

      curItems.forEach((it) => {
        if (["QUEUED", "RUNNING"].includes(String(it.print_status || "").toUpperCase())) {
          pollPrintJob(it.request_no);
        }
      });

      if (!dt) {
        dt = mountDataTable($("#pr-dt"), {
          stateKey: "print_center",
          pageSize: 30,
          totalLabel: "文件打印申请",
          searchPlaceholder: "搜索单号 / 标题 / 文件名 / 申请人 / 用途…",
          searchKeys: ["request_no", "title", "file_name", "applicant_name", "project_code", "purpose"],
          rowKey: (r) => r.request_no,
          columns: [
            {
              key: "request_no",
              label: "申请单号",
              render: (r) =>
                CellStack(
                  `<button type="button" class="cell-link" data-pr-view="${esc(r.request_no)}">${esc(r.request_no)}</button>`,
                  esc((r.created_at || "").slice(5, 16)),
                  { maxWidth: "148px", mono: true, title: `${r.request_no} · ${r.created_at || ""}` }
                ),
            },
            {
              key: "title",
              label: "打印文件",
              render: (r) => {
                const fc = Number(r.file_count || (r.files ? r.files.length : 1) || 1);
                const badge = fc > 1 ? `<span class="cell-badge-cnt">${fc}个PDF</span>` : "";
                const flTip = (r.files || []).map((f) => `#${f.file_seq} ${f.file_name}(${f.page_count || "?"}页×${f.copies}份)`).join(" | ");
                return CellStack(`${esc(r.title || "-")}${badge}`, esc(r.file_name || "-"), {
                  maxWidth: "240px",
                  title: [r.title, flTip || r.file_name, r.purpose ? `用途：${r.purpose}` : ""].filter(Boolean).join(" | "),
                });
              },
            },
            {
              key: "project_code",
              label: "项目",
              render: (r) => (r.project_code ? Chip(r.project_code, "neutral", "caption") : `<span class="muted">-</span>`),
            },
            {
              key: "copies",
              label: "页数 / 耗纸",
              sortVal: (r) => calcTotalSheets(r.files, r.page_count, r.copies),
              render: (r) => {
                const flist = r.files || [];
                const sheets = calcTotalSheets(flist, r.page_count, r.copies);
                const uniqCp = new Set(flist.map((x) => Number(x.copies || 1)));
                const cpTxt = flist.length > 1 && uniqCp.size > 1 ? "逐份设定" : `${r.copies || 1}份`;
                return `<span class="tabular-nums">${r.page_count ? `共${r.page_count}页` : "未知"} · <b>${cpTxt}</b></span><div class="muted" style="font-size:11px;">${sheets > 0 ? `预计 ${sheets} 张 · ` : ""}${_fmtFileSize(r.file_size)}</div>`;
              },
            },
            {
              key: "applicant_name",
              label: "申请人",
              render: (r) => CellStack(esc(r.applicant_name || "-"), esc(r.applicant_dept || "-"), { maxWidth: "110px" }),
            },
            {
              key: "status",
              label: "审批状态",
              filterVal: (r) =>
                r.status === "PENDING" ? "待审批" : r.status === "APPROVED" ? "已批准" : r.status === "REJECTED" ? "已驳回" : "已取消",
              render: (r) => _printApprovalChip(r.status),
            },
            {
              key: "print_status",
              label: "出纸状态",
              filterVal: (r) =>
                Number(r.print_count || 0) > 0 || r.print_status === "PRINTED"
                  ? "已出纸"
                  : r.print_status === "FAILED"
                  ? "出纸失败"
                  : ["QUEUED", "RUNNING"].includes(r.print_status)
                  ? "打印中"
                  : "未出纸",
              render: (r) => _printJobChip(r),
            },
            {
              key: "_ops",
              label: "操作",
              thClass: "ops",
              tdClass: "ops",
              filterable: false,
              render: (r) => {
                const isMine = Number(r.applicant_id) === Number(state.user?.id);
                const flist = r.files || [];
                const hasUnprinted = flist.length ? flist.some((f) => Number(f.print_count || 0) === 0) : Number(r.print_count || 0) === 0;
                const canPrint = r.status === "APPROVED" && (isAdmin() || (isMine && hasUnprinted));
                const isBusy = ["QUEUED", "RUNNING"].includes(String(r.print_status || "").toUpperCase());
                const fc = Number(r.file_count || flist.length || 1);
                let primaryBtn = "";
                if (isAdmin() && r.status === "PENDING") {
                  primaryBtn = `<button type="button" class="btn btn-xs btn-primary" data-pr-review="${esc(r.request_no)}">审核</button>`;
                } else if (canPrint && !isBusy) {
                  const lbl = Number(r.print_count || 0) > 0 ? "补打" : Number(r.failed_files || 0) > 0 ? "重试" : "打印";
                  primaryBtn = `<button type="button" class="btn btn-xs btn-tonal" data-pr-print="${esc(r.request_no)}" data-tip="按顺序发送至内网实体打印机出纸">${ICONS.printer}<span>${lbl}</span></button>`;
                } else if (r.status === "PENDING" && isMine) {
                  primaryBtn = `<button type="button" class="btn btn-xs" data-pr-cancel="${esc(r.request_no)}">撤回</button>`;
                }
                const pdfBtn = fc > 1
                  ? `<button type="button" class="btn-icon-sm" data-pr-view="${esc(r.request_no)}" data-tip="查看并预览全部 ${fc} 个 PDF 附件">${ICONS.fileText}</button>`
                  : `<a class="btn-icon-sm" href="javascript:void(0)" data-auth-href="/api/print-requests/${encodeURIComponent(r.request_no)}/pdf" data-auth-mode="open" data-auth-name="${esc(r.file_name || `${r.request_no}.pdf`)}" data-tip="在线预览 PDF 原件">${ICONS.fileText}</a>`;
                return `
                  <div class="row-ops">
                    ${primaryBtn}
                    ${pdfBtn}
                    <button type="button" class="btn-icon-sm" data-pr-view="${esc(r.request_no)}" data-tip="查看附件明细与全链路追溯日志">${ICONS.eye}</button>
                  </div>`;
              },
            },
          ],
          rows: curItems,
          onAfterRender: (bodyEl) => {
            bodyEl.querySelectorAll("[data-pr-view]").forEach((el) => {
              el.onclick = () => {
                const row = curItems.find((x) => x.request_no === el.dataset.prView);
                if (row) openDetailDrawer(row);
              };
            });
            bodyEl.querySelectorAll("[data-pr-review]").forEach((btn) => {
              btn.onclick = () => {
                const row = curItems.find((x) => x.request_no === btn.dataset.prReview);
                if (row) openReviewModal(row);
              };
            });
            bodyEl.querySelectorAll("[data-pr-print]").forEach((btn) => {
              btn.onclick = () => {
                const row = curItems.find((x) => x.request_no === btn.dataset.prPrint);
                if (row) triggerPrint(row, btn);
              };
            });
            bodyEl.querySelectorAll("[data-pr-cancel]").forEach((btn) => {
              btn.onclick = () => {
                const row = curItems.find((x) => x.request_no === btn.dataset.prCancel);
                if (row) doCancel(row, btn);
              };
            });
          },
        });
      } else {
        dt.setRows(curItems, { clearFilters: true });
      }
    }

    $("#pr-go").onclick = loadData;
    $("#pr-status").onchange = loadData;
    $("#pr-proj").onchange = loadData;
    $("#pr-ref").onclick = loadData;
    $("#pr-new").onclick = () => openNewPrintReqModal(curLimits, loadData);

    await loadData();
    return clearAllPolls;
  }

  PMCS.views = Object.assign(PMCS.views || {}, {
    inventory: viewInventory,
    picking: viewPicking,
    printCenter: viewPrintCenter,
    reservations: viewReservations,
    sapPicking: () => viewSapAndUnposted("sap-picking"),
    unposted: () => viewSapAndUnposted("unposted"),
    borrows: viewBorrows,
    audit: viewAudit,
  });

  PMCS.ops = Object.assign(PMCS.ops || {}, {
    openPickingFlowModal,
    openMaterialDetailDrawer,
    openBorrowModal,
  });
})();

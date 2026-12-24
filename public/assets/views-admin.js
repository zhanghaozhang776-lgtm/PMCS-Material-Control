(() => {
  const PMCS = (window.PMCS = window.PMCS || {});
  const {
    $,
    $$,
    esc,
    fmt,
    api,
    toast,
    isAdmin,
    setCrumbs,
    state,
    ICONS,
    ROLE_LABEL,
    ALL_MODULES,
    withButtonLock,
  } = PMCS;
  const {
    Chip,
    HelpTip,
    CellStack,
    CellTrunc,
    openRowActionMenu,
    mountDataTable,
    openModal,
    closeModal,
    openDrawer,
    openConfirmModal,
    openPromptModal,
    bindFileDropzone,
  } = PMCS.ui;

  const MODULE_META = {
    dashboard: { label: "概览看板", group: "日常" },
    inventory: { label: "物料库存", group: "日常" },
    picking: { label: "领料提单", group: "日常" },
    "print-center": { label: "文件打印", group: "日常" },
    reservations: { label: "项目预留", group: "日常" },
    "sap-picking": { label: "SAP 领料", group: "协同" },
    unposted: { label: "未过账卡单", group: "协同" },
    borrows: { label: "特批借调", group: "协同" },
    audit: { label: "留痕预警", group: "协同" },
    "rpa-monitor": { label: "SAP 自动监控", group: "协同" },
    sync: { label: "数据同步", group: "治理" },
    users: { label: "账号权限", group: "治理" },
    backup: { label: "字典热备份", group: "治理" },
  };

  // ==================== 1. Data Sync View ====================
  async function sync() {
    setCrumbs("数据导入与同步", "系统治理");
    const admin = isAdmin();
    const mn = $("#main");

    let cfg = {};
    let logs = [];
    let dataHealth = null;
    try {
      const [cfgRes, logRes] = await Promise.all([api("/api/config"), api("/api/data/logs")]);
      cfg = cfgRes.config || {};
      logs = logRes.items || [];
      dataHealth = logRes.data_health || null;
    } catch (e) {
      toast(e.message || "加载同步信息失败", "error");
    }

    const staleSources = (dataHealth?.sources || []).filter((s) => s.is_stale);
    const missingMdm = dataHealth?.missing_mdm || { rows: 0, distinct_codes: 0 };
    const stockMissingMdm = dataHealth?.stock_missing_mdm || { rows: 0, distinct_codes: 0 };
    const hasAnyMissingMdm = missingMdm.distinct_codes > 0 || stockMissingMdm.distinct_codes > 0;
    const fmtStaleAge = (s) => {
      if (s.hours_ago === null || s.hours_ago === undefined) return "从未同步";
      const h = Number(s.hours_ago);
      if (h >= 48) return `已 ${(h / 24).toFixed(1)} 天未刷新`;
      return `已 ${Math.round(h)} 小时未刷新`;
    };
    const syncHealthBanner = [
      staleSources.length
        ? `<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:10px 14px;border-radius:var(--radius-xl);background:var(--color-status-yellow-bg);border:1px solid rgba(217,119,6,0.32);color:var(--color-status-yellow-fg);font-size:12.5px;">
            <div><b>数据源过期预警：</b>${staleSources.map((s) => `《${esc(s.label)}》${esc(fmtStaleAge(s))}${s.ingested_at ? `（最近：${esc(s.ingested_at.slice(0, 16))}）` : ""}`).join("；")}</div>
          </div>`
        : "",
      hasAnyMissingMdm
        ? `<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:10px 14px;border-radius:var(--radius-xl);background:var(--color-background-secondary-default);border:1px solid var(--color-separator-border);font-size:12.5px;">
            <div><b>主数据映射核查：</b>${[
              stockMissingMdm.distinct_codes > 0 ? `库存快照有 <b>${fmt(stockMissingMdm.distinct_codes)}</b> 个 SAP 编码缺 MDM 映射` : "",
              missingMdm.distinct_codes > 0 ? `领料记录有 <b>${fmt(missingMdm.distinct_codes)}</b> 个 SAP 编码（${fmt(missingMdm.rows)} 行）缺映射` : "",
            ].filter(Boolean).join("；")}。</div>
            <button type="button" class="btn btn-xs btn-tonal" id="sync-export-missing-mdm">${ICONS.download}<span>导出缺映射清单 (.xlsx)</span></button>
          </div>`
        : "",
    ]
      .filter(Boolean)
      .join("");

    const findLastLog = (keywords) =>
      logs.find((l) => {
        const hay = `${l.file_type || ""} ${l.file_name || ""}`.toLowerCase();
        return keywords.some((k) => hay.includes(k));
      });

    const lastMat = findLastLog(["material", "物料", "主数据", "stock", "picking", "ai-material"]);
    const lastPo = findLastLog(["purchase", "采购", "po", "在途"]);

    const renderLastSummary = (logItem) => {
      if (!logItem) {
        return `<div class="muted" style="font-size:12.5px;padding:8px 10px;background:var(--color-background-primary-default);border:1px solid var(--color-separator-border);border-radius:var(--radius-lg);">尚无该数据源同步记录</div>`;
      }
      const okCnt = Number(logItem.rows_ok) || 0;
      const warnCnt = Number(logItem.rows_warn) || 0;
      const totalCnt = okCnt + warnCnt;
      const pct = totalCnt > 0 ? Math.round((okCnt / totalCnt) * 100) : 100;
      const tone = warnCnt > 0 ? (pct >= 80 ? "warning" : "error") : "success";
      return `
        <div style="display:flex;flex-direction:column;gap:8px;padding:9px 12px;background:var(--color-background-primary-default);border:1px solid var(--color-separator-border);border-radius:var(--radius-lg);font-size:12.5px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="min-width:0;">
              <div style="font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(logItem.file_name)}">${esc(logItem.file_name || "-")}</div>
              <div class="muted" style="font-size:11.5px;margin-top:2px;">最近同步：${esc(logItem.ingested_at || "-")}</div>
            </div>
            <div style="display:flex;align-items:center;gap:6px;flex:none;">
              ${Chip(`成功 ${okCnt}`, "lime", "caption")}
              ${warnCnt > 0 ? Chip(`警告 ${warnCnt}`, "amber", "caption") : ""}
            </div>
          </div>
          <div class="bui-meter">
            <div class="bui-meter-label"><span>解析成功占比</span><span class="num">${pct}%</span></div>
            <div class="bui-meter-rail">
              <div class="bui-meter-fill tone-${tone}" data-sync-meter="${pct}" style="width:0%;"></div>
            </div>
          </div>
        </div>`;
    };

    mn.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title"><span class="page-title-row">数据导入与同步 ${HelpTip("导入前自动热备份数据库，支持手动上传或扫描本地收件箱目录")}</span></h1>
        </div>
        <div class="page-actions">
          <button type="button" class="btn btn-sm" id="sync-refresh">${ICONS.refresh}<span>刷新</span></button>
          ${admin ? `<button type="button" class="btn btn-sm btn-primary" id="sync-scan-all">${ICONS.sync}<span>扫描全部目录</span></button>` : ""}
        </div>
      </div>
      ${syncHealthBanner ? `<div style="display:flex;flex-direction:column;gap:8px;margin-bottom:14px;">${syncHealthBanner}</div>` : ""}

      <div class="grid-2" style="margin-bottom:16px;">
        <div class="sync-src-card">
          <div class="sync-src-head">
            <div>
              <h3>① 物料库存与领料汇总</h3>
              <p>主数据与 SAP 领料同步</p>
            </div>
            ${admin ? `<button type="button" class="btn btn-sm" id="sync-scan-mat">${ICONS.refresh}<span>扫描目录</span></button>` : ""}
          </div>
          <div class="sync-path-row">
            <input type="text" id="sync-dir-mat" value="${esc(cfg.material_summary_dir || "data/inbox/material_summary")}" ${admin ? "" : "readonly"} placeholder="输入内网机绝对路径，如 D:\\SAP数据\\物料汇总 或 \\\\IP\\共享目录" title="监控目录">
            ${admin ? `<button type="button" class="btn btn-sm" id="sync-browse-mat" data-tip="浏览内网机文件夹">选择</button><button type="button" class="btn btn-sm btn-tonal" id="sync-save-mat" data-tip="保存监控目录">保存</button>` : ""}
          </div>
          ${renderLastSummary(lastMat)}
          ${admin ? `
            <div class="bui-dropzone" id="dz-mat">
              <input type="file" accept=".xlsx,.xls" class="hidden">
              <div class="ic-slot" style="color:var(--color-accent-600);">${ICONS.upload}</div>
              <h4>上传《物料汇总表》(.xlsx)</h4>
            </div>` : `<div class="muted" style="font-size:12px;">仅管理员可上传</div>`}
        </div>

        <div class="sync-src-card">
          <div class="sync-src-head">
            <div>
              <h3>② 采购在途与到货清单</h3>
              <p>采购订单同步</p>
            </div>
            ${admin ? `<button type="button" class="btn btn-sm" id="sync-scan-po">${ICONS.refresh}<span>扫描目录</span></button>` : ""}
          </div>
          <div class="sync-path-row">
            <input type="text" id="sync-dir-po" value="${esc(cfg.purchase_list_dir || "data/inbox/purchase_list")}" ${admin ? "" : "readonly"} placeholder="输入内网机绝对路径，如 D:\\SAP数据\\采购清单 或 \\\\IP\\共享目录" title="监控目录">
            ${admin ? `<button type="button" class="btn btn-sm" id="sync-browse-po" data-tip="浏览内网机文件夹">选择</button><button type="button" class="btn btn-sm btn-tonal" id="sync-save-po" data-tip="保存监控目录">保存</button>` : ""}
          </div>
          ${renderLastSummary(lastPo)}
          ${admin ? `
            <div class="bui-dropzone" id="dz-po">
              <input type="file" accept=".xlsx,.xls" class="hidden">
              <div class="ic-slot" style="color:var(--color-accent-600);">${ICONS.upload}</div>
              <h4>上传《采购清单》(.xlsx)</h4>
            </div>` : `<div class="muted" style="font-size:12px;">仅管理员可上传</div>`}
        </div>
      </div>

      <div class="pn" id="sync-sched-card" style="margin-bottom:16px;padding:14px 18px;">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:12px;">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <span style="font-weight:600;font-size:14px;">定时自动刷新设置</span>
            <span id="sync-sched-badge"></span>
            <span class="muted" id="sync-next-run" style="font-size:12px;"></span>
          </div>
          ${admin ? `
            <div style="display:flex;align-items:center;gap:10px;">
              <label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer;user-select:none;">
                <input type="checkbox" id="sync-cfg-enabled" ${cfg.sync_enabled !== false ? "checked" : ""}>
                <span>启用自动刷新</span>
              </label>
              <button type="button" class="btn btn-sm btn-tonal" id="sync-cfg-save">保存定时配置</button>
            </div>` : `<span class="muted" style="font-size:12px;">仅管理员可调整定时配置</span>`}
        </div>

        <div style="display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:10px;font-size:12.5px;">
          <span class="muted">刷新方式：</span>
          <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
            <input type="radio" name="sync-mode" value="daily_times" ${(cfg.sync_schedule_mode || "daily_window") === "daily_times" ? "checked" : ""} ${admin ? "" : "disabled"}>
            <span>每日指定时间点刷新（推荐）</span>
          </label>
          <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
            <input type="radio" name="sync-mode" value="daily_window" ${(cfg.sync_schedule_mode || "daily_window") !== "daily_times" ? "checked" : ""} ${admin ? "" : "disabled"}>
            <span>工作时段固定间隔轮询</span>
          </label>
        </div>

        <div id="sync-mode-times-box" style="display:${(cfg.sync_schedule_mode || "daily_window") === "daily_times" ? "flex" : "none"};align-items:center;gap:10px;flex-wrap:wrap;padding:10px 12px;background:var(--color-background-primary-default);border:1px solid var(--color-separator-border);border-radius:var(--radius-lg);">
          <span class="muted" style="font-size:12.5px;">每日刷新时间点：</span>
          <div id="sync-time-tags" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;"></div>
          ${admin ? `
            <div style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <input type="time" id="sync-time-picker" value="09:00" style="width:auto;min-width:104px;flex:none;height:28px;padding:0 8px;border:1px solid var(--color-separator-border);border-radius:6px;font-size:12.5px;background:var(--color-background-primary-default);">
              <button type="button" class="btn btn-sm" id="sync-time-add" style="white-space:nowrap;flex:none;">+ 添加时间点</button>
            </div>` : ""}
        </div>

        <div id="sync-mode-window-box" style="display:${(cfg.sync_schedule_mode || "daily_window") !== "daily_times" ? "flex" : "none"};align-items:center;gap:12px;flex-wrap:wrap;padding:10px 12px;background:var(--color-background-primary-default);border:1px solid var(--color-separator-border);border-radius:var(--radius-lg);font-size:12.5px;">
          <label style="display:inline-flex;align-items:center;gap:6px;white-space:nowrap;">
            <span class="muted" style="white-space:nowrap;flex:none;">开始时间</span>
            <input type="time" id="sync-win-start" value="${esc(cfg.sync_window_start || "08:30")}" ${admin ? "" : "disabled"} style="width:auto;height:28px;padding:0 8px;border:1px solid var(--color-separator-border);border-radius:6px;background:var(--color-background-primary-default);">
          </label>
          <label style="display:inline-flex;align-items:center;gap:6px;white-space:nowrap;">
            <span class="muted" style="white-space:nowrap;flex:none;">结束时间</span>
            <input type="time" id="sync-win-end" value="${esc(cfg.sync_window_end || "18:30")}" ${admin ? "" : "disabled"} style="width:auto;height:28px;padding:0 8px;border:1px solid var(--color-separator-border);border-radius:6px;background:var(--color-background-primary-default);">
          </label>
          <label style="display:inline-flex;align-items:center;gap:6px;white-space:nowrap;">
            <span class="muted" style="white-space:nowrap;flex:none;">轮询间隔(分钟)</span>
            <input type="number" id="sync-win-interval" min="1" max="1440" value="${Number(cfg.sync_interval_minutes || 30)}" ${admin ? "" : "disabled"} style="width:76px;height:28px;padding:0 8px;border:1px solid var(--color-separator-border);border-radius:6px;background:var(--color-background-primary-default);">
          </label>
        </div>
      </div>

      <div id="sync-op-meter" class="pn hidden" style="margin-bottom:14px;padding:12px 16px;">
        <div class="bui-meter">
          <div class="bui-meter-label"><span id="sync-op-lbl">正在处理同步任务…</span><span class="num" id="sync-op-pct">0%</span></div>
          <div class="bui-meter-rail"><div class="bui-meter-fill tone-accent" id="sync-op-fill" style="width:0%;"></div></div>
        </div>
      </div>

      <div id="sync-logs-dt"></div>
    `;

    const animateMeters = () => {
      const fills = $$("[data-sync-meter]", mn);
      if (!fills.length) return;
      const reduced = PMCS.motion?.prefersReducedMotion?.();
      if (reduced) {
        fills.forEach((f) => { f.style.width = `${f.dataset.syncMeter}%`; });
      } else {
        requestAnimationFrame(() => {
          fills.forEach((f) => {
            if (f.isConnected) f.style.width = `${f.dataset.syncMeter}%`;
          });
        });
      }
    };
    animateMeters();

    const setOpProgress = (show, label = "", pct = 0, tone = "accent") => {
      const box = $("#sync-op-meter");
      const fill = $("#sync-op-fill");
      const lblEl = $("#sync-op-lbl");
      const pctEl = $("#sync-op-pct");
      if (!box || !fill) return;
      if (!show) {
        box.classList.add("hidden");
        fill.style.width = "0%";
        return;
      }
      box.classList.remove("hidden");
      fill.className = `bui-meter-fill tone-${tone}`;
      if (lblEl && label) lblEl.textContent = label;
      if (pctEl) pctEl.textContent = `${Math.round(pct)}%`;
      if (PMCS.motion?.prefersReducedMotion?.()) {
        fill.style.width = `${pct}%`;
      } else {
        requestAnimationFrame(() => {
          if (fill.isConnected) fill.style.width = `${pct}%`;
        });
      }
    };

    const doUpload = async (file, sourceType) => {
      if (!file) return;
      const fd = new FormData();
      fd.append("file", file);
      toast(`正在上传并解析 ${file.name}…`);
      setOpProgress(true, `正在上传并解析 ${file.name}…`, 35, "accent");
      try {
        const r = await api(`/api/data/upload?source_type=${encodeURIComponent(sourceType)}`, {
          method: "POST",
          body: fd,
        });
        setOpProgress(true, `${file.name} 导入完成`, 100, "success");
        toast(`${file.name} 导入完成`, "ok");
        if (r.result && r.result.detail) toast(r.result.detail, "ok");
        if (PMCS.refreshShellMeta) await PMCS.refreshShellMeta();
        sync();
      } catch (e) {
        setOpProgress(true, `${file.name} 导入失败`, 100, "error");
        toast(e.message || "上传导入失败", "error");
      }
    };

    const expMissingBtn = $("#sync-export-missing-mdm");
    if (expMissingBtn) {
      expMissingBtn.onclick = () =>
        withButtonLock(
          expMissingBtn,
          async () => {
            try {
              if (PMCS.downloadAuthedFile) {
                await PMCS.downloadAuthedFile("/api/data/missing-mdm/export", "缺失MDM主数据映射清单.xlsx");
              } else {
                const resp = await fetch("/api/data/missing-mdm/export", {
                  headers: { Authorization: `Bearer ${state.token}` },
                });
                if (!resp.ok) throw new Error("导出失败");
                const blob = await resp.blob();
                const u = URL.createObjectURL(blob);
                const a = document.createElement("a");
                a.href = u;
                a.download = "缺失MDM主数据映射清单.xlsx";
                a.click();
                setTimeout(() => URL.revokeObjectURL(u), 30000);
              }
              toast("缺映射清单已导出", "ok");
            } catch (e) {
              toast(e.message || "导出失败", "error");
            }
          },
          "导出中…"
        );
    }

    if (admin) {
      bindFileDropzone($("#dz-mat"), (f) => doUpload(f, "material_summary"));
      bindFileDropzone($("#dz-po"), (f) => doUpload(f, "purchase_list"));

      const saveWatchDir = async (fieldKey, inputEl, label, silentIfUnchanged = false) => {
        if (!inputEl) return true;
        const val = (inputEl.value || "").trim();
        const prev = String(cfg[fieldKey] || "").trim();
        if (silentIfUnchanged && val === prev) return true;
        try {
          const r = await api("/api/config", {
            method: "PUT",
            body: { [fieldKey]: val },
          });
          if (r.config) cfg = r.config;
          inputEl.value = cfg[fieldKey] || val;
          const dc = r.dir_check?.[fieldKey];
          if (dc && !dc.exists) {
            toast(`${label}已保存，但内网机当前无法访问该路径（请核对路径或共享权限）`, "error");
          } else if (dc && dc.excel_count > 0) {
            toast(`${label}已保存（检测到 ${dc.excel_count} 个 Excel，最新：${dc.latest_file}）`, "ok");
          } else {
            toast(`${label}已保存（目录可访问，当前尚无 .xlsx 文件）`, "ok");
          }
          return true;
        } catch (e) {
          toast(e.message || `保存${label}失败`, "error");
          return false;
        }
      };

      const openServerDirPicker = (initialPath, title, onPicked) => {
        let curPath = (initialPath || "").trim();
        const m = openModal({
          title: title || "选择内网机监控文件夹",
          subtitle: "浏览运行 PMCS 的内网机磁盘与共享目录，或直接粘贴路径跳转",
          size: "lg",
          body: `
            <div style="display:flex;gap:8px;align-items:center;margin-bottom:10px;flex-wrap:wrap;">
              <button type="button" class="btn btn-sm" id="dp-root">磁盘根目录</button>
              <button type="button" class="btn btn-sm" id="dp-up" disabled>上一级</button>
              <input type="text" id="dp-path" value="${esc(curPath)}" placeholder="可直接输入或粘贴内网路径，如 D:\\数据 或 \\\\192.168.1.10\\共享" style="flex:1;min-width:220px;font-family:var(--font-mono);font-size:12px;">
              <button type="button" class="btn btn-sm btn-primary" id="dp-go">前往</button>
            </div>
            <div id="dp-list" style="max-height:310px;overflow:auto;border:1px solid var(--color-separator-border);border-radius:var(--radius-lg);background:var(--color-background-primary-default);padding:6px;">
              <div class="muted" style="padding:20px;text-align:center;">加载目录中…</div>
            </div>
            <div id="dp-files" style="margin-top:10px;padding:8px 12px;border-radius:var(--radius-lg);background:var(--color-background-secondary-default);font-size:12px;"></div>`,
          footer: `
            <button type="button" class="btn btn-sm" id="dp-cancel">取消</button>
            <button type="button" class="btn btn-sm btn-primary" id="dp-choose" disabled>选定此文件夹</button>`,
        });
        if (!m) return;

        const listEl = $("#dp-list");
        const filesEl = $("#dp-files");
        const pathInp = $("#dp-path");
        const upBtn = $("#dp-up");
        const chooseBtn = $("#dp-choose");
        let parentPath = "";
        let isRoot = true;

        const loadDir = async (targetPath, fallbackRoot = false) => {
          listEl.innerHTML = `<div class="muted" style="padding:20px;text-align:center;">正在读取内网机目录…</div>`;
          try {
            const res = await api(`/api/data/browse-dirs?path=${encodeURIComponent(targetPath || "")}`);
            curPath = res.current || "";
            parentPath = res.parent || "";
            isRoot = !!res.is_root;
            if (pathInp) pathInp.value = curPath;
            if (upBtn) upBtn.disabled = isRoot;
            if (chooseBtn) chooseBtn.disabled = isRoot || !curPath;

            const shortcuts = res.shortcuts || [];
            const dirs = res.dirs || [];
            let html = "";
            if (shortcuts.length) {
              html += `<div class="muted" style="font-size:11.5px;padding:4px 8px;">快捷目录</div>`;
              html += shortcuts.map((s) => `
                <button type="button" class="dp-item" data-dp-open="${esc(s.path)}" style="width:100%;display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 10px;border:0;background:transparent;border-radius:8px;cursor:pointer;text-align:left;font-size:13px;">
                  <span>📁 ${esc(s.name)}</span>
                  <span class="muted mono" style="font-size:11.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:55%;">${esc(s.path)}</span>
                </button>`).join("");
              html += `<div class="muted" style="font-size:11.5px;padding:8px 8px 4px;">本机磁盘</div>`;
            }
            if (dirs.length) {
              html += dirs.map((d) => `
                <button type="button" class="dp-item" data-dp-open="${esc(d.path)}" style="width:100%;display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 10px;border:0;background:transparent;border-radius:8px;cursor:pointer;text-align:left;font-size:13px;">
                  <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">📁 ${esc(d.name)}</span>
                  <span class="muted" style="font-size:11.5px;flex:none;">打开 →</span>
                </button>`).join("");
            } else {
              html += `<div class="muted" style="padding:18px;text-align:center;font-size:12.5px;">该目录下无子文件夹</div>`;
            }
            listEl.innerHTML = html;
            listEl.querySelectorAll("[data-dp-open]").forEach((b) => {
              b.onmouseenter = () => { b.style.background = "var(--color-background-secondary-hover)"; };
              b.onmouseleave = () => { b.style.background = "transparent"; };
              b.onclick = () => loadDir(b.dataset.dpOpen);
            });

            if (isRoot) {
              filesEl.innerHTML = `<span class="muted">请双击或点击上方盘符进入存放 Excel 的文件夹，或在地址栏粘贴路径（支持共享路径 \\\\IP\\目录）</span>`;
            } else if ((res.excel_count || 0) > 0) {
              const preview = (res.excel_files || []).slice(0, 3).map((f) => `${esc(f.name)} (${esc(f.mtime)})`).join("、");
              filesEl.innerHTML = `<span style="color:var(--color-text-success-primary);font-weight:600;">当前目录检测到 ${res.excel_count} 个 Excel：</span><span>${preview}${res.excel_count > 3 ? " …" : ""}</span>`;
            } else {
              filesEl.innerHTML = `<span class="muted">当前目录暂未发现 .xlsx / .xls 文件（仍可选定作为后续自动抓取目录）</span>`;
            }
          } catch (e) {
            if (fallbackRoot && targetPath) {
              loadDir("", false);
              return;
            }
            listEl.innerHTML = `<div style="padding:18px;text-align:center;color:var(--color-text-error-primary);font-size:12.5px;">${esc(e.message || "无法打开该目录")}</div>`;
            filesEl.innerHTML = `<span class="muted">请检查路径是否存在或点击「磁盘根目录」重新浏览</span>`;
            if (chooseBtn) chooseBtn.disabled = true;
          }
        };

        $("#dp-root").onclick = () => loadDir("");
        $("#dp-up").onclick = () => loadDir(parentPath);
        $("#dp-go").onclick = () => loadDir(pathInp.value.trim());
        pathInp.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); loadDir(pathInp.value.trim()); } };
        $("#dp-cancel").onclick = closeModal;
        chooseBtn.onclick = () => {
          if (!curPath) return;
          closeModal();
          if (typeof onPicked === "function") onPicked(curPath);
        };

        loadDir(curPath, true);
      };

      const matInp = $("#sync-dir-mat");
      const poInp = $("#sync-dir-po");
      if ($("#sync-save-mat")) $("#sync-save-mat").onclick = () => saveWatchDir("material_summary_dir", matInp, "物料汇总目录");
      if ($("#sync-save-po")) $("#sync-save-po").onclick = () => saveWatchDir("purchase_list_dir", poInp, "采购清单目录");
      if (matInp) matInp.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); saveWatchDir("material_summary_dir", matInp, "物料汇总目录"); } };
      if (poInp) poInp.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); saveWatchDir("purchase_list_dir", poInp, "采购清单目录"); } };
      if ($("#sync-browse-mat")) {
        $("#sync-browse-mat").onclick = () =>
          openServerDirPicker(matInp?.value || "", "选择《物料库存与领料汇总》监控目录", (picked) => {
            if (matInp) matInp.value = picked;
            saveWatchDir("material_summary_dir", matInp, "物料汇总目录");
          });
      }
      if ($("#sync-browse-po")) {
        $("#sync-browse-po").onclick = () =>
          openServerDirPicker(poInp?.value || "", "选择《采购在途与到货清单》监控目录", (picked) => {
            if (poInp) poInp.value = picked;
            saveWatchDir("purchase_list_dir", poInp, "采购清单目录");
          });
      }

      const scanSource = async (sourceType, label) => {
        const inp = sourceType === "material_summary" ? matInp : poInp;
        const fKey = sourceType === "material_summary" ? "material_summary_dir" : "purchase_list_dir";
        const okSave = await saveWatchDir(fKey, inp, label, true);
        if (!okSave) return;
        setOpProgress(true, `正在扫描 ${label}…`, 40, "accent");
        try {
          const r = await api("/api/data/scan-source", {
            method: "POST",
            body: { source_type: sourceType, force: true },
          });
          setOpProgress(true, `${label}扫描完成`, 100, "success");
          const errs = (r.results || []).filter((x) => x && x.error);
          if (errs.length) {
            toast(`${label}扫描提示：${errs[0].error}`, "error");
          } else {
            const cnt = (r.results || []).filter((x) => x && x.source !== "approval_sync").length;
            toast(`${label}扫描完成（处理 ${cnt} 个文件）`, "ok");
          }
          if (PMCS.refreshShellMeta) await PMCS.refreshShellMeta();
          sync();
        } catch (e) {
          setOpProgress(true, `${label}扫描失败`, 100, "error");
          toast(e.message, "error");
        }
      };

      $("#sync-scan-mat").onclick = () => scanSource("material_summary", "物料汇总目录");
      $("#sync-scan-po").onclick = () => scanSource("purchase_list", "采购清单目录");
      $("#sync-scan-all").onclick = async () => {
        setOpProgress(true, "正在扫描全部收件箱目录…", 45, "accent");
        try {
          const r = await api("/api/data/scan-inbox?force=true", { method: "POST" });
          setOpProgress(true, "收件箱全部扫描完成", 100, "success");
          const cnt = Array.isArray(r.results) ? r.results.length : 0;
          toast(`收件箱全部扫描完成（处理 ${cnt} 个文件）`, "ok");
          if (PMCS.refreshShellMeta) await PMCS.refreshShellMeta();
          sync();
        } catch (e) {
          setOpProgress(true, "收件箱扫描失败", 100, "error");
          toast(e.message, "error");
        }
      };
    }

    // 定时自动刷新时间点配置联动
    let dailyTimes = Array.isArray(cfg.sync_daily_times) && cfg.sync_daily_times.length
      ? [...new Set(cfg.sync_daily_times.map((x) => String(x || "").trim()).filter((x) => /^\d{2}:\d{2}$/.test(x)))].sort()
      : ["08:30", "12:30", "17:30"];

    const computeNextRunText = () => {
      const enabled = admin ? !!$("#sync-cfg-enabled")?.checked : cfg.sync_enabled !== false;
      const modeEl = mn.querySelector('input[name="sync-mode"]:checked');
      const mode = modeEl ? modeEl.value : (cfg.sync_schedule_mode || "daily_window");
      const badgeEl = $("#sync-sched-badge");
      const nextEl = $("#sync-next-run");
      if (badgeEl) {
        badgeEl.innerHTML = enabled
          ? Chip(mode === "daily_times" ? `每日定点 (${dailyTimes.length}个)` : "时段轮询中", "lime", "caption")
          : Chip("已关闭自动刷新", "gray", "caption");
      }
      if (!nextEl) return;
      if (!enabled) {
        nextEl.textContent = "自动刷新已暂停，仅手动上传或点击扫描时更新";
        return;
      }
      if (mode === "daily_times") {
        if (!dailyTimes.length) {
          nextEl.textContent = "请至少添加 1 个刷新时间点";
          return;
        }
        const now = new Date();
        const curHM = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
        const upcoming = dailyTimes.find((t) => t > curHM);
        nextEl.textContent = upcoming ? `下次自动刷新：今日 ${upcoming}` : `下次自动刷新：明日 ${dailyTimes[0]}`;
      } else {
        const ws = $("#sync-win-start")?.value || cfg.sync_window_start || "08:30";
        const we = $("#sync-win-end")?.value || cfg.sync_window_end || "18:30";
        const iv = Number($("#sync-win-interval")?.value || cfg.sync_interval_minutes || 30);
        nextEl.textContent = `每日 ${ws} ~ ${we} 每隔 ${iv} 分钟自动扫描一次`;
      }
    };

    const renderTimeTags = () => {
      const box = $("#sync-time-tags");
      if (!box) return;
      if (!dailyTimes.length) {
        box.innerHTML = `<span class="muted" style="font-size:12px;">暂无时间点</span>`;
      } else {
        box.innerHTML = dailyTimes
          .map((t) => `
            <span class="chip chip-blue" style="display:inline-flex;align-items:center;gap:5px;padding:2px 8px;font-size:12px;">
              <span class="num">${esc(t)}</span>
              ${admin ? `<button type="button" data-del-time="${esc(t)}" title="移除 ${esc(t)}" style="border:none;background:none;color:inherit;cursor:pointer;padding:0 2px;font-weight:700;line-height:1;">×</button>` : ""}
            </span>`)
          .join("");
        if (admin) {
          box.querySelectorAll("[data-del-time]").forEach((btn) => {
            btn.onclick = () => {
              const target = btn.dataset.delTime;
              dailyTimes = dailyTimes.filter((x) => x !== target);
              renderTimeTags();
            };
          });
        }
      }
      computeNextRunText();
    };

    renderTimeTags();

    mn.querySelectorAll('input[name="sync-mode"]').forEach((rad) => {
      rad.onchange = () => {
        const isTimes = rad.value === "daily_times";
        const tBox = $("#sync-mode-times-box");
        const wBox = $("#sync-mode-window-box");
        if (tBox) tBox.style.display = isTimes ? "flex" : "none";
        if (wBox) wBox.style.display = isTimes ? "none" : "flex";
        computeNextRunText();
      };
    });

    if (admin) {
      $("#sync-cfg-enabled").onchange = computeNextRunText;
      $("#sync-win-start").onchange = computeNextRunText;
      $("#sync-win-end").onchange = computeNextRunText;
      $("#sync-win-interval").oninput = computeNextRunText;
      $("#sync-time-add").onclick = () => {
        const val = ($("#sync-time-picker")?.value || "").trim();
        if (!/^\d{2}:\d{2}$/.test(val)) {
          toast("请选择有效的时间点（HH:MM）", "error");
          return;
        }
        if (dailyTimes.includes(val)) {
          toast(`时间点 ${val} 已存在`, "error");
          return;
        }
        dailyTimes = [...dailyTimes, val].sort();
        renderTimeTags();
      };
      $("#sync-cfg-save").onclick = async () => {
        const enabled = !!$("#sync-cfg-enabled")?.checked;
        const mode = mn.querySelector('input[name="sync-mode"]:checked')?.value || "daily_times";
        if (enabled && mode === "daily_times" && !dailyTimes.length) {
          toast("请至少添加一个每日刷新时间点", "error");
          return;
        }
        const winStart = ($("#sync-win-start")?.value || "08:30").trim();
        const winEnd = ($("#sync-win-end")?.value || "18:30").trim();
        const intervalMin = Math.max(1, parseInt($("#sync-win-interval")?.value || "30", 10) || 30);
        try {
          await api("/api/config", {
            method: "PUT",
            body: {
              sync_enabled: enabled,
              sync_schedule_mode: mode,
              sync_daily_times: dailyTimes,
              sync_window_start: winStart,
              sync_window_end: winEnd,
              sync_interval_minutes: intervalMin,
            },
          });
          toast("数据源定时刷新配置已保存并立即生效", "ok");
          computeNextRunText();
        } catch (e) {
          toast(e.message || "保存定时配置失败", "error");
        }
      };
    }

    $("#sync-refresh").onclick = () => sync();

    mountDataTable($("#sync-logs-dt"), {
      stateKey: "sync_ingest_logs",
      totalLabel: "同步导入日志",
      pageSize: 15,
      searchPlaceholder: "搜索文件名、类型或详情…",
      searchKeys: ["file_type", "file_name", "detail", "ingested_at"],
      rows: logs,
      rowKey: (r, i) => String(r.id ?? i),
      columns: [
        {
          key: "ingested_at",
          label: "同步时间",
          render: (r) => `<span class="num muted" style="font-size:12px;">${esc((r.ingested_at || "-").slice(0, 16))}</span>`,
        },
        {
          key: "file_type",
          label: "类型",
          render: (r) => Chip(r.file_type || "未知", "blue", "caption"),
        },
        {
          key: "file_name",
          label: "文件名",
          render: (r) => CellTrunc(r.file_name || "-", { maxWidth: "240px", strong: true }),
        },
        {
          key: "rows_ok",
          label: "成功",
          render: (r) => `<span class="num num-ok">${fmt(r.rows_ok ?? 0)}</span>`,
        },
        {
          key: "rows_warn",
          label: "警告",
          render: (r) =>
            Number(r.rows_warn) > 0
              ? Chip(String(r.rows_warn), "amber", "caption")
              : `<span class="num muted">0</span>`,
        },
        {
          key: "detail",
          label: "摘要",
          render: (r) => CellTrunc(r.detail || "-", { maxWidth: "240px", muted: true }),
        },
        {
          key: "_ops",
          label: "操作",
          thClass: "ops",
          tdClass: "ops",
          filterable: false,
          render: (r, i) => `<button type="button" class="btn-icon-sm" data-slog-view="${esc(String(r.id ?? i))}" data-tip="查看完整同步详情">${ICONS.eye}</button>`,
        },
      ],
      onAfterRender: (bodyEl, slice) => {
        $$("[data-slog-view]", bodyEl).forEach((btn) => {
          btn.onclick = () => {
            const r = (slice || []).find((x, idx) => String(x.id ?? idx) === btn.dataset.slogView);
            if (!r) return;
            openDrawer({
              title: "同步记录详情",
              subtitle: `${r.file_type || "-"} · ${r.ingested_at || "-"}`,
              size: "md",
              body: `
                <div class="dr-kv-grid">
                  <div class="dr-kv full"><small>文件名</small><b>${esc(r.file_name || "-")}</b></div>
                  <div class="dr-kv"><small>文件类型</small><div>${Chip(r.file_type || "未知", "blue", "caption")}</div></div>
                  <div class="dr-kv"><small>同步时间</small><span class="tabular-nums">${esc(r.ingested_at || "-")}</span></div>
                  <div class="dr-kv"><small>成功行数</small><b class="num-ok">${fmt(r.rows_ok ?? 0)}</b></div>
                  <div class="dr-kv"><small>警告行数</small><b>${fmt(r.rows_warn ?? 0)}</b></div>
                  <div class="dr-kv full"><small>处理详情</small><span style="white-space:pre-wrap;">${esc(r.detail || "无")}</span></div>
                </div>`,
            });
          };
        });
      },
    });
  }

  // ==================== 2. Users & 12-Module RBAC View ====================
  async function users() {
    setCrumbs("账号与权限管理", "系统治理");
    const mn = $("#main");

    let userRows = [];
    let rolePerms = {};
    let allMods = ALL_MODULES.slice();
    try {
      const [uRes, rRes] = await Promise.all([
        api("/api/admin/users"),
        api("/api/admin/role-permissions"),
      ]);
      userRows = uRes.items || [];
      rolePerms = rRes.role_permissions || {};
      if (Array.isArray(rRes.all_modules) && rRes.all_modules.length) {
        allMods = rRes.all_modules;
      }
    } catch (e) {
      mn.innerHTML = `<div class="pn" style="color:var(--color-text-error-primary);">加载用户与权限失败：${esc(e.message)}</div>`;
      return;
    }

    const isEngAdmin = String(state.user?.role || "").toUpperCase() === "ENGINEER_ADMIN";
    const roleOptions = Object.keys(ROLE_LABEL);
    const editableRoleOptions = isEngAdmin ? roleOptions : roleOptions.filter((rk) => rk !== "ENGINEER_ADMIN");
    const activeEaCount = userRows.filter((x) => String(x.role || "").toUpperCase() === "ENGINEER_ADMIN" && Number(x.is_active) === 1).length;

    mn.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title"><span class="page-title-row">账号与权限管理 ${HelpTip("管理平台账号、SAP 员工绑定及 12 个功能模块的 RBAC 角色权限")}</span></h1>
        </div>
        <div class="page-actions">
          <a class="btn btn-sm" id="usr-export-btn" href="javascript:void(0)" data-auth-href="/api/admin/users/export" data-auth-mode="download" data-auth-name="PMCS账号列表.xlsx">${ICONS.download}<span>导出账号 (.xlsx)</span></a>
          <div style="position:relative;">
            <button type="button" class="btn btn-sm" id="usr-batch-btn" aria-haspopup="menu" aria-expanded="false">
              <span>批量导入</span>
              <span class="chev" style="display:inline-flex;transition:transform 200ms ease;">${ICONS.chev}</span>
            </button>
            <div class="menu-pop hidden" id="usr-batch-menu" role="menu" style="top:calc(100% + 6px);right:0;min-width:200px;">
              <button type="button" role="menuitem" data-uact="import-personnel">导入人员清单 (3300)</button>
              <button type="button" role="menuitem" data-uact="batch-excel">Excel 批量导入账号</button>
              <a role="menuitem" href="javascript:void(0)" data-auth-href="/api/admin/users/template" data-auth-mode="download" data-auth-name="批量建号模板.xlsx">下载建号模版 (.xlsx)</a>
            </div>
          </div>
          <button type="button" class="btn btn-sm btn-primary" id="usr-new">${ICONS.plus}<span>新增账号</span></button>
        </div>
      </div>

      <div id="users-dt" style="margin-bottom:18px;"></div>

      <div class="pn">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:12px;">
          <h3 style="margin:0;display:inline-flex;align-items:center;gap:6px;">角色权限矩阵 ${HelpTip("管理员默认拥有全部模块权限，其余角色按勾选控制入口与接口权限")}</h3>
          <button type="button" class="btn btn-sm btn-tonal" id="rbac-save">保存权限配置</button>
        </div>
        <div class="rbac-scroll-wrap">
          <table class="rbac-tbl" id="rbac-tbl">
            <thead>
              <tr>
                <th style="min-width:150px;">角色名称</th>
                ${allMods
                  .map((m) => {
                    const meta = MODULE_META[m] || { label: m, group: "" };
                    return `<th title="${esc(m)}" style="min-width:78px;">
                      <div style="font-size:11.5px;font-weight:600;color:var(--color-text-primary);">${esc(meta.label)}</div>
                      <div style="font-size:10px;color:var(--color-text-tertiary);font-family:var(--font-mono);">${esc(m)}</div>
                    </th>`;
                  })
                  .join("")}
              </tr>
            </thead>
            <tbody>
              ${Array.from(new Set([...roleOptions, ...Object.keys(rolePerms)]))
                .map((roleKey) => {
                  const locked = roleKey === "ENGINEER_ADMIN" || roleKey === "ADMIN";
                  const granted = new Set(locked ? allMods : rolePerms[roleKey] || []);
                  return `
                    <tr data-rbac-role="${esc(roleKey)}">
                      <td>
                        <div style="font-weight:600;">${esc(ROLE_LABEL[roleKey] || roleKey)}</div>
                        <div class="code-des">${esc(roleKey)}</div>
                      </td>
                      ${allMods
                        .map(
                          (m) => `
                        <td>
                          <input type="checkbox" data-rbac-mod="${esc(m)}" ${granted.has(m) ? "checked" : ""} ${locked ? "disabled" : ""} aria-label="${esc(roleKey)} - ${esc(m)}">
                        </td>`
                        )
                        .join("")}
                    </tr>`;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;

    if (PMCS.ui?.enhanceCheckboxes) PMCS.ui.enhanceCheckboxes(mn);

    // Dropdown menu toggle via shared BoardUI overlay registry
    const batchBtn = $("#usr-batch-btn");
    const batchMenu = $("#usr-batch-menu");
    const isBatchMenuOpen = () => !batchMenu.classList.contains("hidden") && batchMenu.dataset.exiting !== "true";
    const openBatchMenu = () => {
      if (PMCS.ui && typeof PMCS.ui.openOverlayMenu === "function") {
        PMCS.ui.openOverlayMenu(batchMenu, batchBtn, { placement: "bottom-end" });
      } else {
        batchMenu.classList.remove("hidden");
        batchBtn.setAttribute("aria-expanded", "true");
        const chev = batchBtn.querySelector(".chev");
        if (chev) chev.style.transform = "rotate(180deg)";
      }
    };
    const closeBatchMenu = () => {
      if (PMCS.ui && typeof PMCS.ui.closeOverlayMenu === "function") {
        PMCS.ui.closeOverlayMenu(batchMenu);
      } else {
        batchMenu.classList.add("hidden");
        batchBtn.setAttribute("aria-expanded", "false");
        const chev = batchBtn.querySelector(".chev");
        if (chev) chev.style.transform = "";
      }
    };

    batchBtn.onclick = (e) => {
      e.stopPropagation();
      if (isBatchMenuOpen()) closeBatchMenu();
      else openBatchMenu();
    };

    const openFileImportModal = ({ title, hint, endpoint, formatResult }) => {
      openModal({
        title,
        size: "md",
        body: `
          <p class="muted" style="font-size:13px;margin:0 0 12px;">${esc(hint)}</p>
          <div class="bui-dropzone" id="uimp-dz">
            <input type="file" accept=".xlsx,.xls" class="hidden">
            <div class="ic-slot" style="color:var(--color-accent-600);">${ICONS.upload}</div>
            <h4>点击或拖拽选择 Excel 文件 (.xlsx)</h4>
            <p>选择文件后立即自动上传导入</p>
          </div>`,
        footer: `<button type="button" class="btn" id="uimp-close">取消</button>`,
      });
      $("#uimp-close").onclick = closeModal;
      bindFileDropzone($("#uimp-dz"), async (file) => {
        const fd = new FormData();
        fd.append("file", file);
        try {
          const r = await api(endpoint, { method: "POST", body: fd });
          closeModal();
          toast(formatResult(r), "ok");
          users();
        } catch (e) {
          toast(e.message, "error");
        }
      });
    };

    batchMenu.onclick = (e) => {
      if (e.target.closest("a")) {
        closeBatchMenu();
        return;
      }
      const btn = e.target.closest("button[data-uact]");
      if (!btn) return;
      closeBatchMenu();
      const act = btn.dataset.uact;
      if (act === "import-personnel") {
        openFileImportModal({
          title: "导入人员清单 (3300)",
          hint: "上传标准《人员清单_3300.xlsx》，系统将自动按 HR人员ID 或姓名匹配/新建账号并写入人员ID、申请部门代码与所属单位。",
          endpoint: "/api/admin/users/import-personnel",
          formatResult: (r) => `导入成功：新建 ${r.created || 0} 人，更新 ${r.updated || 0} 人`,
        });
      } else if (act === "batch-excel") {
        openFileImportModal({
          title: "Excel 批量导入账号",
          hint: "上传符合建号模版格式的 Excel 文件（登录名、姓名、部门、角色、SAP账号、SAP密码）。",
          endpoint: "/api/admin/users/batch-excel",
          formatResult: (r) => `批量导入完成：新建 ${r.created || 0}，更新 ${r.updated || 0}`,
        });
      }
    };

    const openUserEditor = (u = null) => {
      const isEdit = !!u;
      const hasOrphanSapPwd = isEdit && !String(u?.sap_username || "").trim() && !!u?.has_sap_pwd;
      openModal({
        title: isEdit ? `编辑账号 · 登录名 ${u.username}` : "新增平台账号",
        size: "md",
        body: `
          <div class="usr-sec usr-sec-login">
            <div class="usr-sec-head">
              <span class="usr-sec-title">PMCS 平台登录账号</span>
              <span class="usr-sec-badge">本平台登录使用</span>
            </div>
            <p class="usr-sec-desc">本平台以 HR 人员 ID 作为登录账号，密码由管理员自定义设置，与 SAP 账号密码完全独立。</p>
            <div class="form-grid">
              <label class="field">
                <span>登录账号（HR 人员 ID） <b>*</b></span>
                <input type="text" id="ue-uname" value="${esc(u?.username || "")}" placeholder="请输入 HR 人员 ID，如 milei" ${isEdit ? "disabled" : ""}>
              </label>
              <label class="field">
                <span>真实姓名 <b>*</b></span>
                <input type="text" id="ue-rname" value="${esc(u?.real_name || "")}">
              </label>
              <label class="field">
                <span>部门</span>
                <input type="text" id="ue-dept" value="${esc(u?.dept || "")}">
              </label>
              <label class="field">
                <span>系统角色</span>
                <select id="ue-role">
                  ${editableRoleOptions
                    .map((rk) => `<option value="${esc(rk)}" ${(u?.role || "DESIGNER") === rk ? "selected" : ""}>${esc(ROLE_LABEL[rk])} (${esc(rk)})</option>`)
                    .join("")}
                </select>
              </label>
              <label class="field full">
                <span>${isEdit ? "PMCS 平台登录密码（已设置 · 不可查看，留空不变）" : "PMCS 平台登录密码 <b>*</b>"}</span>
                <input type="password" id="ue-pwd" value="" placeholder="${isEdit ? "已安全加密，不可查看；如需重设请直接输入新密码" : "请自定义平台登录密码（至少 4 位）"}" autocomplete="new-password">
              </label>
              <label class="check full" style="margin-top:4px;">
                <input type="checkbox" id="ue-print-all" ${Number(u?.can_print_all_permits) ? "checked" : ""}>
                <span>允许查看并打印其他人提交的领料单 PDF / 纸质单（专职打单领料权限，不可作废或执行他人草稿）</span>
              </label>
            </div>
          </div>

          <div class="usr-sec usr-sec-sap">
            <div class="usr-sec-head">
              <span class="usr-sec-title">SAP 自动领料凭据</span>
              <span class="usr-sec-badge">仅 SAP 领料程序使用</span>
            </div>
            <div class="usr-sap-warn">⚠️ 仅用于 SAP 自动领料程序登录 SAP 系统，与 PMCS 平台登录完全无关！填错将导致 SAP 领料程序无法登录；无需自动领料请两项均留空。</div>
            ${hasOrphanSapPwd ? `<div class="usr-sap-err">检测到当前 SAP 账号为空但存在残留 SAP 密码（可能为此前误填），请勾选下方清除。</div>` : ""}
            <div class="form-grid">
              <label class="field">
                <span>SAP 账号</span>
                <input type="text" id="ue-sap-u" value="${esc(u?.sap_username || "")}" placeholder="仅填写 SAP 登录账号，如 3300PP001">
              </label>
              <label class="field">
                <span>SAP 密码（${u?.has_sap_pwd ? "已设置 · 不可查看，留空不变" : "可选"}）</span>
                <input type="password" id="ue-sap-p" value="" placeholder="${u?.has_sap_pwd ? "已安全加密，不可查看；留空保持不变" : "仅 SAP 自动领料使用，非本平台密码"}" autocomplete="new-password">
              </label>
            </div>
            ${isEdit && u?.has_sap_pwd ? `<label class="check"><input type="checkbox" id="ue-clr-sap"> 清除当前已绑定的 SAP 密码</label>` : ""}
          </div>

          <div class="usr-sec usr-sec-org">
            <div class="usr-sec-head">
              <span class="usr-sec-title">SAP 领料单人员与组织信息</span>
              <span class="usr-sec-badge">创建 SAP 领料单必填，绝对不能错</span>
            </div>
            <p class="usr-sec-desc">创建 SAP 领料单时自动带入的申请人与组织代码，请严格核对主数据。</p>
            <div class="form-grid">
              <label class="field">
                <span>SAP 人员 ID (sap_applicant_id)</span>
                <input type="text" id="ue-app-id" value="${esc(u?.sap_applicant_id || "")}">
              </label>
              <label class="field">
                <span>申请部门代码 (sap_dept_code)</span>
                <input type="text" id="ue-dept-code" value="${esc(u?.sap_dept_code || "")}">
              </label>
              <label class="field">
                <span>HR 人员 ID</span>
                <input type="text" id="ue-hr-id" value="${esc(u?.hr_user_id || "")}">
              </label>
              <label class="field">
                <span>公司代码</span>
                <input type="text" id="ue-comp" value="${esc(u?.company_code || "3300")}">
              </label>
              <label class="field">
                <span>所属单位代码</span>
                <input type="text" id="ue-org-code" value="${esc(u?.org_unit_code || "")}">
              </label>
              <label class="field">
                <span>所属单位名称</span>
                <input type="text" id="ue-org-name" value="${esc(u?.org_unit_name || "")}">
              </label>
            </div>
          </div>`,
        footer: `
          <button type="button" class="btn" id="ue-cancel">取消</button>
          <button type="button" class="btn btn-primary" id="ue-save">${isEdit ? "保存修改" : "创建账号"}</button>`,
      });
      if (PMCS.ui?.enhanceCheckboxes) PMCS.ui.enhanceCheckboxes($("#modal-root"));
      const pwdInput = $("#ue-pwd");
      const sapPwdInput = $("#ue-sap-p");
      if (pwdInput) pwdInput.value = "";
      if (sapPwdInput) sapPwdInput.value = "";
      if (!isEdit) {
        const unameEl = $("#ue-uname");
        const hrEl = $("#ue-hr-id");
        let hrTouched = false;
        if (hrEl) {
          hrEl.addEventListener("input", () => { hrTouched = hrEl.value.trim() !== unameEl.value.trim(); });
        }
        if (unameEl && hrEl) {
          unameEl.addEventListener("input", () => {
            if (!hrTouched) hrEl.value = unameEl.value.trim();
          });
        }
      }
      $("#ue-cancel").onclick = closeModal;
      $("#ue-save").onclick = () =>
        withButtonLock($("#ue-save"), async () => {
        const real_name = $("#ue-rname").value.trim();
        if (!real_name) {
          toast("真实姓名不能为空", "error");
          $("#ue-rname").focus();
          return;
        }
        const pwdVal = $("#ue-pwd").value;
        const sapUser = $("#ue-sap-u").value.trim();
        const sapPwd = $("#ue-sap-p").value;
        const clrSap = !!$("#ue-clr-sap")?.checked;
        if (!clrSap && sapPwd && !sapUser) {
          toast("填写 SAP 密码前必须先填写 SAP 账号！若要设置本平台登录密码，请填在上方【PMCS 平台登录密码】栏", "error");
          $("#ue-sap-u").focus();
          return;
        }
        try {
          if (isEdit) {
            if (pwdVal && pwdVal.trim().length < 4) {
              toast("请设置至少 4 位的 PMCS 平台登录密码", "error");
              $("#ue-pwd").focus();
              return;
            }
            const body = {
              real_name,
              dept: $("#ue-dept").value.trim(),
              role: $("#ue-role").value,
              sap_username: sapUser,
              sap_applicant_id: $("#ue-app-id").value.trim(),
              sap_dept_code: $("#ue-dept-code").value.trim(),
              hr_user_id: $("#ue-hr-id").value.trim(),
              company_code: $("#ue-comp").value.trim() || "3300",
              org_unit_code: $("#ue-org-code").value.trim(),
              org_unit_name: $("#ue-org-name").value.trim(),
              can_print_all_permits: $("#ue-print-all")?.checked ? 1 : 0,
            };
            if (pwdVal) body.reset_password = pwdVal;
            if (sapPwd) body.sap_password = sapPwd;
            if (clrSap) body.clear_sap_password = true;
            await api(`/api/admin/users/${u.id}`, { method: "PUT", body });
            toast("账号信息已更新", "ok");
          } else {
            const username = $("#ue-uname").value.trim();
            if (!username) {
              toast("登录账号（HR 人员 ID）不能为空", "error");
              $("#ue-uname").focus();
              return;
            }
            if (pwdVal.trim().length < 4) {
              toast("请设置至少 4 位的 PMCS 平台登录密码", "error");
              $("#ue-pwd").focus();
              return;
            }
            await api("/api/admin/users", {
              method: "POST",
              body: {
                username,
                password: pwdVal,
                real_name,
                dept: $("#ue-dept").value.trim(),
                role: $("#ue-role").value,
                sap_username: sapUser,
                sap_password: sapPwd,
                sap_applicant_id: $("#ue-app-id").value.trim(),
                sap_dept_code: $("#ue-dept-code").value.trim(),
                hr_user_id: $("#ue-hr-id").value.trim() || username,
                company_code: $("#ue-comp").value.trim() || "3300",
                org_unit_code: $("#ue-org-code").value.trim(),
                org_unit_name: $("#ue-org-name").value.trim(),
                can_print_all_permits: $("#ue-print-all")?.checked ? 1 : 0,
              },
            });
            toast("账号创建成功", "ok");
          }
          closeModal();
          users();
        } catch (e) {
          toast(e.message, "error");
        }
      }, "保存中…");
    };

    $("#usr-new").onclick = () => openUserEditor(null);

    const selectedIds = new Set();
    let syncBatchBtns = () => {};

    const getSelectedUsers = () => userRows.filter((r) => selectedIds.has(String(r.id)));

    const openBatchPwdModal = () => {
      const targets = getSelectedUsers();
      if (!targets.length) {
        toast("请先勾选需要设置密码的账号", "error");
        return;
      }
      const previewNames = targets.map((u) => u.username);
      openModal({
        title: `批量设置登录密码（共 ${targets.length} 个账号）`,
        size: "md",
        body: `
          <div style="margin:0 0 12px;font-size:12.5px;color:var(--color-text-secondary);line-height:1.6;">
            待修改登录名：<span style="font-family:var(--font-mono);color:var(--color-text-primary);word-break:break-all;">${esc(previewNames.join("、"))}</span>
          </div>
          <label class="field">
            <span>新登录密码（至少 4 位） <b>*</b></span>
            <input type="password" id="ubp-pwd" value="" placeholder="输入新登录密码" autocomplete="new-password">
          </label>
          <label class="field">
            <span>确认新登录密码 <b>*</b></span>
            <input type="password" id="ubp-pwd2" value="" placeholder="再次输入新登录密码" autocomplete="new-password">
          </label>`,
        footer: `
          <button type="button" class="btn" id="ubp-cancel">取消</button>
          <button type="button" class="btn btn-primary" id="ubp-ok">确认批量修改</button>`,
      });
      $("#ubp-cancel").onclick = closeModal;
      $("#ubp-ok").onclick = () =>
        withButtonLock($("#ubp-ok"), async () => {
          const p1 = ($("#ubp-pwd").value || "").trim();
          const p2 = ($("#ubp-pwd2").value || "").trim();
          if (p1.length < 4) {
            toast("新密码长度不能少于 4 位", "error");
            return;
          }
          if (p1 !== p2) {
            toast("两次输入的密码不一致", "error");
            return;
          }
          try {
            const r = await api("/api/admin/users/batch-reset-password", {
              method: "POST",
              body: {
                user_ids: targets.map((u) => Number(u.id)),
                new_password: p1,
              },
            });
            closeModal();
            selectedIds.clear();
            toast(`已批量更新 ${r.updated || targets.length} 个账号的登录密码`, "ok");
            users();
          } catch (e) {
            toast(e.message, "error");
          }
        }, "重置中…");
    };

    const doBatchDelete = async () => {
      const targets = getSelectedUsers();
      if (!targets.length) {
        toast("请先勾选需要删除的账号", "error");
        return;
      }
      const names = targets.map((u) => u.username).join("、");
      const ok = await openConfirmModal({
        title: `批量删除账号（共 ${targets.length} 个）`,
        message: `确定永久删除以下登录名吗？此操作不可撤销：${names}`,
        confirmText: "确认批量删除",
        tone: "danger",
      });
      if (!ok) return;
      try {
        const r = await api("/api/admin/users/batch-delete", {
          method: "POST",
          body: { user_ids: targets.map((u) => Number(u.id)) },
        });
        selectedIds.clear();
        toast(`已删除 ${r.deleted || targets.length} 个账号`, "ok");
        users();
      } catch (e) {
        toast(e.message, "error");
      }
    };

    mountDataTable($("#users-dt"), {
      stateKey: "admin_users",
      totalLabel: "平台账号",
      pageSize: 15,
      searchPlaceholder: "搜索登录名、姓名、部门、SAP账号/ID…",
      searchKeys: ["username", "real_name", "dept", "sap_username", "sap_applicant_id", "hr_user_id", "sap_dept_code", "org_unit_name"],
      rows: userRows,
      rowKey: (r) => String(r.id),
      selectable: true,
      selectedKeys: selectedIds,
      onSelectionChange: () => syncBatchBtns(),
      extraControlsHtml: `
        <div style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap;">
          <button type="button" class="btn btn-sm" id="usr-sel-all">全选全部</button>
          <button type="button" class="btn btn-sm" id="usr-sel-clear" disabled>清空</button>
          <button type="button" class="btn btn-sm" id="usr-batch-pwd" disabled>批量设密码</button>
          <button type="button" class="btn btn-sm btn-danger-outline" id="usr-batch-del" disabled>批量删除</button>
        </div>`,
      onMountControls: (wrap, dtApi) => {
        const btnAll = $("#usr-sel-all", wrap);
        const btnClr = $("#usr-sel-clear", wrap);
        const btnPwd = $("#usr-batch-pwd", wrap);
        const btnDel = $("#usr-batch-del", wrap);
        syncBatchBtns = () => {
          const cnt = selectedIds.size;
          if (btnClr) btnClr.disabled = cnt === 0;
          if (btnPwd) {
            btnPwd.disabled = cnt === 0;
            btnPwd.textContent = cnt > 0 ? `批量设密码 (${cnt})` : "批量设密码";
          }
          if (btnDel) {
            btnDel.disabled = cnt === 0;
            btnDel.textContent = cnt > 0 ? `批量删除 (${cnt})` : "批量删除";
          }
        };
        if (btnAll) {
          btnAll.onclick = () => {
            const visibleRows = typeof dtApi.getFilteredRows === "function" ? dtApi.getFilteredRows() : userRows;
            visibleRows.forEach((r) => {
              if (!isEngAdmin && String(r.role || "").toUpperCase() === "ENGINEER_ADMIN") return;
              selectedIds.add(String(r.id));
            });
            dtApi.render(false);
            syncBatchBtns();
          };
        }
        if (btnClr) {
          btnClr.onclick = () => {
            selectedIds.clear();
            dtApi.render(false);
            syncBatchBtns();
          };
        }
        if (btnPwd) btnPwd.onclick = openBatchPwdModal;
        if (btnDel) btnDel.onclick = doBatchDelete;
        syncBatchBtns();
      },
      columns: [
        {
          key: "username",
          label: "姓名 / 登录名",
          render: (r) =>
            CellStack(esc(r.real_name || "-"), esc(r.username), {
              maxWidth: "155px",
              subMono: true,
              title: `${r.real_name || ""} (${r.username})`,
            }),
        },
        {
          key: "dept",
          label: "部门",
          filterVal: (r) => r.dept || "-",
          render: (r) =>
            CellStack(esc(r.dept || "-"), esc(r.org_unit_name || ""), {
              maxWidth: "165px",
              title: [r.dept, r.org_unit_name].filter(Boolean).join(" · "),
            }),
        },
        {
          key: "role",
          label: "角色",
          filterVal: (r) => (ROLE_LABEL[r.role] || r.role) + (Number(r.can_print_all_permits) ? " · 代打全员单" : ""),
          render: (r) => `
            <div class="cell-tags">
              ${Chip(
                ROLE_LABEL[r.role] || r.role,
                r.role === "ENGINEER_ADMIN" || r.role === "ADMIN" ? "purple" : "blue",
                "caption"
              )}
              ${Number(r.can_print_all_permits) ? Chip("代打全员单", "lime", "caption") : ""}
            </div>`,
        },
        {
          key: "sap_username",
          label: "SAP 账号",
          filterVal: (r) => r.sap_username || "未绑定",
          render: (r) => `
            <div class="cell-tags">
              <span class="code-sap">${esc(r.sap_username || "未绑定")}</span>
              ${r.has_sap_pwd ? Chip("已存密", "lime", "caption") : Chip("无密码", "neutral", "caption")}
            </div>`,
        },
        {
          key: "sap_applicant_id",
          label: "人员 ID / 部门码",
          render: (r) =>
            CellStack(esc(r.sap_applicant_id || "-"), esc(r.sap_dept_code || "-"), {
              maxWidth: "130px",
              mono: true,
              subMono: true,
              title: `人员ID: ${r.sap_applicant_id || "-"} · 部门码: ${r.sap_dept_code || "-"}`,
            }),
        },
        {
          key: "is_active",
          label: "状态",
          filterVal: (r) => (r.is_active ? "启用" : "停用"),
          render: (r) => (r.is_active ? Chip("启用", "lime", "caption") : Chip("已停用", "red", "caption")),
        },
        {
          key: "_ops",
          label: "操作",
          filterable: false,
          thClass: "ops",
          tdClass: "ops",
          render: (r) => {
            if (!isEngAdmin && String(r.role || "").toUpperCase() === "ENGINEER_ADMIN") {
              return `<div class="row-ops"><span class="muted" style="font-size:12px;">受保护</span></div>`;
            }
            return `
              <div class="row-ops">
                <button type="button" class="btn btn-xs" data-edit="${r.id}">编辑</button>
                <button type="button" class="btn-icon-sm" data-usr-more="${r.id}" data-tip="更多操作">${ICONS.more}</button>
              </div>`;
          },
        },
      ],
      onAfterRender: (bodyEl) => {
        const doResetPwd = async (u) => {
          const pwd = await openPromptModal({
            title: `重置登录密码 · ${u.real_name || u.username}`,
            message: `请输入登录名「${u.username}」的新登录密码。`,
            label: "新密码（至少 4 位）",
            placeholder: "已安全加密，不可查看；请输入新密码（至少 4 位）",
            defaultValue: "",
            inputType: "password",
            autocomplete: "new-password",
            required: true,
            minLength: 4,
            confirmText: "确认重置",
          });
          if (pwd === null) return;
          try {
            await api(`/api/admin/users/${u.id}`, {
              method: "PUT",
              body: { reset_password: pwd },
            });
            toast(`已重置 ${u.username} 的登录密码`, "ok");
          } catch (e) {
            toast(e.message, "error");
          }
        };
        const doToggleActive = async (u) => {
          const nextActive = u.is_active ? 0 : 1;
          const ok = await openConfirmModal({
            title: nextActive ? "启用账号" : "停用账号",
            message: `确定${nextActive ? "启用" : "停用"}账号「${u.real_name || u.username} (${u.username})」吗？`,
            confirmText: nextActive ? "确认启用" : "确认停用",
            tone: nextActive ? "primary" : "danger",
          });
          if (!ok) return;
          try {
            await api(`/api/admin/users/${u.id}`, {
              method: "PUT",
              body: { is_active: nextActive },
            });
            toast(`账号已${nextActive ? "启用" : "停用"}`, "ok");
            users();
          } catch (e) {
            toast(e.message, "error");
          }
        };
        $$("[data-edit]", bodyEl).forEach((btn) => {
          btn.onclick = () => {
            const u = userRows.find((x) => Number(x.id) === Number(btn.dataset.edit));
            if (u) openUserEditor(u);
          };
        });
        $$("[data-usr-more]", bodyEl).forEach((btn) => {
          btn.onclick = (ev) => {
            ev.stopPropagation();
            const u = userRows.find((x) => Number(x.id) === Number(btn.dataset.usrMore));
            if (!u) return;
            if (!isEngAdmin && String(u.role || "").toUpperCase() === "ENGINEER_ADMIN") return;
            const isSelf = Number(u.id) === Number(state.user?.id);
            const isLastActiveEa = String(u.role || "").toUpperCase() === "ENGINEER_ADMIN" && Number(u.is_active) === 1 && activeEaCount <= 1;
            const disableDeactivate = !!(u.is_active && (isSelf || isLastActiveEa));
            const disableDelete = isSelf || isLastActiveEa;
            const doDeleteUser = async () => {
              const ok = await openConfirmModal({
                title: "删除账号",
                message: `确定永久删除账号「${u.real_name || u.username}（登录名：${u.username}）」吗？此操作不可撤销。`,
                confirmText: "确认删除",
                tone: "danger",
              });
              if (!ok) return;
              try {
                await api(`/api/admin/users/${u.id}`, { method: "DELETE" });
                selectedIds.delete(String(u.id));
                toast(`已删除账号 ${u.username}`, "ok");
                users();
              } catch (e) {
                toast(e.message, "error");
              }
            };
            const doTogglePrintAll = async () => {
              const nextVal = Number(u.can_print_all_permits) ? 0 : 1;
              try {
                await api(`/api/admin/users/${u.id}`, {
                  method: "PUT",
                  body: { can_print_all_permits: nextVal },
                });
                toast(`已为「${u.real_name || u.username}」${nextVal ? "开启" : "关闭"}查看/打印全员领料单权限`, "ok");
                users();
              } catch (e) {
                toast(e.message, "error");
              }
            };
            openRowActionMenu(btn, [
              { label: "编辑绑定信息", icon: ICONS.edit, onClick: () => openUserEditor(u) },
              { label: Number(u.can_print_all_permits) ? "关闭代打全员领料单权限" : "开启代打全员领料单权限", icon: ICONS.printer || ICONS.fileText, onClick: doTogglePrintAll },
              { label: "重置登录密码", icon: ICONS.refresh, onClick: () => doResetPwd(u) },
              { sep: true },
              { label: u.is_active ? "停用账号" : "启用账号", icon: u.is_active ? ICONS.x : ICONS.check, danger: !!u.is_active, disabled: disableDeactivate, onClick: () => doToggleActive(u) },
              { sep: true },
              { label: "删除账号", icon: ICONS.trash, danger: true, disabled: disableDelete, onClick: doDeleteUser },
            ]);
          };
        });
      },
    });

    $("#rbac-save").onclick = async () => {
      const payload = {};
      $$("#rbac-tbl tbody tr[data-rbac-role]").forEach((tr) => {
        const rKey = tr.dataset.rbacRole;
        const checked = $$("input[data-rbac-mod]:checked", tr).map((cb) => cb.dataset.rbacMod);
        payload[rKey] = checked;
      });
      try {
        await api("/api/admin/role-permissions", {
          method: "PUT",
          body: { role_permissions: payload },
        });
        toast("角色模块权限矩阵已保存", "ok");
        if (PMCS.refreshShellMeta) await PMCS.refreshShellMeta();
      } catch (e) {
        toast(e.message, "error");
      }
    };
  }

  // ==================== 3. Decluttered Dictionary & Hot Backup View ====================
  async function backup() {
    setCrumbs("基础字典与热备份", "系统治理");
    const admin = isAdmin();
    const mn = $("#main");

    let cfg = {};
    let backups = [];
    try {
      const cfgRes = await api("/api/config");
      cfg = cfgRes.config || {};
      if (admin) {
        const bkRes = await api("/api/backup/list");
        backups = bkRes.items || [];
      }
    } catch (e) {
      toast(e.message || "加载配置与备份失败", "error");
    }

    let projects = Array.isArray(cfg.picking_projects) ? cfg.picking_projects.slice() : ["HB", "FB", "FB-运动台"];
    let plants = Array.isArray(cfg.plants) && cfg.plants.length ? cfg.plants.slice() : [cfg.default_plant || "3300"];
    let defPlant = cfg.default_plant || plants[0] || "3300";
    if (!plants.includes(defPlant) && plants.length) defPlant = plants[0];
    let orders = Array.isArray(cfg.picking_orders) ? cfg.picking_orders.map((o) => Object.assign({}, o)) : [];

    mn.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title"><span class="page-title-row">基础字典与热备份 ${HelpTip("维护领料项目、SAP 工厂、常用生产订单字典及本地双路热备份")}</span></h1>
        </div>
        <div class="page-actions">
          <a class="btn btn-sm" href="javascript:void(0)" data-auth-href="/api/backup/export-excel" data-auth-mode="download" data-auth-name="PMCS底账导出.xlsx">${ICONS.download}<span>导出底账</span></a>
          ${admin ? `<button type="button" class="btn btn-sm btn-primary" id="bk-run">${ICONS.backup}<span>执行热备份</span></button>` : ""}
        </div>
      </div>

      <!-- Section 1: 领料基础字典 -->
      <div class="pn" style="margin-bottom:16px;">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:14px;">
          <h3 style="margin:0;">① 领料基础字典</h3>
          ${admin ? `<button type="button" class="btn btn-sm btn-tonal" id="dict-save">保存领料字典</button>` : ""}
        </div>

        <div class="cfg-grid-2">
          <div class="cfg-box">
            <div class="cfg-box-title">
              <span>领料项目列表</span>
              <span class="muted" style="font-size:11.5px;">共 <b id="dict-proj-cnt">${projects.length}</b> 个</span>
            </div>
            <div class="cfg-tags" id="dict-proj-tags"></div>
            ${admin ? `
              <div class="cfg-add-row">
                <input type="text" class="in cfg-inp" id="dict-proj-inp" placeholder="新增项目号，如 FB-新机台" style="flex:1;min-width:140px;">
                <button type="button" class="btn btn-sm" id="dict-proj-add">添加项目</button>
              </div>` : ""}
          </div>

          <div class="cfg-box">
            <div class="cfg-box-title">
              <span>SAP 工厂列表与默认工厂</span>
              <span class="muted" style="font-size:11.5px;">共 <b id="dict-plant-cnt">${plants.length}</b> 个</span>
            </div>
            <div class="cfg-tags" id="dict-plant-tags"></div>
            <label class="field" style="margin-bottom:10px;">
              <span>默认工厂 (default_plant)</span>
              <select id="cfg-def-plant" ${admin ? "" : "disabled"}></select>
            </label>
            ${admin ? `
              <div class="cfg-add-row">
                <input type="text" class="in cfg-inp" id="dict-plant-inp" placeholder="新增工厂代码，如 3300" style="flex:1;min-width:140px;">
                <button type="button" class="btn btn-sm" id="dict-plant-add">添加工厂</button>
              </div>` : ""}
          </div>
        </div>

        <div class="cfg-box">
          <div class="cfg-box-title">
            <span>常用生产订单 / 领料订单预设</span>
            <span class="muted" style="font-size:11.5px;">提单时可直接下拉选用并自动匹配项目</span>
          </div>
          <div style="overflow-x:auto;margin-bottom:10px;">
            <table class="cfg-tbl">
              <thead>
                <tr>
                  <th style="width:160px;">订单号</th>
                  <th>订单描述 / 机台说明</th>
                  <th style="width:160px;">关联项目</th>
                  ${admin ? `<th style="width:80px;text-align:right;">操作</th>` : ""}
                </tr>
              </thead>
              <tbody id="dict-orders-tbody"></tbody>
            </table>
          </div>
          ${admin ? `
            <div class="cfg-add-row">
              <input type="text" class="in cfg-inp" id="dict-ord-no" placeholder="订单号，如 100097593" style="width:160px;">
              <input type="text" class="in cfg-inp" id="dict-ord-desc" placeholder="订单描述（选填）" style="flex:1;min-width:180px;">
              <select class="sel cfg-inp" id="dict-ord-proj" style="width:150px;"></select>
              <button type="button" class="btn btn-sm" id="dict-ord-add">添加订单</button>
            </div>` : ""}
        </div>
      </div>

      <!-- Section 2: 数据安全与热备份 -->
      <div class="pn">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:14px;">
          <div>
            <h3 style="margin:0;">② 数据安全与热备份</h3>
            <p class="page-sub">配置异地备份路径、历史保留天数、PO 到货自动锁库开关及查看热备份快照</p>
          </div>
          ${admin ? `<button type="button" class="btn btn-sm btn-tonal" id="cfg-save">保存备份与锁库策略</button>` : ""}
        </div>

        <div class="form-grid" style="margin-bottom:12px;">
          <label class="field">
            <span>异地双备路径 (secondary_backup_dir，选填)</span>
            <input type="text" id="cfg-sec-dir" value="${esc(cfg.secondary_backup_dir || "")}" placeholder="如 D:\\PMCS_Backups" ${admin ? "" : "disabled"}>
          </label>
          <label class="field">
            <span>历史备份保留天数 (backup_keep_days)</span>
            <input type="number" min="3" id="cfg-keep-days" value="${Number(cfg.backup_keep_days || 30)}" ${admin ? "" : "disabled"}>
          </label>
          <label class="field">
            <span>数据源过期预警阈值 (小时)</span>
            <input type="number" min="1" max="720" id="cfg-stale-hours" value="${Number(cfg.sync_stale_alert_hours || 24)}" ${admin ? "" : "disabled"}>
          </label>
        </div>

        <label class="check" style="margin-bottom:10px;">
          <input type="checkbox" id="cfg-auto-lock" ${cfg.auto_lock_po_arrival !== false ? "checked" : ""} ${admin ? "" : "disabled"}>
          <span><b>采购清单到货自动锁库</b>（同步采购在途后，若到货释放自动按优先级锁定对应项目预留）</span>
        </label>
        <label class="check" style="margin-bottom:16px;">
          <input type="checkbox" id="cfg-step-archive" ${cfg.rpa_step_archive !== false ? "checked" : ""} ${admin ? "" : "disabled"}>
          <span><b>SAP 提单逐步截图存档</b>（每次提单按步骤保存截图至 <code>data/rpa_test_archive/</code>，正式上线大批量提单时可关闭以减少磁盘写入）</span>
        </label>

        ${admin ? `
        <div class="cfg-box" style="margin-bottom:14px;">
          <div class="cfg-box-title">
            <span>独立 SAP 助手同步密钥 (rpa_sync_key)</span>
            <span class="muted" style="font-size:11.5px;">仅管理员可见，供本机或局域网「PMCS SAP 自动领料助手」配对使用</span>
          </div>
          <div class="cfg-add-row">
            <input type="password" class="in cfg-inp" id="cfg-rpa-sync-key" value="${esc(cfg.rpa_sync_key || "")}" readonly style="flex:1;font-family:var(--font-mono);font-size:12px;">
            <button type="button" class="btn btn-sm" id="cfg-toggle-sync-key">显示</button>
            <button type="button" class="btn btn-sm btn-tonal" id="cfg-copy-sync-key">复制密钥</button>
          </div>
        </div>` : ""}

        <div class="cfg-box">
          <div class="cfg-box-title">
            <span>历史在线热备份记录</span>
            <span class="muted" style="font-size:11.5px;">共 <b id="bk-cnt">${backups.length}</b> 份快照</span>
          </div>
          <div class="bui-meter" style="margin-bottom:10px;">
            <div class="bui-meter-label">
              <span>快照留存容量（保留上限 ${Math.max(3, Number(cfg.backup_keep_days || 30))} 天）</span>
              <span class="num" id="bk-meter-pct">${Math.min(100, Math.round((backups.length / Math.max(3, Number(cfg.backup_keep_days || 30))) * 100))}%</span>
            </div>
            <div class="bui-meter-rail">
              <div class="bui-meter-fill tone-accent" id="bk-meter-fill" data-bk-meter="${Math.min(100, Math.round((backups.length / Math.max(3, Number(cfg.backup_keep_days || 30))) * 100))}" style="width:0%;"></div>
            </div>
          </div>
          <div style="overflow-x:auto;">
            <table class="cfg-tbl">
              <thead>
                <tr>
                  <th>备份文件名</th>
                  <th>生成时间</th>
                  <th style="text-align:right;">文件大小</th>
                </tr>
              </thead>
              <tbody id="bk-tbody">
                ${backups.length
                  ? backups
                      .map(
                        (b) => `
                    <tr>
                      <td style="font-family:var(--font-mono);font-size:12.5px;">${esc(b.name)}</td>
                      <td class="muted">${esc(b.created_at || "-")}</td>
                      <td style="text-align:right;" class="num">${Number(b.size_kb || 0) >= 1024 ? `${(Number(b.size_kb) / 1024).toFixed(2)} MB` : `${fmt(b.size_kb)} KB`}</td>
                    </tr>`
                      )
                      .join("")
                  : `<tr><td colspan="3" class="muted" style="text-align:center;padding:24px;">暂无历史备份文件</td></tr>`}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    `;

    const renderDict = () => {
      $("#dict-proj-cnt").textContent = String(projects.length);
      $("#dict-proj-tags").innerHTML = projects.length
        ? projects
            .map(
              (p, i) => `
            <span class="cfg-tag">
              <span>${esc(p)}</span>
              ${admin ? `<button type="button" class="cfg-tag-del" data-rm-proj="${i}" title="移除项目">&times;</button>` : ""}
            </span>`
            )
            .join("")
        : `<span class="muted" style="font-size:12px;">暂无项目</span>`;

      $("#dict-plant-cnt").textContent = String(plants.length);
      $("#dict-plant-tags").innerHTML = plants.length
        ? plants
            .map(
              (pl, i) => `
            <span class="cfg-tag ${pl === defPlant ? "is-default" : ""}">
              <span>${esc(pl)}</span>
              ${pl === defPlant ? `<span class="muted" style="font-size:11px;">默认</span>` : ""}
              ${admin && plants.length > 1 ? `<button type="button" class="cfg-tag-del" data-rm-plant="${i}" title="移除工厂">&times;</button>` : ""}
            </span>`
            )
            .join("")
        : `<span class="muted" style="font-size:12px;">暂无工厂</span>`;

      const defSel = $("#cfg-def-plant");
      if (defSel) {
        defSel.innerHTML = plants
          .map((pl) => `<option value="${esc(pl)}" ${pl === defPlant ? "selected" : ""}>${esc(pl)}</option>`)
          .join("");
        defSel.value = defPlant;
      }

      const ordProjSel = $("#dict-ord-proj");
      if (ordProjSel) {
        ordProjSel.innerHTML =
          `<option value="">（不限项目）</option>` +
          projects.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("");
      }

      $("#dict-orders-tbody").innerHTML = orders.length
        ? orders
            .map(
              (o, i) => `
            <tr>
              <td style="font-family:var(--font-mono);font-weight:600;">${esc(o.order_no)}</td>
              <td>${esc(o.desc || "-")}</td>
              <td>${o.project_code ? Chip(o.project_code, "neutral", "caption") : `<span class="muted">-</span>`}</td>
              ${admin ? `<td style="text-align:right;"><button type="button" class="btn btn-xs btn-ghost btn-ghost-danger" data-rm-ord="${i}">移除</button></td>` : ""}
            </tr>`
            )
            .join("")
        : `<tr><td colspan="${admin ? 4 : 3}" class="muted" style="text-align:center;padding:18px;">暂无常用订单</td></tr>`;

      if (admin) {
        $$("[data-rm-proj]").forEach((b) => {
          b.onclick = () => {
            projects.splice(Number(b.dataset.rmProj), 1);
            renderDict();
          };
        });
        $$("[data-rm-plant]").forEach((b) => {
          b.onclick = () => {
            const idx = Number(b.dataset.rmPlant);
            if (plants.length <= 1) return;
            plants.splice(idx, 1);
            if (!plants.includes(defPlant)) defPlant = plants[0];
            renderDict();
          };
        });
        $$("[data-rm-ord]").forEach((b) => {
          b.onclick = () => {
            orders.splice(Number(b.dataset.rmOrd), 1);
            renderDict();
          };
        });
      }
    };

    const syncBackupMeter = () => {
      const bkFill = $("#bk-meter-fill");
      if (bkFill) {
        const pct = bkFill.dataset.bkMeter || "0";
        if (PMCS.motion?.prefersReducedMotion?.()) {
          bkFill.style.width = `${pct}%`;
        } else {
          requestAnimationFrame(() => {
            if (bkFill.isConnected) bkFill.style.width = `${pct}%`;
          });
        }
      }
      if (PMCS.motion?.countUp) {
        const bkCntEl = $("#bk-cnt");
        if (bkCntEl && backups.length > 0) PMCS.motion.countUp(bkCntEl, backups.length, { duration: 320 });
      }
    };

    renderDict();
    if (PMCS.ui?.enhanceCheckboxes) PMCS.ui.enhanceCheckboxes(mn);
    syncBackupMeter();

    if (admin) {
      $("#cfg-def-plant").onchange = (e) => {
        defPlant = e.target.value;
        renderDict();
      };

      $("#dict-proj-add").onclick = () => {
        const v = $("#dict-proj-inp").value.trim();
        if (!v) return;
        if (!projects.includes(v)) projects.push(v);
        $("#dict-proj-inp").value = "";
        renderDict();
      };

      $("#dict-plant-add").onclick = () => {
        const v = $("#dict-plant-inp").value.trim();
        if (!v) return;
        if (!plants.includes(v)) plants.push(v);
        $("#dict-plant-inp").value = "";
        renderDict();
      };

      $("#dict-ord-add").onclick = () => {
        const ono = $("#dict-ord-no").value.trim();
        if (!ono) {
          toast("请填写订单号", "error");
          return;
        }
        const desc = $("#dict-ord-desc").value.trim();
        const project_code = $("#dict-ord-proj").value.trim();
        const exist = orders.find((x) => x.order_no === ono);
        if (exist) {
          exist.desc = desc;
          exist.project_code = project_code;
        } else {
          orders.push({ order_no: ono, desc, project_code });
        }
        $("#dict-ord-no").value = "";
        $("#dict-ord-desc").value = "";
        renderDict();
      };

      // Section 1 Save: 领料基础字典
      $("#dict-save").onclick = async () => {
        if (!plants.length) {
          toast("至少保留一个工厂代码", "error");
          return;
        }
        const selectedDefaultPlant = $("#cfg-def-plant").value || plants[0];
        try {
          const r = await api("/api/config", {
            method: "PUT",
            body: {
              picking_projects: projects,
              plants,
              default_plant: selectedDefaultPlant,
              picking_orders: orders,
            },
          });
          const savedCfg = r.config || {};
          if (Array.isArray(savedCfg.picking_projects)) state.projects = savedCfg.picking_projects;
          state.sapDefaults = Object.assign({}, state.sapDefaults, {
            default_plant: savedCfg.default_plant || selectedDefaultPlant,
            plants: savedCfg.plants || plants,
            picking_projects: savedCfg.picking_projects || projects,
            picking_orders: savedCfg.picking_orders || orders,
          });
          toast("领料基础字典已保存", "ok");
        } catch (e) {
          toast(e.message, "error");
        }
      };

      const toggleKeyBtn = $("#cfg-toggle-sync-key");
      if (toggleKeyBtn) {
        toggleKeyBtn.onclick = () => {
          const inp = $("#cfg-rpa-sync-key");
          if (!inp) return;
          const isPwd = inp.type === "password";
          inp.type = isPwd ? "text" : "password";
          toggleKeyBtn.textContent = isPwd ? "隐藏" : "显示";
        };
      }

      const copyKeyBtn = $("#cfg-copy-sync-key");
      if (copyKeyBtn) {
        copyKeyBtn.onclick = async () => {
          const val = ($("#cfg-rpa-sync-key")?.value || "").trim();
          if (!val) { toast("当前未配置同步密钥", "warn"); return; }
          try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
              await navigator.clipboard.writeText(val);
            } else {
              const ta = document.createElement("textarea");
              ta.value = val;
              ta.style.position = "fixed";
              ta.style.opacity = "0";
              document.body.appendChild(ta);
              ta.select();
              document.execCommand("copy");
              document.body.removeChild(ta);
            }
            toast("已复制 SAP 助手同步密钥", "ok");
          } catch {
            toast("复制失败，请先点击「显示」后手动复制", "warn");
          }
        };
      }

      // Section 2 Save: ONLY reads & submits backup, lock, stale alert & step archive policies
      $("#cfg-save").onclick = async () => {
        const body = {
          secondary_backup_dir: $("#cfg-sec-dir").value.trim(),
          backup_keep_days: Math.max(3, Number($("#cfg-keep-days").value || 30)),
          sync_stale_alert_hours: Math.max(1, Math.min(720, Number($("#cfg-stale-hours")?.value || 24))),
          auto_lock_po_arrival: $("#cfg-auto-lock").checked,
          rpa_step_archive: $("#cfg-step-archive") ? $("#cfg-step-archive").checked : true,
        };
        try {
          await api("/api/config", { method: "PUT", body });
          toast("数据安全与热备份配置已保存", "ok");
        } catch (e) {
          toast(e.message, "error");
        }
      };

      $("#bk-run").onclick = () =>
        withButtonLock($("#bk-run"), async () => {
          const bkFillEl = $("#bk-meter-fill");
          const bkPctEl = $("#bk-meter-pct");
          if (bkFillEl) {
            bkFillEl.className = "bui-meter-fill tone-accent";
            bkFillEl.style.width = "65%";
          }
          if (bkPctEl) bkPctEl.textContent = "备份中…";
          try {
            const r = await api("/api/backup/run", { method: "POST" });
            if (bkFillEl) {
              bkFillEl.className = "bui-meter-fill tone-success";
              bkFillEl.style.width = "100%";
            }
            if (bkPctEl) bkPctEl.textContent = "100%";
            toast(`热备份完成：${r.backup?.name || "成功"}`, "ok");
            backup();
          } catch (e) {
            if (bkFillEl) {
              bkFillEl.className = "bui-meter-fill tone-error";
              bkFillEl.style.width = `${bkFillEl.dataset.bkMeter || 0}%`;
            }
            toast(e.message, "error");
          }
        }, "备份中…");
    }
  }

  PMCS.views = Object.assign(PMCS.views || {}, {
    sync,
    users,
    backup,
  });
})();

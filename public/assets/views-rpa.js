(() => {
  const PMCS = (window.PMCS = window.PMCS || {});
  const { $, $$, esc, fmt, api, toast, isAdmin, setCrumbs, state, ICONS } = PMCS;
  const {
    Chip,
    HelpTip,
    CellStack,
    CellTrunc,
    openRowActionMenu,
    mountDataTable,
    mountTabs,
    openModal,
    closeModal,
    openDrawer,
    closeDrawer,
    openConfirmModal,
    fillSapSystemSelects,
  } = PMCS.ui;

  let _rpaTimer = null;
  let _rpaAuto = true;
  let _rpaActiveTab = "queue";
  let _rpaStatusFilter = "ALL";
  let _rpaLogsCollapsed = false;
  let _rpaLastLogSig = "";
  let _rpaLastData = null;
  let _rpaLastQueueSig = "";
  let _rpaDt = null;
  let _rpaFetching = false;

  function stopRpaMonitorTimer() {
    if (_rpaTimer) {
      clearInterval(_rpaTimer);
      _rpaTimer = null;
    }
  }

  function mapRpaQueueChip(r) {
    const st = r.status || "";
    const appSt = r.sap_approval_status || r.approval_status || "";
    if (st === "RUNNING") return Chip("执行中", "blue", "caption");
    if (st === "QUEUED" || st === "PENDING") {
      return Chip(r.queue_pos ? `排队 #${r.queue_pos}` : "排队中", "sky", "caption");
    }
    if (st === "FAILED") return Chip("失败", "red", "caption");
    if (appSt === "批准" || r.sap_pdf_path) return Chip("已批准", "lime", "caption");
    if (appSt === "拒绝") return Chip("已拒绝", "red", "caption");
    if (st === "WAIT_APPROVAL" || st === "SUCCESS") return Chip("待审批", "amber", "caption");
    return Chip(st || "-", "neutral", "caption");
  }

  function mapApprovalChip(r) {
    const ast = r.sap_approval_status || r.approval_status || "";
    if (!ast) return `<span class="muted">未提报</span>`;
    if (ast === "批准") return Chip("批准", "lime", "caption");
    if (ast === "拒绝") return Chip("拒绝", "red", "caption");
    if (ast.includes("待补") || ast.includes("待打印")) return Chip(ast, "blue", "caption");
    if (ast.includes("失败")) return Chip(ast, "red", "caption");
    return Chip(ast, "amber", "caption");
  }

  function filterQueueItems(items) {
    const list = Array.isArray(items) ? items : [];
    const f = _rpaStatusFilter || "ALL";
    if (f === "ALL") return list;
    return list.filter((r) => {
      const st = r.status || "";
      const appSt = r.sap_approval_status || r.approval_status || "";
      if (f === "QUEUED") return st === "QUEUED" || st === "PENDING";
      if (f === "RUNNING") return st === "RUNNING";
      if (f === "FAILED") return st === "FAILED";
      if (f === "APPROVED") return appSt === "批准" || !!r.sap_pdf_path;
      if (f === "WAIT_APPROVAL") {
        return (st === "WAIT_APPROVAL" || st === "SUCCESS") && appSt !== "批准" && appSt !== "拒绝" && !r.sap_pdf_path;
      }
      return st === f;
    });
  }

  function openScreenshotModal(taskId, permitNo) {
    const src = `/api/rpa/tasks/${encodeURIComponent(taskId)}/screenshot?t=${Date.now()}`;
    openModal({
      title: `SAP 失败现场截图 · ${permitNo || taskId}`,
      size: "wide",
      body: `
        <div style="text-align:center;background:var(--color-background-secondary-default);border:1px solid var(--color-separator-border);border-radius:var(--radius-xl);padding:10px;">
          <img id="rm-shot-modal-img" alt="SAP 失败现场截图" style="max-width:100%;max-height:66vh;border-radius:var(--radius-lg);">
          <div class="muted hidden" style="padding:36px;">暂无可显示的现场截图</div>
        </div>`,
      footer: `<button type="button" class="btn btn-primary" id="rm-shot-close">关闭</button>`,
    });
    const imgEl = $("#rm-shot-modal-img");
    if (imgEl && PMCS.loadAuthedImg) PMCS.loadAuthedImg(imgEl, src);
    const closeBtn = $("#rm-shot-close");
    if (closeBtn) closeBtn.onclick = closeModal;
  }

  function renderBanner(data) {
    const banner = $("#rm-live-banner");
    if (!banner || !data) return;
    const rt = data.runtime || {};
    const robot = data.robot || {};
    const robotUrl = robot.robot_url || "http://127.0.0.1:8010";
    const pct = rt.step_total ? Math.min(100, Math.max(8, Math.round(((rt.step_index || 0) / rt.step_total) * 100))) : 0;

    const engineBadge = rt.running
      ? `${Chip("SAP 自动执行中", "blue", "bold")} <b style="font-size:13.5px;">${esc(rt.current_target || rt.current_stage || "执行任务")}</b> <span class="muted">${esc(rt.current_step || "")}</span>`
      : `${Chip("引擎空闲待命", "neutral", "bold")} <span class="muted">${esc(rt.last_result || "等待提单或定时轮询")}</span>`;

    const robotBadge = robot.online
      ? `${Chip("8010 机器人在线", "lime", "bold")} <span class="muted" style="font-size:12.5px;">${esc(robot.machine || "本机")}${robot.active_profile ? ` · 方案：${esc(robot.active_profile)}` : ""}</span> <a class="btn btn-xs" href="${esc(robotUrl)}" target="_blank" rel="noopener">打开 8010 助手 ↗</a>`
      : `${Chip("8010 机器人离线", "neutral", "bold")} <span class="muted" style="font-size:12px;">如需独立桌面协同，可启动 8010 助手</span> <a class="btn btn-xs btn-ghost" href="${esc(robotUrl)}" target="_blank" rel="noopener">尝试访问 :8010 ↗</a>`;

    if (!banner.querySelector("[data-rm-banner-root]")) {
      banner.innerHTML = `
        <div data-rm-banner-root>
          <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
            <div data-rm-engine style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0;"></div>
            <div data-rm-robot style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;"></div>
          </div>
          <div data-rm-meter-wrap style="margin-top:10px;" class="${rt.running ? "" : "hidden"}">
            <div class="bui-meter-rail">
              <div class="bui-meter-fill tone-accent" data-rm-meter-fill style="width:${rt.running ? pct : 0}%;"></div>
            </div>
          </div>
        </div>`;
    }

    const stopBtn = $("#rm-stop");
    if (stopBtn) {
      stopBtn.classList.toggle("btn-danger", !!rt.running);
      stopBtn.classList.toggle("btn-danger-outline", !rt.running);
    }
    const engineSlot = banner.querySelector("[data-rm-engine]");
    const robotSlot = banner.querySelector("[data-rm-robot]");
    const meterWrap = banner.querySelector("[data-rm-meter-wrap]");
    const meterFill = banner.querySelector("[data-rm-meter-fill]");

    if (engineSlot && engineSlot.dataset.sig !== engineBadge) {
      engineSlot.dataset.sig = engineBadge;
      engineSlot.innerHTML = engineBadge;
    }
    if (robotSlot && robotSlot.dataset.sig !== robotBadge) {
      robotSlot.dataset.sig = robotBadge;
      robotSlot.innerHTML = robotBadge;
    }

    if (meterWrap && meterFill) {
      if (rt.running) {
        const wasHidden = meterWrap.classList.contains("hidden");
        const targetWidth = `${pct}%`;
        if (wasHidden) {
          meterWrap.classList.remove("hidden");
          if (PMCS.motion?.prefersReducedMotion?.()) {
            meterFill.style.width = targetWidth;
          } else {
            meterFill.style.width = "0%";
            requestAnimationFrame(() => {
              if (meterFill.isConnected) meterFill.style.width = targetWidth;
            });
          }
        } else if (meterFill.style.width !== targetWidth) {
          meterFill.style.width = targetWidth;
        }
      } else {
        meterWrap.classList.add("hidden");
        if (meterFill.style.width !== "0%") meterFill.style.width = "0%";
      }
    }
  }

  function updateRpaKpi(el, rawVal) {
    if (!el) return;
    const num = Number(rawVal) || 0;
    if (el.dataset.prevVal === String(num)) return;
    if (PMCS.motion && typeof PMCS.motion.countUp === "function") {
      PMCS.motion.countUp(el, num, { duration: 320 });
    } else {
      el.dataset.prevVal = String(num);
      el.textContent = String(num);
    }
  }

  function renderKpis(summary) {
    const sm = summary || {};
    updateRpaKpi($("#rm-kpi-queued"), sm.queued || 0);
    updateRpaKpi($("#rm-kpi-running"), sm.running || 0);
    updateRpaKpi($("#rm-kpi-wait"), sm.wait_approval || 0);
    updateRpaKpi($("#rm-kpi-pdf"), sm.approved_pdf || 0);
    updateRpaKpi($("#rm-kpi-failed"), sm.failed || 0);
    const fsEl = $("#rm-kpi-failed-sub");
    if (fsEl) {
      const nextSub = sm.rejected ? `含已拒绝 ${sm.rejected} 单 · 支持现场截图` : "支持失败现场截图与重试";
      if (fsEl.textContent !== nextSub) fsEl.textContent = nextSub;
    }
  }

  function renderLogs(logs) {
    const list = Array.isArray(logs) ? logs : [];
    const cntEl = $("#rm-log-cnt");
    if (cntEl) cntEl.textContent = `${list.length} 条`;
    const box = $("#rm-log-box");
    if (!box) return;

    const sig = list.length ? `${list.length}:${list[list.length - 1].ts}:${list[list.length - 1].msg}` : "empty";
    if (sig === _rpaLastLogSig) return;
    _rpaLastLogSig = sig;

    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 36;
    box.innerHTML = list.length
      ? list
          .map((l) => {
            const ts = esc((l.ts || "").slice(11) || l.ts || "");
            const lvl = l.level === "ERROR" ? "color:#fca5a5;" : "color:#e2e8f0;";
            const tgt = l.target ? `<span style="color:#60a5fa;">[${esc(l.target)}]</span> ` : "";
            return `<div style="${lvl}"><span style="color:#64748b;">[${ts}]</span> ${tgt}${esc(l.msg)}</div>`;
          })
          .join("")
      : `<div style="color:#64748b;">暂无实时执行日志。触发提单队列或审批轮询后，将在此实时输出执行轨迹。</div>`;

    if (nearBottom) {
      box.scrollTop = box.scrollHeight;
    }
  }

  function renderQueueTab(data, { forceTable = false, resetPage = false } = {}) {
    renderKpis(data.summary);
    const items = filterQueueItems(data.items);
    if (_rpaDt) {
      let sig = "";
      try {
        sig = `${_rpaStatusFilter}|${JSON.stringify(items)}`;
      } catch (_) {
        sig = String(Date.now());
      }
      if (forceTable || sig !== _rpaLastQueueSig) {
        _rpaLastQueueSig = sig;
        _rpaDt.setRows(items, { preserveState: !resetPage });
      }
    }
    renderLogs(data.logs);
  }

  async function refreshStatusSnapshot({ silent = false } = {}) {
    if (!_rpaFetching && document.getElementById("rm-live-banner")) {
      _rpaFetching = true;
      try {
        const data = await api("/api/rpa/status");
        if (!document.getElementById("rm-live-banner")) return;
        _rpaLastData = data;
        renderBanner(data);
        if (_rpaActiveTab === "queue") {
          renderQueueTab(data);
        }
      } catch (err) {
        if (!silent) toast(err.message || "获取 RPA 状态失败", "error");
      } finally {
        _rpaFetching = false;
      }
    }
  }

  async function loadProfilesTab() {
    const wrap = $("#rm-tab-profiles");
    if (!wrap) return;
    const admin = isAdmin();
    try {
      const res = await api("/api/rpa/profiles");
      const active = res.active_profile || "";
      const profiles = res.profiles || {};
      const stepLabels = res.step_labels || {};
      const names = Object.keys(profiles);
      const cur = profiles[active] || {};
      const pts = cur.points || {};
      const ptKeys = Object.keys(pts);
      const ws = cur.window_size || [0, 0];

      wrap.innerHTML = `
        <div class="pn" style="margin-bottom:14px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
              <span style="font-weight:600;font-size:13.5px;">当前点位方案</span>
              <select class="sel" id="rm-prof-sel" style="width:240px;" ${admin ? "" : "disabled"}>
                ${names.length
                  ? names.map((n) => `<option value="${esc(n)}" ${n === active ? "selected" : ""}>${esc(n)}（${esc(profiles[n].sap_system || "SAP")}）</option>`).join("")
                  : `<option value="">暂无方案</option>`}
              </select>
              ${admin ? `
                <button type="button" class="btn btn-sm btn-primary" id="rm-prof-new">+ 新建方案</button>
                <button type="button" class="btn btn-sm btn-danger-outline" id="rm-prof-del" ${names.length <= 1 ? "disabled" : ""}>删除方案</button>
              ` : `<span class="muted" style="font-size:12px;">仅管理员可切换或修改方案</span>`}
            </div>
            <div class="muted" style="font-size:12.5px;">
              系统：<b>${esc(cur.sap_system || "-")}</b> · 事务码：<code>${esc(cur.tcode || "ZMMD001")}</code> · 窗口参考：${ws[0] ? `${ws[0]}×${ws[1]}` : "未标定"} · 已标定 ${ptKeys.length} 步
            </div>
          </div>
        </div>
        <div class="tbl-shell">
          <div class="tbl-in">
            <table class="tbl bui-table">
              <thead>
                <tr>
                  <th>步骤名称</th>
                  <th>OCR 识别文字</th>
                  <th>相对坐标 / 窗口比例</th>
                  <th>更新时间</th>
                  ${admin ? `<th class="ops">操作</th>` : ""}
                </tr>
              </thead>
              <tbody id="rm-pts-tbody">
                ${ptKeys.length
                  ? ptKeys
                      .map((sk) => {
                        const pt = pts[sk] || {};
                        const label = pt.label || stepLabels[sk] || sk;
                        const pctX = ((Number(pt.rx_pct) || 0) * 100).toFixed(1);
                        const pctY = ((Number(pt.ry_pct) || 0) * 100).toFixed(1);
                        return `
                          <tr>
                            <td><b>${esc(label)}</b> <span class="code-des">(${esc(sk)})</span></td>
                            <td>${pt.ocr_text ? Chip(pt.ocr_text, "blue", "caption") : `<span class="muted">—</span>`}</td>
                            <td class="num" style="font-family:var(--font-mono);font-size:12.5px;">(${fmt(pt.rx)}, ${fmt(pt.ry)}) · ${pctX}%, ${pctY}%</td>
                            <td class="muted">${esc((pt.updated_at || "").slice(0, 16) || "-")}</td>
                            ${admin ? `<td class="ops"><button type="button" class="btn btn-xs" data-rm-del-pt="${esc(sk)}">清除重标</button></td>` : ""}
                          </tr>`;
                      })
                      .join("")
                  : `<tr><td colspan="${admin ? 5 : 4}" style="text-align:center;padding:30px;" class="muted">当前方案尚未记录点位。执行 SAP 任务或开启悬停引导标定后会自动记录。</td></tr>`}
              </tbody>
            </table>
          </div>
        </div>`;

      const sel = $("#rm-prof-sel");
      if (sel && admin) {
        sel.onchange = async () => {
          try {
            await api("/api/rpa/profiles/activate", { method: "POST", body: { name: sel.value } });
            toast(`已切换点位方案：${sel.value}`, "ok");
            await loadProfilesTab();
            refreshStatusSnapshot({ silent: true });
          } catch (e) {
            toast(e.message, "error");
          }
        };
      }

      const newBtn = $("#rm-prof-new");
      if (newBtn && admin) {
        newBtn.onclick = () => {
          openModal({
            title: "新建点位与 OCR 方案",
            size: "md",
            body: `
              <div class="form-grid">
                <label class="field"><span>方案名称 <b>*</b></span><input type="text" id="np-name" placeholder="例如：3300生产_1080P"></label>
                <label class="field"><span>SAP 系统</span><select id="np-sys"></select></label>
                <label class="field"><span>领料事务码</span><input type="text" id="np-tcode" value="ZMMD001"></label>
                <label class="field"><span>备注说明</span><input type="text" id="np-desc" placeholder="可选"></label>
              </div>
              <label class="check" style="margin-top:4px;"><input type="checkbox" id="np-act" checked> 创建后立即启用该方案</label>`,
            footer: `
              <button type="button" class="btn" id="np-cancel">取消</button>
              <button type="button" class="btn btn-primary" id="np-save">创建方案</button>`,
          });
          fillSapSystemSelects();
          if (PMCS.ui?.enhanceCheckboxes) PMCS.ui.enhanceCheckboxes($("#modal-root"));
          $("#np-cancel").onclick = closeModal;
          $("#np-save").onclick = async () => {
            const name = $("#np-name").value.trim();
            if (!name) {
              toast("请输入方案名称", "error");
              $("#np-name").focus();
              return;
            }
            try {
              await api("/api/rpa/profiles", {
                method: "POST",
                body: {
                  name,
                  sap_system: $("#np-sys").value.trim(),
                  tcode: $("#np-tcode").value.trim() || "ZMMD001",
                  desc: $("#np-desc").value.trim(),
                  activate: $("#np-act").checked,
                },
              });
              closeModal();
              toast("方案创建成功", "ok");
              await loadProfilesTab();
            } catch (e) {
              toast(e.message, "error");
            }
          };
        };
      }

      const delBtn = $("#rm-prof-del");
      if (delBtn && admin) {
        delBtn.onclick = async () => {
          const name = $("#rm-prof-sel")?.value;
          if (!name) return;
          const ok = await openConfirmModal({
            title: "删除点位方案",
            message: `确定删除点位方案「${name}」吗？`,
            detail: "删除后该方案下已标定的坐标点位将一并清除且不可恢复。",
            confirmText: "确认删除",
            tone: "danger",
          });
          if (!ok) return;
          try {
            await api(`/api/rpa/profiles/${encodeURIComponent(name)}`, { method: "DELETE" });
            toast("方案已删除", "ok");
            await loadProfilesTab();
          } catch (e) {
            toast(e.message, "error");
          }
        };
      }

      if (admin) {
        $$( "[data-rm-del-pt]", wrap).forEach((btn) => {
          btn.onclick = async () => {
            const stepKey = btn.dataset.rmDelPt;
            const profName = $("#rm-prof-sel")?.value || active;
            try {
              await api(`/api/rpa/profiles/${encodeURIComponent(profName)}/points/${encodeURIComponent(stepKey)}`, {
                method: "DELETE",
              });
              toast("已清除该点位，下次执行将重新识别或引导标定", "ok");
              await loadProfilesTab();
            } catch (e) {
              toast(e.message, "error");
            }
          };
        });
      }
    } catch (e) {
      wrap.innerHTML = `<div class="pn" style="color:var(--color-text-error-primary);">点位方案加载失败：${esc(e.message)}</div>`;
    }
  }

  async function loadSettingsTab() {
    const wrap = $("#rm-tab-settings");
    if (!wrap || !isAdmin()) return;
    try {
      const res = await api("/api/config");
      const cfg = res.config || {};
      wrap.innerHTML = `
        <div class="pn">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:14px;flex-wrap:wrap;">
            <div>
              <h3 style="margin:0;">SAP RPA 自动执行参数</h3>
              <p class="page-sub">统一管理 SAP 领料建单、3 秒悬停引导标定与后台审批轮询账号</p>
            </div>
            <button type="button" class="btn btn-primary" id="rm-cfg-save">保存 RPA 参数</button>
          </div>
          <div class="form-grid">
            <label class="field">
              <span>SAP 系统连接（与 SAP Logon 列表同步）</span>
              <select id="rm-cfg-sys"></select>
            </label>
            <label class="field">
              <span>SAP 领料事务码</span>
              <input type="text" id="rm-cfg-tcode" value="${esc(cfg.rpa_tcode || "ZMMD001")}">
            </label>
            <label class="field">
              <span>审批与 PDF 轮询间隔（分钟）</span>
              <input type="number" min="2" id="rm-cfg-poll-min" value="${Number(cfg.rpa_poll_interval_min || 15)}">
            </label>
            <label class="field">
              <span>公共轮询 SAP 账号（用于批量查询审批状态）</span>
              <input type="text" id="rm-cfg-poll-user" value="${esc(cfg.rpa_poll_sap_username || "")}" placeholder="留空则回退至管理员 SAP 账号">
            </label>
            <label class="field full">
              <span>公共轮询 SAP 密码（${cfg.has_rpa_poll_pwd ? "已加密存储，留空保持不变" : "未设置，建议填写"}）</span>
              <input type="password" id="rm-cfg-poll-pwd" placeholder="${cfg.has_rpa_poll_pwd ? "••••••••（留空不修改）" : "输入公共轮询账号密码"}" autocomplete="new-password">
            </label>
          </div>
          <div style="display:flex;gap:24px;flex-wrap:wrap;margin-top:8px;padding-top:12px;border-top:1px solid var(--color-separator-border);">
            <label class="check">
              <input type="checkbox" id="rm-cfg-enabled" ${cfg.rpa_enabled ? "checked" : ""}>
              <span><b>启用主平台自动执行 SAP RPA</b>（提交领料单后自动唤醒建单并定时轮询 PDF）</span>
            </label>
            <label class="check">
              <input type="checkbox" id="rm-cfg-teach" ${cfg.rpa_guided_teach !== false ? "checked" : ""}>
              <span><b>开启悬浮窗 3 秒悬停引导标定</b>（OCR 未识别按钮时引导人工学习坐标）</span>
            </label>
          </div>
        </div>`;

      await fillSapSystemSelects();
      if (PMCS.ui?.enhanceCheckboxes) PMCS.ui.enhanceCheckboxes(wrap);
      const sysSel = $("#rm-cfg-sys");
      if (sysSel && cfg.rpa_sap_system) {
        const hasOpt = Array.from(sysSel.options).some((o) => o.value === cfg.rpa_sap_system);
        if (!hasOpt) {
          const opt = document.createElement("option");
          opt.value = cfg.rpa_sap_system;
          opt.textContent = `${cfg.rpa_sap_system}（当前配置）`;
          sysSel.appendChild(opt);
        }
        sysSel.value = cfg.rpa_sap_system;
      }

      $("#rm-cfg-save").onclick = async () => {
        const body = {
          rpa_enabled: $("#rm-cfg-enabled").checked,
          rpa_guided_teach: $("#rm-cfg-teach").checked,
          rpa_sap_system: $("#rm-cfg-sys").value,
          rpa_tcode: $("#rm-cfg-tcode").value.trim() || "ZMMD001",
          rpa_poll_interval_min: Math.max(2, Number($("#rm-cfg-poll-min").value || 15)),
          rpa_poll_sap_username: $("#rm-cfg-poll-user").value.trim(),
        };
        const pwd = $("#rm-cfg-poll-pwd").value;
        if (pwd) body.rpa_poll_sap_password = pwd;
        try {
          await api("/api/config", { method: "PUT", body });
          toast("RPA 执行参数已保存", "ok");
          await loadSettingsTab();
        } catch (e) {
          toast(e.message, "error");
        }
      };
    } catch (e) {
      wrap.innerHTML = `<div class="pn" style="color:var(--color-text-error-primary);">参数加载失败：${esc(e.message)}</div>`;
    }
  }

  async function rpaMonitor() {
    stopRpaMonitorTimer();
    setCrumbs("SAP 自动监控", "监控协同");
    _rpaLastLogSig = "";
    _rpaLastQueueSig = "";
    const admin = isAdmin();
    const mn = $("#main");

    mn.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title"><span class="page-title-row">SAP 自动监控 ${HelpTip("监控计划外领料队列、独立助手心跳、OCR 点位方案与 RPA 参数；点击流程单号查看完整步骤、报错原文与现场截图")}</span></h1>
        </div>
        <div class="page-actions">
          <label class="btn btn-sm check" style="gap:6px;">
            <input type="checkbox" id="rm-auto-chk" ${_rpaAuto ? "checked" : ""}>
            <span>自动刷新</span>
          </label>
          <button type="button" class="btn btn-sm" id="rm-refresh">${ICONS.refresh}<span>刷新</span></button>
          ${admin ? `
            <button type="button" class="btn btn-sm btn-danger-outline rpa-stop-btn" id="rm-stop">紧急停止</button>
            <button type="button" class="btn btn-sm" id="rm-retry-all">失败重试</button>
            <button type="button" class="btn btn-sm" id="rm-run-create">执行待提单</button>
            <button type="button" class="btn btn-sm btn-primary" id="rm-run-poll">核实审批与PDF</button>
          ` : ""}
        </div>
      </div>

      <div class="rpa-banner" id="rm-live-banner">
        <div class="muted">正在连接 RPA 状态中心…</div>
      </div>

      <div id="rm-tabs"></div>

      <div id="rm-tab-queue">
        <div class="kpi-grid">
          <div class="stat-card"><div class="kpi-k">排队待提单</div><div class="kpi-v" id="rm-kpi-queued" data-prev-val="0">0</div></div>
          <div class="stat-card"><div class="kpi-k">正在执行</div><div class="kpi-v" style="color:var(--color-accent-600);" id="rm-kpi-running" data-prev-val="0">0</div></div>
          <div class="stat-card"><div class="kpi-k">已建单·待审批</div><div class="kpi-v" style="color:var(--color-text-warning-primary);" id="rm-kpi-wait" data-prev-val="0">0</div></div>
          <div class="stat-card"><div class="kpi-k">已批准·PDF 就绪</div><div class="kpi-v" style="color:var(--color-text-success-primary);" id="rm-kpi-pdf" data-prev-val="0">0</div></div>
          <div class="stat-card"><div class="kpi-k">失败待处理</div><div class="kpi-v" style="color:var(--color-text-error-primary);" id="rm-kpi-failed" data-prev-val="0">0</div><div class="kpi-s hidden" id="rm-kpi-failed-sub"></div></div>
        </div>

        <div id="rm-queue-dt" style="margin-bottom:14px;"></div>

        <div class="pn">
          <div class="pn-h">
            <span class="pn-t">实时执行日志</span>
            <span class="chip chip-caption chip-neutral" id="rm-log-cnt">0 条</span>
            <button type="button" class="btn btn-xs" id="rm-log-toggle" aria-expanded="${!_rpaLogsCollapsed}">
              <span data-rm-log-lbl>${_rpaLogsCollapsed ? "展开日志" : "收起日志"}</span>
              <span class="chev" style="display:inline-flex;transition:transform 300ms cubic-bezier(0.22, 1, 0.36, 1);transform:rotate(${_rpaLogsCollapsed ? 0 : 180}deg);">${ICONS.chev}</span>
            </button>
          </div>
          <div class="rpa-console ${_rpaLogsCollapsed ? "hidden" : ""}" id="rm-log-box"></div>
        </div>
      </div>

      <div id="rm-tab-profiles" class="hidden"></div>
      <div id="rm-tab-settings" class="hidden"></div>
    `;

    if (PMCS.ui?.enhanceCheckboxes) PMCS.ui.enhanceCheckboxes(mn);

    const tabsDef = [
      { id: "queue", label: "队列监控与实时日志" },
      { id: "profiles", label: "点位与 OCR 方案" },
    ];
    if (admin) tabsDef.push({ id: "settings", label: "RPA 执行参数" });
    if (!tabsDef.some((t) => t.id === _rpaActiveTab)) _rpaActiveTab = "queue";

    const revealTabPanel = (panel) => {
      if (!panel || PMCS.motion?.prefersReducedMotion?.()) return;
      if (PMCS.ui && typeof PMCS.ui.animateTabPanel === "function") {
        PMCS.ui.animateTabPanel(panel);
      } else {
        panel.classList.remove("bui-tab-panel-in");
        void panel.offsetWidth;
        panel.classList.add("bui-tab-panel-in");
      }
    };

    const syncTabVisibility = (id, animate = false) => {
      _rpaActiveTab = id;
      const qPanel = $("#rm-tab-queue");
      const pPanel = $("#rm-tab-profiles");
      const sPanel = $("#rm-tab-settings");
      qPanel?.classList.toggle("hidden", id !== "queue");
      pPanel?.classList.toggle("hidden", id !== "profiles");
      sPanel?.classList.toggle("hidden", id !== "settings");
      if (id === "profiles") {
        if (pPanel && !pPanel.innerHTML.trim()) {
          pPanel.innerHTML = `<div class="pn muted" style="padding:24px;text-align:center;">正在加载点位与 OCR 方案…</div>`;
        }
        if (animate) revealTabPanel(pPanel);
        loadProfilesTab();
      } else if (id === "settings") {
        if (sPanel && !sPanel.innerHTML.trim()) {
          sPanel.innerHTML = `<div class="pn muted" style="padding:24px;text-align:center;">正在加载 RPA 执行参数…</div>`;
        }
        if (animate) revealTabPanel(sPanel);
        loadSettingsTab();
      } else if (id === "queue") {
        if (animate) revealTabPanel(qPanel);
        if (_rpaLastData) renderQueueTab(_rpaLastData);
      }
    };

    mountTabs($("#rm-tabs"), {
      tabs: tabsDef,
      activeId: _rpaActiveTab,
      variant: "underline",
      onChange: (id) => syncTabVisibility(id, true),
    });

    const retrySingleTask = async (taskId) => {
      try {
        await api(`/api/rpa/tasks/${encodeURIComponent(taskId)}/retry`, { method: "POST" });
        toast("任务已重新排队", "ok");
        closeDrawer();
        refreshStatusSnapshot();
      } catch (e) {
        toast(e.message, "error");
      }
    };

    const openRpaTaskDrawer = (r) => {
      const bindOk = r.sap_username && r.has_sap_pwd && r.sap_applicant_id && r.sap_dept_code;
      const shotUrl = r.has_debug_img
        ? `/api/rpa/tasks/${encodeURIComponent(r.task_id)}/screenshot?t=${Date.now()}`
        : "";
      openDrawer({
        title: `RPA 任务 ${r.permit_no || r.task_id}`,
        subtitle: `${r.project_code || "-"} · ${r.applicant_name || "-"} · ${r.item_count || 1} 项`,
        size: "lg",
        body: `
          <div class="dr-kv-grid">
            <div class="dr-kv"><small>流程单号</small><b class="mono">${esc(r.permit_no || "-")}</b></div>
            <div class="dr-kv"><small>创建时间</small><span class="tabular-nums">${esc((r.created_at || "-").slice(0, 19))}</span></div>
            <div class="dr-kv"><small>提料人</small><span>${esc(r.applicant_name || "-")}</span></div>
            <div class="dr-kv"><small>SAP 绑定</small><span class="mono" style="color:${bindOk ? "inherit" : "var(--color-text-error-primary)"};">${bindOk ? `${esc(r.sap_username)} · ID:${esc(r.sap_applicant_id)} · ${esc(r.sap_dept_code)}` : "SAP/人员绑定不全"}</span></div>
            <div class="dr-kv"><small>项目 / 生产订单</small><span>${esc(r.project_code || "-")} · <span class="mono">${esc(r.order_no || "-")}</span></span></div>
            <div class="dr-kv"><small>物料 / 数量</small><span class="mono">${esc(r.design_code || r.sap_code || "-")} × ${fmt(r.req_qty)}</span></div>
            <div class="dr-kv full"><small>物料描述</small><span>${esc(r.material_name || "-")}</span></div>
            <div class="dr-kv"><small>队列状态</small><div>${mapRpaQueueChip(r)}</div></div>
            <div class="dr-kv"><small>SAP 单号 / 审批</small><div class="cell-tags"><span class="code-sap">${esc(r.sap_pick_no || "-")}</span>${mapApprovalChip(r)}</div></div>
            <div class="dr-kv full"><small>执行步骤说明</small><span>${esc(r.step_msg || "-")}</span></div>
          </div>
          ${r.status === "FAILED" && String(r.sap_pick_no || "").trim() ? `<div class="dr-sec-title">防重复建单提醒</div><div class="dr-err-box" style="background:var(--color-status-yellow-bg);color:var(--color-status-yellow-fg);border-color:rgba(217,119,6,0.28);">该单已在 SAP 生成领料单号 ${esc(r.sap_pick_no)}，系统已禁止自动重新建单；请直接在 SAP 核实该单审批状态，避免重复生成领料单。</div>` : ""}
          ${r.error_msg ? `<div class="dr-sec-title">异常报错原文</div><div class="dr-err-box">${esc(r.error_msg)}</div>` : ""}
          ${shotUrl ? `<div class="dr-sec-title">SAP 失败现场截图</div><img class="dr-shot-img" alt="SAP现场截图" id="dr-rpa-shot">` : ""}`,
        footer: `
          ${r.permit_no ? `<a class="btn btn-sm" href="javascript:void(0)" data-auth-href="/api/permits/${encodeURIComponent(r.permit_no)}/sap-excel" data-auth-mode="download" data-auth-name="${esc(r.permit_no)}_SAP表.xlsx">${ICONS.fileText}<span>下载 SAP 表</span></a>` : ""}
          ${r.sap_pdf_path ? `<a class="btn btn-sm" href="javascript:void(0)" data-auth-href="/api/permits/${encodeURIComponent(r.permit_no)}/pdf" data-auth-mode="open" data-auth-name="${esc(r.permit_no)}.pdf">${ICONS.download}<span>查看 PDF</span></a>` : ""}
          ${r.status === "FAILED" && admin && !String(r.sap_pick_no || "").trim() ? `<button type="button" class="btn btn-sm btn-primary" id="dr-rpa-retry">重新排队重试</button>` : ""}`,
      });
      const shotEl = $("#dr-rpa-shot");
      if (shotEl) {
        if (shotUrl && PMCS.loadAuthedImg) PMCS.loadAuthedImg(shotEl, shotUrl);
        shotEl.onclick = () => openScreenshotModal(r.task_id, r.permit_no);
      }
      const retryEl = $("#dr-rpa-retry");
      if (retryEl) retryEl.onclick = () => retrySingleTask(r.task_id);
    };

    _rpaDt = mountDataTable($("#rm-queue-dt"), {
      stateKey: "rpa_monitor_queue",
      totalLabel: "RPA 队列任务",
      pageSize: 30,
      pageSizeOptions: [15, 30, 50, 100, 200],
      searchPlaceholder: "搜索流程单号、物料、提料人、SAP单号…",
      searchKeys: ["batch_id", "permit_no", "design_code", "sap_code", "material_name", "applicant_name", "order_no", "sap_pick_no", "step_msg", "error_msg", "project_code"],
      extraControlsHtml: `
        <select class="sel" id="rm-status-flt" style="width:145px;height:34px;">
          <option value="ALL" ${_rpaStatusFilter === "ALL" ? "selected" : ""}>全部状态</option>
          <option value="QUEUED" ${_rpaStatusFilter === "QUEUED" ? "selected" : ""}>排队待提单</option>
          <option value="RUNNING" ${_rpaStatusFilter === "RUNNING" ? "selected" : ""}>正在执行</option>
          <option value="WAIT_APPROVAL" ${_rpaStatusFilter === "WAIT_APPROVAL" ? "selected" : ""}>已建单·待审批</option>
          <option value="APPROVED" ${_rpaStatusFilter === "APPROVED" ? "selected" : ""}>已批准·PDF就绪</option>
          <option value="FAILED" ${_rpaStatusFilter === "FAILED" ? "selected" : ""}>失败待处理</option>
        </select>`,
      rowKey: (r) => r.task_id || r.permit_no,
      columns: [
        {
          key: "permit_no",
          label: "流程单号",
          render: (r) =>
            CellStack(
              `<button type="button" class="cell-link" data-rm-view="${esc(r.task_id || r.permit_no)}">${esc(r.permit_no || "-")}</button>${r.item_count > 1 ? `<span class="cell-badge-cnt">${r.item_count}项</span>` : ""}`,
              esc((r.created_at || "").slice(5, 16) || "-"),
              { maxWidth: "180px", mono: true, title: `${r.permit_no || ""} · ${r.created_at || ""}` }
            ),
        },
        {
          key: "applicant_name",
          label: "提料人",
          filterVal: (r) => r.applicant_name || "-",
          render: (r) => {
            const bindOk = r.sap_username && r.has_sap_pwd && r.sap_applicant_id && r.sap_dept_code;
            const sub = bindOk
              ? `${esc(r.sap_username)} · ID:${esc(r.sap_applicant_id)}`
              : `<span style="color:var(--color-text-error-primary);">SAP绑定不全</span>`;
            return CellStack(esc(r.applicant_name || "-"), sub, {
              maxWidth: "125px",
              subMono: !!bindOk,
              title: `${r.applicant_name || ""} (${r.sap_username || "未绑定"})`,
            });
          },
        },
        {
          key: "project_code",
          label: "项目",
          filterVal: (r) => r.project_code || "-",
          render: (r) => (r.project_code ? Chip(r.project_code, "neutral", "caption") : `<span class="muted">-</span>`),
        },
        {
          key: "design_code",
          label: "物料编码",
          render: (r) =>
            CellStack(esc(r.design_code || r.sap_code || "-"), esc(r.material_name || r.order_no || "-"), {
              maxWidth: "120px",
              mono: true,
              title: `${r.design_code || r.sap_code || ""} ${r.material_name || ""}`,
            }),
        },
        {
          key: "req_qty",
          label: "数量",
          thClass: "col-num",
          tdClass: "num",
          sortVal: (r) => Number(r.req_qty || 0),
          render: (r) => `<span class="num tabular-nums${Number(r.req_qty || 0) === 0 ? " num-zero" : ""}">${fmt(r.req_qty)}</span>`,
        },
        {
          key: "status",
          label: "队列状态",
          filterVal: (r) => r.status || "-",
          render: (r) => {
            const tip = r.status === "FAILED" ? (r.error_msg || r.step_msg || "") : (r.step_msg || "");
            return `<span ${tip ? `data-tip="${esc(tip)}"` : ""} style="cursor:pointer;" data-rm-view="${esc(r.task_id || r.permit_no)}">${mapRpaQueueChip(r)}</span>`;
          },
        },
        {
          key: "sap_pick_no",
          label: "SAP 单号",
          render: (r) => (r.sap_pick_no ? `<span class="code-sap">${esc(r.sap_pick_no)}</span>` : `<span class="muted">-</span>`),
        },
        {
          key: "sap_approval_status",
          label: "审批",
          thClass: "col-rpa-approval",
          tdClass: "col-rpa-approval",
          filterVal: (r) => r.sap_approval_status || r.approval_status || "未提报",
          render: (r) => mapApprovalChip(r),
        },
        {
          key: "_ops",
          label: "操作",
          filterable: false,
          thClass: "ops",
          tdClass: "ops",
          render: (r) => {
            const key = r.task_id || r.permit_no;
            const canRetry = r.status === "FAILED" && admin && !String(r.sap_pick_no || "").trim();
            let primary = "";
            if (canRetry) {
              primary = `<button type="button" class="btn btn-xs btn-tonal" data-rm-retry="${esc(r.task_id)}">重试</button>`;
            } else if (r.sap_pdf_path) {
              primary = `<a class="btn btn-xs btn-tonal" href="javascript:void(0)" data-auth-href="/api/permits/${encodeURIComponent(r.permit_no)}/pdf" data-auth-mode="open" data-auth-name="${esc(r.permit_no)}.pdf">PDF</a>`;
            }
            return `
              <div class="row-ops">
                ${primary}
                <button type="button" class="btn-icon-sm" data-rm-view="${esc(key)}" data-tip="查看步骤、报错与现场截图">${ICONS.eye}</button>
                <button type="button" class="btn-icon-sm" data-rm-more="${esc(key)}" data-tip="更多操作">${ICONS.more}</button>
              </div>`;
          },
        },
      ],
      onAfterRender: (bodyEl, slice) => {
        const findRow = (key) => (slice || []).find((x) => (x.task_id || x.permit_no) === key)
          || ((_rpaLastData?.items || []).find((x) => (x.task_id || x.permit_no) === key));
        $$("[data-rm-view]", bodyEl).forEach((el) => {
          el.onclick = () => {
            const r = findRow(el.dataset.rmView);
            if (r) openRpaTaskDrawer(r);
          };
        });
        $$("[data-rm-retry]", bodyEl).forEach((btn) => {
          btn.onclick = () => retrySingleTask(btn.dataset.rmRetry);
        });
        $$("[data-rm-more]", bodyEl).forEach((btn) => {
          btn.onclick = (ev) => {
            ev.stopPropagation();
            const r = findRow(btn.dataset.rmMore);
            if (!r) return;
            openRowActionMenu(btn, [
              { label: "查看执行详情", icon: ICONS.eye, onClick: () => openRpaTaskDrawer(r) },
              r.has_debug_img ? { label: "查看失败截图", icon: ICONS.alert, onClick: () => openScreenshotModal(r.task_id, r.permit_no) } : null,
              r.permit_no ? { label: "下载 SAP 表", icon: ICONS.fileText, onClick: () => PMCS.downloadAuthedFile(`/api/permits/${encodeURIComponent(r.permit_no)}/sap-excel`, `${r.permit_no}_SAP表.xlsx`).catch((e) => toast(e.message, "error")) } : null,
              r.sap_pdf_path ? { label: "查看 PDF", icon: ICONS.download, onClick: () => PMCS.openAuthedFile(`/api/permits/${encodeURIComponent(r.permit_no)}/pdf`, `${r.permit_no}.pdf`).catch((e) => toast(e.message, "error")) } : null,
              r.status === "FAILED" && admin && !String(r.sap_pick_no || "").trim() ? { sep: true } : null,
              r.status === "FAILED" && admin && !String(r.sap_pick_no || "").trim() ? { label: "重新排队重试", icon: ICONS.refresh, onClick: () => retrySingleTask(r.task_id) } : null,
            ]);
          };
        });
      },
    });

    const stFlt = $("#rm-status-flt");
    if (stFlt) {
      stFlt.onchange = () => {
        _rpaStatusFilter = stFlt.value || "ALL";
        if (_rpaLastData) renderQueueTab(_rpaLastData, { forceTable: true, resetPage: true });
      };
    }

    $("#rm-log-toggle").onclick = () => {
      _rpaLogsCollapsed = !_rpaLogsCollapsed;
      const box = $("#rm-log-box");
      const toggleBtn = $("#rm-log-toggle");
      const lbl = toggleBtn?.querySelector("[data-rm-log-lbl]");
      const chev = toggleBtn?.querySelector(".chev");
      if (lbl) lbl.textContent = _rpaLogsCollapsed ? "展开日志" : "收起日志";
      if (toggleBtn) toggleBtn.setAttribute("aria-expanded", String(!_rpaLogsCollapsed));
      if (chev) chev.style.transform = `rotate(${_rpaLogsCollapsed ? 0 : 180}deg)`;
      if (!box) return;
      if (PMCS.motion && typeof PMCS.motion.collapseToggle === "function") {
        if (!_rpaLogsCollapsed) {
          box.classList.remove("hidden");
          PMCS.motion.collapseToggle(box, true, { duration: 300 });
        } else {
          PMCS.motion.collapseToggle(box, false, {
            duration: 300,
            onDone: () => {
              if (_rpaLogsCollapsed && box.isConnected) box.classList.add("hidden");
            },
          });
        }
      } else {
        box.classList.toggle("hidden", _rpaLogsCollapsed);
      }
    };

    const startRpaMonitorTimer = () => {
      stopRpaMonitorTimer();
      if (!_rpaAuto || state.route !== "rpa-monitor") return;
      _rpaTimer = setInterval(() => {
        if (state.route !== "rpa-monitor") {
          stopRpaMonitorTimer();
          return;
        }
        refreshStatusSnapshot({ silent: true });
      }, 3000);
    };

    $("#rm-refresh").onclick = () => refreshStatusSnapshot();
    $("#rm-auto-chk").onchange = (e) => {
      _rpaAuto = !!e.target.checked;
      startRpaMonitorTimer();
    };

    if (admin) {
      $("#rm-stop").onclick = async () => {
        try {
          const r = await api("/api/rpa/stop", { method: "POST" });
          toast(r.message || "已发送紧急停止指令", "warn");
          refreshStatusSnapshot({ silent: true });
        } catch (e) {
          toast(e.message, "error");
        }
      };
      $("#rm-retry-all").onclick = async () => {
        try {
          const r = await api("/api/rpa/tasks/retry-all-failed", { method: "POST" });
          toast(`已将 ${r.count || 0} 条失败任务重新排队`, "ok");
          refreshStatusSnapshot();
        } catch (e) {
          toast(e.message, "error");
        }
      };
      $("#rm-run-create").onclick = async () => {
        try {
          const r = await api("/api/rpa/trigger-create", { method: "POST" });
          toast(r.message || "已触发待提单队列", r.ok ? "ok" : "warn");
          refreshStatusSnapshot({ silent: true });
        } catch (e) {
          toast(e.message, "error");
        }
      };
      $("#rm-run-poll").onclick = async () => {
        try {
          const r = await api("/api/rpa/trigger-poll-pdf", { method: "POST" });
          toast(r.message || "已启动审批与 PDF 轮询", r.ok ? "ok" : "warn");
          refreshStatusSnapshot({ silent: true });
        } catch (e) {
          toast(e.message, "error");
        }
      };
    }

    syncTabVisibility(_rpaActiveTab);
    await refreshStatusSnapshot();
    startRpaMonitorTimer();
  }

  PMCS.views = Object.assign(PMCS.views || {}, {
    rpaMonitor,
    stopRpaMonitorTimer,
  });
})();

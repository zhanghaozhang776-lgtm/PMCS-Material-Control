(() => {
  const PMCS = (window.PMCS = window.PMCS || {});
  // P0.1: Globally upgrade PMCS.fmt for consistent thousands separators on integers & large numbers
  PMCS.fmt = (n) => {
    const v = Number(n || 0);
    if (!Number.isFinite(v)) return "0";
    if (Number.isInteger(v)) return v.toLocaleString("en-US");
    const fixed = v.toFixed(2).replace(/\.?0+$/, "");
    const parts = fixed.split(".");
    const intPart = Number(parts[0]).toLocaleString("en-US");
    return parts.length > 1 ? `${intPart}.${parts[1]}` : intPart;
  };
  // P1.1: Distinguish '领料申请与提单' icon from '物料库存详情' (box) with a clean clipboard-list SVG
  if (PMCS.ICONS) {
    PMCS.ICONS.picking = '<svg class="ic" viewBox="0 0 24 24"><rect width="8" height="4" x="8" y="2" rx="1" ry="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="M12 11h4"/><path d="M12 16h4"/><path d="M8 11h.01"/><path d="M8 16h.01"/></svg>';
  }
  const { $, $$, esc, fmt, api, toast, state, ICONS, isAdmin, hasPerm, canAccessRoute, saveUserLoc, getViewPref, setViewPref, motion } = PMCS;

  // ==================== Shared Floating Overlay Registry ====================
  let _activeColPop = null;
  let _activeMatPop = null;
  const _openOverlayMenus = new Set();

  function computeMenuOrigin(menuEl, triggerEl, placement = "bottom-start") {
    if (!triggerEl || !menuEl) {
      if (placement.startsWith("top")) return placement.endsWith("end") ? "bottom right" : "bottom left";
      return placement.endsWith("end") ? "top right" : "top left";
    }
    const mr = menuEl.getBoundingClientRect();
    const tr = triggerEl.getBoundingClientRect();
    const vert = mr.bottom <= tr.top + 6 ? "bottom" : "top";
    const horiz = Math.abs(mr.right - tr.right) < Math.abs(mr.left - tr.left) ? "right" : "left";
    return `${vert} ${horiz}`;
  }

  function openOverlayMenu(menuEl, triggerEl, opts = {}) {
    if (!menuEl) return;
    const {
      placement = "bottom-start",
      onClose = null,
      origin = null,
    } = opts;
    const toggleClass = opts.toggleClass !== undefined ? opts.toggleClass : "hidden";
    const openClass = opts.openClass !== undefined ? opts.openClass : "is-open";
    const removeOnFinish = Boolean(opts.removeOnFinish);

    if (motion) motion.cancelExit(menuEl);
    closeOtherOverlayMenus(menuEl);
    document.querySelectorAll(".cb-wrap.open").forEach((w) => {
      const pop = w.querySelector("[data-cb-pop], .cb-popover");
      if (pop === menuEl) return;
      if (typeof w._closePopover === "function") w._closePopover();
      else w.classList.remove("open");
    });
    if (!menuEl.classList.contains("col-flt-pop")) closeColFilterPop();
    if (!menuEl.classList.contains("mat-sug-pop")) closeMatSuggestPop();

    if (toggleClass) menuEl.classList.remove(toggleClass);
    if (openClass) menuEl.classList.add(openClass);
    if (triggerEl) triggerEl.setAttribute("aria-expanded", "true");
    menuEl._buiOverlayMeta = { triggerEl, onClose, toggleClass, openClass, removeOnFinish };
    _openOverlayMenus.add(menuEl);
    const resolvedOrigin = origin || computeMenuOrigin(menuEl, triggerEl, placement);
    if (motion) {
      motion.animateEnter(
        menuEl,
        [
          { opacity: 0, transform: "scale(0.95)", filter: "blur(2px)" },
          { opacity: 1, transform: "scale(1)", filter: "blur(0px)" },
        ],
        { duration: 150, easing: "cubic-bezier(0, 0, 0.2, 1)", origin: resolvedOrigin }
      );
    }
  }

  function closeOverlayMenu(menuEl, opts = {}) {
    if (!menuEl) return;
    const meta = menuEl._buiOverlayMeta || {};
    const removeOnFinish = opts.removeOnFinish !== undefined ? opts.removeOnFinish : Boolean(meta.removeOnFinish);
    const toggleClass = opts.toggleClass !== undefined ? opts.toggleClass : (meta.toggleClass !== undefined ? meta.toggleClass : "hidden");
    const openClass = opts.openClass !== undefined ? opts.openClass : (meta.openClass !== undefined ? meta.openClass : "is-open");

    _openOverlayMenus.delete(menuEl);
    if (meta.triggerEl) meta.triggerEl.setAttribute("aria-expanded", "false");
    if (openClass) menuEl.classList.remove(openClass);
    if (!removeOnFinish && toggleClass && menuEl.classList.contains(toggleClass) && menuEl.dataset.exiting !== "true") {
      return;
    }
    if (motion) {
      motion.animateExitAndRemove(
        menuEl,
        [
          { opacity: 1, transform: "scale(1)", filter: "blur(0px)" },
          { opacity: 0, transform: "scale(0.95)", filter: "blur(2px)" },
        ],
        {
          duration: 150,
          easing: "cubic-bezier(0, 0, 0.2, 1)",
          hideClass: removeOnFinish ? null : toggleClass,
          onFinish: () => {
            if (typeof meta.onClose === "function") meta.onClose();
          },
        }
      );
    } else {
      if (removeOnFinish) menuEl.remove();
      else if (toggleClass) menuEl.classList.add(toggleClass);
      if (typeof meta.onClose === "function") meta.onClose();
    }
  }

  function closeOtherOverlayMenus(target) {
    Array.from(_openOverlayMenus).forEach((m) => {
      const meta = m._buiOverlayMeta || {};
      const trig = meta.triggerEl;
      if (target && (m.contains(target) || (trig && trig.contains(target)))) return;
      closeOverlayMenu(m);
    });
  }

  function closeColFilterPop() {
    let closed = false;
    if (_activeColPop) {
      const p = _activeColPop;
      _activeColPop = null;
      if (p.isConnected && p.dataset.exiting !== "true") closed = true;
      closeOverlayMenu(p, { removeOnFinish: true, toggleClass: null, openClass: null });
    }
    document.querySelectorAll(".col-flt-pop:not([data-exiting='true'])").forEach((el) => {
      closed = true;
      closeOverlayMenu(el, { removeOnFinish: true, toggleClass: null, openClass: null });
    });
    return closed;
  }

  function closeMatSuggestPop() {
    let closed = false;
    if (_activeMatPop) {
      const p = _activeMatPop;
      _activeMatPop = null;
      if (p.isConnected && p.dataset.exiting !== "true") closed = true;
      if (typeof p._cleanupListeners === "function") {
        p._cleanupListeners();
        p._cleanupListeners = null;
      }
      closeOverlayMenu(p, { removeOnFinish: true, toggleClass: null, openClass: null });
    }
    document.querySelectorAll(".mat-sug-pop:not([data-exiting='true'])").forEach((el) => {
      closed = true;
      if (typeof el._cleanupListeners === "function") {
        el._cleanupListeners();
        el._cleanupListeners = null;
      }
      closeOverlayMenu(el, { removeOnFinish: true, toggleClass: null, openClass: null });
    });
    return closed;
  }

  function closeAllFloatingPops() {
    let closed = false;
    if (closeColFilterPop()) closed = true;
    if (closeMatSuggestPop()) closed = true;
    document.querySelectorAll(".cb-wrap.open").forEach((w) => {
      closed = true;
      if (typeof w._closePopover === "function") w._closePopover();
      else w.classList.remove("open");
    });
    Array.from(_openOverlayMenus).forEach((m) => {
      if (m && m.isConnected && !m.classList.contains("hidden") && m.dataset.exiting !== "true") {
        closed = true;
      }
      const meta = m._buiOverlayMeta || {};
      closeOverlayMenu(m, { removeOnFinish: !!meta.removeOnFinish });
    });
    ["#team-menu", "#usr-batch-menu"].forEach((sel) => {
      const m = $(sel);
      if (m && !m.classList.contains("hidden") && m.dataset.exiting !== "true") {
        closed = true;
        closeOverlayMenu(m);
      }
    });
    return closed;
  }

  document.addEventListener("mousedown", (e) => {
    if (_activeColPop && !_activeColPop.contains(e.target) && !e.target.closest(".col-flt-btn")) closeColFilterPop();
    if (_activeMatPop && !_activeMatPop.contains(e.target) && !e.target.closest("[data-mat-sug-input]")) closeMatSuggestPop();
    if (_activeRowMenu && !_activeRowMenu.contains(e.target) && (!_activeRowMenu._anchor || !_activeRowMenu._anchor.contains(e.target))) {
      closeRowActionMenu();
    }
  });

  // ==================== Global Floating Tooltip (200ms scale+blur) ====================
  function initGlobalFloatTip() {
    if (window.__pmcsFloatTipBound) return;
    window.__pmcsFloatTipBound = true;
    let tipEl = null;
    let hideTimer = null;
    const ensure = () => tipEl || (tipEl = document.getElementById("pmcs-float-tip"));
    function show(target) {
      const el = ensure();
      const text = target && target.getAttribute("data-tip");
      if (!el || !text) return;
      if (hideTimer) {
        clearTimeout(hideTimer);
        hideTimer = null;
      }
      if (motion) motion.cancelExit(el);
      el.textContent = text;
      el.style.display = "block";
      const r = target.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      const tw = el.offsetWidth || 220;
      const th = el.offsetHeight || 34;
      let left = r.left + r.width / 2 - tw / 2;
      if (left + tw > vw - 10) left = vw - tw - 10;
      if (left < 10) left = 10;
      let top = r.bottom + 8;
      if (top + th > vh - 10) top = Math.max(10, r.top - th - 8);
      el.style.left = left + "px";
      el.style.top = top + "px";
      void el.offsetWidth;
      el.classList.add("show");
    }
    function hide() {
      const el = ensure();
      if (!el) return;
      el.classList.remove("show");
      if (hideTimer) clearTimeout(hideTimer);
      const delay = motion && motion.prefersReducedMotion() ? 0 : 200;
      hideTimer = setTimeout(() => {
        hideTimer = null;
        if (el && !el.classList.contains("show")) el.style.display = "none";
      }, delay);
    }
    document.addEventListener("mouseover", (e) => {
      const t = e.target && e.target.closest ? e.target.closest("[data-tip]") : null;
      if (t) show(t);
      else hide();
    });
    document.addEventListener("mouseout", (e) => {
      const t = e.target && e.target.closest ? e.target.closest("[data-tip]") : null;
      if (t && (!e.relatedTarget || !t.contains(e.relatedTarget))) hide();
    });
    document.addEventListener("scroll", hide, true);
    document.addEventListener("mousedown", hide, true);
  }

  // ==================== Progressive-Enhanced BoardUI Checkboxes ====================
  function enhanceCheckboxes(root = document) {
    if (!root || typeof root.querySelectorAll !== "function") return;
    root.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
      if (cb.id === "theme-toggle" || cb.closest(".pmcs-switch") || cb.dataset.buiEnhanced === "1" || cb.closest(".bui-chk-wrap")) {
        return;
      }
      cb.dataset.buiEnhanced = "1";
      const isSm = cb.classList.contains("dt-chk") || !!cb.closest(".col-flt-item") || !!cb.closest(".btn-sm");
      const wrap = document.createElement("span");
      wrap.className = "bui-chk-wrap" + (isSm ? " bui-chk-sm" : "");
      const glyph = document.createElement("span");
      glyph.className = "bui-chk-glyph";
      glyph.setAttribute("aria-hidden", "true");
      glyph.innerHTML = `<svg viewBox="0 0 16 16" fill="none"><path d="M4 7.7002L6.64645 10.3466C6.84171 10.5419 7.15829 10.5419 7.35355 10.3466L12 5.7002" stroke="white" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" pathLength="1"/></svg>`;
      cb.parentNode.insertBefore(wrap, cb);
      wrap.appendChild(cb);
      wrap.appendChild(glyph);
    });
  }

  // ==================== BoardUI Chip ====================
  function Chip(text, color = "neutral", variant = "bold", tip = "") {
    const alias = { amber: "yellow", red: "rose", green: "lime" };
    const normColor = alias[color] || color || "neutral";
    const normVariant = ["bold", "subtle", "caption"].includes(variant) ? variant : "bold";
    const tipAttr = tip ? ` data-tip="${esc(tip)}"` : "";
    return `<span class="chip chip-${normVariant} chip-${normColor}"${tipAttr}>${esc(text)}</span>`;
  }

  // ==================== BoardUI Meter ====================
  function Meter(pct = 0, tone = "accent", label = "") {
    const val = Math.max(0, Math.min(100, Number(pct) || 0));
    const normTone = ["accent", "success", "warning", "error"].includes(tone) ? tone : "accent";
    return `
      <div class="bui-meter">
        ${label ? `<div class="bui-meter-label"><span>${esc(label)}</span><span>${Math.round(val)}%</span></div>` : ""}
        <div class="bui-meter-rail">
          <div class="bui-meter-fill tone-${normTone}" style="width:${val.toFixed(1)}%;"></div>
        </div>
      </div>`;
  }

  // ==================== BoardUI SearchField ====================
  function mountSearchField(container, opts = {}) {
    if (!container) return null;
    const {
      placeholder = "搜索",
      value = "",
      shape = "pill",
      size = "medium",
      width = "180px",
      onChange = () => {},
      onSubmit = null,
    } = opts;
    container.innerHTML = `
      <div class="sf-wrap ${shape === "rounded" ? "sf-rounded" : ""} ${size === "small" ? "sf-sm" : ""} ${value ? "has-val" : ""}" style="width:${width};">
        <span class="sf-ic">${ICONS.search}</span>
        <input type="text" value="${esc(value)}" placeholder="${esc(placeholder)}" data-tip="${esc(placeholder)}" autocomplete="off">
        <button type="button" class="sf-clear" tabindex="-1" aria-label="清除搜索">&times;</button>
      </div>`;
    const wrap = container.querySelector(".sf-wrap");
    const inp = container.querySelector("input");
    const clr = container.querySelector(".sf-clear");
    const sync = (v) => wrap.classList.toggle("has-val", v.length > 0);
    inp.oninput = (e) => {
      sync(e.target.value);
      onChange(e.target.value);
    };
    inp.onkeydown = (e) => {
      if (e.key === "Escape") {
        inp.value = "";
        sync("");
        onChange("");
        if (onSubmit) onSubmit("");
      } else if (e.key === "Enter" && onSubmit) {
        onSubmit(inp.value);
      }
    };
    clr.onmousedown = (e) => e.preventDefault();
    clr.onclick = () => {
      inp.value = "";
      sync("");
      onChange("");
      if (onSubmit) onSubmit("");
      inp.focus();
    };
    return {
      input: inp,
      getValue: () => inp.value,
      setValue: (v) => { inp.value = v || ""; sync(inp.value); },
    };
  }

  // ==================== BoardUI ComboBox (Non-Destructive DOM + 150ms Overlay Motion) ====================
  function mountComboBox(container, opts = {}) {
    if (!container) return null;
    const {
      items = [],
      value = [],
      multiple = false,
      placeholder = "搜索并选择…",
      onChange = () => {},
    } = opts;
    let selected = Array.isArray(value) ? [...value] : value ? [value] : [];
    let query = "";
    let activeIdx = 0;
    let isOpen = false;

    container.innerHTML = `
      <div class="cb-wrap" data-cb>
        <button type="button" class="cb-trigger" data-cb-trig aria-haspopup="listbox" aria-expanded="false">
          <div class="cb-tags" data-cb-tags></div>
          <span class="cb-chev">${ICONS.chev}</span>
        </button>
        <div class="cb-popover hidden" role="listbox" data-cb-pop>
          <div class="cb-search-row">
            ${ICONS.search}
            <input type="text" data-cb-q value="" placeholder="筛选…" autocomplete="off">
          </div>
          <div class="cb-list" data-cb-list></div>
        </div>
      </div>`;

    const wrap = container.querySelector("[data-cb]");
    const trig = container.querySelector("[data-cb-trig]");
    const tagsEl = container.querySelector("[data-cb-tags]");
    const popEl = container.querySelector("[data-cb-pop]");
    const inp = container.querySelector("[data-cb-q]");
    const listEl = container.querySelector("[data-cb-list]");

    function getFiltered() {
      return items.filter((it) => {
        const hay = `${it.label} ${it.sub || ""} ${it.id}`.toLowerCase();
        return !query || hay.includes(query.toLowerCase());
      });
    }

    function renderTags() {
      const selItems = items.filter((it) => selected.includes(it.id));
      if (!selItems.length) {
        tagsEl.innerHTML = `<span class="cb-placeholder">${esc(placeholder)}</span>`;
        return;
      }
      if (!multiple) {
        tagsEl.innerHTML = `
          <span class="av av-xs ${selItems[0].avClass || "av-blue"}">${esc(selItems[0].initials || selItems[0].label[0])}</span>
          <span style="font-size:13px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(selItems[0].label)}</span>`;
        return;
      }
      tagsEl.innerHTML = selItems
        .map(
          (it) => `
          <span class="cb-tag" data-tag-id="${esc(it.id)}">
            <span class="av av-xs ${it.avClass || "av-blue"}">${esc(it.initials || it.label[0])}</span>
            <span>${esc(it.shortLabel || it.label)}</span>
            <span role="button" tabindex="0" class="cb-x" data-rm="${esc(it.id)}" aria-label="移除">&times;</span>
          </span>`
        )
        .join("");
    }

    function renderList() {
      const filtered = getFiltered();
      if (activeIdx >= filtered.length) activeIdx = Math.max(0, filtered.length - 1);
      listEl.innerHTML = filtered.length
        ? filtered
            .map((it, idx) => {
              const isSel = selected.includes(it.id);
              return `
                <button type="button" class="cb-item ${isSel ? "sel" : ""} ${idx === activeIdx ? "active" : ""}" data-pick="${esc(it.id)}" data-idx="${idx}">
                  <span class="av av-xs ${it.avClass || "av-neutral"}">${esc(it.initials || it.label[0])}</span>
                  <span class="cb-name">${esc(it.label)}</span>
                  ${it.sub ? `<span class="cb-sub">${esc(it.sub)}</span>` : ""}
                  <svg class="cb-chk" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><polyline points="20 6 9 17 4 12"/></svg>
                </button>`;
            })
            .join("")
        : `<div class="muted" style="padding:10px;text-align:center;font-size:12px;">无匹配项</div>`;

      listEl.querySelectorAll("[data-pick]").forEach((btn) => {
        btn.onclick = (e) => {
          e.stopPropagation();
          selectId(btn.dataset.pick);
        };
      });
    }

    function openPop() {
      if (isOpen && popEl.dataset.exiting !== "true") return;
      closeOtherOverlayMenus(wrap);
      closeColFilterPop();
      closeMatSuggestPop();
      document.querySelectorAll(".cb-wrap.open").forEach((w) => {
        if (w !== wrap && typeof w._closePopover === "function") w._closePopover();
      });
      isOpen = true;
      wrap.classList.add("open");
      renderList();
      openOverlayMenu(popEl, trig, {
        placement: "bottom-end",
        toggleClass: "hidden",
        openClass: "is-open",
        onClose: () => {
          isOpen = false;
          wrap.classList.remove("open");
        },
      });
      if (inp) setTimeout(() => inp.focus(), 20);
    }

    function closePop() {
      if (!isOpen && popEl.classList.contains("hidden")) return;
      isOpen = false;
      wrap.classList.remove("open");
      trig.setAttribute("aria-expanded", "false");
      closeOverlayMenu(popEl, { toggleClass: "hidden", openClass: "is-open" });
    }
    wrap._closePopover = closePop;

    function removeTagWithAnim(id) {
      const tagEl = tagsEl.querySelector(`[data-tag-id="${CSS.escape(id)}"]`);
      const doMutate = () => {
        selected = selected.filter((x) => x !== id);
        onChange(multiple ? [...selected] : selected[0] || "");
        renderTags();
        if (isOpen) renderList();
      };
      if (tagEl && motion && !motion.prefersReducedMotion()) {
        motion.animateExitAndRemove(
          tagEl,
          [
            { opacity: 1, maxWidth: `${tagEl.offsetWidth}px`, filter: "blur(0px)" },
            { opacity: 0, maxWidth: "0px", paddingLeft: "0px", paddingRight: "0px", filter: "blur(2px)" },
          ],
          { duration: 180, easing: "cubic-bezier(0.2, 0, 0, 1)", onFinish: doMutate }
        );
      } else {
        doMutate();
      }
    }

    function selectId(id) {
      if (multiple) {
        if (selected.includes(id)) {
          removeTagWithAnim(id);
        } else {
          selected = [...selected, id];
          onChange([...selected]);
          renderTags();
          renderList();
        }
      } else {
        selected = [id];
        query = "";
        if (inp) inp.value = "";
        onChange(id);
        renderTags();
        renderList();
        closePop();
      }
    }

    trig.onclick = (e) => {
      const rm = e.target.closest("[data-rm]");
      if (rm) {
        e.stopPropagation();
        removeTagWithAnim(rm.dataset.rm);
        return;
      }
      e.stopPropagation();
      if (isOpen && popEl.dataset.exiting !== "true") closePop();
      else openPop();
    };

    if (inp) {
      inp.onclick = (e) => e.stopPropagation();
      inp.oninput = (e) => {
        query = e.target.value;
        activeIdx = 0;
        renderList();
      };
      inp.onkeydown = (e) => {
        const filtered = getFiltered();
        if (e.key === "ArrowDown") {
          e.preventDefault();
          if (filtered.length) {
            activeIdx = (activeIdx + 1) % filtered.length;
            listEl.querySelectorAll(".cb-item").forEach((el, i) => el.classList.toggle("active", i === activeIdx));
          }
        } else if (e.key === "ArrowUp") {
          e.preventDefault();
          if (filtered.length) {
            activeIdx = (activeIdx - 1 + filtered.length) % filtered.length;
            listEl.querySelectorAll(".cb-item").forEach((el, i) => el.classList.toggle("active", i === activeIdx));
          }
        } else if (e.key === "Enter" && filtered[activeIdx]) {
          e.preventDefault();
          selectId(filtered[activeIdx].id);
        } else if (e.key === "Escape") {
          e.preventDefault();
          closePop();
        }
      };
    }

    renderTags();
    renderList();
    return {
      getValue: () => (multiple ? [...selected] : selected[0] || ""),
      setValue: (v) => {
        selected = Array.isArray(v) ? [...v] : v ? [v] : [];
        renderTags();
        renderList();
      },
    };
  }

  // ==================== BoardUI Tabs (Underline & Pill + ResizeObserver + Panel Enter) ====================
  function animateTabPanel(el) {
    if (!el || (motion && motion.prefersReducedMotion())) return;
    el.classList.remove("bui-tab-panel-in");
    void el.offsetWidth;
    el.classList.add("bui-tab-panel-in");
  }

  function mountTabs(container, opts = {}) {
    if (!container) return null;
    if (container._buiTabsRo) {
      try { container._buiTabsRo.disconnect(); } catch (_) {}
      container._buiTabsRo = null;
    }
    const {
      tabs = [],
      activeId = tabs[0]?.id || "",
      variant = "underline",
      panelEl = null,
      panelSelector = "",
      getPanelEl = null,
      onChange = () => {},
    } = opts;
    let current = activeId;
    const isPill = variant === "pill";

    container.innerHTML = isPill
      ? `<div class="bui-pill-tabs" role="tablist">
           <div class="bui-pill-thumb"></div>
           ${tabs.map((t) => `
             <button type="button" role="tab" class="bui-pill-tab ${t.id === current ? "on" : ""}" data-tab-id="${esc(t.id)}" aria-selected="${t.id === current ? "true" : "false"}" ${t.disabled ? "disabled" : ""}>
               <span>${esc(t.label)}</span>
               ${t.badge !== undefined && t.badge !== null && t.badge !== "" ? `<span class="bui-tab-badge">${esc(t.badge)}</span>` : ""}
             </button>`).join("")}
         </div>`
      : `<div class="bui-tabs" role="tablist">
           ${tabs.map((t) => `
             <button type="button" role="tab" class="bui-tab ${t.id === current ? "on" : ""}" data-tab-id="${esc(t.id)}" aria-selected="${t.id === current ? "true" : "false"}" ${t.disabled ? "disabled" : ""}>
               <span>${esc(t.label)}</span>
               ${t.badge !== undefined && t.badge !== null && t.badge !== "" ? `<span class="bui-tab-badge">${esc(t.badge)}</span>` : ""}
             </button>`).join("")}
           <div class="bui-tab-ind"></div>
         </div>`;

    const indicator = container.querySelector(isPill ? ".bui-pill-thumb" : ".bui-tab-ind");

    function updateIndicator() {
      const activeBtn = container.querySelector(`[data-tab-id="${CSS.escape(current)}"]`);
      if (!activeBtn || !indicator) return;
      indicator.style.width = `${activeBtn.offsetWidth}px`;
      indicator.style.transform = `translateX(${activeBtn.offsetLeft}px)`;
    }

    function resolvePanel(id) {
      if (typeof getPanelEl === "function") return getPanelEl(id);
      if (panelEl) return panelEl;
      if (panelSelector) return document.querySelector(panelSelector);
      return null;
    }

    function setActive(id, trigger = false) {
      if (!tabs.some((t) => t.id === id && !t.disabled)) return;
      current = id;
      container.querySelectorAll("[data-tab-id]").forEach((btn) => {
        const on = btn.dataset.tabId === id;
        btn.classList.toggle("on", on);
        btn.setAttribute("aria-selected", String(on));
      });
      requestAnimationFrame(updateIndicator);
      if (trigger) {
        onChange(id);
        const targetPanel = resolvePanel(id);
        if (targetPanel) animateTabPanel(targetPanel);
      }
    }

    container.querySelectorAll("[data-tab-id]").forEach((btn) => {
      btn.onclick = () => {
        if (btn.disabled || btn.dataset.tabId === current) return;
        setActive(btn.dataset.tabId, true);
      };
    });

    if (typeof ResizeObserver === "function") {
      const ro = new ResizeObserver(() => updateIndicator());
      ro.observe(container);
      container._buiTabsRo = ro;
    }

    requestAnimationFrame(updateIndicator);
    return { setActive: (id) => setActive(id, false), getActive: () => current, refreshIndicator: updateIndicator };
  }

  // ==================== BoardUI DataTable (Client & Server Pagination + Column Filters) ====================
  function mountDataTable(container, opts) {
    const {
      stateKey = "",
      columns = [],
      rows = [],
      pageSize: initPageSize = 20,
      pageSizeOptions = [15, 30, 50, 100, 200, 500],
      totalLabel = "当前记录",
      searchPlaceholder = "结果内快速检索",
      searchKeys = [],
      hideSearch = false,
      extraControlsHtml = "",
      onMountControls = null,
      rowKey = (r, i) => String(r.id ?? i),
      selectable = false,
      selectedKeys = null,
      onSelectionChange = null,
      emptyText = "暂无匹配数据",
      defaultSort = null,
      serverSide = false,
      totalRows = null,
      facets: initFacets = null,
      onQueryChange = null,
    } = opts;

    const saved = stateKey ? getViewPref("dt_" + stateKey, {}) : {};
    let allRows = rows.slice();
    let serverTotal = serverSide ? Number(totalRows ?? rows.length) : 0;
    let serverFacets = initFacets || {};
    let searchVal = !hideSearch && typeof saved.searchVal === "string" ? saved.searchVal : "";
    let sortKey = saved.sortKey !== undefined ? saved.sortKey : defaultSort ? defaultSort.key : "";
    let sortDir = saved.sortDir || (defaultSort ? defaultSort.dir || "desc" : "desc");
    let page = 1;
    let pageSize = Number(saved.pageSize) || initPageSize;
    let compact = !!saved.compact;
    let searchDebounceTimer = null;
    const selSet = selectedKeys || new Set();
    const colFilters = new Map();
    if (saved.colFilters && typeof saved.colFilters === "object") {
      Object.entries(saved.colFilters).forEach(([k, arr]) => {
        if (Array.isArray(arr)) colFilters.set(k, new Set(arr));
      });
    }

    function serializeColFilters() {
      const cfObj = {};
      colFilters.forEach((v, k) => { cfObj[k] = Array.from(v); });
      return cfObj;
    }

    function persistDt() {
      if (!stateKey) return;
      setViewPref("dt_" + stateKey, { pageSize, compact, searchVal, sortKey, sortDir, colFilters: serializeColFilters() });
    }

    function getQueryState() {
      return { page, pageSize, sortKey, sortDir, searchVal, colFilters: serializeColFilters() };
    }

    function triggerServerQuery() {
      if (!serverSide || typeof onQueryChange !== "function") {
        render();
        return;
      }
      card.classList.add("is-loading");
      Promise.resolve(onQueryChange(getQueryState())).finally(() => {
        card.classList.remove("is-loading");
      });
    }

    const sizeChoices = Array.from(new Set([...pageSizeOptions, initPageSize])).sort((a, b) => a - b);

    const getCellRaw = (col, r) => {
      if (col.filterVal) return String(col.filterVal(r) ?? "(空白)");
      const v = r[col.key];
      if (v === null || v === undefined || String(v).trim() === "") return "(空白)";
      return String(v);
    };

    const filterIcon = ICONS.filter;

    container.innerHTML = `
      <div class="dt-wrap">
        <div class="dt-card" data-dt-card>
          <div class="dt-toolbar">
            <div class="dt-total">
              <small>${esc(totalLabel)}</small>
              <b data-dt-cnt>0 条</b>
            </div>
            <div class="dt-controls">
              <button type="button" class="btn btn-sm hidden" data-dt-clear-flt style="color:var(--color-accent-600);border-color:var(--color-accent-200);background:var(--color-accent-50);">清除全部列筛选</button>
              ${extraControlsHtml}
              <div data-dt-search></div>
              <div class="dt-seg" data-dt-density>
                <button type="button" class="on" data-den="normal">标准</button>
                <button type="button" data-den="compact">紧凑</button>
              </div>
            </div>
          </div>
          <div class="dt-scroll">
            <table class="tbl bui-table">
              <thead>
                <tr>
                  ${selectable ? `<th class="col-chk"><input type="checkbox" class="dt-chk" data-dt-all title="全选当前页"></th>` : ""}
                  ${columns
                    .map((c) => {
                      const canFilter = c.filterable !== false && c.key !== "_ops";
                      const canSort = !canFilter && c.key !== "_ops" && c.sortable !== false && (c.sortable === true || typeof c.sortVal === "function");
                      const thTitle = c.thTitle || c.title || "";
                      const thTitleAttr = thTitle ? ` title="${esc(thTitle)}"` : "";
                      const btnTitle = thTitle ? thTitle : `点击筛选「${c.label}」`;
                      const sortTitle = thTitle ? `${thTitle}（点击切换排序）` : `点击按「${c.label}」排序`;
                      return `
                        <th class="${c.thClass || ""}"${thTitleAttr}>
                          ${
                            canFilter
                              ? `<button type="button" class="col-flt-btn" data-flt-col="${esc(c.key)}" title="${esc(btnTitle)}"><span>${esc(c.label)}</span><span class="dt-sort-chev hidden" data-sort-ind="${esc(c.key)}" aria-hidden="true">${ICONS.chev}</span>${filterIcon}<span class="col-flt-badge hidden" data-flt-bdg="${esc(c.key)}"></span></button>`
                              : canSort
                              ? `<button type="button" class="col-flt-btn col-sort-btn" data-sort-col="${esc(c.key)}" title="${esc(sortTitle)}"><span>${esc(c.label)}</span><span class="dt-sort-chev idle" data-sort-ind="${esc(c.key)}" aria-hidden="true">${ICONS.chev}</span></button>`
                              : esc(c.label)
                          }
                        </th>`;
                    })
                    .join("")}
                </tr>
              </thead>
              <tbody data-dt-body></tbody>
            </table>
          </div>
          <div class="dt-pager" data-dt-pager></div>
        </div>
      </div>`;

    const card = container.querySelector("[data-dt-card]");
    const cntEl = container.querySelector("[data-dt-cnt]");
    const bodyEl = container.querySelector("[data-dt-body]");
    const pagerEl = container.querySelector("[data-dt-pager]");
    const searchSlot = container.querySelector("[data-dt-search]");
    const clearFltBtn = container.querySelector("[data-dt-clear-flt]");

    const sf = hideSearch
      ? null
      : mountSearchField(searchSlot, {
          placeholder: searchPlaceholder,
          value: searchVal,
          shape: "pill",
          width: "220px",
          onChange: (v) => {
            searchVal = v.trim().toLowerCase();
            page = 1;
            persistDt();
            if (serverSide) {
              if (searchDebounceTimer) clearTimeout(searchDebounceTimer);
              searchDebounceTimer = setTimeout(() => triggerServerQuery(), 280);
            } else {
              render();
            }
          },
          onSubmit: (v) => {
            if (searchDebounceTimer) clearTimeout(searchDebounceTimer);
            searchVal = (v || "").trim().toLowerCase();
            page = 1;
            persistDt();
            if (serverSide) triggerServerQuery();
            else render();
          },
        });

    card.classList.toggle("is-compact", compact);
    container.querySelectorAll("[data-den]").forEach((b) => {
      b.classList.toggle("on", (b.dataset.den === "compact") === compact);
      b.onclick = () => {
        compact = b.dataset.den === "compact";
        card.classList.toggle("is-compact", compact);
        container.querySelectorAll("[data-den]").forEach((x) => x.classList.toggle("on", x === b));
        persistDt();
      };
    });

    clearFltBtn.onclick = () => {
      colFilters.clear();
      sortKey = "";
      page = 1;
      persistDt();
      syncHeaderBadges();
      if (serverSide) triggerServerQuery();
      else render();
    };

    function syncHeaderBadges() {
      clearFltBtn.classList.toggle("hidden", colFilters.size === 0 && !sortKey);
      container.querySelectorAll("[data-flt-col]").forEach((btn) => {
        const k = btn.dataset.fltCol;
        const set = colFilters.get(k);
        const isSorted = sortKey === k;
        const bdg = btn.querySelector(`[data-flt-bdg="${CSS.escape(k)}"]`);
        const sortInd = btn.querySelector(`[data-sort-ind="${CSS.escape(k)}"]`);
        btn.classList.toggle("active", !!set || isSorted);
        if (sortInd) {
          sortInd.classList.toggle("hidden", !isSorted);
          sortInd.classList.toggle("asc", isSorted && sortDir === "asc");
        }
        if (bdg) {
          if (set) {
            bdg.textContent = String(set.size);
            bdg.classList.remove("hidden");
          } else {
            bdg.classList.add("hidden");
          }
        }
      });
      container.querySelectorAll("[data-sort-col]").forEach((btn) => {
        const k = btn.dataset.sortCol;
        const isSorted = sortKey === k;
        const sortInd = btn.querySelector(`[data-sort-ind="${CSS.escape(k)}"]`);
        btn.classList.toggle("active", isSorted);
        if (sortInd) {
          sortInd.classList.toggle("idle", !isSorted);
          sortInd.classList.toggle("asc", isSorted && sortDir === "asc");
        }
      });
    }

    container.querySelectorAll("[data-sort-col]").forEach((btn) => {
      btn.onclick = () => {
        const k = btn.dataset.sortCol;
        if (sortKey !== k) {
          sortKey = k;
          sortDir = "desc";
        } else if (sortDir === "desc") {
          sortDir = "asc";
        } else {
          sortKey = "";
          sortDir = "desc";
        }
        page = 1;
        persistDt();
        syncHeaderBadges();
        if (serverSide) triggerServerQuery();
        else render();
      };
    });

    function openColFilterPopover(col, anchorBtn) {
      closeColFilterPop();
      const hasServerFacet = serverSide && serverFacets && Array.isArray(serverFacets[col.key]);
      let distinctVals;
      if (hasServerFacet) {
        distinctVals = serverFacets[col.key].map(([v, cnt]) => [String(v ?? "(空白)"), Number(cnt || 0)]);
      } else {
        const otherFiltered = serverSide
          ? allRows
          : allRows.filter((r) => {
              for (const [k, allowed] of colFilters.entries()) {
                if (k === col.key) continue;
                const cObj = columns.find((x) => x.key === k);
                if (cObj && !allowed.has(getCellRaw(cObj, r))) return false;
              }
              return true;
            });
        const counts = new Map();
        otherFiltered.forEach((r) => {
          const val = getCellRaw(col, r);
          counts.set(val, (counts.get(val) || 0) + 1);
        });
        distinctVals = Array.from(counts.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
      }
      const currentAllowed = colFilters.get(col.key);
      const draftSet = new Set(currentAllowed ? Array.from(currentAllowed) : distinctVals.map(([v]) => v));

      const pop = document.createElement("div");
      pop.className = "col-flt-pop";
      pop.innerHTML = `
        <div class="col-flt-top">
          <span style="font-weight:600;">筛选：${esc(col.label)}</span>
          <div style="display:flex;gap:4px;">
            <button type="button" class="${sortKey === col.key && sortDir === "asc" ? "on" : ""}" data-cf-sort="asc">升序 ↑</button>
            <button type="button" class="${sortKey === col.key && sortDir === "desc" ? "on" : ""}" data-cf-sort="desc">降序 ↓</button>
          </div>
        </div>
        <input type="text" class="col-flt-search" placeholder="搜索本列可选项…" data-cf-q>
        <div class="col-flt-links">
          <span>${hasServerFacet ? `全库 ${distinctVals.length} 个去重值` : serverSide ? `本页 ${distinctVals.length} 值 · 排序全库生效` : `共 ${distinctVals.length} 个去重值`}</span>
          <div style="display:flex;gap:8px;">
            <button type="button" data-cf-all>全选</button>
            <button type="button" data-cf-none>清空</button>
          </div>
        </div>
        <div class="col-flt-list" data-cf-list></div>
        <div class="col-flt-foot">
          <button type="button" class="btn btn-sm" data-cf-reset>重置本列</button>
          <button type="button" class="btn btn-sm btn-primary" data-cf-apply>确定筛选</button>
        </div>`;

      document.body.appendChild(pop);
      _activeColPop = pop;
      const rect = anchorBtn.getBoundingClientRect();
      const vw = window.innerWidth;
      const popW = 252;
      let left = rect.left;
      if (left + popW > vw - 12) left = Math.max(12, vw - popW - 12);
      pop.style.left = left + "px";
      pop.style.top = Math.min(rect.bottom + 6, window.innerHeight - 360) + "px";
      openOverlayMenu(pop, anchorBtn, {
        placement: "bottom-start",
        toggleClass: null,
        openClass: "is-open",
        removeOnFinish: true,
      });

      const listEl = pop.querySelector("[data-cf-list]");
      const qInput = pop.querySelector("[data-cf-q]");

      function renderOpts() {
        const kw = qInput.value.trim().toLowerCase();
        const shown = kw ? distinctVals.filter(([v]) => v.toLowerCase().includes(kw)) : distinctVals;
        const capped = shown.slice(0, 200);
        listEl.innerHTML = capped.length
          ? capped
              .map(
                ([v, cnt]) => `
            <label class="col-flt-item">
              <input type="checkbox" data-cf-val="${esc(v)}" ${draftSet.has(v) ? "checked" : ""}>
              <span class="lbl" title="${esc(v)}">${esc(v)}</span>
              <span class="cnt">${cnt}</span>
            </label>`
              )
              .join("") +
            (shown.length > 200 ? `<div class="muted" style="font-size:11px;padding:4px 6px;">仅展示前 200 项，请输入关键词缩小范围</div>` : "")
          : `<div class="muted" style="padding:12px;text-align:center;font-size:12px;">无匹配项</div>`;
        listEl.querySelectorAll("[data-cf-val]").forEach((cb) => {
          cb.onchange = () => {
            if (cb.checked) draftSet.add(cb.dataset.cfVal);
            else draftSet.delete(cb.dataset.cfVal);
          };
        });
        enhanceCheckboxes(listEl);
      }

      renderOpts();
      qInput.oninput = renderOpts;
      qInput.onkeydown = (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          pop.querySelector("[data-cf-apply]")?.click();
        }
      };
      pop.querySelector("[data-cf-all]").onclick = () => {
        const kw = qInput.value.trim().toLowerCase();
        const shown = kw ? distinctVals.filter(([v]) => v.toLowerCase().includes(kw)) : distinctVals;
        if (kw) draftSet.clear();
        shown.forEach(([v]) => draftSet.add(v));
        renderOpts();
      };
      pop.querySelector("[data-cf-none]").onclick = () => {
        draftSet.clear();
        renderOpts();
      };
      pop.querySelectorAll("[data-cf-sort]").forEach((b) => {
        b.onclick = () => {
          sortKey = col.key;
          sortDir = b.dataset.cfSort;
          page = 1;
          persistDt();
          syncHeaderBadges();
          closeColFilterPop();
          if (serverSide) triggerServerQuery();
          else render();
        };
      });
      pop.querySelector("[data-cf-reset]").onclick = () => {
        colFilters.delete(col.key);
        page = 1;
        persistDt();
        syncHeaderBadges();
        closeColFilterPop();
        if (serverSide) triggerServerQuery();
        else render();
      };
      pop.querySelector("[data-cf-apply]").onclick = () => {
        const kw = qInput.value.trim().toLowerCase();
        let nextSet;
        if (kw) {
          // 与 Excel 列筛选一致：在弹出框内输入关键词后点「确定筛选」，仅保留当前搜索命中的已勾选项
          const shownVals = new Set(distinctVals.filter(([v]) => v.toLowerCase().includes(kw)).map(([v]) => v));
          nextSet = new Set(Array.from(draftSet).filter((v) => shownVals.has(v)));
        } else {
          nextSet = new Set(draftSet);
        }
        if (nextSet.size === 0 || nextSet.size === distinctVals.length) {
          if (nextSet.size === 0) colFilters.set(col.key, new Set());
          else colFilters.delete(col.key);
        } else {
          colFilters.set(col.key, nextSet);
        }
        page = 1;
        persistDt();
        syncHeaderBadges();
        closeColFilterPop();
        if (serverSide) triggerServerQuery();
        else render();
      };
      qInput.focus();
    }

    container.querySelectorAll("[data-flt-col]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const col = columns.find((c) => c.key === btn.dataset.fltCol);
        if (col) openColFilterPopover(col, btn);
      };
    });

    function getFiltered() {
      let list = allRows;
      if (colFilters.size > 0) {
        list = list.filter((r) => {
          for (const [k, allowed] of colFilters.entries()) {
            const cObj = columns.find((x) => x.key === k);
            if (cObj && !allowed.has(getCellRaw(cObj, r))) return false;
          }
          return true;
        });
      }
      if (searchVal) {
        list = list.filter((r) => {
          const keys = searchKeys.length ? searchKeys : Object.keys(r);
          return keys.some((k) => String(r[k] ?? "").toLowerCase().includes(searchVal));
        });
      }
      if (sortKey) {
        const col = columns.find((c) => c.key === sortKey);
        list = list.slice().sort((a, b) => {
          const av = col && col.sortVal ? col.sortVal(a) : a[sortKey];
          const bv = col && col.sortVal ? col.sortVal(b) : b[sortKey];
          if (typeof av === "number" && typeof bv === "number") return sortDir === "asc" ? av - bv : bv - av;
          return sortDir === "asc" ? String(av ?? "").localeCompare(String(bv ?? "")) : String(bv ?? "").localeCompare(String(av ?? ""));
        });
      }
      return list;
    }

    function render(animateRows = true) {
      let total, start, slice;
      if (serverSide) {
        total = Math.max(0, Number(serverTotal || 0));
        const totalPagesCalc = Math.max(1, Math.ceil(total / pageSize));
        if (page > totalPagesCalc) page = totalPagesCalc;
        if (page < 1) page = 1;
        start = (page - 1) * pageSize;
        slice = allRows;
      } else {
        const list = getFiltered();
        total = list.length;
        const totalPagesCalc = Math.max(1, Math.ceil(total / pageSize));
        if (page > totalPagesCalc) page = totalPagesCalc;
        if (page < 1) page = 1;
        start = (page - 1) * pageSize;
        slice = list.slice(start, start + pageSize);
      }
      const totalPages = Math.max(1, Math.ceil(total / pageSize));

      const updateCountText = () => {
        cntEl.textContent =
          `${total.toLocaleString()} 条` +
          (colFilters.size ? `（已启用 ${colFilters.size} 列筛选）` : "") +
          (selectable && selSet.size ? ` · 已选 ${selSet.size}` : "");
      };
      updateCountText();
      const colSpan = columns.length + (selectable ? 1 : 0);

      if (animateRows && !(motion && motion.prefersReducedMotion())) {
        bodyEl.classList.remove("bui-tbody-in");
        void bodyEl.offsetWidth;
        bodyEl.classList.add("bui-tbody-in");
      } else {
        bodyEl.classList.remove("bui-tbody-in");
      }

      if (!slice.length) {
        bodyEl.innerHTML = `<tr class="dt-empty-row"><td colspan="${colSpan}" style="text-align:center;padding:36px;color:var(--color-text-tertiary);">${esc(emptyText)}</td></tr>`;
      } else {
        bodyEl.innerHTML = slice
          .map((r, i) => {
            const rk = rowKey(r, start + i);
            const isSel = selectable && selSet.has(rk);
            return `<tr class="${isSel ? "is-sel" : ""}" data-rk="${esc(rk)}">
              ${selectable ? `<td class="col-chk"><input type="checkbox" class="dt-chk" data-dt-row="${esc(rk)}" ${isSel ? "checked" : ""}></td>` : ""}
              ${columns.map((c) => `<td class="${c.tdClass || ""}">${c.render ? c.render(r) : esc(r[c.key] ?? "-")}</td>`).join("")}
            </tr>`;
          })
          .join("");
      }

      if (selectable) {
        const chkAll = container.querySelector("[data-dt-all]");
        if (chkAll) {
          chkAll.checked = slice.length > 0 && slice.every((r, i) => selSet.has(rowKey(r, start + i)));
          chkAll.onchange = () => {
            slice.forEach((r, i) => {
              const rk = rowKey(r, start + i);
              if (chkAll.checked) selSet.add(rk);
              else selSet.delete(rk);
            });
            if (onSelectionChange) onSelectionChange(selSet);
            render();
          };
        }
        bodyEl.querySelectorAll("[data-dt-row]").forEach((cb) => {
          cb.onchange = () => {
            const rk = cb.dataset.dtRow;
            if (cb.checked) selSet.add(rk);
            else selSet.delete(rk);
            cb.closest("tr").classList.toggle("is-sel", cb.checked);
            updateCountText();
            if (onSelectionChange) onSelectionChange(selSet);
          };
        });
      }

      if (total === 0) {
        pagerEl.classList.add("hidden");
        pagerEl.innerHTML = "";
        enhanceCheckboxes(container);
        if (opts.onAfterRender) opts.onAfterRender(bodyEl, slice);
        return;
      }
      pagerEl.classList.remove("hidden");
      const from = total ? start + 1 : 0;
      const to = total ? Math.min(total, start + (serverSide ? slice.length : pageSize)) : 0;
      const btns = [];
      const addBtn = (pNo, lbl = String(pNo)) =>
        btns.push(`<button type="button" class="dt-pg-btn ${pNo === page ? "on" : ""}" data-pg="${pNo}">${lbl}</button>`);
      if (totalPages <= 7) {
        for (let i = 1; i <= totalPages; i++) addBtn(i);
      } else {
        addBtn(1);
        if (page > 3) btns.push(`<span class="muted" style="padding:0 4px;">…</span>`);
        for (let i = Math.max(2, page - 1); i <= Math.min(totalPages - 1, page + 1); i++) addBtn(i);
        if (page < totalPages - 2) btns.push(`<span class="muted" style="padding:0 4px;">…</span>`);
        addBtn(totalPages);
      }
      pagerEl.innerHTML = `
        <div class="dt-pager-left">
          <span>显示第 ${from.toLocaleString()} - ${to.toLocaleString()} 条，共 ${total.toLocaleString()} 条</span>
          <label class="dt-psize">
            <span>每页</span>
            <select data-dt-psize>
              ${sizeChoices.map((n) => `<option value="${n}" ${n === pageSize ? "selected" : ""}>${n} 条</option>`).join("")}
            </select>
          </label>
        </div>
        <div class="dt-pages">
          <button type="button" class="dt-pg-btn" data-pg="${page - 1}" ${page <= 1 ? "disabled" : ""}>上一页</button>
          ${btns.join("")}
          <button type="button" class="dt-pg-btn" data-pg="${page + 1}" ${page >= totalPages ? "disabled" : ""}>下一页</button>
          ${
            totalPages > 1
              ? `<span class="dt-jump">跳至 <input type="number" min="1" max="${totalPages}" value="${page}" data-dt-jump aria-label="跳转页码"> / ${totalPages.toLocaleString()} 页</span>`
              : ""
          }
        </div>`;
      pagerEl.querySelector("[data-dt-psize]").onchange = (e) => {
        pageSize = Number(e.target.value) || 20;
        page = 1;
        persistDt();
        if (serverSide) triggerServerQuery();
        else render();
      };
      pagerEl.querySelectorAll("[data-pg]").forEach((b) => {
        b.onclick = () => {
          const np = Number(b.dataset.pg);
          if (np >= 1 && np <= totalPages && np !== page) {
            page = np;
            if (serverSide) triggerServerQuery();
            else render();
          }
        };
      });
      const jumpInp = pagerEl.querySelector("[data-dt-jump]");
      if (jumpInp) {
        const doJump = () => {
          let np = parseInt(jumpInp.value, 10);
          if (Number.isNaN(np)) {
            jumpInp.value = String(page);
            return;
          }
          np = Math.max(1, Math.min(totalPages, np));
          jumpInp.value = String(np);
          if (np !== page) {
            page = np;
            if (serverSide) triggerServerQuery();
            else render();
          }
        };
        jumpInp.onkeydown = (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            doJump();
          }
        };
        jumpInp.onchange = doJump;
      }
      enhanceCheckboxes(container);
      if (opts.onAfterRender) opts.onAfterRender(bodyEl, slice);
    }

    const setRows = (nr, setOpts = {}) => {
      allRows = (nr || []).slice();
      if (serverSide) {
        if (setOpts.total !== undefined && setOpts.total !== null) serverTotal = Number(setOpts.total) || 0;
        if (setOpts.page !== undefined && setOpts.page !== null) page = Math.max(1, Number(setOpts.page) || 1);
        if (setOpts.facets && typeof setOpts.facets === "object") serverFacets = setOpts.facets;
      }
      if (setOpts.clearFilters) {
        colFilters.clear();
        persistDt();
      }
      syncHeaderBadges();
      if (!setOpts.preserveState && setOpts.page === undefined) page = 1;
      render(!setOpts.preserveState);
    };

    const clearColFilters = (optsClear = {}) => {
      colFilters.clear();
      searchVal = "";
      if (sf) sf.setValue("");
      sortKey = "";
      page = 1;
      persistDt();
      syncHeaderBadges();
      if (!optsClear.silent) {
        if (serverSide) triggerServerQuery();
        else render();
      }
    };

    syncHeaderBadges();
    const apiHandle = {
      setRows,
      render,
      clearColFilters,
      getState: getQueryState,
      setPage: (p) => { page = Math.max(1, Number(p) || 1); },
      getSearch: () => (sf ? sf.getValue() : ""),
      getFilteredRows: () => (serverSide ? allRows.slice() : getFiltered()),
    };
    if (onMountControls) onMountControls(container, apiHandle);
    render();
    return apiHandle;
  }

  // ==================== BoardUI Modal, Confirm & Prompt (300ms enter/exit, collision-safe) ====================
  let _activeModalCloseCb = null;

  function closeModal() {
    closeAllFloatingPops();
    const root = $("#modal-root");
    if (!root) return;
    const mask = root.querySelector(".bui-modal-backdrop:not([data-exiting='true']), .modal-mask:not([data-exiting='true'])");
    if (!mask) return;

    mask.dataset.exiting = "true";
    mask.classList.add("leaving");
    mask.style.pointerEvents = "none";

    const cb = _activeModalCloseCb;
    _activeModalCloseCb = null;
    if (typeof cb === "function") cb();

    const prevFocus = mask._prevFocus;
    const finishClose = () => {
      if (mask._exitTimer) {
        clearTimeout(mask._exitTimer);
        mask._exitTimer = null;
      }
      if (mask.isConnected) mask.remove();
      const hasActiveModal = !!root.querySelector(".bui-modal-backdrop:not([data-exiting='true']), .modal-mask:not([data-exiting='true'])");
      const hasActiveDrawer = !!$("#drawer-root")?.querySelector(".bui-drawer-backdrop:not([data-exiting='true'])");
      if (!hasActiveModal && !hasActiveDrawer) document.body.classList.remove("no-scroll");
      if (prevFocus && prevFocus.isConnected && !hasActiveModal) {
        try { prevFocus.focus(); } catch (_) {}
      }
    };

    if (motion && motion.prefersReducedMotion()) {
      finishClose();
      return;
    }

    const panel = mask.querySelector(".bui-modal, .modal");
    const onEnd = (ev) => {
      if (ev.target === panel || ev.target === mask) {
        mask.removeEventListener("animationend", onEnd);
        finishClose();
      }
    };
    mask.addEventListener("animationend", onEnd);
    mask._exitTimer = setTimeout(finishClose, 320);
  }

  function openModal(optsOrHtml, wideArg = false) {
    closeAllFloatingPops();
    const root = $("#modal-root");
    if (!root) return null;

    if (_activeModalCloseCb) {
      const prevCb = _activeModalCloseCb;
      _activeModalCloseCb = null;
      try { prevCb(); } catch (_) {}
    }
    root.querySelectorAll(".bui-modal-backdrop, .modal-mask").forEach((el) => {
      if (el._exitTimer) clearTimeout(el._exitTimer);
      el.remove();
    });

    const prevFocus = document.activeElement;
    let sizeClass = "";
    let bodyHtml = "";
    let onClose = null;

    if (typeof optsOrHtml === "string") {
      sizeClass = wideArg ? "bui-modal-wide modal-wide" : "";
      bodyHtml = optsOrHtml;
    } else if (optsOrHtml && typeof optsOrHtml === "object") {
      const { title = "", subtitle = "", body = "", footer = "", size = "md", onClose: cb = null } = optsOrHtml;
      onClose = cb;
      if (size === "sm") sizeClass = "bui-modal-sm";
      else if (size === "lg" || size === "wide") sizeClass = "bui-modal-wide modal-wide";
      bodyHtml = `
        ${title ? `<h2>${esc(title)}</h2>` : ""}
        ${subtitle ? `<p class="bui-modal-sub">${esc(subtitle)}</p>` : ""}
        <div class="bui-modal-body">${body}</div>
        ${footer ? `<div class="modal-foot">${footer}</div>` : ""}`;
    }

    _activeModalCloseCb = onClose;
    const mask = document.createElement("div");
    mask.className = "bui-modal-backdrop modal-mask";
    mask.id = "m-mask";
    mask.innerHTML = `
      <div class="bui-modal modal ${sizeClass}" role="dialog" aria-modal="true">
        <button class="bui-modal-x modal-x" id="m-close" type="button" aria-label="关闭">${ICONS.x}</button>
        ${bodyHtml}
      </div>`;
    mask._prevFocus = prevFocus;
    root.appendChild(mask);
    enhanceCheckboxes(mask);
    document.body.classList.add("no-scroll");
    $("#m-close").onclick = closeModal;
    mask.onclick = (e) => {
      if (e.target === mask) closeModal();
    };
    return {
      el: mask.querySelector(".bui-modal"),
      close: closeModal,
    };
  }

  function openConfirmModal({ title = "确认操作", message = "", detail = "", confirmText = "确认", cancelText = "取消", tone = "primary" } = {}) {
    return new Promise((resolve) => {
      let settled = false;
      const done = (val) => {
        if (settled) return;
        settled = true;
        closeModal();
        resolve(val);
      };
      const btnClass = tone === "danger" ? "btn-danger" : "btn-primary";
      openModal({
        title,
        size: "sm",
        body: `
          <div style="font-size:13.5px;line-height:1.65;color:var(--color-text-primary);white-space:pre-line;">${esc(message)}</div>
          ${detail ? `<div style="margin-top:8px;font-size:12.5px;color:var(--color-text-secondary);white-space:pre-line;">${esc(detail)}</div>` : ""}`,
        footer: `
          <button type="button" class="btn" id="cfm-cancel">${esc(cancelText)}</button>
          <button type="button" class="btn ${btnClass}" id="cfm-ok">${esc(confirmText)}</button>`,
        onClose: () => {
          if (!settled) {
            settled = true;
            resolve(false);
          }
        },
      });
      $("#cfm-cancel").onclick = () => done(false);
      $("#cfm-ok").onclick = () => done(true);
      $("#cfm-ok").focus();
    });
  }

  function openPromptModal({
    title = "请输入",
    message = "",
    label = "",
    placeholder = "",
    defaultValue = "",
    inputType = "text",
    autocomplete = "off",
    required = false,
    minLength = 0,
    confirmText = "确认",
    cancelText = "取消",
    tone = "primary",
  } = {}) {
    return new Promise((resolve) => {
      let settled = false;
      const done = (val) => {
        if (settled) return;
        settled = true;
        closeModal();
        resolve(val);
      };
      const btnClass = tone === "danger" ? "btn-danger" : "btn-primary";
      openModal({
        title,
        size: "sm",
        body: `
          ${message ? `<p style="margin:0 0 12px;font-size:13.5px;color:var(--color-text-secondary);line-height:1.55;">${esc(message)}</p>` : ""}
          <label class="field" style="margin-bottom:4px;">
            ${label ? `<span>${esc(label)}${required ? " <b>*</b>" : ""}</span>` : ""}
            <input type="${esc(inputType)}" id="pmt-inp" value="${esc(defaultValue)}" placeholder="${esc(placeholder)}" autocomplete="${esc(autocomplete)}">
          </label>
          <div id="pmt-err" class="field-tip warn hidden"></div>`,
        footer: `
          <button type="button" class="btn" id="pmt-cancel">${esc(cancelText)}</button>
          <button type="button" class="btn ${btnClass}" id="pmt-ok">${esc(confirmText)}</button>`,
        onClose: () => {
          if (!settled) {
            settled = true;
            resolve(null);
          }
        },
      });
      const inp = $("#pmt-inp");
      const errEl = $("#pmt-err");
      const submit = () => {
        const val = inp.value.trim();
        if (required && !val) {
          errEl.textContent = "此项为必填内容，请填写后再提交";
          errEl.classList.remove("hidden");
          inp.focus();
          return;
        }
        if (minLength > 0 && val.length < minLength) {
          errEl.textContent = `输入长度至少需要 ${minLength} 个字符`;
          errEl.classList.remove("hidden");
          inp.focus();
          return;
        }
        done(val);
      };
      $("#pmt-cancel").onclick = () => done(null);
      $("#pmt-ok").onclick = submit;
      inp.onkeydown = (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          submit();
        }
      };
      setTimeout(() => { inp.focus(); inp.select(); }, 30);
    });
  }

  // ==================== BoardUI Right Drawer (300ms enter/exit, collision-safe) ====================
  let _activeDrawerCloseCb = null;

  function closeDrawer() {
    closeAllFloatingPops();
    const root = $("#drawer-root");
    if (!root) return;
    const backdrop = root.querySelector(".bui-drawer-backdrop:not([data-exiting='true'])");
    if (!backdrop) return;

    backdrop.dataset.exiting = "true";
    backdrop.classList.add("leaving");
    backdrop.style.pointerEvents = "none";

    const cb = _activeDrawerCloseCb;
    _activeDrawerCloseCb = null;
    if (typeof cb === "function") cb();

    const prevFocus = backdrop._prevFocus;
    const finishClose = () => {
      if (backdrop._exitTimer) {
        clearTimeout(backdrop._exitTimer);
        backdrop._exitTimer = null;
      }
      if (backdrop.isConnected) backdrop.remove();
      const hasActiveModal = !!$("#modal-root")?.querySelector(".bui-modal-backdrop:not([data-exiting='true']), .modal-mask:not([data-exiting='true'])");
      const hasActiveDrawer = !!root.querySelector(".bui-drawer-backdrop:not([data-exiting='true'])");
      if (!hasActiveModal && !hasActiveDrawer) document.body.classList.remove("no-scroll");
      if (prevFocus && prevFocus.isConnected && !hasActiveDrawer && !hasActiveModal) {
        try { prevFocus.focus(); } catch (_) {}
      }
    };

    if (motion && motion.prefersReducedMotion()) {
      finishClose();
      return;
    }

    const panel = backdrop.querySelector(".bui-drawer");
    const onEnd = (ev) => {
      if (ev.target === panel || ev.target === backdrop) {
        backdrop.removeEventListener("animationend", onEnd);
        finishClose();
      }
    };
    backdrop.addEventListener("animationend", onEnd);
    backdrop._exitTimer = setTimeout(finishClose, 320);
  }

  function openDrawer({ title = "", subtitle = "", size = "md", body = "", footer = "", onClose = null } = {}) {
    closeAllFloatingPops();
    const root = $("#drawer-root");
    if (!root) return null;

    if (_activeDrawerCloseCb) {
      const prevCb = _activeDrawerCloseCb;
      _activeDrawerCloseCb = null;
      try { prevCb(); } catch (_) {}
    }
    root.querySelectorAll(".bui-drawer-backdrop").forEach((el) => {
      if (el._exitTimer) clearTimeout(el._exitTimer);
      el.remove();
    });

    const prevFocus = document.activeElement;
    const sizeCls = ["sm", "md", "lg", "xl"].includes(size) ? `bui-drawer-${size}` : "bui-drawer-md";
    _activeDrawerCloseCb = onClose;

    const backdrop = document.createElement("div");
    backdrop.className = "bui-drawer-backdrop";
    backdrop.id = "d-mask";
    backdrop.innerHTML = `
      <aside class="bui-drawer ${sizeCls}" role="dialog" aria-modal="true">
        <div class="bui-drawer-head">
          <div style="min-width:0;flex:1;">
            <h2 class="bui-drawer-title">${esc(title)}</h2>
            ${subtitle ? `<div class="bui-drawer-sub">${esc(subtitle)}</div>` : ""}
          </div>
          <button type="button" class="icon-btn" id="d-close" aria-label="关闭抽屉">${ICONS.x}</button>
        </div>
        <div class="bui-drawer-body" id="d-body">${body}</div>
        ${footer ? `<div class="bui-drawer-foot" id="d-foot">${footer}</div>` : ""}
      </aside>`;
    backdrop._prevFocus = prevFocus;
    root.appendChild(backdrop);
    enhanceCheckboxes(backdrop);

    document.body.classList.add("no-scroll");
    $("#d-close").onclick = closeDrawer;
    backdrop.onclick = (e) => {
      if (e.target === backdrop) closeDrawer();
    };
    return {
      el: backdrop.querySelector(".bui-drawer"),
      bodyEl: $("#d-body"),
      footEl: $("#d-foot"),
      close: closeDrawer,
    };
  }

  // ==================== BoardUI Command Palette (Ctrl+K, 200ms enter/exit, height morph) ====================
  let _cmdkBackdrop = null;
  let _cmdkPrevFocus = null;

  function closeCommandPalette() {
    const bd = _cmdkBackdrop;
    if (!bd || bd.dataset.exiting === "true") return;

    bd.dataset.exiting = "true";
    bd.classList.add("leaving");
    bd.style.pointerEvents = "none";
    try { bd.inert = true; } catch (_) {}

    const prevFocus = _cmdkPrevFocus;
    _cmdkPrevFocus = null;
    if (prevFocus && prevFocus.isConnected) {
      try { prevFocus.focus(); } catch (_) {}
    }

    const finishClose = () => {
      if (bd._exitTimer) {
        clearTimeout(bd._exitTimer);
        bd._exitTimer = null;
      }
      if (bd.dataset.exiting !== "true") return;
      if (bd.isConnected) bd.remove();
      if (_cmdkBackdrop === bd) _cmdkBackdrop = null;
    };

    if (motion && motion.prefersReducedMotion()) {
      finishClose();
      return;
    }

    const panel = bd.querySelector(".bui-cmdk");
    const onEnd = (ev) => {
      if (ev.target === panel) {
        bd.removeEventListener("animationend", onEnd);
        finishClose();
      }
    };
    bd.addEventListener("animationend", onEnd);
    bd._exitTimer = setTimeout(finishClose, 220);
  }

  function openCommandPalette() {
    if (!state.user) return;
    closeAllFloatingPops();
    if (_cmdkBackdrop) {
      if (_cmdkBackdrop.dataset.exiting === "true") {
        const bd = _cmdkBackdrop;
        if (bd._exitTimer) {
          clearTimeout(bd._exitTimer);
          bd._exitTimer = null;
        }
        delete bd.dataset.exiting;
        bd.classList.remove("leaving");
        bd.style.pointerEvents = "";
        try { bd.inert = false; } catch (_) {}
        _cmdkPrevFocus = document.activeElement;
        const panel = bd.querySelector(".bui-cmdk");
        if (motion) {
          motion.cancelExit(bd);
          motion.cancelExit(panel);
          motion.animateEnter(bd, [{ opacity: 0 }, { opacity: 1 }], { duration: 150, easing: "ease-out" });
          motion.animateEnter(
            panel,
            [
              { opacity: 0, transform: "translateY(10px) scale(0.98)", filter: "blur(4px)" },
              { opacity: 1, transform: "translateY(0) scale(1)", filter: "blur(0px)" },
            ],
            { duration: 200, easing: "ease-out" }
          );
        }
        const inp = bd.querySelector("#cmdk-input");
        if (inp) setTimeout(() => inp.focus(), 10);
        return;
      }
      closeCommandPalette();
      return;
    }

    _cmdkPrevFocus = document.activeElement;

    const navDefs = [
      { id: "dashboard", label: "概览看板", group: "日常业务", ic: ICONS.dashboard },
      { id: "inventory", label: "物料库存详情", group: "日常业务", ic: ICONS.inventory },
      { id: "picking", label: "领料申请与提单", group: "日常业务", ic: ICONS.picking },
      { id: "print-center", label: "文件打印申请", group: "日常业务", ic: ICONS.printer },
      { id: "reservations", label: "项目预留调控", group: "日常业务", ic: ICONS.reservations },
      {
        id: hasPerm("unposted") ? "unposted" : "sap-picking",
        routeGuard: "unposted",
        label: "SAP 领料与卡单",
        group: "监控协同",
        ic: ICONS.sapPicking,
      },
      { id: "borrows", label: "特批借调审批", group: "监控协同", ic: ICONS.borrows },
      { id: "audit", label: "领料留痕与预警", group: "监控协同", ic: ICONS.audit },
      { id: "rpa-monitor", label: "SAP 自动监控", group: "监控协同", ic: ICONS.bot },
      { id: "sync", label: "数据导入与同步", group: "系统治理", ic: ICONS.sync },
      { id: "users", label: "账号与权限管理", group: "系统治理", ic: ICONS.users },
      { id: "backup", label: "基础字典与热备份", group: "系统治理", ic: ICONS.backup },
    ].filter((it) => (it.routeGuard ? canAccessRoute(it.routeGuard) : canAccessRoute(it.id)));

    const locActions = [
      { loc: "1001", label: "切换库位：1001 键合原材料库" },
      { loc: "1004", label: "切换库位：1004 湿法清洗库" },
      { loc: "1010", label: "切换库位：1010 质检返修库" },
      { loc: "ALL", label: "切换库位：全部存储地点" },
    ];

    const backdrop = document.createElement("div");
    backdrop.className = "bui-cmdk-backdrop";
    backdrop.innerHTML = `
      <div class="bui-cmdk" role="dialog" aria-modal="true" aria-label="命令面板">
        <div class="bui-cmdk-input-row">
          ${ICONS.search}
          <input type="text" id="cmdk-input" placeholder="输入模块名称、库位，或输入物料编码按 Enter 检索…" autocomplete="off">
          <button type="button" class="bui-cmdk-clear" id="cmdk-clear" tabindex="-1" aria-label="清除输入">${ICONS.x}</button>
          <kbd style="font-size:11px;color:var(--color-text-tertiary);border:1px solid var(--color-separator-border);border-radius:4px;padding:1px 5px;">ESC</kbd>
        </div>
        <div class="bui-cmdk-list" id="cmdk-list">
          <div class="bui-cmdk-glow" id="cmdk-glow" aria-hidden="true"></div>
          <div id="cmdk-items"></div>
        </div>
        <div class="bui-cmdk-foot">
          <span>↑↓ 选择 · Enter 执行</span>
          <span>⌘K / Ctrl+K</span>
        </div>
      </div>`;
    document.body.appendChild(backdrop);
    _cmdkBackdrop = backdrop;

    const inp = backdrop.querySelector("#cmdk-input");
    const clrBtn = backdrop.querySelector("#cmdk-clear");
    const listEl = backdrop.querySelector("#cmdk-list");
    const itemsEl = backdrop.querySelector("#cmdk-items");
    const glowEl = backdrop.querySelector("#cmdk-glow");
    let activeIdx = 0;
    let currentActions = [];
    let glowShown = false;
    let listHeightTimer = null;

    function placeGlow(rowEl) {
      if (!glowEl) return;
      if (!rowEl || !rowEl.isConnected) {
        glowEl.style.opacity = "0";
        glowShown = false;
        return;
      }
      const geometry = `translate(${rowEl.offsetLeft}px, ${rowEl.offsetTop}px)`;
      if (!glowShown) {
        glowEl.style.transition = "none";
        glowEl.style.transform = geometry;
        glowEl.style.width = `${rowEl.offsetWidth}px`;
        glowEl.style.height = `${rowEl.offsetHeight}px`;
        void glowEl.offsetHeight;
        glowEl.style.transition = "";
      }
      glowEl.style.transform = geometry;
      glowEl.style.width = `${rowEl.offsetWidth}px`;
      glowEl.style.height = `${rowEl.offsetHeight}px`;
      glowEl.style.opacity = "1";
      glowShown = true;
    }

    function runAction(act) {
      closeCommandPalette();
      if (!act) return;
      act.run();
    }

    function renderList(animateItems = true) {
      const q = inp.value.trim();
      if (clrBtn) clrBtn.classList.toggle("has-val", inp.value.length > 0);
      const ql = q.toLowerCase();
      currentActions = [];
      let html = "";

      const matchedNav = navDefs
        .filter((n) => !ql || n.label.toLowerCase().includes(ql) || n.id.toLowerCase().includes(ql))
        .sort((a, b) => {
          if (!ql) return 0;
          const aL = a.label.toLowerCase();
          const aI = a.id.toLowerCase();
          const bL = b.label.toLowerCase();
          const bI = b.id.toLowerCase();
          const aScore = aL === ql || aI === ql ? 0 : aL.startsWith(ql) || aI.startsWith(ql) ? 1 : 2;
          const bScore = bL === ql || bI === ql ? 0 : bL.startsWith(ql) || bI.startsWith(ql) ? 1 : 2;
          return aScore - bScore;
        });
      if (matchedNav.length) {
        html += `<div class="bui-cmdk-group">页面导航</div>`;
        matchedNav.forEach((n) => {
          const idx = currentActions.length;
          currentActions.push({
            run: () => {
              if (PMCS.navigate) PMCS.navigate(n.id);
              else location.hash = "#" + n.id;
            },
          });
          html += `<button type="button" class="bui-cmdk-item" data-cmd-idx="${idx}">
            ${n.ic}
            <span>${esc(n.label)}</span>
            <span class="bui-cmdk-sub">${esc(n.group)}</span>
          </button>`;
        });
      }

      if (q && canAccessRoute("inventory")) {
        const idx = currentActions.length;
        currentActions.push({
          run: () => {
            state.pickQuery = q;
            setViewPref("view_inventory", { q });
            if (PMCS.navigate) PMCS.navigate("inventory");
          },
        });
        html += `<div class="bui-cmdk-group">物料检索</div>
          <button type="button" class="bui-cmdk-item" data-cmd-idx="${idx}">
            ${ICONS.search}
            <span>在「物料库存详情」中检索：<b>${esc(q)}</b></span>
            <span class="bui-cmdk-sub">Enter 跳转</span>
          </button>`;
      }

      const matchedLocs = locActions.filter((l) => !ql || l.label.toLowerCase().includes(ql) || l.loc.toLowerCase().includes(ql));
      if (matchedLocs.length) {
        html += `<div class="bui-cmdk-group">存储地点切换</div>`;
        matchedLocs.forEach((l) => {
          const idx = currentActions.length;
          currentActions.push({
            run: () => {
              saveUserLoc(l.loc);
              if (PMCS.renderRoute) PMCS.renderRoute();
            },
          });
          html += `<button type="button" class="bui-cmdk-item" data-cmd-idx="${idx}">
            ${ICONS.inventory}
            <span>${esc(l.label)}</span>
            <span class="bui-cmdk-sub">${state.storageLoc === l.loc ? "当前" : l.loc}</span>
          </button>`;
        });
      }

      const themeLabel = PMCS.getThemeMode && PMCS.getThemeMode() === "dark" ? "切换为浅色模式" : "切换为深色模式";
      if (!ql || "主题浅色深色模式theme".includes(ql) || themeLabel.includes(q)) {
        const idx = currentActions.length;
        currentActions.push({
          run: () => {
            const nextDark = !(PMCS.getThemeMode && PMCS.getThemeMode() === "dark");
            if (PMCS.applyThemeWithTransition) PMCS.applyThemeWithTransition(nextDark);
          },
        });
        html += `<div class="bui-cmdk-group">系统外观</div>
          <button type="button" class="bui-cmdk-item" data-cmd-idx="${idx}">
            ${PMCS.getThemeMode && PMCS.getThemeMode() === "dark" ? ICONS.sun : ICONS.moon}
            <span>${esc(themeLabel)}</span>
            <span class="bui-cmdk-sub">外观</span>
          </button>`;
      }

      if (!currentActions.length) {
        html = `<div class="muted" style="padding:20px;text-align:center;font-size:13px;">未找到匹配的命令</div>`;
      }

      const canMorph = animateItems && listEl && !(motion && motion.prefersReducedMotion());
      const prevH = canMorph ? listEl.getBoundingClientRect().height : 0;

      itemsEl.innerHTML = html;
      activeIdx = Math.min(activeIdx, Math.max(0, currentActions.length - 1));

      if (canMorph && prevH > 0) {
        listEl.style.height = "auto";
        const targetH = Math.min(360, listEl.scrollHeight);
        if (Math.abs(targetH - prevH) > 2) {
          listEl.style.height = `${prevH}px`;
          void listEl.offsetHeight;
          listEl.style.height = `${targetH}px`;
          if (listHeightTimer) clearTimeout(listHeightTimer);
          listHeightTimer = setTimeout(() => {
            listHeightTimer = null;
            if (listEl) listEl.style.height = "";
          }, 210);
        } else {
          listEl.style.height = "";
        }
      }

      if (animateItems && motion && !motion.prefersReducedMotion()) {
        itemsEl.querySelectorAll(".bui-cmdk-item").forEach((row, i) => {
          if (i < 12 && typeof row.animate === "function") {
            row.animate(
              [
                { opacity: 0, transform: "translateY(4px)" },
                { opacity: 1, transform: "translateY(0)" },
              ],
              { duration: 200, easing: "ease-out", fill: "both" }
            );
          }
        });
      }

      syncActive();

      itemsEl.querySelectorAll("[data-cmd-idx]").forEach((btn) => {
        btn.onclick = () => runAction(currentActions[Number(btn.dataset.cmdIdx)]);
        btn.onmouseenter = () => {
          activeIdx = Number(btn.dataset.cmdIdx);
          syncActive(false);
        };
      });
    }

    function syncActive(scrollIntoView = true) {
      let activeBtn = null;
      itemsEl.querySelectorAll("[data-cmd-idx]").forEach((btn) => {
        const on = Number(btn.dataset.cmdIdx) === activeIdx;
        btn.classList.toggle("active", on);
        if (on) activeBtn = btn;
      });
      if (activeBtn && scrollIntoView) activeBtn.scrollIntoView({ block: "nearest" });
      requestAnimationFrame(() => placeGlow(activeBtn));
    }

    listEl.addEventListener("mouseleave", () => {
      const activeBtn = itemsEl.querySelector(`[data-cmd-idx="${activeIdx}"]`);
      placeGlow(activeBtn);
    });

    if (clrBtn) {
      clrBtn.onmousedown = (e) => e.preventDefault();
      clrBtn.onclick = () => {
        inp.value = "";
        activeIdx = 0;
        renderList(true);
        inp.focus();
      };
    }

    renderList(false);
    inp.oninput = () => { activeIdx = 0; renderList(true); };
    inp.onkeydown = (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (currentActions.length) { activeIdx = (activeIdx + 1) % currentActions.length; syncActive(); }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (currentActions.length) { activeIdx = (activeIdx - 1 + currentActions.length) % currentActions.length; syncActive(); }
      } else if (e.key === "Enter") {
        e.preventDefault();
        runAction(currentActions[activeIdx]);
      } else if (e.key === "Escape") {
        e.preventDefault();
        closeCommandPalette();
      }
    };
    backdrop.onclick = (e) => {
      if (e.target === backdrop) closeCommandPalette();
    };
    setTimeout(() => inp.focus(), 10);
  }

  // ==================== Material Suggest Floating Popover ====================
  function attachMaterialSuggest(inputEl, opts = {}) {
    if (!inputEl) return;
    inputEl.setAttribute("data-mat-sug-input", "1");
    inputEl.setAttribute("autocomplete", "off");
    let timer = null;
    let lastReqId = 0;
    let activeItems = [];
    let activeIdx = -1;

    function syncActiveItem(shouldScroll = false) {
      if (!_activeMatPop || _activeMatPop._ownerInput !== inputEl || !_activeMatPop.isConnected) return;
      _activeMatPop.querySelectorAll("[data-ms-idx]").forEach((el) => {
        const isAct = Number(el.dataset.msIdx) === activeIdx;
        el.classList.toggle("is-active", isAct);
        if (isAct && shouldScroll) {
          el.scrollIntoView({ block: "nearest" });
        }
      });
    }

    function selectItem(item) {
      if (!item) return;
      activeItems = [];
      activeIdx = -1;
      closeMatSuggestPop();
      if (opts.onSelect) opts.onSelect(item);
      else {
        inputEl.value = item.design_code;
        inputEl.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }

    function highlight(text, kw) {
      const s = esc(text || "");
      if (!kw) return s;
      const safeKw = kw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      return s.replace(new RegExp(`(${safeKw})`, "ig"), '<span class="mat-sug-hl">$1</span>');
    }

    function positionPop(pop) {
      if (!inputEl.isConnected) {
        closeMatSuggestPop();
        return false;
      }
      const rect = inputEl.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      if ((rect.width === 0 && rect.height === 0) || rect.bottom < 0 || rect.top > vh) {
        closeMatSuggestPop();
        return false;
      }
      const modalBody = inputEl.closest(".bui-modal-body");
      if (modalBody && modalBody.scrollHeight > modalBody.clientHeight + 2) {
        const bodyRect = modalBody.getBoundingClientRect();
        if (rect.bottom <= bodyRect.top + 4 || rect.top >= bodyRect.bottom - 4) {
          closeMatSuggestPop();
          return false;
        }
      }

      const popW = Math.min(Math.max(rect.width, 540), vw - 24);
      let left = rect.left;
      if (left + popW > vw - 12) left = Math.max(12, vw - popW - 12);
      pop.style.width = popW + "px";
      pop.style.left = left + "px";
      pop.style.display = "flex";
      pop.style.flexDirection = "column";

      const listEl = pop.querySelector(".mat-sug-list");
      const vpBelow = Math.max(0, vh - rect.bottom - 18);
      const vpAbove = Math.max(0, rect.top - 18);

      if (opts.preferPlacement === "bottom") {
        if (vpBelow < 140 && vpAbove > vpBelow) {
          const maxH = Math.min(340, vpAbove);
          pop.style.bottom = vh - rect.top + 6 + "px";
          pop.style.top = "auto";
          pop.style.maxHeight = maxH + "px";
          if (listEl) listEl.style.maxHeight = Math.max(40, maxH - 68) + "px";
        } else {
          const maxH = Math.min(340, vpBelow);
          pop.style.top = rect.bottom + 6 + "px";
          pop.style.bottom = "auto";
          pop.style.maxHeight = maxH + "px";
          if (listEl) listEl.style.maxHeight = Math.max(40, maxH - 68) + "px";
        }
        return true;
      }

      const modal = inputEl.closest(".bui-modal, .modal");
      const modalFoot = modal ? modal.querySelector(".bui-modal-foot, .modal-foot, .form-actions") : null;
      const belowLimit = modalFoot ? Math.min(vh - 12, modalFoot.getBoundingClientRect().top - 8) : vh - 12;
      const availBelow = Math.min(vpBelow, Math.max(0, belowLimit - rect.bottom - 6));
      const availAbove = vpAbove;

      if (availBelow < 220 && availAbove > availBelow) {
        const maxH = Math.min(340, availAbove);
        pop.style.bottom = vh - rect.top + 6 + "px";
        pop.style.top = "auto";
        pop.style.maxHeight = maxH + "px";
        if (listEl) listEl.style.maxHeight = Math.max(40, maxH - 68) + "px";
      } else {
        const maxH = Math.min(340, availBelow);
        pop.style.top = rect.bottom + 6 + "px";
        pop.style.bottom = "auto";
        pop.style.maxHeight = maxH + "px";
        if (listEl) listEl.style.maxHeight = Math.max(40, maxH - 68) + "px";
      }
      return true;
    }

    async function fetchAndShow(q) {
      if (!inputEl.isConnected) return;
      const reqId = ++lastReqId;
      const loc = opts.getLoc ? opts.getLoc() : state.storageLoc;
      const proj = opts.getProj ? opts.getProj() : state.pickProject;
      try {
        const res = await api(
          `/api/materials/suggest?q=${encodeURIComponent(q)}&storage_loc=${encodeURIComponent(loc)}&project_code=${encodeURIComponent(proj)}&limit=120`
        );
        if (reqId !== lastReqId || !inputEl.isConnected) return;
        const items = res.items || [];
        closeMatSuggestPop();
        const pop = document.createElement("div");
        pop.className = "mat-sug-pop";
        pop.innerHTML = `
          <div class="mat-sug-head">
            <span>${q ? `匹配 "${esc(q)}"` : "现货物料"} · 共 ${items.length} 项</span>
            <span class="muted">按物料编码</span>
          </div>
          <div class="mat-sug-cols">
            <span>物料编码</span>
            <span>物料名称</span>
            <span style="text-align:right;">库存状态</span>
          </div>
          <div class="mat-sug-list">
            ${
              items.length
                ? items
                    .map(
                      (m, idx) => `
                  <div class="mat-sug-item" data-ms-idx="${idx}">
                    <div class="mat-sug-c-code code-mat">${highlight(m.design_code, q)}</div>
                    <div class="mat-sug-c-name" data-tip="${esc(m.material_name || "-")}">${highlight(m.material_name || "-", q)}</div>
                    <div class="mat-sug-meta">
                      ${Chip("库 " + fmt(m.sap_qty), Number(m.sap_qty) > 0 ? "lime" : "gray", "caption")}
                      ${Number(m.open_po_qty) > 0 ? Chip("途 " + fmt(m.open_po_qty), "blue", "caption") : ""}
                      ${Number(m.other_reserved) > 0 ? Chip("预 " + fmt(m.other_reserved), "yellow", "caption") : ""}
                      ${Number(m.unposted_cnt) > 0 ? Chip("卡", "rose", "caption") : ""}
                    </div>
                  </div>`
                    )
                    .join("")
                : `<div style="padding:18px;text-align:center;color:var(--color-text-tertiary);font-size:12.5px;">暂无匹配项</div>`
            }
          </div>`;
        document.body.appendChild(pop);
        if (!positionPop(pop)) {
          pop.remove();
          return;
        }
        pop._ownerInput = inputEl;
        _activeMatPop = pop;
        activeItems = items;
        activeIdx = items.length ? 0 : -1;

        const modalBackdrop = inputEl.closest(".bui-modal-backdrop");
        const modalBody = inputEl.closest(".bui-modal-body");
        const onReposition = (ev) => {
          if (ev && ev.target instanceof Node && (ev.target === pop || pop.contains(ev.target))) return;
          if (!pop.isConnected || pop.dataset.exiting === "true") {
            cleanup();
            return;
          }
          positionPop(pop);
        };
        const cleanup = () => {
          window.removeEventListener("resize", onReposition);
          window.removeEventListener("scroll", onReposition, true);
          if (modalBackdrop) modalBackdrop.removeEventListener("scroll", onReposition);
          if (modalBody) modalBody.removeEventListener("scroll", onReposition);
        };
        window.addEventListener("resize", onReposition);
        window.addEventListener("scroll", onReposition, true);
        if (modalBackdrop) modalBackdrop.addEventListener("scroll", onReposition, { passive: true });
        if (modalBody) modalBody.addEventListener("scroll", onReposition, { passive: true });
        pop._cleanupListeners = cleanup;

        const origin = pop.style.bottom && pop.style.bottom !== "auto" ? "bottom left" : "top left";
        openOverlayMenu(pop, inputEl, {
          toggleClass: null,
          openClass: "is-open",
          removeOnFinish: true,
          origin,
        });

        pop.querySelectorAll("[data-ms-idx]").forEach((el) => {
          el.onmouseenter = () => {
            activeIdx = Number(el.dataset.msIdx);
            syncActiveItem(false);
          };
          el.onmousedown = (ev) => {
            ev.preventDefault();
            selectItem(items[Number(el.dataset.msIdx)]);
          };
        });
        syncActiveItem(false);
      } catch (_) {}
    }

    inputEl.addEventListener("input", () => {
      clearTimeout(timer);
      const q = inputEl.value.trim();
      timer = setTimeout(() => fetchAndShow(q), 160);
    });
    inputEl.addEventListener("focus", () => {
      clearTimeout(timer);
      const q = inputEl.value.trim();
      if (q || opts.showOnEmptyFocus) timer = setTimeout(() => fetchAndShow(q), 80);
    });
    inputEl.addEventListener("keydown", (e) => {
      const isPopOpen = _activeMatPop && _activeMatPop._ownerInput === inputEl && _activeMatPop.isConnected && _activeMatPop.dataset.exiting !== "true";
      if (e.key === "ArrowDown" && isPopOpen && activeItems.length) {
        e.preventDefault();
        activeIdx = (activeIdx + 1) % activeItems.length;
        syncActiveItem(true);
        return;
      }
      if (e.key === "ArrowUp" && isPopOpen && activeItems.length) {
        e.preventDefault();
        activeIdx = (activeIdx - 1 + activeItems.length) % activeItems.length;
        syncActiveItem(true);
        return;
      }
      if (e.key === "Enter" && isPopOpen && activeItems.length && activeIdx >= 0 && activeIdx < activeItems.length) {
        e.preventDefault();
        selectItem(activeItems[activeIdx]);
        return;
      }
      if (e.key === "Escape") {
        if (closeMatSuggestPop()) {
          activeItems = [];
          activeIdx = -1;
          e.preventDefault();
          e.stopPropagation();
        }
      }
    });
    inputEl.addEventListener("blur", () => {
      clearTimeout(timer);
      setTimeout(() => {
        if (document.activeElement !== inputEl) closeMatSuggestPop();
      }, 150);
    });
  }

  // ==================== File Dropzone Helper (Promise-driven SVG progress + .t-stagger) ====================
  function bindFileDropzone(el, onFile) {
    if (!el || typeof onFile !== "function") return;
    const fileInp = el.querySelector('input[type="file"]');
    let busy = false;
    let progressTimer = null;
    let resetTimer = null;

    if (!el.querySelector(".bui-dz-svg")) {
      const idleWrap = document.createElement("div");
      idleWrap.className = "bui-dz-idle t-stagger is-shown";
      const existing = Array.from(el.childNodes).filter((n) => n !== fileInp);
      existing.forEach((n) => {
        if (n.nodeType === 1) n.classList.add("t-stagger-line", `t-stagger-line--${Math.min(3, idleWrap.children.length + 1)}`);
        idleWrap.appendChild(n);
      });
      el.appendChild(idleWrap);

      const svgNs = "http://www.w3.org/2000/svg";
      const svg = document.createElementNS(svgNs, "svg");
      svg.setAttribute("aria-hidden", "true");
      svg.setAttribute("class", "bui-dz-svg");
      svg.setAttribute("preserveAspectRatio", "none");
      svg.innerHTML = `
        <rect class="bui-dz-track" x="1" y="1" rx="15" fill="none" stroke="var(--color-border-button-default)" stroke-width="2"></rect>
        <rect class="bui-dz-progress" x="1" y="1" rx="15" fill="none" stroke="var(--color-accent-400)" stroke-width="2" stroke-linecap="round" pathLength="100" stroke-dasharray="0 200"></rect>`;
      el.appendChild(svg);

      const pill = document.createElement("div");
      pill.className = "bui-dz-pill";
      pill.setAttribute("aria-hidden", "true");
      pill.textContent = "0%";
      el.appendChild(pill);

      const busyWrap = document.createElement("div");
      busyWrap.className = "bui-dz-busy t-stagger";
      busyWrap.innerHTML = `
        <span class="t-stagger-line t-stagger-line--1 ic-slot" style="width:36px;height:36px;border-radius:999px;background:var(--color-background-secondary-default);border:1px solid var(--color-border-button-default);color:var(--color-accent-600);">${ICONS.fileText}</span>
        <h4 class="t-stagger-line t-stagger-line--2" data-dz-fname style="margin:4px 0 0;max-width:90%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"></h4>
        <p class="t-stagger-line t-stagger-line--3" data-dz-status>正在上传并解析…</p>`;
      el.appendChild(busyWrap);

      const syncSvgGeo = () => {
        const rect = el.getBoundingClientRect();
        const w = Math.max(40, Math.round(rect.width || 360));
        const h = Math.max(40, Math.round(rect.height || 148));
        svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
        svg.querySelectorAll("rect").forEach((r) => {
          r.setAttribute("width", String(Math.max(10, w - 2)));
          r.setAttribute("height", String(Math.max(10, h - 2)));
        });
      };
      syncSvgGeo();
      if (typeof ResizeObserver === "function") {
        const ro = new ResizeObserver(syncSvgGeo);
        ro.observe(el);
        el._buiDzRo = ro;
      }
    }

    const idleWrap = el.querySelector(".bui-dz-idle");
    const busyWrap = el.querySelector(".bui-dz-busy");
    const progRect = el.querySelector(".bui-dz-progress");
    const pillEl = el.querySelector(".bui-dz-pill");
    const fnameEl = el.querySelector("[data-dz-fname]");
    const statusEl = el.querySelector("[data-dz-status]");

    const setProgress = (pct) => {
      const p = Math.max(0, Math.min(100, Math.round(pct)));
      if (progRect) progRect.setAttribute("stroke-dasharray", `${p >= 100 ? 102 : p} 200`);
      if (pillEl) pillEl.textContent = `${p}%`;
    };

    const resetIdle = () => {
      if (progressTimer) {
        clearInterval(progressTimer);
        progressTimer = null;
      }
      if (resetTimer) {
        clearTimeout(resetTimer);
        resetTimer = null;
      }
      busy = false;
      el.classList.remove("is-busy");
      if (busyWrap) {
        busyWrap.classList.remove("is-shown");
        busyWrap.classList.add("is-hiding");
      }
      if (idleWrap) {
        idleWrap.classList.remove("is-hiding");
        idleWrap.classList.add("is-shown");
      }
      setProgress(0);
    };

    const handleFile = async (file) => {
      if (!file || busy) return;
      if (resetTimer) {
        clearTimeout(resetTimer);
        resetTimer = null;
      }
      busy = true;
      el.classList.add("is-busy");
      if (fnameEl) fnameEl.textContent = file.name;
      if (statusEl) statusEl.textContent = "正在上传并解析…";
      if (idleWrap) {
        idleWrap.classList.remove("is-shown");
        idleWrap.classList.add("is-hiding");
      }
      if (busyWrap) {
        busyWrap.classList.remove("is-hiding");
        busyWrap.classList.add("is-shown");
      }

      let curPct = 8;
      setProgress(curPct);
      if (!(motion && motion.prefersReducedMotion())) {
        progressTimer = setInterval(() => {
          curPct = Math.min(92, curPct + Math.max(2, (92 - curPct) * 0.18));
          setProgress(curPct);
        }, 90);
      }

      let ok = true;
      try {
        await Promise.resolve(onFile(file));
        if (progressTimer) {
          clearInterval(progressTimer);
          progressTimer = null;
        }
        setProgress(100);
        if (statusEl) statusEl.textContent = "处理完成";
      } catch (err) {
        ok = false;
        if (statusEl) statusEl.textContent = "处理失败";
        throw err;
      } finally {
        if (progressTimer) {
          clearInterval(progressTimer);
          progressTimer = null;
        }
        const settleMs = motion && motion.prefersReducedMotion() ? 0 : ok ? 420 : 240;
        if (settleMs === 0 || !el.isConnected) {
          resetIdle();
        } else {
          resetTimer = setTimeout(resetIdle, settleMs);
        }
      }
    };

    el.onclick = (e) => {
      if (!busy && e.target.tagName !== "INPUT" && fileInp) fileInp.click();
    };
    el.ondragover = (e) => {
      e.preventDefault();
      if (!busy) el.classList.add("drag");
    };
    el.ondragleave = () => el.classList.remove("drag");
    el.ondrop = (e) => {
      e.preventDefault();
      el.classList.remove("drag");
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (f && !busy) handleFile(f).catch(() => {});
    };
    if (fileInp) {
      fileInp.onchange = () => {
        const f = fileInp.files && fileInp.files[0];
        fileInp.value = "";
        if (f && !busy) handleFile(f).catch(() => {});
      };
    }
  }

  // ==================== Shared SAP Helpers ====================
  async function fillSapSystemSelects() {
    let systems = [];
    let def = "";
    try {
      const r = await api("/api/rpa/sap-systems");
      systems = r.systems || [];
      def = r.default || "";
    } catch (e) {
      return;
    }
    ["rpa-sys", "rm-cfg-sys", "np-sys"].forEach((id) => {
      const sel = document.getElementById(id);
      if (!sel) return;
      const cur = (sel.value || "").trim();
      const opts = systems.map((s) => {
        const label = s.server ? `${s.name}（${s.systemid} ${s.server}）` : `${s.name}（${s.systemid}）`;
        return `<option value="${esc(s.name)}">${esc(label)}</option>`;
      });
      sel.innerHTML = `<option value="">（默认：${esc(def || "当前连接")}）</option>` + opts.join("");
      const want = cur || def;
      sel.value = systems.some((s) => s.name === want) ? want : "";
    });
  }

  function HelpTip(tip) {
    if (!tip) return "";
    return `<span class="help-tip" data-tip="${esc(tip)}" aria-label="${esc(tip)}">${ICONS.help}</span>`;
  }

  function CellStack(mainHtml, subHtml = "", opts = {}) {
    const mw = opts.maxWidth ? `max-width:${opts.maxWidth};` : "";
    const ttl = opts.title ? ` title="${esc(opts.title)}"` : "";
    const mCls = `cell-main${opts.mono ? " mono" : ""}`;
    const sCls = `cell-sub${opts.subMono ? " mono" : ""}`;
    return `<div class="cell-stack" style="${mw}"${ttl}>
      <div class="${mCls}">${mainHtml}</div>
      ${subHtml ? `<div class="${sCls}">${subHtml}</div>` : ""}
    </div>`;
  }

  function CellTrunc(text, opts = {}) {
    const raw = text == null || text === "" ? "-" : String(text);
    const mw = opts.maxWidth || "200px";
    const cls = [
      "cell-trunc",
      opts.mono ? "mono" : "",
      opts.muted ? "muted" : "",
      opts.strong ? "strong" : "",
    ].filter(Boolean).join(" ");
    const st = `max-width:${mw};${opts.strong ? "font-weight:600;color:var(--color-text-primary);" : ""}`;
    return `<span class="${cls}" style="${st}" title="${esc(raw)}">${esc(raw)}</span>`;
  }

  let _activeRowMenu = null;
  function closeRowActionMenu() {
    if (_activeRowMenu && _activeRowMenu.isConnected) {
      closeOverlayMenu(_activeRowMenu, { removeOnFinish: true, toggleClass: null, openClass: "is-open" });
    }
    _activeRowMenu = null;
  }

  function openRowActionMenu(triggerEl, items = []) {
    const valid = (items || []).filter(Boolean);
    if (!valid.length || !triggerEl) return;
    if (_activeRowMenu && _activeRowMenu._anchor === triggerEl && _activeRowMenu.isConnected) {
      closeRowActionMenu();
      return;
    }
    closeRowActionMenu();
    const pop = document.createElement("div");
    pop.className = "row-menu-pop";
    pop.style.position = "fixed";
    pop.style.zIndex = "990";
    pop._anchor = triggerEl;
    pop.innerHTML = valid
      .map((it, idx) => {
        if (it.sep) return `<div class="row-menu-sep"></div>`;
        const cls = `row-menu-item${it.danger ? " danger" : ""}`;
        const ic = it.icon || "";
        if (it.href) {
          const tgt = it.target ? ` target="${esc(it.target)}"` : "";
          const rel = it.target === "_blank" ? ` rel="noopener noreferrer"` : "";
          return `<a class="${cls}" href="${esc(it.href)}"${tgt}${rel} data-rm-idx="${idx}">${ic}<span>${esc(it.label)}</span></a>`;
        }
        return `<button type="button" class="${cls}" data-rm-idx="${idx}" ${it.disabled ? "disabled" : ""}>${ic}<span>${esc(it.label)}</span></button>`;
      })
      .join("");
    pop.querySelectorAll("[data-rm-idx]").forEach((el) => {
      el.addEventListener("click", (ev) => {
        const it = valid[Number(el.dataset.rmIdx)];
        closeRowActionMenu();
        if (it && typeof it.onClick === "function") {
          ev.preventDefault();
          it.onClick(ev);
        }
      });
    });
    document.body.appendChild(pop);
    const rc = triggerEl.getBoundingClientRect();
    const pw = pop.offsetWidth || 160;
    const ph = pop.offsetHeight || 120;
    const left = Math.max(8, Math.min(window.innerWidth - pw - 8, rc.right - pw));
    const top = rc.bottom + ph + 8 > window.innerHeight ? Math.max(8, rc.top - ph - 6) : rc.bottom + 6;
    pop.style.left = `${left}px`;
    pop.style.top = `${top}px`;
    _activeRowMenu = pop;
    openOverlayMenu(pop, triggerEl, {
      placement: "bottom-end",
      toggleClass: null,
      openClass: "is-open",
      removeOnFinish: true,
      onClose: () => {
        if (_activeRowMenu === pop) _activeRowMenu = null;
      },
    });
  }

  function renderSapPickPdfButtons(pickNo, hasPdf, plant = "3300", canExport = true, approvalStatus = "", extraFlags = null) {
    const pno = String(pickNo || "").trim();
    if (!pno) return `<span class="muted">-</span>`;
    const isDel = String(extraFlags?.deletedFlag || "").trim().toUpperCase() === "X";
    const isClosed = String(extraFlags?.closedFlag || "").trim().toUpperCase() === "X";
    if (isDel) {
      return Chip("已删除", "neutral", "caption", "该领料单在 SAP 中已标记删除 (X)，不可导出或打印");
    }
    if (hasPdf) {
      return `<div class="row-ops" style="justify-content:flex-start;">
        <a class="btn btn-xs btn-primary" href="javascript:void(0)" data-auth-href="/api/sap-picking/pdf/${encodeURIComponent(pno)}" data-auth-mode="open" data-auth-name="${esc(pno)}.pdf" data-tip="在线预览领料单 ${esc(pno)} PDF">PDF</a>
        <a class="btn-icon-sm" href="javascript:void(0)" data-auth-href="/api/sap-picking/pdf/${encodeURIComponent(pno)}?download=1" data-auth-mode="download" data-auth-name="${esc(pno)}.pdf" data-tip="下载 PDF">${ICONS.download}</a>
        ${canExport ? `<button type="button" class="btn-icon-sm" data-sap-print-paper="${esc(pno)}" data-sap-plant="${esc(plant || "3300")}" data-tip="打印纸质领料单 ${esc(pno)}（发送至实体打印机）">${ICONS.printer}</button>` : ""}
        ${isAdmin() && canExport ? `<button type="button" class="btn-icon-sm" data-sap-fetch="${esc(pno)}" data-sap-plant="${esc(plant || "3300")}" data-sap-force="1" data-tip="重新从 SAP 拉取最新 PDF">${ICONS.refresh}</button>` : ""}
      </div>`;
    }
    if (!canExport) {
      if (isClosed) {
        return Chip("已关闭", "neutral", "caption", "该领料单在 SAP 中已标记关闭 (X)");
      }
      const stTxt = String(approvalStatus || "").trim();
      const isRej = stTxt.includes("拒") || stTxt.includes("退回");
      const lbl = isRej ? "已拒绝" : "待审批";
      const tip = `仅审批通过（批准）并同步最新 SAP 领料单 Excel 后可导出或打印${stTxt ? `（当前：${stTxt}）` : ""}`;
      return Chip(lbl, isRej ? "rose" : "neutral", "caption", tip);
    }
    return `<div class="row-ops" style="justify-content:flex-start;">
      <button type="button" class="btn btn-xs btn-primary" data-sap-fetch="${esc(pno)}" data-sap-plant="${esc(plant || "3300")}" data-tip="调用 SAP 导出并查看 ${esc(pno)} PDF">导出查看</button>
      <button type="button" class="btn-icon-sm" data-sap-print-paper="${esc(pno)}" data-sap-plant="${esc(plant || "3300")}" data-tip="打印纸质领料单 ${esc(pno)}（无缓存时自动先拉取 PDF 再出纸）">${ICONS.printer}</button>
    </div>`;
  }

  function bindSapPickPdfButtons(containerEl, onReload) {
    if (!containerEl) return;
    containerEl.querySelectorAll("[data-sap-fetch]").forEach((btn) => {
      btn.onclick = async (ev) => {
        ev.preventDefault();
        const pickNo = (btn.dataset.sapFetch || "").trim();
        const plant = (btn.dataset.sapPlant || "3300").trim() || "3300";
        const force = btn.dataset.sapForce === "1";
        if (!pickNo || btn.disabled) return;
        const origHtml = btn.innerHTML;
        btn.disabled = true;
        btn.textContent = "调SAP中...";
        try {
          const res = await api(`/api/sap-picking/fetch-pdf/${encodeURIComponent(pickNo)}`, {
            method: "POST",
            body: { plant, force },
          });
          if (res.status === "READY") {
            toast(`领料单 ${pickNo} 已就绪，正在打开预览`, "ok");
            PMCS.openAuthedFile(`/api/sap-picking/pdf/${encodeURIComponent(pickNo)}`, `${pickNo}.pdf`).catch((err) => toast(err.message || "预览失败", "error"));
            if (typeof onReload === "function") onReload();
            return;
          }
          toast(res.message || `已通知 SAP 导出领料单 ${pickNo}，请稍候...`, "ok");
          const deadline = Date.now() + 240000;
          let finished = false;
          let netErrCount = 0;
          while (Date.now() < deadline) {
            if (!btn.isConnected) {
              finished = true;
              break;
            }
            await new Promise((r) => setTimeout(r, 2000));
            if (!btn.isConnected) {
              finished = true;
              break;
            }
            let st;
            try {
              st = await api(`/api/sap-picking/fetch-pdf/${encodeURIComponent(pickNo)}/status`);
              netErrCount = 0;
            } catch (pollErr) {
              netErrCount += 1;
              if (netErrCount <= 4) {
                btn.textContent = "服务重连中...";
                continue;
              }
              throw pollErr;
            }
            if (st.status === "READY") {
              finished = true;
              toast(`领料单 ${pickNo} 导出成功，正在打开查看`, "ok");
              PMCS.openAuthedFile(`/api/sap-picking/pdf/${encodeURIComponent(pickNo)}`, `${pickNo}.pdf`).catch((err) => toast(err.message || "预览失败", "error"));
              if (typeof onReload === "function") onReload();
              return;
            }
            if (st.status === "FAILED") {
              finished = true;
              toast(`领料单 ${pickNo} 导出失败：${st.error || st.message || "未知错误"}`, "error");
              if (typeof onReload === "function") onReload();
              break;
            }
            if (st.status === "NONE") {
              finished = true;
              toast(`主服务可能刚重启或状态已重置，正在刷新列表，请确认后重试`, "warn");
              if (typeof onReload === "function") onReload();
              break;
            }
            btn.textContent = st.status === "RUNNING" ? "SAP导出中..." : "排队导出中...";
            if (st.message) btn.title = st.message;
          }
          if (!finished) {
            toast(`领料单 ${pickNo} 等待 SAP 导出超时，请检查 SAP 领料助手状态后重试`, "error");
          }
        } catch (e) {
          toast(`调用 SAP 导出失败：${e.message || e}`, "error");
        } finally {
          btn.disabled = false;
          btn.innerHTML = origHtml;
        }
      };
    });

    containerEl.querySelectorAll("[data-sap-print-paper]").forEach((btn) => {
      btn.onclick = async (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const pickNo = btn.dataset.sapPrintPaper;
        const plant = btn.dataset.sapPlant || "3300";
        if (!pickNo || btn.disabled) return;
        const ok = await openConfirmModal({
          title: "确认打印纸质领料单",
          message: `确认将领料单 ${pickNo} 发送至远端实体打印机出纸（1 份）？\n（已有 PDF 缓存约 3~5 秒直接出纸；无缓存将先从 SAP 拉取 PDF 归档后再自动出纸）`,
          confirmText: "确认打印",
        });
        if (!ok) return;
        const origHtml = btn.innerHTML;
        btn.disabled = true;
        btn.title = "正在发送至实体打印机...";
        try {
          const res = await api(`/api/sap-picking/print-paper/${encodeURIComponent(pickNo)}`, {
            method: "POST",
            body: { plant, copies: 1 },
          });
          toast(res.message || `已下发纸质打印任务：${pickNo}`, "ok");
          const deadline = Date.now() + (res.need_fetch_pdf ? 260000 : 60000);
          let finished = false;
          let netErrCount = 0;
          while (Date.now() < deadline) {
            if (!btn.isConnected) {
              finished = true;
              break;
            }
            await new Promise((r) => setTimeout(r, 2000));
            if (!btn.isConnected) {
              finished = true;
              break;
            }
            let st;
            try {
              st = await api(`/api/sap-picking/print-paper/${encodeURIComponent(pickNo)}/status`);
              netErrCount = 0;
            } catch (_) {
              netErrCount += 1;
              if (netErrCount >= 6) break;
              continue;
            }
            if (st.status === "PRINTED") {
              finished = true;
              toast(st.message || `领料单 ${pickNo} 已成功发送至实体打印机出纸`, "ok");
              if (res.need_fetch_pdf && typeof onReload === "function") onReload();
              break;
            }
            if (st.status === "FAILED") {
              finished = true;
              toast(`纸质打印失败：${st.error || st.message || "未知错误"}`, "error");
              break;
            }
            if (st.message) btn.title = st.message;
          }
          if (!finished) {
            toast(`领料单 ${pickNo} 等待纸质打印回报超时，请检查远端打印机与助手状态`, "warn");
          }
        } catch (e) {
          toast(e.message || "发送纸质打印失败", "error");
        } finally {
          btn.disabled = false;
          btn.innerHTML = origHtml;
        }
      };
    });
  }

  PMCS.ui = Object.assign(PMCS.ui || {}, {
    Chip,
    Meter,
    HelpTip,
    CellStack,
    CellTrunc,
    openRowActionMenu,
    closeRowActionMenu,
    mountSearchField,
    mountComboBox,
    mountDataTable,
    mountTabs,
    animateTabPanel,
    openModal,
    closeModal,
    openConfirmModal,
    openPromptModal,
    openDrawer,
    closeDrawer,
    openCommandPalette,
    closeCommandPalette,
    attachMaterialSuggest,
    openOverlayMenu,
    closeOverlayMenu,
    closeOtherOverlayMenus,
    closeColFilterPop,
    closeMatSuggestPop,
    closeAllFloatingPops,
    renderSapPickPdfButtons,
    bindSapPickPdfButtons,
    fillSapSystemSelects,
    initGlobalFloatTip,
    bindFileDropzone,
    enhanceCheckboxes,
  });
})();

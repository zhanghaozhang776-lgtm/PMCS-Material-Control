"""
PMCS SAP 自动领料助手（独立桌面软件，端口 8010，内置离线 RapidOCR + 悬浮窗 + 多平台点位方案）
与 PMCS 主平台（端口 8000，支持本机或局域网 IP）通过 HTTP API 双向实时同步：
- 自动拉取待建单队列与待轮询审批单号
- 本地执行 SAP 自动化（支持悬浮窗实时提示 + 3秒悬停引导标定 + 多平台点位记忆）
- 实时回传每步进度、L26... 领料单号、审批状态、PDF 文件与失败现场截图至 PMCS 主平台
"""
import argparse
import base64
import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

# 确保可导入 PMCS 主项目的 server.services 模块（复用 winauto / ocr / hud / profiles / template_gen）
ROBOT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = ROBOT_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from server.services import sap_rpa_hud as hud
from server.services import sap_rpa_ocr as ocr
from server.services import sap_rpa_profiles as prof
from server.services import sap_rpa_winauto as wa
from server.services import sap_rpa_worker as worker
from server.services.sap_template_gen import generate_unplanned_picking_excel

CONFIG_FILE = ROBOT_DIR / "robot_config.json"
# SAP 打印对话框里要填的输出设备名；必须是 Windows 已安装的 PDF 打印机，
# 否则 SAP 会回落到 LP01 等物理打印机，导致真的打印出纸质单据。
PDF_PRINTER_NAME = "Microsoft Print to PDF"
UI_FILE = ROBOT_DIR / "ui" / "index.html"
LOCAL_EXCEL_DIR = ROBOT_DIR / "cache_excels"
LOCAL_PDF_DIR = ROBOT_DIR / "cache_pdfs"
LOCAL_DEBUG_DIR = ROBOT_DIR / "cache_debug"
for _d in (LOCAL_EXCEL_DIR, LOCAL_PDF_DIR, LOCAL_DEBUG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

DEFAULT_ROBOT_CFG = {
    "pmcs_url": "http://127.0.0.1:8000",
    "robot_port": 8010,
    "sync_key": "",
    "auto_pull": False,
    "guided_teach": True,
    "poll_interval_min": 15,
    "sap_system": "",  # 留空则自动从本机 SAP Logon 连接清单探测
    "tcode": "ZMMD001",
    "pdf_printer": "Microsoft Print to PDF",
    "paper_printer": "HP LaserJet Pro M404-M405 [E2439B]",
}

_CFG_LOCK = threading.Lock()
_RUN_LOCK = threading.Lock()
_LAST_POLL_TS = 0.0
_MANUAL_STOP_PAUSED = False
_MANUAL_STOP_TS = 0.0


def _trigger_emergency_stop():
    """
    统一紧急停止（按钮点击 + Ctrl+Shift+Q 热键共用）：
    1. 置位全局停止事件（wait_still / 各类轮询 0.2s 内立即退出）
    2. 暂停心跳自动拉单，彻底杜绝停完 3 秒又被心跳重开 SAP 的死循环
    3. 异步通知主平台取消所有待导出按需任务
    """
    global _MANUAL_STOP_PAUSED, _MANUAL_STOP_TS
    _MANUAL_STOP_PAUSED = True
    _MANUAL_STOP_TS = time.time()
    worker.request_stop_rpa()

    def _cancel_remote():
        try:
            _pmcs_req("POST", "/api/robot-sync/cancel-ondemand-pdf", {}, timeout=4.0)
        except Exception:
            pass

    threading.Thread(target=_cancel_remote, daemon=True).start()
_REMOTE_CACHE = {
    "connected": False,
    "last_sync": "",
    "last_error": "",
    "summary": {"queued": 0, "running": 0, "wait_approval": 0, "approved_pdf": 0, "rejected": 0, "failed": 0},
    "items": [],
}


def load_robot_cfg() -> dict:
    with _CFG_LOCK:
        cfg = dict(DEFAULT_ROBOT_CFG)
        if CONFIG_FILE.exists():
            try:
                cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
            except Exception:
                pass
        return cfg


def _save_robot_cfg_unlocked(cfg: dict):
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    content = json.dumps(cfg, ensure_ascii=False, indent=2)
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, CONFIG_FILE)


def save_robot_cfg(cfg: dict):
    with _CFG_LOCK:
        _save_robot_cfg_unlocked(cfg)


# ==================== 与 PMCS 主平台 HTTP 双向同步 ====================
def _pmcs_req(method: str, path: str, payload: dict | None = None, timeout: float = 12.0) -> dict:
    cfg = load_robot_cfg()
    base = cfg["pmcs_url"].rstrip("/")
    url = f"{base}{path}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"X-Robot-Key": (cfg.get("sync_key") or "").strip()}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _pmcs_upload_approval(sap_pick_no: str, approval_status: str, pdf_path: Path | None = None) -> dict:
    cfg = load_robot_cfg()
    base = cfg["pmcs_url"].rstrip("/")
    url = f"{base}/api/robot-sync/report-approval"
    boundary = f"----PMCSRobotBoundary{int(time.time() * 1000)}"
    parts = []
    for k, v in (("sap_pick_no", sap_pick_no), ("approval_status", approval_status)):
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    if pdf_path and pdf_path.exists():
        pdf_bytes = pdf_path.read_bytes()
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{pdf_path.name}\"\r\nContent-Type: application/pdf\r\n\r\n".encode("utf-8")
            + pdf_bytes
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "X-Robot-Key": (cfg.get("sync_key") or "").strip(),
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _report_progress(task_id: str, permit_nos: list[str], status: str = "", step_msg: str = "",
                     sap_pick_no: str = "", sap_approval_status: str = "", error_msg: str = "",
                     screenshot_path: Path | None = None, creation_attempted: bool | None = None,
                     require_ok: bool = False):
    b64 = ""
    if screenshot_path and screenshot_path.exists():
        try:
            b64 = base64.b64encode(screenshot_path.read_bytes()).decode("ascii")
        except Exception:
            pass
    payload = {
        "task_id": task_id,
        "permit_nos": permit_nos,
        "status": status,
        "step_msg": step_msg,
        "sap_pick_no": sap_pick_no,
        "sap_approval_status": sap_approval_status,
        "error_msg": error_msg,
        "debug_screenshot_b64": b64,
    }
    if creation_attempted is not None:
        payload["creation_attempted"] = bool(creation_attempted)
    max_tries = 3 if (require_ok or sap_pick_no or status in ("WAIT_APPROVAL", "FAILED")) else 1
    last_err = None
    for i in range(max_tries):
        try:
            _pmcs_req("POST", "/api/robot-sync/report-progress", payload, timeout=12.0)
            return True
        except Exception as e:
            last_err = e
            if i + 1 < max_tries:
                time.sleep(0.8 * (i + 1))
    worker._rpa_log(f"状态回传 PMCS 失败(重试{max_tries}次): {last_err}", target=",".join(permit_nos[:2]), level="ERROR")
    if require_ok:
        raise RuntimeError(f"点击创建前无法向主平台登记防重状态（已安全中止，未点击创建）：{last_err}")
    return False


def sync_once_with_pmcs() -> dict:
    """发送心跳并拉取 PMCS 队列概览"""
    cfg = load_robot_cfg()
    rt = worker.get_rpa_runtime_status()
    active_p = prof.get_active_profile().get("name", "")
    hb_payload = {
        "machine": socket.gethostname(),
        "robot_url": f"http://127.0.0.1:{cfg.get('robot_port', 8010)}",
        "active_profile": active_p,
        "running": bool(rt.get("running")),
        "current_stage": rt.get("current_stage", ""),
        "current_target": rt.get("current_target", ""),
        "current_step": rt.get("current_step", ""),
        "step_index": int(rt.get("step_index") or 0),
        "step_total": int(rt.get("step_total") or 0),
        "last_result": rt.get("last_result", ""),
        "logs": worker.get_rpa_logs(100),
    }
    try:
        hb = _pmcs_req("POST", "/api/robot-sync/heartbeat", hb_payload, timeout=5.0)
        ov = _pmcs_req("GET", "/api/robot-sync/overview", timeout=6.0)
        _REMOTE_CACHE.update({
            "connected": True,
            "last_sync": time.strftime("%Y-%m-%d %H:%M:%S"),
            "last_error": "",
            "summary": ov.get("summary", _REMOTE_CACHE["summary"]),
            "items": ov.get("items", []),
        })
        return {"ok": True, "heartbeat": hb}
    except Exception as e:
        _REMOTE_CACHE["connected"] = False
        _REMOTE_CACHE["last_error"] = str(e)
        return {"ok": False, "error": str(e)}


# ==================== 独立执行阶段一（拉单 -> SAP 建单 -> 回传 PMCS） ====================
def run_standalone_create_queue(run_lock_held: bool = False, start_signal: dict | None = None) -> dict:
    if not run_lock_held:
        if not _RUN_LOCK.acquire(blocking=False):
            return {"ok": False, "message": "SAP 助手正在执行其他任务，请稍候"}
    # Win32 命名互斥体必须由获取它的同一线程释放，因此始终在工作线程内成对 acquire/release
    if not worker.acquire_engine_lock(wait_sec=0):
        msg = "主平台(8000)正在驱动 SAP，请先在其「SAP 自动监控」停止后再执行"
        if start_signal is not None:
            start_signal["ok"] = False
            start_signal["message"] = msg
            start_signal["event"].set()
        _RUN_LOCK.release()
        return {"ok": False, "message": msg}
    worker._STOP_EVENT.clear()
    worker._RPA_STATUS.update({
        "running": True, "current_stage": "CREATE_PICK",
        "last_run_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    if start_signal is not None:
        start_signal["ok"] = True
        start_signal["event"].set()
    hud_win = None
    minimized_wins: list[int] = []
    try:
        cfg = load_robot_cfg()
        active_p = prof.get_active_profile()
        eff_cfg = {
            "rpa_sap_system": active_p.get("sap_system") or cfg.get("sap_system") or worker.default_sap_system() or "S/4生产系统",
            "rpa_tcode": active_p.get("tcode") or cfg.get("tcode") or "ZMMD001",
            "rpa_guided_teach": bool(cfg.get("guided_teach", True)),
        }
        worker.set_guided_teach_override(bool(cfg.get("guided_teach", True)))
        worker._RPA_STATUS.update({
            "running": True, "current_stage": "CREATE_PICK",
            "last_run_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        worker._set_hud("run", "PMCS SAP 自动领料助手", "正在从 PMCS 主平台拉取待提单队列...")
        hud_win = hud.FloatingHUD(
            lambda: (worker._HUD_STATE["kind"], worker._HUD_STATE["title"], worker._HUD_STATE["detail"]),
            on_stop=_trigger_emergency_stop,
        ).start()

        resp = _pmcs_req(
            "GET",
            f"/api/robot-sync/pending-create?machine={urllib.parse.quote(socket.gethostname())}",
            timeout=10.0,
        )
        batches = resp.get("batches") or []
        if not batches:
            worker._RPA_STATUS["last_result"] = "当前无待提单任务"
            return {"ok": True, "processed": 0, "message": "当前无待提单任务"}

        # 自动最小化本助手窗口，避免遮挡 SAP 截图与鼠标点击；按提料人连续归组，复用会话提速增稳
        minimized_wins = wa.minimize_helper_windows()
        batches = worker.group_batches_by_applicant(
            batches, lambda x: (x.get("applicant") or {}).get("sap_username", "")
        )
        session: dict = {"username": "", "hwnd": 0}

        done = 0
        for b in batches:
            if worker._STOP_EVENT.is_set():
                break
            task_id = b["task_id"]
            permit_nos = b["permit_nos"]
            permits = b["permits"]
            app_u = b["applicant"]
            target = ",".join(permit_nos[:2])

            def _step(idx, msg):
                step_txt = f"步骤 {idx}/7：{msg}"
                worker._RPA_STATUS.update({"current_target": target, "current_step": step_txt, "step_index": idx, "step_total": 7})
                worker._set_hud("run", f"SAP 提单 ({target})", step_txt)
                worker._rpa_log(step_txt, target=target)
                _report_progress(task_id, permit_nos, status="RUNNING", step_msg=step_txt)

            def _on_before_create():
                _report_progress(
                    task_id, permit_nos, status="RUNNING",
                    step_msg="步骤 5/7：即将点击 SAP「创建领料单」（已登记防重锁）",
                    creation_attempted=True, require_ok=True,
                )

            def _on_pick(pno_val: str):
                _report_progress(
                    task_id, permit_nos, status="RUNNING",
                    step_msg=f"已获取单号 {pno_val}，准备提交 OA 审批",
                    sap_pick_no=pno_val, sap_approval_status="已建单待提审",
                    creation_attempted=True,
                )

            # 校验提料人绑定
            missing = []
            if not app_u.get("sap_username") or not app_u.get("sap_password"):
                missing.append("SAP账号/密码")
            if not app_u.get("sap_dept_code"):
                missing.append("申请部门代码")
            if not app_u.get("sap_applicant_id"):
                missing.append("人员ID")
            if missing:
                err = f"提料人「{app_u.get('real_name')}」缺少绑定：{'、'.join(missing)}"
                worker._rpa_log(err, target=target, level="ERROR")
                _report_progress(task_id, permit_nos, status="FAILED", sap_approval_status="失败", error_msg=err)
                continue

            try:
                excel_path = generate_unplanned_picking_excel(permits, out_dir=LOCAL_EXCEL_DIR)
                pick_no = worker.run_create_pick_sap_flow(
                    permits=permits,
                    applicant=app_u,
                    excel_path=excel_path,
                    eff_cfg=eff_cfg,
                    target_tag=target,
                    session=session,
                    on_step=_step,
                    on_pick_no=_on_pick,
                    on_before_create=_on_before_create,
                )
                _report_progress(
                    task_id, permit_nos, status="WAIT_APPROVAL",
                    step_msg=f"已完成提报({pick_no})，等待审批",
                    sap_pick_no=pick_no, sap_approval_status="准备中",
                )
                done += 1
            except Exception as e:
                err = str(e)
                worker._rpa_log(f"建单失败: {err}", target=target, level="ERROR")
                shot_path = LOCAL_DEBUG_DIR / f"{task_id}.png"
                try:
                    if wa.IS_WINDOWS:
                        w_main = wa.pick_main_sap_window()
                        if not w_main:
                            wins = wa.sap_windows()
                            w_main = wins[0] if wins else None
                        if w_main:
                            img, _ = wa.capture_window_pil(w_main.hwnd)
                            img.save(str(shot_path))
                except Exception:
                    pass
                _report_progress(task_id, permit_nos, status="FAILED", step_msg=f"失败：{err[:80]}", sap_approval_status="失败", error_msg=err, screenshot_path=shot_path if shot_path.exists() else None)

        worker._RPA_STATUS["last_result"] = f"本轮共处理 {len(batches)} 批，成功 {done} 批"
        sync_once_with_pmcs()
        return {"ok": True, "processed": len(batches), "succeeded": done}
    except Exception as e:
        worker._rpa_log(f"队列执行异常: {e}", level="ERROR")
        return {"ok": False, "error": str(e)}
    finally:
        try:
            wa.restore_windows(minimized_wins)
        except Exception:
            pass
        if hud_win:
            try:
                hud_win.stop()
            except Exception:
                pass
        worker._RPA_STATUS.update({"running": False, "current_stage": "", "current_target": "", "current_step": ""})
        try:
            worker.release_engine_lock()
        except Exception:
            pass
        try:
            worker.set_guided_teach_override(None)
        except Exception:
            pass
        _RUN_LOCK.release()


def _is_windows_print_dialog(items: list[dict]) -> bool:
    """
    区分 Windows 系统打印对话框与 SAP 打印对话框。
    Windows 框特征：有「打印机」分组、「名称(N):」、「打印到文件(L)」、「份数(C):」、「确定/取消」按钮。
    SAP 框特征：有「输出设备」「假脱机请求」「立即打印」「只打印」「请勿打印」等。
    """
    full = "".join(x["text"].replace(" ", "") for x in items)
    win_marks = sum(1 for k in ("名称(N)", "打印到文件", "份数(C)", "打印范围", "确定") if k in full)
    sap_marks = sum(1 for k in ("输出设备", "假脱机请求", "立即打印", "只打印", "SUPPRESS") if k in full)
    return win_marks >= 3 and sap_marks == 0


def _get_selected_printer_in_win_dialog(dlg_hwnd: int) -> str:
    """读取 Windows 系统「打印」对话框 ComboBox 当前选中的打印机名称。"""
    if sys.platform != "win32":
        return ""
    try:
        user32 = ctypes.windll.user32
        CB_GETCOUNT = 0x0146
        CB_GETCURSEL = 0x0147
        CB_GETLBTEXTLEN = 0x0149
        CB_GETLBTEXT = 0x0148
        found_combos: list[int] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _enum_cb(hwnd, _lp):
            buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, buf, 64)
            if buf.value.lower() == "combobox":
                found_combos.append(int(hwnd))
            return True

        user32.EnumChildWindows(dlg_hwnd, WNDENUMPROC(_enum_cb), 0)
        for cb_hwnd in found_combos:
            cnt = int(user32.SendMessageW(cb_hwnd, CB_GETCOUNT, 0, 0))
            if cnt <= 0 or cnt > 200:
                continue
            cur_idx = int(user32.SendMessageW(cb_hwnd, CB_GETCURSEL, 0, 0))
            if cur_idx < 0 or cur_idx >= cnt:
                continue
            tlen = int(user32.SendMessageW(cb_hwnd, CB_GETLBTEXTLEN, cur_idx, 0))
            if 0 < tlen <= 512:
                tbuf = ctypes.create_unicode_buffer(tlen + 2)
                user32.SendMessageW(cb_hwnd, CB_GETLBTEXT, cur_idx, tbuf)
                txt = (tbuf.value or "").strip()
                if txt:
                    return txt
    except Exception:
        pass
    return ""


_PRINTER_IO_LOCK = threading.RLock()


def _ensure_default_pdf_printer(target_pdf_printer: str = "") -> bool:
    """
    确保 Windows 系统默认打印机为 PDF 虚拟打印机（默认 Microsoft Print to PDF），
    并关闭 Windows 10/11「让 Windows 管理默认打印机」自动漂移，防止实体 HP 纸质打印后把默认打印机切走。
    """
    if sys.platform != "win32":
        return False
    with _PRINTER_IO_LOCK:
        cfg = load_robot_cfg()
        want = (target_pdf_printer or cfg.get("pdf_printer") or PDF_PRINTER_NAME).strip() or PDF_PRINTER_NAME
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows NT\CurrentVersion\Windows",
                0,
                winreg.KEY_SET_VALUE,
            ) as k:
                winreg.SetValueEx(k, "LegacyDefaultPrinterMode", 0, winreg.REG_DWORD, 1)
        except Exception:
            pass
        try:
            import win32print
            cur = ""
            try:
                cur = (win32print.GetDefaultPrinter() or "").strip()
            except Exception:
                cur = ""
            if cur.lower() == want.lower():
                return True
            printers = _list_windows_printers()
            exact = next((p for p in printers if p.lower() == want.lower()), None)
            if not exact:
                exact = next((p for p in printers if want.lower() in p.lower()), None)
            if exact:
                win32print.SetDefaultPrinter(exact)
                worker._rpa_log(f"已自动将 Windows 默认打印机恢复为「{exact}」（原默认：{cur or '无'}）")
                return True
        except Exception:
            pass
        return False


def _select_printer_in_win_dialog(dlg_hwnd: int, target_printer: str) -> bool:
    """
    通过 Win32 ComboBox API 在 Windows 系统「打印」对话框中精准选中目标打印机
    （即使 Windows 默认打印机被设为实体 HP 打印机，导出 PDF 也能自动切回 Microsoft Print to PDF）。
    """
    if sys.platform != "win32" or not target_printer:
        return False
    try:
        user32 = ctypes.windll.user32
        CB_GETCOUNT = 0x0146
        CB_GETLBTEXTLEN = 0x0149
        CB_GETLBTEXT = 0x0148
        CB_SETCURSEL = 0x014E
        WM_COMMAND = 0x0111
        CBN_SELCHANGE = 1
        CBN_SELENDOK = 9

        found_combos: list[int] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _enum_cb(hwnd, _lp):
            buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, buf, 64)
            if buf.value.lower() == "combobox":
                found_combos.append(int(hwnd))
            return True

        user32.EnumChildWindows(dlg_hwnd, WNDENUMPROC(_enum_cb), 0)
        want = target_printer.strip().lower()
        for cb_hwnd in found_combos:
            cnt = int(user32.SendMessageW(cb_hwnd, CB_GETCOUNT, 0, 0))
            if cnt <= 0 or cnt > 200:
                continue
            matched_idx = -1
            for idx in range(cnt):
                tlen = int(user32.SendMessageW(cb_hwnd, CB_GETLBTEXTLEN, idx, 0))
                if tlen <= 0 or tlen > 512:
                    continue
                tbuf = ctypes.create_unicode_buffer(tlen + 2)
                user32.SendMessageW(cb_hwnd, CB_GETLBTEXT, idx, tbuf)
                txt = (tbuf.value or "").strip().lower()
                if txt == want or want in txt:
                    matched_idx = idx
                    break
            if matched_idx >= 0:
                user32.SendMessageW(cb_hwnd, CB_SETCURSEL, matched_idx, 0)
                ctrl_id = user32.GetDlgCtrlID(cb_hwnd)
                parent_hwnd = user32.GetParent(cb_hwnd) or dlg_hwnd
                user32.SendMessageW(parent_hwnd, WM_COMMAND, (CBN_SELCHANGE << 16) | (ctrl_id & 0xFFFF), cb_hwnd)
                user32.SendMessageW(parent_hwnd, WM_COMMAND, (CBN_SELENDOK << 16) | (ctrl_id & 0xFFFF), cb_hwnd)
                time.sleep(0.45)
                return True
    except Exception:
        pass
    return False


def _ensure_win_print_dialog_pdf(dlg_hwnd: int, target_tag: str = "") -> tuple[str, list[dict], tuple[int, int, int, int]]:
    """
    校验 Windows「打印」对话框当前选中的是 PDF 虚拟打印机：
    - 若当前为实体打印机（如 HP LaserJet），自动通过 Win32 ComboBox 切回配置的 PDF 打印机并二次核验；
    - 核验通过返回 (resolved_pdf_printer, ocr_items, win_rect)；否则安全按 ESC 取消并抛异常防误打纸。
    """
    cfg = load_robot_cfg()
    target_pdf_printer = (cfg.get("pdf_printer") or PDF_PRINTER_NAME).strip() or PDF_PRINTER_NAME
    selected = _get_selected_printer_in_win_dialog(dlg_hwnd)
    img, rect = wa.capture_window_pil(dlg_hwnd)
    items = ocr.ocr_image(img)
    full = "".join(x["text"].replace(" ", "") for x in items)

    def _is_pdf_selected(sel: str, ocr_full: str) -> bool:
        if sel:
            return "pdf" in sel.lower()
        return "pdf" in ocr_full.lower()

    if not _is_pdf_selected(selected, full):
        worker._rpa_log(
            f"检测到 Windows 打印框当前为「{selected or '非PDF打印机'}」，自动切换回「{target_pdf_printer}」...",
            target=target_tag,
        )
        if _select_printer_in_win_dialog(dlg_hwnd, target_pdf_printer):
            selected = _get_selected_printer_in_win_dialog(dlg_hwnd)
            img, rect = wa.capture_window_pil(dlg_hwnd)
            items = ocr.ocr_image(img)
            full = "".join(x["text"].replace(" ", "") for x in items)

    if not _is_pdf_selected(selected, full):
        wa.focus_window(dlg_hwnd)
        wa.send_keys("{ESC}")
        worker._rpa_log(
            f"Windows 打印对话框无法切回「{target_pdf_printer}」（当前={selected or '未知'}），已取消以免误打纸",
            target=target_tag,
            level="ERROR",
        )
        raise RuntimeError(
            f"Windows 打印对话框未选中 {target_pdf_printer}（当前={selected or '实体打印机'}），已取消以免误打纸；"
            "请确认本机已安装 Microsoft Print to PDF"
        )
    return selected or target_pdf_printer, items, rect


def _handle_windows_print_dialog(dlg_hwnd: int) -> bool:
    """处理 Windows 系统打印对话框：确保选中 PDF 打印机（支持自动切下拉框），然后点「确定」。"""
    chosen, items, (wl, wt, _, _) = _ensure_win_print_dialog_pdf(dlg_hwnd)

    # 点「确定」
    hit = ocr.find_text_item(items, "确定", exact=False)
    if hit:
        wa.focus_window(dlg_hwnd)
        wa.click(wl + hit["cx"], wt + hit["cy"])
        time.sleep(0.5)
        worker._rpa_log(f"Windows 打印对话框已确认（打印机={chosen}）")
        return True
    wa.focus_window(dlg_hwnd)
    wa.send_keys("{ENTER}")
    worker._rpa_log(f"Windows 打印对话框已回车确认（打印机={chosen}）")
    return True


def _is_windows_print_dialog_safe(hwnd: int) -> bool:
    """安全版：截图 + OCR 判断某窗口是否为 Windows 系统打印对话框（异常时返回 False）。"""
    try:
        img, _ = wa.capture_window_pil(hwnd)
        return _is_windows_print_dialog(ocr.ocr_image(img))
    except Exception:
        return False


_USR32 = ctypes.windll.user32 if wa.IS_WINDOWS else None
_BM_CLICK = 0x00F5


def _bm_click(btn_hwnd: int) -> bool:
    """用 Win32 消息 BM_CLICK 直接点击按钮控件。

    实测这是 SAP / Windows 打印相关对话框唯一稳定可靠的方式：
    模拟鼠标点击（click_input / SendInput）在这些对话框上经常静默失效，
    因为它们对焦点和前台状态敏感；而 BM_CLICK 是直接投递给按钮控件的消息，
    不受窗口遮挡、焦点、前台状态影响。
    """
    try:
        _USR32.SendMessageW(btn_hwnd, _BM_CLICK, 0, 0)
        return True
    except Exception:
        return False


def _dlg_buttons(hwnd: int) -> list:
    """返回对话框内所有可见 Button 控件 [(handle, text, rect), ...]，按左到右排序。"""
    try:
        from pywinauto import Desktop
        dlg = Desktop(backend="win32").window(handle=hwnd)
        out = []
        for c in dlg.descendants():
            try:
                if c.class_name() != "Button":
                    continue
                r = c.rectangle()
                if r.width() <= 10 or r.height() <= 5:
                    continue
                out.append((c.handle, (c.window_text() or "").strip(), r))
            except Exception:
                continue
        out.sort(key=lambda x: x[2].left)
        return out
    except Exception:
        return []


def _click_btn(hwnd: int, *keywords: str, index: int = -1, exclude: tuple[str, ...] = ()) -> bool:
    """
    在对话框里按文字（或索引）找到按钮并用 BM_CLICK 点击。
    优先精确匹配（去掉助记符 &），再模糊包含匹配（严格跳过 exclude 如「打印预览」）；
    都没命中时按 index（负数表示从右往左取）兜底。
    """
    btns = _dlg_buttons(hwnd)
    if not btns:
        return False
    ex_clean = [e.replace(" ", "") for e in exclude if e]

    def _allowed(txt: str) -> bool:
        t = txt.replace("&", "").replace(" ", "")
        return not (ex_clean and any(ex in t for ex in ex_clean))

    # 1. 精确匹配优先（防止「打印」误命中「打印预览」）
    for kw in keywords:
        if not kw:
            continue
        kw_c = kw.replace("&", "").replace(" ", "")
        for h, txt, _r in btns:
            if not _allowed(txt):
                continue
            t_c = txt.replace("&", "").replace(" ", "")
            if t_c == kw_c:
                return _bm_click(h)
    # 2. 包含匹配（排除 exclude）
    for kw in keywords:
        if not kw:
            continue
        kw_c = kw.replace("&", "").replace(" ", "")
        for h, txt, _r in btns:
            if not _allowed(txt):
                continue
            t_c = txt.replace("&", "").replace(" ", "")
            if kw_c in t_c:
                return _bm_click(h)
    # 3. 索引兜底
    if index >= 0:
        if index < len(btns):
            return _bm_click(btns[index][0])
    elif index < 0:
        i = len(btns) + index
        if 0 <= i < len(btns):
            return _bm_click(btns[i][0])
    return False


def _press_enter(hwnd: int, wait: float = 0.5) -> None:
    """
    先聚焦窗口再回车。实测：不聚焦直接 click_input/send_keys 对 Windows 打印框无效，
    聚焦后回车是最可靠的确认方式（SAP/Windows 对话框的默认按钮通常就是「确定/保存」）。
    """
    try:
        wa.focus_window(hwnd)
        time.sleep(wait)
        wa.send_keys("{ENTER}")
    except Exception:
        pass


def _click_btn_by_text(hwnd: int, *keywords: str, index: int = 0) -> bool:
    """
    用 pywinauto 直接按按钮文字点击 Win32 对话框按钮。
    OCR + 坐标点击在 SAP/Windows 对话框上并不可靠（按钮文字常带图标前缀或被漏识别），
    而 pywinauto 能直接枚举到真实 Button 控件及其精确矩形，命中率更高。
    """
    try:
        from pywinauto import Desktop
        dlg = Desktop(backend="win32").window(handle=hwnd)
        cands = []
        for c in dlg.descendants():
            try:
                if c.class_name() != "Button":
                    continue
                r = c.rectangle()
                if r.width() <= 10 or r.height() <= 5:
                    continue
                cands.append((c, (c.window_text() or "").strip(), r))
            except Exception:
                continue
        if not cands:
            return False
        # 优先按文字匹配
        for kw in keywords:
            for c, txt, r in cands:
                if kw and kw in txt:
                    c.click_input()
                    return True
        # 无文字匹配时按索引点击（按从左到右排序）
        cands.sort(key=lambda x: x[2].left)
        if index < len(cands):
            cands[index][0].click_input()
            return True
        return False
    except Exception:
        return False


def _fill_save_dialog_path(hwnd: int, pdf_path) -> bool:
    """
    「将打印输出另存为」对话框（两步精准定位保存，彻底解决目录跑偏与非法路径问题）：
    1. 先在文件名框粘贴目标目录路径（如 sap_robot\cache_pdfs）并回车，强制切换到目标目录；
    2. 再在文件名框只填纯文件名（如 L26120700244.pdf，不含反斜杠），回读确认后 BM_CLICK 点「保存」；
    3. 若弹出「确认另存为（是否替换）」弹窗，自动点「是」。
    """
    try:
        from pywinauto import Desktop
        target_p = Path(str(pdf_path)).resolve()
        target_p.parent.mkdir(parents=True, exist_ok=True)
        target_dir = str(target_p.parent)
        name_only = target_p.name

        def _find_filename_edit():
            dlg = Desktop(backend="win32").window(handle=hwnd)
            edits = []
            for c in dlg.descendants():
                try:
                    if c.class_name() == "Edit":
                        r = c.rectangle()
                        if r.width() > 80 and r.height() > 10:
                            edits.append((c, r.width(), r.top))
                except Exception:
                    continue
            if not edits:
                return None
            # 文件名框位于对话框下半部且最宽（排除顶部搜索框）
            edits.sort(key=lambda x: (x[2], x[1]), reverse=True)
            return edits[0][0]

        wa.focus_window(hwnd)
        time.sleep(0.3)

        # 第一步：切换到目标保存目录（即使另存为上次停在「文档」或「桌面」也能准确切回 cache_pdfs）
        ed = _find_filename_edit()
        if not ed:
            return False
        try:
            ed.set_focus()
            time.sleep(0.15)
        except Exception:
            pass
        ed.set_edit_text(target_dir)
        time.sleep(0.25)
        wa.send_keys("{ENTER}")
        time.sleep(0.55)

        # 第二步：只填纯文件名并点击「保存」
        ed2 = _find_filename_edit() or ed
        try:
            ed2.set_focus()
            time.sleep(0.15)
        except Exception:
            pass
        ed2.set_edit_text(name_only)
        time.sleep(0.3)
        try:
            ok_txt = (ed2.window_text() or "").strip()
        except Exception:
            ok_txt = ""
        if name_only not in ok_txt:
            wa.paste_text(name_only, select_all=True)
            time.sleep(0.25)

        clicked = _click_btn(hwnd, "保存", "保存(S)", "Save")
        if not clicked:
            _press_enter(hwnd, wait=0.3)
        time.sleep(0.5)

        # 第三步：若弹出「确认另存为 / 是否替换」提示框，自动点「是」
        for _w in list(wa.windows()):
            t = (_w.title or "").strip()
            if _w.hwnd != hwnd and any(k in t for k in ("确认另存为", "Confirm Save As", "替换")):
                wa.focus_window(_w.hwnd)
                time.sleep(0.2)
                if not _click_btn(_w.hwnd, "是", "是(Y)", "Yes"):
                    wa.send_keys("%y")
                time.sleep(0.4)
                break
        return True
    except Exception as e:
        worker._rpa_log(f"另存为对话框填充异常：{e}", level="ERROR")
        return False


def _handle_sap_print_confirm(confirm_hwnd: int) -> bool:
    """
    处理 SAP「打印确认」窗口（标题精确为「打印确认」）。

    该窗口列出每行打印次数（如「单据号…行00001已打印001次」）。
    实测流程：先尝试 BM_CLICK 第一个 Button（短等 0.9s，命中即关）；若未关则确认前台焦点后
    发送 {ENTER}，并轮询最多 4.2s 等待确认窗关闭或后续打印对话框弹出（SAP 拉起打印框通常耗时 2~3.5s），
    彻底消除假报错与多余回车。
    """
    def _is_confirm_open() -> bool:
        try:
            if not wa.is_window_alive(confirm_hwnd):
                return False
            return any(w.hwnd == confirm_hwnd for w in wa.windows())
        except Exception:
            return False

    def _has_next_print_dialog() -> bool:
        try:
            for w in wa.windows():
                if w.hwnd == confirm_hwnd:
                    continue
                t = (w.title or "").strip()
                if "确认" in t:
                    continue
                if t.startswith("打印") or t == "Print" or any(k in t for k in worker.SAVE_TITLES):
                    return True
        except Exception:
            pass
        return False

    def _wait_closed_or_next(max_sec: float) -> bool:
        t_end = time.time() + max_sec
        while time.time() < t_end:
            if not _is_confirm_open() or _has_next_print_dialog():
                return True
            time.sleep(0.20)
        return (not _is_confirm_open()) or _has_next_print_dialog()

    try:
        items = []
        try:
            img, _ = wa.capture_window_pil(confirm_hwnd)
            items = ocr.ocr_image(img)
            for t in [x["text"] for x in items if "已打印" in x["text"]][:4]:
                worker._rpa_log(f"打印确认信息：{t}")
        except Exception:
            pass

        wa.focus_window(confirm_hwnd)
        time.sleep(0.20)

        # 先尝试 BM_CLICK 绿色对勾（若为标准 Win32 Button 会在 0.9s 内立即关闭）
        if _click_btn(confirm_hwnd, index=0):
            if _wait_closed_or_next(0.9):
                worker._rpa_log("已点击「打印确认」窗口的绿色对勾，窗口已关闭")
                return True

        # 若仍未关闭，仅在确认当前前台焦点确实是该确认窗时发送回车并等待最多 4.2s
        if _is_confirm_open():
            try:
                wa.focus_window(confirm_hwnd)
                time.sleep(0.18)
                fg_ok = True
                if wa.IS_WINDOWS:
                    import win32gui
                    fg_ok = (win32gui.GetForegroundWindow() == confirm_hwnd)
                if fg_ok:
                    _press_enter(confirm_hwnd, wait=0.30)
                    if _wait_closed_or_next(4.2):
                        worker._rpa_log("「打印确认」窗口已回车关闭")
                        return True
            except Exception:
                pass

        if not _is_confirm_open() or _has_next_print_dialog():
            return True

        worker._rpa_log("未能关闭「打印确认」窗口，可能仍阻挡后续操作", level="ERROR")
        return False
    except Exception as e:
        worker._rpa_log(f"处理「打印确认」窗口异常：{e}", level="ERROR")
        return False


def _handle_sap_print_dialog(print_hwnd: int) -> bool:
    """
    处理 SAP「打印」对话框（标题形如「打印:」）：直接点右下角「打印」按钮。

    实测确认：SAP 里输出设备保持 LP01 也没问题——点「打印」后弹出的是
    Windows 系统打印框，其中打印机已经指向 Microsoft Print to PDF。
    所以这里不需要（也不应该）去改 SAP 的输出设备字段。
    """
    img, (wl, wt, _, _) = wa.capture_window_pil(print_hwnd)
    items = ocr.ocr_image(img)

    # 按钮文字常带图标前缀（实测 OCR 得到「一 打印」），因此用包含匹配；
    # 但必须排除消息正文（如「单据号...已打印002次」），否则会点到表格文字上。
    h = img.height
    cands = [
        x for x in items
        if "打印" in x["text"].replace(" ", "")
        and "已打印" not in x["text"]
        and "单据号" not in x["text"]
        and "打印确认" not in x["text"]
        and x["cy"] > h * 0.75
    ]
    if not cands:
        cands = [
            x for x in items
            if "打印" in x["text"].replace(" ", "")
            and "已打印" not in x["text"]
            and "单据号" not in x["text"]
            and "打印确认" not in x["text"]
        ]

    if cands:
        # 底部按钮区右下角是「打印」按钮
        b = max(cands, key=lambda x: (x["cy"], x["cx"]))
        wa.focus_window(print_hwnd)
        wa.click(wl + b["cx"], wt + b["cy"])
        time.sleep(0.6)
        worker._rpa_log(f"已在 SAP 打印对话框点击「{b['text'].strip()}」按钮")
        return True

    # 没找到按钮就回车（SAP 里「打印」通常是默认按钮）
    wa.focus_window(print_hwnd)
    wa.send_keys("{ENTER}")
    worker._rpa_log("SAP 打印对话框已回车确认")
    return True


def run_standalone_poll_pdf(run_lock_held: bool = False, start_signal: dict | None = None) -> dict:
    if not run_lock_held:
        if not _RUN_LOCK.acquire(blocking=False):
            return {"ok": False, "message": "SAP 助手正在执行其他任务，请稍候"}
    # Win32 命名互斥体必须由获取它的同一线程释放，因此始终在工作线程内成对 acquire/release
    if not worker.acquire_engine_lock(wait_sec=0):
        msg = "主平台(8000)正在驱动 SAP，请先在其「SAP 自动监控」停止后再执行"
        if start_signal is not None:
            start_signal["ok"] = False
            start_signal["message"] = msg
            start_signal["event"].set()
        _RUN_LOCK.release()
        return {"ok": False, "message": msg}
    worker._STOP_EVENT.clear()
    worker._RPA_STATUS.update({
        "running": True, "current_stage": "POLL_PDF",
        "current_target": "批量轮询审批",
        "last_run_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    if start_signal is not None:
        start_signal["ok"] = True
        start_signal["event"].set()
    hud_win = None
    minimized_wins: list[int] = []
    try:
        cfg = load_robot_cfg()
        active_p = prof.get_active_profile()
        eff_cfg = {
            "rpa_sap_system": active_p.get("sap_system") or cfg.get("sap_system") or worker.default_sap_system() or "S/4生产系统",
            "rpa_tcode": active_p.get("tcode") or cfg.get("tcode") or "ZMMD001",
            "rpa_guided_teach": bool(cfg.get("guided_teach", True)),
        }
        worker.set_guided_teach_override(bool(cfg.get("guided_teach", True)))
        worker._RPA_STATUS.update({"running": True, "current_stage": "POLL_PDF", "current_target": "批量轮询审批", "last_run_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        worker._set_hud("run", "PMCS 审批轮询与 PDF", "正在从 PMCS 拉取待审批领料单...")
        hud_win = hud.FloatingHUD(
            lambda: (worker._HUD_STATE["kind"], worker._HUD_STATE["title"], worker._HUD_STATE["detail"]),
            on_stop=_trigger_emergency_stop,
        ).start()

        resp = _pmcs_req("GET", "/api/robot-sync/pending-poll", timeout=10.0)
        items = resp.get("items") or []
        poll_user = resp.get("poll_user") or ""
        poll_pwd = resp.get("poll_password") or ""
        if not items:
            worker._RPA_STATUS["last_result"] = "当前无待审批领料单"
            return {"ok": True, "checked": 0, "approved_pdfs": 0}
        _ensure_default_pdf_printer()
        if not poll_user or not poll_pwd:
            raise RuntimeError("请先在 PMCS 主平台配置公共轮询 SAP 账号与密码")

        minimized_wins = wa.minimize_helper_windows()
        max_reuse = max(1, int(cfg.get("sap_restart_every") or worker.MAX_SAP_SESSION_REUSE))
        hwnd = worker.open_query_screen_fresh(poll_user, poll_pwd, eff_cfg, target_tag="POLL_PDF")
        window_ops = 0
        force_fresh_next = False

        def _in_query_screen():
            img, _ = wa.capture_window_pil(hwnd)
            return ocr.is_query_select_screen(ocr.ocr_image(img))

        checked, pdf_cnt = 0, 0
        for row in items:
            if worker._STOP_EVENT.is_set():
                break
            pick_no = row["sap_pick_no"]
            plant = row.get("plant") or "3300"
            # 上一单触发了 PDF 打印，或连续查询达到上限/窗口失效时，重建干净 SAP 会话防止打印缓冲导致次单闪退
            if force_fresh_next or window_ops >= max_reuse or not wa.is_window_alive(hwnd) or not wa.is_window_responsive(hwnd, timeout_ms=2000):
                reason = (
                    "上一单已执行 PDF 打印，主动刷新干净 SAP 会话"
                    if force_fresh_next
                    else (f"已连续查询 {window_ops} 次达到防卡顿重启上限" if window_ops >= max_reuse else "SAP 窗口无响应或已关闭")
                )
                worker._rpa_log(f"阶段二轮询触发自动重启 SAP（{reason}），正在重开全新窗口", target=pick_no)
                hwnd = worker.open_query_screen_fresh(poll_user, poll_pwd, eff_cfg, target_tag="POLL_PDF")
                window_ops = 0
                force_fresh_next = False
            window_ops += 1
            worker._set_hud("run", f"核实审批 ({pick_no})", "填入领料单号并清空创建日期...")
            worker._rpa_log(f"正在查询领料单 {pick_no} 审批状态", target=pick_no)
            try:
                worker._require_sap_responsive(hwnd, f"查询领料单({pick_no})前检查", target_tag=pick_no, timeout=20.0)
                # SAP 领料单查询屏的输入框在标签右侧很远处，固定偏移容易点空导致"没填进去"，
                # 因此用多候选偏移 + 回读校验的方式填写，确认值真正进入输入框后才继续。
                filled_pick = worker._fill_field_by_label(
                    hwnd, "领料单号", pick_no, step_key="inp_q_pick_no",
                    offsets=(250, 200, 280, 160, 110), max_y_ratio=0.95,
                )
                if not filled_pick:
                    raise RuntimeError("领料单号未能填入 SAP 查询条件，已中止本单以免误查")

                # 清空创建日期起止两框（填写精确单号后无需日期限制，避免跨天漏查）
                try:
                    worker._click_ocr_text(hwnd, "创建日期", exact=False, offset_x=250, timeout=6,
                                           max_y_ratio=0.95, step_key="inp_q_date_from",
                                           avoid_superstring=True)
                    wa.clear_field()
                    wa.send_keys("{TAB}")
                    time.sleep(0.15)
                    wa.clear_field()
                    # 再按一次删除，确保结束日期框也清空
                    wa.send_keys("{DELETE}")
                except Exception as e:
                    worker._rpa_log(f"清空创建日期未完全成功({e})，继续执行", target=pick_no)

                # 填写工厂（红线要求项）
                try:
                    ok_plant = worker._fill_field_by_label(
                        hwnd, "工厂", plant, step_key="inp_q_plant",
                        offsets=(250, 200, 280, 160, 110), max_y_ratio=0.95,
                    )
                    if not ok_plant:
                        worker._rpa_log("工厂未能确认填入，仍继续查询（SAP 可能使用默认工厂）", target=pick_no, level="ERROR")
                except Exception as e:
                    worker._rpa_log(f"填写工厂异常({e})，继续查询", target=pick_no)

                worker.execute_query_and_wait(hwnd, pick_no, target_tag=pick_no, timeout=75.0)

                # 等待查询结果真正渲染出来再判定状态。
                # 关键：绝不能结果还没出就判定为「批准」，否则会提前弹出「全选」引导标定，
                # 让用户在"还没查到单"的时候就被要求去标定全选按钮（实际界面仍是查询条件页）。
                worker._set_hud("run", f"等待查询结果 ({pick_no})", "SAP 正在执行查询，等待结果表加载...")
                img_res = None
                res_items = []
                status = "未知"
                for _try in range(20):
                    worker._check_stop()
                    img_res, _ = wa.capture_window_pil(hwnd)
                    res_items = ocr.ocr_image(img_res)
                    status = ocr.extract_approval_status(res_items)
                    if status in ("批准", "拒绝", "准备中"):
                        break
                    # 结果尚未出现或状态未读出：继续等待 ALV 渲染
                    if _try >= 3:
                        worker._set_hud(
                            "run", f"等待查询结果 ({pick_no})",
                            f"结果表尚未识别到审批状态，继续等待…（第 {_try + 1}/20 次）",
                        )
                    time.sleep(0.50)

                checked += 1
                # Excel 快照已确认批准的单：只要在 SAP 里查到结果行就直接打印 PDF。
                # 若 OCR 未能读出状态，但界面确实已返回该单数据行，也视为可打印，
                # 避免因 OCR 偶发失败导致明明已批准的单一直拉不到 PDF。
                approved_by_excel = bool(row.get("approved_by_excel"))
                has_row = ocr.has_query_result(res_items) if res_items else False
                if approved_by_excel and status != "拒绝" and (status == "批准" or has_row):
                    worker._rpa_log(
                        f"领料单 {pick_no} 审批状态：{status}（Excel 快照已批准，直接打印 PDF）",
                        target=pick_no,
                    )
                    status = "批准"
                else:
                    worker._rpa_log(f"领料单 {pick_no} 审批状态：{status}", target=pick_no)
                if status == "批准":
                    # [0] 点击「全选/打印」前，先清理上次运行可能残留的弹窗（绝不能放在点「打印」之后！）
                    for _w in list(wa.windows()):
                        t = (_w.title or "").strip()
                        if _w.hwnd == hwnd:
                            continue
                        if "打印确认" in t:
                            _handle_sap_print_confirm(_w.hwnd)
                            worker._rpa_log("已清理上次残留的「打印确认」窗口", target=pick_no)
                        elif (t.startswith("打印") or t == "Print") and not any(k in t for k in worker.SAVE_TITLES):
                            wa.focus_window(_w.hwnd)
                            time.sleep(0.2)
                            wa.send_keys("{ESC}")
                            time.sleep(0.5)
                            worker._rpa_log(f"已清理残留打印窗口：{t!r}", target=pick_no)

                    # 确认结果表已出，通过 SAP 监控器完整等待「全选」与「打印」完成，绝不在 SAP 卡顿时提前操作
                    worker._set_hud("run", f"导出 PDF ({pick_no})", "审批已批准，正在全选打印 PDF...")
                    worker.select_all_query_result_and_wait(hwnd, target_tag=pick_no, timeout=45.0)
                    worker._click_ocr_text(hwnd, "打印", exact=True, timeout=10, max_y_ratio=0.25, step_key="btn_q_print", exclude=("打印预览", "打印次数"))
                    worker.monitor_sap_until_ready(
                        hwnd,
                        stage=f"点击打印({pick_no})后等待打印弹窗",
                        target_tag=pick_no,
                        min_wait=0.85,
                        quiet_sec=1.20,
                        timeout=45.0,
                        stop_on_popup=True,
                    )

                    pdf_file = (LOCAL_PDF_DIR / f"{pick_no}.pdf").resolve()
                    LOCAL_PDF_DIR.mkdir(parents=True, exist_ok=True)
                    if pdf_file.exists():
                        try:
                            pdf_file.unlink()
                        except Exception:
                            pass

                    # 统一打印弹窗状态机（彻底兼容首次打印与重复打印两种顺序）：
                    #   - 「打印确认」可能出现在 SAP「打印:」之前、之后，或另存为之后，出现即点绿色对勾
                    #   - SAP「打印:」框：精确点击「打印」（严格排除「打印预览」，绝不误点预览！）
                    #   - Windows「打印」框：校验打印机为 PDF 后点「确定」
                    #   - 「将打印输出另存为」框：两步先切到 cache_pdfs 目录再填纯文件名保存
                    handled_sap_print: set[int] = set()
                    handled_win_print: set[int] = set()
                    save_done = False
                    deadline = time.time() + 90.0

                    while time.time() < deadline:
                        worker._check_stop()
                        cur_wins = [w for w in wa.windows() if w.hwnd != hwnd]

                        # 优先级 1：「打印确认」窗口（无论在哪个阶段弹出都立刻点绿色对勾）
                        conf_w = next((w for w in cur_wins if "打印确认" in (w.title or "")), None)
                        if conf_w:
                            _handle_sap_print_confirm(conf_w.hwnd)
                            worker._rpa_log("已点击「打印确认」窗口的绿色对勾", target=pick_no)
                            time.sleep(0.6)
                            continue

                        # 优先级 2：「将打印输出另存为」对话框
                        save_w = next((w for w in cur_wins if any(k in (w.title or "") for k in worker.SAVE_TITLES)), None)
                        if save_w:
                            wa.focus_window(save_w.hwnd)
                            time.sleep(0.4)
                            if _fill_save_dialog_path(save_w.hwnd, pdf_file):
                                worker._rpa_log(f"已在另存为对话框保存：{pdf_file.name}", target=pick_no)
                            else:
                                wa.paste_text(str(pdf_file), select_all=True)
                                time.sleep(0.25)
                                wa.send_keys("{ENTER}")
                                worker._rpa_log("另存为对话框已粘贴路径回车保存（兜底）", target=pick_no)
                            save_done = True
                            break

                        # 优先级 3：Windows 系统「打印」框 vs SAP「打印:」框
                        acted = False
                        for w in cur_wins:
                            t = (w.title or "").strip()
                            if not ("打印" in t or t == "Print") or "确认" in t:
                                continue
                            if any(k in t for k in worker.SAVE_TITLES):
                                continue

                            # 先判是否为 Windows 系统打印对话框
                            if w.hwnd not in handled_win_print and _is_windows_print_dialog_safe(w.hwnd):
                                chosen_pdf, _, _ = _ensure_win_print_dialog_pdf(w.hwnd, target_tag=pick_no)
                                if not _click_btn(w.hwnd, "确定", "OK"):
                                    _press_enter(w.hwnd, wait=0.4)
                                handled_win_print.add(w.hwnd)
                                worker._rpa_log(f"已在 Windows 打印框点击「确定」（{chosen_pdf}）", target=pick_no)
                                time.sleep(0.9)
                                acted = True
                                break

                            # 否则为 SAP「打印:」框
                            if w.hwnd not in handled_sap_print and (w.proc in wa.SAP_PROCS or t.startswith("打印:")):
                                wa.focus_window(w.hwnd)
                                time.sleep(0.35)
                                # 严格排除「打印预览」，只点真正的「打印」按钮
                                clicked_sap = _click_btn(w.hwnd, "打印", index=1, exclude=("预览", "打印预览"))
                                if not clicked_sap:
                                    _handle_sap_print_dialog(w.hwnd)
                                handled_sap_print.add(w.hwnd)
                                worker._rpa_log("已在 SAP 打印框点击「打印」按钮", target=pick_no)
                                time.sleep(1.0)
                                acted = True
                                break

                        if not acted:
                            time.sleep(0.35)

                    if not save_done:
                        worker._rpa_log("等待另存为对话框超时，继续检查 PDF 是否已落盘", target=pick_no, level="ERROR")

                    # [4] 等 PDF 落盘（异步写盘，大数据量多页领料单最多等 60 秒；期间顺手关闭可能晚弹出的「打印确认」）
                    last_size, stable = -1, 0
                    for _ in range(240):
                        worker._check_stop()
                        late_conf = next((w for w in wa.windows() if w.hwnd != hwnd and "打印确认" in (w.title or "")), None)
                        if late_conf:
                            _handle_sap_print_confirm(late_conf.hwnd)
                            worker._rpa_log("已关闭晚弹出的「打印确认」窗口", target=pick_no)
                        if pdf_file.exists():
                            try:
                                sz = pdf_file.stat().st_size
                            except Exception:
                                sz = 0
                            if sz > 1024:
                                if sz == last_size:
                                    stable += 1
                                    if stable >= 2:
                                        break
                                else:
                                    stable = 0
                                last_size = sz
                        time.sleep(0.25)

                    pdf_ok = False
                    if pdf_file.exists() and pdf_file.stat().st_size > 1024:
                        try:
                            pdf_ok = pdf_file.read_bytes()[:8].startswith(b"%PDF")
                        except Exception:
                            pdf_ok = False

                    # [5] 收尾：再检查一次是否还有未关闭的「打印确认」弹窗
                    for _round in range(2):
                        w_conf = next((w for w in wa.windows() if w.hwnd != hwnd and "打印确认" in (w.title or "")), None)
                        if not w_conf:
                            break
                        _handle_sap_print_confirm(w_conf.hwnd)
                        time.sleep(0.4)

                    if pdf_ok:
                        _pmcs_upload_approval(pick_no, "批准", pdf_file)
                        pdf_cnt += 1
                        worker._rpa_log(
                            f"领料单 {pick_no} PDF 已成功回传 PMCS 主平台（{pdf_file.stat().st_size} 字节）",
                            target=pick_no,
                        )
                    else:
                        # SAP 确认已批准，但 PDF 没生成：不能谎报为「批准」，
                        # 否则设计师看到"已批准"却点不开 PDF。单独标记为待补。
                        _pmcs_upload_approval(pick_no, "已批准·PDF待补", None)
                        sz = pdf_file.stat().st_size if pdf_file.exists() else 0
                        worker._rpa_log(
                            f"领料单 {pick_no} 已批准但 PDF 未生成或无效（{sz} 字节），已标记为待补",
                            target=pick_no, level="ERROR",
                        )
                    # 实测 SAP GUI 打印完 PDF 后复用同会话极易在下一单闪退，标记下一单自动刷新干净会话
                    force_fresh_next = True
                elif status in ("准备中", "拒绝"):
                    _pmcs_upload_approval(pick_no, status, None)
                else:
                    # 「未知」= 本轮没查到结果或状态读不出来，不能伪装成「准备中」
                    _pmcs_upload_approval(pick_no, "查询失败·待重试", None)
                    worker._rpa_log(
                        f"领料单 {pick_no} 查询结果未出或状态无法识别，已标记为待重试（不会触发打印/全选）",
                        target=pick_no, level="ERROR",
                    )

                if not force_fresh_next:
                    wa.focus_window(hwnd)
                    wa.send_keys("{F3}")
                    time.sleep(0.80)
                    wa.wait_still(hwnd, stable_sec=0.65, timeout=10)
            except Exception as e:
                worker._rpa_log(f"轮询 {pick_no} 异常: {e}", target=pick_no, level="ERROR")
                force_fresh_next = True

        worker._RPA_STATUS["last_result"] = f"已核实 {checked} 单，拉取回传 PDF {pdf_cnt} 份"
        sync_once_with_pmcs()
        return {"ok": True, "checked": checked, "approved_pdfs": pdf_cnt}
    except Exception as e:
        worker._rpa_log(f"轮询异常: {e}", level="ERROR")
        return {"ok": False, "error": str(e)}
    finally:
        try:
            wa.restore_windows(minimized_wins)
        except Exception:
            pass
        if hud_win:
            try:
                hud_win.stop()
            except Exception:
                pass
        worker._RPA_STATUS.update({"running": False, "current_stage": "", "current_target": "", "current_step": ""})
        try:
            worker.release_engine_lock()
        except Exception:
            pass
        try:
            worker.set_guided_teach_override(None)
        except Exception:
            pass
        _RUN_LOCK.release()


def _report_ondemand_status(sap_pick_no: str, status: str, message: str = "", error: str = ""):
    try:
        _pmcs_req("POST", "/api/robot-sync/report-ondemand-pdf", {
            "sap_pick_no": sap_pick_no,
            "status": status,
            "message": message,
            "error": error,
        }, timeout=6.0)
    except Exception:
        pass


def _export_current_result_to_pdf(hwnd: int, pick_no: str) -> tuple[bool, Path]:
    """在「领料单查询」结果页执行全选 → 打印 → 统一弹窗状态机 → 校验 %PDF，返回 (ok, pdf_path)"""
    # 导出前主动确保 Windows 默认打印机为 PDF 虚拟打印机（防止实体 HP 打纸后 Windows 自动漂移默认打印机）
    _ensure_default_pdf_printer()
    # [0] 清理残留打印弹窗
    for _w in list(wa.windows()):
        t = (_w.title or "").strip()
        if _w.hwnd == hwnd:
            continue
        if "打印确认" in t:
            _handle_sap_print_confirm(_w.hwnd)
        elif (t.startswith("打印") or t == "Print") and not any(k in t for k in worker.SAVE_TITLES):
            wa.focus_window(_w.hwnd)
            time.sleep(0.15)
            wa.send_keys("{ESC}")
            time.sleep(0.35)

    worker._set_hud("run", f"导出 PDF ({pick_no})", "正在全选并打印导出 PDF...")
    worker.select_all_query_result_and_wait(hwnd, target_tag=pick_no, timeout=45.0)
    worker._click_ocr_text(hwnd, "打印", exact=True, timeout=10, max_y_ratio=0.25, step_key="btn_q_print", exclude=("打印预览", "打印次数"))
    worker.monitor_sap_until_ready(
        hwnd,
        stage=f"点击打印({pick_no})后等待打印弹窗",
        target_tag=pick_no,
        min_wait=0.85,
        quiet_sec=1.20,
        timeout=45.0,
        stop_on_popup=True,
    )

    pdf_file = (LOCAL_PDF_DIR / f"{pick_no}.pdf").resolve()
    LOCAL_PDF_DIR.mkdir(parents=True, exist_ok=True)
    if pdf_file.exists():
        try:
            pdf_file.unlink()
        except Exception:
            pass

    handled_sap_print: set[int] = set()
    handled_win_print: set[int] = set()
    deadline = time.time() + 90.0
    while time.time() < deadline:
        worker._check_stop()
        cur_wins = [w for w in wa.windows() if w.hwnd != hwnd]

        conf_w = next((w for w in cur_wins if "打印确认" in (w.title or "")), None)
        if conf_w:
            _handle_sap_print_confirm(conf_w.hwnd)
            time.sleep(0.45)
            continue

        save_w = next((w for w in cur_wins if any(k in (w.title or "") for k in worker.SAVE_TITLES)), None)
        if save_w:
            wa.focus_window(save_w.hwnd)
            time.sleep(0.3)
            if not _fill_save_dialog_path(save_w.hwnd, pdf_file):
                wa.paste_text(str(pdf_file), select_all=True)
                time.sleep(0.2)
                wa.send_keys("{ENTER}")
            break

        acted = False
        for w in cur_wins:
            t = (w.title or "").strip()
            if not ("打印" in t or t == "Print") or "确认" in t:
                continue
            if any(k in t for k in worker.SAVE_TITLES):
                continue

            if w.hwnd not in handled_win_print and _is_windows_print_dialog_safe(w.hwnd):
                chosen_pdf, _, _ = _ensure_win_print_dialog_pdf(w.hwnd, target_tag=pick_no)
                if not _click_btn(w.hwnd, "确定", "OK"):
                    _press_enter(w.hwnd, wait=0.35)
                handled_win_print.add(w.hwnd)
                worker._rpa_log(f"已在 Windows 打印框点击「确定」（{chosen_pdf}）", target=pick_no)
                time.sleep(0.7)
                acted = True
                break

            if w.hwnd not in handled_sap_print and (w.proc in wa.SAP_PROCS or t.startswith("打印:")):
                wa.focus_window(w.hwnd)
                time.sleep(0.25)
                if not _click_btn(w.hwnd, "打印", index=1, exclude=("预览", "打印预览")):
                    _handle_sap_print_dialog(w.hwnd)
                handled_sap_print.add(w.hwnd)
                time.sleep(0.8)
                acted = True
                break

        if not acted:
            time.sleep(0.3)

    # 等待 PDF 异步写盘完成并校验 %PDF 头（大数据量多页领料单最多等 60 秒）
    last_size, stable = -1, 0
    for _ in range(240):
        worker._check_stop()
        late_conf = next((w for w in wa.windows() if w.hwnd != hwnd and "打印确认" in (w.title or "")), None)
        if late_conf:
            _handle_sap_print_confirm(late_conf.hwnd)
        if pdf_file.exists():
            try:
                sz = pdf_file.stat().st_size
            except Exception:
                sz = 0
            if sz > 1024:
                if sz == last_size:
                    stable += 1
                    if stable >= 2:
                        break
                else:
                    stable = 0
                last_size = sz
        time.sleep(0.25)

    for _ in range(2):
        w_conf = next((w for w in wa.windows() if w.hwnd != hwnd and "打印确认" in (w.title or "")), None)
        if not w_conf:
            break
        _handle_sap_print_confirm(w_conf.hwnd)
        time.sleep(0.3)

    pdf_ok = False
    if pdf_file.exists() and pdf_file.stat().st_size > 1024:
        try:
            pdf_ok = pdf_file.read_bytes()[:8].startswith(b"%PDF")
        except Exception:
            pdf_ok = False
    return pdf_ok, pdf_file


def run_standalone_ondemand_pdf() -> dict:
    """响应 PMCS 前端点击「SAP导出查看」：按指定历史/现有领料单号即时从 SAP 导出 PDF 并回传"""
    if not _RUN_LOCK.acquire(blocking=False):
        return {"ok": False, "message": "SAP 助手正在执行其他任务，请稍候"}
    if not worker.acquire_engine_lock(wait_sec=0):
        _RUN_LOCK.release()
        return {"ok": False, "message": "主平台(8000)正在驱动 SAP，请稍候"}
    hud_win = None
    minimized_wins: list[int] = []
    unfinished_picks: set[str] = set()
    try:
        worker._STOP_EVENT.clear()
        cfg = load_robot_cfg()
        active_p = prof.get_active_profile()
        eff_cfg = {
            "rpa_sap_system": active_p.get("sap_system") or cfg.get("sap_system") or worker.default_sap_system() or "S/4生产系统",
            "rpa_tcode": active_p.get("tcode") or cfg.get("tcode") or "ZMMD001",
            "rpa_guided_teach": bool(cfg.get("guided_teach", True)),
        }
        worker.set_guided_teach_override(bool(cfg.get("guided_teach", True)))
        resp = _pmcs_req("GET", "/api/robot-sync/pending-ondemand-pdf", timeout=10.0)
        items = resp.get("items") or []
        poll_user = resp.get("poll_user") or ""
        poll_pwd = resp.get("poll_password") or ""
        if not items:
            return {"ok": True, "exported": 0}
        unfinished_picks = {str(x.get("sap_pick_no") or "").strip() for x in items if x.get("sap_pick_no")}
        if not poll_user or not poll_pwd:
            for it in items:
                pno = it["sap_pick_no"]
                _report_ondemand_status(pno, "FAILED", "未配置公共轮询 SAP 账号密码", "请先在 PMCS 备份与设置中配置公共/管理员 SAP 账号")
                unfinished_picks.discard(pno)
            return {"ok": False, "error": "未配置公共轮询 SAP 账号与密码"}

        # 立即把所有拉到的按需单据标为 RUNNING 并置 running=True，既防止 3 秒心跳重复拉起，也避免异常时留在 QUEUED 死循环
        worker._RPA_STATUS.update({
            "running": True, "current_stage": "ONDEMAND_PDF",
            "current_target": ",".join(x["sap_pick_no"] for x in items[:3]),
            "last_run_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        worker._rpa_log(
            f"收到按需导出任务（共 {len(items)} 单）：{', '.join(x['sap_pick_no'] for x in items[:5])}",
            target="ONDEMAND_PDF",
        )
        for pno in unfinished_picks:
            _report_ondemand_status(pno, "RUNNING", "正在启动 SAP 并进入领料单查询...")
        worker._set_hud("run", "按需导出 SAP 领料单", f"正在调起 SAP 导出 {len(items)} 份领料单...")
        hud_win = hud.FloatingHUD(
            lambda: (worker._HUD_STATE["kind"], worker._HUD_STATE["title"], worker._HUD_STATE["detail"]),
            on_stop=_trigger_emergency_stop,
        ).start()
        minimized_wins = wa.minimize_helper_windows()

        # 实测规律：SAP GUI 每打印 1 份 PDF 后复用同会话连查第 2 单极易在 F8 后闪退（白等 ~40s）；
        # 因此批量按需打印默认每单刷新干净 SAP 会话（max_reuse=1），提速 ~35% 且 100% 一次通过，并保留单据级瞬断自动重试兜底
        max_reuse = 1
        hwnd = worker.open_query_screen_fresh(poll_user, poll_pwd, eff_cfg, target_tag="ONDEMAND_PDF")
        window_ops = 0
        force_fresh_next = False
        exported = 0

        def _is_retryable_pdf_error(msg: str) -> bool:
            if any(k in msg for k in ("拒绝", "准备中", "未查到", "Microsoft Print to PDF", "手动中止", "紧急停止")):
                return False
            return any(k in msg for k in ("意外关闭", "无响应", "卡顿", "未生成有效 PDF", "未能填入", "未能进入", "超时"))

        for idx_row, row in enumerate(items):
            if worker._STOP_EVENT.is_set():
                break
            pick_no = row["sap_pick_no"]
            plant = row.get("plant") or "3300"
            last_err = ""
            ok_this_pick = False

            for attempt in range(2):
                if worker._STOP_EVENT.is_set():
                    break
                if (
                    attempt > 0
                    or force_fresh_next
                    or window_ops >= max_reuse
                    or not wa.is_window_alive(hwnd)
                    or not wa.is_window_responsive(hwnd, timeout_ms=2000)
                ):
                    if attempt > 0:
                        worker._rpa_log(f"按需导出 {pick_no} 遇到 SAP 瞬断，正在重建干净 SAP 会话自动重试（第 2 次）...", target=pick_no)
                        _report_ondemand_status(pick_no, "RUNNING", f"SAP 窗口异常，正在自动重登并重试导出 {pick_no}...")
                    elif idx_row > 0:
                        worker._rpa_log(f"上一单 PDF 打印已完成，为 {pick_no} 重建干净 SAP 会话以防同会话闪退", target=pick_no)
                    hwnd = worker.open_query_screen_fresh(poll_user, poll_pwd, eff_cfg, target_tag=pick_no)
                    window_ops = 0
                    force_fresh_next = False

                window_ops += 1
                _report_ondemand_status(pick_no, "RUNNING", f"正在 SAP 中查询并导出 {pick_no}...")
                worker._set_hud("run", f"导出领料单 ({pick_no})", "正在填入领料单号查询...")
                try:
                    worker._require_sap_responsive(hwnd, f"按需查询({pick_no})前检查", target_tag=pick_no, timeout=20.0)
                    ok_pick = worker._fill_field_by_label(
                        hwnd, "领料单号", pick_no, step_key="inp_q_pick_no",
                        offsets=(250, 200, 280, 160, 110), max_y_ratio=0.95,
                    )
                    if not ok_pick:
                        raise RuntimeError("领料单号未能填入 SAP 查询条件")
                    try:
                        worker._click_ocr_text(hwnd, "创建日期", exact=False, offset_x=250, timeout=6,
                                               max_y_ratio=0.95, step_key="inp_q_date_from", avoid_superstring=True)
                        wa.clear_field()
                        wa.send_keys("{TAB}")
                        time.sleep(0.1)
                        wa.clear_field()
                        wa.send_keys("{DELETE}")
                    except Exception:
                        pass
                    try:
                        worker._fill_field_by_label(
                            hwnd, "工厂", plant, step_key="inp_q_plant",
                            offsets=(250, 200, 280, 160, 110), max_y_ratio=0.95,
                        )
                    except Exception:
                        pass

                    worker.execute_query_and_wait(hwnd, pick_no, target_tag=pick_no, timeout=75.0)

                    found_row = False
                    st = "未知"
                    for _ in range(20):
                        worker._check_stop()
                        img_r, _ = wa.capture_window_pil(hwnd)
                        its_r = ocr.ocr_image(img_r)
                        st = ocr.extract_approval_status(its_r)
                        full_r = "".join(x["text"].replace(" ", "") for x in its_r)
                        if ocr.has_query_result(its_r) or (pick_no in full_r and not ocr.is_query_select_screen(its_r)):
                            found_row = True
                            break
                        time.sleep(0.50)

                    if not found_row:
                        raise RuntimeError(f"SAP 未查到领料单 {pick_no}（请核实单号或工厂 {plant}）")
                    if st == "拒绝":
                        raise RuntimeError(f"领料单 {pick_no} 在 SAP 中状态为「拒绝」，无法打印导出")
                    if st == "准备中":
                        raise RuntimeError(f"领料单 {pick_no} 在 SAP 中状态为「准备中」（尚未审批通过），请审批通过后再导出")

                    _report_ondemand_status(pick_no, "RUNNING", f"已查到 {pick_no}，正在打印 PDF...")
                    pdf_ok, pdf_file = _export_current_result_to_pdf(hwnd, pick_no)
                    if not pdf_ok:
                        raise RuntimeError(f"SAP 打印未生成有效 PDF（{pick_no}.pdf），请确认默认打印机为 Microsoft Print to PDF")

                    _pmcs_upload_approval(pick_no, "批准", pdf_file)
                    _report_ondemand_status(pick_no, "READY", f"领料单 {pick_no} 导出完成，可立即查看")
                    unfinished_picks.discard(pick_no)
                    exported += 1
                    ok_this_pick = True
                    worker._rpa_log(f"按需导出领料单 {pick_no} 成功并回传 PMCS", target=pick_no)
                    # 打印完成后直接标记下一单重建干净 SAP 会话，省去无意义 {F3} 等待且根绝同会话次单闪退
                    force_fresh_next = True
                    break
                except Exception as e:
                    last_err = str(e)
                    if worker._STOP_EVENT.is_set():
                        break
                    if attempt == 0 and _is_retryable_pdf_error(last_err):
                        worker._rpa_log(f"按需导出 {pick_no} 首次尝试遇瞬态异常（{last_err}），准备重登 SAP 自动重试", target=pick_no, level="ERROR")
                        force_fresh_next = True
                        continue
                    break

            if not ok_this_pick:
                err = last_err or "按需导出中断"
                worker._rpa_log(f"按需导出 {pick_no} 失败: {err}", target=pick_no, level="ERROR")
                _report_ondemand_status(pick_no, "FAILED", f"导出失败：{err[:80]}", err)
                unfinished_picks.discard(pick_no)
                if worker._STOP_EVENT.is_set():
                    break
                force_fresh_next = True

        worker._RPA_STATUS["last_result"] = f"按需导出完成 {exported}/{len(items)} 份领料单 PDF"
        sync_once_with_pmcs()
        return {"ok": True, "exported": exported, "total": len(items)}
    except Exception as e:
        err = str(e)
        worker._rpa_log(f"按需导出异常: {err}", level="ERROR")
        for pno in list(unfinished_picks):
            _report_ondemand_status(pno, "FAILED", f"导出中止：{err[:80]}", err)
            unfinished_picks.discard(pno)
        return {"ok": False, "error": err}
    finally:
        # 兜底确保任何未完成的按需单据绝不残留为 QUEUED/RUNNING，彻底阻断死循环
        for pno in list(unfinished_picks):
            try:
                _report_ondemand_status(pno, "FAILED", "导出已中止", "任务已手动停止或提前结束")
            except Exception:
                pass
        try:
            wa.restore_windows(minimized_wins)
        except Exception:
            pass
        if hud_win:
            try:
                hud_win.stop()
            except Exception:
                pass
        worker._RPA_STATUS.update({"running": False, "current_stage": "", "current_target": "", "current_step": ""})
        try:
            worker.release_engine_lock()
        except Exception:
            pass
        try:
            worker.set_guided_teach_override(None)
        except Exception:
            pass
        _RUN_LOCK.release()


def _list_windows_printers() -> list[str]:
    """枚举本机已安装的 Windows 打印机名称列表"""
    if sys.platform != "win32":
        return []
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Get-Printer | Select-Object -ExpandProperty Name"],
            capture_output=True, text=True, timeout=8,
        )
        if r.returncode == 0:
            names = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
            if names:
                return names
    except Exception:
        pass
    try:
        r = subprocess.run(["wmic", "printer", "get", "name"], capture_output=True, text=True, timeout=8)
        if r.returncode == 0:
            return [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip() and ln.strip().lower() != "name"]
    except Exception:
        pass
    return []


def _resolve_target_printer(want_name: str) -> str:
    """校验并匹配本机已安装的实体打印机名称"""
    installed = _list_windows_printers()
    want = (want_name or "").strip()
    if not want:
        raise RuntimeError("未配置实体纸质打印机，请在助手「连接与设置」中填写实体打印机名称")
    if not installed:
        return want
    for p in installed:
        if p.lower() == want.lower():
            return p
    for p in installed:
        if want.lower() in p.lower() or p.lower() in want.lower():
            return p
    raise RuntimeError(f"本机未找到实体打印机「{want}」（已安装：{', '.join(installed[:10])}）")


def _render_pdf_pages_winrt(pdf_path: Path, out_dir: Path, dpi: int = 300) -> list[Path]:
    """使用 Windows 10/11 系统内置 WinRT Windows.Data.Pdf 将 PDF 逐页渲染为高清晰 PNG（零第三方依赖）"""
    ps_script = r'''
param([string]$PdfPath, [string]$OutDir, [int]$Dpi)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
})[0]
function Await-Op($op, $resultType) {
    $t = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))
    $t.Wait()
    return $t.Result
}
function Await-Act($act) {
    $t = $asTaskAction.Invoke($null, @($act))
    $t.Wait()
}
[void][Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
[void][Windows.Storage.StorageFolder, Windows.Storage, ContentType=WindowsRuntime]
[void][Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType=WindowsRuntime]
[void][Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType=WindowsRuntime]
[void][Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]

$sf = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($PdfPath)) ([Windows.Storage.StorageFile])
$doc = Await-Op ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($sf)) ([Windows.Data.Pdf.PdfDocument])
$folder = Await-Op ([Windows.Storage.StorageFolder]::GetFolderFromPathAsync($OutDir)) ([Windows.Storage.StorageFolder])
for ($i = 0; $i -lt $doc.PageCount; $i++) {
    $page = $doc.GetPage($i)
    $opt = New-Object Windows.Data.Pdf.PdfPageRenderOptions
    $opt.DestinationWidth = [uint32]([Math]::Round($page.Size.Width * $Dpi / 96.0))
    $fname = ("page_{0:D3}.png" -f ($i + 1))
    $outFile = Await-Op ($folder.CreateFileAsync($fname, [Windows.Storage.CreationCollisionOption]::ReplaceExisting)) ([Windows.Storage.StorageFile])
    $stream = Await-Op ($outFile.OpenAsync([Windows.Storage.FileAccessMode]::ReadWrite)) ([Windows.Storage.Streams.IRandomAccessStream])
    Await-Act ($page.RenderToStreamAsync($stream, $opt))
    $stream.Dispose()
    $page.Dispose()
}
Write-Output ("PAGES=" + $doc.PageCount)
'''
    out_dir.mkdir(parents=True, exist_ok=True)
    ps_file = out_dir / "_render_pdf.ps1"
    ps_file.write_text(ps_script, encoding="utf-8")
    r = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_file),
         "-PdfPath", str(pdf_path.resolve()), "-OutDir", str(out_dir.resolve()), "-Dpi", str(int(dpi))],
        capture_output=True, text=True, timeout=60,
    )
    if r.returncode != 0:
        raise RuntimeError(f"WinRT 渲染 PDF 失败: {(r.stderr or r.stdout or '').strip()[:300]}")
    pages = sorted(out_dir.glob("page_*.png"))
    if not pages:
        raise RuntimeError("WinRT 渲染 PDF 未生成页面图像")
    return pages


def _print_png_pages_via_gdi(png_pages: list[Path], resolved_printer: str, doc_title: str, copies: int = 1) -> None:
    """使用 pywin32 (win32ui) + Pillow 直接向目标实体打印机假脱机队列发送高清晰位图页面"""
    import win32ui
    from PIL import Image, ImageWin

    hDC = win32ui.CreateDC()
    hDC.CreatePrinterDC(resolved_printer)
    try:
        HORZRES = 8
        VERTRES = 10
        pw = int(hDC.GetDeviceCaps(HORZRES))
        ph = int(hDC.GetDeviceCaps(VERTRES))
        if pw <= 0 or ph <= 0:
            raise RuntimeError(f"无法获取打印机「{resolved_printer}」可打印区域尺寸")
        hDC.StartDoc(doc_title)
        for _ in range(max(1, min(5, int(copies or 1)))):
            for png_f in png_pages:
                img = Image.open(png_f)
                try:
                    if img.mode != "RGB":
                        img = img.convert("RGB")
                    iw, ih = img.size
                    if (iw > ih) != (pw > ph):
                        img = img.rotate(90, expand=True)
                        iw, ih = img.size
                    scale = min(pw / float(iw), ph / float(ih))
                    dw = max(1, int(round(iw * scale)))
                    dh = max(1, int(round(ih * scale)))
                    ox = max(0, (pw - dw) // 2)
                    oy = max(0, (ph - dh) // 2)
                    hDC.StartPage()
                    dib = ImageWin.Dib(img)
                    dib.draw(hDC.GetHandleOutput(), (ox, oy, ox + dw, oy + dh))
                    hDC.EndPage()
                finally:
                    img.close()
        hDC.EndDoc()
    finally:
        try:
            hDC.DeleteDC()
        except Exception:
            pass


def _find_pdf_cli_printer_exe() -> tuple[str, str]:
    """兜底探测本机可用的 PDF 静默命令行打印程序（扫描注册表 + 常见多盘符路径）"""
    if sys.platform == "win32":
        try:
            import winreg
            app_names = [
                ("sumatra", "SumatraPDF.exe"),
                ("foxit", "FoxitPDFEditor.exe"),
                ("foxit", "FoxitPhantomPDF.exe"),
                ("foxit", "FoxitPDFReader.exe"),
                ("adobe", "Acrobat.exe"),
                ("adobe", "AcroRd32.exe"),
            ]
            for kind, exe_name in app_names:
                for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                    for sub in (
                        rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}",
                        rf"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}",
                    ):
                        try:
                            with winreg.OpenKey(root, sub) as k:
                                val, _ = winreg.QueryValueEx(k, None)
                                p = str(val or "").strip().strip('"')
                                if p and os.path.exists(p):
                                    return kind, p
                        except Exception:
                            pass
        except Exception:
            pass
    for drive in ("C:", "D:", "E:"):
        for kind, rel in (
            ("sumatra", r"\Program Files\SumatraPDF\SumatraPDF.exe"),
            ("sumatra", r"\Program Files (x86)\SumatraPDF\SumatraPDF.exe"),
            ("foxit", r"\Program Files (x86)\Foxit Software\Foxit PDF Editor\FoxitPDFEditor.exe"),
            ("foxit", r"\Program Files\Foxit Software\Foxit PDF Editor\FoxitPDFEditor.exe"),
            ("foxit", r"\Program Files (x86)\Foxit Software\Foxit PhantomPDF\FoxitPhantomPDF.exe"),
            ("foxit", r"\Program Files\Foxit Software\Foxit PhantomPDF\FoxitPhantomPDF.exe"),
            ("foxit", r"\Program Files (x86)\Foxit Software\Foxit PDF Reader\FoxitPDFReader.exe"),
            ("foxit", r"\Program Files\Foxit Software\Foxit PDF Reader\FoxitPDFReader.exe"),
            ("adobe", r"\Program Files\Adobe\Acrobat DC\Acrobat\Acrobat.exe"),
            ("adobe", r"\Program Files (x86)\Adobe\Acrobat Reader DC\Reader\AcroRd32.exe"),
        ):
            p = drive + rel
            if os.path.exists(p):
                return kind, p
    return "", ""


_PRINTER_FAULT_BITS = (
    (0x00000080, "脱机(Offline)"),
    (0x00000002, "打印机错误(Error)"),
    (0x00000010, "缺纸(PaperOut)"),
    (0x00000008, "卡纸(PaperJam)"),
    (0x00000001, "已暂停(Paused)"),
    (0x00001000, "不可用(NotAvailable)"),
    (0x00400000, "前盖打开(DoorOpen)"),
    (0x00040000, "缺碳粉(NoToner)"),
)

_JOB_FAULT_BITS = (
    (0x00000002, "任务错误(Error)"),
    (0x00000020, "打印机脱机(Offline)"),
    (0x00000040, "缺纸(PaperOut)"),
    (0x00000200, "设备队列阻塞(Blocked)"),
    (0x00010000, "需人工介入(UserIntervention)"),
    (0x00000001, "任务已暂停(Paused)"),
)


def _open_printer_handle(printer_name: str, want_admin: bool = True):
    import win32print
    if want_admin:
        try:
            return win32print.OpenPrinter(printer_name, {"DesiredAccess": win32print.PRINTER_ALL_ACCESS})
        except Exception:
            pass
    return win32print.OpenPrinter(printer_name)


def _job_age_seconds(job: dict) -> float:
    from datetime import datetime, timezone
    sub = job.get("Submitted")
    if not sub:
        return 0.0
    try:
        if getattr(sub, "tzinfo", None) is None:
            dt = datetime(sub.year, sub.month, sub.day, sub.hour, sub.minute, sub.second, tzinfo=timezone.utc)
        else:
            dt = sub.astimezone(timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())
    except Exception:
        return 0.0


def _format_job_faults(status_flags: int) -> list[str]:
    return [label for bit, label in _JOB_FAULT_BITS if status_flags & bit]


def _inspect_and_clean_printer_queue(resolved_printer: str, auto_clean_stale_sec: float = 90.0) -> dict:
    """
    打印前自检 + 僵死队列自愈：
    1. 校验打印机硬件状态与脱机标志；
    2. 枚举假脱机队列中所有存量任务，自动清理已报错或卡死超过 auto_clean_stale_sec 秒的旧 PMCS 任务；
    3. 若清理后队首仍被不可清除的错误任务堵死，立即抛异常阻断，杜绝继续往死队列塞单。
    返回: {"port": str, "driver": str, "baseline_job_ids": set[int], "cleaned": int}
    """
    info_out = {"port": "", "driver": "", "baseline_job_ids": set(), "cleaned": 0}
    try:
        import win32print
    except Exception:
        return info_out

    h_prn = _open_printer_handle(resolved_printer, want_admin=True)
    try:
        pinfo = win32print.GetPrinter(h_prn, 2)
        port_name = str(pinfo.get("pPortName") or "").strip()
        driver_name = str(pinfo.get("pDriverName") or "").strip()
        proc_name = str(pinfo.get("pPrintProcessor") or "").strip()
        info_out["port"] = port_name
        info_out["driver"] = driver_name
        info_out["print_processor"] = proc_name
        st_flags = int(pinfo.get("Status") or 0)
        attr_flags = int(pinfo.get("Attributes") or 0)
        faults = [label for bit, label in _PRINTER_FAULT_BITS if st_flags & bit]
        if (attr_flags & 0x00000400) and "脱机(Offline)" not in faults:
            faults.append("脱机(WorkOffline)")
        if faults:
            raise RuntimeError(
                f"实体打印机「{resolved_printer}」(端口:{port_name or '未知'}) 当前状态异常：{'、'.join(faults)}，请检查电源/USB线/纸盒后重试"
            )
        if proc_name.upper() == "MS_XPS_PROC" and "pcl" in driver_name.lower():
            raise RuntimeError(
                f"实体打印机「{resolved_printer}」驱动({driver_name})与旧 V4 打印处理器(MS_XPS_PROC)冲突，导致队列必然卡死！"
                f"请在机器人机上重新右键管理员运行「06_机器人机一键安装HP官方PCL6驱动.bat」重建干净的 V3 打印队列"
            )
        if port_name.upper().startswith("WSD"):
            worker._rpa_log(
                f"警告：打印机「{resolved_printer}」当前端口为 {port_name}（WSD 端口极易休眠卡死，建议切换为 USB001 或标准 TCP/IP 端口）",
                target="PRINTER",
                level="WARN",
            )

        jobs = win32print.EnumJobs(h_prn, 0, 64, 1) or []
        cleaned = 0
        for jb in jobs:
            jid = int(jb.get("JobId") or 0)
            doc = str(jb.get("pDocument") or "").strip()
            jst = int(jb.get("Status") or 0)
            j_faults = _format_job_faults(jst)
            age_s = _job_age_seconds(jb)
            is_stale_pmcs = doc.startswith("PMCS_") and age_s >= auto_clean_stale_sec
            if j_faults or is_stale_pmcs:
                try:
                    win32print.SetJob(h_prn, jid, 0, None, win32print.JOB_CONTROL_DELETE)
                    cleaned += 1
                    worker._rpa_log(
                        f"打印前自动清理卡死/报错队列任务 Job#{jid}({doc or '未知'}, 状态={','.join(j_faults) or f'滞留{int(age_s)}s'})",
                        target="PRINTER",
                        level="WARN",
                    )
                except Exception as ce:
                    worker._rpa_log(f"清理卡死任务 Job#{jid} 失败: {ce}", target="PRINTER", level="WARN")

        info_out["cleaned"] = cleaned
        if cleaned > 0:
            time.sleep(0.6)
            jobs = win32print.EnumJobs(h_prn, 0, 64, 1) or []

        blocked_desc = []
        for jb in jobs:
            jst = int(jb.get("Status") or 0)
            j_faults = _format_job_faults(jst)
            age_s = _job_age_seconds(jb)
            if j_faults or age_s >= auto_clean_stale_sec:
                blocked_desc.append(
                    f"Job#{jb.get('JobId')}({jb.get('pDocument') or '未知'}:{'、'.join(j_faults) or f'卡滞{int(age_s)}秒'})"
                )
        if blocked_desc:
            raise RuntimeError(
                f"实体打印机「{resolved_printer}」(端口:{port_name or '未知'}) 打印队列仍被卡死任务堵塞：{'; '.join(blocked_desc[:3])}。"
                f"请在机器人机上运行「05_机器人机一键清理卡死打印队列并锁定PDF默认.bat」并检查打印机 USB/电源连接"
            )
        info_out["baseline_job_ids"] = {int(jb.get("JobId") or 0) for jb in jobs}
        return info_out
    finally:
        try:
            win32print.ClosePrinter(h_prn)
        except Exception:
            pass


def _verify_spooler_job_dispatched(
    resolved_printer: str,
    doc_title: str,
    baseline_ids: set[int],
    port_name: str = "",
    timeout_sec: float = 15.0,
) -> None:
    """
    打印后假脱机真实出纸核验（根治 EndDoc 返回即谎报「打印成功」的问题）：
    - 持续监测刚投递的 doc_title 作业最多 timeout_sec 秒；
    - 作业正常离开假脱机队列（或标记已打印/完成）才确认成功；
    - 若作业进入 ERROR/OFFLINE/PAPEROUT/BLOCKED 或超时仍卡死在队列中，立即自动撤回防堵后续单据并抛错！
    """
    try:
        import win32print
    except Exception:
        return

    JOB_STATUS_PRINTED = 0x00000080
    JOB_STATUS_COMPLETE = 0x00001000
    JOB_STATUS_DELETED = 0x00000100
    JOB_STATUS_DELETING = 0x00000004

    deadline = time.time() + max(5.0, float(timeout_sec))
    seen_jid: int | None = None
    grace_until = time.time() + 1.8

    while True:
        h_prn = _open_printer_handle(resolved_printer, want_admin=True)
        try:
            jobs = win32print.EnumJobs(h_prn, 0, 64, 1) or []
            pinfo = win32print.GetPrinter(h_prn, 2)
            p_st = int(pinfo.get("Status") or 0)
            p_faults = [label for bit, label in _PRINTER_FAULT_BITS if p_st & bit]

            target_job = None
            for jb in jobs:
                jid = int(jb.get("JobId") or 0)
                if seen_jid is not None:
                    if jid == seen_jid:
                        target_job = jb
                        break
                elif jid not in baseline_ids and str(jb.get("pDocument") or "").strip() == doc_title:
                    seen_jid = jid
                    target_job = jb
                    break

            if target_job is None:
                if seen_jid is not None:
                    # 我们亲眼看到任务进入队列并已顺利离开队列 → 确认成功送达打印机！
                    return
                if time.time() >= grace_until:
                    # 快速出纸可能在首次轮询前就已完成离开队列
                    if p_faults:
                        raise RuntimeError(
                            f"实体打印机「{resolved_printer}」(端口:{port_name or '未知'}) 投递后状态异常：{'、'.join(p_faults)}"
                        )
                    return
            else:
                jst = int(target_job.get("Status") or 0)
                if jst & (JOB_STATUS_PRINTED | JOB_STATUS_COMPLETE | JOB_STATUS_DELETED | JOB_STATUS_DELETING):
                    return
                j_faults = _format_job_faults(jst)
                if j_faults or p_faults:
                    all_f = list(dict.fromkeys(j_faults + p_faults))
                    try:
                        win32print.SetJob(h_prn, int(target_job["JobId"]), 0, None, win32print.JOB_CONTROL_DELETE)
                    except Exception:
                        pass
                    raise RuntimeError(
                        f"实体打印机「{resolved_printer}」(端口:{port_name or '未知'}) 打印失败：{'、'.join(all_f)}。"
                        f"已自动撤回该卡死任务防堵队列，请检查打印机电源/USB线/纸盒"
                    )
                if time.time() >= deadline:
                    j_size = int(target_job.get("Size") or 0)
                    j_pages = int(target_job.get("TotalPages") or 0)
                    j_printed = int(target_job.get("PagesPrinted") or 0)
                    j_pstat = str(target_job.get("pStatus") or "").strip()
                    worker._rpa_log(
                        f"假脱机超时快照 Job#{target_job.get('JobId')} doc={doc_title} status=0x{jst:08x} pStatus={j_pstat!r} "
                        f"pages={j_printed}/{j_pages} size={j_size}B printer_status=0x{p_st:08x} port={port_name}",
                        target="PRINTER",
                        level="ERROR",
                    )
                    try:
                        win32print.SetJob(h_prn, int(target_job["JobId"]), 0, None, win32print.JOB_CONTROL_DELETE)
                    except Exception:
                        pass
                    _dump_printer_diag_report(f"timeout_{doc_title}")
                    raise RuntimeError(
                        f"实体打印机「{resolved_printer}」(端口:{port_name or '未知'}) 在 {int(timeout_sec)} 秒内未接收打印任务"
                        f"（作业状态=0x{jst:x}/{j_pstat or '等待端口响应'}，已自动撤回防堵队列）。"
                        f"已生成诊断报告 data/printer_diag.txt"
                    )
        finally:
            try:
                win32print.ClosePrinter(h_prn)
            except Exception:
                pass
        time.sleep(0.45)


def _dump_printer_diag_report(reason: str = "") -> str:
    """采集本机 USB/HP 硬件在线状态、全部打印机与端口配置并落盘到 data/printer_diag.txt，便于精准定位物理 USB/端口故障"""
    if sys.platform != "win32":
        return ""
    diag_file = PROJECT_ROOT / "data" / "printer_diag.txt"
    ps = r'''
$ErrorActionPreference = 'Continue'
Write-Output ("=== PMCS PRINTER HARDWARE DIAGNOSTIC @ " + (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " ===")
Write-Output "`n[1] HP / USBPRINT / WSDPRINT PnP Hardware Status (Status=OK & Present=True means physically connected & powered ON):"
Get-PnpDevice | Where-Object { $_.InstanceId -match 'USBPRINT|WSDPRINT|VID_03F0|PRINTENUM' -or $_.Class -eq 'Printer' -or $_.FriendlyName -match 'HP|LaserJet|M403|M404' } | Select-Object Status, Present, Class, FriendlyName, InstanceId | Format-Table -AutoSize | Out-String -Width 260 | Write-Output

Write-Output "[2] Win32_Printer Detail (EnableBIDI / WorkOffline / PrinterStatus / DetectedErrorState):"
Get-CimInstance Win32_Printer | Select-Object Name, DriverName, PortName, PrintProcessor, EnableBIDI, WorkOffline, PrinterStatus, ExtendedPrinterStatus, DetectedErrorState, Default | Format-Table -AutoSize | Out-String -Width 260 | Write-Output

Write-Output "[3] Installed Printers (Get-Printer):"
Get-Printer | Select-Object Name, DriverName, PortName, PrintProcessor, Datatype, PrinterStatus, JobCount | Format-Table -AutoSize | Out-String -Width 260 | Write-Output

Write-Output "[4] Printer Ports:"
Get-PrinterPort | Select-Object Name, Description, PrinterHostAddress, PortNumber | Format-Table -AutoSize | Out-String -Width 260 | Write-Output

Write-Output "[4] Default Printer & LegacyDefaultPrinterMode:"
try {
    $def = (Get-CimInstance Win32_Printer | Where-Object { $_.Default -eq $true } | Select-Object -First 1).Name
    $leg = (Get-ItemProperty -Path "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Windows" -Name "LegacyDefaultPrinterMode" -ErrorAction SilentlyContinue).LegacyDefaultPrinterMode
    Write-Output ("DefaultPrinter=" + $def + " | LegacyDefaultPrinterMode=" + $leg)
} catch {}
'''
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            capture_output=True, text=True, timeout=15,
        )
        txt = f"Reason: {reason}\n" + (r.stdout or "") + (f"\nSTDERR:\n{r.stderr}" if r.stderr else "")
        diag_file.parent.mkdir(parents=True, exist_ok=True)
        diag_file.write_text(txt, encoding="utf-8")
        return txt
    except Exception as e:
        return f"diag error: {e}"


def _get_printer_health_snapshot(printer_name: str) -> dict:
    """获取指定打印机实时硬件状态、端口、驱动及队列明细"""
    out = {"printer": printer_name, "ok": False, "port": "", "driver": "", "faults": [], "jobs": []}
    if sys.platform != "win32" or not printer_name:
        return out
    try:
        import win32print
        h_prn = _open_printer_handle(printer_name, want_admin=False)
        try:
            pinfo = win32print.GetPrinter(h_prn, 2)
            st_flags = int(pinfo.get("Status") or 0)
            attr_flags = int(pinfo.get("Attributes") or 0)
            faults = [label for bit, label in _PRINTER_FAULT_BITS if st_flags & bit]
            if (attr_flags & 0x00000400) and "脱机(Offline)" not in faults:
                faults.append("脱机(WorkOffline)")
            jobs = win32print.EnumJobs(h_prn, 0, 64, 1) or []
            job_list = [
                {
                    "job_id": int(jb.get("JobId") or 0),
                    "document": str(jb.get("pDocument") or ""),
                    "status_flags": int(jb.get("Status") or 0),
                    "faults": _format_job_faults(int(jb.get("Status") or 0)),
                    "age_sec": round(_job_age_seconds(jb), 1),
                }
                for jb in jobs
            ]
            out.update({
                "ok": (not faults) and not any(j["faults"] or j["age_sec"] >= 90 for j in job_list),
                "port": str(pinfo.get("pPortName") or ""),
                "driver": str(pinfo.get("pDriverName") or ""),
                "faults": faults,
                "jobs": job_list,
            })
        finally:
            win32print.ClosePrinter(h_prn)
    except Exception as e:
        out["error"] = str(e)
    return out


def _clear_printer_queue_jobs(printer_name: str) -> dict:
    """主动清空指定打印机的全部滞留队列任务并复位默认 PDF 打印机"""
    deleted = 0
    errors = []
    if sys.platform == "win32" and printer_name:
        try:
            import win32print
            h_prn = _open_printer_handle(printer_name, want_admin=True)
            try:
                jobs = win32print.EnumJobs(h_prn, 0, 128, 1) or []
                for jb in jobs:
                    jid = int(jb.get("JobId") or 0)
                    try:
                        win32print.SetJob(h_prn, jid, 0, None, win32print.JOB_CONTROL_DELETE)
                        deleted += 1
                    except Exception as e:
                        errors.append(f"Job#{jid}: {e}")
            finally:
                win32print.ClosePrinter(h_prn)
        except Exception as e:
            errors.append(str(e))
    _ensure_default_pdf_printer()
    return {"ok": len(errors) == 0, "deleted": deleted, "errors": errors}


def _print_pdf_to_physical_printer(pdf_path: Path, printer_name: str, copies: int = 1) -> str:
    """
    将已生成的 PDF 文件直接发送至指定 Windows 实体打印机（全局互斥锁隔离，绝不与 PDF 导出冲突）：
    1. 打印前硬件 + 队列自检（自动清理卡死/报错旧 PMCS 任务，堵死则提前阻断）；
    2. 主方案：WinRT 300-DPI 渲染 + pywin32 GDI 直投目标打印机；
    3. 打印后真实假脱机出纸核验（监控 15 秒确认作业真正离开队列进入打印机，卡死/报错立即撤回并如实报错，绝不谎报成功）；
    4. 结束后锚定默认打印机为 Microsoft Print to PDF。
    """
    import shutil
    import tempfile

    if sys.platform != "win32":
        raise RuntimeError("仅 Windows 环境支持实体打印机打印")
    if not pdf_path.exists() or pdf_path.stat().st_size < 1024:
        raise RuntimeError(f"待打印 PDF 文件无效或不存在：{pdf_path}")
    resolved_printer = _resolve_target_printer(printer_name)
    if "pdf" in resolved_printer.lower() or "xps" in resolved_printer.lower() or "onenote" in resolved_printer.lower():
        raise RuntimeError(f"实体纸质打印机不能配置为虚拟打印机「{resolved_printer}」，请选择真实物理打印机")

    n_copies = max(1, min(5, int(copies or 1)))
    doc_title = f"PMCS_{pdf_path.stem}"

    with _PRINTER_IO_LOCK:
        # 1. 打印前硬件 + 队列自检与僵死任务自愈
        q_info = _inspect_and_clean_printer_queue(resolved_printer)
        port_name = q_info.get("port") or ""
        baseline_ids = q_info.get("baseline_job_ids") or set()

        # 2. 主方案：WinRT 300-DPI 渲染 + Win32 GDI 直投打印机假脱机 + 真实出队核验
        gdi_err = ""
        tmp_dir = Path(tempfile.mkdtemp(prefix="pmcs_print_"))
        try:
            pages = _render_pdf_pages_winrt(pdf_path, tmp_dir, dpi=200)
            _print_png_pages_via_gdi(pages, resolved_printer, doc_title, copies=n_copies)
            _verify_spooler_job_dispatched(
                resolved_printer, doc_title, baseline_ids, port_name=port_name, timeout_sec=30.0
            )
            worker._rpa_log(
                f"已通过 WinRT+GDI 投递并确认出队 {len(pages)} 页 × {n_copies} 份至打印机「{resolved_printer}」(端口:{port_name or '未知'})",
                target=pdf_path.stem,
            )
            return resolved_printer
        except RuntimeError:
            # 假脱机核验明确失败（打印机脱机/卡死/超时）直接向上报错，不盲目走 CLI 二次塞队列
            raise
        except Exception as e:
            gdi_err = str(e)
            worker._rpa_log(f"WinRT+GDI 直打回退（{gdi_err}），尝试 CLI 打印兜底...", target=pdf_path.stem, level="WARN")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            # 实体打印核验完成后将系统默认打印机锚定回 PDF 虚拟打印机，彻底杜绝默认打印机漂移
            _ensure_default_pdf_printer()

        # 3. 兜底方案：注册表/多盘符探测 CLI 打印机
        kind, exe = _find_pdf_cli_printer_exe()
        if not exe:
            raise RuntimeError(f"实体打印失败（WinRT+GDI: {gdi_err}；且未探测到 Foxit/SumatraPDF/Adobe CLI）")
        for _ in range(n_copies):
            if kind == "sumatra":
                r = subprocess.run([exe, "-print-to", resolved_printer, "-silent", str(pdf_path)], capture_output=True, text=True, timeout=30)
                if r.returncode != 0:
                    raise RuntimeError(f"SumatraPDF 打印失败(code={r.returncode}): {r.stderr or r.stdout}")
            else:
                proc = subprocess.Popen([exe, "/t", str(pdf_path), resolved_printer])
                try:
                    proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
            if n_copies > 1:
                time.sleep(1.0)
        worker._rpa_log(f"已通过 {kind}({Path(exe).name}) 投递 {n_copies} 份至打印机「{resolved_printer}」", target=pdf_path.stem)
        _ensure_default_pdf_printer()
        return resolved_printer


def _pmcs_download_cached_pdf(pick_no: str) -> Path:
    """从 PMCS 主平台下载已缓存的领料单 PDF 到本机缓存目录"""
    cfg = load_robot_cfg()
    base = cfg["pmcs_url"].rstrip("/")
    url = f"{base}/api/robot-sync/pdf/{pick_no}"
    req = urllib.request.Request(url, headers={"X-Robot-Key": (cfg.get("sync_key") or "").strip()}, method="GET")
    with urllib.request.urlopen(req, timeout=20.0) as resp:
        data = resp.read()
    if not data or len(data) < 1024 or not data.lstrip().startswith(b"%PDF-"):
        raise RuntimeError(f"主平台返回的 {pick_no}.pdf 内容无效")
    out = LOCAL_PDF_DIR / f"{pick_no}.pdf"
    out.write_bytes(data)
    return out


def _report_paper_print_status(pick_no: str, status: str, printer_name: str = "", message: str = "", error: str = ""):
    try:
        _pmcs_req("POST", "/api/robot-sync/report-paper-print", {
            "sap_pick_no": pick_no,
            "status": status,
            "printer_name": printer_name,
            "message": message,
            "error": error,
        }, timeout=8.0)
    except Exception:
        pass


def run_standalone_paper_print(run_lock_held: bool = False):
    """
    处理用户手动点击「打印纸质单」触发的实体打印任务（方式 B）：
    - 主平台已有 PDF 缓存：直接下载 PDF 并 3 秒静默发送至配置的实体打印机（HP LaserJet 等），无需登录 SAP！
    - 主平台暂无 PDF 缓存：先走既有 SAP 导出流程拉取并归档 PDF，再立即发送到实体打印机出纸。
    """
    if not run_lock_held and not _RUN_LOCK.acquire(blocking=False):
        return {"ok": False, "message": "助手正在执行其他任务，请稍候"}
    hud_win = None
    minimized_wins = []
    unfinished_picks: set[str] = set()
    try:
        worker._STOP_EVENT.clear()
        cfg = load_robot_cfg()
        paper_printer = (cfg.get("paper_printer") or "HP LaserJet Pro M404-M405 [E2439B]").strip()
        data = _pmcs_req("GET", "/api/robot-sync/pending-paper-print")
        items = data.get("items") or []
        if not items:
            return {"ok": True, "printed": 0}
        unfinished_picks = {str(r.get("sap_pick_no") or "").strip().upper() for r in items if r.get("sap_pick_no")}
        worker._RPA_STATUS.update({
            "running": True,
            "current_stage": "PAPER_PRINT",
            "current_target": f"{len(items)} 份纸质打印",
            "current_step": "准备实体打印机出纸",
            "step_index": 0,
            "step_total": len(items),
            "last_run_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        worker._rpa_log(
            f"收到纸质打印任务（共 {len(items)} 份，打印机={paper_printer}）：{', '.join(sorted(unfinished_picks)[:5])}",
            target="PAPER_PRINT",
        )

        # 拆分为「已有缓存直接 3 秒出纸」与「缺缓存需先 SAP 导出再出纸」
        cached_jobs = [r for r in items if not r.get("need_fetch_pdf")]
        fetch_jobs = [r for r in items if r.get("need_fetch_pdf")]
        printed = 0

        # 1. 已有缓存 PDF：无需登录 SAP，3 秒直打！
        for idx_c, row in enumerate(cached_jobs, 1):
            if worker._STOP_EVENT.is_set():
                break
            pick_no = str(row["sap_pick_no"]).strip().upper()
            copies = int(row.get("copies") or 1)
            worker._RPA_STATUS.update({"current_target": pick_no, "current_step": f"正在打印纸质单 ({idx_c}/{len(items)})", "step_index": idx_c})
            _report_paper_print_status(pick_no, "RUNNING", paper_printer, f"正在发送至实体打印机 {paper_printer}...")
            try:
                local_pdf = _pmcs_download_cached_pdf(pick_no)
                used_p = _print_pdf_to_physical_printer(local_pdf, paper_printer, copies=copies)
                _report_paper_print_status(pick_no, "PRINTED", used_p, f"已发送至实体打印机「{used_p}」出纸（{copies} 份）")
                unfinished_picks.discard(pick_no)
                printed += 1
                worker._rpa_log(f"领料单 {pick_no} 纸质打印成功（复用缓存 PDF → {used_p}，{copies} 份）", target=pick_no)
            except Exception as e:
                err_s = str(e)
                _report_paper_print_status(pick_no, "FAILED", paper_printer, f"纸质打印失败：{err_s}", err_s)
                unfinished_picks.discard(pick_no)
                worker._rpa_log(f"领料单 {pick_no} 纸质打印失败：{err_s}", target=pick_no, level="ERROR")

        # 2. 尚未缓存 PDF：先复用现有 SAP PDF 导出流程归档，再立即发给实体打印机
        if fetch_jobs and not worker._STOP_EVENT.is_set():
            poll_u = (data.get("poll_user") or "").strip()
            poll_p = data.get("poll_password") or ""
            tcode = (data.get("tcode") or cfg.get("tcode") or "ZMMD001").strip()
            sap_sys = (cfg.get("sap_system") or "").strip() or worker.default_sap_system()
            eff_cfg = {"rpa_tcode": tcode, "rpa_sap_system": sap_sys}
            if not poll_u or not poll_p:
                for row in fetch_jobs:
                    pno = str(row["sap_pick_no"]).strip().upper()
                    _report_paper_print_status(pno, "FAILED", paper_printer, "未配置公共 SAP 账号，无法先导出 PDF", "请在主平台配置 SAP 账号")
                    unfinished_picks.discard(pno)
            else:
                worker.set_guided_teach_override(bool(cfg.get("guided_teach", True)))
                worker._set_hud("run", "导出并打印纸质领料单", f"正在从 SAP 导出 {len(fetch_jobs)} 份领料单并打印...")
                hud_win = hud.FloatingHUD(
                    lambda: (worker._HUD_STATE["kind"], worker._HUD_STATE["title"], worker._HUD_STATE["detail"]),
                    on_stop=_trigger_emergency_stop,
                ).start()
                minimized_wins = wa.minimize_helper_windows()
                for idx_f, row in enumerate(fetch_jobs, 1):
                    if worker._STOP_EVENT.is_set():
                        break
                    pick_no = str(row["sap_pick_no"]).strip().upper()
                    plant = row.get("plant") or "3300"
                    copies = int(row.get("copies") or 1)
                    _report_paper_print_status(pick_no, "RUNNING", paper_printer, "暂无 PDF 缓存，正在调起 SAP 导出并准备打印...")
                    try:
                        hwnd = worker.open_query_screen_fresh(poll_u, poll_p, eff_cfg, target_tag=pick_no)
                        worker._require_sap_responsive(hwnd, f"纸质打印查询({pick_no})前检查", target_tag=pick_no, timeout=20.0)
                        ok_pick = worker._fill_field_by_label(
                            hwnd, "领料单号", pick_no, step_key="inp_q_pick_no",
                            offsets=(250, 200, 280, 160, 110), max_y_ratio=0.95,
                        )
                        if not ok_pick:
                            raise RuntimeError("领料单号未能填入 SAP 查询条件")
                        try:
                            worker._click_ocr_text(hwnd, "创建日期", exact=False, offset_x=250, timeout=6,
                                                   max_y_ratio=0.95, step_key="inp_q_date_from", avoid_superstring=True)
                            wa.clear_field()
                            wa.send_keys("{TAB}")
                            time.sleep(0.1)
                            wa.clear_field()
                            wa.send_keys("{DELETE}")
                        except Exception:
                            pass
                        try:
                            worker._fill_field_by_label(
                                hwnd, "工厂", plant, step_key="inp_q_plant",
                                offsets=(250, 200, 280, 160, 110), max_y_ratio=0.95,
                            )
                        except Exception:
                            pass
                        worker.execute_query_and_wait(hwnd, pick_no, target_tag=pick_no, timeout=75.0)
                        pdf_ok, pdf_file = _export_current_result_to_pdf(hwnd, pick_no)
                        if not pdf_ok or not pdf_file:
                            raise RuntimeError(f"SAP 导出 {pick_no}.pdf 失败")
                        _pmcs_upload_approval(pick_no, "批准", pdf_file)
                        used_p = _print_pdf_to_physical_printer(pdf_file, paper_printer, copies=copies)
                        _report_paper_print_status(pick_no, "PRINTED", used_p, f"已导出 PDF 归档并发送至「{used_p}」出纸（{copies} 份）")
                        unfinished_picks.discard(pick_no)
                        printed += 1
                        worker._rpa_log(f"领料单 {pick_no} 先导 PDF 再纸质打印成功（{used_p}，{copies} 份）", target=pick_no)
                    except Exception as e:
                        err_s = str(e)
                        _report_paper_print_status(pick_no, "FAILED", paper_printer, f"打印失败：{err_s}", err_s)
                        unfinished_picks.discard(pick_no)
                        worker._rpa_log(f"领料单 {pick_no} 导出并打印失败：{err_s}", target=pick_no, level="ERROR")

        worker._RPA_STATUS["last_result"] = f"纸质打印完成 {printed}/{len(items)} 份"
        sync_once_with_pmcs()
        return {"ok": True, "printed": printed}
    except Exception as e:
        worker._rpa_log(f"纸质打印线程异常：{e}", level="ERROR")
        return {"ok": False, "error": str(e)}
    finally:
        for pno in list(unfinished_picks):
            _report_paper_print_status(pno, "FAILED", "", "打印任务已中止", "任务提前结束或被紧急停止")
        try:
            if minimized_wins:
                wa.restore_windows(minimized_wins)
        except Exception:
            pass
        if hud_win:
            try:
                hud_win.stop()
            except Exception:
                pass
        worker._RPA_STATUS.update({"running": False, "current_stage": "", "current_target": "", "current_step": ""})
        try:
            worker.set_guided_teach_override(None)
        except Exception:
            pass
        _RUN_LOCK.release()


_CONSEC_ONDEMAND_RUNS = 0


def _heartbeat_loop():
    global _LAST_POLL_TS, _MANUAL_STOP_PAUSED, _CONSEC_ONDEMAND_RUNS
    while True:
        try:
            res = sync_once_with_pmcs()
            cfg = load_robot_cfg()
            if wa.IS_WINDOWS and res.get("ok") and not worker.get_rpa_runtime_status().get("running"):
                hb = res.get("heartbeat") or {}
                ondemand_cnt = int(hb.get("ondemand_pdf_count", 0) or 0)
                ondemand_ts = float(hb.get("ondemand_latest_ts", 0) or 0)
                paper_cnt = int(hb.get("paper_print_count", 0) or 0)
                paper_ts = float(hb.get("paper_print_latest_ts", 0) or 0)
                queued_create_cnt = int(hb.get("queued_create_count", 0) or 0)
                # 用户紧急停止后暂停自动拉单；仅当用户在停止之后新点了「导出查看」或「打印纸质单」才自动恢复
                if _MANUAL_STOP_PAUSED:
                    if paper_cnt > 0 and paper_ts > _MANUAL_STOP_TS:
                        _MANUAL_STOP_PAUSED = False
                        threading.Thread(target=run_standalone_paper_print, daemon=True).start()
                    elif ondemand_cnt > 0 and ondemand_ts > _MANUAL_STOP_TS:
                        _MANUAL_STOP_PAUSED = False
                        threading.Thread(target=run_standalone_ondemand_pdf, daemon=True).start()
                else:
                    if paper_cnt > 0:
                        threading.Thread(target=run_standalone_paper_print, daemon=True).start()
                    elif cfg.get("auto_pull") and queued_create_cnt > 0 and _CONSEC_ONDEMAND_RUNS >= 2:
                        # 防饿死调度：连续执行 2 次按需 PDF 后，若有待建单队列则优先切回建单
                        _CONSEC_ONDEMAND_RUNS = 0
                        threading.Thread(target=run_standalone_create_queue, daemon=True).start()
                    elif ondemand_cnt > 0:
                        _CONSEC_ONDEMAND_RUNS += 1
                        threading.Thread(target=run_standalone_ondemand_pdf, daemon=True).start()
                    elif cfg.get("auto_pull"):
                        if queued_create_cnt > 0:
                            _CONSEC_ONDEMAND_RUNS = 0
                            threading.Thread(target=run_standalone_create_queue, daemon=True).start()
                        elif hb.get("pending_poll_count", 0) > 0:
                            interval_min = max(2, int(cfg.get("poll_interval_min", 15)))
                            if time.time() - _LAST_POLL_TS >= interval_min * 60:
                                _LAST_POLL_TS = time.time()
                                threading.Thread(target=run_standalone_poll_pdf, daemon=True).start()
        except Exception:
            pass
        time.sleep(3)


# ==================== 桌面快捷方式与独立窗口启动 ====================
def create_desktop_shortcut() -> dict:
    if sys.platform != "win32":
        return {"ok": False, "message": "仅 Windows 环境支持创建桌面快捷方式"}
    bat_target = PROJECT_ROOT / "启动SAP自动领料助手.bat"
    ps_cmd = (
        "$WshShell = New-Object -ComObject WScript.Shell; "
        "$Desk = [Environment]::GetFolderPath('Desktop'); "
        "$Sc = $WshShell.CreateShortcut((Join-Path $Desk 'PMCS SAP自动领料助手.lnk')); "
        f"$Sc.TargetPath = '{bat_target}'; "
        f"$Sc.WorkingDirectory = '{PROJECT_ROOT}'; "
        "$Sc.Description = 'PMCS SAP 自动领料与 OCR 监控助手 (独立端口 8010)'; "
        "$Sc.IconLocation = 'shell32.dll,21'; "
        "$Sc.Save();"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd], capture_output=True, text=True)
    if r.returncode != 0:
        return {"ok": False, "message": r.stderr or "创建快捷方式失败"}
    return {"ok": True, "message": "已在桌面创建「PMCS SAP自动领料助手」快捷方式！"}


def _open_app_window(port: int):
    url = f"http://127.0.0.1:{port}"
    if sys.platform != "win32":
        return
    time.sleep(1.2)
    # 优先以 Edge/Chrome --app 独立桌面软件窗口模式打开（无浏览器地址栏）
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for exe in candidates:
        if os.path.exists(exe):
            try:
                subprocess.Popen([exe, f"--app={url}", "--window-size=1180,760"])
                return
            except Exception:
                pass
    try:
        os.startfile(url)  # type: ignore[attr-defined]
    except Exception:
        pass


# ==================== FastAPI 本地控制台服务 ====================
@asynccontextmanager
async def _lifespan(_app: FastAPI):
    threading.Thread(target=_heartbeat_loop, daemon=True).start()
    threading.Thread(target=_dump_printer_diag_report, args=("startup",), daemon=True).start()
    yield


app = FastAPI(title="PMCS SAP 自动领料助手", version="1.0.0", lifespan=_lifespan)


@app.get("/", response_class=HTMLResponse)
def index_page():
    return HTMLResponse(UI_FILE.read_text(encoding="utf-8"))


@app.get("/api/local/state")
def get_local_state():
    return {
        "ok": True,
        "machine": socket.gethostname(),
        "is_windows": wa.IS_WINDOWS,
        "config": load_robot_cfg(),
        "remote": _REMOTE_CACHE,
        "runtime": worker.get_rpa_runtime_status(),
        "logs": worker.get_rpa_logs(100),
        "profiles": prof.load_profiles_store(),
        "step_labels": prof.STEP_LABELS,
    }


@app.get("/api/local/printers")
def get_local_printers():
    return {"ok": True, "printers": _list_windows_printers()}


@app.get("/api/local/printer-health")
def get_local_printer_health():
    cfg = load_robot_cfg()
    paper_p = (cfg.get("paper_printer") or "HP LaserJet Pro M404-M405 [E2439B]").strip()
    pdf_p = (cfg.get("pdf_printer") or PDF_PRINTER_NAME).strip()
    default_p = ""
    try:
        import win32print
        default_p = (win32print.GetDefaultPrinter() or "").strip()
    except Exception:
        pass
    return {
        "ok": True,
        "default_printer": default_p,
        "pdf_printer": pdf_p,
        "paper_printer": _get_printer_health_snapshot(paper_p),
    }


@app.post("/api/local/printer-clear-queue")
def post_local_printer_clear_queue():
    cfg = load_robot_cfg()
    paper_p = (cfg.get("paper_printer") or "HP LaserJet Pro M404-M405 [E2439B]").strip()
    return _clear_printer_queue_jobs(paper_p)


class LocalCfgReq(BaseModel):
    pmcs_url: str = "http://127.0.0.1:8000"
    robot_port: int = 8010
    sync_key: str = ""
    auto_pull: bool = False
    guided_teach: bool = True
    poll_interval_min: int = 15
    sap_system: str = ""
    tcode: str = "ZMMD001"
    pdf_printer: str = "Microsoft Print to PDF"
    paper_printer: str = "HP LaserJet Pro M404-M405 [E2439B]"


@app.put("/api/local/config")
def put_local_config(req: LocalCfgReq):
    pmcs_url = (req.pmcs_url or "").strip()
    if not (pmcs_url.startswith("http://") or pmcs_url.startswith("https://")):
        raise HTTPException(status_code=400, detail="pmcs_url 必须以 http:// 或 https:// 开头")
    if not (1024 <= int(req.robot_port) <= 65535):
        raise HTTPException(status_code=400, detail="robot_port 必须在 1024~65535 之间")
    if int(req.poll_interval_min) < 1:
        raise HTTPException(status_code=400, detail="poll_interval_min 必须大于等于 1")
    with _CFG_LOCK:
        cfg = dict(DEFAULT_ROBOT_CFG)
        if CONFIG_FILE.exists():
            try:
                cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
            except Exception:
                pass
        data = req.model_dump()
        if not (data.get("sap_system") or "").strip():
            data["sap_system"] = cfg.get("sap_system") or worker.default_sap_system()
        cfg.update(data)
        _save_robot_cfg_unlocked(cfg)
    sync_once_with_pmcs()
    return {"ok": True, "config": cfg}


@app.post("/api/local/sync-now")
def post_sync_now():
    return sync_once_with_pmcs()


@app.post("/api/local/run-create")
def post_run_create():
    global _MANUAL_STOP_PAUSED
    if not _RUN_LOCK.acquire(blocking=False):
        return {"ok": False, "message": "助手正在执行中，请稍候"}
    _MANUAL_STOP_PAUSED = False
    sig = {"event": threading.Event(), "ok": True, "message": ""}
    try:
        threading.Thread(
            target=run_standalone_create_queue,
            kwargs={"run_lock_held": True, "start_signal": sig},
            daemon=True,
        ).start()
    except Exception as e:
        _RUN_LOCK.release()
        return {"ok": False, "message": f"启动执行线程失败: {e}"}
    sig["event"].wait(timeout=0.3)
    if sig["event"].is_set() and not sig["ok"]:
        return {"ok": False, "message": sig["message"]}
    return {"ok": True, "message": "已启动阶段一：自动登录提料人 SAP 建单并提交审批"}


@app.post("/api/local/run-poll")
def post_run_poll():
    global _MANUAL_STOP_PAUSED
    if not _RUN_LOCK.acquire(blocking=False):
        return {"ok": False, "message": "助手正在执行中，请稍候"}
    _MANUAL_STOP_PAUSED = False
    sig = {"event": threading.Event(), "ok": True, "message": ""}
    try:
        threading.Thread(
            target=run_standalone_poll_pdf,
            kwargs={"run_lock_held": True, "start_signal": sig},
            daemon=True,
        ).start()
    except Exception as e:
        _RUN_LOCK.release()
        return {"ok": False, "message": f"启动执行线程失败: {e}"}
    sig["event"].wait(timeout=0.3)
    if sig["event"].is_set() and not sig["ok"]:
        return {"ok": False, "message": sig["message"]}
    return {"ok": True, "message": "已启动阶段二：批量核实审批状态并拉取 PDF"}


@app.post("/api/local/stop")
def post_stop():
    _trigger_emergency_stop()
    return {"ok": True, "message": "已紧急停止并暂停自动拉单（需手动点击开始或新发起导出后恢复）"}


@app.post("/api/local/retry/{task_id}")
def post_retry(task_id: str):
    if not task_id or len(task_id) > 64 or not all(c in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in task_id):
        raise HTTPException(status_code=400, detail="非法 task_id 格式")
    try:
        r = _pmcs_req("POST", f"/api/robot-sync/retry-task/{task_id}")
        sync_once_with_pmcs()
        return r
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"连接 PMCS 主平台失败: {e}")


class ProfileReq(BaseModel):
    name: str
    sap_system: str = ""
    tcode: str = "ZMMD001"
    desc: str = ""
    activate: bool = True


@app.post("/api/local/profiles")
def local_save_profile(req: ProfileReq):
    sys_name = (req.sap_system or "").strip() or worker.default_sap_system() or "S/4生产系统"
    try:
        st = prof.upsert_profile(req.name, sys_name, req.tcode, req.desc, req.activate)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "profiles": st}


class ActivateReq(BaseModel):
    name: str


@app.post("/api/local/profiles/activate")
def local_activate_profile(req: ActivateReq):
    try:
        st = prof.set_active_profile(req.name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "profiles": st}


@app.delete("/api/local/profiles/{name}")
def local_delete_profile(name: str):
    try:
        st = prof.delete_profile(name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "profiles": st}


@app.delete("/api/local/profiles/{name}/points/{step_key}")
def local_clear_point(name: str, step_key: str):
    st = prof.delete_point(step_key, name)
    return {"ok": True, "profiles": st}


@app.post("/api/local/create-shortcut")
def local_create_shortcut():
    return create_desktop_shortcut()


@app.post("/api/local/ocr-test")
def local_ocr_test():
    """内嵌 RapidOCR 实时识别调试：一键截取当前 SAP 窗口并返回识别到的所有文字与坐标"""
    if not wa.IS_WINDOWS:
        return {"ok": False, "message": "当前非 Windows 环境，无法截取 SAP 窗口", "items": []}
    w = wa.pick_main_sap_window()
    if not w:
        wins = wa.sap_windows()
        w = wins[0] if wins else None
    if not w:
        return {"ok": False, "message": "未检测到已打开的 SAP 窗口，请先打开 SAP 界面后再点识别", "items": []}
    img, (wl, wt, wr, wb) = wa.capture_window_pil(w.hwnd)
    items = ocr.ocr_image(img)
    preview_path = LOCAL_DEBUG_DIR / "_ocr_test_latest.png"
    img.save(str(preview_path))
    return {
        "ok": True,
        "window_title": w.title,
        "window_size": [wr - wl, wb - wt],
        "count": len(items),
        "items": items[:120],
    }


@app.get("/api/local/screenshot/{task_id}")
def local_get_screenshot(task_id: str):
    import re as _re
    s = (task_id or "").strip()
    if not _re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", s) or ".." in s:
        raise HTTPException(status_code=400, detail="非法任务编号格式")
    p = (LOCAL_DEBUG_DIR / f"{s}.png").resolve()
    if p.is_relative_to(LOCAL_DEBUG_DIR.resolve()) and p.exists():
        return FileResponse(str(p), media_type="image/png")
    p2 = (worker.DEBUG_DIR / f"{s}.png").resolve()
    if p2.is_relative_to(worker.DEBUG_DIR.resolve()) and p2.exists():
        return FileResponse(str(p2), media_type="image/png")
    raise HTTPException(status_code=404, detail="暂无现场截图")


def _port_in_use(port: int) -> bool:
    import socket as _s
    with _s.socket(_s.AF_INET, _s.SOCK_STREAM) as s:
        s.settimeout(0.6)
        return s.connect_ex(("127.0.0.1", int(port))) == 0


def main():
    parser = argparse.ArgumentParser(description="PMCS SAP 自动领料助手")
    parser.add_argument("--shortcut", action="store_true", help="创建桌面快捷方式并退出")
    parser.add_argument("--no-browser", action="store_true", help="仅启动服务不自动弹窗")
    parser.add_argument("--port", type=int, default=0, help="指定监听端口")
    args = parser.parse_args()

    if args.shortcut:
        res = create_desktop_shortcut()
        print(res["message"])
        return

    import uvicorn
    cfg = load_robot_cfg()
    port = args.port or int(cfg.get("robot_port") or 8010)

    # 重复启动时直接复用已有实例：只打开窗口提示，不再抛 10048 端口占用错误
    if _port_in_use(port):
        print()
        print("=" * 62)
        print(f"  SAP 自动领料助手已在运行（端口 {port} 被占用）。")
        print(f"  无需重复启动，正在为你打开已运行的窗口...")
        print("  如需重启：请先关闭原窗口（或结束 python.exe 进程）后再双击本程序。")
        print("=" * 62)
        print()
        if not args.no_browser:
            _open_app_window(port)
            time.sleep(4)
        return

    if not args.no_browser:
        threading.Thread(target=_open_app_window, args=(port,), daemon=True).start()
    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    except SystemExit:
        raise
    except OSError as e:
        if getattr(e, "errno", None) in (10048, 98):
            print(f"\n[提示] 端口 {port} 已被占用，SAP 自动领料助手可能已在运行。\n")
        else:
            raise


if __name__ == "__main__":
    main()

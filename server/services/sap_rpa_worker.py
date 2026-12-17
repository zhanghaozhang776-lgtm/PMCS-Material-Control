"""
PMCS 双阶段 SAP 自动领料与 PDF 领料单拉取引擎（Windows 10 本地执行）

架构：复用 DataRobot 确定性桌面控制（winauto）+ 本地超轻量 RapidOCR（~15MB ONNX，纯 CPU）

阶段一（CREATE_PICK — 严格注销切换提料人 SAP 账号）：
  1. 强杀/注销当前 SAP 会话 → 启动桌面 SAP Logon → 进入 S/4生产系统（集团 800）→ 以提料人本人 SAP 账号/密码登录
  2. 命令框输入 /nZMMD001 回车 → 点击「生产领料」→ 选中单选框「计划外领料」→ 按 F8
  3. 填入「申请部门」代码与「申请人」人员ID → 强制在申请人框按回车（Enter）→ RapidOCR 校验右侧已带出部门/姓名
  4. 如有备注则填入「抬头备注」
  5. 调用 sap_template_gen 生成严格 N 行无空行的上传 Excel → 直接粘贴绝对路径至「文件路径」输入框
  6. 点击「上载文件」→ 点击「数据检查」→ RapidOCR 检测红灯报错（有报错立即回写原文终止）
  7. 点击「全选」→ 点击「创建领料单」→ 等待「凭证行: 显示邮件」弹窗 → RapidOCR 提取 L 开头领料单号立即回写 PMCS → 回车关闭弹窗
  8. 点击「全选」→ 点击「提交审批」→ 等待发送 OA 完成 → 标记审批状态为「准备中」，进入阶段二轮询

阶段二（POLL_PDF — 管理员/公共 SAP 账号单次登录批量轮询）：
  1. 扫描所有已生成领料单号、尚未拿到 PDF 且状态为「准备中/已提审」的放行单
  2. 使用配置的管理员/公共 SAP 账号登录一次 → /nZMMD001 → 点击「领料单查询」
  3. 逐单填入「领料单号」→ 清空「创建日期」起止两框 → 填入「工厂(3300)」→ 按 F8 查询
  4. RapidOCR 识别「审批状态」：
     - 「批准」：点击「全选」→ 点击「打印」→ 打印确认回车 → SAP 打印窗(LOCL)点「打印」→ Windows 打印框(默认 Microsoft Print to PDF)回车 → 另存为对话框粘贴 data/pdfs/<领料单号>.pdf 回车 → 校验 PDF 落地并回写 PMCS
     - 「准备中」：回写「准备中」供设计师查看，保留待下次轮询
     - 「拒绝」：回写「拒绝」供设计师查看，停止轮询
  5. 按 F3 返回查询页继续下一单
"""
import logging
import os
import subprocess
import threading
import time
from pathlib import Path

from ..crypto_utils import decrypt_sap_password
from ..database import BASE_DIR, db_read, db_write, now_str
from .backup_service import load_config
from . import sap_rpa_hud as hud
from . import sap_rpa_ocr as ocr
from . import sap_rpa_profiles as prof
from . import sap_rpa_winauto as wa
from .sap_template_gen import generate_unplanned_picking_excel

logger = logging.getLogger("pmcs.rpa")

from collections import deque

PDF_DIR = BASE_DIR / "data" / "pdfs"
PDF_DIR.mkdir(parents=True, exist_ok=True)
DEBUG_DIR = BASE_DIR / "data" / "rpa_debug"
DEBUG_DIR.mkdir(parents=True, exist_ok=True)
TEST_ARCHIVE_DIR = BASE_DIR / "data" / "rpa_test_archive"
TEST_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
TEST_ARCHIVE_MAX_RUNS = 30
_ACTIVE_ARCHIVER_LOCAL = threading.local()

MULTI_LOGON_TITLES = ("多次登录", "许可证信息", "License Information", "Multiple Logon")
SAVE_TITLES = ("将打印输出另存为", "另存为", "另存文件", "Save Print Output As", "Save As")
PRINT_WIN_TITLES = ("打印", "Print")
# 同一 SAP GUI 窗口连续执行达到该次数后，强制后台关闭并重开新窗口，防止 SAP 越跑越卡
MAX_SAP_SESSION_REUSE = 10

_RPA_LOCK = threading.Lock()
_STOP_EVENT = threading.Event()
wa.set_stop_checker(_STOP_EVENT.is_set)
_HUD_STATE = {"kind": "run", "title": "PMCS SAP 自动领料", "detail": "准备中..."}
# 独立 SAP 助手可覆盖“未定位到控件时是否弹悬浮窗引导标定”，否则回落到主平台 app_config.json
_GUIDED_TEACH_OVERRIDE: bool | None = None

ENGINE_LOCK_NAME = "Global\\PMCS_SAP_RPA_ENGINE_LOCK"
_ENGINE_MUTEX_HANDLE: int | None = None


def acquire_engine_lock(wait_sec: float = 0.0) -> bool:
    """
    跨进程 SAP 会话互斥锁：主平台(8000) 与独立助手(8010) 都只能有一个真正驱动 SAP 桌面，
    否则两边同时切号/点击会把对方的会话打乱。
    使用 Windows 命名互斥体，进程崩溃时由操作系统自动释放，不会留下死锁。
    非 Windows 或 API 不可用时退化为进程内锁（返回 True）。
    """
    global _ENGINE_MUTEX_HANDLE
    if not wa.IS_WINDOWS:
        return True
    if _ENGINE_MUTEX_HANDLE is not None:
        return True
    import ctypes
    from ctypes import wintypes as wt

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
    kernel32.CreateMutexW.restype = wt.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel32.WaitForSingleObject.restype = wt.DWORD
    kernel32.ReleaseMutex.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]

    handle = kernel32.CreateMutexW(None, False, ENGINE_LOCK_NAME)
    if not handle:
        return True
    # WAIT_OBJECT_0 (0x0) 或 WAIT_ABANDONED (0x80，另一进程崩溃释放) 均表示当前线程已成功持有互斥体
    ret = kernel32.WaitForSingleObject(handle, int(max(0.0, wait_sec) * 1000))
    got = ret in (0x0, 0x80)
    if not got:
        kernel32.CloseHandle(handle)
        return False
    _ENGINE_MUTEX_HANDLE = handle
    return True


def release_engine_lock():
    global _ENGINE_MUTEX_HANDLE
    if _ENGINE_MUTEX_HANDLE is None:
        return
    try:
        import ctypes
        from ctypes import wintypes as wt

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.ReleaseMutex.argtypes = [wt.HANDLE]
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        kernel32.ReleaseMutex(_ENGINE_MUTEX_HANDLE)
        kernel32.CloseHandle(_ENGINE_MUTEX_HANDLE)
    except Exception:
        pass
    _ENGINE_MUTEX_HANDLE = None


def set_guided_teach_override(value: bool | None):
    global _GUIDED_TEACH_OVERRIDE
    _GUIDED_TEACH_OVERRIDE = None if value is None else bool(value)


def request_stop_rpa():
    _STOP_EVENT.set()
    _HUD_STATE.update({"kind": "bad", "title": "正在停止 RPA...", "detail": "收到手动停止指令，即将中止"})


def _check_stop():
    if _STOP_EVENT.is_set():
        raise RuntimeError("用户已手动中止当前 SAP RPA 任务")


def _set_hud(kind: str, title: str, detail: str):
    _HUD_STATE["kind"] = kind
    _HUD_STATE["title"] = title
    _HUD_STATE["detail"] = detail
_RPA_LOGS = deque(maxlen=200)
_RPA_STATUS = {
    "running": False,
    "current_stage": "",
    "current_target": "",
    "current_step": "",
    "step_index": 0,
    "step_total": 0,
    "last_run_at": "",
    "last_result": "",
    "sap_monitor": {
        "stage": "",
        "state": "IDLE",
        "busy_reason": "",
        "latency_ms": 0.0,
        "wait_cursor": False,
        "cpu_pct": 0.0,
        "elapsed_sec": 0.0,
        "updated_at": "",
    },
}


def get_rpa_runtime_status() -> dict:
    return dict(_RPA_STATUS)


def get_rpa_logs(limit: int = 100) -> list[dict]:
    items = list(_RPA_LOGS)
    return items[-limit:]


class _StepArchiver:
    """
    开发调试期专用：为每次 SAP 创建领料单流程单独建立存档目录
    `data/rpa_test_archive/<YYYYMMDD_HHMMSS>_<单号>/`，按步骤自动保存：
      - 每步全只读 PNG 截图（不碰键盘鼠标焦点，零干扰 SAP 执行）
      - 完整逐秒 trace.log（同步捕获所有 _rpa_log 明细）
      - 结构化 meta.json（单号、耗时、每步截图索引、结果与报错）
    自动保留最近 30 次测试存档，防止占满磁盘；可通过 app_config.json 的 `rpa_step_archive: false` 一键关闭。
    """

    def __init__(self, target_tag: str, sap_user: str, excel_name: str, permit_count: int, enabled: bool = True):
        self.enabled = bool(enabled)
        self.started_ts = time.time()
        self.started_at = now_str()
        self.run_dir: Path | None = None
        self.meta: dict = {
            "target": target_tag,
            "sap_user": sap_user,
            "excel_name": excel_name,
            "permit_count": permit_count,
            "started_at": self.started_at,
            "finished_at": "",
            "duration_sec": 0.0,
            "status": "RUNNING",
            "pick_no": "",
            "error": "",
            "steps": [],
        }
        if not self.enabled:
            return
        try:
            import re as _re
            safe_tag = _re.sub(r"[^A-Za-z0-9_.-]+", "_", (target_tag or "run")).strip("_")[:48] or "run"
            stamp = time.strftime("%Y%m%d_%H%M%S")
            self.run_dir = TEST_ARCHIVE_DIR / f"{stamp}_{safe_tag}"
            self.run_dir.mkdir(parents=True, exist_ok=True)
            self._prune_old_runs()
            self._flush_meta()
        except Exception:
            self.enabled = False
            self.run_dir = None

    def _prune_old_runs(self):
        try:
            import shutil as _shutil
            dirs = sorted(
                [d for d in TEST_ARCHIVE_DIR.iterdir() if d.is_dir()],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old_d in dirs[TEST_ARCHIVE_MAX_RUNS:]:
                _shutil.rmtree(old_d, ignore_errors=True)
        except Exception:
            pass

    def log_line(self, line: str):
        if not self.enabled or not self.run_dir:
            return
        try:
            with open(self.run_dir / "trace.log", "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass

    def snap(self, step_name: str, hwnd: int = 0, img=None, note: str = ""):
        """纯只读截屏存档，绝不改变窗口焦点、不发送任何输入、失败绝不中断主流程"""
        if not self.enabled or not self.run_dir:
            return
        try:
            pil_img = img
            if pil_img is None:
                target_hwnd = hwnd
                if not target_hwnd and wa.IS_WINDOWS:
                    w_main = wa.pick_main_sap_window()
                    if not w_main:
                        wins = wa.sap_windows()
                        w_main = wins[0] if wins else None
                    target_hwnd = w_main.hwnd if w_main else 0
                if target_hwnd:
                    pil_img, _ = wa.capture_window_pil(target_hwnd)
            if pil_img is None:
                return
            fname = f"{step_name}.png"
            out_p = self.run_dir / fname
            if hasattr(pil_img, "save"):
                pil_img.save(str(out_p))
            self.meta["steps"].append({
                "file": fname,
                "ts": now_str(),
                "elapsed_sec": round(time.time() - self.started_ts, 2),
                "note": note,
            })
            self._flush_meta()
        except Exception:
            pass

    def finish(self, status: str, pick_no: str = "", error: str = ""):
        if not self.enabled or not self.run_dir:
            return
        try:
            self.meta["status"] = status
            if pick_no:
                self.meta["pick_no"] = pick_no
            if error:
                self.meta["error"] = error
            self.meta["finished_at"] = now_str()
            self.meta["duration_sec"] = round(time.time() - self.started_ts, 2)
            self._flush_meta()
        except Exception:
            pass

    def _flush_meta(self):
        if not self.run_dir:
            return
        try:
            import json as _json
            (self.run_dir / "meta.json").write_text(
                _json.dumps(self.meta, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass


def _rpa_log(msg: str, target: str = "", level: str = "INFO"):
    ts = now_str()
    entry = {"ts": ts, "target": target, "level": level, "msg": msg}
    _RPA_LOGS.append(entry)
    if level == "ERROR":
        logger.error("[RPA %s] %s", target, msg)
    else:
        logger.info("[RPA %s] %s", target, msg)
    line = f"[{ts}] [{level}] [{target}] {msg}\n"
    try:
        log_f = BASE_DIR / "data" / "rpa_runtime.log"
        log_f.parent.mkdir(parents=True, exist_ok=True)
        with open(log_f, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    try:
        arch = getattr(_ACTIVE_ARCHIVER_LOCAL, "archiver", None)
        if arch is not None:
            arch.log_line(line)
    except Exception:
        pass


def _set_step(task_id: str, permit_nos: list[str], step_idx: int, step_total: int, msg: str):
    target = ",".join(permit_nos[:3]) if permit_nos else ""
    step_txt = f"步骤 {step_idx}/{step_total}：{msg}"
    _RPA_STATUS["current_target"] = target
    _RPA_STATUS["current_step"] = step_txt
    _RPA_STATUS["step_index"] = step_idx
    _RPA_STATUS["step_total"] = step_total
    _set_hud("run", f"PMCS 自动领料 ({target})" if target else "PMCS 自动领料", step_txt)
    _rpa_log(step_txt, target=target)
    if task_id:
        try:
            with db_write() as conn:
                conn.execute(
                    "UPDATE sap_rpa_queue SET step_msg=?, updated_at=? WHERE task_id=?",
                    (step_txt, now_str(), task_id),
                )
        except Exception:
            pass


def _save_debug_screenshot(task_id: str):
    if not task_id or not wa.IS_WINDOWS:
        return
    try:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        win = wa.pick_main_sap_window()
        if not win:
            wins = wa.sap_windows()
            win = wins[0] if wins else None
        if win:
            img, _ = wa.capture_window_pil(win.hwnd)
            img.save(str(DEBUG_DIR / f"{task_id}.png"))
    except Exception:
        pass


def _guided_hover_teach(hwnd: int, step_key: str, label: str, timeout: float = 50.0, double: bool = False) -> tuple[int, int, str]:
    """
    悬浮窗 3 秒悬停引导标定（复用 DataRobot 交互思路）：
    当 OCR 未定位到按钮/输入框且当前方案无历史点位时，悬浮窗切换为琥珀色提示：
    用户把鼠标移到 SAP 目标位置停留 3 秒，系统自动 OCR 记录文字 + 保存相对点位到当前平台方案，并点击继续执行！
    """
    prompt = f"请把鼠标移到「{label}」上停留 3 秒（只悬停勿手动点击，3秒后自动记录并单点一次）"
    _set_hud("ask", f"需要人工引导标定：{label}", prompt)
    _rpa_log(prompt, level="INFO")
    _RPA_STATUS["current_step"] = prompt

    start_pos = wa.get_cursor_pos()
    last_pos = start_pos
    still_since = time.time()
    moved = False
    t0 = time.time()

    while time.time() - t0 < timeout:
        _check_stop()
        wl, wt, wr, wb = wa.win_rect(hwnd)
        win_w, win_h = max(1, wr - wl), max(1, wb - wt)
        cur = wa.get_cursor_pos()
        if abs(cur[0] - start_pos[0]) > 4 or abs(cur[1] - start_pos[1]) > 4:
            moved = True
        if abs(cur[0] - last_pos[0]) > 3 or abs(cur[1] - last_pos[1]) > 3:
            last_pos = cur
            still_since = time.time()
        inside = (wl <= cur[0] <= wr) and (wt <= cur[1] <= wb)
        held = time.time() - still_since
        if moved and inside:
            rem = max(0.0, 3.0 - held)
            if rem > 0.1:
                _set_hud("ask", f"正在标定「{label}」", f"保持鼠标不动... {rem:.1f} 秒后自动记录")
            else:
                cx, cy = cur
                rx, ry = cx - wl, cy - wt
                wa.move_cursor(min(wr - 20, cx + 180), min(wb - 20, cy + 120))
                time.sleep(0.35)
                ocr_txt = ""
                try:
                    img, _ = wa.capture_window_pil(hwnd)
                    x1, y1 = max(0, rx - 90), max(0, ry - 26)
                    x2, y2 = min(img.width, rx + 90), min(img.height, ry + 26)
                    patch_items = ocr.ocr_image(img.crop((x1, y1, x2, y2)))
                    ocr_txt = " ".join(it["text"] for it in patch_items).strip()
                except Exception:
                    pass
                if win_w >= 600 and win_h >= 400:
                    prof.record_point(step_key, rx, ry, win_w, win_h, ocr_text=ocr_txt)
                    _rpa_log(f"标定完成「{label}」: 相对坐标({rx},{ry}) OCR文字「{ocr_txt or label}」已保存至当前平台方案")
                else:
                    _rpa_log(f"悬停点位「{label}」({rx},{ry}) 位于小尺寸窗口({win_w}x{win_h})，本次直接点击但不覆盖主方案坐标")
                _set_hud("ok", f"已记住「{label}」", f"文字:{ocr_txt or label} · 坐标({rx},{ry})，继续执行...")
                wa.focus_window(hwnd)
                wa.click(cx, cy, double=double)
                return cx, cy, ocr_txt
        time.sleep(0.2)
    raise RuntimeError(f"等待人工悬停标定「{label}」超时（50秒内未检测到鼠标停留3秒）")


def _click_ocr_text(hwnd: int, keyword: str, exact: bool = False, offset_x: int = 0, offset_y: int = 0,
                    timeout: float = 10.0, min_y: int = 0, max_y: int = 99999, double: bool = False,
                    step_key: str = "", max_y_ratio: float = 1.0, exclude: tuple[str, ...] = (),
                    avoid_superstring: bool = False) -> dict:
    """
    三层智能定位点击（适配多分辨率/高DPI屏幕 + 多平台点位方案 + 悬浮窗3秒悬停学习）：
    1. RapidOCR 识别（支持按比例限制纵坐标 max_y_ratio，彻底解决 125%/150% DPI 截断工具栏问题；同时兼容方案已记录的 OCR 别名）
    2. 当前平台方案已保存的相对点位兜底
    3. 开启引导标定时，悬浮窗提示用户悬停 3 秒自动记录 OCR 文字 + 点位并继续执行
    """
    _check_stop()
    _require_sap_responsive(hwnd, f"定位点击「{keyword}」", target_tag=step_key or keyword, timeout=22.0)
    if _GUIDED_TEACH_OVERRIDE is not None:
        guided_on = bool(_GUIDED_TEACH_OVERRIDE)
    else:
        cfg = load_config()
        guided_on = bool(cfg.get("rpa_guided_teach", True))
    saved_pt = prof.get_point(step_key) if step_key else None
    keywords = [keyword]
    if saved_pt and saved_pt.get("ocr_text"):
        rec_txt = saved_pt["ocr_text"].strip()
        # 只有与目标关键词确实相关的历史 OCR 文字才可作为别名复用，
        # 否则错误记录（如把「工厂」记成「区」）会自我强化，导致反复点错位置
        kw_clean = keyword.replace(" ", "")
        rec_clean = rec_txt.replace(" ", "")
        # 相关性要求：关键字互相包含，且长度偏差不超过 3 字（避免把「上载文件数据检查」这类拼接多按钮的文字当成别名点偏）。
        # 单字残缺（如「厂」「区」）一律视为不可靠，必须重新识别。
        related = False
        if len(rec_clean) >= 2 and len(rec_clean) <= len(kw_clean) + 3:
            related = (
                kw_clean in rec_clean
                or rec_clean in kw_clean
            )
        if related and rec_txt not in keywords and len(rec_txt) <= 16:
            keywords.append(rec_txt)
        elif rec_clean and not related and step_key:
            # 明显不相关或拼接过长（如「区」「上载文件数据检查」），丢弃该历史文字，避免误导定位
            _rpa_log(
                f"忽略历史 OCR 文字「{rec_txt}」（与目标「{keyword}」不匹配），改为重新识别",
                target=step_key,
            )

    ocr_timeout = min(timeout, 4.5) if saved_pt else timeout
    t0 = time.time()
    last_items = []
    while time.time() - t0 < ocr_timeout:
        _check_stop()
        img, (wl, wt, wr, wb) = wa.capture_window_pil(hwnd)
        win_w, win_h = max(1, wr - wl), max(1, wb - wt)
        eff_max_y = int(win_h * max_y_ratio) if max_y_ratio < 0.999 else (max_y if max_y < 90000 else win_h)
        if eff_max_y < int(win_h * 0.45) and max_y < 90000:
            eff_max_y = max(eff_max_y, int(win_h * 0.45))
        items = ocr.ocr_image(img)
        last_items = items
        # 双向防漂移护栏：若该步骤已有已标定点位，同时拒绝横纵坐标偏离标定位过远的误识命中
        # （彻底防止 RapidOCR 把「全选/取消全选/行号」或「上载文件/数据检查/创建领料单」拼成一条宽框后点偏到空白/邻近按钮）
        saved_rx = int(saved_pt["rx_pct"] * win_w) if saved_pt else None
        saved_ry = int(saved_pt["ry_pct"] * win_h) if saved_pt else None
        x_fence = max(95, int(win_w * 0.08))
        y_fence = max(85, int(win_h * 0.10))
        kw_clean_len = len(keyword.replace(" ", ""))

        def _hit_within_fence(h: dict | None, strict_len_guard: bool = False) -> bool:
            if not h:
                return False
            if strict_len_guard:
                # 精确按钮降级模糊匹配时，仅容忍按钮前缀小图标（1~2 字符如「L上载文件」「☐全选」），
                # 严禁命中把多个工具栏按钮拼在一起的超长/超宽文本框
                h_clean = (h.get("text") or "").replace(" ", "")
                if len(h_clean) > kw_clean_len + 2:
                    return False
                box_w = int(h.get("x2", 0)) - int(h.get("x1", 0))
                if box_w > max(160, kw_clean_len * 44):
                    return False
            if saved_ry is not None and abs((h["cy"] + offset_y) - saved_ry) > y_fence:
                return False
            if saved_rx is not None and abs((h["cx"] + offset_x) - saved_rx) > x_fence:
                return False
            return True

        for kw in keywords:
            hit = ocr.find_text_item(items, kw, exact=(exact and kw == keyword), min_y=min_y, max_y=eff_max_y,
                                     exclude=exclude, avoid_superstring=avoid_superstring)
            if _hit_within_fence(hit, strict_len_guard=(exact and kw != keyword)):
                tx = wl + hit["cx"] + offset_x
                ty = wt + hit["cy"] + offset_y
                if step_key:
                    _rpa_log(
                        f"OCR 命中「{hit['text']}」点击 ({hit['cx'] + offset_x},{hit['cy'] + offset_y})",
                        target=step_key,
                    )
                wa.focus_window(hwnd)
                wa.click(tx, ty, double=double)
                if step_key and not saved_pt and win_w >= 600 and win_h >= 400:
                    try:
                        prof.record_point(step_key, hit["cx"] + offset_x, hit["cy"] + offset_y, win_w, win_h, ocr_text=hit["text"])
                    except Exception:
                        pass
                return hit
        # 若 exact=True 超过一半时间仍未命中，自动放宽为模糊包含匹配（仅限单按钮容错，严格拦截拼接宽框）
        if exact and (time.time() - t0) > (ocr_timeout * 0.45):
            hit_fuzzy = ocr.find_text_item(items, keyword, exact=False, min_y=min_y, max_y=eff_max_y,
                                           exclude=exclude, avoid_superstring=avoid_superstring)
            if _hit_within_fence(hit_fuzzy, strict_len_guard=True):
                tx = wl + hit_fuzzy["cx"] + offset_x
                ty = wt + hit_fuzzy["cy"] + offset_y
                if step_key:
                    _rpa_log(
                        f"OCR 模糊命中「{hit_fuzzy['text']}」点击 ({hit_fuzzy['cx'] + offset_x},{hit_fuzzy['cy'] + offset_y})",
                        target=step_key,
                    )
                wa.focus_window(hwnd)
                wa.click(tx, ty, double=double)
                if step_key and not saved_pt and win_w >= 600 and win_h >= 400:
                    try:
                        prof.record_point(step_key, hit_fuzzy["cx"] + offset_x, hit_fuzzy["cy"] + offset_y, win_w, win_h, ocr_text=hit_fuzzy["text"])
                    except Exception:
                        pass
                return hit_fuzzy
        time.sleep(0.22)

    if saved_pt:
        wl, wt, wr, wb = wa.win_rect(hwnd)
        win_w, win_h = max(1, wr - wl), max(1, wb - wt)
        px = wl + int(saved_pt["rx_pct"] * win_w)
        py = wt + int(saved_pt["ry_pct"] * win_h)
        _rpa_log(f"OCR 未直接命中「{keyword}」，已使用当前方案已记录点位 ({px - wl},{py - wt}) 点击")
        wa.focus_window(hwnd)
        wa.click(px, py, double=double)
        return {"text": saved_pt.get("ocr_text") or keyword, "cx": px - wl, "cy": py - wt}

    if guided_on and step_key and wa.IS_WINDOWS:
        label = prof.STEP_LABELS.get(step_key, keyword)
        cx, cy, rec = _guided_hover_teach(hwnd, step_key, label, double=double)
        return {"text": rec or keyword, "cx": cx, "cy": cy}

    sample = " | ".join(x["text"] for x in last_items[:20])
    raise RuntimeError(f"未在 SAP 界面定位到「{keyword}」(当前识别样例: {sample})")


def _resolve_target_system(sys_name: str, target_tag: str = "") -> str:
    """
    把配置里的系统名解析为本机 SAP Logon 中真实存在的连接名。
    配置名不存在时（例如写的是「S/4生产系统」而实际连接叫「烁科北京分公司」），
    优先取名称含"生产"的，其次取第一个非"测试"的连接，避免误登测试环境。
    """
    systems = wa.list_sap_logon_systems()
    if not systems:
        return sys_name

    names = [s["name"] for s in systems]
    if sys_name and sys_name in names:
        return sys_name

    # 模糊包含匹配
    if sys_name:
        key = sys_name.replace("/", "").replace(" ", "").lower()
        for n in names:
            if key and key in n.replace(" ", "").lower():
                _rpa_log(f"系统名「{sys_name}」已解析为真实连接「{n}」", target=target_tag)
                return n

    # 优先含「生产」的连接
    for n in names:
        if "生产" in n:
            _rpa_log(f"配置的系统名「{sys_name}」不存在，改用含「生产」的连接「{n}」", target=target_tag, level="ERROR")
            return n

    # 其次排除「测试」
    for n in names:
        if "测试" not in n:
            _rpa_log(f"配置的系统名「{sys_name}」不存在，改用连接「{n}」", target=target_tag, level="ERROR")
            return n

    _rpa_log(
        f"配置的系统名「{sys_name}」在本机 SAP Logon 中不存在，"
        f"现有连接：{'、'.join(names)}，请先在设置中改成本机真实连接名",
        target=target_tag, level="ERROR",
    )
    return names[0]


def default_sap_system() -> str:
    """
    返回本机可用的默认 SAP 连接名：优先含「生产」的，其次排除「测试」的第一个。
    读取不到连接清单时返回空串，由调用方决定回退值。
    """
    try:
        names = [s["name"] for s in wa.list_sap_logon_systems() if s.get("name")]
    except Exception:
        return ""
    if not names:
        return ""
    for n in names:
        if "生产" in n:
            return n
    for n in names:
        if "测试" not in n:
            return n
    return names[0]


def _fill_field_by_label(
    hwnd: int,
    label_keyword: str,
    value: str,
    step_key: str = "",
    offsets: tuple[int, ...] = (250, 200, 280, 160, 110),
    max_y_ratio: float = 0.95,
    timeout: float = 8.0,
    verify: bool = True,
) -> bool:
    """
    按「标签文字」定位其右侧输入框并填值，带多候选偏移 + 回读校验。

    SAP 选择屏（如 ZMMD001 领料单查询）的输入框通常在标签右侧很远处，
    固定用一个偏移量容易点空，导致值根本没填进去。这里依次尝试多个偏移，
    每次填完立即 OCR 回读该区域确认值已进入输入框，成功即返回 True。
    """
    _check_stop()
    _require_sap_responsive(hwnd, f"填写「{label_keyword}」", target_tag=step_key or label_keyword, timeout=22.0)
    if _GUIDED_TEACH_OVERRIDE is not None:
        guided_on = bool(_GUIDED_TEACH_OVERRIDE)
    else:
        cfg = load_config()
        guided_on = bool(cfg.get("rpa_guided_teach", True))
    cand_offsets = list(offsets)
    # 若该步骤已标定点位，优先使用其相对坐标（纯只读局部放大 OCR 校验，绝不发 Ctrl+C/Ctrl+Z 干扰输入）
    saved = prof.get_point(step_key) if step_key else None
    if saved:
        for saved_try in range(2):
            _check_stop()
            try:
                wa.focus_window(hwnd, maximize=True)
                wl, wt, wr, wb = wa.win_rect(hwnd)
                win_w, win_h = max(1, wr - wl), max(1, wb - wt)
                rx = int(saved["rx_pct"] * win_w)
                ry = int(saved["ry_pct"] * win_h)
                px, py = wl + rx, wt + ry
                wa.click(px, py, delay=0.30)
                wa.paste_text(value, select_all=True)
                time.sleep(0.25)
                if not verify or _field_has_value(hwnd, value, click_xy=(rx, ry)):
                    _rpa_log(f"已用标定点位填写「{label_keyword}」= {value}", target=step_key)
                    return True
                if saved_try == 0:
                    time.sleep(0.25)
                    continue
                _rpa_log(f"标定点位填写「{label_keyword}」后回读未确认，改用 OCR 定位重试（不覆盖已锁定标定）", target=step_key, level="ERROR")
            except Exception as e:
                _rpa_log(f"标定点位填写「{label_keyword}」异常({e})，改用 OCR 定位", target=step_key)
                break

    # 先一次性 OCR 定位标签本身，再按候选偏移试探（绝不发 Ctrl+Z 防止误清空上一个输入框）
    hit = None
    wl = wt = win_w = win_h = 0
    try:
        img_now, (wl, wt, wr, wb) = wa.capture_window_pil(hwnd)
        win_w, win_h = max(1, wr - wl), max(1, wb - wt)
        hit = ocr.find_text_item(
            ocr.ocr_image(img_now), label_keyword, exact=False,
            max_y=int(win_h * max_y_ratio), avoid_superstring=True,
        )
    except Exception:
        hit = None

    if hit:
        for off in cand_offsets:
            _check_stop()
            try:
                wa.focus_window(hwnd)
                rx_try, ry_try = hit["cx"] + off, hit["cy"]
                wa.click(wl + rx_try, wt + ry_try, delay=0.18)
                wa.paste_text(value, select_all=True)
                time.sleep(0.18)
            except Exception:
                continue
            if not verify:
                return True
            if _field_has_value(hwnd, value, click_xy=(rx_try, ry_try)):
                # 仅当此前尚未标定时才记录坐标，已有标定点位受锁定保护绝不因偶发异常被覆盖跑偏
                if step_key and not saved and win_w >= 600 and win_h >= 400:
                    try:
                        prof.record_point(step_key, rx_try, ry_try, win_w, win_h, ocr_text=label_keyword)
                    except Exception:
                        pass
                _rpa_log(f"已填写「{label_keyword}」= {value}（偏移 {off}px 命中并回读确认）",
                         target=step_key or label_keyword)
                return True

    _rpa_log(f"未能确认「{label_keyword}」输入框位置", target=step_key or label_keyword, level="ERROR")
    # 仅在开启引导标定且该点位尚未标定时才弹人工悬停标定；已标定字段绝不再反复弹窗要求重标！
    if guided_on and step_key and not saved and wa.IS_WINDOWS:
        try:
            label = prof.STEP_LABELS.get(step_key, label_keyword)
            cx, cy, _rec = _guided_hover_teach(hwnd, step_key, label)
            wa.paste_text(value, select_all=True)
            time.sleep(0.2)
            wl, wt, _, _ = wa.win_rect(hwnd)
            if not verify or _field_has_value(hwnd, value, click_xy=(cx - wl, cy - wt)):
                _rpa_log(f"已按人工标定位置填写「{label_keyword}」= {value}",
                         target=step_key or label_keyword)
                return True
            _rpa_log(f"人工标定位置填写「{label_keyword}」后回读仍未确认",
                     target=step_key or label_keyword, level="ERROR")
        except Exception as e:
            _rpa_log(f"人工标定「{label_keyword}」失败或超时({e})", target=step_key, level="ERROR")
    return False


def _field_has_value(hwnd: int, value: str, click_xy: tuple[int, int] | None = None) -> bool:
    """
    纯只读两层字段回读校验（零键盘发送、零剪贴板改动，彻底杜绝粘贴竞态与焦点跑偏）：
    1. 局部 2x 放大裁剪 OCR（只裁输入框附近 400x76 区域并放大 2 倍再 OCR，高精识别 3300 与 L26...）
    2. 全屏 OCR 兜底
    """
    target = str(value).replace(" ", "").strip()
    if not target:
        return False
    target_u = target.upper()

    try:
        img, (wl, wt, wr, wb) = wa.capture_window_pil(hwnd)
        # Tier 1: 输入框局部 2x 放大裁剪 OCR
        if click_xy:
            rx, ry = click_xy
            x1 = max(0, int(rx) - 100)
            y1 = max(0, int(ry) - 34)
            x2 = min(img.width, int(rx) + 300)
            y2 = min(img.height, int(ry) + 40)
            if x2 - x1 >= 30 and y2 - y1 >= 16:
                patch = img.crop((x1, y1, x2, y2))
                patch_big = patch.resize((patch.width * 2, patch.height * 2))
                p_items = ocr.ocr_image(patch_big)
                p_full = "".join(it["text"].replace(" ", "") for it in p_items).upper()
                if target_u in p_full:
                    return True
                if target_u.isdigit() and len(target_u) >= 4 and target_u[:4] in p_full:
                    return True
                if len(target_u) >= 8 and target_u[:6] in p_full:
                    return True
        # Tier 2: 全屏 OCR 兜底
        items = ocr.ocr_image(img.crop((0, 0, img.width, int(img.height * 0.95))))
        full = "".join(it["text"].replace(" ", "") for it in items).upper()
        if target_u in full:
            return True
        if target_u.isdigit() and any(target_u[: min(6, len(target_u))] in it["text"].replace(" ", "").upper() for it in items):
            return True
        return False
    except Exception:
        return False


def _norm_sys_text(s: str) -> str:
    return "".join(ch for ch in (s or "").lower() if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def _find_system_in_ocr(items: list[dict], sys_name: str, sys_meta: dict | None = None,
                        all_systems: list[dict] | None = None) -> dict | None:
    """
    在 SAP Logon 窗口 OCR 结果中精准定位目标系统行：
    1. 精确/包含匹配（排除标题栏 cy < 48）
    2. 容错模糊匹配（兼容 OCR 将生僻字「烁」误识为「炼/烧」或列宽截断如「烁科北京分…」）
    3. 按 SAPUILandscape.xml 中唯一的 server / systemid 兜底定位同一行
    """
    if not items or not sys_name:
        return None
    want_test = ("测试" in sys_name) or ("test" in sys_name.lower())
    content_items = [it for it in items if it["cy"] >= 48]
    if not content_items:
        content_items = items

    # 1. 常规包含匹配（优先避开测试环境串台）
    ex = () if want_test else ("测试", "TEST", "Test")
    hit = ocr.find_text_item(content_items, sys_name, exact=False, min_y=48, exclude=ex)
    if hit:
        return hit

    # 2. 容错模糊匹配：按字符重叠度（兼容单字误识或末尾被列宽截断）
    target_norm = _norm_sys_text(sys_name)
    if len(target_norm) >= 3:
        best_item = None
        best_score = 0.0
        for it in content_items:
            raw_t = (it.get("text") or "").strip()
            if not want_test and ("测试" in raw_t or "test" in raw_t.lower()):
                continue
            cand_norm = _norm_sys_text(raw_t)
            if len(cand_norm) < 3:
                continue
            # 计算公共字符数（按顺序 LCS 近似 + 字符集合重叠）
            common = sum(1 for ch in set(target_norm) if ch in cand_norm)
            cov_target = common / max(1, len(set(target_norm)))
            cov_cand = common / max(1, len(set(cand_norm)))
            # 要求至少命中 3 个字，且对目标串或候选串覆盖率足够高（如「烁科北京分」对「烁科北京分公司」或「炼科北京分公司」）
            if common >= 3 and (cov_target >= 0.65 or (len(cand_norm) >= 4 and cov_cand >= 0.8 and cov_target >= 0.55)):
                score = cov_target * 0.6 + cov_cand * 0.4 + float(it.get("score") or 0) * 0.05
                if score > best_score:
                    best_score = score
                    best_item = it
        if best_item:
            return best_item

    # 3. 兜底：若配置表中有该连接的唯一服务器地址或唯一系统 ID，尝试按同行列定位
    if sys_meta:
        systems_list = all_systems or []
        srv = (sys_meta.get("server") or "").strip()
        sid = (sys_meta.get("systemid") or "").strip()
        if srv and len(srv) >= 5:
            srv_cnt = sum(1 for s in systems_list if (s.get("server") or "").strip() == srv)
            if srv_cnt <= 1:
                h_srv = ocr.find_text_item(content_items, srv, exact=False, min_y=48, exclude=ex)
                if h_srv:
                    return h_srv
        if sid and len(sid) >= 2:
            sid_cnt = sum(1 for s in systems_list if (s.get("systemid") or "").strip().upper() == sid.upper())
            if sid_cnt <= 1:
                h_sid = ocr.find_text_item(content_items, sid, exact=True, min_y=48, exclude=ex)
                if h_sid:
                    return h_sid
    return None


def _click_sap_logon_button(logon_hwnd: int, target_tag: str = "") -> bool:
    """尝试点击 SAP Logon 窗口的「登录 / Log On」按钮（纯 Win32 BM_CLICK，兜底 OCR）"""
    try:
        from pywinauto import Desktop
        dlg = Desktop(backend="win32").window(handle=logon_hwnd)
        for c in dlg.descendants():
            try:
                if c.class_name() != "Button":
                    continue
                txt = (c.window_text() or "").replace("&", "").replace(" ", "")
                if txt in ("登录", "登录(O)", "LogOn", "Logon"):
                    wa.send_bm_click(c.handle)
                    _rpa_log(f"已通过 Win32 点击 SAP Logon「{txt}」按钮", target=target_tag)
                    return True
            except Exception:
                continue
    except Exception:
        pass
    try:
        img, (wl, wt, _, _) = wa.capture_window_pil(logon_hwnd)
        items = ocr.ocr_image(img)
        hit = (
            ocr.find_text_item(items, "登录", exact=True, min_y=40, exclude=("快捷", "取消", "退出"))
            or ocr.find_text_item(items, "Log On", exact=False, min_y=40)
        )
        if hit:
            wa.click(wl + hit["cx"], wt + hit["cy"])
            _rpa_log(f"已通过 OCR 点击 SAP Logon「{hit['text']}」按钮", target=target_tag)
            return True
    except Exception:
        pass
    return False


def _select_sap_logon_system(logon_hwnd: int, sys_name: str, target_tag: str = "") -> str:
    """
    选择 SAP Logon 系统行并打开登录界面（纯线程安全，零 UIA COM 跨线程死锁风险）：
    1. 按本机 SAPUILandscape.xml 解析真实连接名与元数据
    2. 纯 Win32 SysListView32 选中 + 双击（不触碰 UIA COM 单例，第二次/第N次线程调用绝对稳定）
    3. RapidOCR（含容错模糊匹配 + 服务器/SID 兜底）：先单击选中再双击打开
    4. 兜底聚焦窗口回车
    """
    _check_stop()
    all_systems = []
    try:
        all_systems = wa.list_sap_logon_systems()
    except Exception:
        all_systems = []

    # Tier 0: 用真实连接清单校正目标系统名
    target_name = _resolve_target_system(sys_name, target_tag=target_tag)
    if target_name != sys_name:
        sys_name = target_name
    sys_meta = next((s for s in all_systems if s.get("name") == sys_name), None)

    wa.focus_window(logon_hwnd)
    wa.bring_to_front(logon_hwnd)

    # Tier 1: 纯 Win32 SysListView32（无 UIA COM 跨线程死锁问题）
    if sys_name:
        try:
            from pywinauto import Desktop
            dlg = Desktop(backend="win32").window(handle=logon_hwnd)
            target_norm = _norm_sys_text(sys_name)
            want_test = ("测试" in sys_name) or ("test" in sys_name.lower())
            for ctrl in dlg.descendants():
                try:
                    if ctrl.class_name() != "SysListView32":
                        continue
                    cnt = ctrl.item_count()
                    if cnt <= 0:
                        continue
                    for idx in range(cnt):
                        lv_item = ctrl.get_item(idx)
                        t = (lv_item.text() or "").strip()
                        if not t:
                            continue
                        if not want_test and ("测试" in t or "test" in t.lower()):
                            continue
                        t_norm = _norm_sys_text(t)
                        if target_norm and (target_norm in t_norm or t_norm in target_norm):
                            lv_item.ensure_visible()
                            lv_item.select()
                            wa.focus_window(logon_hwnd)
                            time.sleep(0.2)
                            clicked_lv = False
                            try:
                                r_lv = lv_item.rectangle()
                                if r_lv.width() > 5 and r_lv.height() > 5:
                                    lv_item.click_input(double=False)
                                    time.sleep(0.2)
                                    lv_item.click_input(double=True)
                                    clicked_lv = True
                            except Exception:
                                clicked_lv = False
                            if not clicked_lv:
                                if not _click_sap_logon_button(logon_hwnd, target_tag=target_tag):
                                    wa.send_keys("{ENTER}")
                            _rpa_log(f"Win32 ListView 已选中并触发登录 SAP 系统「{t}」", target=target_tag)
                            return t
                except Exception:
                    continue
        except Exception as e:
            _rpa_log(f"Win32 ListView 匹配跳过({e})，改用 OCR 定位", target=target_tag)

    # Tier 2: RapidOCR 定位（最多重试 5 次等待连接列表渲染完毕，支持容错模糊匹配）
    last_ocr_sample = ""
    if sys_name:
        for try_i in range(5):
            _check_stop()
            try:
                img, (wl, wt, _, _) = wa.capture_window_pil(logon_hwnd)
                items = ocr.ocr_image(img)
                if items:
                    last_ocr_sample = " | ".join(it["text"] for it in items[:18])
                hit = _find_system_in_ocr(items, sys_name, sys_meta=sys_meta, all_systems=all_systems)
                if hit:
                    tx, ty = wl + hit["cx"], wt + hit["cy"]
                    wa.focus_window(logon_hwnd)
                    # 先单击确保行高亮选中，再双击触发打开登录界面
                    wa.click(tx, ty, double=False, delay=0.25)
                    wa.click(tx, ty, double=True, delay=0.4)
                    _rpa_log(
                        f"OCR 已选中并双击 SAP 系统「{hit['text']}」坐标({hit['cx']},{hit['cy']})",
                        target=target_tag,
                    )
                    return hit["text"]
            except Exception as e:
                _rpa_log(f"OCR 第 {try_i + 1} 次定位系统异常({e})", target=target_tag)
            time.sleep(0.7)

    # Tier 3: Fallback — 聚焦 SAP Logon 后点击「登录」按钮或回车，并记录 OCR 现场便于排查
    wa.focus_window(logon_hwnd)
    time.sleep(0.3)
    if not _click_sap_logon_button(logon_hwnd, target_tag=target_tag):
        wa.send_keys("{ENTER}")
    _rpa_log(
        f"未能定位连接「{sys_name}」，已尝试打开当前高亮行（OCR样例: {last_ocr_sample or '空'}）",
        target=target_tag, level="ERROR",
    )
    return sys_name or "默认系统"


def _handle_multi_logon_dialog(ml_hwnd: int, target_tag: str = "") -> bool:
    """
    处理 SAP「多次登录许可证信息」弹窗：
    - 严格选择第 2 项「继续此登录，但是不结束系统中的其他任何登录。」（绝不误选第 1 项踢掉其他电脑，也绝不按 {DOWN} 误跳到第 3 项「终止此次登录」）；
    - 点击确认（优先 {ENTER} / Win32 绿色对勾按钮），并确认弹窗已关闭。
    """
    if not wa.is_window_alive(ml_hwnd):
        return False
    _rpa_log("检测到「多次登录许可证信息」弹窗，准备选择「继续此登录（不结束其他登录）」并确认", target=target_tag)
    wa.focus_window(ml_hwnd)
    wa.bring_to_front(ml_hwnd)
    time.sleep(0.30)

    try:
        img, (wl, wt, wr, wb) = wa.capture_window_pil(ml_hwnd)
        items = ocr.ocr_image(img)
        radio2 = None
        # 优先精确匹配第 2 项的独有关键字（严格排除第 1 项「并结束」与第 3 项「终止」）
        for kw in ("但是不结束", "不结束系统", "不结束", "withoutending"):
            for it in items:
                txt = (it.get("text") or "").replace(" ", "").lower()
                if kw in txt and "并结束" not in txt and "终止" not in txt:
                    radio2 = it
                    break
            if radio2:
                break
        # 次选：若出现两条含「继续此登录」的选项，按纵坐标排序选第 2 条（下方那条即为不结束其他登录）
        if not radio2:
            cands = [
                it for it in items
                if ("继续此登录" in (it.get("text") or "").replace(" ", "") or "continuewith" in (it.get("text") or "").replace(" ", "").lower())
                and "终止" not in (it.get("text") or "")
            ]
            cands.sort(key=lambda x: x["cy"])
            if len(cands) >= 2:
                radio2 = cands[1]
        if radio2:
            # 点在该行偏左位置（兼顾单选圆圈与文字）
            click_x = wl + max(14, int(radio2["x1"]) + 16)
            click_y = wt + int(radio2["cy"])
            wa.click(click_x, click_y)
            _rpa_log(f"已点选「继续此登录，但是不结束其他登录」({click_x},{click_y})", target=target_tag)
            time.sleep(0.30)
        else:
            # SAP 多次登录弹窗默认即选中第 2 项，未识别到文字时绝不按 {DOWN}（避免误选第 3 项终止登录）
            _rpa_log("OCR 未匹配到第 2 项文本，保持 SAP 默认选中项（继续此登录但不结束其他登录）直接确认", target=target_tag)
    except Exception as e:
        _rpa_log(f"多次登录弹窗识别异常({e})，尝试保持默认选中直接确认", target=target_tag)

    # 确认：1) 先试回车确认（最稳且不会误点红叉）；2) 若弹窗未关则点击左下/右下绿色对勾按钮
    if wa.is_window_alive(ml_hwnd):
        wa.focus_window(ml_hwnd)
        time.sleep(0.15)
        wa.send_keys("{ENTER}")
        for _ in range(10):
            if not wa.is_window_alive(ml_hwnd):
                _rpa_log("「多次登录」弹窗已回车确认关闭", target=target_tag)
                return True
            time.sleep(0.15)

    # 兜底：若回车未关，尝试 Win32 首个底部按钮（绿色对勾在红叉左侧）或底部右侧绿色对勾坐标
    if wa.is_window_alive(ml_hwnd):
        clicked_ok = False
        try:
            _, (wl_w, wt_w, wr_w, wb_w) = wa.capture_window_pil(ml_hwnd)
        except Exception:
            wl_w = wt_w = wr_w = wb_w = 0
        try:
            from pywinauto import Desktop
            dlg = Desktop(backend="win32").window(handle=ml_hwnd)
            btns = []
            for c in dlg.descendants():
                if c.class_name() == "Button":
                    r = c.rectangle()
                    if r.width() > 8 and r.height() > 8 and (wb_w <= 0 or r.top > wb_w - 80):
                        btns.append((c, r.left))
            if btns:
                btns.sort(key=lambda x: x[1])
                btns[0][0].click_input()
                clicked_ok = True
        except Exception:
            pass
        if not clicked_ok and (wr_w - wl_w) > 150 and (wb_w - wt_w) > 100:
            try:
                # 截图确认：底部栏右下角两个小图标为 [绿色对勾✓] [红叉✗]，绿色对勾位于右下角偏左约 (wr-42, wb-20)
                wa.click(wr_w - 42, wb_w - 20)
            except Exception:
                pass
        for _ in range(10):
            if not wa.is_window_alive(ml_hwnd):
                _rpa_log("「多次登录」弹窗已点击绿色对勾确认关闭", target=target_tag)
                return True
            time.sleep(0.15)

    return not wa.is_window_alive(ml_hwnd)


def _login_sap_account(sap_username: str, sap_password: str, cfg: dict, target_tag: str = "") -> int:
    """严格注销旧会话并以指定 SAP 账号密码登录，返回主窗口 hwnd"""
    if wa.is_locked():
        raise RuntimeError("Windows 处于锁屏状态，无法执行 SAP GUI 桌面自动化")
    wa.set_dpi_aware()
    wa.keep_awake(True)

    if not sap_username or not sap_password:
        raise RuntimeError("SAP 账号或密码未配置，请先在「账号权限」中绑定")

    sys_name = (cfg.get("rpa_sap_system") or "").strip() or default_sap_system() or "S/4生产系统"
    shortcut = wa.find_desktop_shortcut("SAP Logon")
    if not shortcut:
        raise RuntimeError("未在桌面找到「SAP Logon」快捷方式")

    # 1. 强制关闭旧 SAP 会话（满足必须注销后切号重登的硬要求）
    _rpa_log("正在关闭旧 SAP 会话进程...", target=target_tag)
    wa.force_close_sap()

    # 2. 启动 SAP Logon（避免在工作线程直接调 ShellExecuteW 污染 COM 状态）
    _rpa_log(f"正在启动桌面快捷方式: {os.path.basename(shortcut)}", target=target_tag)
    wa.launch_shortcut(shortcut)
    logon_win = None
    for _ in range(40):
        _check_stop()
        for w in wa.sap_windows(min_w=260, min_h=180, include_minimized=True):
            if "SAP Logon" in w.title:
                logon_win = w
                break
        if logon_win:
            break
        time.sleep(0.5)
    if not logon_win:
        raise RuntimeError("启动 SAP Logon 超时（20秒内未出现窗口）")

    wa.focus_window(logon_win.hwnd)
    wa.bring_to_front(logon_win.hwnd)
    wa.wait_still(logon_win.hwnd, stable_sec=0.6, timeout=15)

    # 3. 选择目标系统并双击进入（Win32 ListView -> 容错 RapidOCR -> 登录按钮/回车）
    _select_sap_logon_system(logon_win.hwnd, sys_name, target_tag=target_tag)

    # 4. 等待登录窗口弹出
    #    严格过滤 SAP 内部极小辅助窗（如 6x6）与最小化窗口，防止误把幽灵窗当登录框。
    def _find_login_window():
        for w in wa.sap_windows(min_w=240, min_h=150, include_minimized=False):
            if w.hwnd == logon_win.hwnd:
                continue
            if "SAP Logon" in w.title:
                continue
            t = (w.title or "").strip()
            # 明确的登录框标题
            if any(k in t for k in ("登录", "Login", "Anmelden")):
                return w
            # 纯 "SAP" 或含客户端号(如 "SAP - 800") 也视为登录框
            if t == "SAP" or t.startswith("SAP -") or t.startswith("SAP("):
                return w
            if t:
                return w
        return None

    login_win = None
    for attempt in range(3):
        for wait_i in range(20):
            _check_stop()
            login_win = _find_login_window()
            if login_win:
                break
            # 若双击后 2.5 秒仍未弹登录框，补点一次「登录」按钮（兼容双击仅高亮未触发的情况）
            if wait_i == 5:
                try:
                    _click_sap_logon_button(logon_win.hwnd, target_tag=target_tag)
                except Exception:
                    pass
            time.sleep(0.5)
        if login_win:
            break
        # 仍未弹出登录窗口：重新走完整的系统定位 + 单击选中 + 双击 + 登录按钮
        _rpa_log(f"第 {attempt + 1} 次未检测到登录窗口，重新定位并选中系统「{sys_name}」",
                 target=target_tag, level="ERROR")
        try:
            _select_sap_logon_system(logon_win.hwnd, sys_name, target_tag=target_tag)
        except Exception as e:
            _rpa_log(f"重试选中系统异常({e})", target=target_tag, level="ERROR")
        time.sleep(1.5)

    if not login_win:
        raise RuntimeError(
            f"打开「{sys_name}」登录界面超时。请确认：1) SAP Logon 中该连接可正常双击打开；"
            f"2) 没有残留的登录弹窗遮挡。"
        )

    wa.focus_window(login_win.hwnd, maximize=True)
    wa.wait_still(login_win.hwnd, stable_sec=0.6, timeout=15)

    # 5. 直接通过键盘焦点输入用户名与密码（与 DataRobot 完全一致，不受缩放/OCR影响）
    _rpa_log(f"正在登录 SAP 账号: {sap_username}", target=target_tag)
    wa.focus_window(login_win.hwnd)
    wa.send_keys("{HOME}+{END}")
    time.sleep(0.1)
    wa.paste_text(sap_username, select_all=False)
    wa.send_keys("{TAB}")
    time.sleep(0.15)
    wa.paste_text(sap_password, select_all=False)
    wa.send_keys("{ENTER}")
    time.sleep(1.5)

    # 6 & 7. 统一轮询等待主界面就绪，并在整个等待窗口期内随时捕获「多次登录 / 许可证信息」弹窗
    #        （避免 SAP 响应慢于 1.5s 时跳过弹窗检测导致卡死在登录界面超时）
    main_win = None
    ml_handled_cnt = 0
    for tick in range(50):
        _check_stop()
        # (a) 优先检测是否弹出「多次登录许可证信息」独立弹窗（覆盖慢弹出与连续弹出）
        ml = None
        for w in wa.sap_windows(min_w=120, min_h=80, include_minimized=False):
            if any(k in (w.title or "") for k in MULTI_LOGON_TITLES):
                ml = w
                break
        if ml:
            _handle_multi_logon_dialog(ml.hwnd, target_tag=target_tag)
            ml_handled_cnt += 1
            time.sleep(0.8)
            continue

        # (b) 兜底：若 2.5s 后仍停留在纯 "SAP" 登录窗且未发现独立弹窗，用 OCR 检查是否内嵌了多次登录提示
        if tick >= 5 and tick % 4 == 1 and wa.is_window_alive(login_win.hwnd):
            try:
                limg, (lwl, lwt, _, _) = wa.capture_window_pil(login_win.hwnd)
                litems = ocr.ocr_image(limg)
                lfull = "".join((x.get("text") or "").replace(" ", "") for x in litems)
                if "多次登录" in lfull or "不结束系统中的其他" in lfull:
                    _rpa_log("在登录主窗内检测到内嵌「多次登录」提示，自动点选继续此登录（不结束其他登录）", target=target_tag)
                    r2 = next(
                        (
                            x for x in litems
                            if any(k in (x.get("text") or "").replace(" ", "") for k in ("但是不结束", "不结束系统", "不结束"))
                            and "并结束" not in (x.get("text") or "")
                        ),
                        None,
                    )
                    wa.focus_window(login_win.hwnd)
                    if r2:
                        wa.click(lwl + max(14, int(r2["x1"]) + 16), lwt + int(r2["cy"]))
                        time.sleep(0.25)
                    wa.send_keys("{ENTER}")
                    ml_handled_cnt += 1
                    time.sleep(1.0)
                    continue
            except Exception:
                pass

        # (c) 检查是否已进入主界面（轻松访问 / Easy Access / 用户菜单）
        for w in wa.sap_windows(min_w=240, min_h=150, include_minimized=False):
            if any(t in w.title for t in ("轻松访问", "Easy Access", "用户菜单")):
                main_win = w
                break
        if main_win:
            break
        # 若有非 Logon、非多次登录弹窗且标题不再是纯 "SAP" 的主窗口也视为成功
        for w in wa.sap_windows(min_w=240, min_h=150, include_minimized=False):
            if "SAP Logon" not in w.title and not any(k in w.title for k in MULTI_LOGON_TITLES) and w.title.strip() not in ("", "SAP"):
                main_win = w
                break
        if main_win:
            break
        time.sleep(0.5)
    if not main_win:
        raise RuntimeError(f"SAP 账号「{sap_username}」登录失败（请检查账号密码是否正确、账号是否被锁定或多次登录弹窗是否阻塞）")

    wa.focus_window(main_win.hwnd, maximize=True)
    wa.wait_still(main_win.hwnd, stable_sec=0.8, timeout=15)
    _rpa_log(f"SAP 登录成功，主窗口：{main_win.title}", target=target_tag)
    return main_win.hwnd


def _dismiss_stray_sap_dialogs(main_hwnd: int, target_tag: str = ""):
    """清理主 SAP 窗口之上残留的模态提示/消息弹窗，避免阻塞后续快捷键与点击"""
    for _ in range(4):
        found = None
        for w in wa.sap_windows(min_w=80, min_h=40, include_minimized=False):
            if w.hwnd == main_hwnd or "SAP Logon" in (w.title or ""):
                continue
            found = w
            break
        if not found:
            break
        if any(k in (found.title or "") for k in MULTI_LOGON_TITLES):
            _handle_multi_logon_dialog(found.hwnd, target_tag=target_tag)
            continue
        _rpa_log(f"检测到残留 SAP 弹窗「{found.title}」，正在自动关闭", target=target_tag)
        try:
            wa.focus_window(found.hwnd)
            time.sleep(0.15)
            wa.send_keys("{ESC}")
            time.sleep(0.35)
            if wa.is_window_alive(found.hwnd):
                wa.send_keys("{ENTER}")
                time.sleep(0.35)
        except Exception:
            break


def _close_sap_modal_window(popup_hwnd: int, target_tag: str = "") -> bool:
    """
    可靠关闭 SAP 消息/凭证行确认弹窗，严格防止按键误发给主 SAP 窗口（如误触发主窗口已聚焦的「创建领料单」或退回上级）：
    - 优先直接对弹窗自身 Button 子控件发 BM_CLICK（消息直达弹窗按钮句柄，绝不可能误点主窗口）；
    - 若弹窗为自绘无标准 Button 控件，仅在校验 popup_hwnd 存活且确为前台窗口时发送 1 次 {ENTER}；
    - 绝不在弹窗已消失后发任何按键。
    """
    def _popup_is_fg() -> bool:
        if not wa.is_window_alive(popup_hwnd):
            return False
        u32 = getattr(wa, "user32", None)
        if wa.IS_WINDOWS and u32 is not None:
            try:
                return int(u32.GetForegroundWindow()) == int(popup_hwnd)
            except Exception:
                return True
        return True

    def _click_popup_button() -> bool:
        try:
            from pywinauto import Desktop
            dlg = Desktop(backend="win32").window(handle=popup_hwnd)
            for c in dlg.descendants():
                if c.class_name() == "Button":
                    r = c.rectangle()
                    if r.width() > 10 and r.height() > 5:
                        wa.send_bm_click(c.handle)
                        return True
        except Exception:
            pass
        return False

    for attempt in range(3):
        if not wa.is_window_alive(popup_hwnd):
            return True
        try:
            if attempt == 0:
                if not _click_popup_button():
                    wa.focus_window(popup_hwnd)
                    time.sleep(0.15)
                    if _popup_is_fg():
                        wa.send_keys("{ENTER}")
            elif attempt == 1:
                wa.focus_window(popup_hwnd)
                time.sleep(0.15)
                if _popup_is_fg():
                    wa.send_keys("{ENTER}")
            else:
                if not _click_popup_button():
                    wa.focus_window(popup_hwnd)
                    time.sleep(0.15)
                    if _popup_is_fg():
                        wa.send_keys("{ESC}")
        except Exception:
            pass
        time.sleep(0.30)
        if not wa.is_window_alive(popup_hwnd):
            return True
    return not wa.is_window_alive(popup_hwnd)


def _require_sap_responsive(hwnd: int, step_desc: str, target_tag: str = "", timeout: float = 25.0):
    """
    每一步 SAP 操作前后的窗口响应健康校验：
    - 若 SAP 短暂卡顿（如服务端运算/渲染），耐心等待恢复并更新悬浮窗提示；
    - 若 SAP 意外关闭或持续无响应超时，立即抛出明确异常，防止后续步骤在卡死界面上盲点。
    """
    _check_stop()
    if not wa.IS_WINDOWS:
        return

    def _on_wait(elapsed: float):
        _set_hud("ask", "SAP 响应缓慢，等待中...", f"{step_desc} · 已等待 {int(elapsed)}s")
        _rpa_log(f"「{step_desc}」检测到 SAP 暂时无响应，等待恢复（已等 {int(elapsed)}s）", target=target_tag)

    ok, reason = wa.wait_sap_responsive(
        hwnd, timeout=timeout, check_stop=_check_stop, on_waiting=_on_wait,
    )
    if not ok:
        if reason == "closed":
            raise RuntimeError(f"执行「{step_desc}」时 SAP 窗口已意外关闭或崩溃")
        raise RuntimeError(f"执行「{step_desc}」时 SAP 窗口超过 {int(timeout)} 秒无响应（卡死）")


def _ensure_sap_session(sap_username: str, sap_password: str, cfg: dict,
                        session: dict | None = None, target_tag: str = "") -> int:
    """
    同提料人会话复用 + 每 10 次强制后台重启全新 SAP 窗口（防止大批量重复操作 SAP 越跑越卡）：
    - 若当前已登录同一个 SAP 账号、主窗口存活且响应正常、且连续执行次数 < 10：直接复用并计数 +1；
    - 若连续执行达到 10 次上限、切换了提料人、或窗口卡死/异常：强制后台关闭 SAP 并打开全新窗口登录。
    """
    max_reuse = max(1, int(cfg.get("rpa_sap_restart_every") or MAX_SAP_SESSION_REUSE))
    if session and session.get("username") == sap_username and wa.is_window_alive(session.get("hwnd", 0)):
        used = int(session.get("reuse_count") or 0)
        hwnd = int(session["hwnd"])
        if used >= max_reuse:
            _rpa_log(
                f"当前 SAP 窗口已连续执行 {used} 次（达到防卡顿重启阈值 {max_reuse} 次），正在后台关闭 SAP 并重开全新窗口",
                target=target_tag,
            )
            session["username"] = ""
            session["hwnd"] = 0
            session["reuse_count"] = 0
        elif not wa.is_window_responsive(hwnd, timeout_ms=2000):
            _rpa_log(
                f"复用前检测到 SAP 窗口响应迟缓/卡死（已连续执行 {used} 次），自动强杀并重开全新窗口",
                target=target_tag, level="ERROR",
            )
            session["username"] = ""
            session["hwnd"] = 0
            session["reuse_count"] = 0
        else:
            _dismiss_stray_sap_dialogs(hwnd, target_tag=target_tag)
            wa.focus_window(hwnd, maximize=True)
            _require_sap_responsive(hwnd, "复用 SAP 会话检查", target_tag=target_tag, timeout=15.0)
            session["reuse_count"] = used + 1
            _rpa_log(
                f"复用当前已登录 SAP 会话 ({sap_username})（本窗口第 {session['reuse_count']}/{max_reuse} 次）",
                target=target_tag,
            )
            return hwnd

    hwnd = _login_sap_account(sap_username, sap_password, cfg, target_tag=target_tag)
    if session is not None:
        session["username"] = sap_username
        session["hwnd"] = hwnd
        session["reuse_count"] = 1
    return hwnd


def group_batches_by_applicant(batches: list, get_username_fn) -> list:
    """
    将待提单批次按提料人 SAP 账号连续归组（保留每位提料人首次出现的 FIFO 顺序），
    让同一提料人的多批申请连续执行并复用会话，把 30 次登录降为按人数登录。
    """
    if len(batches) <= 2:
        return list(batches)
    order: list[str] = []
    buckets: dict[str, list] = {}
    for b in batches:
        key = (get_username_fn(b) or "").strip().lower()
        if key not in buckets:
            order.append(key)
            buckets[key] = []
        buckets[key].append(b)
    out = []
    for k in order:
        out.extend(buckets[k])
    return out


def _goto_tcode(hwnd: int, tcode: str, target_tag: str = ""):
    """
    通过命令框直达事务码（如 /nZMMD001），带界面到达核验与自动重试。
    第 1 次使用 Ctrl+/；若被输入法或焦点吞掉，第 2/3 次直接点击 SAP 左上角命令输入框粘贴回车。
    """
    tcode_clean = (tcode or "ZMMD001").strip()
    is_zmmd = tcode_clean.upper() == "ZMMD001"
    last_sample = ""
    for attempt in range(3):
        _check_stop()
        _require_sap_responsive(hwnd, f"进入 /{tcode_clean} 前检查", target_tag=target_tag, timeout=22.0)
        _dismiss_stray_sap_dialogs(hwnd, target_tag=target_tag)
        wa.focus_window(hwnd, maximize=True)
        if attempt == 0:
            wa.send_keys("^/")
            time.sleep(0.22)
        else:
            # 直接点击 SAP GUI 顶部左侧标准命令框（最大化窗口下约 (115, 56)）
            wl, wt, wr, wb = wa.win_rect(hwnd)
            cmd_x = wl + min(130, max(85, int((wr - wl) * 0.06)))
            cmd_y = wt + 56
            wa.click(cmd_x, cmd_y, delay=0.2)
            wa.send_keys("^/")
            time.sleep(0.18)
        wa.paste_text(f"/n{tcode_clean}", select_all=True)
        time.sleep(0.20)
        wa.send_keys("{ENTER}")
        time.sleep(0.70)
        _require_sap_responsive(hwnd, f"进入 /{tcode_clean} 后等待响应", target_tag=target_tag, timeout=25.0)

        if not is_zmmd:
            wa.wait_still(hwnd, stable_sec=0.60, timeout=10)
            return
        # 稳健轮询菜单界面：最多等待 6 秒
        t_wait = time.time()
        while time.time() - t_wait < 6.0:
            _check_stop()
            img, _ = wa.capture_window_pil(hwnd)
            items = ocr.ocr_image(img)
            if ocr.is_zmmd001_menu(items):
                return
            last_sample = ocr.ocr_sample(items, 18)
            time.sleep(0.35)
        _rpa_log(
            f"进入 /{tcode_clean} 第 {attempt + 1} 次未检测到菜单界面，重试中（OCR样例: {last_sample}）",
            target=target_tag, level="ERROR",
        )
        time.sleep(0.25)
    raise RuntimeError(f"未能进入事务码 /{tcode_clean} 领料功能平台菜单（OCR样例: {last_sample}）")


def _click_sap_execute(hwnd: int, target_tag: str = "", use_f8_too: bool = False):
    """
    确定性触发 SAP 选择屏左上角「执行(F8)」时钟图标按钮：
    - 优先点击当前方案已记录的 btn_exec_prod 点位；
    - 否则按 SAP Signature 主题应用工具栏第 1 槽位比例坐标 (0.02169, 0.12595) 点击（1936x1056 下精确为 (42, 133)）；
    - 可选补发一次 F8 作为双保险。
    """
    _require_sap_responsive(hwnd, "点击执行(F8)前检查", target_tag=target_tag, timeout=22.0)
    wa.focus_window(hwnd, maximize=True)
    wl, wt, wr, wb = wa.win_rect(hwnd)
    win_w, win_h = max(1, wr - wl), max(1, wb - wt)
    saved = prof.get_point("btn_exec_prod")
    if saved:
        rx = int(saved["rx_pct"] * win_w)
        ry = int(saved["ry_pct"] * win_h)
    else:
        rx = int(round(0.02169 * win_w))
        ry = int(round(0.12595 * win_h))
    wa.click(wl + rx, wt + ry, delay=0.40)
    _rpa_log(f"已点击 SAP「执行(F8)」工具栏按钮，相对坐标({rx},{ry})", target=target_tag)
    if use_f8_too:
        time.sleep(0.35)
        wa.focus_window(hwnd)
        wa.send_keys("{F8}")


def _enter_unplanned_picking_screen(hwnd: int, tcode: str, target_tag: str = ""):
    """
    强状态校验导航：/nZMMD001 → 生产领料 → 超额计划外领料 → 点击左上角「执行」图标，
    1.5 倍稳健节拍 + OCR 界面核验，确保每步 SAP 完全响应后再推进。
    """
    _goto_tcode(hwnd, tcode, target_tag=target_tag)

    # 子步骤 A：点击「生产领料」并核实进入单选页（或直接进入填报页）
    entered_prod = False
    last_sample = ""
    for try_a in range(3):
        _check_stop()
        _click_ocr_text(hwnd, "生产领料", exact=True, timeout=10, step_key="btn_prod_pick")
        time.sleep(0.75)
        _require_sap_responsive(hwnd, "点击生产领料后等待响应", target_tag=target_tag, timeout=20.0)
        t_a = time.time()
        while time.time() - t_a < 6.0:
            _check_stop()
            img, _ = wa.capture_window_pil(hwnd)
            its = ocr.ocr_image(img)
            if ocr.is_unplanned_form_screen(its):
                return
            if ocr.is_prod_pick_radio_screen(its):
                entered_prod = True
                break
            last_sample = ocr.ocr_sample(its, 18)
            time.sleep(0.45)
        if entered_prod:
            break
        _rpa_log(f"点击「生产领料」第 {try_a + 1} 次后尚未进入选择页，重试中", target=target_tag, level="ERROR")
    if not entered_prod:
        raise RuntimeError(f"点击「生产领料」后未进入领料类型选择页（OCR样例: {last_sample}）")

    # 子步骤 B：选中「超额计划外领料」并点击左上角「执行(F8)」图标，稳健等待进入填报主屏
    for try_b in range(3):
        _check_stop()
        _click_ocr_text(
            hwnd, "计划外领料", exact=False, timeout=10,
            step_key="rad_unplanned", exclude=("计划内",),
        )
        time.sleep(0.45)
        # 第 1 次固定点击「执行」图标，等待 1.25s 让 SAP 切屏后再核验
        _click_sap_execute(hwnd, target_tag=target_tag, use_f8_too=(try_b >= 1))
        time.sleep(1.25)
        _require_sap_responsive(hwnd, "点击执行后等待进入填报页", target_tag=target_tag, timeout=25.0)
        t_b = time.time()
        while time.time() - t_b < 7.0:
            _check_stop()
            img, _ = wa.capture_window_pil(hwnd)
            its = ocr.ocr_image(img)
            if ocr.is_unplanned_form_screen(its):
                return
            last_sample = ocr.ocr_sample(its, 20)
            time.sleep(0.45)
        _rpa_log(
            f"选择「计划外领料」+ 点击「执行」第 {try_b + 1} 次后未进入填报页，正在重试（OCR样例: {last_sample}）",
            target=target_tag, level="ERROR",
        )
    raise RuntimeError(f"未能进入「计划外领料」填报界面（OCR样例: {last_sample}）")


def _fill_applicant_and_verify(
    hwnd: int,
    dept_code: str,
    app_code: str,
    real_name: str,
    dept_name: str,
    target_tag: str = "",
):
    """
    可靠填写「申请部门」与「申请人」并回车校验：
    优先使用已标定点位/多偏移回读确认值真正填入输入框，再按回车事件驱动轮询右侧带出姓名/部门；
    带出即立刻推进，不再硬等 wait_still。
    """
    last_sample = ""
    for round_i in range(2):
        _check_stop()
        ok_dept = _fill_field_by_label(
            hwnd, "申请部门", dept_code, step_key="inp_dept",
            offsets=(110, 95, 130, 80, 150), max_y_ratio=0.52,
        )
        if not ok_dept:
            _click_ocr_text(hwnd, "申请部门", exact=False, offset_x=110, timeout=6, max_y_ratio=0.52, step_key="inp_dept")
            wa.paste_text(dept_code, select_all=True)

        ok_app = _fill_field_by_label(
            hwnd, "申请人", app_code, step_key="inp_applicant",
            offsets=(110, 95, 130, 80, 150), max_y_ratio=0.52,
        )
        if not ok_app:
            _click_ocr_text(hwnd, "申请人", exact=False, offset_x=110, timeout=6, max_y_ratio=0.52, step_key="inp_applicant")
            wa.paste_text(app_code, select_all=True)

        for enter_try in range(2):
            wa.focus_window(hwnd)
            wa.send_keys("{ENTER}")
            time.sleep(0.65)
            _require_sap_responsive(hwnd, "回车校验申请人后等待响应", target_tag=target_tag, timeout=20.0)
            t_e = time.time()
            while time.time() - t_e < 4.5:
                _check_stop()
                img_chk, _ = wa.capture_window_pil(hwnd)
                items_chk = ocr.ocr_image(img_chk.crop((0, 0, img_chk.width, int(img_chk.height * 0.48))))
                if ocr.verify_applicant_resolved(items_chk, real_name, dept_name):
                    return
                last_sample = ocr.ocr_sample(items_chk, 20)
                time.sleep(0.40)

        if round_i == 0:
            _rpa_log(
                f"第 1 轮填写申请部门({dept_code})/申请人({app_code})后未识别到带出信息，重新填写重试（OCR样例: {last_sample}）",
                target=target_tag, level="ERROR",
            )
    raise RuntimeError(
        f"填写申请部门({dept_code})与申请人({app_code})并回车后未带出人员信息（OCR样例: {last_sample}）"
    )


def _handle_sap_security_popup(main_hwnd: int, target_tag: str = "") -> bool:
    """若上载本地 Excel 时弹出「SAP GUI 安全性」确认窗，自动点击允许"""
    for w in wa.sap_windows(min_w=120, min_h=80, include_minimized=False):
        if w.hwnd == main_hwnd or "SAP Logon" in (w.title or ""):
            continue
        t = (w.title or "").strip()
        if any(k in t for k in ("安全", "Security", "允许")):
            _rpa_log(f"检测到 SAP 安全确认弹窗「{t}」，自动点击允许", target=target_tag)
            wa.focus_window(w.hwnd)
            try:
                from pywinauto import Desktop
                dlg = Desktop(backend="win32").window(handle=w.hwnd)
                for c in dlg.descendants():
                    if c.class_name() == "Button":
                        bt = (c.window_text() or "").replace("&", "").replace(" ", "")
                        if any(k in bt for k in ("允许", "Allow", "确定", "是", "OK", "Yes")):
                            wa.send_bm_click(c.handle)
                            time.sleep(0.5)
                            return True
            except Exception:
                pass
            wa.send_keys("{ENTER}")
            time.sleep(0.5)
            return True
    return False


def _sleep_interruptible(sec: float):
    """可秒级响应紧急停止的睡眠（每 0.2s 校验一次 _STOP_EVENT）"""
    end = time.time() + max(0.0, float(sec))
    while True:
        _check_stop()
        rem = end - time.time()
        if rem <= 0:
            break
        time.sleep(min(0.20, rem))


def _update_sap_monitor_state(
    stage: str,
    state: str,
    busy_reason: str = "",
    latency_ms: float = 0.0,
    wait_cursor: bool = False,
    cpu_pct: float = 0.0,
    elapsed_sec: float = 0.0,
):
    _RPA_STATUS["sap_monitor"] = {
        "stage": stage,
        "state": state,
        "busy_reason": busy_reason,
        "latency_ms": round(float(latency_ms), 1),
        "wait_cursor": bool(wait_cursor),
        "cpu_pct": round(float(cpu_pct), 1),
        "elapsed_sec": round(float(elapsed_sec), 1),
        "updated_at": now_str(),
    }


def monitor_sap_until_ready(
    hwnd: int,
    stage: str,
    target_tag: str = "",
    min_wait: float = 0.6,
    quiet_sec: float = 1.0,
    timeout: float = 75.0,
    poll: float = 0.35,
    stop_on_popup: bool = False,
    popup_titles: tuple[str, ...] = (),
    ready_fn=None,
    on_tick=None,
    max_diff_ratio: float = 0.0018,
    allow_cpu_busy_pct: float = 0.28,
) -> dict:
    """
    SAP 运行状态实时监控器（100% 只读无侵入，绝不向 SAP 发点击/按键/剪贴板干扰）：
    同时监测五路信号，直到 SAP 大数据量处理真正完成且界面静止后再放行下一步：
      1. 窗口存活性 (IsWindow)
      2. Win32 消息循环响应延迟与挂起检测 (IsHungAppWindow + SendMessageTimeoutW WM_NULL)
      3. Windows/SAP 沙漏/转圈等待光标 (GetCursorInfo IDC_WAIT / IDC_APPSTARTING)
      4. SAP 客户端进程 CPU 负载 (GetProcessTimes，识别 Excel 解析 / ALV 渲染 / 打印假脱机)
      5. 窗口帧差画面稳定度 (frames_similar，抗光标闪烁)
    支持：
      - stop_on_popup=True：监测到 SAP/打印/保存弹窗弹出时立刻返回 {"reason": "popup", "popup": w}
      - ready_fn：提供语义就绪断言（仅在 SAP 非挂起时调用），满足且不再忙碌时放行
      - 每 ~7 秒在日志与悬浮窗上报一次 SAP 监控状态，方便观察大数据量处理进度
    """
    t0 = time.time()
    _update_sap_monitor_state(stage, "WAIT", "初始化等待", 0.0, False, 0.0, 0.0)
    if min_wait > 0:
        _sleep_interruptible(min_wait)

    last_rgb = None
    last_cpu = None
    last_cpu_wall = None
    quiet_since = None
    last_log_elapsed = -10.0
    last_snap: dict = {"alive": True, "hung": False, "responsive": True, "latency_ms": 0.0, "wait_cursor": False, "cpu_time_sec": None, "busy_reason": ""}

    def _find_popup():
        if not stop_on_popup:
            return None
        ignore_procs = ("msedge.exe", "chrome.exe", "firefox.exe", "code.exe", "notepad.exe", "wps.exe", "wechat.exe")
        try:
            for w in wa.windows():
                if w.hwnd == hwnd:
                    continue
                if (w.proc or "").lower() in ignore_procs:
                    continue
                t = (w.title or "").strip()
                if "sap logon" in t.lower():
                    continue
                if popup_titles:
                    if any(k in t for k in popup_titles):
                        return w
                else:
                    is_sap = (w.proc in wa.SAP_PROCS)
                    is_print_or_save = (
                        t in PRINT_WIN_TITLES
                        or t.startswith("打印")
                        or any(k in t for k in SAVE_TITLES)
                        or any(k in t for k in ("安全性", "Security"))
                    )
                    if is_sap or is_print_or_save:
                        ww, wh = wa.win_size(w.hwnd) if wa.IS_WINDOWS else (400, 200)
                        if ww >= 80 and wh >= 40:
                            return w
        except Exception:
            pass
        return None

    while True:
        _check_stop()
        elapsed = time.time() - t0
        if elapsed >= timeout:
            _update_sap_monitor_state(
                stage, "TIMEOUT", last_snap.get("busy_reason") or "等待超时",
                last_snap.get("latency_ms", 0.0), last_snap.get("wait_cursor", False), 0.0, elapsed,
            )
            if last_snap.get("hung"):
                raise RuntimeError(f"SAP 在「{stage}」阶段持续无响应超过 {int(timeout)} 秒")
            return {"ok": False, "reason": "timeout", "elapsed": elapsed, "snapshot": last_snap}

        if on_tick:
            try:
                on_tick(elapsed)
            except Exception:
                pass

        pop = _find_popup()
        if pop:
            _update_sap_monitor_state(stage, "POPUP", f"检测到弹窗:{pop.title}", last_snap.get("latency_ms", 0.0), False, 0.0, elapsed)
            return {"ok": True, "reason": "popup", "popup": pop, "elapsed": elapsed, "snapshot": last_snap}

        snap = wa.probe_sap_runtime(hwnd, latency_timeout_ms=1200)
        last_snap = snap
        if not snap.get("alive", True):
            _update_sap_monitor_state(stage, "CLOSED", "SAP 窗口已关闭", snap.get("latency_ms", 0.0), False, 0.0, elapsed)
            raise RuntimeError(f"SAP 窗口在「{stage}」阶段意外关闭")

        # 计算 SAP 进程近一次采样周期的 CPU 活跃占比
        cpu_pct = 0.0
        cur_cpu = snap.get("cpu_time_sec")
        now_w = time.perf_counter()
        if cur_cpu is not None and last_cpu is not None and last_cpu_wall is not None:
            dt_w = max(0.05, now_w - last_cpu_wall)
            cpu_pct = max(0.0, (cur_cpu - last_cpu) / dt_w)
        if cur_cpu is not None:
            last_cpu = cur_cpu
            last_cpu_wall = now_w

        busy_reasons = []
        if snap.get("busy_reason"):
            busy_reasons.append(snap["busy_reason"])
        if cpu_pct >= allow_cpu_busy_pct:
            busy_reasons.append(f"SAP高CPU处理({int(cpu_pct * 100)}%)")

        # 采样当前窗口画面变化（仅在未挂起时抓帧，避免阻塞 GDI）
        frame_changed = False
        if not snap.get("hung"):
            try:
                rect = wa.win_rect(hwnd)
                if (rect[2] - rect[0]) >= 40 and (rect[3] - rect[1]) >= 30:
                    _, _, cur_rgb = wa.capture_region_rgb(*rect)
                    if last_rgb is not None and not wa.frames_similar(last_rgb, cur_rgb, max_diff_ratio=max_diff_ratio):
                        frame_changed = True
                        busy_reasons.append("界面重绘中")
                    last_rgb = cur_rgb
            except Exception:
                pass
        else:
            last_rgb = None

        is_busy = bool(busy_reasons)
        reason_str = " / ".join(busy_reasons) if busy_reasons else "就绪"
        _update_sap_monitor_state(
            stage,
            "BUSY" if is_busy else "SETTLING",
            reason_str,
            snap.get("latency_ms", 0.0),
            snap.get("wait_cursor", False),
            cpu_pct * 100.0,
            elapsed,
        )

        # 大数据量处理超过 5 秒时，每 7 秒输出一次监控心跳日志与悬浮窗提示
        if elapsed >= 5.0 and (elapsed - last_log_elapsed) >= 7.0:
            last_log_elapsed = elapsed
            _set_hud(
                "run",
                f"SAP 监控：{stage}",
                f"已等待 {int(elapsed)}s · {reason_str} · 响应 {int(snap.get('latency_ms', 0))}ms",
            )
            _rpa_log(
                f"SAP 监控「{stage}」等待执行完成（已等待 {int(elapsed)}s · 状态: {reason_str} · 延迟: {int(snap.get('latency_ms', 0))}ms）",
                target=target_tag,
            )

        # 若提供了语义就绪断言 ready_fn：仅在 SAP 非挂起且无沙漏时检查
        if ready_fn is not None:
            if not snap.get("hung") and snap.get("responsive", True) and not snap.get("wait_cursor", False):
                res_val = ready_fn()
                if res_val:
                    _update_sap_monitor_state(stage, "READY", "就绪", snap.get("latency_ms", 0.0), False, cpu_pct * 100.0, elapsed)
                    return {"ok": True, "reason": "ready", "result": res_val, "elapsed": elapsed, "snapshot": snap}
            quiet_since = None
        else:
            if is_busy or frame_changed:
                quiet_since = None
            else:
                if quiet_since is None:
                    quiet_since = time.time()
                elif (time.time() - quiet_since) >= quiet_sec:
                    _update_sap_monitor_state(stage, "READY", "就绪", snap.get("latency_ms", 0.0), False, cpu_pct * 100.0, elapsed)
                    return {"ok": True, "reason": "settled", "elapsed": elapsed, "snapshot": snap}

        _sleep_interruptible(poll)


def execute_query_and_wait(hwnd: int, pick_no: str, target_tag: str = "", timeout: float = 75.0) -> dict:
    """
    在「领料单查询」条件页点击一次「执行(F8)」工具栏按钮，并用 SAP 监控器完整等待大数据量查询返回：
    - SAP 正在查库（沙漏/高延迟/高 CPU/重绘）时绝不提前重按 F8，更绝不二次点击 (42,133) 误点「明细」；
    - 仅当 SAP 完全静默后确认仍停留在查询条件页时，才安全补发一次 {F8} 并继续监控等待。
    """
    tag = target_tag or pick_no
    _click_sap_execute(hwnd, target_tag=tag, use_f8_too=False)
    mon = monitor_sap_until_ready(
        hwnd,
        stage=f"查询领料单({pick_no})执行",
        target_tag=tag,
        min_wait=1.30,
        quiet_sec=1.20,
        timeout=timeout,
        stop_on_popup=True,
    )
    if mon.get("reason") == "popup":
        return mon
    try:
        img_q, _ = wa.capture_window_pil(hwnd)
        its_q = ocr.ocr_image(img_q)
        if ocr.is_query_select_screen(its_q) and not ocr.is_query_result_screen(its_q):
            _rpa_log(f"监控确认 SAP 已空闲但仍停留在查询条件页，补发一次 F8 触发查询({pick_no})", target=tag)
            wa.focus_window(hwnd)
            wa.send_keys("{F8}")
            mon = monitor_sap_until_ready(
                hwnd,
                stage=f"查询领料单({pick_no})F8重试",
                target_tag=tag,
                min_wait=1.30,
                quiet_sec=1.20,
                timeout=timeout,
                stop_on_popup=True,
            )
    except Exception:
        pass
    return mon


def select_all_query_result_and_wait(hwnd: int, target_tag: str = "", timeout: float = 45.0):
    """
    「领料单查询」结果页安全全选（供 8000 与 8010 共享）：
    1. 点击前先通过 SAP 监控器确认结果表完全渲染静止，杜绝大数据量未画完就点全选报错；
    2. 点击「全选」(490,133) 后立即用 SAP 监控器等待 SAP 勾选全部行并完成重绘（最多 45s）；
    3. 对比左侧「选择」勾选列像素：若首次点击被 ALV 控件吞掉，按标定坐标幂等补点一次并再次等 SAP 稳妥完成。
    """
    monitor_sap_until_ready(
        hwnd,
        stage="全选前等待查询结果就绪",
        target_tag=target_tag,
        min_wait=0.35,
        quiet_sec=0.85,
        timeout=30.0,
    )
    _dismiss_stray_sap_dialogs(hwnd, target_tag=target_tag)
    wa.focus_window(hwnd, maximize=True)
    wl, wt, wr, wb = wa.win_rect(hwnd)
    win_w, win_h = max(1, wr - wl), max(1, wb - wt)
    # 领料单查询结果表的「选择」勾选框列位于左侧 x=0..14%, y=14%..52%
    chk_rect = (
        wl,
        wt + int(win_h * 0.14),
        wl + int(win_w * 0.14),
        wt + int(win_h * 0.52),
    )
    before_chk = b""
    try:
        _, _, before_chk = wa.capture_region_rgb(*chk_rect)
    except Exception:
        before_chk = b""

    _click_ocr_text(
        hwnd, "全选", exact=True, timeout=10, max_y_ratio=0.25,
        step_key="btn_q_select_all", exclude=("取消全选", "取消"),
    )
    mon = monitor_sap_until_ready(
        hwnd,
        stage="全选领料单后等待SAP完成",
        target_tag=target_tag,
        min_wait=0.80,
        quiet_sec=1.00,
        timeout=timeout,
        stop_on_popup=True,
    )
    if mon.get("reason") == "popup":
        _dismiss_stray_sap_dialogs(hwnd, target_tag=target_tag)
        monitor_sap_until_ready(
            hwnd,
            stage="关闭全选弹窗后等待SAP稳定",
            target_tag=target_tag,
            min_wait=0.40,
            quiet_sec=0.80,
            timeout=20.0,
        )

    if before_chk:
        try:
            _, _, after_chk = wa.capture_region_rgb(*chk_rect)
            if after_chk and wa.frames_similar(before_chk, after_chk, max_diff_ratio=0.0003):
                saved_qa = prof.get_point("btn_q_select_all")
                if saved_qa:
                    px = wl + int(saved_qa["rx_pct"] * win_w)
                    py = wt + int(saved_qa["ry_pct"] * win_h)
                    _rpa_log(
                        f"检测到「全选」后勾选列无变化，按标定点位 ({px - wl},{py - wt}) 补点一次并等待 SAP 完成",
                        target=target_tag,
                    )
                    wa.focus_window(hwnd)
                    wa.click(px, py)
                    monitor_sap_until_ready(
                        hwnd,
                        stage="补点全选领料单后等待SAP完成",
                        target_tag=target_tag,
                        min_wait=0.80,
                        quiet_sec=0.90,
                        timeout=30.0,
                    )
        except Exception:
            pass


def _click_select_all_and_verify(hwnd: int, target_tag: str = ""):
    """
    严格只单击一次计划外领料 ALV 明细区的「全选」按钮（绝不补点第二下，杜绝多余点击）：
    - 仅在「创建领料单」前调用一次；创建完成后直接单击「提交审批」，绝不重复全选。
    """
    _require_sap_responsive(hwnd, "全选明细前检查", target_tag=target_tag, timeout=20.0)
    wa.focus_window(hwnd)
    _click_ocr_text(
        hwnd, "全选", exact=True, timeout=10, max_y_ratio=0.60,
        step_key="btn_select_all", exclude=("取消全选", "取消"),
    )
    _sleep_interruptible(0.90)
    t_wait = time.time()
    while time.time() - t_wait < 10.0 and wa.is_wait_cursor_active():
        _check_stop()
        _sleep_interruptible(0.35)


def _submit_oa_and_verify(hwnd: int, pick_no: str, target_tag: str = "", timeout: float = 60.0, archiver=None):
    """
    步骤 6（极简直达，零多余操作，防止 SAP 卡死）：
    1. 创建领料单结束后不做任何多余动作（绝不再点「全选」、绝不发多余按键、绝不重复点「提交审批」），
       直接单击一次「提交审批」；
    2. 单击后先安静等待 1.8 秒让 SAP 充分响应 OA 接口，期间每 1.2 秒低频只读轮询（忙碌/沙漏时不截图不干扰）；
    3. 对 ALV「消息」列做 1× 与 2× 放大 OCR 核验：
       - 仅当明确检测到「创建流程成功」提示，才判定为真正提交审批成功；
       - 若检测到明确报错（自动忽略正常的「存在未过账的领料 L...」提示），立即保留单号报错；
       - 绝不以单纯画面像素变化谎报成功，也绝不盲目重复点击「提交审批」。
    """
    _require_sap_responsive(hwnd, f"提交审批前检查({pick_no})", target_tag=target_tag, timeout=25.0)
    wa.focus_window(hwnd)
    if archiver:
        archiver.snap("06a_before_submit_oa", hwnd=hwnd, note=f"单击「提交审批」前 ({pick_no})")

    _click_ocr_text(
        hwnd, "提交审批", exact=True, timeout=10, max_y_ratio=0.45,
        step_key="btn_submit_oa", exclude=("创建领料单",),
    )
    _rpa_log(f"已单击「提交审批」({pick_no})，静默等待 SAP「消息」列返回「创建流程成功」...", target=target_tag)
    _sleep_interruptible(1.80)

    poll_start = time.time()
    last_msg_sample = ""
    last_log_ts = poll_start
    last_main_img = None
    pop_idx = 0
    pop_titles = ("凭证行", "显示邮件", "消息", "信息", "提示", "警告", "错误", "审批", "OA")

    while time.time() - poll_start < timeout:
        _check_stop()
        elapsed = time.time() - poll_start

        # 1) 检查是否弹出 SAP 消息弹窗
        sub_pop = next(
            (
                w for w in wa.sap_windows(min_w=100, min_h=60, include_minimized=False)
                if w.hwnd != hwnd
                and "sap logon" not in (w.title or "").lower()
                and any(k in (w.title or "") for k in pop_titles)
            ),
            None,
        )
        if sub_pop:
            wa.focus_window(sub_pop.hwnd)
            _sleep_interruptible(0.25)
            pop_st = "PENDING"
            pop_detail = ""
            pimg = None
            try:
                pimg, _ = wa.capture_window_pil(sub_pop.hwnd)
                if archiver:
                    pop_idx += 1
                    archiver.snap(f"06b_submit_oa_popup_{pop_idx}", img=pimg, note=f"提交审批弹窗「{sub_pop.title or ''}」")
                pitems = ocr.ocr_image(pimg)
                pop_st, pop_detail = ocr.check_oa_submit_message(pitems)
                if pop_st == "PENDING":
                    pitems2 = ocr.ocr_image(pimg.resize((pimg.width * 2, pimg.height * 2)))
                    pop_st, pop_detail = ocr.check_oa_submit_message(pitems2)
            except Exception:
                pass
            _close_sap_modal_window(sub_pop.hwnd, target_tag=target_tag)
            wa.focus_window(hwnd)
            if pop_st == "ERROR":
                if archiver:
                    archiver.snap("06c_after_submit_oa_error", hwnd=hwnd, note=f"弹窗报错：{pop_detail}")
                raise RuntimeError(
                    f"已生成单号 {pick_no}，但提交审批时 SAP 弹窗报错：{pop_detail}（请人工核实，切勿重复建单）"
                )
            if pop_st == "SUCCESS":
                if archiver:
                    archiver.snap("06c_after_submit_oa_success", hwnd=hwnd, note=f"弹窗确认成功：{pop_detail}")
                _rpa_log(f"提交审批({pick_no})已确认成功（弹窗提示：{pop_detail}）", target=target_tag)
                return
            _sleep_interruptible(0.80)
            continue

        # 2) 检测 SAP 是否真卡死（hung）或仅系统等待光标（wait_cursor）；
        #    仅在窗口真无响应（hung=True）时跳过截图，避免后台应用转圈光标把 OCR 整段锁死 60 秒！
        is_hung = wa.is_window_hung(hwnd, timeout_ms=1000)
        is_wait = wa.is_wait_cursor_active()
        if is_hung or is_wait:
            if time.time() - last_log_ts >= 5.0:
                last_log_ts = time.time()
                state_txt = "SAP窗口无响应" if is_hung else "等待光标(沙漏)"
                _set_hud("ask", f"等待 SAP 提交审批 ({pick_no})", f"{state_txt} · 已等 {int(elapsed)}s")
                _rpa_log(
                    f"提交审批({pick_no})等待 SAP 响应（hung={is_hung}, wait_cursor={is_wait}，已等 {int(elapsed)}s）",
                    target=target_tag,
                )
            if archiver and elapsed >= 10.0 and last_main_img is None:
                archiver.snap("06b_submit_oa_mid_10s", hwnd=hwnd, note=f"提交审批 10s 中间态 (hung={is_hung}, wait={is_wait})")
            if is_hung:
                _sleep_interruptible(1.00)
                continue

        if not wa.is_window_alive(hwnd):
            raise RuntimeError(f"已生成单号 {pick_no}，提交审批期间 SAP 窗口意外关闭，请人工核实该单是否已发 OA")

        # 3) SAP 空闲就绪：先 1× OCR 扫 ALV，若仍 PENDING 再对「消息」列区域做 2× 放大 OCR（防止 9pt 小字漏识「创建流程成功」）
        try:
            img_now, _ = wa.capture_window_pil(hwnd)
            last_main_img = img_now
            alv_crop = img_now.crop((0, int(img_now.height * 0.18), img_now.width, int(img_now.height * 0.88)))
            alv_items = ocr.ocr_image(alv_crop)
            st, detail = ocr.check_oa_submit_message(alv_items)
            if st == "PENDING":
                msg_crop = img_now.crop((
                    int(img_now.width * 0.08),
                    int(img_now.height * 0.22),
                    int(img_now.width * 0.56),
                    int(img_now.height * 0.78),
                ))
                msg_2x = ocr.ocr_image(msg_crop.resize((msg_crop.width * 2, msg_crop.height * 2)))
                st2, det2 = ocr.check_oa_submit_message(msg_2x)
                if st2 != "PENDING":
                    st, detail = st2, det2
                elif det2:
                    detail = det2
            if st == "SUCCESS":
                if archiver:
                    archiver.snap("06c_after_submit_oa_success", img=img_now, note=f"「消息」列确认成功：{detail}")
                _rpa_log(f"提交审批({pick_no})已确认成功（「消息」列：{detail}）", target=target_tag)
                return
            if st == "ERROR":
                if archiver:
                    archiver.snap("06c_after_submit_oa_error", img=img_now, note=f"「消息」列报错：{detail}")
                raise RuntimeError(
                    f"已生成单号 {pick_no}，但提交审批后「消息」列报错：{detail}（请人工核实，切勿重复建单）"
                )
            if detail:
                last_msg_sample = detail

            # 同步检查底部状态栏（2× 放大）
            bar_crop = img_now.crop((0, int(img_now.height * 0.88), img_now.width, img_now.height))
            bar_items = ocr.ocr_image(bar_crop.resize((bar_crop.width * 2, bar_crop.height * 2)))
            bar_st, bar_detail = ocr.check_oa_submit_message(bar_items)
            if bar_st == "SUCCESS":
                if archiver:
                    archiver.snap("06c_after_submit_oa_success", img=img_now, note=f"状态栏确认成功：{bar_detail}")
                _rpa_log(f"提交审批({pick_no})已确认成功（状态栏：{bar_detail}）", target=target_tag)
                return
            if bar_st == "ERROR":
                if archiver:
                    archiver.snap("06c_after_submit_oa_error", img=img_now, note=f"状态栏报错：{bar_detail}")
                raise RuntimeError(
                    f"已生成单号 {pick_no}，但提交审批状态栏报错：{bar_detail}（请人工核实，切勿重复建单）"
                )
        except RuntimeError:
            raise
        except Exception:
            pass

        _sleep_interruptible(1.20)

    if archiver:
        archiver.snap("06c_after_submit_oa_timeout", hwnd=hwnd, img=last_main_img, note=f"超时未检测到「创建流程成功」({last_msg_sample})")
    hint = f"（当前消息区 OCR: {last_msg_sample}）" if last_msg_sample else ""
    raise RuntimeError(
        f"已生成领料单 {pick_no}，但单击「提交审批」后 {int(timeout)} 秒内未在 SAP「消息」列检测到「创建流程成功」提示{hint}，请人工在 SAP 核实，切勿重复建单"
    )


def open_query_screen_fresh(poll_user: str, poll_pwd: str, eff_cfg: dict, target_tag: str = "POLL_PDF") -> int:
    """强杀旧 SAP 并以轮询账号登录，进入「领料单查询」选择屏（供 8000 与 8010 阶段二共享）"""
    tcode = (eff_cfg.get("rpa_tcode") or "ZMMD001").strip()
    hwnd = _login_sap_account(poll_user, poll_pwd, eff_cfg, target_tag=target_tag)
    _goto_tcode(hwnd, tcode, target_tag=target_tag)
    _click_ocr_text(hwnd, "领料单查询", exact=True, timeout=12, step_key="btn_query_pick")
    time.sleep(0.80)

    entered = False
    for _try in range(3):
        _require_sap_responsive(hwnd, "检查领料单查询界面", target_tag=target_tag, timeout=20.0)
        t_q = time.time()
        while time.time() - t_q < 5.5:
            _check_stop()
            img, _ = wa.capture_window_pil(hwnd)
            if ocr.is_query_select_screen(ocr.ocr_image(img)):
                entered = True
                break
            time.sleep(0.40)
        if entered:
            break
        _rpa_log(f"尚未进入领料单查询界面，重新点击「领料单查询」（第 {_try + 1} 次）", target=target_tag, level="ERROR")
        try:
            _click_ocr_text(hwnd, "领料单查询", exact=True, timeout=8, step_key="btn_query_pick")
        except Exception:
            wa.send_keys("{ENTER}")
        time.sleep(0.80)
    if not entered:
        raise RuntimeError("未能进入「领料单查询」界面（当前仍停留在领料功能平台菜单）")
    _rpa_log("已进入「领料单查询」界面，开始逐单核实", target=target_tag)
    return hwnd


def run_create_pick_sap_flow(
    permits: list[dict],
    applicant: dict,
    excel_path: Path,
    eff_cfg: dict,
    target_tag: str = "",
    session: dict | None = None,
    on_step=None,
    on_pick_no=None,
    on_before_create=None,
) -> str:
    """
    主平台(8000) 与 独立助手(8010) 共享的阶段一 SAP 建单核心执行引擎：
    - 同提料人会话复用（session），减少几十批申请时的反复注销重登
    - 每一步界面跳转均做 OCR 状态核实（/nZMMD001 → 生产领料 → 计划外领料）
    - 表单字段填写带回读核验与重试
    - 建单前瞬时异常自动强杀重登重试 1 次（严格红线：一旦触发「创建领料单」或出现业务校验拦截，绝不自动重试防重复建单）
    返回提取到的 L 开头 SAP 领料单号。
    """
    tcode = (eff_cfg.get("rpa_tcode") or "ZMMD001").strip()
    sap_user = (applicant.get("sap_username") or "").strip()
    sap_pwd = applicant.get("sap_password") or ""
    dept_code = (applicant.get("sap_dept_code") or "").strip()
    app_code = (applicant.get("sap_applicant_id") or "").strip()
    real_name = (applicant.get("real_name") or "").strip()
    dept_name = (applicant.get("dept") or "").strip()
    excel_str = str(excel_path)
    excel_name = Path(excel_str).name

    def _emit_step(idx: int, msg: str):
        if on_step:
            on_step(idx, msg)

    # 业务/安全拦截关键字：命中时属于确定性业务问题，禁止自动重试
    non_retryable_marks = (
        "手动中止", "锁屏", "缺少", "账号或密码未配置", "安全拦截",
        "SAP 异常提示", "SAP 创建领料单失败",
    )

    archive_on = bool(eff_cfg.get("rpa_step_archive", True))
    arch = _StepArchiver(
        target_tag=target_tag or (permits[0].get("rpa_batch_id") or permits[0].get("permit_no") or "run"),
        sap_user=sap_user,
        excel_name=excel_name,
        permit_count=len(permits),
        enabled=archive_on,
    )
    _ACTIVE_ARCHIVER_LOCAL.archiver = arch
    if arch.enabled and arch.run_dir:
        _rpa_log(f"本次测试步骤截图存档目录：{arch.run_dir}", target=target_tag)

    try:
        for attempt in range(2):
            creation_attempted = False
            hwnd = 0
            pick_no = ""
            pfx = "" if attempt == 0 else "retry2_"
            try:
                # 1. 登录或复用提料人 SAP 会话
                reusing = bool(session and session.get("username") == sap_user and wa.is_window_alive(session.get("hwnd", 0)))
                _emit_step(1, f"{'复用' if reusing else '注销旧 SAP 并登录'}提料人 ({sap_user})")
                hwnd = _ensure_sap_session(sap_user, sap_pwd, eff_cfg, session=session, target_tag=target_tag)
                arch.snap(f"{pfx}01_after_login", hwnd=hwnd, note=f"{'复用' if reusing else '新登录'} SAP ({sap_user})")

                # 2. /nZMMD001 -> 生产领料 -> 计划外领料 -> F8（每步带界面核验）
                _emit_step(2, f"进入 /{tcode} → 生产领料 → 计划外领料")
                _enter_unplanned_picking_screen(hwnd, tcode, target_tag=target_tag)
                arch.snap(f"{pfx}02_after_enter_screen", hwnd=hwnd, note=f"已进入计划外领料界面 (/{tcode})")

                # 3. 填入申请部门 + 申请人，回车并校验右侧带出人员信息
                _emit_step(3, f"填写申请部门({dept_code})与申请人({app_code})并回车校验")
                _fill_applicant_and_verify(hwnd, dept_code, app_code, real_name, dept_name, target_tag=target_tag)

                # 如有备注，填入抬头备注
                header_remark = (permits[0].get("remark") or "").strip()
                if header_remark:
                    try:
                        _click_ocr_text(hwnd, "抬头备注", exact=True, offset_x=120, timeout=4, max_y_ratio=0.52, step_key="inp_remark")
                        wa.paste_text(header_remark[:40], select_all=True)
                    except Exception:
                        pass
                arch.snap(f"{pfx}03_after_applicant", hwnd=hwnd, note=f"已填部门({dept_code})与申请人({app_code})")

                # 4. 粘贴严格 N 行 Excel 路径 → 校验路径已填入 → 严格单点一次「上载文件」→ 轮询核验 ALV 行数
                _emit_step(4, f"粘贴严格 {len(permits)} 行 Excel 路径并单次点击上载文件")
                sap_codes = [str(p.get("sap_code") or "").strip() for p in permits if p.get("sap_code")]
                img_pre, _ = wa.capture_window_pil(hwnd)
                pre_rows = ocr.count_alv_rows(ocr.ocr_image(img_pre), expected_sap_codes=sap_codes)
                if pre_rows > 0:
                    raise RuntimeError(f"安全拦截：检测到 SAP 明细表已有 {pre_rows} 行数据，已禁止再次点击「上载文件」，防止重复提单")

                path_ok = False
                img_fp = None
                for path_try in range(2):
                    _click_ocr_text(hwnd, "文件路径", exact=False, offset_x=160, timeout=10, max_y_ratio=0.52, step_key="inp_filepath")
                    wa.paste_text(excel_str, select_all=True)
                    time.sleep(0.25)
                    img_fp, _ = wa.capture_window_pil(hwnd)
                    fp_txt = "".join(
                        it["text"].replace(" ", "")
                        for it in ocr.ocr_image(img_fp.crop((0, 0, img_fp.width, int(img_fp.height * 0.45))))
                    )
                    if ".xlsx" in fp_txt.lower() or excel_name[-10:].lower() in fp_txt.lower() or "rpa_excels" in fp_txt.lower() or "cache_excels" in fp_txt.lower():
                        path_ok = True
                        break
                    if path_try == 0:
                        _rpa_log("未在「文件路径」框回读到 .xlsx，重试粘贴路径一次", target=target_tag)
                if not path_ok:
                    _rpa_log("文件路径 OCR 回读未直接命中（可能因路径较长左侧截断），继续单次上载", target=target_tag)
                arch.snap(f"{pfx}04a_after_paste_filepath", hwnd=hwnd, img=img_fp, note=f"已粘贴路径({excel_name})")

                # 严格单点一次「上载文件」（排除「下载模板」「数据检查」，绝不重复点击）
                _click_ocr_text(
                    hwnd, "上载文件", exact=True, timeout=10, max_y_ratio=0.45,
                    step_key="btn_upload", exclude=("下载模板", "下载", "数据检查"),
                )

                # 用 SAP 监控器耐心等待上载完成（大数据量最多等 75 秒：期间自动放行安全弹窗，
                # 仅在 SAP 非挂起且无沙漏时做 ALV OCR 校验，绝不卡死提前进入下一步！）
                upload_state = {"loaded_rows": 0, "alv_items": [], "last_img": None}

                def _check_alv_uploaded():
                    _handle_sap_security_popup(hwnd, target_tag=target_tag)
                    img_alv, _ = wa.capture_window_pil(hwnd)
                    upload_state["last_img"] = img_alv
                    its = ocr.ocr_image(img_alv.crop((0, int(img_alv.height * 0.16), img_alv.width, int(img_alv.height * 0.88))))
                    upload_state["alv_items"] = its
                    err_t = ocr.extract_error_messages(its)
                    if err_t:
                        raise RuntimeError(f"上载文件后检测到 SAP 异常提示：{err_t}")
                    rows_now = ocr.count_alv_rows(its, expected_sap_codes=sap_codes)
                    if rows_now > len(permits):
                        raise RuntimeError(
                            f"安全拦截：本次仅需提报 {len(permits)} 行，但 SAP 明细表出现 {rows_now} 行，已自动中止以防重复提交领料单"
                        )
                    upload_state["loaded_rows"] = rows_now
                    return rows_now > 0

                monitor_sap_until_ready(
                    hwnd,
                    stage=f"上载文件({len(permits)}行)等待SAP加载完成",
                    target_tag=target_tag,
                    min_wait=1.10,
                    quiet_sec=1.00,
                    timeout=75.0,
                    poll=0.55,
                    ready_fn=_check_alv_uploaded,
                    on_tick=lambda _el: _handle_sap_security_popup(hwnd, target_tag=target_tag),
                )
                loaded_rows = upload_state["loaded_rows"]
                alv_items = upload_state["alv_items"]
                arch.snap(f"{pfx}04b_after_upload_loaded", hwnd=hwnd, img=upload_state["last_img"], note=f"上载文件后识别到 {loaded_rows} 行")

                if loaded_rows == 0:
                    raise RuntimeError(
                        f"上载文件后 SAP 明细表未识别到任何物料行（OCR样例: {ocr.ocr_sample(alv_items, 18)}）"
                    )

                # 5. ①全选(严格单点一次) -> ②创建领料单(严格单点一次) -> 抓取 L 单号
                _emit_step(5, "全选明细 → 创建领料单并抓取单号")
                arch.snap(f"{pfx}05a_before_select_all", hwnd=hwnd, note="点击「全选」前")
                _click_select_all_and_verify(hwnd, target_tag=target_tag)
                arch.snap(f"{pfx}05b_after_select_all", hwnd=hwnd, note="点击「全选」后（核查勾选列）")
                # 标记已进入创建领料单动作：先通知主平台持久化 creation_attempted=1，此后绝不自动重试，彻底杜绝重复建单！
                if on_before_create:
                    on_before_create()
                creation_attempted = True
                _click_ocr_text(
                    hwnd, "创建领料单", exact=True, timeout=10, max_y_ratio=0.45,
                    step_key="btn_create_pick", exclude=("提交审批", "数据检查"),
                )
                _rpa_log("已单击「创建领料单」，静默等待 SAP 生成领料单号...", target=target_tag)
                _sleep_interruptible(1.80)
                _require_sap_responsive(hwnd, "创建领料单后等待 SAP 响应", target_tag=target_tag, timeout=35.0)

                popup_win = None
                popup_titles_seen: list[str] = []
                main_items = []
                mimg_fast = None
                pop_priority = ("凭证行", "显示邮件", "消息", "信息", "提示", "警告", "错误", "领料单", "创建")
                t_pop = time.time()
                while time.time() - t_pop < 16.0:
                    _check_stop()
                    other_saps = [
                        w for w in wa.sap_windows(min_w=100, min_h=60, include_minimized=False)
                        if w.hwnd != hwnd and "sap logon" not in (w.title or "").lower()
                    ]
                    if other_saps:
                        popup_titles_seen = [w.title or "(无标题)" for w in other_saps]
                        popup_win = next(
                            (w for w in other_saps if any(k in (w.title or "") for k in pop_priority)),
                            other_saps[0],
                        )
                        break
                    if wa.is_wait_cursor_active() or wa.is_window_hung(hwnd, timeout_ms=1000):
                        _sleep_interruptible(0.80)
                        continue
                    # 无弹窗直接回填到主表「领料单号」列时立即识别并缓冲 0.8s，避免干等 16 秒
                    try:
                        mimg_fast, _ = wa.capture_window_pil(hwnd)
                        alv_fast = ocr.ocr_image(
                            mimg_fast.crop((0, int(mimg_fast.height * 0.18), mimg_fast.width, int(mimg_fast.height * 0.88)))
                        )
                        fast_no = ocr.extract_pick_no_from_alv(alv_fast)
                        if fast_no:
                            pick_no = fast_no
                            main_items = alv_fast
                            _rpa_log(f"已从主表「领料单号」列直接识别到新单号 {pick_no}", target=target_tag)
                            _sleep_interruptible(0.80)
                            break
                    except Exception:
                        pass
                    _sleep_interruptible(0.80)

                if popup_win:
                    _rpa_log(f"检测到创建领料单弹窗「{popup_win.title or '(无标题)'}」", target=target_tag)
                    wa.focus_window(popup_win.hwnd)
                    _sleep_interruptible(0.35)
                    pimg, _ = wa.capture_window_pil(popup_win.hwnd)
                    arch.snap(f"{pfx}05c_create_pick_popup", img=pimg, note=f"创建领料单弹窗「{popup_win.title or ''}」")
                    pitems = ocr.ocr_image(pimg)
                    pick_no = ocr.extract_pick_no(pitems)
                    if not pick_no:
                        try:
                            pitems_2x = ocr.ocr_image(pimg.resize((pimg.width * 2, pimg.height * 2)))
                            pick_no = ocr.extract_pick_no(pitems_2x)
                            if not pitems and pitems_2x:
                                pitems = pitems_2x
                        except Exception:
                            pass
                    if not pick_no:
                        err_p = ocr.extract_error_messages(pitems)
                        pop_sample = ocr.ocr_sample(pitems, 12)
                        if err_p:
                            _close_sap_modal_window(popup_win.hwnd, target_tag=target_tag)
                            raise RuntimeError(f"SAP 创建领料单失败：{err_p}")
                        _rpa_log(f"弹窗「{popup_win.title or ''}」未提取到单号（内容: {pop_sample or '空'}），关闭后从主表读取", target=target_tag)
                    _close_sap_modal_window(popup_win.hwnd, target_tag=target_tag)
                    wa.focus_window(hwnd)
                    _sleep_interruptible(0.60)

                bar_txt = ""
                if not pick_no:
                    wa.focus_window(hwnd)
                    mimg, _ = wa.capture_window_pil(hwnd)
                    mimg_fast = mimg
                    main_items = ocr.ocr_image(mimg)
                    pick_no = ocr.extract_pick_no(main_items)
                    if not pick_no:
                        try:
                            bar_crop = mimg.crop((0, int(mimg.height * 0.88), mimg.width, mimg.height))
                            bar_2x = bar_crop.resize((bar_crop.width * 2, bar_crop.height * 2))
                            bar_items = ocr.ocr_image(bar_2x)
                            pick_no = ocr.extract_pick_no(bar_items)
                            bar_txt = " ".join(it["text"] for it in bar_items).strip()
                        except Exception:
                            pass
                arch.snap(f"{pfx}05d_after_create_pick_main", hwnd=hwnd, img=mimg_fast, note=f"创建领料单后主界面 (pick_no={pick_no or '未识别'})")
                if not pick_no:
                    err_m = ocr.extract_error_messages(main_items)
                    hint_parts = []
                    if bar_txt:
                        hint_parts.append(f"状态栏: {bar_txt[:80]}")
                    if err_m:
                        hint_parts.append(f"界面提示: {err_m[:80]}")
                    if popup_titles_seen:
                        hint_parts.append(f"弹窗: {','.join(popup_titles_seen[:3])}")
                    hint = f"（{' | '.join(hint_parts)}）" if hint_parts else ""
                    raise RuntimeError(f"创建领料单后未识别到 L 开头领料单号{hint}，请人工在 SAP 核实")

                if on_pick_no:
                    on_pick_no(pick_no)

                # 6. 直接单击「提交审批」（不再重复全选或做多余操作），严格校验「消息」列出现「创建流程成功」
                _emit_step(6, f"已获取单号 {pick_no}，直接单击提交审批并校验「创建流程成功」")
                _submit_oa_and_verify(hwnd, pick_no, target_tag=target_tag, archiver=arch)

                _emit_step(7, f"已提交审批({pick_no})，SAP「消息」列确认创建流程成功")
                arch.finish("SUCCESS", pick_no=pick_no)
                return pick_no

            except Exception as e:
                err_s = str(e)
                arch.snap(f"{pfx}99_on_error", hwnd=hwnd, note=f"异常现场：{err_s[:120]}")
                # 任何异常均使当前会话失效，防止脏状态/卡死窗口传染下一批
                bad_hwnd = int((session or {}).get("hwnd") or 0)
                if session is not None:
                    session["username"] = ""
                    session["hwnd"] = 0
                    session["reuse_count"] = 0
                # 若窗口已卡死无响应，立即强杀 SAP 清理现场，避免拖累后续批次
                if "无响应" in err_s or "卡死" in err_s or (bad_hwnd and wa.IS_WINDOWS and wa.is_window_hung(bad_hwnd, timeout_ms=1000)):
                    try:
                        wa.force_close_sap()
                    except Exception:
                        pass
                can_retry = (
                    attempt == 0
                    and not creation_attempted
                    and not _STOP_EVENT.is_set()
                    and not any(mk in err_s for mk in non_retryable_marks)
                )
                if can_retry:
                    _rpa_log(
                        f"建单前发生瞬时异常（{err_s[:100]}），尚未创建 SAP 单据，正在自动重启 SAP 安全重试本批（第 2/2 次）",
                        target=target_tag, level="ERROR",
                    )
                    try:
                        wa.force_close_sap()
                    except Exception:
                        pass
                    time.sleep(0.8)
                    continue
                arch.finish("FAILED", pick_no=pick_no, error=err_s)
                raise
        arch.finish("FAILED", error="建单执行异常结束")
        raise RuntimeError("建单执行异常结束")
    finally:
        _ACTIVE_ARCHIVER_LOCAL.archiver = None


def execute_create_pick_batch(permit_nos: list[str], task_id: str = "", session: dict | None = None) -> dict:
    """
    阶段一：执行单条或同批多条放行单的 SAP 计划外领料单创建 + 提交审批。
    返回 {"ok": bool, "sap_pick_no": str, "error": str, "excel_path": str}
    """
    cfg = load_config()
    tcode = (cfg.get("rpa_tcode") or "ZMMD001").strip()

    with db_read() as conn:
        placeholders = ",".join("?" for _ in permit_nos)
        permits = [
            dict(r) for r in conn.execute(
                f"SELECT * FROM issue_permit WHERE permit_no IN ({placeholders}) ORDER BY created_at ASC",
                permit_nos,
            ).fetchall()
        ]
        if not permits:
            return {"ok": False, "sap_pick_no": "", "error": "放行单不存在", "excel_path": ""}
        applicant_id = permits[0]["applicant_id"]
        user = conn.execute("SELECT * FROM sys_user WHERE id = ?", (applicant_id,)).fetchone()
        if not user:
            return {"ok": False, "sap_pick_no": "", "error": "提料人账号不存在", "excel_path": ""}
        user = dict(user)

    # 校验提料人必备绑定字段：正式系统严格要求个人绑定 SAP 账号密码；
    # 仅在显式开启测试开关 rpa_test_allow_default_sap_login=True 时允许临时回落至管理员 SAP 账号做联调测试
    sap_user = (user.get("sap_username") or "").strip()
    sap_pwd = decrypt_sap_password(user.get("sap_password_enc") or "")
    if (not sap_user or not sap_pwd) and bool(cfg.get("rpa_test_allow_default_sap_login", False)):
        sap_user = (cfg.get("rpa_poll_sap_username") or "").strip()
        sap_pwd = decrypt_sap_password(cfg.get("rpa_poll_sap_password_enc") or "")
        if not sap_user or not sap_pwd:
            with db_read() as conn:
                adm = conn.execute(
                    "SELECT sap_username, sap_password_enc FROM sys_user "
                    "WHERE role IN ('ENGINEER_ADMIN','ADMIN') AND sap_username != '' AND sap_password_enc != '' "
                    "ORDER BY id ASC LIMIT 1"
                ).fetchone()
                if adm:
                    sap_user = (adm["sap_username"] or "").strip()
                    sap_pwd = decrypt_sap_password(adm["sap_password_enc"] or "")
    dept_code = (user.get("sap_dept_code") or "").strip()
    app_code = (user.get("sap_applicant_id") or "").strip()

    missing = []
    if not sap_user or not sap_pwd:
        missing.append("SAP账号/密码")
    if not dept_code:
        missing.append("申请部门代码")
    if not app_code:
        missing.append("人员ID(SAP申请人代码)")
    if missing:
        err = f"提料人「{user.get('real_name')}」缺少必要绑定字段：{'、'.join(missing)}，请先在「账号权限」导入人员清单并完善绑定"
        _mark_batch_failed(permit_nos, task_id, err)
        return {"ok": False, "sap_pick_no": "", "error": err, "excel_path": ""}

    # 1. 生成严格 N 行无空行的上传 Excel
    excel_path = generate_unplanned_picking_excel(permits)
    excel_str = str(excel_path)
    ts = now_str()
    with db_write() as conn:
        for pno in permit_nos:
            conn.execute(
                "UPDATE issue_permit SET status='RUNNING', sap_approval_status='提单中', sap_error_msg='', updated_at=? WHERE permit_no=?",
                (ts, pno),
            )
        if task_id or permit_nos:
            ph = ",".join("?" * len(permit_nos))
            if permit_nos:
                conn.execute(
                    f"UPDATE sap_rpa_queue SET status='RUNNING', excel_path=?, updated_at=? WHERE task_id=? OR permit_no IN ({ph})",
                    [excel_str, ts, task_id, *permit_nos],
                )
            else:
                conn.execute(
                    "UPDATE sap_rpa_queue SET status='RUNNING', excel_path=?, updated_at=? WHERE task_id=?",
                    (excel_str, ts, task_id),
                )

    def _on_pick_no(pick_no: str):
        ts2 = now_str()
        with db_write() as conn:
            for pno in permit_nos:
                conn.execute(
                    "UPDATE issue_permit SET sap_pick_no=?, sap_doc_no=?, sap_approval_status='已建单待提审', updated_at=? WHERE permit_no=?",
                    (pick_no, pick_no, ts2, pno),
                )
            if task_id or permit_nos:
                ph = ",".join("?" * len(permit_nos))
                if permit_nos:
                    conn.execute(
                        f"UPDATE sap_rpa_queue SET sap_pick_no=?, sap_doc_no=?, updated_at=? WHERE task_id=? OR permit_no IN ({ph})",
                        [pick_no, pick_no, ts2, task_id, *permit_nos],
                    )
                else:
                    conn.execute(
                        "UPDATE sap_rpa_queue SET sap_pick_no=?, sap_doc_no=?, updated_at=? WHERE task_id=?",
                        (pick_no, pick_no, ts2, task_id),
                    )

    try:
        applicant_info = {
            "real_name": user.get("real_name", ""),
            "dept": user.get("dept", ""),
            "sap_username": sap_user,
            "sap_password": sap_pwd,
            "sap_dept_code": dept_code,
            "sap_applicant_id": app_code,
        }
        pick_no = run_create_pick_sap_flow(
            permits=permits,
            applicant=applicant_info,
            excel_path=excel_path,
            eff_cfg={**cfg, "rpa_tcode": tcode},
            target_tag=",".join(permit_nos[:2]),
            session=session,
            on_step=lambda idx, msg: _set_step(task_id, permit_nos, idx, 7, msg),
            on_pick_no=_on_pick_no,
        )

        # 标记本阶段完成，审批状态置为「准备中」，等待阶段二轮询
        ts3 = now_str()
        with db_write() as conn:
            for pno in permit_nos:
                conn.execute(
                    "UPDATE issue_permit SET status='QUEUED', sap_approval_status='准备中', sap_error_msg='', updated_at=? WHERE permit_no=?",
                    (ts3, pno),
                )
            if task_id or permit_nos:
                ph = ",".join("?" * len(permit_nos))
                if permit_nos:
                    conn.execute(
                        f"UPDATE sap_rpa_queue SET status='WAIT_APPROVAL', approval_status='准备中', updated_at=? WHERE task_id=? OR permit_no IN ({ph})",
                        [ts3, task_id, *permit_nos],
                    )
                else:
                    conn.execute(
                        "UPDATE sap_rpa_queue SET status='WAIT_APPROVAL', approval_status='准备中', updated_at=? WHERE task_id=?",
                        (ts3, task_id),
                    )
        return {"ok": True, "sap_pick_no": pick_no, "error": "", "excel_path": excel_str}

    except Exception as e:
        err = str(e)
        _rpa_log(f"建单失败: {err}", target=",".join(permit_nos[:2]), level="ERROR")
        _save_debug_screenshot(task_id)
        logger.exception("Stage 1 CREATE_PICK failed: %s", err)
        _mark_batch_failed(permit_nos, task_id, err)
        return {"ok": False, "sap_pick_no": "", "error": err, "excel_path": excel_str}


def _mark_batch_failed(permit_nos: list[str], task_id: str, err: str):
    ts = now_str()
    with db_write() as conn:
        for pno in permit_nos:
            conn.execute(
                "UPDATE issue_permit SET sap_approval_status='失败', sap_error_msg=?, updated_at=? WHERE permit_no=?",
                (err[:500], ts, pno),
            )
        if task_id or permit_nos:
            ph = ",".join("?" * len(permit_nos))
            if permit_nos:
                conn.execute(
                    f"UPDATE sap_rpa_queue SET status='FAILED', error_msg=?, retry_count=retry_count+1, updated_at=? WHERE task_id=? OR permit_no IN ({ph})",
                    [err[:500], ts, task_id, *permit_nos],
                )
            else:
                conn.execute(
                    "UPDATE sap_rpa_queue SET status='FAILED', error_msg=?, retry_count=retry_count+1, updated_at=? WHERE task_id=?",
                    (err[:500], ts, task_id),
                )


def execute_poll_approval_and_pdf() -> dict:
    """
    阶段二：使用管理员/公共 SAP 账号单次登录，批量轮询所有待审批领料单：
    - 识别「批准」→ 全选 → 打印 → LOCL 打印 → Microsoft Print to PDF → 保存 PDF 并回写 PMCS
    - 识别「准备中」→ 回写「准备中」供设计师查看
    - 识别「拒绝」→ 回写「拒绝」并停止后续轮询
    """
    cfg = load_config()
    tcode = (cfg.get("rpa_tcode") or "ZMMD001").strip()

    with db_read() as conn:
        pending_rows = conn.execute(
            """
            SELECT DISTINCT sap_pick_no, MAX(plant) AS plant
            FROM issue_permit
            WHERE sap_pick_no != ''
              AND sap_pdf_path = ''
              AND status NOT IN ('CANCELLED', 'EXPIRED')
              AND sap_approval_status IN ('', '已提审', '已建单待提审', '准备中', '待打印PDF', '已批准·PDF待补', '查询失败·待重试', '批准')
            GROUP BY sap_pick_no
            ORDER BY MAX(updated_at) ASC
            """
        ).fetchall()
        pending = [dict(r) for r in pending_rows]

    if not pending:
        return {"ok": True, "checked": 0, "approved_pdfs": 0, "pending": 0, "rejected": 0, "details": []}

    # 获取轮询用公共/管理员 SAP 账号
    poll_user = (cfg.get("rpa_poll_sap_username") or "").strip()
    poll_pwd = decrypt_sap_password(cfg.get("rpa_poll_sap_password_enc") or "")
    if not poll_user or not poll_pwd:
        with db_read() as conn:
            adm = conn.execute(
                "SELECT sap_username, sap_password_enc FROM sys_user WHERE role IN ('ENGINEER_ADMIN','ADMIN') AND sap_username != '' AND sap_password_enc != '' LIMIT 1"
            ).fetchone()
            if adm:
                poll_user = adm["sap_username"]
                poll_pwd = decrypt_sap_password(adm["sap_password_enc"])
    if not poll_user or not poll_pwd:
        return {"ok": False, "error": "未配置阶段二轮询用管理员/公共 SAP 账号密码（请在「备份与设置 -> SAP 自动领料配置」填写）"}

    max_reuse = max(1, int(cfg.get("rpa_sap_restart_every") or MAX_SAP_SESSION_REUSE))
    hwnd = open_query_screen_fresh(poll_user, poll_pwd, {**cfg, "rpa_tcode": tcode}, target_tag="POLL_PDF")
    window_ops = 0

    summary = {"ok": True, "checked": 0, "approved_pdfs": 0, "pending": 0, "rejected": 0, "details": []}

    for item in pending:
        _check_stop()
        pick_no = item["sap_pick_no"]
        plant = (item.get("plant") or "3300").strip()
        # 每连续轮询 10 单或检测到 SAP 窗口卡顿/失效，强制重启全新 SAP 窗口防卡死
        if window_ops >= max_reuse or not wa.is_window_alive(hwnd) or not wa.is_window_responsive(hwnd, timeout_ms=2000):
            reason = f"已连续查询 {window_ops} 次达到防卡顿重启上限" if window_ops >= max_reuse else "SAP 窗口无响应或已关闭"
            _rpa_log(f"阶段二轮询触发自动重启 SAP（{reason}），正在重开全新窗口", target=pick_no)
            hwnd = open_query_screen_fresh(poll_user, poll_pwd, {**cfg, "rpa_tcode": tcode}, target_tag="POLL_PDF")
            window_ops = 0
        window_ops += 1
        summary["checked"] += 1
        try:
            _require_sap_responsive(hwnd, f"查询领料单({pick_no})前检查", target_tag=pick_no, timeout=20.0)
            wa.focus_window(hwnd)
            # 1. 填领料单号（多候选偏移+回读校验，与独立助手一致）
            ok_pick = _fill_field_by_label(
                hwnd, "领料单号", pick_no, step_key="inp_q_pick_no",
                offsets=(250, 200, 280, 160, 110), max_y_ratio=0.95,
            )
            if not ok_pick:
                raise RuntimeError("领料单号未能填入 SAP 查询条件，已中止本单以免误查")

            # 2. 清空「创建日期」起止两框（已确认填精确单号后可直接清空，避免跨天漏查）
            try:
                _click_ocr_text(hwnd, "创建日期", exact=False, offset_x=250, timeout=6,
                                max_y_ratio=0.95, step_key="inp_q_date_from", avoid_superstring=True)
                wa.clear_field()
                wa.send_keys("{TAB}")
                time.sleep(0.15)
                wa.clear_field()
                wa.send_keys("{DELETE}")
            except Exception as e:
                _rpa_log(f"清空创建日期未完全成功({e})，继续执行", target=pick_no)

            # 3. 填工厂（3300）
            try:
                _fill_field_by_label(
                    hwnd, "工厂", plant, step_key="inp_q_plant",
                    offsets=(250, 200, 280, 160, 110), max_y_ratio=0.95,
                )
            except Exception as e:
                _rpa_log(f"填写工厂异常({e})，继续查询", target=pick_no)

            # 4. 点击「执行(F8)」并用 SAP 监控器完整等待大数据量查询返回（绝不提前重按或二次点明细）
            execute_query_and_wait(hwnd, pick_no, target_tag=pick_no, timeout=75.0)

            # 5. RapidOCR 识别审批状态（批准 / 准备中 / 拒绝）
            #    必须等查询结果真正渲染出来再判定，避免结果未出就误判为「批准」提前打印
            img_res = None
            res_items = []
            appr_status = "未知"
            for _try in range(18):
                _check_stop()
                img_res, _ = wa.capture_window_pil(hwnd)
                res_items = ocr.ocr_image(img_res.crop((0, 120, img_res.width, min(700, img_res.height))))
                appr_status = ocr.extract_approval_status(res_items)
                if appr_status in ("批准", "拒绝", "准备中"):
                    break
                time.sleep(0.45)
            ts = now_str()
            _rpa_log(f"领料单 {pick_no} 审批状态：{appr_status}", target=pick_no)

            if appr_status == "批准":
                # 必须点「全选」勾选全部行并等待 SAP 完成响应后再点「打印」
                select_all_query_result_and_wait(hwnd, target_tag=pick_no, timeout=45.0)
                _click_ocr_text(hwnd, "打印", exact=True, timeout=10, max_y_ratio=0.25, step_key="btn_q_print", exclude=("打印预览", "打印次数"))
                monitor_sap_until_ready(
                    hwnd,
                    stage=f"点击打印({pick_no})后等待弹窗",
                    target_tag=pick_no,
                    min_wait=0.85,
                    quiet_sec=1.20,
                    timeout=45.0,
                    stop_on_popup=True,
                )

                pdf_file = (PDF_DIR / f"{pick_no}.pdf").resolve()
                PDF_DIR.mkdir(parents=True, exist_ok=True)
                if pdf_file.exists():
                    try:
                        pdf_file.unlink()
                    except Exception:
                        pass

                # 统一弹窗状态机（兼容「打印确认」在任意时机弹出，排除「打印预览」误点）
                handled_sap_prt: set[int] = set()
                handled_win_prt: set[int] = set()
                save_done = False
                dl_end = time.time() + 90.0
                while time.time() < dl_end:
                    _check_stop()
                    cur_wins = [w for w in wa.windows() if w.hwnd != hwnd]
                    cf = next((w for w in cur_wins if "打印确认" in (w.title or "")), None)
                    if cf:
                        _close_sap_modal_window(cf.hwnd, target_tag=pick_no)
                        time.sleep(0.45)
                        continue
                    sw = next((w for w in cur_wins if any(k in (w.title or "") for k in SAVE_TITLES)), None)
                    if sw:
                        wa.focus_window(sw.hwnd)
                        time.sleep(0.4)
                        # 先切目录再填纯文件名保存
                        wa.paste_text(str(pdf_file.parent), select_all=True)
                        time.sleep(0.2)
                        wa.send_keys("{ENTER}")
                        time.sleep(0.5)
                        wa.paste_text(pdf_file.name, select_all=True)
                        time.sleep(0.25)
                        wa.send_keys("{ENTER}")
                        save_done = True
                        break
                    acted = False
                    for w in cur_wins:
                        t = (w.title or "").strip()
                        if not ("打印" in t or t == "Print") or "确认" in t or any(k in t for k in SAVE_TITLES):
                            continue
                        if w.hwnd not in handled_sap_prt and (w.proc in wa.SAP_PROCS or t.startswith("打印:")):
                            wa.focus_window(w.hwnd)
                            wa.wait_still(w.hwnd, stable_sec=0.35, timeout=6)
                            try:
                                _click_ocr_text(w.hwnd, "打印", exact=True, min_y=200, timeout=5, exclude=("打印预览", "预览"))
                            except Exception:
                                wa.send_keys("{ENTER}")
                            handled_sap_prt.add(w.hwnd)
                            time.sleep(1.0)
                            acted = True
                            break
                        if w.hwnd not in handled_win_prt and w.title in PRINT_WIN_TITLES:
                            wa.focus_window(w.hwnd)
                            time.sleep(0.3)
                            wa.send_keys("{ENTER}")
                            handled_win_prt.add(w.hwnd)
                            time.sleep(0.9)
                            acted = True
                            break
                    if not acted:
                        time.sleep(0.35)

                if not save_done:
                    _rpa_log("未检测到 Windows PDF 另存为对话框，继续检查文件是否已落盘", target=pick_no, level="ERROR")

                # 等待 PDF 落盘校验（并验证 %PDF 文件头）
                ok_pdf = False
                for _ in range(40):
                    late_cf = next((w for w in wa.windows() if w.hwnd != hwnd and "打印确认" in (w.title or "")), None)
                    if late_cf:
                        _close_sap_modal_window(late_cf.hwnd, target_tag=pick_no)
                    if pdf_file.exists() and pdf_file.stat().st_size > 1024:
                        try:
                            if pdf_file.read_bytes()[:8].startswith(b"%PDF"):
                                ok_pdf = True
                                break
                        except Exception:
                            pass
                    time.sleep(0.5)

                rel_pdf = f"pdfs/{pick_no}.pdf"
                if not ok_pdf:
                    # SAP 审批确认为「批准」，但 PDF 未能生成：不能谎报为「批准」，
                    # 否则设计师会看到"已批准"却点不开 PDF。单独标记为待补。
                    with db_write() as conn:
                        conn.execute(
                            "UPDATE issue_permit SET sap_approval_status='已批准·PDF待补', sap_error_msg=?, updated_at=? WHERE sap_pick_no=?",
                            (f"PDF 未生成或大小异常: {pick_no}.pdf", ts, pick_no),
                        )
                        conn.execute(
                            "UPDATE sap_rpa_queue SET approval_status='已批准·PDF待补', step_msg='审批已批准，但 PDF 未生成，待补', updated_at=? WHERE sap_pick_no=?",
                            (ts, pick_no),
                        )
                    summary["details"].append({"sap_pick_no": pick_no, "status": "已批准·PDF待补"})
                    _rpa_log(f"领料单 {pick_no} 已批准但 PDF 未生成，标记为待补", target=pick_no, level="ERROR")
                else:
                    with db_write() as conn:
                        conn.execute(
                            """
                            UPDATE issue_permit
                            SET sap_approval_status='批准', sap_pdf_path=?, sap_pdf_synced_at=?, sap_error_msg='', updated_at=?
                            WHERE sap_pick_no=?
                            """,
                            (rel_pdf, ts, ts, pick_no),
                        )
                        conn.execute(
                            """
                            UPDATE sap_rpa_queue
                            SET status='SUCCESS', approval_status='批准', pdf_path=?, finished_at=?, updated_at=?
                            WHERE sap_pick_no=?
                            """,
                            (rel_pdf, ts, ts, pick_no),
                        )
                    summary["approved_pdfs"] += 1
                    summary["details"].append({"sap_pick_no": pick_no, "status": "批准", "pdf": rel_pdf})

            elif appr_status == "拒绝":
                with db_write() as conn:
                    conn.execute(
                        "UPDATE issue_permit SET sap_approval_status='拒绝', updated_at=? WHERE sap_pick_no=?",
                        (ts, pick_no),
                    )
                    conn.execute(
                        "UPDATE sap_rpa_queue SET status='REJECTED', approval_status='拒绝', finished_at=?, updated_at=? WHERE sap_pick_no=?",
                        (ts, ts, pick_no),
                    )
                summary["rejected"] += 1
                summary["details"].append({"sap_pick_no": pick_no, "status": "拒绝"})

            elif appr_status == "准备中":
                with db_write() as conn:
                    conn.execute(
                        "UPDATE issue_permit SET sap_approval_status='准备中', sap_error_msg='', updated_at=? WHERE sap_pick_no=?",
                        (ts, pick_no),
                    )
                    conn.execute(
                        "UPDATE sap_rpa_queue SET approval_status='准备中', step_msg='SAP 审批状态：准备中', updated_at=? WHERE sap_pick_no=?",
                        (ts, pick_no),
                    )
                summary["pending"] += 1
                summary["details"].append({"sap_pick_no": pick_no, "status": "准备中"})

            else:
                # 「未知」= 本轮没查到结果或状态读不出来。绝不能伪装成「准备中」，
                # 否则设计师无法区分"OA 正在审批"与"查询失败"。
                with db_write() as conn:
                    conn.execute(
                        "UPDATE issue_permit SET sap_approval_status='查询失败·待重试', sap_error_msg=?, updated_at=? WHERE sap_pick_no=?",
                        ("本轮未能识别到 SAP 审批状态（查询结果未出或 OCR 未识别），下轮自动重试", ts, pick_no),
                    )
                    conn.execute(
                        "UPDATE sap_rpa_queue SET approval_status='查询失败·待重试', step_msg='未能识别审批状态，下轮重试', updated_at=? WHERE sap_pick_no=?",
                        (ts, pick_no),
                    )
                summary["details"].append({"sap_pick_no": pick_no, "status": "查询失败·待重试"})
                _rpa_log(f"领料单 {pick_no} 本轮未识别到审批状态，标记为待重试", target=pick_no, level="ERROR")

            # 返回领料单查询条件页继续下一单
            wa.focus_window(hwnd)
            wa.send_keys("{F3}")
            time.sleep(0.80)
            wa.wait_still(hwnd, stable_sec=0.65, timeout=10)

        except Exception as e:
            logger.exception("Stage 2 poll failed for %s: %s", pick_no, e)
            summary["details"].append({"sap_pick_no": pick_no, "status": "异常", "error": str(e)})
            try:
                wa.focus_window(hwnd)
                wa.send_keys("{F3}")
                time.sleep(0.5)
            except Exception:
                pass

    return summary


def run_pending_create_queue_once() -> dict:
    """拉取所有 QUEUED 状态的建单任务，按 batch_id 分组顺序执行阶段一"""
    if not _RPA_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "SAP RPA 引擎正在执行其他任务，请稍候"}
    if not acquire_engine_lock(wait_sec=0):
        _RPA_LOCK.release()
        return {"ok": False, "error": "独立 SAP 自动领料助手正在驱动 SAP，请先在其界面停止后再执行"}
    hud_win = None
    try:
        _STOP_EVENT.clear()
        _RPA_STATUS.update({"running": True, "current_stage": "CREATE_PICK", "last_run_at": now_str()})
        _set_hud("run", "PMCS 自动领料队列", "正在启动阶段一自动建单...")
        hud_win = hud.FloatingHUD(lambda: (_HUD_STATE["kind"], _HUD_STATE["title"], _HUD_STATE["detail"]), on_stop=request_stop_rpa).start()
        with db_read() as conn:
            rows = conn.execute(
                "SELECT * FROM sap_rpa_queue WHERE status IN ('QUEUED', 'PENDING') AND (task_type='CREATE_PICK' OR task_type IS NULL OR task_type='') ORDER BY id ASC"
            ).fetchall()
            tasks = [dict(r) for r in rows]

        if not tasks:
            _RPA_STATUS.update({"running": False, "current_stage": "", "last_result": "无待提单队列"})
            return {"ok": True, "processed": 0, "results": []}

        # 1个流程单（batch_id）展开其下挂的所有物料行，合并为一张 N 行模板一次上传
        groups = []
        seen_batch = set()
        with db_read() as conn:
            for t in tasks:
                bid = (t.get("batch_id") or "").strip()
                if bid:
                    if bid in seen_batch:
                        continue
                    seen_batch.add(bid)
                    pnos = [r["permit_no"] for r in conn.execute(
                        "SELECT permit_no FROM issue_permit WHERE rpa_batch_id = ? ORDER BY rowid ASC", (bid,)
                    ).fetchall()]
                    if not pnos:
                        pnos = [t["permit_no"]]
                else:
                    pnos = [t["permit_no"]]
                # 读取提料人 SAP 用户名用于按提料人连续归组，复用会话减少几十批反复登录
                u_row = conn.execute(
                    "SELECT u.sap_username FROM issue_permit p JOIN sys_user u ON u.id = p.applicant_id WHERE p.permit_no = ? LIMIT 1",
                    (pnos[0],),
                ).fetchone()
                sap_u = (u_row["sap_username"] or "").strip() if u_row else ""
                groups.append({"task_id": t["task_id"], "permit_nos": pnos, "sap_username": sap_u})

        groups = group_batches_by_applicant(groups, lambda g: g.get("sap_username", ""))
        minimized_wins = wa.minimize_helper_windows()
        session: dict = {"username": "", "hwnd": 0}
        results = []
        try:
            for g in groups:
                if _STOP_EVENT.is_set():
                    break
                _RPA_STATUS["current_target"] = ",".join(g["permit_nos"])
                res = execute_create_pick_batch(g["permit_nos"], task_id=g["task_id"], session=session)
                results.append({"permit_nos": g["permit_nos"], **res})
        finally:
            wa.restore_windows(minimized_wins)

        _RPA_STATUS.update({"running": False, "current_stage": "", "current_target": "", "last_result": f"已处理 {len(results)} 批建单任务"})
        return {"ok": True, "processed": len(results), "results": results}
    finally:
        if hud_win:
            hud_win.stop()
        _RPA_STATUS["running"] = False
        _RPA_STATUS["current_step"] = ""
        release_engine_lock()
        _RPA_LOCK.release()


def run_poll_pdf_once() -> dict:
    """带锁执行一次阶段二（批量核实审批状态 + 拉取已批准 PDF）"""
    if not _RPA_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "SAP RPA 引擎正在执行其他任务，请稍候"}
    if not acquire_engine_lock(wait_sec=0):
        _RPA_LOCK.release()
        return {"ok": False, "error": "独立 SAP 自动领料助手正在驱动 SAP，请先在其界面停止后再执行"}
    hud_win = None
    try:
        _STOP_EVENT.clear()
        _RPA_STATUS.update({"running": True, "current_stage": "POLL_PDF", "current_target": "批量轮询审批", "last_run_at": now_str()})
        _set_hud("run", "PMCS 审批轮询与PDF", "正在核实审批状态并拉取 PDF...")
        hud_win = hud.FloatingHUD(lambda: (_HUD_STATE["kind"], _HUD_STATE["title"], _HUD_STATE["detail"]), on_stop=request_stop_rpa).start()
        minimized_wins = wa.minimize_helper_windows()
        try:
            res = execute_poll_approval_and_pdf()
        finally:
            wa.restore_windows(minimized_wins)
        _RPA_STATUS.update({"running": False, "current_stage": "", "current_target": "", "last_result": f"已查 {res.get('checked', 0)} 单，拉取 PDF {res.get('approved_pdfs', 0)} 份"})
        return res
    finally:
        if hud_win:
            hud_win.stop()
        _RPA_STATUS["running"] = False
        _RPA_STATUS["current_step"] = ""
        release_engine_lock()
        _RPA_LOCK.release()


def run_fetch_single_pdf_once(pick_no: str, plant: str = "3300", on_status=None) -> dict:
    """
    按指定 SAP 领料单号（支持历史领料单/未过账卡单/已有单号流程单）一键调用 SAP 导出领料单 PDF。
    供未启用独立助手(8010)时主平台(8000)本地直接执行。
    """
    pick_no = (pick_no or "").strip()
    plant = (plant or "3300").strip() or "3300"

    def _notify(status: str, msg: str = "", err: str = ""):
        if on_status:
            try:
                on_status(status, msg, err)
            except Exception:
                pass

    if not pick_no:
        return {"ok": False, "error": "领料单号为空"}
    if not _RPA_LOCK.acquire(blocking=False):
        err = "SAP RPA 引擎正在执行其他任务，请稍候重试"
        _notify("FAILED", err, err)
        return {"ok": False, "error": err}
    if not acquire_engine_lock(wait_sec=0):
        _RPA_LOCK.release()
        err = "独立 SAP 自动领料助手正在驱动 SAP，请等待当前任务结束"
        _notify("FAILED", err, err)
        return {"ok": False, "error": err}

    hud_win = None
    minimized_wins: list[int] = []
    try:
        _STOP_EVENT.clear()
        cfg = load_config()
        tcode = (cfg.get("rpa_tcode") or "ZMMD001").strip()
        poll_user = (cfg.get("rpa_poll_sap_username") or "").strip()
        poll_pwd = decrypt_sap_password(cfg.get("rpa_poll_sap_password_enc") or "")
        if not poll_user or not poll_pwd:
            with db_read() as conn:
                adm = conn.execute(
                    "SELECT sap_username, sap_password_enc FROM sys_user WHERE role IN ('ENGINEER_ADMIN','ADMIN') AND sap_username != '' AND sap_password_enc != '' LIMIT 1"
                ).fetchone()
                if adm:
                    poll_user = adm["sap_username"]
                    poll_pwd = decrypt_sap_password(adm["sap_password_enc"])
        if not poll_user or not poll_pwd:
            raise RuntimeError("未配置用于查询领料单的管理员/公共 SAP 账号密码")

        _RPA_STATUS.update({"running": True, "current_stage": "FETCH_PDF", "current_target": pick_no, "last_run_at": now_str()})
        _set_hud("run", f"导出领料单 ({pick_no})", "正在登录 SAP 并进入领料单查询...")
        _notify("RUNNING", f"正在登录 SAP 查询领料单 {pick_no}...")
        hud_win = hud.FloatingHUD(lambda: (_HUD_STATE["kind"], _HUD_STATE["title"], _HUD_STATE["detail"]), on_stop=request_stop_rpa).start()
        minimized_wins = wa.minimize_helper_windows()

        pdf_file = (PDF_DIR / f"{pick_no}.pdf").resolve()
        PDF_DIR.mkdir(parents=True, exist_ok=True)

        def _is_transient_fetch_err(msg: str) -> bool:
            if any(k in msg for k in ("拒绝", "准备中", "未检索到", "手动中止", "紧急停止")):
                return False
            return any(k in msg for k in ("意外关闭", "无响应", "卡顿", "未生成有效 PDF", "未能填入", "未能进入", "超时"))

        ok_pdf = False
        for _attempt in range(2):
            _check_stop()
            try:
                if _attempt > 0:
                    _rpa_log(f"按需导出 {pick_no} 遇 SAP 瞬态异常，重建会话自动重试（第 2 次）...", target=pick_no)
                    _notify("RUNNING", f"SAP 窗口异常，正在自动重登并重试导出 {pick_no}...")
                hwnd = open_query_screen_fresh(poll_user, poll_pwd, {**cfg, "rpa_tcode": tcode}, target_tag=pick_no)
                _notify("RUNNING", f"正在 SAP 领料单查询中检索 {pick_no}...")
                ok_pick = _fill_field_by_label(
                    hwnd, "领料单号", pick_no, step_key="inp_q_pick_no",
                    offsets=(250, 200, 280, 160, 110), max_y_ratio=0.95,
                )
                if not ok_pick:
                    raise RuntimeError("领料单号未能填入 SAP 查询条件")

                try:
                    _click_ocr_text(hwnd, "创建日期", exact=False, offset_x=250, timeout=6,
                                    max_y_ratio=0.95, step_key="inp_q_date_from", avoid_superstring=True)
                    wa.clear_field()
                    wa.send_keys("{TAB}")
                    time.sleep(0.1)
                    wa.clear_field()
                    wa.send_keys("{DELETE}")
                except Exception:
                    pass
                try:
                    _fill_field_by_label(
                        hwnd, "工厂", plant, step_key="inp_q_plant",
                        offsets=(250, 200, 280, 160, 110), max_y_ratio=0.95,
                    )
                except Exception:
                    pass

                execute_query_and_wait(hwnd, pick_no, target_tag=pick_no, timeout=75.0)

                # 确认查询结果已加载（历史单据含已过账/已批准，只要查询结果中出现该单号或有效行即可打印）
                found_row = False
                appr_status = "未知"
                for _ in range(18):
                    _check_stop()
                    img_r, _ = wa.capture_window_pil(hwnd)
                    its_r = ocr.ocr_image(img_r)
                    appr_status = ocr.extract_approval_status(its_r)
                    full_r = "".join(x["text"].replace(" ", "") for x in its_r)
                    if ocr.has_query_result(its_r) or (pick_no in full_r and not ocr.is_query_select_screen(its_r)):
                        found_row = True
                        break
                    time.sleep(0.45)

                if not found_row:
                    raise RuntimeError(f"SAP 领料单查询未检索到单号 {pick_no}（请核对单号或工厂 {plant}）")
                if appr_status == "拒绝":
                    raise RuntimeError(f"领料单 {pick_no} 在 SAP 中状态为「拒绝」，无法打印导出")
                if appr_status == "准备中":
                    raise RuntimeError(f"领料单 {pick_no} 在 SAP 中状态为「准备中」（尚未审批通过），请审批通过后再导出")

                _notify("RUNNING", f"已查到 {pick_no}，正在调用 SAP 打印导出 PDF...")
                _set_hud("run", f"导出 PDF ({pick_no})", "正在全选并打印导出 PDF...")
                select_all_query_result_and_wait(hwnd, target_tag=pick_no, timeout=45.0)
                _click_ocr_text(hwnd, "打印", exact=True, timeout=10, max_y_ratio=0.25, step_key="btn_q_print", exclude=("打印预览", "打印次数"))
                monitor_sap_until_ready(
                    hwnd,
                    stage=f"点击打印({pick_no})后等待弹窗",
                    target_tag=pick_no,
                    min_wait=0.85,
                    quiet_sec=1.20,
                    timeout=45.0,
                    stop_on_popup=True,
                )

                if pdf_file.exists():
                    try:
                        pdf_file.unlink()
                    except Exception:
                        pass

                handled_sap_prt: set[int] = set()
                handled_win_prt: set[int] = set()
                dl_end = time.time() + 90.0
                while time.time() < dl_end:
                    _check_stop()
                    cur_wins = [w for w in wa.windows() if w.hwnd != hwnd]
                    cf = next((w for w in cur_wins if "打印确认" in (w.title or "")), None)
                    if cf:
                        _close_sap_modal_window(cf.hwnd, target_tag=pick_no)
                        time.sleep(0.4)
                        continue
                    sw = next((w for w in cur_wins if any(k in (w.title or "") for k in SAVE_TITLES)), None)
                    if sw:
                        wa.focus_window(sw.hwnd)
                        time.sleep(0.3)
                        wa.paste_text(str(pdf_file.parent), select_all=True)
                        time.sleep(0.18)
                        wa.send_keys("{ENTER}")
                        time.sleep(0.45)
                        wa.paste_text(pdf_file.name, select_all=True)
                        time.sleep(0.2)
                        wa.send_keys("{ENTER}")
                        break
                    acted = False
                    for w in cur_wins:
                        t = (w.title or "").strip()
                        if not ("打印" in t or t == "Print") or "确认" in t or any(k in t for k in SAVE_TITLES):
                            continue
                        if w.hwnd not in handled_sap_prt and (w.proc in wa.SAP_PROCS or t.startswith("打印:")):
                            wa.focus_window(w.hwnd)
                            time.sleep(0.25)
                            try:
                                _click_ocr_text(w.hwnd, "打印", exact=True, min_y=200, timeout=4, exclude=("打印预览", "预览"))
                            except Exception:
                                wa.send_keys("{ENTER}")
                            handled_sap_prt.add(w.hwnd)
                            time.sleep(0.7)
                            acted = True
                            break
                        if w.hwnd not in handled_win_prt and w.title in PRINT_WIN_TITLES:
                            wa.focus_window(w.hwnd)
                            time.sleep(0.25)
                            wa.send_keys("{ENTER}")
                            handled_win_prt.add(w.hwnd)
                            time.sleep(0.7)
                            acted = True
                            break
                    if not acted:
                        time.sleep(0.3)

                ok_pdf = False
                for _ in range(60):
                    _check_stop()
                    late_cf = next((w for w in wa.windows() if w.hwnd != hwnd and "打印确认" in (w.title or "")), None)
                    if late_cf:
                        _close_sap_modal_window(late_cf.hwnd, target_tag=pick_no)
                    if pdf_file.exists() and pdf_file.stat().st_size > 1024:
                        try:
                            if pdf_file.read_bytes()[:8].startswith(b"%PDF"):
                                ok_pdf = True
                                break
                        except Exception:
                            pass
                    time.sleep(0.3)

                if not ok_pdf:
                    raise RuntimeError(f"未能从 SAP 生成有效 PDF（{pick_no}.pdf），请检查默认打印机是否为 Microsoft Print to PDF")
                break
            except Exception as _fe:
                if _attempt == 0 and _is_transient_fetch_err(str(_fe)) and not _STOP_EVENT.is_set():
                    _rpa_log(f"按需导出 {pick_no} 首次遇瞬态异常（{_fe}），准备重登 SAP 自动重试", target=pick_no, level="ERROR")
                    continue
                raise

        rel_pdf = f"pdfs/{pick_no}.pdf"
        ts = now_str()
        # 若该单号同时存在于 issue_permit，顺便同步 pdf_path
        with db_write() as conn:
            conn.execute(
                "UPDATE issue_permit SET sap_pdf_path=?, sap_pdf_synced_at=?, updated_at=? WHERE sap_pick_no=?",
                (rel_pdf, ts, ts, pick_no),
            )
        _notify("READY", f"领料单 {pick_no} 导出完成")
        _RPA_STATUS["last_result"] = f"已导出领料单 PDF: {pick_no}"
        return {"ok": True, "pick_no": pick_no, "pdf_path": rel_pdf}
    except Exception as e:
        err = str(e)
        _rpa_log(f"按需导出领料单 {pick_no} 失败: {err}", target=pick_no, level="ERROR")
        _notify("FAILED", f"导出失败：{err[:80]}", err)
        return {"ok": False, "error": err}
    finally:
        wa.restore_windows(minimized_wins)
        if hud_win:
            hud_win.stop()
        _RPA_STATUS.update({"running": False, "current_stage": "", "current_target": "", "current_step": ""})
        release_engine_lock()
        _RPA_LOCK.release()

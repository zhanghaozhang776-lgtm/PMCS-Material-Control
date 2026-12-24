import hmac
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
import re
import threading
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import pandas as pd
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .crypto_utils import (
    create_session_token,
    decrypt_sap_password,
    encrypt_sap_password,
    hash_login_password,
    password_fingerprint,
    verify_login_password,
    verify_session_token,
)
from . import database as _db_mod
from .database import BASE_DIR, db_read, db_write, init_db, now_str
from .services.sap_template_gen import generate_unplanned_picking_excel
from .services.sap_rpa_worker import (
    DEBUG_DIR, PDF_DIR, default_sap_system, get_rpa_logs, get_rpa_runtime_status,
    request_stop_rpa, run_fetch_single_pdf_once, run_pending_create_queue_once, run_poll_pdf_once,
)
from .services import sap_rpa_profiles as rpa_profiles
from .services.backup_service import (
    export_full_ledger_excel,
    list_backups,
    load_config,
    perform_hot_backup,
    save_config,
)
from .services.importer import (
    clean_str,
    detect_and_import_excel,
    import_material_summary_workbook,
    import_purchase_list_workbook,
    resolve_watch_dir,
    scan_inbox_once,
    scan_source_dir,
    to_float,
)

app = FastAPI(title="PMCS 多项目物料预留管控平台", version="1.0.0")
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|10\.\d+\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+|192\.168\.\d+\.\d+)(:\d+)?$",
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_no_cache_headers(request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response

PUBLIC_DIR = BASE_DIR / "public"
if (PUBLIC_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(PUBLIC_DIR / "assets")), name="assets")
if (PUBLIC_DIR / "brand").exists():
    app.mount("/brand", StaticFiles(directory=str(PUBLIC_DIR / "brand")), name="brand")

_BG_STARTED = False
_SERVER_BOOT_TS = time.time()
_LAST_BACKUP_HOUR_KEY = ""
_LAST_MAINT_HOUR_KEY = ""
_LAST_SYNC_TS = 0.0
_LAST_RPA_POLL_TS = 0.0
_REMOTE_ROBOT_STATE = {
    "online": False,
    "last_heartbeat": "",
    "last_heartbeat_ts": 0.0,
    "machine": "",
    "robot_url": "http://127.0.0.1:8010",
    "active_profile": "",
    "running": False,
    "current_stage": "",
    "current_target": "",
    "current_step": "",
    "step_index": 0,
    "step_total": 0,
    "last_result": "",
    "logs": [],
}
_SYNCED_SLOT_KEYS = set()
_BG_BOOT_HM = datetime.now().strftime("%H:%M")
_BG_BOOT_DAY = datetime.now().strftime("%Y%m%d")
# 提交领料申请后置位，让后台线程立刻推一轮 SAP 自动执行，而不是等下一轮 30 秒扫描
_RPA_KICK = threading.Event()


def _setup_server_logging() -> logging.Logger:
    """配置 PMCS 主服务持久化滚动日志（data/logs/pmcs_server.log，10MB × 5 份，UTF-8）"""
    lg = logging.getLogger("pmcs")
    lg.setLevel(logging.INFO)
    log_dir = BASE_DIR / "data" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "pmcs_server.log"
    if not any(isinstance(h, RotatingFileHandler) for h in lg.handlers):
        fh = RotatingFileHandler(
            str(log_file), maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        lg.addHandler(fh)
    return logging.getLogger("pmcs.server")


logger = _setup_server_logging()

# 登录防爆破限频：单 (IP, 登录名) 5 分钟内连续失败 5 次则冷却 5 分钟
_LOGIN_FAIL_LOCK = threading.Lock()
_LOGIN_FAIL_WINDOW_SEC = 300
_LOGIN_FAIL_MAX = 5
_LOGIN_FAIL_HISTORY: dict[str, list[float]] = {}


def _check_login_rate_limit(key: str) -> None:
    now_t = time.monotonic()
    with _LOGIN_FAIL_LOCK:
        stamps = [t for t in _LOGIN_FAIL_HISTORY.get(key, []) if now_t - t < _LOGIN_FAIL_WINDOW_SEC]
        if stamps:
            _LOGIN_FAIL_HISTORY[key] = stamps
        else:
            _LOGIN_FAIL_HISTORY.pop(key, None)
        if len(stamps) >= _LOGIN_FAIL_MAX:
            wait_sec = max(1, int(_LOGIN_FAIL_WINDOW_SEC - (now_t - stamps[0])))
            logger.warning("登录限频触发 key=%s wait=%ss", key, wait_sec)
            raise HTTPException(
                status_code=429,
                detail=f"登录失败次数过多，请 {wait_sec} 秒后再试",
            )


def _record_login_failure(key: str) -> None:
    now_t = time.monotonic()
    with _LOGIN_FAIL_LOCK:
        stamps = [t for t in _LOGIN_FAIL_HISTORY.get(key, []) if now_t - t < _LOGIN_FAIL_WINDOW_SEC]
        stamps.append(now_t)
        _LOGIN_FAIL_HISTORY[key] = stamps
        if len(_LOGIN_FAIL_HISTORY) > 2000:
            cutoff = now_t - _LOGIN_FAIL_WINDOW_SEC
            for k in list(_LOGIN_FAIL_HISTORY.keys()):
                if not _LOGIN_FAIL_HISTORY[k] or _LOGIN_FAIL_HISTORY[k][-1] < cutoff:
                    _LOGIN_FAIL_HISTORY.pop(k, None)


def _clear_login_failures(key: str) -> None:
    with _LOGIN_FAIL_LOCK:
        _LOGIN_FAIL_HISTORY.pop(key, None)


def kick_rpa_after_submit(reason: str = "") -> bool:
    """开启 rpa_enabled 时，提交成功后立即唤醒后台 SAP 自动执行（避免"提交完就没反应"）"""
    try:
        cfg = load_config()
        # 主平台只在本机 Windows 且显式开启时才直接驱动 SAP；
        # 否则交由独立「SAP 自动领料助手」拉单执行（它有自己的 auto_pull 开关）。
        if os.name != "nt" or not bool(cfg.get("rpa_enabled", False)):
            return False
    except Exception:
        return False
    _RPA_KICK.set()
    return True


def rpa_auto_hint() -> str:
    """提交后给用户的明确指引，避免"提交完不知道还要不要手动点"的困惑"""
    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    if os.name != "nt":
        return "当前非 Windows 环境，无法自动驱动 SAP，请到已登录 SAP 的 Windows 电脑执行。"
    if not bool(cfg.get("rpa_enabled", False)):
        return "「自动执行」未开启：请到【SAP 自动监控】点「立即执行待提单队列」，或启动桌面版「SAP 自动领料助手」并开启自动拉单。"
    return ""


ALL_MODULES = [
    "dashboard", "inventory", "picking", "print-center", "rpa-monitor", "reservations", "sap-picking",
    "unposted", "borrows", "audit", "sync", "users", "backup",
]
DEFAULT_ROLE_PERMS = {
    "ENGINEER_ADMIN": ALL_MODULES,
    "ADMIN": ALL_MODULES,
    "DESIGNER": ["inventory", "picking", "print-center"],
    "PM": ["dashboard", "inventory", "picking", "print-center", "reservations", "sap-picking", "borrows"],
    "BUYER": ["dashboard", "inventory", "print-center", "sap-picking", "unposted"],
    "WAREHOUSE": ["dashboard", "inventory", "picking", "print-center", "sap-picking", "unposted", "audit"],
}


def _ensure_print_center_default_perms() -> None:
    """一次性迁移：为已保存的旧 role_permissions 自动补充 print-center 模块默认权限（后续管理员修改完全保留）"""
    try:
        cfg = load_config()
        if cfg.get("_v_print_center_perm_init"):
            return
        rp = cfg.get("role_permissions")
        if isinstance(rp, dict):
            changed = False
            for rkey in ("DESIGNER", "PM", "BUYER", "WAREHOUSE", "ENGINEER_ADMIN", "ADMIN"):
                mods = rp.get(rkey)
                if isinstance(mods, list) and "print-center" not in mods:
                    mods.append("print-center")
                    changed = True
            if changed:
                cfg["role_permissions"] = rp
        cfg["_v_print_center_perm_init"] = True
        save_config(cfg)
    except Exception as e:
        logger.warning("初始化 print-center 默认权限失败: %s", e)


def get_role_permissions(role: str, cfg: dict | None = None) -> list[str]:
    if role in ("ENGINEER_ADMIN", "ADMIN"):
        return list(ALL_MODULES)
    cfg = cfg if cfg is not None else load_config()
    rp = cfg.get("role_permissions") or DEFAULT_ROLE_PERMS
    perms = rp.get(role)
    if isinstance(perms, list):
        return [x for x in perms if x in ALL_MODULES]
    return list(DEFAULT_ROLE_PERMS.get(role, ["inventory", "picking"]))


def _background_loop():
    global _LAST_BACKUP_HOUR_KEY, _LAST_MAINT_HOUR_KEY, _LAST_SYNC_TS, _LAST_RPA_POLL_TS
    while True:
        try:
            cfg = load_config()
            sync_enabled = bool(cfg.get("sync_enabled", True))
            now = datetime.now()
            hm = now.strftime("%H:%M")
            day_str = now.strftime("%Y%m%d")
            if sync_enabled:
                mode = cfg.get("sync_schedule_mode", "daily_window")
                if mode == "daily_times":
                    times = sorted({str(t).strip() for t in (cfg.get("sync_daily_times") or ["08:30", "12:30", "17:30"]) if str(t).strip()})
                    due_slots = []
                    for t_slot in times:
                        sk = f"{day_str}_{t_slot}"
                        if sk in _SYNCED_SLOT_KEYS:
                            continue
                        # 启动当天早于启动时刻的旧时间槽不补跑，防止下午重启立刻重扫早晨批次
                        if day_str == _BG_BOOT_DAY and t_slot < _BG_BOOT_HM:
                            _SYNCED_SLOT_KEYS.add(sk)
                            continue
                        if hm >= t_slot:
                            due_slots.append((t_slot, sk))
                    if due_slots:
                        scan_inbox_once(force=False)
                        for _, sk in due_slots:
                            _SYNCED_SLOT_KEYS.add(sk)
                        if len(_SYNCED_SLOT_KEYS) > 200:
                            _SYNCED_SLOT_KEYS.difference_update({k for k in list(_SYNCED_SLOT_KEYS) if not k.startswith(day_str)})
                else:
                    win_s = (cfg.get("sync_window_start") or "08:30").strip()
                    win_e = (cfg.get("sync_window_end") or "18:30").strip()
                    in_window = (win_s <= hm <= win_e) if win_s <= win_e else (hm >= win_s or hm <= win_e)
                    interval_min = max(1, int(cfg.get("sync_interval_minutes", 30)))
                    now_epoch = time.time()
                    if in_window and (now_epoch - _LAST_SYNC_TS >= interval_min * 60):
                        scan_inbox_once(force=False)
                        _LAST_SYNC_TS = now_epoch
            # Scheduled hot backup
            now = datetime.now()
            hour_key = now.strftime("%Y%m%d_%H")
            if now.hour in cfg.get("auto_backup_hours", [12, 18]) and _LAST_BACKUP_HOUR_KEY != hour_key:
                perform_hot_backup("scheduled")
                _LAST_BACKUP_HOUR_KEY = hour_key
            # Auto-expire old LOCKED / DRAFT permits (先走只读判断，仅确有过期单时才拿写锁，避免每 30 秒空占写锁)
            exp_ts = now_str()
            with db_read() as conn:
                has_exp = conn.execute(
                    "SELECT 1 FROM issue_permit WHERE status IN ('LOCKED', 'DRAFT') AND expire_at != '' AND expire_at < ? LIMIT 1",
                    (exp_ts,),
                ).fetchone()
            if has_exp:
                with db_write() as conn:
                    exp_rows = conn.execute(
                        "SELECT permit_no, rpa_batch_id FROM issue_permit WHERE status IN ('LOCKED', 'DRAFT') AND expire_at != '' AND expire_at < ?",
                        (exp_ts,),
                    ).fetchall()
                    if exp_rows:
                        conn.execute(
                            "UPDATE issue_permit SET status='EXPIRED', updated_at=? WHERE status IN ('LOCKED', 'DRAFT') AND expire_at != '' AND expire_at < ?",
                            (exp_ts, exp_ts),
                        )
                        for er in exp_rows:
                            pno_e = er["permit_no"]
                            bid_e = (er["rpa_batch_id"] or "").strip() or pno_e
                            conn.execute(
                                "UPDATE issue_audit_trail SET exec_status='EXPIRED' WHERE permit_no IN (?, ?) AND exec_status IN ('LOCKED', 'DRAFT')",
                                (pno_e, bid_e),
                            )
                        logger.info("自动过期释放超时草稿/锁单 %d 条", len(exp_rows))
            # Hourly 24x7 stability maintenance: passive WAL checkpoint + query optimizer + stale memory cleanup
            if _LAST_MAINT_HOUR_KEY != hour_key:
                _LAST_MAINT_HOUR_KEY = hour_key
                try:
                    with db_read() as conn:
                        conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
                        conn.execute("PRAGMA optimize;")
                except Exception as _wal_err:
                    logger.warning("[PMCS-BG] WAL 定期维护忽略异常: %s", _wal_err)
                try:
                    cutoff_job = time.time() - 86400.0
                    with _PDF_FETCH_LOCK:
                        stale_p = [
                            k for k, v in _PDF_FETCH_JOBS.items()
                            if str(v.get("status") or "").upper() in ("READY", "FAILED", "CANCELLED", "DONE")
                            and float(v.get("updated_ts") or 0) < cutoff_job
                        ]
                        for k in stale_p:
                            _PDF_FETCH_JOBS.pop(k, None)
                    with _PAPER_PRINT_LOCK:
                        stale_pp = [
                            k for k, v in _PAPER_PRINT_JOBS.items()
                            if str(v.get("status") or "").upper() in ("PRINTED", "FAILED", "CANCELLED", "DONE")
                            and float(v.get("updated_ts") or 0) < cutoff_job
                        ]
                        for k in stale_pp:
                            _PAPER_PRINT_JOBS.pop(k, None)
                    cutoff_login = time.monotonic() - _LOGIN_FAIL_WINDOW_SEC
                    with _LOGIN_FAIL_LOCK:
                        for lk in list(_LOGIN_FAIL_HISTORY.keys()):
                            kept = [t for t in _LOGIN_FAIL_HISTORY[lk] if t >= cutoff_login]
                            if kept:
                                _LOGIN_FAIL_HISTORY[lk] = kept
                            else:
                                _LOGIN_FAIL_HISTORY.pop(lk, None)
                except Exception:
                    pass
            # Automated SAP RPA (Windows only, when rpa_enabled=True)
            if os.name == "nt" and bool(cfg.get("rpa_enabled", False)):
                kicked = _RPA_KICK.is_set()
                if kicked:
                    _RPA_KICK.clear()
                if not get_rpa_runtime_status().get("running"):
                    with db_read() as conn:
                        has_q = conn.execute(
                            "SELECT 1 FROM sap_rpa_queue WHERE status IN ('QUEUED', 'PENDING') AND (task_type='CREATE_PICK' OR task_type IS NULL OR task_type='') LIMIT 1"
                        ).fetchone()
                    if has_q:
                        threading.Thread(target=run_pending_create_queue_once, daemon=True).start()
                    elif kicked:
                        # 本次由「刚提交申请」唤醒但没有待建单任务，说明已被其它进程处理
                        pass
                    else:
                        poll_min = max(2, int(cfg.get("rpa_poll_interval_min", 15)))
                        now_epoch_rpa = time.time()
                        if now_epoch_rpa - _LAST_RPA_POLL_TS >= poll_min * 60:
                            _LAST_RPA_POLL_TS = now_epoch_rpa
                            threading.Thread(target=run_poll_pdf_once, daemon=True).start()
            elif _RPA_KICK.is_set():
                _RPA_KICK.clear()
        except Exception as _bg_err:
            logger.exception("[PMCS-BG] 后台调度异常: %s", _bg_err)
        # 提交后唤醒时缩短空转间隔，让 SAP 自动化尽快开始
        for _ in range(30):
            if _RPA_KICK.is_set():
                break
            time.sleep(1)


def _ensure_rpa_sync_key() -> str:
    cfg = load_config()
    cur = (cfg.get("rpa_sync_key") or "").strip()
    if cur and cur != "pmcs-sap-robot-2026":
        return cur
    import secrets as _sec
    new_key = _sec.token_urlsafe(24)
    cfg["rpa_sync_key"] = new_key
    save_config(cfg)
    return new_key


def _safe_resolve_under(base_dir: Path, target: Path) -> Path:
    base_res = base_dir.resolve()
    tgt_res = target.resolve()
    if not tgt_res.is_relative_to(base_res):
        raise HTTPException(status_code=400, detail="非法文件路径")
    return tgt_res


def _sanitize_task_id(task_id: str) -> str:
    s = (task_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", s) or ".." in s:
        raise HTTPException(status_code=400, detail="非法任务编号格式")
    return s


VALID_ROLES = ("ENGINEER_ADMIN", "ADMIN", "PM", "DESIGNER", "BUYER", "WAREHOUSE")
_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_MAX_PDF_BYTES = 20 * 1024 * 1024
_MAX_UPLOAD_FILENAME_BYTES = 180
_EXCEL_PARSE_ERROR_MSG = "Excel 文件损坏或格式不受支持，请重新导出后再上传"


_EXCEL_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_excel_cell(val):
    if isinstance(val, str) and val and val[0] in _EXCEL_FORMULA_PREFIXES:
        return "'" + val
    return val


def _ensure_finite_qty(val: Optional[float]) -> float:
    if val is None or not math.isfinite(val):
        raise HTTPException(status_code=400, detail="数量必须为有效有限数值")
    return float(val)


def _validate_upload_filename(filename: Optional[str]) -> str:
    raw_name = Path(filename or "").name.strip()
    if len(raw_name.encode("utf-8")) > _MAX_UPLOAD_FILENAME_BYTES:
        raise HTTPException(status_code=400, detail="文件名过长，请缩短后重新上传")
    return raw_name


def _validate_pdf_bytes(data: bytes) -> bytes:
    if not data or len(data) > _MAX_PDF_BYTES or not data.lstrip().startswith(b"%PDF-"):
        raise HTTPException(status_code=400, detail="仅支持上传有效的 PDF 文件")
    return data


def _check_rpa_task_retryable(conn, brows: list, bid: str, force_after_verify: bool = False) -> None:
    for r in brows:
        st_r = (r["status"] or "")
        created_att = int(r["creation_attempted"] or 0) if "creation_attempted" in r.keys() else 0
        if (r["sap_pick_no"] or "").strip() != "":
            raise HTTPException(status_code=400, detail="已生成 SAP 领料单号的任务禁止重复重试")
        if st_r == "MANUAL_VERIFY" or (created_att == 1 and st_r == "FAILED"):
            if not force_after_verify:
                raise HTTPException(
                    status_code=400,
                    detail="该任务已点击过 SAP「创建领料单」但未确认到单号（防重锁定 MANUAL_VERIFY）。请先在 SAP 核实是否已建单，切勿盲目重试导致重复建单；确已核实未建单请二次确认强制重试或作废。",
                )
        elif st_r != "FAILED":
            raise HTTPException(status_code=400, detail="仅允许重试失败且未生成 SAP 领料单号的任务")
    permit_nos = [r["permit_no"] for r in brows if r["permit_no"]]
    if bid:
        p_rows = conn.execute(
            "SELECT permit_no, status, sap_pick_no, creation_attempted FROM issue_permit WHERE rpa_batch_id = ? OR permit_no = ?",
            (bid, brows[0]["permit_no"]),
        ).fetchall()
    elif permit_nos:
        ph = ",".join("?" * len(permit_nos))
        p_rows = conn.execute(
            f"SELECT permit_no, status, sap_pick_no, creation_attempted FROM issue_permit WHERE permit_no IN ({ph})",
            permit_nos,
        ).fetchall()
    else:
        p_rows = []
    for pr in p_rows:
        if (pr["status"] or "") in ("SUCCESS", "RUNNING", "CANCELLED") or (pr["sap_pick_no"] or "").strip() != "":
            raise HTTPException(status_code=400, detail="对应放行单已处于终态/执行中或已生成 SAP 领料单号，禁止重复重试")
        if not force_after_verify and ((pr["status"] or "") == "MANUAL_VERIFY" or int(pr["creation_attempted"] or 0) == 1):
            raise HTTPException(
                status_code=400,
                detail="对应放行单已触发过 SAP 建单动作（待人工核实防重锁定），请先去 SAP 核实后再决定作废或强制重试",
            )


@app.on_event("startup")
def on_startup():
    global _BG_STARTED
    init_db()
    _ensure_rpa_sync_key()
    _ensure_print_center_default_perms()
    try:
        from .services.approval_sync import sync_approval_from_picking_records
        sync_res = sync_approval_from_picking_records()
        if sync_res.get("posted_reconciled") or sync_res.get("deleted_closed_released"):
            logger.info("启动自动核销/释放完成: %s", {k: sync_res.get(k) for k in ("posted_reconciled", "deleted_closed_released", "rejected")})
    except Exception as e:
        logger.warning("启动自动核销检查异常: %s", e)
    if not _BG_STARTED:
        _BG_STARTED = True
        t = threading.Thread(target=_background_loop, daemon=True)
        t.start()


# ==================== Auth Helpers ====================
def get_current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    raw = ""
    if authorization and authorization.lower().startswith("bearer "):
        raw = authorization[7:].strip()
    payload = verify_session_token(raw)
    if not payload:
        raise HTTPException(status_code=401, detail="请先登录")
    with db_read() as conn:
        u = conn.execute(
            "SELECT id, username, real_name, dept, role, sap_username, sap_client, is_active, COALESCE(can_print_all_permits, 0) AS can_print_all_permits, password_hash, (sap_password_enc != '') AS has_sap_pwd FROM sys_user WHERE id = ?",
            (payload["uid"],),
        ).fetchone()
        if not u or not u["is_active"]:
            raise HTTPException(status_code=401, detail="账号已禁用或不存在")
        cur_fp = password_fingerprint(u["password_hash"] or "")
        tok_fp = str(payload.get("pf") or "")
        if not tok_fp or not hmac.compare_digest(tok_fp, cur_fp):
            raise HTTPException(status_code=401, detail="登录凭证已失效，请重新登录")
        ud = dict(u)
        ud.pop("password_hash", None)
        return ud


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if user["role"] not in ("ENGINEER_ADMIN", "ADMIN"):
        raise HTTPException(status_code=403, detail="仅物料管理工程师/管理员可执行此操作")
    return user


def _effective_user_permissions(user: dict) -> list[str]:
    perms = list(get_role_permissions(user["role"]))
    if int(user.get("can_print_all_permits") or 0) == 1:
        for extra_m in ("picking", "sap-picking"):
            if extra_m not in perms:
                perms.append(extra_m)
    return perms


def require_module(mod: str):
    def _checker(user: dict = Depends(get_current_user)) -> dict:
        if user["role"] in ("ENGINEER_ADMIN", "ADMIN"):
            return user
        perms = _effective_user_permissions(user)
        if mod not in perms:
            raise HTTPException(status_code=403, detail=f"当前角色无权访问模块：{mod}")
        return user
    return _checker


def require_any_module(*mods: str):
    def _checker(user: dict = Depends(get_current_user)) -> dict:
        if user["role"] in ("ENGINEER_ADMIN", "ADMIN"):
            return user
        perms = _effective_user_permissions(user)
        if not any(m in perms for m in mods):
            raise HTTPException(status_code=403, detail="当前角色无权访问该物料接口")
        return user
    return _checker


# ==================== Core Calculation Helper ====================
def allocate_project_stock(available_physical: float, reservations: list) -> tuple[dict[str, float], float]:
    """
    两步配额切分（到货归属优先 + 优先级瀑布分配）：
    1. 先满足各项目已到货锁定的现货 (arrived_locked_qty)
    2. 剩余无归属现货按 (priority ASC, project_code ASC) 依次满足未分配的 remaining_qty
    返回: ({PROJECT_UPPER: allocated_stock}, free_pool)
    """
    rem_phys = max(0.0, float(available_physical or 0))
    ordered = sorted(
        [r for r in reservations if float(r["remaining_qty"] or 0) > 0],
        key=lambda r: (int(r["priority"] or 1), str(r["project_code"] or "").upper()),
    )
    alloc: dict[str, float] = {}
    # Step 1: 到货归属优先
    for r in ordered:
        pk = str(r["project_code"] or "").upper()
        rem_q = float(r["remaining_qty"] or 0)
        arr_q = min(rem_q, max(0.0, float(r["arrived_locked_qty"] or 0)))
        if arr_q > 0 and rem_phys > 0:
            give = min(rem_phys, arr_q)
            alloc[pk] = round(alloc.get(pk, 0.0) + give, 4)
            rem_phys = round(max(0.0, rem_phys - give), 4)
    # Step 2: 剩余无归属现货按优先级瀑布分配
    for r in ordered:
        pk = str(r["project_code"] or "").upper()
        rem_q = float(r["remaining_qty"] or 0)
        need = max(0.0, round(rem_q - alloc.get(pk, 0.0), 4))
        if need > 0 and rem_phys > 0:
            give = min(rem_phys, need)
            alloc[pk] = round(alloc.get(pk, 0.0) + give, 4)
            rem_phys = round(max(0.0, rem_phys - give), 4)
    return alloc, round(rem_phys, 4)


def _active_permit_lock_sql(alias: str = "issue_permit") -> str:
    """
    平台侧仍在有效占锁的放行单过滤条件（防止与 sap_picking_records 重复扣减，也防止拒绝/删除/关闭单残留占锁）：
    1. 统计 DRAFT / LOCKED / QUEUED / RUNNING / MANUAL_VERIFY（已点建单但未确认单号的悬疑单在核实前持续锁单防超卖重提）；
    2. 剔除 sap_approval_status 已标记为拒绝、已删除、已关闭的记录；
    3. 一旦 sap_pick_no 已同步进 sap_picking_records，即由 SAP 侧 is_unposted_active
       （已自动剔除已过账/已删除/已关闭/已拒绝）作为唯一占锁真相源，平台侧不再重复计入 locked_qty。
    """
    p = f"{alias}." if alias else ""
    return (
        f"{p}status IN ('DRAFT','LOCKED','QUEUED','RUNNING','MANUAL_VERIFY')"
        f" AND COALESCE({p}sap_approval_status, '') NOT LIKE '%拒绝%'"
        f" AND COALESCE({p}sap_approval_status, '') NOT IN ('已删除', '已关闭')"
        f" AND NOT ("
        f"COALESCE({p}sap_pick_no, '') != ''"
        f" AND EXISTS (SELECT 1 FROM sap_picking_records pk_l WHERE pk_l.pick_no = {p}sap_pick_no)"
        f")"
    )


def resolve_material_from_ai_master(conn, raw_code: str):
    """
    唯一权威主数据解析（严格以 AI-Material Data / mdm_material_map 为主，压制 SAP 垃圾数据）：
    1. 精确命中 mdm_material_map.sap_code（优先带正式 mdm_code 的记录）；
    2. 精确命中 mdm_material_map.mdm_code；
    3. 大小写归一命中 mdm_material_map.design_code（优先带正式 mdm_code 的记录，避免命中无 MDM 的历史残留行）。
    """
    code = (raw_code or "").strip()
    if not code:
        return None
    row = conn.execute(
        "SELECT * FROM mdm_material_map WHERE sap_code = ? ORDER BY CASE WHEN COALESCE(mdm_code, '') != '' THEN 0 ELSE 1 END ASC LIMIT 1",
        (code,),
    ).fetchone()
    if row and (row["mdm_code"] or "").strip():
        return row
    row_mdm = conn.execute(
        "SELECT * FROM mdm_material_map WHERE mdm_code = ? LIMIT 1",
        (code,),
    ).fetchone()
    if row_mdm:
        return row_mdm
    row_des = conn.execute(
        "SELECT * FROM mdm_material_map WHERE UPPER(TRIM(design_code)) = UPPER(?) ORDER BY CASE WHEN COALESCE(mdm_code, '') != '' THEN 0 ELSE 1 END ASC LIMIT 1",
        (code,),
    ).fetchone()
    if row_des and (row_des["mdm_code"] or "").strip():
        return row_des
    return row or row_des


def compute_material_quota(conn, sap_code: str, storage_loc: str, project_code: str = "") -> dict:
    mat = resolve_material_from_ai_master(conn, sap_code)
    if mat:
        sap_code = mat["sap_code"]

    active_lock_sql = _active_permit_lock_sql("issue_permit")
    if storage_loc and storage_loc != "ALL":
        s_row = conn.execute(
            "SELECT COALESCE(SUM(sap_qty),0) AS q, MAX(bin_loc) AS bin_loc, MAX(storage_desc) AS storage_desc, MAX(synced_at) AS synced_at FROM sap_stock_snapshot WHERE sap_code = ? AND storage_loc = ?",
            (sap_code, storage_loc),
        ).fetchone()
        resv_rows = conn.execute(
            "SELECT * FROM project_reservation WHERE sap_code = ? AND storage_loc = ? AND remaining_qty > 0 ORDER BY priority ASC, project_code ASC",
            (sap_code, storage_loc),
        ).fetchall()
        locked_row = conn.execute(
            f"SELECT COALESCE(SUM(req_qty),0) AS q FROM issue_permit WHERE sap_code = ? AND storage_loc = ? AND {active_lock_sql}",
            (sap_code, storage_loc),
        ).fetchone()
        unposted_rows = conn.execute(
            "SELECT * FROM sap_picking_records WHERE sap_code = ? AND storage_loc = ? AND is_unposted_active = 1 ORDER BY create_date DESC",
            (sap_code, storage_loc),
        ).fetchall()
    else:
        s_row = conn.execute(
            "SELECT COALESCE(SUM(sap_qty),0) AS q, MAX(bin_loc) AS bin_loc, '全部库位' AS storage_desc, MAX(synced_at) AS synced_at FROM sap_stock_snapshot WHERE sap_code = ?",
            (sap_code,),
        ).fetchone()
        resv_rows = conn.execute(
            "SELECT * FROM project_reservation WHERE sap_code = ? AND remaining_qty > 0 ORDER BY priority ASC, project_code ASC",
            (sap_code,),
        ).fetchall()
        locked_row = conn.execute(
            f"SELECT COALESCE(SUM(req_qty),0) AS q FROM issue_permit WHERE sap_code = ? AND {active_lock_sql}",
            (sap_code,),
        ).fetchone()
        unposted_rows = conn.execute(
            "SELECT * FROM sap_picking_records WHERE sap_code = ? AND is_unposted_active = 1 ORDER BY create_date DESC",
            (sap_code,),
        ).fetchall()

    po_rows = conn.execute(
        "SELECT * FROM sap_po_open WHERE sap_code = ? ORDER BY contract_delivery ASC, id ASC",
        (sap_code,),
    ).fetchall()

    sap_qty = float(s_row["q"] or 0)
    locked_qty = float(locked_row["q"] or 0)
    unposted_qty = round(sum(float(u["pick_qty"] or 0) for u in unposted_rows), 4)
    reservations = [dict(r) for r in resv_rows]
    total_reserved = sum(float(r["remaining_qty"]) for r in reservations)
    own_reserved = sum(float(r["remaining_qty"]) for r in reservations if project_code and r["project_code"].upper() == project_code.upper())
    other_reserved = total_reserved - own_reserved

    # 未过账数量视同已占用；按「到货归属优先 + 优先级瀑布分配」切分各项目可领现货
    available_physical = max(0.0, round(sap_qty - locked_qty - unposted_qty, 4))
    alloc_map, free_pool = allocate_project_stock(available_physical, reservations)
    for r in reservations:
        r["allocated_stock"] = alloc_map.get(str(r["project_code"] or "").upper(), 0.0)
    own_allocated = alloc_map.get(project_code.upper(), 0.0) if project_code else 0.0
    max_for_project = round(own_allocated + free_pool, 4) if project_code else free_pool
    open_po_total = round(sum(float(p["open_qty"]) for p in po_rows), 4)

    return {
        "sap_code": sap_code,
        "material": dict(mat) if mat else None,
        "storage_loc": storage_loc,
        "storage_desc": s_row["storage_desc"] or "",
        "bin_loc": s_row["bin_loc"] or "",
        "synced_at": s_row["synced_at"] or "",
        "sap_qty": sap_qty,
        "locked_qty": locked_qty,
        "unposted_qty": unposted_qty,
        "available_physical": available_physical,
        "total_reserved": round(total_reserved, 4),
        "own_reserved": round(own_reserved, 4),
        "own_allocated_stock": round(own_allocated, 4),
        "other_reserved": round(other_reserved, 4),
        "free_pool": free_pool,
        "max_for_project": max_for_project,
        "open_po_total": open_po_total,
        "reservations": reservations,
        "open_pos": [dict(p) for p in po_rows],
        "unposted_picking": [dict(u) for u in unposted_rows],
        "has_unposted_warning": len(unposted_rows) > 0,
    }


# ==================== Health & Frontend Index ====================
@app.get("/api/health")
def health_check():
    """轻量级存活探针（供守护进程与运维监控定时探测，无鉴权、只读零写锁）"""
    with db_read() as conn:
        conn.execute("SELECT 1").fetchone()
    return {
        "ok": True,
        "db": "ok",
        "uptime_sec": int(max(0.0, time.time() - _SERVER_BOOT_TS)),
        "server_time": now_str(),
    }


@app.get("/", response_class=HTMLResponse)
def index_page():
    idx = PUBLIC_DIR / "index.html"
    if not idx.exists():
        return HTMLResponse("<h1>PMCS 前端文件缺失</h1>", status_code=500)
    return HTMLResponse(idx.read_text(encoding="utf-8"))


# ==================== Auth APIs ====================
class LoginReq(BaseModel):
    username: str
    password: str


@app.post("/api/auth/login")
def login(req: LoginReq, request: Request):
    ident = (req.username or "").strip()
    client_ip = (request.client.host if request.client else "") or "unknown"
    rate_key = f"{client_ip}:{ident.lower()}"
    _check_login_rate_limit(rate_key)
    with db_read() as conn:
        u = None
        if ident:
            u = conn.execute("SELECT * FROM sys_user WHERE username = ?", (ident,)).fetchone()
            if not u:
                u = conn.execute("SELECT * FROM sys_user WHERE LOWER(username) = LOWER(?)", (ident,)).fetchone()
            if not u:
                hr_rows = conn.execute(
                    "SELECT * FROM sys_user WHERE COALESCE(hr_user_id, '') != '' AND LOWER(hr_user_id) = LOWER(?)",
                    (ident,),
                ).fetchall()
                if len(hr_rows) == 1:
                    u = hr_rows[0]
                elif len(hr_rows) > 1:
                    raise HTTPException(status_code=400, detail="该 HR 人员 ID 对应多个账号，请联系管理员清理")
        if not u or not verify_login_password(req.password, u["password_hash"]):
            _record_login_failure(rate_key)
            logger.warning("登录认证失败 ip=%s ident=%s", client_ip, ident)
            raise HTTPException(status_code=401, detail="登录名或密码错误")
        if not u["is_active"]:
            raise HTTPException(status_code=403, detail="该账号已被停用")
        _clear_login_failures(rate_key)
        token = create_session_token(u["id"], u["username"], u["role"], pwd_fp=password_fingerprint(u["password_hash"] or ""))
        return {
            "token": token,
            "user": {
                "id": u["id"],
                "username": u["username"],
                "real_name": u["real_name"],
                "dept": u["dept"],
                "role": u["role"],
                "sap_username": u["sap_username"],
                "sap_client": u["sap_client"],
                "has_sap_pwd": bool(u["sap_password_enc"]),
                "can_print_all_permits": int(u["can_print_all_permits"] or 0),
                "permissions": _effective_user_permissions(dict(u)),
            },
        }


@app.get("/api/auth/me")
def me(user: dict = Depends(get_current_user)):
    u = dict(user)
    u["permissions"] = _effective_user_permissions(u)
    return {"user": u}


class UpdatePwdReq(BaseModel):
    old_password: str
    new_password: str


@app.put("/api/user/password")
def update_my_password(req: UpdatePwdReq, user: dict = Depends(get_current_user)):
    if len(req.new_password) < 6:
        raise HTTPException(status_code=400, detail="新密码长度不能少于 6 位")
    with db_write() as conn:
        row = conn.execute("SELECT password_hash FROM sys_user WHERE id = ?", (user["id"],)).fetchone()
        if not verify_login_password(req.old_password, row["password_hash"]):
            raise HTTPException(status_code=400, detail="原密码不正确")
        new_hash = hash_login_password(req.new_password)
        conn.execute("UPDATE sys_user SET password_hash = ?, updated_at = ? WHERE id = ?", (new_hash, now_str(), user["id"]))
    new_token = create_session_token(user["id"], user["username"], user["role"], pwd_fp=password_fingerprint(new_hash))
    return {"ok": True, "token": new_token}


class UpdateSapCredReq(BaseModel):
    sap_username: str
    sap_password: Optional[str] = None
    sap_client: str = "800"


@app.put("/api/user/sap-cred")
def update_my_sap_cred(req: UpdateSapCredReq, user: dict = Depends(get_current_user)):
    sap_u = (req.sap_username or "").strip()
    sap_c = (req.sap_client or "").strip() or "800"
    sap_p = req.sap_password or ""
    if sap_p and not sap_u:
        raise HTTPException(status_code=400, detail="填写 SAP 密码前必须先填写有效 SAP 账号")
    with db_write() as conn:
        if not sap_u:
            conn.execute(
                "UPDATE sys_user SET sap_username = '', sap_password_enc = '', sap_client = ?, updated_at = ? WHERE id = ?",
                (sap_c, now_str(), user["id"]),
            )
        elif sap_p:
            enc = encrypt_sap_password(sap_p)
            conn.execute(
                "UPDATE sys_user SET sap_username = ?, sap_password_enc = ?, sap_client = ?, updated_at = ? WHERE id = ?",
                (sap_u, enc, sap_c, now_str(), user["id"]),
            )
        else:
            conn.execute(
                "UPDATE sys_user SET sap_username = ?, sap_client = ?, updated_at = ? WHERE id = ?",
                (sap_u, sap_c, now_str(), user["id"]),
            )
    return {"ok": True}


# ==================== Admin: Users & Batch Create ====================
@app.get("/api/admin/users")
def list_users(user: dict = Depends(require_admin)):
    with db_read() as conn:
        rows = conn.execute(
            """
            SELECT id, username, real_name, dept, role, sap_username, sap_client, is_active,
                   COALESCE(can_print_all_permits, 0) AS can_print_all_permits,
                   sap_applicant_id, hr_user_id, sap_dept_code, org_unit_code, org_unit_name, company_code,
                   (COALESCE(sap_password_enc, '') != '') AS has_sap_pwd, created_at, updated_at
            FROM sys_user ORDER BY id ASC
            """
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


class UserCreateReq(BaseModel):
    username: str
    password: str = ""
    real_name: str
    dept: str = ""
    role: str = "DESIGNER"
    sap_username: str = ""
    sap_password: str = ""
    sap_client: str = "800"
    sap_applicant_id: str = ""
    hr_user_id: str = ""
    sap_dept_code: str = ""
    org_unit_code: str = ""
    org_unit_name: str = ""
    company_code: str = "3300"
    can_print_all_permits: int = 0


@app.post("/api/admin/users")
def create_user(req: UserCreateReq, admin: dict = Depends(require_admin)):
    actor_role = str(admin.get("role") or "").upper()
    if actor_role != "ENGINEER_ADMIN" and req.role == "ENGINEER_ADMIN":
        raise HTTPException(status_code=403, detail="仅工程师管理员（ENGINEER_ADMIN）可创建工程师管理员账号")
    uname = (req.username or "").strip()
    rname = (req.real_name or "").strip()
    hr_id = (req.hr_user_id or "").strip() or uname
    if not uname or not rname:
        raise HTTPException(status_code=400, detail="登录名和姓名不能为空")
    if len(uname) > 64 or len(rname) > 64:
        raise HTTPException(status_code=400, detail="登录名和姓名长度不能超过 64 个字符")
    if req.role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail=f"非法角色：{req.role}")
    raw_pwd = req.password or ""
    if len(raw_pwd.strip()) < 4:
        raise HTTPException(status_code=400, detail="PMCS 平台登录密码至少需要 4 位")
    sap_user = (req.sap_username or "").strip()
    sap_pwd = req.sap_password or ""
    if sap_pwd and not sap_user:
        raise HTTPException(
            status_code=400,
            detail="填写 SAP 密码前必须先填写 SAP 账号！请勿将 PMCS 平台登录密码填到 SAP 密码栏",
        )
    ts = now_str()
    enc = encrypt_sap_password(sap_pwd) if sap_pwd else ""
    with db_write() as conn:
        dup_u = conn.execute(
            "SELECT id, username FROM sys_user WHERE LOWER(username) = LOWER(?)", (uname,)
        ).fetchone()
        if dup_u:
            raise HTTPException(status_code=400, detail=f"登录账号 {uname} 已存在")
        if hr_id:
            dup_hr = conn.execute(
                "SELECT id, username FROM sys_user WHERE COALESCE(hr_user_id, '') != '' AND LOWER(hr_user_id) = LOWER(?)",
                (hr_id,),
            ).fetchone()
            if dup_hr:
                raise HTTPException(
                    status_code=400,
                    detail=f"HR 人员 ID {hr_id} 已绑定到账号 {dup_hr['username']}，请勿重复创建",
                )
        try:
            cur_ins = conn.execute(
                """
                INSERT INTO sys_user (
                    username, password_hash, real_name, dept, role, sap_username, sap_password_enc, sap_client,
                    sap_applicant_id, hr_user_id, sap_dept_code, org_unit_code, org_unit_name, company_code,
                    can_print_all_permits, is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    uname, hash_login_password(raw_pwd), rname, req.dept.strip(),
                    req.role, sap_user, enc, req.sap_client.strip() or "800",
                    req.sap_applicant_id.strip(), hr_id, req.sap_dept_code.strip(),
                    req.org_unit_code.strip(), req.org_unit_name.strip(), req.company_code.strip() or "3300",
                    1 if int(req.can_print_all_permits or 0) else 0,
                    ts, ts,
                ),
            )
            _record_admin_audit(
                conn, admin, "USER_CREATE", cur_ins.lastrowid, uname,
                f"新建账号：{rname}（角色={req.role}，部门={req.dept.strip()}）",
            )
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"创建失败(可能登录名已存在): {e}")
    return {"ok": True}


_ROLE_LABEL_CN = {
    "ENGINEER_ADMIN": "物料管理工程师",
    "ADMIN": "系统管理员",
    "DESIGNER": "研发设计师",
    "PM": "项目经理",
    "BUYER": "采购员",
    "WAREHOUSE": "仓管员",
}


def _record_admin_audit(conn, admin: dict, action_type: str, target_ids, target_usernames, detail: str = ""):
    """记录账号治理审计日志（严禁写入任何密码明文/密文）"""
    if isinstance(target_ids, (list, tuple, set)):
        t_ids = ",".join(str(x) for x in target_ids)
    else:
        t_ids = str(target_ids or "")
    if isinstance(target_usernames, (list, tuple, set)):
        t_names = ",".join(str(x) for x in target_usernames)
    else:
        t_names = str(target_usernames or "")
    conn.execute(
        """
        INSERT INTO admin_audit_log (
            action_type, actor_id, actor_username, actor_name,
            target_ids, target_usernames, detail, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(action_type or ""),
            int((admin or {}).get("id") or 0),
            str((admin or {}).get("username") or ""),
            str((admin or {}).get("real_name") or ""),
            t_ids,
            t_names,
            str(detail or ""),
            now_str(),
        ),
    )


def _upsert_users_from_lines(lines: str, default_password: str, admin: dict) -> dict:
    """内部行解析与 sys_user upsert 逻辑：登录名,姓名,部门,角色,SAP账号,SAP密码(可选)"""
    role_map = {
        "设计师": "DESIGNER", "研发": "DESIGNER", "研发设计师": "DESIGNER", "DESIGNER": "DESIGNER",
        "管理员": "ENGINEER_ADMIN", "物料工程师": "ENGINEER_ADMIN", "物料管理工程师": "ENGINEER_ADMIN", "ENGINEER_ADMIN": "ENGINEER_ADMIN",
        "系统管理员": "ADMIN", "ADMIN": "ADMIN",
        "项目经理": "PM", "PM": "PM",
        "采购": "BUYER", "采购员": "BUYER", "BUYER": "BUYER",
        "仓管": "WAREHOUSE", "仓库": "WAREHOUSE", "仓管员": "WAREHOUSE", "WAREHOUSE": "WAREHOUSE",
    }
    actor_role = str((admin or {}).get("role") or "").upper()
    ts = now_str()
    created, updated, errors = 0, 0, []
    with db_write() as conn:
        for idx, raw in enumerate((lines or "").splitlines(), start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.replace("，", ",").replace("\t", ",").split(",")]
            if len(parts) < 2:
                errors.append(f"第{idx}行格式不足(至少需要 登录名,姓名)")
                continue
            uname = parts[0]
            rname = parts[1]
            dept = parts[2] if len(parts) > 2 else ""
            role_raw = parts[3] if len(parts) > 3 and parts[3] else "DESIGNER"
            role = role_map.get(role_raw.upper(), role_map.get(role_raw, "DESIGNER"))
            sap_u = parts[4] if len(parts) > 4 else ""
            sap_p = parts[5] if len(parts) > 5 else ""
            if sap_p and not sap_u:
                errors.append(f"第{idx}行({uname})：未填写 SAP 账号时禁止写入 SAP 密码")
                continue
            enc = encrypt_sap_password(sap_p) if (sap_p and sap_u) else ""

            exists = conn.execute("SELECT id, role FROM sys_user WHERE LOWER(username) = LOWER(?)", (uname,)).fetchone()
            if actor_role != "ENGINEER_ADMIN":
                if exists and str(exists["role"] or "").upper() == "ENGINEER_ADMIN":
                    errors.append(f"第{idx}行({uname})：无权覆盖工程师管理员（ENGINEER_ADMIN）账号")
                    continue
                if role == "ENGINEER_ADMIN":
                    errors.append(f"第{idx}行({uname})：无权将账号角色设为工程师管理员（ENGINEER_ADMIN）")
                    continue

            if exists:
                if enc:
                    conn.execute(
                        "UPDATE sys_user SET real_name=?, dept=?, role=?, sap_username=?, sap_password_enc=?, updated_at=? WHERE id=?",
                        (rname, dept, role, sap_u, enc, ts, exists["id"]),
                    )
                elif not sap_u:
                    conn.execute(
                        "UPDATE sys_user SET real_name=?, dept=?, role=?, sap_username='', sap_password_enc='', updated_at=? WHERE id=?",
                        (rname, dept, role, ts, exists["id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE sys_user SET real_name=?, dept=?, role=?, sap_username=?, updated_at=? WHERE id=?",
                        (rname, dept, role, sap_u, ts, exists["id"]),
                    )
                updated += 1
            else:
                conn.execute(
                    """
                    INSERT INTO sys_user (username, password_hash, real_name, dept, role, sap_username, sap_password_enc, sap_client, is_active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, '800', 1, ?, ?)
                    """,
                    (uname, hash_login_password(default_password or "123456"), rname, dept, role, sap_u, enc, ts, ts),
                )
                created += 1
    return {"created": created, "updated": updated, "errors": errors}


@app.post("/api/admin/users/batch-excel")
def batch_create_users_excel(file: UploadFile = File(...), admin: dict = Depends(require_admin)):
    _validate_upload_filename(file.filename)
    content = file.file.read()
    try:
        df = pd.read_excel(io.BytesIO(content), dtype=str)
    except (zipfile.BadZipFile, OSError, ValueError, KeyError, Exception):
        raise HTTPException(status_code=400, detail=_EXCEL_PARSE_ERROR_MSG)
    lines = []
    for _, r in df.iterrows():
        u = clean_str(r.get("登录名") or r.get("username"))
        n = clean_str(r.get("姓名") or r.get("real_name"))
        if not u or not n:
            continue
        d = clean_str(r.get("部门") or r.get("dept"))
        role = clean_str(r.get("角色") or r.get("role") or "DESIGNER")
        su = clean_str(r.get("SAP账号") or r.get("sap_username"))
        sp = clean_str(r.get("SAP密码") or r.get("sap_password"))
        lines.append(f"{u},{n},{d},{role},{su},{sp}")
    return _upsert_users_from_lines("\n".join(lines), "123456", admin)


@app.get("/api/admin/users/template")
def download_user_template(admin: dict = Depends(require_admin)):
    df = pd.DataFrame([
        {"登录名": "zhangsan", "姓名": "张三", "部门": "键合机械部", "角色": "设计师", "SAP账号": "3300MM021", "SAP密码": ""},
        {"登录名": "lisi", "姓名": "李四", "部门": "电气部", "角色": "设计师", "SAP账号": "3300MM022", "SAP密码": ""},
    ])
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, index=False, sheet_name="批量账号导入模版")
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=pmcs_users_template.xlsx"},
    )


@app.get("/api/admin/users/export")
def export_users_excel(admin: dict = Depends(require_admin)):
    """导出全量平台账号（严禁查询/导出 password_hash 与 sap_password_enc）"""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    with db_read() as conn:
        rows = conn.execute(
            """
            SELECT id, username, real_name, dept, org_unit_name, org_unit_code, company_code,
                   sap_applicant_id, hr_user_id, sap_dept_code, role, sap_username,
                   (COALESCE(sap_password_enc, '') != '') AS has_sap_pwd, is_active, created_at
            FROM sys_user
            ORDER BY id ASC
            """
        ).fetchall()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "平台账号清单"

    headers = [
        ("登录名", 18),
        ("姓名", 16),
        ("部门", 18),
        ("所属单位名称", 22),
        ("所属单位代码", 16),
        ("公司代码", 12),
        ("人员ID", 14),
        ("HR人员ID", 16),
        ("申请部门代码", 16),
        ("角色", 16),
        ("SAP账号", 16),
        ("SAP密码状态", 14),
        ("启用状态", 12),
        ("创建时间", 20),
    ]
    header_font = Font(bold=True, color="1F2937")
    header_fill = PatternFill(start_color="F3F4F6", end_color="F3F4F6", fill_type="solid")
    for col_idx, (title, width) in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=title)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        col_letter = openpyxl.utils.get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = width
    ws.freeze_panes = "A2"

    for row_idx, r in enumerate(rows, start=2):
        role_code = str(r["role"] or "")
        role_cn = _ROLE_LABEL_CN.get(role_code, role_code)
        vals = [
            r["username"] or "",
            r["real_name"] or "",
            r["dept"] or "",
            r["org_unit_name"] or "",
            r["org_unit_code"] or "",
            r["company_code"] or "",
            r["sap_applicant_id"] or "",
            r["hr_user_id"] or "",
            r["sap_dept_code"] or "",
            role_cn,
            r["sap_username"] or "",
            "已存密" if r["has_sap_pwd"] else "未设置",
            "启用" if r["is_active"] else "已停用",
            r["created_at"] or "",
        ]
        for col_idx, val in enumerate(vals, start=1):
            ws.cell(row=row_idx, column=col_idx, value=_sanitize_excel_cell(str(val)))

    with db_write() as conn:
        _record_admin_audit(
            conn,
            admin,
            "EXPORT_USERS",
            "",
            "",
            f"导出全量平台账号 {len(rows)} 条",
        )

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = f"pmcs_users_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={fname}"},
    )


class BatchResetPwdReq(BaseModel):
    user_ids: list[int]
    new_password: str


@app.post("/api/admin/users/batch-reset-password")
def batch_reset_users_password(req: BatchResetPwdReq, admin: dict = Depends(require_admin)):
    clean_ids = list(dict.fromkeys(
        int(x) for x in (req.user_ids or [])
        if not isinstance(x, bool) and isinstance(x, int) and x > 0
    ))
    if not clean_ids:
        raise HTTPException(status_code=400, detail="请至少选择一个有效账号")
    new_pwd = (req.new_password or "").strip()
    if len(new_pwd) < 4:
        raise HTTPException(status_code=400, detail="新密码长度不能少于 4 位")
    actor_role = str(admin.get("role") or "").upper()
    ts = now_str()
    ph = ",".join("?" for _ in clean_ids)
    with db_write() as conn:
        targets = conn.execute(
            f"SELECT id, username, role FROM sys_user WHERE id IN ({ph}) ORDER BY id ASC",
            clean_ids,
        ).fetchall()
        found_ids = {int(r["id"]) for r in targets}
        missing = [i for i in clean_ids if i not in found_ids]
        if missing:
            raise HTTPException(status_code=404, detail=f"部分目标账号不存在: {missing}")
        if actor_role != "ENGINEER_ADMIN":
            if any(str(r["role"] or "").upper() == "ENGINEER_ADMIN" for r in targets):
                raise HTTPException(status_code=403, detail="仅工程师管理员（ENGINEER_ADMIN）可批量重置工程师管理员账号密码")
        for r in targets:
            pwd_hash = hash_login_password(new_pwd)
            conn.execute(
                "UPDATE sys_user SET password_hash = ?, updated_at = ? WHERE id = ?",
                (pwd_hash, ts, int(r["id"])),
            )
        t_ids = [int(r["id"]) for r in targets]
        t_names = [str(r["username"]) for r in targets]
        _record_admin_audit(
            conn,
            admin,
            "BATCH_RESET_PASSWORD",
            t_ids,
            t_names,
            f"批量重置 {len(targets)} 个账号登录密码",
        )
    return {"ok": True, "updated": len(targets), "usernames": t_names}


class BatchDeleteUsersReq(BaseModel):
    user_ids: list[int]


def _delete_users_tx(conn, target_ids: list[int], admin: dict, action_type: str) -> dict:
    clean_ids = list(dict.fromkeys(
        int(x) for x in (target_ids or [])
        if not isinstance(x, bool) and isinstance(x, int) and x > 0
    ))
    if not clean_ids:
        raise HTTPException(status_code=400, detail="请至少选择一个有效账号")
    if int(admin["id"]) in clean_ids:
        raise HTTPException(status_code=400, detail="禁止删除当前登录账号")
    ph = ",".join("?" for _ in clean_ids)
    targets = conn.execute(
        f"SELECT id, username, role, is_active FROM sys_user WHERE id IN ({ph}) ORDER BY id ASC",
        clean_ids,
    ).fetchall()
    found_ids = {int(r["id"]) for r in targets}
    missing = [i for i in clean_ids if i not in found_ids]
    if missing:
        raise HTTPException(status_code=404, detail=f"部分目标账号不存在: {missing}")
    actor_role = str(admin.get("role") or "").upper()
    if actor_role != "ENGINEER_ADMIN":
        if any(str(r["role"] or "").upper() == "ENGINEER_ADMIN" for r in targets):
            raise HTTPException(status_code=403, detail="仅工程师管理员（ENGINEER_ADMIN）可删除工程师管理员账号")
    del_active_ea = sum(
        1 for r in targets
        if str(r["role"] or "").upper() == "ENGINEER_ADMIN" and int(r["is_active"] or 0) == 1
    )
    if del_active_ea > 0:
        total_active_ea = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM sys_user WHERE role = 'ENGINEER_ADMIN' AND is_active = 1"
            ).fetchone()["c"] or 0
        )
        if total_active_ea - del_active_ea < 1:
            raise HTTPException(status_code=400, detail="系统至少需保留 1 个启用状态的工程师管理员（ENGINEER_ADMIN）")
    rpa_hits = conn.execute(
        f"SELECT DISTINCT user_id FROM sap_rpa_queue WHERE user_id IN ({ph}) AND status IN ('PENDING','QUEUED','RUNNING')",
        clean_ids,
    ).fetchall()
    permit_hits = conn.execute(
        f"SELECT DISTINCT applicant_id FROM issue_permit WHERE applicant_id IN ({ph}) AND status IN ('LOCKED','QUEUED','RUNNING')",
        clean_ids,
    ).fetchall()
    blocked_ids = {int(r["user_id"]) for r in rpa_hits} | {int(r["applicant_id"]) for r in permit_hits}
    if blocked_ids:
        blocked_names = [str(r["username"]) for r in targets if int(r["id"]) in blocked_ids]
        raise HTTPException(
            status_code=400,
            detail=f"以下账号存在在途领料单或 SAP 自动任务，禁止删除：{', '.join(blocked_names)}",
        )
    conn.execute(f"DELETE FROM sys_user WHERE id IN ({ph})", clean_ids)
    t_ids = [int(r["id"]) for r in targets]
    t_names = [str(r["username"]) for r in targets]
    _record_admin_audit(
        conn,
        admin,
        action_type,
        t_ids,
        t_names,
        f"删除 {len(targets)} 个平台账号",
    )
    return {"ok": True, "deleted": len(targets), "usernames": t_names}


@app.post("/api/admin/users/batch-delete")
def batch_delete_users(req: BatchDeleteUsersReq, admin: dict = Depends(require_admin)):
    with db_write() as conn:
        return _delete_users_tx(conn, req.user_ids, admin, "BATCH_DELETE_USER")


@app.delete("/api/admin/users/{uid:int}")
def delete_user(uid: int, admin: dict = Depends(require_admin)):
    with db_write() as conn:
        return _delete_users_tx(conn, [uid], admin, "DELETE_USER")


class UserToggleReq(BaseModel):
    real_name: Optional[str] = None
    dept: Optional[str] = None
    is_active: Optional[int] = None
    role: Optional[str] = None
    reset_password: Optional[str] = None
    sap_username: Optional[str] = None
    sap_password: Optional[str] = None
    clear_sap_password: Optional[bool] = False
    sap_applicant_id: Optional[str] = None
    hr_user_id: Optional[str] = None
    sap_dept_code: Optional[str] = None
    org_unit_code: Optional[str] = None
    org_unit_name: Optional[str] = None
    company_code: Optional[str] = None
    can_print_all_permits: Optional[int] = None


UserUpdateReq = UserToggleReq


@app.put("/api/admin/users/{uid:int}")
def update_user(uid: int, req: UserToggleReq, admin: dict = Depends(require_admin)):
    ts = now_str()
    actor_role = str(admin.get("role") or "").upper()
    with db_write() as conn:
        target = conn.execute(
            "SELECT id, username, role, is_active, sap_username, sap_password_enc FROM sys_user WHERE id=?",
            (uid,),
        ).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="用户不存在")
        target_role = str(target["role"] or "").upper()
        target_active = int(target["is_active"] or 0)
        if actor_role != "ENGINEER_ADMIN":
            if target_role == "ENGINEER_ADMIN":
                raise HTTPException(status_code=403, detail="仅工程师管理员（ENGINEER_ADMIN）可修改工程师管理员账号")
            if req.role is not None and req.role == "ENGINEER_ADMIN":
                raise HTTPException(status_code=403, detail="仅工程师管理员（ENGINEER_ADMIN）可将用户角色设为 ENGINEER_ADMIN")
        will_deactivate = req.is_active is not None and req.is_active == 0
        will_demote = req.role is not None and req.role != "ENGINEER_ADMIN"
        if target_role == "ENGINEER_ADMIN" and target_active == 1 and (will_deactivate or will_demote):
            active_ea_cnt = conn.execute(
                "SELECT COUNT(*) AS c FROM sys_user WHERE role = 'ENGINEER_ADMIN' AND is_active = 1"
            ).fetchone()["c"]
            if int(active_ea_cnt or 0) <= 1:
                raise HTTPException(status_code=400, detail="系统至少需保留一个处于启用状态的工程师管理员（ENGINEER_ADMIN）")
        # SAP 凭据防误填与一致性前置校验（在写入任何字段前拦截）
        final_sap_user = (
            req.sap_username.strip()
            if req.sap_username is not None
            else (target["sap_username"] or "").strip()
        )
        if (not req.clear_sap_password) and req.sap_password and (not final_sap_user):
            raise HTTPException(
                status_code=400,
                detail="填写 SAP 密码前必须先填写 SAP 账号！请勿将 PMCS 平台登录密码填到 SAP 密码栏",
            )
        if req.hr_user_id is not None:
            hr_clean = req.hr_user_id.strip()
            if hr_clean:
                dup_hr = conn.execute(
                    "SELECT id, username FROM sys_user WHERE LOWER(hr_user_id) = LOWER(?) AND id != ? LIMIT 1",
                    (hr_clean, uid),
                ).fetchone()
                if dup_hr:
                    raise HTTPException(status_code=400, detail=f"HR 人员 ID「{hr_clean}」已被账号 {dup_hr['username']} 占用")
        if req.reset_password is not None and req.reset_password != "":
            if len(req.reset_password.strip()) < 4:
                raise HTTPException(status_code=400, detail="PMCS 平台登录密码至少需要 4 位")
        if req.real_name is not None:
            rn = req.real_name.strip()
            if not rn:
                raise HTTPException(status_code=400, detail="工程师姓名不能为空")
            if len(rn) > 64:
                raise HTTPException(status_code=400, detail="工程师姓名长度不能超过 64 个字符")
            conn.execute("UPDATE sys_user SET real_name=?, updated_at=? WHERE id=?", (rn, ts, uid))
        if req.dept is not None:
            conn.execute("UPDATE sys_user SET dept=?, updated_at=? WHERE id=?", (req.dept.strip(), ts, uid))
        if req.is_active is not None:
            if req.is_active not in (0, 1):
                raise HTTPException(status_code=400, detail="is_active 仅支持 0 或 1")
            if int(uid) == int(admin["id"]) and req.is_active == 0:
                raise HTTPException(status_code=400, detail="禁止管理员停用自身账号")
            conn.execute("UPDATE sys_user SET is_active=?, updated_at=? WHERE id=?", (req.is_active, ts, uid))
        if req.role is not None:
            if req.role not in VALID_ROLES:
                raise HTTPException(status_code=400, detail=f"非法角色：{req.role}")
            conn.execute("UPDATE sys_user SET role=?, updated_at=? WHERE id=?", (req.role, ts, uid))
        if req.reset_password is not None and req.reset_password != "":
            conn.execute(
                "UPDATE sys_user SET password_hash=?, updated_at=? WHERE id=?",
                (hash_login_password(req.reset_password), ts, uid),
            )
            _record_admin_audit(
                conn,
                admin,
                "RESET_PASSWORD",
                [uid],
                [str(target["username"])],
                "管理员重置单账号登录密码",
            )
        if req.sap_username is not None:
            conn.execute("UPDATE sys_user SET sap_username=?, updated_at=? WHERE id=?", (final_sap_user, ts, uid))
        if req.clear_sap_password:
            conn.execute("UPDATE sys_user SET sap_password_enc='', updated_at=? WHERE id=?", (ts, uid))
        elif req.sap_password:
            conn.execute("UPDATE sys_user SET sap_password_enc=?, updated_at=? WHERE id=?", (encrypt_sap_password(req.sap_password), ts, uid))
        elif req.sap_username is not None and final_sap_user == "":
            conn.execute("UPDATE sys_user SET sap_password_enc='', updated_at=? WHERE id=?", (ts, uid))
        for fld in ("sap_applicant_id", "hr_user_id", "sap_dept_code", "org_unit_code", "org_unit_name", "company_code"):
            val = getattr(req, fld, None)
            if val is not None:
                conn.execute(f"UPDATE sys_user SET {fld}=?, updated_at=? WHERE id=?", (val.strip(), ts, uid))
        if req.can_print_all_permits is not None:
            v_print = 1 if int(req.can_print_all_permits) else 0
            conn.execute("UPDATE sys_user SET can_print_all_permits=?, updated_at=? WHERE id=?", (v_print, ts, uid))
            _record_admin_audit(
                conn,
                admin,
                "USER_PRINT_ALL_PERM",
                [uid],
                [str(target["username"])],
                f"{'开启' if v_print else '关闭'}跨人查看并打印全员领料单 PDF/纸质单权限",
            )
    return {"ok": True}


@app.post("/api/admin/users/import-personnel")
def import_personnel_list(file: UploadFile = File(...), admin: dict = Depends(require_admin)):
    """导入《人员清单_3300.xlsx》：自动解析人员ID/HR人员ID/申请部门/所属单位/公司，并兼容 PMCS批量建号导入表，按 HR人员ID 或 姓名一键匹配/新建账号"""
    import openpyxl

    _validate_upload_filename(file.filename)
    raw = file.file.read()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except (zipfile.BadZipFile, OSError, ValueError, KeyError, Exception):
        raise HTTPException(status_code=400, detail=_EXCEL_PARSE_ERROR_MSG)
    ts = now_str()
    default_pwd_hash = hash_login_password("123456")

    def _s(v):
        if v is None:
            return ""
        s = str(v).strip()
        return s[:-2] if s.endswith(".0") and s[:-2].isdigit() else s

    sap_by_uname = {}
    sap_by_name = {}
    if "PMCS批量建号导入表" in wb.sheetnames:
        ws2 = wb["PMCS批量建号导入表"]
        rows2 = list(ws2.iter_rows(values_only=True))
        if rows2:
            hdr2 = [_s(c) for c in rows2[0]]
            idx2 = {h: i for i, h in enumerate(hdr2)}
            for r in rows2[1:]:
                u_login = _s(r[idx2["登录名"]]) if "登录名" in idx2 and idx2["登录名"] < len(r) else ""
                u_name = _s(r[idx2["姓名"]]) if "姓名" in idx2 and idx2["姓名"] < len(r) else ""
                u_sap = _s(r[idx2["SAP账号"]]) if "SAP账号" in idx2 and idx2["SAP账号"] < len(r) else ""
                u_pwd = _s(r[idx2["SAP密码"]]) if "SAP密码" in idx2 and idx2["SAP密码"] < len(r) else ""
                u_role = _s(r[idx2["角色"]]) if "角色" in idx2 and idx2["角色"] < len(r) else ""
                if u_login:
                    sap_by_uname[u_login.lower()] = (u_sap, u_pwd, u_role)
                if u_name:
                    sap_by_name[u_name] = (u_sap, u_pwd, u_role)

    ws_name = "人员清单" if "人员清单" in wb.sheetnames else wb.sheetnames[0]
    ws = wb[ws_name]
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if not rows or len(rows) < 2:
        raise HTTPException(status_code=400, detail="人员清单文件为空或缺少数据行")

    hdr = [_s(c) for c in rows[0]]
    col = {h: i for i, h in enumerate(hdr)}
    if "人员ID" not in col or "人员姓名" not in col:
        raise HTTPException(status_code=400, detail="未识别到「人员ID」「人员姓名」列，请上传标准《人员清单_3300.xlsx》")

    def _get(r, key):
        i = col.get(key)
        return _s(r[i]) if (i is not None and i < len(r)) else ""

    actor_role = str(admin.get("role") or "").upper()
    updated, created = 0, 0
    warnings: list[str] = []
    affected_ids: list[int] = []
    affected_names: list[str] = []
    with db_write() as conn:
        for r in rows[1:]:
            app_id = _get(r, "人员ID")
            hr_id = _get(r, "HR人员ID")
            name = _get(r, "人员姓名")
            dept_code = _get(r, "申请部门")
            dept_desc = _get(r, "申请部门描述")
            org_code = _get(r, "所属单位")
            org_name = _get(r, "所属单位名称")
            comp_code = _get(r, "公司") or "3300"
            if not app_id and not name:
                continue

            extra = sap_by_uname.get(hr_id.lower()) or sap_by_name.get(name) or ("", "", "")
            sap_u, sap_p, _ = extra
            sap_p_enc = encrypt_sap_password(sap_p) if (sap_p and sap_u) else ""

            ex = None
            if hr_id:
                ex = conn.execute(
                    "SELECT id, username, role, sap_username, sap_password_enc FROM sys_user WHERE LOWER(hr_user_id)=LOWER(?) LIMIT 1",
                    (hr_id,),
                ).fetchone()
                if not ex:
                    ex = conn.execute(
                        "SELECT id, username, role, sap_username, sap_password_enc FROM sys_user WHERE LOWER(username)=LOWER(?) LIMIT 1",
                        (hr_id,),
                    ).fetchone()
            if not ex and name:
                name_rows = conn.execute(
                    "SELECT id, username, role, sap_username, sap_password_enc FROM sys_user WHERE real_name=?",
                    (name,),
                ).fetchall()
                if len(name_rows) > 1:
                    warnings.append(f"姓名「{name}」命中 {len(name_rows)} 条同名账号且无匹配 HR ID，已跳过以免误覆盖")
                    continue
                if len(name_rows) == 1:
                    ex = name_rows[0]

            if ex:
                if actor_role != "ENGINEER_ADMIN" and str(ex["role"] or "").upper() == "ENGINEER_ADMIN":
                    warnings.append(f"账号 {ex['username']} 为工程师管理员（ENGINEER_ADMIN），无权修改，已跳过")
                    continue
                eff_sap_u = (ex["sap_username"] or "").strip() or sap_u
                eff_sap_p_enc = sap_p_enc if (eff_sap_u and sap_p_enc) else ""
                conn.execute(
                    """
                    UPDATE sys_user
                    SET sap_applicant_id=?, hr_user_id=?, sap_dept_code=?,
                        dept=CASE WHEN ?!='' THEN ? ELSE dept END,
                        org_unit_code=?, org_unit_name=?, company_code=?,
                        sap_username=CASE WHEN sap_username='' AND ?!='' THEN ? ELSE sap_username END,
                        sap_password_enc=CASE WHEN sap_password_enc='' AND ?!='' THEN ? ELSE sap_password_enc END,
                        updated_at=?
                    WHERE id=?
                    """,
                    (app_id, hr_id, dept_code, dept_desc, dept_desc, org_code, org_name, comp_code, sap_u, sap_u, eff_sap_p_enc, eff_sap_p_enc, ts, ex["id"]),
                )
                updated += 1
                affected_ids.append(int(ex["id"]))
                affected_names.append(str(ex["username"]))
            else:
                uname = hr_id or f"u_{app_id}"
                if conn.execute("SELECT 1 FROM sys_user WHERE LOWER(username)=LOWER(?) LIMIT 1", (uname,)).fetchone():
                    warnings.append(f"登录名「{uname}」已存在（忽略大小写），已跳过新建")
                    continue
                new_pwd_hash = hash_login_password("123456")
                cur = conn.execute(
                    """
                    INSERT INTO sys_user (
                        username, password_hash, real_name, dept, role,
                        sap_username, sap_password_enc, sap_client,
                        sap_applicant_id, hr_user_id, sap_dept_code, org_unit_code, org_unit_name, company_code,
                        is_active, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'DESIGNER', ?, ?, '800', ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (uname, new_pwd_hash, name or uname, dept_desc, sap_u, sap_p_enc, app_id, hr_id, dept_code, org_code, org_name, comp_code, ts, ts),
                )
                created += 1
                if cur.lastrowid:
                    affected_ids.append(int(cur.lastrowid))
                affected_names.append(uname)
        _record_admin_audit(
            conn,
            admin,
            "IMPORT_PERSONNEL",
            affected_ids[:50],
            affected_names[:50],
            f"导入人员清单({ws_name})：新建 {created}，更新 {updated}，跳过警告 {len(warnings)}",
        )
    return {"ok": True, "updated": updated, "created": created, "warnings": warnings, "sheet": ws_name}


@app.get("/api/admin/role-permissions")
def get_admin_role_permissions(admin: dict = Depends(require_admin)):
    cfg = load_config()
    rp = cfg.get("role_permissions") or DEFAULT_ROLE_PERMS
    return {"role_permissions": rp, "all_modules": ALL_MODULES}


class UpdateRolePermsReq(BaseModel):
    role_permissions: dict[str, list[str]]


@app.put("/api/admin/role-permissions")
def update_admin_role_permissions(req: UpdateRolePermsReq, admin: dict = Depends(require_admin)):
    if not isinstance(req.role_permissions, dict) or not req.role_permissions:
        raise HTTPException(status_code=400, detail="角色权限配置不能为空")
    cfg = load_config()
    cleaned = {k: list(v) for k, v in DEFAULT_ROLE_PERMS.items()}
    existing_rp = cfg.get("role_permissions")
    if isinstance(existing_rp, dict):
        for role, mods in existing_rp.items():
            if role not in ("ENGINEER_ADMIN", "ADMIN") and isinstance(mods, list):
                cleaned[role] = [m for m in mods if m in ALL_MODULES]
    for role, mods in req.role_permissions.items():
        if role in ("ENGINEER_ADMIN", "ADMIN"):
            cleaned[role] = list(ALL_MODULES)
        elif isinstance(mods, list):
            cleaned[role] = [m for m in mods if m in ALL_MODULES]
    cleaned["ENGINEER_ADMIN"] = list(ALL_MODULES)
    cleaned["ADMIN"] = list(ALL_MODULES)
    cfg["role_permissions"] = cleaned
    save_config(cfg)
    with db_write() as conn:
        _record_admin_audit(
            conn, admin, "ROLE_PERM_UPDATE", "", ",".join(sorted(req.role_permissions.keys())),
            f"更新角色模块权限：{sorted(req.role_permissions.keys())}",
        )
    return {"ok": True, "role_permissions": cleaned}


# ==================== Dashboard ====================
def _compute_data_health(conn, cfg: dict | None = None) -> dict:
    """统计 Excel 数据源新鲜度（过期预警）与 SAP 领料缺失主数据映射情况"""
    c = cfg or load_config()
    threshold_h = max(1, int(c.get("sync_stale_alert_hours") or 24))
    now_dt = datetime.now()

    def _source_status(key: str, label: str, keywords: tuple[str, ...]) -> dict:
        rows = conn.execute("SELECT file_type, file_name, ingested_at FROM file_ingest_log ORDER BY id DESC LIMIT 120").fetchall()
        matched = None
        for r in rows:
            hay = f"{r['file_type'] or ''} {r['file_name'] or ''}".lower()
            if any(k in hay for k in keywords):
                matched = dict(r)
                break
        if not matched or not matched.get("ingested_at"):
            return {
                "key": key,
                "label": label,
                "file_name": "",
                "ingested_at": "",
                "hours_ago": None,
                "is_stale": True,
                "reason": "尚未导入过该数据源",
            }
        ing_str = str(matched["ingested_at"]).strip()
        hours_ago = None
        try:
            dt = datetime.strptime(ing_str[:19], "%Y-%m-%d %H:%M:%S")
            hours_ago = round(max(0.0, (now_dt - dt).total_seconds() / 3600.0), 1)
        except Exception:
            hours_ago = None
        is_stale = (hours_ago is None) or (hours_ago >= threshold_h)
        return {
            "key": key,
            "label": label,
            "file_name": matched.get("file_name") or "",
            "ingested_at": ing_str,
            "hours_ago": hours_ago,
            "is_stale": is_stale,
            "reason": f"已超过 {threshold_h} 小时未刷新" if is_stale else "正常",
        }

    sources = [
        _source_status("material_summary", "物料库存与领料汇总", ("material", "物料", "主数据", "stock", "picking", "ai-material")),
        _source_status("purchase_list", "采购在途与到货清单", ("purchase", "采购", "po", "在途")),
    ]
    mdm_row = conn.execute(
        """
        SELECT COUNT(*) AS row_cnt, COUNT(DISTINCT s.sap_code) AS code_cnt
        FROM sap_picking_records s
        LEFT JOIN mdm_material_map m ON m.sap_code = s.sap_code
        WHERE m.sap_code IS NULL AND COALESCE(s.sap_code, '') != ''
        """
    ).fetchone()
    stock_mdm_row = conn.execute(
        """
        SELECT COUNT(*) AS row_cnt, COUNT(DISTINCT s.sap_code) AS code_cnt
        FROM sap_stock_snapshot s
        LEFT JOIN mdm_material_map m ON m.sap_code = s.sap_code
        WHERE m.sap_code IS NULL AND COALESCE(s.sap_code, '') != ''
        """
    ).fetchone()
    return {
        "stale_threshold_hours": threshold_h,
        "has_stale": any(s["is_stale"] for s in sources),
        "sources": sources,
        "missing_mdm": {
            "rows": int(mdm_row["row_cnt"] or 0) if mdm_row else 0,
            "distinct_codes": int(mdm_row["code_cnt"] or 0) if mdm_row else 0,
        },
        "stock_missing_mdm": {
            "rows": int(stock_mdm_row["row_cnt"] or 0) if stock_mdm_row else 0,
            "distinct_codes": int(stock_mdm_row["code_cnt"] or 0) if stock_mdm_row else 0,
        },
    }


_SNAPSHOT_CACHE_LOCK = threading.Lock()
_SNAPSHOT_CACHE: dict[tuple, tuple[float, object]] = {}


def _get_snapshot_cached(conn, cache_key: tuple, builder, ttl_sec: float = 30.0):
    """零过期风险的快照聚合缓存：以 (DB路径, file_ingest_log最大ID, key) 为键，数据一导入即刻自动失效"""
    try:
        ingest_row = conn.execute("SELECT COALESCE(MAX(id), 0) AS mx FROM file_ingest_log").fetchone()
        ingest_id = int(ingest_row["mx"] or 0) if ingest_row else 0
    except Exception:
        ingest_id = 0
    full_key = (str(_db_mod.DB_PATH), ingest_id, cache_key)
    now_t = time.monotonic()
    with _SNAPSHOT_CACHE_LOCK:
        hit = _SNAPSHOT_CACHE.get(full_key)
        if hit is not None and (now_t - hit[0]) <= ttl_sec:
            return hit[1]
    val = builder()
    with _SNAPSHOT_CACHE_LOCK:
        if len(_SNAPSHOT_CACHE) > 64:
            _SNAPSHOT_CACHE.clear()
        _SNAPSHOT_CACHE[full_key] = (now_t, val)
    return val


def _build_sap_defaults_and_reserved(conn, cfg: dict) -> tuple[dict, list[str], list[str]]:
    reserved_projects = [r["project_code"] for r in conn.execute(
        "SELECT DISTINCT project_code FROM project_reservation WHERE project_code != '' AND remaining_qty > 0 ORDER BY project_code"
    ).fetchall()]
    recent_orders = _get_snapshot_cached(
        conn,
        ("recent_orders",),
        lambda: [dict(r) for r in conn.execute(
            "SELECT order_no, MAX(order_desc) AS order_desc, COUNT(*) AS cnt FROM sap_picking_records WHERE order_no != '' GROUP BY order_no ORDER BY cnt DESC LIMIT 12"
        ).fetchall()],
        ttl_sec=60.0,
    )
    picking_projects = cfg.get("picking_projects") or reserved_projects or ["HB", "FB"]
    plants = cfg.get("plants") or [cfg.get("default_plant", "3300")]
    picking_orders = cfg.get("picking_orders") or [{"order_no": o["order_no"], "desc": o["order_desc"], "project_code": ""} for o in recent_orders]
    sap_defaults = {
        "default_plant": cfg.get("default_plant", "3300"),
        "default_storage_loc": cfg.get("default_storage_loc", "1001"),
        "plants": plants,
        "picking_projects": picking_projects,
        "picking_orders": picking_orders,
        "default_movement_type": cfg.get("default_movement_type", "261"),
        "editable_movement_types": cfg.get("editable_movement_types", ["261", "201", "221", "311"]),
        "allow_edit_movement_type": cfg.get("allow_edit_movement_type", True),
        "recent_orders": recent_orders,
    }
    return sap_defaults, picking_projects, reserved_projects


@app.get("/api/dashboard/summary")
def dashboard_summary(storage_loc: str = "1001", user: dict = Depends(require_module("dashboard"))):
    with db_read() as conn:
        mat_cnt = conn.execute("SELECT COUNT(*) AS c FROM mdm_material_map").fetchone()["c"]
        if storage_loc and storage_loc != "ALL":
            inv_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_stock_snapshot WHERE storage_loc = ? AND sap_qty > 0", (storage_loc,)).fetchone()["c"]
            resv_cnt = conn.execute("SELECT COUNT(*) AS c FROM project_reservation WHERE storage_loc = ? AND remaining_qty > 0", (storage_loc,)).fetchone()["c"]
            shortage_resv = conn.execute(
                """
                SELECT COUNT(*) AS c FROM project_reservation r
                LEFT JOIN sap_stock_snapshot s ON r.sap_code = s.sap_code AND r.storage_loc = s.storage_loc
                WHERE r.storage_loc = ? AND r.remaining_qty > COALESCE(s.sap_qty, 0)
                """,
                (storage_loc,),
            ).fetchone()["c"]
            unposted_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_picking_records WHERE storage_loc = ? AND is_unposted_active = 1", (storage_loc,)).fetchone()["c"]
        else:
            inv_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_stock_snapshot WHERE sap_qty > 0").fetchone()["c"]
            resv_cnt = conn.execute("SELECT COUNT(*) AS c FROM project_reservation WHERE remaining_qty > 0").fetchone()["c"]
            shortage_resv = conn.execute(
                """
                SELECT COUNT(*) AS c FROM project_reservation r
                LEFT JOIN sap_stock_snapshot s ON r.sap_code = s.sap_code AND r.storage_loc = s.storage_loc
                WHERE r.remaining_qty > COALESCE(s.sap_qty, 0)
                """
            ).fetchone()["c"]
            unposted_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_picking_records WHERE is_unposted_active = 1").fetchone()["c"]

        open_po_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_po_open").fetchone()["c"]
        permit_cnt = conn.execute("SELECT COUNT(*) AS c FROM issue_audit_trail").fetchone()["c"]
        pending_borrow = conn.execute("SELECT COUNT(*) AS c FROM borrow_request WHERE status = 'PENDING'").fetchone()["c"]
        pending_print = conn.execute("SELECT COUNT(*) AS c FROM print_request WHERE status = 'PENDING'").fetchone()["c"]
        open_variance = conn.execute("SELECT COUNT(*) AS c FROM stock_variance_alert WHERE alert_status = 'OPEN'").fetchone()["c"]

        locs = [dict(r) for r in conn.execute(
            "SELECT storage_loc, MAX(storage_desc) AS storage_desc, COUNT(*) AS sku_cnt, SUM(CASE WHEN sap_qty > 0 THEN 1 ELSE 0 END) AS in_stock_cnt FROM sap_stock_snapshot GROUP BY storage_loc ORDER BY storage_loc"
        ).fetchall()]
        all_in_stock_sku = sum(int(x["in_stock_cnt"] or 0) for x in locs)
        all_unposted_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_picking_records WHERE is_unposted_active = 1").fetchone()["c"]
        total_picking_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_picking_records").fetchone()["c"]
        posted_picking_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_picking_records WHERE posted_flag = 'X'").fetchone()["c"]

        reserved_projects = [r["project_code"] for r in conn.execute(
            "SELECT DISTINCT project_code FROM project_reservation WHERE project_code != '' AND remaining_qty > 0 ORDER BY project_code"
        ).fetchall()]
        if storage_loc and storage_loc != "ALL":
            proj_resv_dist = [dict(r) for r in conn.execute(
                "SELECT project_code, COUNT(*) AS sku_cnt, ROUND(SUM(remaining_qty),2) AS total_qty FROM project_reservation WHERE remaining_qty > 0 AND storage_loc = ? GROUP BY project_code ORDER BY sku_cnt DESC",
                (storage_loc,),
            ).fetchall()]
            unposted_by_user = [dict(r) for r in conn.execute(
                "SELECT COALESCE(NULLIF(applicant_name,''), '未填写') AS applicant_name, COUNT(*) AS cnt, ROUND(SUM(pick_qty),2) AS total_qty FROM sap_picking_records WHERE is_unposted_active = 1 AND storage_loc = ? GROUP BY applicant_name ORDER BY cnt DESC LIMIT 6",
                (storage_loc,),
            ).fetchall()]
            recent_unposted = [dict(r) for r in conn.execute(
                "SELECT pk.*, COALESCE(m.design_code, '') AS design_code FROM sap_picking_records pk LEFT JOIN mdm_material_map m ON pk.sap_code = m.sap_code WHERE pk.is_unposted_active = 1 AND pk.storage_loc = ? ORDER BY pk.create_date DESC LIMIT 8",
                (storage_loc,),
            ).fetchall()]
        else:
            proj_resv_dist = [dict(r) for r in conn.execute(
                "SELECT project_code, COUNT(*) AS sku_cnt, ROUND(SUM(remaining_qty),2) AS total_qty FROM project_reservation WHERE remaining_qty > 0 GROUP BY project_code ORDER BY sku_cnt DESC"
            ).fetchall()]
            unposted_by_user = [dict(r) for r in conn.execute(
                "SELECT COALESCE(NULLIF(applicant_name,''), '未填写') AS applicant_name, COUNT(*) AS cnt, ROUND(SUM(pick_qty),2) AS total_qty FROM sap_picking_records WHERE is_unposted_active = 1 GROUP BY applicant_name ORDER BY cnt DESC LIMIT 6"
            ).fetchall()]
            recent_unposted = [dict(r) for r in conn.execute(
                "SELECT pk.*, COALESCE(m.design_code, '') AS design_code FROM sap_picking_records pk LEFT JOIN mdm_material_map m ON pk.sap_code = m.sap_code WHERE pk.is_unposted_active = 1 ORDER BY pk.create_date DESC LIMIT 8"
            ).fetchall()]
        po_proj_dist = [dict(r) for r in conn.execute(
            "SELECT project_code, COUNT(*) AS row_cnt, ROUND(SUM(open_qty),2) AS total_qty FROM sap_po_open WHERE project_code != '' GROUP BY project_code ORDER BY row_cnt DESC LIMIT 6"
        ).fetchall()]
        monthly_picking = [dict(r) for r in conn.execute(
            """
            SELECT substr(create_date, 1, 7) AS ym,
                   COUNT(*) AS total_cnt,
                   SUM(CASE WHEN posted_flag = 'X' THEN 1 ELSE 0 END) AS posted_cnt,
                   SUM(CASE WHEN storage_loc = '1001' THEN 1 ELSE 0 END) AS loc_1001,
                   SUM(CASE WHEN storage_loc = '1004' THEN 1 ELSE 0 END) AS loc_1004
            FROM sap_picking_records
            WHERE length(create_date) >= 7
            GROUP BY ym
            ORDER BY ym ASC
            """
        ).fetchall()]
        recent_logs = [dict(r) for r in conn.execute("SELECT * FROM file_ingest_log ORDER BY id DESC LIMIT 6").fetchall()]

        cfg = load_config()
        sap_defaults, picking_projects, reserved_projects = _build_sap_defaults_and_reserved(conn, cfg)
        data_health = _compute_data_health(conn, cfg)

    return {
        "data_health": data_health,
        "sap_defaults": sap_defaults,
        "reserved_projects": reserved_projects,
        "kpi": {
            "material_count": mat_cnt,
            "in_stock_sku": inv_cnt,
            "all_in_stock_sku": all_in_stock_sku,
            "reserved_sku": resv_cnt,
            "shortage_reserved_sku": shortage_resv,
            "open_po_rows": open_po_cnt,
            "unposted_picking": unposted_cnt,
            "all_unposted_picking": all_unposted_cnt,
            "total_picking_count": total_picking_cnt,
            "posted_picking_count": posted_picking_cnt,
            "permit_count": permit_cnt,
            "pending_borrow": pending_borrow,
            "pending_print": pending_print,
            "open_variance": open_variance,
        },
        "storage_locs": locs,
        "projects": picking_projects,
        "proj_resv_dist": proj_resv_dist,
        "po_proj_dist": po_proj_dist,
        "unposted_by_user": unposted_by_user,
        "monthly_picking": monthly_picking,
        "recent_logs": recent_logs,
        "recent_unposted": recent_unposted,
    }


def _parse_col_filters(raw: str) -> dict[str, list[str]]:
    if not raw or not raw.strip():
        return {}
    try:
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            return {}
        out: dict[str, list[str]] = {}
        for k, v in obj.items():
            if isinstance(v, list):
                out[str(k)] = [str(x) for x in v]
        return out
    except Exception:
        return {}


# ==================== Material Search & Detail ====================
@app.get("/api/materials/search")
def search_materials(
    q: str = "",
    storage_loc: str = "1001",
    project_code: str = "",
    only_in_stock: bool = False,
    only_in_transit: bool = False,
    only_reserved: bool = False,
    only_project_reserved: bool = False,
    only_unposted: bool = False,
    part_type: str = "",
    limit: int = 50000,
    page: int = 1,
    page_size: int = 0,
    sort_by: str = "",
    sort_dir: str = "desc",
    col_filters: str = "",
    user: dict = Depends(require_module("inventory")),
):
    q = q.strip()
    q_escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like = f"%{q_escaped}%"
    cf = _parse_col_filters(col_filters)
    dir_sql = "ASC" if (sort_dir or "").lower() == "asc" else "DESC"

    joins_sql = """
            LEFT JOIN (
                SELECT sap_code, MAX(storage_loc) AS storage_loc, MAX(bin_loc) AS bin_loc, SUM(sap_qty) AS sap_qty
                FROM sap_stock_snapshot
                WHERE (? = 'ALL' OR storage_loc = ?)
                GROUP BY sap_code
            ) s ON m.sap_code = s.sap_code
            LEFT JOIN (
                SELECT sap_code, SUM(remaining_qty) AS total_reserved
                FROM project_reservation
                WHERE (? = 'ALL' OR storage_loc = ?) AND remaining_qty > 0
                GROUP BY sap_code
            ) r_all ON m.sap_code = r_all.sap_code
            LEFT JOIN (
                SELECT sap_code, SUM(remaining_qty) AS own_reserved
                FROM project_reservation
                WHERE (? = 'ALL' OR storage_loc = ?) AND UPPER(project_code) = UPPER(?) AND remaining_qty > 0
                GROUP BY sap_code
            ) r_own ON m.sap_code = r_own.sap_code
            LEFT JOIN (
                SELECT sap_code, SUM(req_qty) AS locked_qty
                FROM issue_permit
                WHERE (? = 'ALL' OR storage_loc = ?) AND """ + _active_permit_lock_sql("issue_permit") + """
                GROUP BY sap_code
            ) p_lk ON m.sap_code = p_lk.sap_code
            LEFT JOIN (
                SELECT sap_code, SUM(open_qty) AS open_po_qty
                FROM sap_po_open
                GROUP BY sap_code
            ) po ON m.sap_code = po.sap_code
            LEFT JOIN (
                SELECT sap_code, COUNT(*) AS unposted_cnt, SUM(pick_qty) AS unposted_qty
                FROM sap_picking_records
                WHERE (? = 'ALL' OR storage_loc = ?) AND is_unposted_active = 1
                GROUP BY sap_code
            ) pk ON m.sap_code = pk.sap_code
    """
    join_params = [
        storage_loc, storage_loc,
        storage_loc, storage_loc,
        storage_loc, storage_loc, project_code,
        storage_loc, storage_loc,
        storage_loc, storage_loc,
    ]

    where_sql = "WHERE 1=1"
    where_params: list = []
    needs_joins_for_count = False
    if q:
        where_sql += " AND (m.sap_code LIKE ? ESCAPE '\\' OR m.design_code LIKE ? ESCAPE '\\' OR m.material_name LIKE ? ESCAPE '\\' OR m.spec LIKE ? ESCAPE '\\' OR m.brand_model LIKE ? ESCAPE '\\' OR m.brand LIKE ? ESCAPE '\\')"
        where_params.extend([like, like, like, like, like, like])
    if only_in_stock:
        where_sql += " AND COALESCE(s.sap_qty, 0) > 0"
        needs_joins_for_count = True
    if only_in_transit:
        where_sql += " AND COALESCE(po.open_po_qty, 0) > 0"
        needs_joins_for_count = True
    if only_reserved:
        where_sql += " AND COALESCE(r_all.total_reserved, 0) > 0"
        needs_joins_for_count = True
    if only_project_reserved and project_code and project_code.upper() != "ALL":
        where_sql += " AND COALESCE(r_own.own_reserved, 0) > 0"
        needs_joins_for_count = True
    if only_unposted:
        where_sql += " AND COALESCE(pk.unposted_cnt, 0) > 0"
        needs_joins_for_count = True
    if part_type and part_type != "ALL":
        where_sql += " AND m.part_type = ?"
        where_params.append(part_type)

    # Server-side column header filters
    for col_k, vals in cf.items():
        if len(vals) == 0:
            where_sql += " AND 1=0"
            continue
        if col_k == "part_type":
            norm = ["" if v == "(空白)" else v for v in vals]
            ph = ",".join("?" * len(norm))
            where_sql += f" AND COALESCE(m.part_type, '') IN ({ph})"
            where_params.extend(norm)
        elif col_k == "unposted_cnt":
            has_yes = "有卡单" in vals
            has_no = "无" in vals
            if has_yes and not has_no:
                where_sql += " AND COALESCE(pk.unposted_cnt, 0) > 0"
                needs_joins_for_count = True
            elif has_no and not has_yes:
                where_sql += " AND COALESCE(pk.unposted_cnt, 0) = 0"
                needs_joins_for_count = True
            elif not has_yes and not has_no:
                where_sql += " AND 1=0"
        elif col_k == "design_code":
            norm = ["" if v == "(空白)" else v for v in vals]
            ph = ",".join("?" * len(norm))
            where_sql += f" AND COALESCE(m.design_code, '') IN ({ph})"
            where_params.extend(norm)
        elif col_k == "material_name":
            norm = ["" if v == "(空白)" else v for v in vals]
            ph = ",".join("?" * len(norm))
            where_sql += f" AND COALESCE(m.material_name, '') IN ({ph})"
            where_params.extend(norm)

    sort_map = {
        "design_code": f"m.design_code {dir_sql}, m.sap_code {dir_sql}",
        "material_name": f"m.material_name {dir_sql}, m.sap_code ASC",
        "part_type": f"m.part_type {dir_sql}, m.sap_code ASC",
        "sap_qty": f"sap_qty {dir_sql}, m.sap_code ASC",
        "open_po_qty": f"open_po_qty {dir_sql}, m.sap_code ASC",
        "other_reserved": f"MAX(0, COALESCE(r_all.total_reserved, 0) - COALESCE(r_own.own_reserved, 0)) {dir_sql}, m.sap_code ASC",
        "own_reserved": f"own_reserved {dir_sql}, m.sap_code ASC",
        "free_pool": f"MAX(0, COALESCE(s.sap_qty, 0) - COALESCE(p_lk.locked_qty, 0) - COALESCE(pk.unposted_qty, 0) - COALESCE(r_all.total_reserved, 0)) {dir_sql}, m.sap_code ASC",
        "max_for_project": (
            f"MAX(0, COALESCE(s.sap_qty, 0) - COALESCE(p_lk.locked_qty, 0) - COALESCE(pk.unposted_qty, 0) - MAX(0, COALESCE(r_all.total_reserved, 0) - COALESCE(r_own.own_reserved, 0))) {dir_sql}, m.sap_code ASC"
            if project_code
            else f"MAX(0, COALESCE(s.sap_qty, 0) - COALESCE(p_lk.locked_qty, 0) - COALESCE(pk.unposted_qty, 0) - COALESCE(r_all.total_reserved, 0)) {dir_sql}, m.sap_code ASC"
        ),
        "unposted_cnt": f"unposted_cnt {dir_sql}, unposted_qty {dir_sql}, m.sap_code ASC",
    }
    order_sql = sort_map.get(sort_by, "unposted_cnt DESC, total_reserved DESC, sap_qty DESC, m.sap_code ASC")

    use_paging = page_size > 0
    total = 0
    eff_page = max(1, page)
    eff_ps = min(max(10, page_size), 500) if use_paging else min(max(10, limit), 2000)
    part_types: list[str] = []
    facets: dict = {}

    with db_read() as conn:
        if use_paging:
            if needs_joins_for_count:
                total = conn.execute(
                    f"SELECT COUNT(*) AS c FROM mdm_material_map m {joins_sql} {where_sql}",
                    join_params + where_params,
                ).fetchone()["c"]
            else:
                total = conn.execute(
                    f"SELECT COUNT(*) AS c FROM mdm_material_map m {where_sql}",
                    where_params,
                ).fetchone()["c"]
            total_pages = max(1, (total + eff_ps - 1) // eff_ps)
            if eff_page > total_pages:
                eff_page = total_pages
            offset = (eff_page - 1) * eff_ps
            sql = f"""
                SELECT m.sap_code, m.design_code, m.mdm_code, m.material_name, m.spec, m.unit, m.brand, m.brand_model, m.part_type, m.control_level,
                       COALESCE(s.sap_qty, 0) AS sap_qty, COALESCE(s.bin_loc, '') AS bin_loc, COALESCE(s.storage_loc, ?) AS storage_loc,
                       COALESCE(r_all.total_reserved, 0) AS total_reserved,
                       COALESCE(r_own.own_reserved, 0) AS own_reserved,
                       COALESCE(p_lk.locked_qty, 0) AS locked_qty,
                       COALESCE(po.open_po_qty, 0) AS open_po_qty,
                       COALESCE(pk.unposted_cnt, 0) AS unposted_cnt,
                       COALESCE(pk.unposted_qty, 0) AS unposted_qty
                FROM mdm_material_map m
                {joins_sql}
                {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
            """
            rows = conn.execute(sql, [storage_loc] + join_params + where_params + [eff_ps, offset]).fetchall()
            def _load_mat_facets():
                pt_rows = conn.execute(
                    "SELECT COALESCE(NULLIF(part_type, ''), '(空白)') AS v, COUNT(*) AS c FROM mdm_material_map GROUP BY v ORDER BY c DESC, v ASC"
                ).fetchall()
                p_types = [r["v"] for r in pt_rows if r["v"] != "(空白)"]
                all_cnt = sum(int(r["c"]) for r in pt_rows)
                u_yes = conn.execute(
                    "SELECT COUNT(DISTINCT sap_code) AS c FROM sap_picking_records WHERE (? = 'ALL' OR storage_loc = ?) AND is_unposted_active = 1",
                    (storage_loc, storage_loc),
                ).fetchone()["c"]
                return p_types, {
                    "part_type": [[r["v"], int(r["c"])] for r in pt_rows],
                    "unposted_cnt": [["无", max(0, all_cnt - int(u_yes))], ["有卡单", int(u_yes)]],
                }
            part_types, facets = _get_snapshot_cached(conn, ("materials_facets", storage_loc), _load_mat_facets, ttl_sec=30.0)
        else:
            sql = f"""
                SELECT m.sap_code, m.design_code, m.mdm_code, m.material_name, m.spec, m.unit, m.brand, m.brand_model, m.part_type, m.control_level,
                       COALESCE(s.sap_qty, 0) AS sap_qty, COALESCE(s.bin_loc, '') AS bin_loc, COALESCE(s.storage_loc, ?) AS storage_loc,
                       COALESCE(r_all.total_reserved, 0) AS total_reserved,
                       COALESCE(r_own.own_reserved, 0) AS own_reserved,
                       COALESCE(p_lk.locked_qty, 0) AS locked_qty,
                       COALESCE(po.open_po_qty, 0) AS open_po_qty,
                       COALESCE(pk.unposted_cnt, 0) AS unposted_cnt,
                       COALESCE(pk.unposted_qty, 0) AS unposted_qty
                FROM mdm_material_map m
                {joins_sql}
                {where_sql}
                ORDER BY {order_sql}
                LIMIT ?
            """
            rows = conn.execute(sql, [storage_loc] + join_params + where_params + [eff_ps]).fetchall()
            total = len(rows)

        resv_by_sap: dict[str, list[dict]] = {}
        if rows:
            if len(rows) <= 800:
                sap_codes = list({r["sap_code"] for r in rows})
                ph = ",".join("?" * len(sap_codes))
                resv_rows = conn.execute(
                    f"SELECT sap_code, project_code, remaining_qty, arrived_locked_qty, priority FROM project_reservation WHERE (? = 'ALL' OR storage_loc = ?) AND remaining_qty > 0 AND sap_code IN ({ph})",
                    [storage_loc, storage_loc] + sap_codes,
                ).fetchall()
            else:
                resv_rows = conn.execute(
                    "SELECT sap_code, project_code, remaining_qty, arrived_locked_qty, priority FROM project_reservation WHERE (? = 'ALL' OR storage_loc = ?) AND remaining_qty > 0",
                    (storage_loc, storage_loc),
                ).fetchall()
            for rr in resv_rows:
                resv_by_sap.setdefault(rr["sap_code"], []).append(dict(rr))

    items = []
    for r in rows:
        d = dict(r)
        sap_q = float(d["sap_qty"])
        locked = float(d["locked_qty"])
        unp_q = float(d.get("unposted_qty") or 0)
        tot_r = float(d["total_reserved"])
        own_r = float(d["own_reserved"])
        other_r = max(0.0, round(tot_r - own_r, 4))
        avail_phys = max(0.0, round(sap_q - locked - unp_q, 4))
        r_list = resv_by_sap.get(d["sap_code"], [])
        if r_list:
            alloc_map, free_pool = allocate_project_stock(avail_phys, r_list)
            own_alloc = alloc_map.get(project_code.upper(), 0.0) if project_code else 0.0
        else:
            free_pool = avail_phys
            own_alloc = 0.0
        d["available_physical"] = avail_phys
        d["other_reserved"] = other_r
        d["free_pool"] = free_pool
        d["own_allocated_stock"] = own_alloc
        d["max_for_project"] = round(own_alloc + free_pool, 4) if project_code else free_pool
        items.append(d)
    if use_paging:
        return {
            "items": items,
            "total": total,
            "page": eff_page,
            "page_size": eff_ps,
            "part_types": part_types,
            "facets": facets,
        }
    return {"items": items, "total": total}


@app.get("/api/materials/suggest")
def suggest_materials(
    q: str = "",
    storage_loc: str = "1001",
    project_code: str = "",
    limit: int = 100,
    user: dict = Depends(require_any_module("inventory", "picking", "reservations", "borrows")),
):
    """实时预览物料编码匹配列表（严格以物料编码 design_code 为准，与 /detail 配额口径完全一致）"""
    q = q.strip()
    like = f"%{q}%"
    prefix = f"{q}%"
    eff_limit = min(max(10, limit), 200)
    with db_read() as conn:
        # 先定位最终命中的 Top N 料号，再仅对这 <=200 条计算在途/预留/锁库/卡单，万级主数据提速显著
        base_sql = """
            SELECT m.design_code, m.sap_code, m.material_name, m.brand_model, m.brand, m.spec, m.unit, m.part_type,
                   COALESCE(s.sap_qty, 0) AS sap_qty
            FROM mdm_material_map m
            LEFT JOIN (
                SELECT sap_code, SUM(sap_qty) AS sap_qty
                FROM sap_stock_snapshot
                WHERE (? = 'ALL' OR storage_loc = ?)
                GROUP BY sap_code
            ) s ON m.sap_code = s.sap_code
            WHERE m.design_code != ''
        """
        base_params: list = [storage_loc, storage_loc]
        if q:
            base_sql += " AND (m.design_code LIKE ? OR m.sap_code LIKE ? OR m.material_name LIKE ? OR m.spec LIKE ? OR m.brand_model LIKE ?)"
            base_params.extend([like, like, like, like, like])
            base_sql += " ORDER BY CASE WHEN m.design_code LIKE ? OR m.sap_code LIKE ? THEN 0 WHEN m.design_code LIKE ? OR m.sap_code LIKE ? THEN 1 ELSE 2 END, COALESCE(s.sap_qty, 0) DESC, m.design_code ASC LIMIT ?"
            base_params.extend([prefix, prefix, like, like, eff_limit])
        else:
            base_sql += " ORDER BY COALESCE(s.sap_qty, 0) DESC, m.design_code ASC LIMIT ?"
            base_params.append(eff_limit)

        sql = f"""
            SELECT top_m.*,
                   COALESCE((SELECT SUM(open_qty) FROM sap_po_open po WHERE po.sap_code = top_m.sap_code), 0) AS open_po_qty,
                   COALESCE((SELECT SUM(remaining_qty) FROM project_reservation r WHERE r.sap_code = top_m.sap_code AND (? = 'ALL' OR r.storage_loc = ?) AND r.remaining_qty > 0), 0) AS total_reserved,
                   COALESCE((SELECT SUM(remaining_qty) FROM project_reservation r WHERE r.sap_code = top_m.sap_code AND (? = 'ALL' OR r.storage_loc = ?) AND UPPER(r.project_code) = UPPER(?) AND r.remaining_qty > 0), 0) AS own_reserved,
                   COALESCE((SELECT SUM(req_qty) FROM issue_permit p WHERE p.sap_code = top_m.sap_code AND (? = 'ALL' OR p.storage_loc = ?) AND {_active_permit_lock_sql("p")}), 0) AS locked_qty,
                   COALESCE((SELECT COUNT(*) FROM sap_picking_records pk WHERE pk.sap_code = top_m.sap_code AND (? = 'ALL' OR pk.storage_loc = ?) AND pk.is_unposted_active = 1), 0) AS unposted_cnt,
                   COALESCE((SELECT SUM(pick_qty) FROM sap_picking_records pk WHERE pk.sap_code = top_m.sap_code AND (? = 'ALL' OR pk.storage_loc = ?) AND pk.is_unposted_active = 1), 0) AS unposted_qty
            FROM ({base_sql}) AS top_m
        """
        outer_params = [
            storage_loc, storage_loc,
            storage_loc, storage_loc, project_code,
            storage_loc, storage_loc,
            storage_loc, storage_loc,
            storage_loc, storage_loc,
        ]
        rows = [dict(r) for r in conn.execute(sql, outer_params + base_params).fetchall()]
        # 严格以 AI-Material Data (mdm_material_map) 为唯一主数据真相源，禁止旁路从 sap_stock_snapshot 混入 SAP 垃圾编码

        resv_by_sap: dict[str, list[dict]] = {}
        if rows:
            s_codes = list({r["sap_code"] for r in rows})
            ph_s = ",".join("?" for _ in s_codes)
            for rr in conn.execute(
                f"SELECT sap_code, project_code, remaining_qty, arrived_locked_qty, priority FROM project_reservation WHERE (? = 'ALL' OR storage_loc = ?) AND remaining_qty > 0 AND sap_code IN ({ph_s})",
                [storage_loc, storage_loc] + s_codes,
            ).fetchall():
                resv_by_sap.setdefault(rr["sap_code"], []).append(dict(rr))

    items = []
    for r in rows:
        d = dict(r)
        sap_q = float(d["sap_qty"] or 0)
        locked_q = float(d.get("locked_qty") or 0)
        unp_q = float(d.get("unposted_qty") or 0)
        tot_r = float(d["total_reserved"] or 0)
        own_r = float(d["own_reserved"] or 0)
        avail_phys = max(0.0, round(sap_q - locked_q - unp_q, 4))
        r_list = resv_by_sap.get(d["sap_code"], [])
        if r_list:
            alloc_map, free_pool = allocate_project_stock(avail_phys, r_list)
            own_alloc = alloc_map.get(project_code.upper(), 0.0) if project_code else 0.0
        else:
            free_pool = avail_phys
            own_alloc = 0.0
        d["available_physical"] = avail_phys
        d["other_reserved"] = max(0.0, round(tot_r - own_r, 4))
        d["own_allocated_stock"] = own_alloc
        d["free_pool"] = free_pool
        d["max_for_project"] = round(own_alloc + free_pool, 4) if project_code else free_pool
        items.append(d)
    return {"items": items}


@app.get("/api/materials/{sap_code}/detail")
def material_detail(sap_code: str, storage_loc: str = "1001", project_code: str = "", user: dict = Depends(require_any_module("inventory", "picking", "reservations", "borrows"))):
    with db_read() as conn:
        return compute_material_quota(conn, sap_code, storage_loc, project_code)


# ==================== Reservations (物料工程师核心调控) ====================
@app.get("/api/reservations")
def list_reservations(project_code: str = "", storage_loc: str = "1001", q: str = "", only_shortage: bool = False, user: dict = Depends(require_module("reservations"))):
    with db_read() as conn:
        sql = """
            SELECT r.*, COALESCE(m.design_code,'') AS design_code, COALESCE(m.material_name,'') AS material_name,
                   COALESCE(m.brand_model,'') AS brand_model, COALESCE(m.brand,'') AS brand,
                   COALESCE(m.spec,'') AS spec, COALESCE(m.unit,'') AS unit, COALESCE(m.part_type,'') AS part_type,
                   COALESCE(s.sap_qty, 0) AS sap_qty,
                   COALESCE((SELECT SUM(open_qty) FROM sap_po_open po WHERE po.sap_code = r.sap_code AND po.project_code = r.project_code), 0) AS proj_open_po,
                   COALESCE((SELECT COUNT(*) FROM sap_picking_records pk WHERE pk.sap_code = r.sap_code AND pk.storage_loc = r.storage_loc AND pk.is_unposted_active = 1), 0) AS unposted_cnt
            FROM project_reservation r
            LEFT JOIN mdm_material_map m ON r.sap_code = m.sap_code
            LEFT JOIN sap_stock_snapshot s ON r.sap_code = s.sap_code AND r.storage_loc = s.storage_loc
            WHERE 1=1
        """
        params = []
        if project_code and project_code != "ALL":
            sql += " AND r.project_code = ?"
            params.append(project_code)
        if storage_loc and storage_loc != "ALL":
            sql += " AND r.storage_loc = ?"
            params.append(storage_loc)
        if q.strip():
            like = f"%{q.strip()}%"
            sql += " AND (r.sap_code LIKE ? OR m.design_code LIKE ? OR m.material_name LIKE ?)"
            params.extend([like, like, like])
        if only_shortage:
            sql += " AND r.remaining_qty > 0"
        sql += " ORDER BY r.priority ASC, r.updated_at DESC LIMIT 20000"
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        pair_set = {(r["sap_code"], r["storage_loc"]) for r in rows}
        pair_alloc: dict[tuple[str, str], tuple[dict[str, float], float]] = {}
        if pair_set:
            loc_cond = " AND storage_loc = ?" if (storage_loc and storage_loc != "ALL") else ""
            loc_args = (storage_loc,) if loc_cond else ()
            stock_map: dict[tuple[str, str], float] = {
                (x["sap_code"], x["storage_loc"]): float(x["q"] or 0)
                for x in conn.execute(
                    f"SELECT sap_code, storage_loc, COALESCE(SUM(sap_qty),0) AS q FROM sap_stock_snapshot WHERE 1=1{loc_cond} GROUP BY sap_code, storage_loc",
                    loc_args,
                ).fetchall()
            }
            locked_map: dict[tuple[str, str], float] = {
                (x["sap_code"], x["storage_loc"]): float(x["q"] or 0)
                for x in conn.execute(
                    f"SELECT sap_code, storage_loc, COALESCE(SUM(req_qty),0) AS q FROM issue_permit WHERE {_active_permit_lock_sql('issue_permit')}{loc_cond} GROUP BY sap_code, storage_loc",
                    loc_args,
                ).fetchall()
            }
            unposted_map: dict[tuple[str, str], float] = {
                (x["sap_code"], x["storage_loc"]): float(x["q"] or 0)
                for x in conn.execute(
                    f"SELECT sap_code, storage_loc, COALESCE(SUM(pick_qty),0) AS q FROM sap_picking_records WHERE is_unposted_active=1{loc_cond} GROUP BY sap_code, storage_loc",
                    loc_args,
                ).fetchall()
            }
            resv_map: dict[tuple[str, str], list[dict]] = {}
            for x in conn.execute(
                f"SELECT sap_code, storage_loc, project_code, remaining_qty, arrived_locked_qty, priority FROM project_reservation WHERE remaining_qty > 0{loc_cond}",
                loc_args,
            ).fetchall():
                resv_map.setdefault((x["sap_code"], x["storage_loc"]), []).append(dict(x))
            for sc, sl in pair_set:
                sq = stock_map.get((sc, sl), 0.0)
                lq = locked_map.get((sc, sl), 0.0)
                uq = unposted_map.get((sc, sl), 0.0)
                all_r = resv_map.get((sc, sl), [])
                avail_p = max(0.0, round(sq - lq - uq, 4))
                pair_alloc[(sc, sl)] = (allocate_project_stock(avail_p, all_r)[0], avail_p)

        for r in rows:
            alloc_map, avail_p = pair_alloc.get((r["sap_code"], r["storage_loc"]), ({}, 0.0))
            alloc_q = alloc_map.get(str(r["project_code"] or "").upper(), 0.0)
            rem_q = float(r.get("remaining_qty") or 0)
            po_q = float(r.get("proj_open_po") or 0)
            short_stock = max(0.0, round(rem_q - alloc_q, 4))
            net_short = max(0.0, round(short_stock - po_q, 4))
            r["net_physical_stock"] = avail_p
            r["allocated_stock"] = alloc_q
            r["shortage_vs_stock"] = short_stock
            r["net_shortage_after_po"] = net_short
            if short_stock <= 0:
                r["kit_status"] = "现货充足"
            elif net_short <= 0:
                r["kit_status"] = "在途可覆盖"
            else:
                r["kit_status"] = "真缺料"
        if only_shortage:
            rows = [r for r in rows if r["shortage_vs_stock"] > 0 or r["kit_status"] != "现货充足"]
    return {"items": rows}


@app.get("/api/reservations/arrival-logs")
def list_arrival_lock_logs(limit: int = 200, user: dict = Depends(require_module("reservations"))):
    with db_read() as conn:
        rows = conn.execute("SELECT * FROM po_arrival_lock_log ORDER BY id DESC LIMIT ?", (min(max(10, limit), 2000),)).fetchall()
    return {"items": [dict(r) for r in rows]}


class ReservationUpsertReq(BaseModel):
    project_code: str
    code: str  # 支持输入设计编码或SAP编码
    storage_loc: str = "1001"
    target_qty: float
    priority: int = 1
    remark: str = ""
    reason: str = "工程师手动调控"


@app.post("/api/reservations/upsert")
def upsert_reservation(req: ReservationUpsertReq, admin: dict = Depends(require_admin)):
    _ensure_finite_qty(req.target_qty)
    if req.target_qty < 0:
        raise HTTPException(status_code=400, detail="预留数量不能为负数")
    proj = req.project_code.strip().upper()
    raw_code = req.code.strip()
    if not proj or not raw_code:
        raise HTTPException(status_code=400, detail="项目号和物料编码不能为空")

    ts = now_str()
    with db_write() as conn:
        # 自动编码归一（严格以 AI-Material Data 为主）
        m = resolve_material_from_ai_master(conn, raw_code)
        sap_code = m["sap_code"] if m else raw_code

        existing = conn.execute(
            "SELECT * FROM project_reservation WHERE UPPER(project_code) = UPPER(?) AND sap_code = ? AND storage_loc = ?",
            (proj, sap_code, req.storage_loc),
        ).fetchone()
        if existing:
            before_q = float(existing["remaining_qty"])
            consumed = float(existing["consumed_qty"])
            new_rem = max(0.0, round(req.target_qty - consumed, 4))
            new_arr = min(float(existing["arrived_locked_qty"] or 0), new_rem)
            conn.execute(
                "UPDATE project_reservation SET target_qty=?, remaining_qty=?, arrived_locked_qty=?, priority=?, remark=?, updated_by=?, updated_at=? WHERE id=?",
                (req.target_qty, new_rem, new_arr, req.priority, req.remark, admin["real_name"], ts, existing["id"]),
            )
            act = "调增预留" if new_rem > before_q else ("释放预留" if new_rem == 0 else "调减预留")
        else:
            before_q = 0.0
            new_rem = float(req.target_qty)
            conn.execute(
                """
                INSERT INTO project_reservation (project_code, sap_code, storage_loc, target_qty, consumed_qty, remaining_qty, priority, remark, updated_by, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (proj, sap_code, req.storage_loc, req.target_qty, new_rem, req.priority, req.remark, admin["real_name"], ts),
            )
            act = "新增预留"

        conn.execute(
            """
            INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (proj, sap_code, req.storage_loc, act, before_q, new_rem, req.reason or req.remark, admin["real_name"], ts),
        )
        _record_admin_audit(
            conn, admin, "RESERVATION_UPSERT", f"{proj}:{sap_code}:{req.storage_loc}", sap_code,
            f"{act}：{before_q} → {new_rem}（目标={req.target_qty}，原因={req.reason or req.remark}）",
        )
    return {"ok": True, "sap_code": sap_code, "remaining_qty": new_rem}


class ReservationBatchDeleteReq(BaseModel):
    ids: list[int] = Field(default_factory=list)
    project_code: str = ""
    storage_loc: str = ""
    mode: str = "delete"  # "delete" | "release"
    reason: str = ""


class ReservationBatchUpdateReq(BaseModel):
    ids: list[int] = Field(default_factory=list)
    qty_mode: str = "keep"  # "keep" | "set" | "delta"
    qty_value: Optional[float] = None
    delete_on_zero: bool = True
    priority: Optional[int] = None
    remark_mode: str = "keep"  # "keep" | "replace" | "append"
    remark: str = ""
    reason: str = "管理员批量调控"


@app.post("/api/reservations/batch-delete")
def batch_delete_reservations(req: ReservationBatchDeleteReq, admin: dict = Depends(require_admin)):
    mode = (req.mode or "delete").strip().lower()
    if mode not in ("delete", "release"):
        raise HTTPException(status_code=400, detail="操作模式仅支持 delete（删除）或 release（释放剩余）")

    clean_ids = sorted({int(x) for x in (req.ids or []) if isinstance(x, int) or str(x).isdigit()})
    proj = (req.project_code or "").strip().upper()
    loc = (req.storage_loc or "").strip()
    by_project = False

    if clean_ids:
        if len(clean_ids) > 10000:
            raise HTTPException(status_code=400, detail="单次批量操作最多支持 10000 条记录")
    else:
        if not proj or proj == "ALL":
            raise HTTPException(status_code=400, detail="请先勾选预留记录，或指定具体的目标项目号")
        by_project = True

    ts = now_str()
    reason_txt = (req.reason or "").strip()
    deleted_cnt = 0
    released_cnt = 0
    consumed_rows = 0

    with db_write() as conn:
        if by_project:
            if loc and loc != "ALL":
                rows = conn.execute(
                    "SELECT * FROM project_reservation WHERE UPPER(project_code) = UPPER(?) AND storage_loc = ? ORDER BY id ASC",
                    (proj, loc),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM project_reservation WHERE UPPER(project_code) = UPPER(?) ORDER BY id ASC",
                    (proj,),
                ).fetchall()
        else:
            ph = ",".join("?" for _ in clean_ids)
            rows = conn.execute(
                f"SELECT * FROM project_reservation WHERE id IN ({ph}) ORDER BY id ASC",
                tuple(clean_ids),
            ).fetchall()

        if not rows:
            return {
                "ok": True,
                "mode": mode,
                "affected": 0,
                "deleted": 0,
                "released": 0,
                "consumed_rows": 0,
                "message": "未找到匹配的项目预留记录",
            }

        loc_lbl = loc if (loc and loc != "ALL") else "全部库位"
        for r in rows:
            before_q = float(r["remaining_qty"] or 0)
            consumed = float(r["consumed_qty"] or 0)
            tgt = float(r["target_qty"] or 0)
            if consumed > 0:
                consumed_rows += 1
            if mode == "delete":
                conn.execute("DELETE FROM project_reservation WHERE id = ?", (r["id"],))
                act = "按项目清空" if by_project else ("删除预留" if len(rows) == 1 else "批量删除")
                log_reason = (
                    f"{reason_txt}（原目标={tgt:g}, 已消耗={consumed:g}）"
                    if reason_txt
                    else (
                        f"按项目清空({proj}/{loc_lbl})，原目标={tgt:g}, 已消耗={consumed:g}"
                        if by_project
                        else f"管理员删除预留，原目标={tgt:g}, 已消耗={consumed:g}"
                    )
                )
                deleted_cnt += 1
            else:
                conn.execute(
                    "UPDATE project_reservation SET target_qty = consumed_qty, remaining_qty = 0, arrived_locked_qty = 0, updated_by = ?, updated_at = ? WHERE id = ?",
                    (admin["real_name"], ts, r["id"]),
                )
                act = "按项目释放" if by_project else "批量释放"
                log_reason = (
                    f"{reason_txt}（原剩余={before_q:g}）"
                    if reason_txt
                    else (f"按项目释放剩余({proj}/{loc_lbl})" if by_project else "管理员批量释放剩余预留")
                )
                released_cnt += 1

            conn.execute(
                """
                INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at)
                VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (r["project_code"], r["sap_code"], r["storage_loc"], act, before_q, log_reason, admin["real_name"], ts),
            )

        scope_desc = f"项目={proj}/{loc_lbl}" if by_project else f"勾选 {len(rows)} 条"
        audit_act = "RESERVATION_BATCH_DELETE" if mode == "delete" else "RESERVATION_BATCH_RELEASE"
        _record_admin_audit(
            conn,
            admin,
            audit_act,
            f"{proj}:{loc_lbl}" if by_project else f"ids:{len(rows)}",
            scope_desc,
            f"{'删除' if mode == 'delete' else '释放剩余'} {len(rows)} 条（含已消耗记录 {consumed_rows} 条），原因={reason_txt or '管理员操作'}",
        )

    verb = "删除" if mode == "delete" else "释放剩余"
    msg = f"已成功{verb} {len(rows)} 条项目预留"
    if mode == "delete" and consumed_rows > 0:
        msg += f"（其中 {consumed_rows} 条含历史消耗记录，均已写入变更日志留痕）"
    return {
        "ok": True,
        "mode": mode,
        "affected": len(rows),
        "deleted": deleted_cnt,
        "released": released_cnt,
        "consumed_rows": consumed_rows,
        "message": msg,
    }


@app.post("/api/reservations/batch-update")
def batch_update_reservations(req: ReservationBatchUpdateReq, admin: dict = Depends(require_admin)):
    clean_ids = sorted({int(x) for x in (req.ids or []) if isinstance(x, int) or str(x).isdigit()})
    if not clean_ids:
        raise HTTPException(status_code=400, detail="请至少勾选一条需要批量调整的预留记录")
    if len(clean_ids) > 10000:
        raise HTTPException(status_code=400, detail="单次批量调整最多支持 10000 条记录")

    qty_mode = (req.qty_mode or "keep").strip().lower()
    if qty_mode not in ("keep", "set", "delta"):
        raise HTTPException(status_code=400, detail="数量调整模式仅支持 keep / set / delta")
    if qty_mode != "keep":
        if req.qty_value is None:
            raise HTTPException(status_code=400, detail="请输入数量调整数值")
        _ensure_finite_qty(float(req.qty_value))
        if qty_mode == "set" and float(req.qty_value) < 0:
            raise HTTPException(status_code=400, detail="目标预留总数不能为负数")

    if req.priority is not None and not (1 <= int(req.priority) <= 99):
        raise HTTPException(status_code=400, detail="分配优先级必须在 1 到 99 之间")

    remark_mode = (req.remark_mode or "keep").strip().lower()
    if remark_mode not in ("keep", "replace", "append"):
        raise HTTPException(status_code=400, detail="备注调整模式仅支持 keep / replace / append")

    if qty_mode == "keep" and req.priority is None and remark_mode == "keep":
        raise HTTPException(status_code=400, detail="请至少选择一项需要批量修改的字段（数量、优先级或备注）")

    ts = now_str()
    reason_txt = (req.reason or "管理员批量调控").strip()
    updated_cnt = 0
    deleted_zero_cnt = 0
    deleted_zero_items: list[dict] = []

    with db_write() as conn:
        ph = ",".join("?" for _ in clean_ids)
        rows = conn.execute(
            f"""
            SELECT r.*, COALESCE(m.design_code, '') AS design_code
            FROM project_reservation r
            LEFT JOIN mdm_material_map m ON r.sap_code = m.sap_code
            WHERE r.id IN ({ph})
            ORDER BY r.id ASC
            """,
            tuple(clean_ids),
        ).fetchall()
        if not rows:
            raise HTTPException(status_code=404, detail="未找到可调整的项目预留记录")

        for r in rows:
            old_target = float(r["target_qty"] or 0)
            old_rem = float(r["remaining_qty"] or 0)
            consumed = float(r["consumed_qty"] or 0)
            old_arr = float(r["arrived_locked_qty"] or 0)
            old_pri = int(r["priority"] or 1)
            old_remark = str(r["remark"] or "")

            if qty_mode == "set":
                new_target = round(float(req.qty_value), 4)
            elif qty_mode == "delta":
                new_target = max(0.0, round(old_target + float(req.qty_value), 4))
            else:
                new_target = old_target

            new_pri = int(req.priority) if req.priority is not None else old_pri
            rem_in = (req.remark or "").strip()
            if remark_mode == "replace":
                new_remark = rem_in
            elif remark_mode == "append":
                new_remark = f"{old_remark}；{rem_in}".strip("；") if rem_in else old_remark
            else:
                new_remark = old_remark

            if qty_mode != "keep" and new_target <= 0 and req.delete_on_zero:
                conn.execute("DELETE FROM project_reservation WHERE id = ?", (r["id"],))
                conn.execute(
                    """
                    INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at)
                    VALUES (?, ?, ?, '批量调零删除', ?, 0, ?, ?, ?)
                    """,
                    (
                        r["project_code"],
                        r["sap_code"],
                        r["storage_loc"],
                        old_rem,
                        f"{reason_txt}（调整后目标预留为 0 自动删除，原目标={old_target:g}, 已消耗={consumed:g}）",
                        admin["real_name"],
                        ts,
                    ),
                )
                deleted_zero_cnt += 1
                if len(deleted_zero_items) < 30:
                    deleted_zero_items.append({
                        "project_code": r["project_code"],
                        "storage_loc": r["storage_loc"],
                        "design_code": r["design_code"] or r["sap_code"],
                        "sap_code": r["sap_code"],
                    })
                continue

            new_rem = max(0.0, round(new_target - consumed, 4))
            new_arr = min(old_arr, new_rem)
            conn.execute(
                """
                UPDATE project_reservation
                SET target_qty = ?, remaining_qty = ?, arrived_locked_qty = ?, priority = ?, remark = ?, updated_by = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_target, new_rem, new_arr, new_pri, new_remark, admin["real_name"], ts, r["id"]),
            )
            detail_parts = []
            if qty_mode != "keep":
                detail_parts.append(f"目标:{old_target:g}→{new_target:g}")
            if req.priority is not None:
                detail_parts.append(f"优先级:P{old_pri}→P{new_pri}")
            if remark_mode != "keep":
                detail_parts.append("更新备注")
            log_reason = f"{reason_txt}（{'，'.join(detail_parts)}）" if detail_parts else reason_txt
            conn.execute(
                """
                INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at)
                VALUES (?, ?, ?, '批量调控', ?, ?, ?, ?, ?)
                """,
                (r["project_code"], r["sap_code"], r["storage_loc"], old_rem, new_rem, log_reason, admin["real_name"], ts),
            )
            updated_cnt += 1

        _record_admin_audit(
            conn,
            admin,
            "RESERVATION_BATCH_UPDATE",
            f"ids:{len(rows)}",
            f"勾选 {len(rows)} 条",
            f"批量更新 {updated_cnt} 条，因数量为 0 直接删除 {deleted_zero_cnt} 条（qty_mode={qty_mode}, priority={req.priority}, remark_mode={remark_mode}）",
        )

    parts = []
    if updated_cnt:
        parts.append(f"已更新 {updated_cnt} 条")
    if deleted_zero_cnt:
        parts.append(f"因目标预留数量为 0 直接删除 {deleted_zero_cnt} 条")
    msg = "批量调整完成：" + ("，".join(parts) if parts else "无记录变更")
    return {
        "ok": True,
        "updated": updated_cnt,
        "deleted_zero": deleted_zero_cnt,
        "deleted_zero_items": deleted_zero_items,
        "message": msg,
    }


def _analyze_reservation_import_excel(
    conn,
    content: bytes,
    default_project: str,
    storage_loc: str,
    mode: str = "merge",
    delete_on_zero: bool = True,
) -> dict:
    mode_norm = (mode or "merge").strip().lower()
    if mode_norm not in ("merge", "replace_project"):
        raise HTTPException(status_code=400, detail="导入模式仅支持 merge（增量更新）或 replace_project（整项目全量覆盖）")

    def_proj = (default_project or "").strip().upper()
    loc_arg = (storage_loc or "1001").strip()
    by_file_loc = loc_arg.upper() == "BY_FILE"
    if mode_norm == "replace_project":
        if not def_proj or def_proj == "ALL":
            raise HTTPException(status_code=400, detail="「整项目全量覆盖」模式必须指定一个具体的目标项目号")
        if by_file_loc or not loc_arg or loc_arg.upper() == "ALL":
            raise HTTPException(status_code=400, detail="「整项目全量覆盖」模式必须指定具体的目标库位（如 1001）")
    elif not by_file_loc and (not loc_arg or loc_arg.upper() == "ALL"):
        raise HTTPException(status_code=400, detail="请选择具体的目标库位，或选择「按表格库位列」")

    try:
        df = pd.read_excel(io.BytesIO(content), dtype=str)
    except (zipfile.BadZipFile, OSError, ValueError, KeyError, Exception):
        raise HTTPException(status_code=400, detail=_EXCEL_PARSE_ERROR_MSG)

    df.columns = [str(c).strip() for c in df.columns]
    cols = set(df.columns)
    code_cols = ("物料编码*", "物料编码", "内控料号", "SAP编码", "SAP料号", "MDM编码")
    qty_cols = ("预留数量*", "预留数量", "目标预留数", "需求数量", "数量")
    proj_cols = ("项目", "项目号")
    loc_cols = ("库位", "存储地点")
    pri_cols = ("优先级", "分配优先级")
    rem_cols = ("备注", "备注说明", "调控原因")

    if not any(c in cols for c in code_cols):
        raise HTTPException(status_code=400, detail="表格缺少物料编码列（请包含「物料编码*」或使用系统模板/导出的预留表）")
    if not any(c in cols for c in qty_cols):
        raise HTTPException(status_code=400, detail="表格缺少预留数量列（请包含「预留数量*」或使用系统模板/导出的预留表）")

    has_remark_col = any(c in cols for c in rem_cols)
    has_pri_col = any(c in cols for c in pri_cols)

    errors: list[str] = []
    warnings: list[str] = []
    to_add: list[dict] = []
    to_update: list[dict] = []
    to_delete_zero: list[dict] = []
    skipped_zero_new: list[dict] = []
    to_delete_replace: list[dict] = []

    seen_keys: dict[tuple[str, str, str], int] = {}
    valid_replace_saps: set[str] = set()
    total_data_rows = 0

    for idx, r in df.iterrows():
        row_no = int(idx) + 2
        raw_code = ""
        for c in code_cols:
            if c in cols:
                v = clean_str(r.get(c))
                if v:
                    raw_code = v
                    break

        raw_qty_val = None
        for qcol in qty_cols:
            if qcol in cols:
                v = r.get(qcol)
                if v is not None and not pd.isna(v) and str(v).strip() != "":
                    raw_qty_val = str(v).strip()
                    break

        if not raw_code and raw_qty_val is None:
            continue
        total_data_rows += 1
        if not raw_code:
            errors.append(f"第 {row_no} 行缺少物料编码")
            continue

        row_proj = ""
        for pc in proj_cols:
            if pc in cols:
                v = clean_str(r.get(pc)).upper()
                if v:
                    row_proj = v
                    break
        proj = row_proj or def_proj
        if not proj or proj == "ALL":
            errors.append(f"第 {row_no} 行（{raw_code}）未填写项目号，且未选择默认项目")
            continue
        if mode_norm == "replace_project" and proj != def_proj:
            errors.append(f"第 {row_no} 行（{raw_code}）所属项目为「{proj}」，与全量覆盖目标项目「{def_proj}」不一致，已拦截防误操作")
            continue

        row_loc_raw = ""
        for lc in loc_cols:
            if lc in cols:
                v = clean_str(r.get(lc))
                if v:
                    row_loc_raw = v
                    break
        if by_file_loc:
            if not row_loc_raw:
                errors.append(f"第 {row_no} 行（{raw_code}）未填写「库位」列")
                continue
            row_loc = row_loc_raw
        else:
            if row_loc_raw and row_loc_raw != loc_arg:
                errors.append(f"第 {row_no} 行（{raw_code}）表格库位为「{row_loc_raw}」，与所选目标库位「{loc_arg}」不一致，请核对库位选择")
                continue
            row_loc = loc_arg

        try:
            if raw_qty_val is None:
                raise ValueError("空数量")
            qty = round(float(raw_qty_val.replace(",", "")), 4)
        except (ValueError, TypeError):
            errors.append(f"第 {row_no} 行（{raw_code}）预留数量非法（{raw_qty_val}）")
            continue
        if not math.isfinite(qty) or qty < 0:
            errors.append(f"第 {row_no} 行（{raw_code}）预留数量必须为非负有限数值（{raw_qty_val}）")
            continue

        pri_val: Optional[int] = None
        if has_pri_col:
            raw_pri = ""
            for prc in pri_cols:
                if prc in cols:
                    v = clean_str(r.get(prc))
                    if v:
                        raw_pri = v
                        break
            if raw_pri:
                try:
                    pri_f = float(raw_pri.replace("P", "").replace("p", ""))
                    if not math.isfinite(pri_f) or pri_f != int(pri_f) or not (1 <= int(pri_f) <= 99):
                        raise ValueError("优先级超范围")
                    pri_val = int(pri_f)
                except (ValueError, TypeError):
                    errors.append(f"第 {row_no} 行（{raw_code}）优先级必须为 1~99 的整数（当前：{raw_pri}）")
                    continue

        remark_val: Optional[str] = None
        if has_remark_col:
            rem_found = ""
            for rc in rem_cols:
                if rc in cols:
                    v = r.get(rc)
                    if v is not None and not pd.isna(v):
                        rem_found = clean_str(v)
                        break
            remark_val = rem_found

        m = resolve_material_from_ai_master(conn, raw_code)
        sap_code = m["sap_code"] if m else raw_code
        design_code = (m["design_code"] if m else "") or raw_code
        material_name = (m["material_name"] if m else "") or ""
        if not m:
            warnings.append(f"第 {row_no} 行 {raw_code} 未在 AI-Material Data 主数据匹配到映射，将按原编码写入")

        dedup_key = (proj, sap_code, row_loc)
        if dedup_key in seen_keys:
            errors.append(f"第 {row_no} 行（{raw_code} → {sap_code}）与第 {seen_keys[dedup_key]} 行重复（同项目/同库位/同物料），请合并后再导入")
            continue
        seen_keys[dedup_key] = row_no

        existing = conn.execute(
            "SELECT * FROM project_reservation WHERE UPPER(project_code)=UPPER(?) AND sap_code=? AND storage_loc=?",
            (proj, sap_code, row_loc),
        ).fetchone()

        if qty == 0 and delete_on_zero:
            if existing:
                old_target = float(existing["target_qty"] or 0)
                old_rem = float(existing["remaining_qty"] or 0)
                consumed = float(existing["consumed_qty"] or 0)
                to_delete_zero.append({
                    "row_no": row_no,
                    "id": int(existing["id"]),
                    "project_code": existing["project_code"],
                    "storage_loc": existing["storage_loc"],
                    "design_code": design_code,
                    "sap_code": sap_code,
                    "material_name": material_name,
                    "old_target": old_target,
                    "new_target": 0.0,
                    "old_remaining": old_rem,
                    "consumed_qty": consumed,
                    "action": "delete_zero",
                    "note": f"预留数量为 0，将直接删除该预留" + (f"（含历史已消耗 {consumed:g}）" if consumed > 0 else ""),
                })
            else:
                skipped_zero_new.append({
                    "row_no": row_no,
                    "project_code": proj,
                    "storage_loc": row_loc,
                    "design_code": design_code,
                    "sap_code": sap_code,
                    "material_name": material_name,
                    "old_target": 0.0,
                    "new_target": 0.0,
                    "consumed_qty": 0.0,
                    "action": "skip_zero_new",
                    "note": "预留数量为 0 且当前无此预留，将跳过不新增",
                })
            continue

        if mode_norm == "replace_project":
            valid_replace_saps.add(sap_code)

        if existing:
            old_target = float(existing["target_qty"] or 0)
            old_rem = float(existing["remaining_qty"] or 0)
            consumed = float(existing["consumed_qty"] or 0)
            old_pri = int(existing["priority"] or 1)
            old_rem_txt = str(existing["remark"] or "")
            eff_pri = pri_val if pri_val is not None else old_pri
            eff_rem = remark_val if remark_val is not None else old_rem_txt
            new_rem = max(0.0, round(qty - consumed, 4))
            changed = (abs(qty - old_target) > 1e-6) or (eff_pri != old_pri) or (eff_rem != old_rem_txt)
            to_update.append({
                "row_no": row_no,
                "id": int(existing["id"]),
                "project_code": existing["project_code"],
                "storage_loc": existing["storage_loc"],
                "design_code": design_code,
                "sap_code": sap_code,
                "material_name": material_name,
                "old_target": old_target,
                "new_target": qty,
                "old_remaining": old_rem,
                "new_remaining": new_rem,
                "consumed_qty": consumed,
                "priority": eff_pri,
                "remark": eff_rem,
                "changed": changed,
                "action": "update",
                "note": f"目标 {old_target:g} → {qty:g}" + (f" · P{eff_pri}" if eff_pri != old_pri else "") + ("" if changed else "（无变化）"),
            })
        else:
            eff_pri = pri_val if pri_val is not None else 1
            eff_rem = remark_val or ""
            to_add.append({
                "row_no": row_no,
                "project_code": proj,
                "storage_loc": row_loc,
                "design_code": design_code,
                "sap_code": sap_code,
                "material_name": material_name,
                "old_target": 0.0,
                "new_target": qty,
                "old_remaining": 0.0,
                "new_remaining": qty,
                "consumed_qty": 0.0,
                "priority": eff_pri,
                "remark": eff_rem,
                "action": "add",
                "note": f"新增预留 {qty:g}（P{eff_pri}）",
            })

    if mode_norm == "replace_project":
        del_zero_ids = {x["id"] for x in to_delete_zero}
        existing_proj_rows = conn.execute(
            """
            SELECT r.*, COALESCE(m.design_code, '') AS design_code, COALESCE(m.material_name, '') AS material_name
            FROM project_reservation r
            LEFT JOIN mdm_material_map m ON r.sap_code = m.sap_code
            WHERE UPPER(r.project_code) = UPPER(?) AND r.storage_loc = ?
            ORDER BY r.id ASC
            """,
            (def_proj, loc_arg),
        ).fetchall()
        for ex in existing_proj_rows:
            if ex["sap_code"] in valid_replace_saps or int(ex["id"]) in del_zero_ids:
                continue
            consumed = float(ex["consumed_qty"] or 0)
            to_delete_replace.append({
                "row_no": None,
                "id": int(ex["id"]),
                "project_code": ex["project_code"],
                "storage_loc": ex["storage_loc"],
                "design_code": ex["design_code"] or ex["sap_code"],
                "sap_code": ex["sap_code"],
                "material_name": ex["material_name"] or "",
                "old_target": float(ex["target_qty"] or 0),
                "new_target": 0.0,
                "old_remaining": float(ex["remaining_qty"] or 0),
                "consumed_qty": consumed,
                "action": "delete_replace",
                "note": "整项目覆盖：表格中未包含此物料，将被清理删除" + (f"（含历史已消耗 {consumed:g}）" if consumed > 0 else ""),
            })

    if total_data_rows == 0 and mode_norm == "merge":
        errors.append("上传的 Excel 未包含有效数据行")

    changed_update_cnt = sum(1 for x in to_update if x["changed"])
    unchanged_update_cnt = len(to_update) - changed_update_cnt
    consumed_delete_cnt = sum(1 for x in (to_delete_zero + to_delete_replace) if float(x.get("consumed_qty") or 0) > 0)

    preview_rows = (to_delete_zero + to_delete_replace + to_add + [x for x in to_update if x["changed"]] + [x for x in to_update if not x["changed"]] + skipped_zero_new)[:300]

    return {
        "ok": len(errors) == 0,
        "can_commit": len(errors) == 0,
        "mode": mode_norm,
        "delete_on_zero": bool(delete_on_zero),
        "default_project": def_proj,
        "storage_loc": loc_arg,
        "total_rows": total_data_rows,
        "summary": {
            "to_add": len(to_add),
            "to_update": len(to_update),
            "to_update_changed": changed_update_cnt,
            "to_update_unchanged": unchanged_update_cnt,
            "to_delete_zero": len(to_delete_zero),
            "to_delete_replace": len(to_delete_replace),
            "skipped_zero_new": len(skipped_zero_new),
            "consumed_delete_cnt": consumed_delete_cnt,
            "error_cnt": len(errors),
            "warning_cnt": len(warnings),
        },
        "errors": errors[:50],
        "warnings": warnings[:50],
        "preview_rows": preview_rows,
        "_plan": {
            "to_add": to_add,
            "to_update": to_update,
            "to_delete_zero": to_delete_zero,
            "to_delete_replace": to_delete_replace,
            "skipped_zero_new": skipped_zero_new,
        },
    }


@app.post("/api/reservations/batch-import-preview")
def preview_batch_import_reservations(
    file: UploadFile = File(...),
    default_project: str = Query(default="HB"),
    storage_loc: str = Query(default="1001"),
    mode: str = Query(default="merge"),
    delete_on_zero: bool = Query(default=True),
    admin: dict = Depends(require_admin),
):
    _validate_upload_filename(file.filename)
    content = file.file.read()
    with db_read() as conn:
        analysis = _analyze_reservation_import_excel(
            conn, content, default_project=default_project, storage_loc=storage_loc, mode=mode, delete_on_zero=delete_on_zero
        )
    analysis.pop("_plan", None)
    analysis["file_name"] = file.filename or ""
    return analysis


@app.post("/api/reservations/batch-import")
def batch_import_reservations(
    file: UploadFile = File(...),
    default_project: str = Query(default="HB"),
    storage_loc: str = Query(default="1001"),
    mode: str = Query(default="merge"),
    delete_on_zero: bool = Query(default=True),
    admin: dict = Depends(require_admin),
):
    safe_fname = _validate_upload_filename(file.filename)
    content = file.file.read()
    ts = now_str()

    with db_write() as conn:
        analysis = _analyze_reservation_import_excel(
            conn, content, default_project=default_project, storage_loc=storage_loc, mode=mode, delete_on_zero=delete_on_zero
        )
        if not analysis["can_commit"]:
            err_preview = "；".join(analysis["errors"][:5])
            raise HTTPException(
                status_code=400,
                detail=f"导入校验未通过（共 {len(analysis['errors'])} 处错误）：{err_preview}",
            )

        plan = analysis["_plan"]
        to_add = plan["to_add"]
        to_update = plan["to_update"]
        to_delete_zero = plan["to_delete_zero"]
        to_delete_replace = plan["to_delete_replace"]
        skipped_zero_new = plan["skipped_zero_new"]

        for item in to_add:
            conn.execute(
                """
                INSERT INTO project_reservation
                (project_code, sap_code, storage_loc, target_qty, consumed_qty, remaining_qty, priority, remark, updated_by, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (
                    item["project_code"],
                    item["sap_code"],
                    item["storage_loc"],
                    item["new_target"],
                    item["new_remaining"],
                    item["priority"],
                    item["remark"],
                    admin["real_name"],
                    ts,
                ),
            )
            conn.execute(
                """
                INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at)
                VALUES (?, ?, ?, '批量导入新增', 0, ?, ?, ?, ?)
                """,
                (item["project_code"], item["sap_code"], item["storage_loc"], item["new_remaining"], f"导入文件:{safe_fname}", admin["real_name"], ts),
            )

        for item in to_update:
            conn.execute(
                """
                UPDATE project_reservation
                SET target_qty = ?, remaining_qty = ?, arrived_locked_qty = MIN(COALESCE(arrived_locked_qty, 0), ?),
                    priority = ?, remark = ?, updated_by = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    item["new_target"],
                    item["new_remaining"],
                    item["new_remaining"],
                    item["priority"],
                    item["remark"],
                    admin["real_name"],
                    ts,
                    item["id"],
                ),
            )
            if item["changed"]:
                conn.execute(
                    """
                    INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at)
                    VALUES (?, ?, ?, '批量导入更新', ?, ?, ?, ?, ?)
                    """,
                    (
                        item["project_code"],
                        item["sap_code"],
                        item["storage_loc"],
                        item["old_remaining"],
                        item["new_remaining"],
                        f"导入文件:{safe_fname}（目标 {item['old_target']:g}→{item['new_target']:g}）",
                        admin["real_name"],
                        ts,
                    ),
                )

        for item in to_delete_zero:
            conn.execute("DELETE FROM project_reservation WHERE id = ?", (item["id"],))
            conn.execute(
                """
                INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at)
                VALUES (?, ?, ?, '批量导入调零删除', ?, 0, ?, ?, ?)
                """,
                (
                    item["project_code"],
                    item["sap_code"],
                    item["storage_loc"],
                    item["old_remaining"],
                    f"导入文件:{safe_fname}（数量为 0 自动删除，原目标={item['old_target']:g}, 已消耗={item['consumed_qty']:g}）",
                    admin["real_name"],
                    ts,
                ),
            )

        for item in to_delete_replace:
            conn.execute("DELETE FROM project_reservation WHERE id = ?", (item["id"],))
            conn.execute(
                """
                INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at)
                VALUES (?, ?, ?, '批量导入覆盖删除', ?, 0, ?, ?, ?)
                """,
                (
                    item["project_code"],
                    item["sap_code"],
                    item["storage_loc"],
                    item["old_remaining"],
                    f"导入文件:{safe_fname}（整项目全量覆盖清理，原目标={item['old_target']:g}, 已消耗={item['consumed_qty']:g}）",
                    admin["real_name"],
                    ts,
                ),
            )

        _record_admin_audit(
            conn,
            admin,
            "RESERVATION_BATCH_IMPORT",
            f"{analysis['default_project']}:{analysis['storage_loc']}",
            safe_fname,
            f"模式={analysis['mode']}，新增 {len(to_add)}，更新 {len(to_update)}，数量为0删除 {len(to_delete_zero)}，覆盖删除 {len(to_delete_replace)}，跳过0新行 {len(skipped_zero_new)}",
        )

    parts = []
    if to_add:
        parts.append(f"新增 {len(to_add)} 条")
    if to_update:
        chg = sum(1 for x in to_update if x["changed"])
        parts.append(f"更新 {chg} 条" + (f"（另有 {len(to_update) - chg} 条无变化）" if len(to_update) > chg else ""))
    if to_delete_zero:
        parts.append(f"因数量为 0 直接删除 {len(to_delete_zero)} 条")
    if to_delete_replace:
        parts.append(f"整项目覆盖清理 {len(to_delete_replace)} 条")
    if skipped_zero_new:
        parts.append(f"跳过 {len(skipped_zero_new)} 条数量为 0 的未建记录")
    msg = "项目预留导入完成：" + ("，".join(parts) if parts else "无数据变更")

    return {
        "ok": True,
        "mode": analysis["mode"],
        "imported": len(to_add) + len(to_update),
        "added": len(to_add),
        "updated": len(to_update),
        "deleted_zero": len(to_delete_zero),
        "deleted_replace": len(to_delete_replace),
        "skipped_zero_new": len(skipped_zero_new),
        "deleted_zero_codes": [x["design_code"] or x["sap_code"] for x in to_delete_zero[:30]],
        "warnings": analysis["warnings"][:20],
        "message": msg,
    }


@app.get("/api/reservations/export")
def export_reservations_excel(
    project_code: str = "",
    storage_loc: str = "1001",
    q: str = "",
    only_shortage: bool = False,
    user: dict = Depends(require_module("reservations")),
):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    data = list_reservations(project_code=project_code, storage_loc=storage_loc, q=q, only_shortage=only_shortage, user=user)
    items = data.get("items") or []

    wb = Workbook()
    ws = wb.active
    ws.title = "项目预留明细"
    headers = [
        "项目",
        "库位",
        "物料编码*",
        "SAP编码(参考)",
        "物料名称(参考)",
        "已消耗(参考)",
        "原预留数量(参考)",
        "预留数量*",
        "优先级",
        "备注",
    ]
    ws.append(headers)
    fill_key = PatternFill("solid", fgColor="1D4ED8")
    fill_ref = PatternFill("solid", fgColor="475569")
    fill_edit = PatternFill("solid", fgColor="0F766E")
    font_hdr = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
    font_body = Font(name="微软雅黑", size=10)
    align_c = Alignment(horizontal="center", vertical="center")
    align_l = Alignment(horizontal="left", vertical="center")

    ref_cols = {4, 5, 6, 7}
    edit_cols = {8, 9, 10}
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = font_hdr
        cell.alignment = align_c
        cell.fill = fill_ref if col_idx in ref_cols else (fill_edit if col_idx in edit_cols else fill_key)
    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "A2"

    for row_idx, r in enumerate(items, start=2):
        code_val = str(r.get("design_code") or r.get("sap_code") or "")
        sap_val = str(r.get("sap_code") or "")
        ws.append([
            str(r.get("project_code") or ""),
            str(r.get("storage_loc") or ""),
            code_val,
            sap_val,
            str(r.get("material_name") or ""),
            float(r.get("consumed_qty") or 0),
            float(r.get("target_qty") or 0),
            float(r.get("target_qty") or 0),
            int(r.get("priority") or 1),
            str(r.get("remark") or ""),
        ])
        for c_i in range(1, len(headers) + 1):
            c = ws.cell(row=row_idx, column=c_i)
            c.font = font_body
            c.alignment = align_l if c_i in (3, 4, 5, 10) else align_c

    max_txt_row = max(len(items) + 200, 500)
    for r_i in range(2, max_txt_row + 1):
        for c_i in (1, 2, 3, 4):
            ws.cell(row=r_i, column=c_i).number_format = "@"

    widths = [12, 10, 24, 18, 30, 14, 16, 14, 10, 28]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[chr(64 + i)].width = w

    ws2 = wb.create_sheet("填写与导入说明")
    notes = [
        ["PMCS 项目预留导出与回导操作说明"],
        ["1. 直接修改「预留数量*」「优先级」「备注」列，保存后即可在「项目预留调控 → 批量导入」中直接重新上传。"],
        ["2. 将任意行的「预留数量*」改为 0 并重新导入时，系统将直接删除该条预留记录，并在导入前预览与完成后均给出明确提示。"],
        ["3. 新增预留可在表格末尾直接追加新行，填写「项目」「库位」「物料编码*」「预留数量*」（带(参考)的列无需填写）。"],
        ["4. 如需整项目全量重置，可在批量导入弹窗选择「整项目全量覆盖」模式：表格中未列出的该项目旧预留将被自动清理。"],
        ["5. 物料编码列已预设为文本格式(@)，防止前导零丢失；系统将自动按 AI-Material Data 主数据映射至 SAP 编码。"],
    ]
    for r_idx, line in enumerate(notes, start=1):
        ws2.append(line)
        ws2.cell(row=r_idx, column=1).font = Font(name="微软雅黑", size=11 if r_idx == 1 else 10, bold=(r_idx == 1))
    ws2.column_dimensions["A"].width = 96

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    proj_tag = (project_code or "ALL").strip() or "ALL"
    loc_tag = (storage_loc or "ALL").strip() or "ALL"
    day_tag = datetime.now().strftime("%Y%m%d")
    ascii_name = f"pmcs_reservations_{proj_tag}_{loc_tag}_{day_tag}.xlsx"
    utf8_name = quote(f"PMCS_项目预留导出_{proj_tag}_{loc_tag}_{day_tag}.xlsx")
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={ascii_name}; filename*=UTF-8''{utf8_name}"},
    )


@app.get("/api/reservations/template")
def download_reservation_template(user: dict = Depends(get_current_user)):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "项目预留导入模版"
    headers = ["项目", "物料编码*", "预留数量*", "优先级", "备注"]
    ws.append(headers)
    fill_hdr = PatternFill("solid", fgColor="1D4ED8")
    font_hdr = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
    font_body = Font(name="微软雅黑", size=10)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = font_hdr
        cell.fill = fill_hdr
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "A2"

    samples = [
        ["HB", "0767-60200-007-P01", 10, 1, "HB机台一期备料锁定（以物料编码唯一为准，系统自动映射SAP编码）"],
        ["FB", "0766-60200-001-P01", 5, 1, "FB核心气动件锁定（如将预留数量改为0导入则直接删除该预留）"],
    ]
    for r_idx, row in enumerate(samples, start=2):
        ws.append(row)
        for c_i in range(1, len(headers) + 1):
            ws.cell(row=r_idx, column=c_i).font = font_body

    for r_i in range(2, 502):
        ws.cell(row=r_i, column=1).number_format = "@"
        ws.cell(row=r_i, column=2).number_format = "@"

    for col_letter, w in [("A", 14), ("B", 24), ("C", 14), ("D", 10), ("E", 48)]:
        ws.column_dimensions[col_letter].width = w

    ws2 = wb.create_sheet("填写说明")
    for idx_n, text in enumerate([
        "1. 必填列：物料编码*、预留数量*；「项目」留空时使用导入弹窗所选默认项目；「优先级」留空默认 P1（数字越小越优先）。",
        "2. 预留数量填 0 且勾选「数量为 0 直接删除」时，系统将直接删除该物料的已有预留，并在导入前预览中明确标红提示。",
        "3. 同一项目+库位下若出现重复物料编码（含设计编码与SAP编码重复指向同一料号），系统将在预览阶段自动拦截提示。",
        "4. 如需批量修改现有预留，建议直接点击页面「导出当前预留」按钮，在导出的 Excel 中修改后原样导回。",
    ], start=1):
        ws2.cell(row=idx_n, column=1, value=text).font = Font(name="微软雅黑", size=10)
    ws2.column_dimensions["A"].width = 96

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=pmcs_reservation_template.xlsx"},
    )


@app.get("/api/reservations/logs")
def reservation_logs(limit: int = 100, user: dict = Depends(require_module("reservations"))):
    with db_read() as conn:
        rows = conn.execute("SELECT * FROM reservation_change_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"items": [dict(r) for r in rows]}


# ==================== Issue Permit (领料核对 + SAP模板必填校验 + 批量创建) ====================
class PermitApplyReq(BaseModel):
    project_code: str
    code: str
    storage_loc: str = "1001"
    req_qty: float
    movement_type: str = "261"
    special_stock: str = ""  # "", "B", "E", "Q"
    order_no: str = ""
    plant: str = "3300"
    batch_no: str = ""
    cost_center: str = ""
    customer_code: str = ""
    req_date: str = ""
    sales_order: str = ""
    sales_order_item: str = ""
    wbs_element: str = ""
    remark: str = ""
    unposted_warning_ack: bool = False
    auto_dispatch_sap: bool = True
    client_request_id: str = ""
    confirm_duplicate: bool = False


class BatchPermitReq(BaseModel):
    items: list[PermitApplyReq]
    unposted_warning_ack: bool = False
    auto_dispatch_sap: bool = True
    client_request_id: str = ""
    confirm_duplicate: bool = False


_INTEGER_UNITS = {
    "个", "件", "台", "套", "根", "条", "包", "卷", "箱", "张", "片", "把", "块", "支",
    "瓶", "桶", "盒", "袋", "副", "对", "组", "只", "粒", "颗", "根/条",
    "PCS", "PC", "EA", "SET", "UNIT", "ST", "PCE",
}


def _validate_qty_by_unit(qty: float, unit: str) -> str:
    """按计量单位校验领料数量精度：整数单位禁小数，小数单位最多 3 位小数（对齐 SAP MENGE DEC 13,3）"""
    u_raw = (unit or "").strip()
    u_up = u_raw.upper()
    if u_raw in _INTEGER_UNITS or u_up in _INTEGER_UNITS:
        if abs(qty - round(qty)) > 1e-6:
            return f"计量单位「{u_raw}」不允许小数，请输入整数（当前填写 {qty}）"
    else:
        if abs(qty * 1000.0 - round(qty * 1000.0)) > 1e-5:
            return f"SAP 领料数量最多支持 3 位小数（当前填写 {qty}，单位「{u_raw or '未填'}」）"
    return ""


def _check_recent_duplicate_submission(
    conn,
    applicant_id: int,
    items_sig: list[tuple[str, str, str, str, float]],
    window_minutes: int = 5,
) -> Optional[str]:
    """
    防重复提单校验：检查同一申请人在近 window_minutes 分钟内是否已提交过完全一致的
    （项目号、订单号、SAP编码、库位、数量）组合，且原流程仍处于活跃/待核实/刚失败状态。
    返回命中的原流程号 flow_no，未命中返回 None。
    """
    if not items_sig:
        return None
    target_sorted = sorted(items_sig)
    cutoff = (datetime.now() - timedelta(minutes=window_minutes)).strftime("%Y-%m-%d %H:%M:%S")
    rows = conn.execute(
        """
        SELECT rpa_batch_id, permit_no, project_code, order_no, sap_code, storage_loc, req_qty, status
        FROM issue_permit
        WHERE applicant_id = ?
          AND created_at >= ?
          AND status IN ('DRAFT', 'LOCKED', 'QUEUED', 'RUNNING', 'MANUAL_VERIFY', 'FAILED')
        ORDER BY created_at DESC
        """,
        (int(applicant_id), cutoff),
    ).fetchall()
    by_flow: dict[str, list[tuple[str, str, str, str, float]]] = {}
    for r in rows:
        fno = (r["rpa_batch_id"] or r["permit_no"] or "").strip()
        if not fno:
            continue
        by_flow.setdefault(fno, []).append((
            str(r["project_code"] or "").strip().upper(),
            str(r["order_no"] or "").strip(),
            str(r["sap_code"] or "").strip(),
            str(r["storage_loc"] or "").strip(),
            round(float(r["req_qty"] or 0.0), 3),
        ))
    for fno, sig in by_flow.items():
        if sorted(sig) == target_sorted:
            return fno
    return None


def _validate_sap_template_fields(req: PermitApplyReq) -> list[str]:
    errs = []
    mv = (req.movement_type or "261").strip()
    sp = (req.special_stock or "").strip().upper()
    if not mv:
        errs.append("移动类型不能为空（默认 261）")
    if not (req.order_no or "").strip():
        errs.append("订单号* 为红色必填项")
    if not (req.code or "").strip():
        errs.append("物料* 为红色必填项")
    if not (req.plant or "").strip():
        errs.append("工厂* 为红色必填项")
    if not (req.storage_loc or "").strip() or req.storage_loc == "ALL":
        errs.append("存储地点* 为红色必填项（请指定具体库位如 1001）")
    if req.req_qty is not None and not math.isfinite(req.req_qty):
        raise HTTPException(status_code=400, detail="数量必须为有效有限数值")
    if req.req_qty is None or req.req_qty <= 0:
        errs.append("领料数量* 必须大于 0")
    if sp == "B" and not (req.customer_code or "").strip():
        errs.append("特殊库存为 B 时，必须填写「客户」")
    if sp == "E" and (not (req.sales_order or "").strip() or not (req.sales_order_item or "").strip()):
        errs.append("特殊库存为 E 时，必须填写「销售订单号」和「销售订单行项目」")
    if sp == "Q" and not (req.wbs_element or "").strip():
        errs.append("特殊库存为 Q 时，必须填写「WBS元素」")
    return errs


def _next_flow_no(conn) -> str:
    """生成唯一领料流程单号：FLYYYYMMDD0001（1个流程单对应1个流程号，不产生子流程单）"""
    prefix = "FL" + datetime.now().strftime("%Y%m%d")
    r1 = conn.execute(
        "SELECT COUNT(DISTINCT rpa_batch_id) AS c FROM issue_permit WHERE rpa_batch_id LIKE ?",
        (f"{prefix}%",),
    ).fetchone()["c"]
    r2 = conn.execute(
        "SELECT COUNT(*) AS c FROM sap_rpa_queue WHERE batch_id LIKE ? OR permit_no LIKE ?",
        (f"{prefix}%", f"{prefix}%"),
    ).fetchone()["c"]
    seq = max(int(r1 or 0), int(r2 or 0)) + 1
    while True:
        cand = f"{prefix}{seq:04d}"
        exists = conn.execute(
            "SELECT 1 FROM issue_permit WHERE rpa_batch_id = ? OR permit_no = ? LIMIT 1",
            (cand, cand),
        ).fetchone()
        if not exists:
            return cand
        seq += 1


def _create_single_permit_in_conn(
    conn,
    req: PermitApplyReq,
    user: dict,
    cfg: dict,
    ts: str,
    seq_offset: int = 0,
    flow_no: str = "",
    line_idx: int = 1,
    create_queue: bool = True,
    initial_status: str = "QUEUED",
    skip_quota_check: bool = False,
    precomputed_info: Optional[dict] = None,
    client_request_id: str = "",
) -> dict:
    proj = req.project_code.strip().upper()
    info = precomputed_info if precomputed_info is not None else compute_material_quota(conn, req.code.strip(), req.storage_loc, proj)
    sap_code = info["sap_code"]
    mat = info["material"]
    if not mat:
        return {
            "error_type": "UNKNOWN_MATERIAL",
            "message": f"物料编码「{req.code.strip()}」未在 AI-Material Data 主数据表中找到有效映射，已拒绝入库（请先核实编码或更新主数据表）。",
            "info": info,
            "sap_code": sap_code,
        }
    unit_err = _validate_qty_by_unit(float(req.req_qty or 0.0), mat.get("unit") or "")
    if unit_err:
        return {
            "error_type": "INVALID_QTY_UNIT",
            "message": f"物料 {mat.get('design_code') or sap_code}：{unit_err}",
            "info": info,
            "sap_code": sap_code,
        }

    if info["has_unposted_warning"] and not req.unposted_warning_ack:
        return {"error_type": "UNPOSTED", "info": info, "sap_code": sap_code}

    control_level = mat.get("control_level", "A")
    if (not skip_quota_check) and control_level == "A" and req.req_qty > info["max_for_project"] + 1e-6:
        return {
            "error_type": "EXCEED_QUOTA",
            "message": f"超额拦截！物料 {mat.get('design_code') or sap_code} 当前 SAP 库存 {info['sap_qty']}，未过账占用 {info['unposted_qty']}，平台队列冻结 {info['locked_qty']}，净可用现货 {info['available_physical']}（他项预留 {info['other_reserved']}，本项目预留实分 {info['own_allocated_stock']}，公共池 {info['free_pool']}），项目 {proj} 最多可领 {info['max_for_project']}。",
            "info": info,
            "sap_code": sap_code,
        }

    exp = (datetime.now() + timedelta(hours=int(cfg.get("permit_expire_hours", 24)))).strftime("%Y-%m-%d %H:%M:%S")
    fno = (flow_no or "").strip() or _next_flow_no(conn)
    # 内部物料行主键：FL202612120001#1、#2...（对外统一只展示流程号 fno，无子流程单）
    row_key = f"{fno}#{line_idx}"
    unpost_detail = "; ".join(f"{x['pick_no']}({x['applicant_name']},{x['approval_status']},数量{x['pick_qty']})" for x in info["unposted_picking"])
    mv = (req.movement_type or cfg.get("default_movement_type", "261")).strip()
    sp = (req.special_stock or "").strip().upper()
    req_date = (req.req_date or "").strip() or datetime.now().strftime("%Y-%m-%d")
    plant = (req.plant or cfg.get("default_plant", "3300")).strip()
    req_id_val = (client_request_id or req.client_request_id or "").strip()[:80]

    conn.execute(
        """
        INSERT INTO issue_permit (
            permit_no, rpa_batch_id, project_code, sap_code, design_code, material_name, storage_loc, req_qty,
            applicant_id, applicant_name, sap_username, unposted_warning_ack, unposted_warning_detail,
            movement_type, special_stock, order_no, plant, batch_no, cost_center,
            customer_code, req_date, sales_order, sales_order_item, wbs_element,
            remark, status, client_request_id, expire_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row_key, fno, proj, sap_code, mat.get("design_code", ""), mat.get("material_name", ""),
            req.storage_loc, req.req_qty, user["id"], user["real_name"], user.get("sap_username", ""),
            1 if req.unposted_warning_ack else 0, unpost_detail,
            mv, sp, req.order_no.strip(), plant, req.batch_no.strip(), req.cost_center.strip(),
            req.customer_code.strip(), req_date, req.sales_order.strip(), req.sales_order_item.strip(),
            req.wbs_element.strip(), req.remark.strip(), initial_status, req_id_val, exp, ts, ts,
        ),
    )
    conn.execute(
        """
        INSERT INTO issue_audit_trail (
            permit_no, project_code, applicant_name, sap_username, sap_code, design_code, material_name,
            storage_loc, req_qty, snap_sap_qty, snap_proj_resv, snap_other_resv, snap_free_qty,
            had_unposted_warning, exec_status, remark, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            fno, proj, user["real_name"], user.get("sap_username", ""), sap_code,
            mat.get("design_code", ""), mat.get("material_name", ""), req.storage_loc, req.req_qty,
            info["sap_qty"], info["own_reserved"], info["other_reserved"], info["free_pool"],
            1 if info["has_unposted_warning"] else 0, initial_status, f"[MT:{mv}][订单:{req.order_no.strip()}] {req.remark}".strip(), ts,
        ),
    )
    if create_queue:
        dup_q = conn.execute(
            "SELECT 1 FROM sap_rpa_queue WHERE task_id=? OR (batch_id != '' AND batch_id=?) LIMIT 1",
            (f"TASK-{fno}", fno),
        ).fetchone()
        if not dup_q:
            conn.execute(
                "INSERT INTO sap_rpa_queue (task_id, permit_no, batch_id, user_id, task_type, status, created_at) VALUES (?, ?, ?, ?, 'CREATE_PICK', 'QUEUED', ?)",
                (f"TASK-{fno}", fno, fno, user["id"], ts),
            )
    return {"ok": True, "permit_no": row_key, "flow_no": fno, "sap_code": sap_code}


def _ensure_applicant_sap_cred_for_dispatch(conn, applicant_id: int, cfg: dict) -> None:
    """推入 SAP 自动提单队列前校验提料人是否已绑定个人 SAP 账号与密码（正式环境严禁无凭证入队空跑失败）"""
    if bool(cfg.get("rpa_test_allow_default_sap_login", False)):
        return
    u_row = conn.execute(
        "SELECT username, real_name, sap_username, sap_password_enc FROM sys_user WHERE id = ?",
        (int(applicant_id),),
    ).fetchone()
    has_u = bool(u_row and (u_row["sap_username"] or "").strip())
    has_p = bool(u_row and (u_row["sap_password_enc"] or "").strip())
    if not (has_u and has_p):
        who = (u_row["real_name"] or u_row["username"]) if u_row else str(applicant_id)
        raise HTTPException(
            status_code=400,
            detail={
                "code": "MISSING_SAP_CRED",
                "message": f"账号「{who}」尚未绑定个人 SAP 账号与密码，无法推入 SAP 自动提单队列。请先点击左下角个人卡片 → 绑定个人 SAP 凭证，或点击「仅创建（暂不执行 SAP）」先保存草稿。",
            },
        )


@app.post("/api/permits/apply")
def apply_issue_permit(req: PermitApplyReq, user: dict = Depends(require_module("picking"))):
    proj = req.project_code.strip().upper()
    if not proj:
        raise HTTPException(status_code=400, detail="请选择领用项目")
    errs = _validate_sap_template_fields(req)
    if errs:
        raise HTTPException(status_code=400, detail="；".join(errs))

    ts = now_str()
    cfg = load_config()
    init_st = "QUEUED" if req.auto_dispatch_sap else "DRAFT"
    cid = (req.client_request_id or "").strip()[:80]
    with db_write() as conn:
        if cid:
            ex_c = conn.execute(
                "SELECT permit_no, rpa_batch_id, sap_code, status FROM issue_permit WHERE applicant_id = ? AND client_request_id = ? LIMIT 1",
                (int(user["id"]), cid),
            ).fetchone()
            if ex_c:
                return {
                    "ok": True,
                    "idempotent_hit": True,
                    "permit_no": ex_c["permit_no"],
                    "flow_no": ex_c["rpa_batch_id"] or ex_c["permit_no"],
                    "sap_code": ex_c["sap_code"],
                    "status": ex_c["status"],
                    "rpa_auto_started": False,
                    "rpa_hint": "",
                    "message": f"该请求已提交（流程单 {ex_c['rpa_batch_id'] or ex_c['permit_no']}），已防重返回原单。",
                }
        if req.auto_dispatch_sap:
            _ensure_applicant_sap_cred_for_dispatch(conn, int(user["id"]), cfg)
        pre_info = compute_material_quota(conn, req.code.strip(), req.storage_loc, proj)
        if not req.confirm_duplicate:
            dup_fno = _check_recent_duplicate_submission(
                conn,
                int(user["id"]),
                [(proj, req.order_no.strip(), pre_info["sap_code"], req.storage_loc.strip(), round(float(req.req_qty or 0.0), 3))],
            )
            if dup_fno:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "DUPLICATE_SUBMIT",
                        "existing_flow_no": dup_fno,
                        "message": f"防重拦截：您在 5 分钟内已提交过一模一样的领料单（{dup_fno}，当前尚未作废/完结）。请先核实原单状态，避免在 SAP 重复建单！",
                    },
                )
        res = _create_single_permit_in_conn(
            conn, req, user, cfg, ts, create_queue=req.auto_dispatch_sap,
            initial_status=init_st, precomputed_info=pre_info, client_request_id=cid,
        )
        if res.get("error_type") in ("UNKNOWN_MATERIAL", "INVALID_QTY_UNIT"):
            raise HTTPException(status_code=400, detail=res["message"])
        if res.get("error_type") == "UNPOSTED":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "UNPOSTED_SAP_PICKING",
                    "message": "该料号在 SAP 领料记录中存在未过账需求（过账发货无 X 标识），直接提交同料号将导致 SAP 报错！请核对下方未过账单据后确认。",
                    "unposted_records": res["info"]["unposted_picking"],
                },
            )
        if res.get("error_type") == "EXCEED_QUOTA":
            info = res["info"]
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "EXCEED_QUOTA",
                    "message": res["message"],
                    "quota_info": {
                        "sap_qty": info["sap_qty"],
                        "other_reserved": info["other_reserved"],
                        "own_reserved": info["own_reserved"],
                        "free_pool": info["free_pool"],
                        "max_for_project": info["max_for_project"],
                        "reservations": info["reservations"],
                    },
                },
            )
    if req.auto_dispatch_sap:
        kicked = kick_rpa_after_submit(res["permit_no"])
        hint = "" if kicked else rpa_auto_hint()
        msg = (
            f"核对通过！已生成领料留痕单 {res['permit_no']}（移动类型 {req.movement_type} · 订单 {req.order_no}）。"
            + ("SAP 自动领料已开始执行。" if kicked else "")
        )
    else:
        kicked = False
        hint = "已暂存为「待手动执行」，可在流程列表中随时点击「执行 SAP 领料」。"
        msg = f"核对通过！已创建领料流程单 {res['flow_no']}（暂未推送 SAP，配额已锁定，可随时手动执行）。"
    return {
        "ok": True,
        "permit_no": res["permit_no"],
        "flow_no": res["flow_no"],
        "sap_code": res["sap_code"],
        "status": init_st,
        "rpa_auto_started": kicked,
        "rpa_hint": hint,
        "message": msg,
    }


@app.post("/api/permits/batch-apply")
def batch_apply_permits(req: BatchPermitReq, user: dict = Depends(require_module("picking"))):
    if not req.items:
        raise HTTPException(status_code=400, detail="请至少添加一条领料明细")

    all_errs = []
    for idx, it in enumerate(req.items, start=1):
        if not it.project_code.strip():
            all_errs.append(f"第 {idx} 行：未指定领用项目")
        for e in _validate_sap_template_fields(it):
            all_errs.append(f"第 {idx} 行({it.code})：{e}")
    if all_errs:
        raise HTTPException(status_code=400, detail="\n".join(all_errs[:8]))

    ts = now_str()
    cfg = load_config()
    created = []
    unposted_warnings = []
    quota_errors = []
    cid = (req.client_request_id or "").strip()[:80]

    with db_write() as conn:
        if cid:
            ex_rows = conn.execute(
                "SELECT permit_no, rpa_batch_id, sap_code, req_qty, status FROM issue_permit WHERE applicant_id = ? AND client_request_id = ? ORDER BY rowid ASC",
                (int(user["id"]), cid),
            ).fetchall()
            if ex_rows:
                ex_fno = ex_rows[0]["rpa_batch_id"] or ex_rows[0]["permit_no"]
                return {
                    "ok": True,
                    "idempotent_hit": True,
                    "flow_no": ex_fno,
                    "batch_id": ex_fno,
                    "status": ex_rows[0]["status"],
                    "count": len(ex_rows),
                    "created": [{"line_no": i + 1, "permit_no": r["permit_no"], "sap_code": r["sap_code"], "req_qty": r["req_qty"]} for i, r in enumerate(ex_rows)],
                    "rpa_auto_started": False,
                    "rpa_hint": "",
                }
        if req.auto_dispatch_sap:
            _ensure_applicant_sap_cred_for_dispatch(conn, int(user["id"]), cfg)
        # Pass 1: Pre-check all rows cleanly (按 (sap_code, storage_loc) 统一累计本项目预留与公共池消耗，防同批跨项目/多行超领与瀑布漂移，同时拦截同单重复物料)
        rem_own_by_proj: dict[tuple[str, str, str], float] = {}
        rem_free_by_mat: dict[tuple[str, str], float] = {}
        used_by_mat: dict[tuple[str, str], float] = {}
        seen_in_batch: dict[tuple[str, str, str], int] = {}
        pass1_infos: dict[int, dict] = {}
        dup_sig: list[tuple[str, str, str, str, float]] = []
        for idx, it in enumerate(req.items, start=1):
            it_ack = it.unposted_warning_ack or req.unposted_warning_ack
            proj_clean = it.project_code.strip().upper()
            info = compute_material_quota(conn, it.code.strip(), it.storage_loc, proj_clean)
            pass1_infos[idx] = info
            mat = info["material"]
            if not mat:
                quota_errors.append(f"第 {idx} 行({it.code.strip()})：未在 AI-Material Data 主数据表中找到有效映射，已拒绝入库")
                continue
            sap_c_clean = str(info.get("sap_code") or "").strip()
            if not sap_c_clean:
                quota_errors.append(f"第 {idx} 行({it.code.strip()})：主数据缺少有效 SAP 编码，无法生成 SAP 领料单")
                continue
            # 同单重复物料严格拦截（同一领料单不允许重复料号，除非明确拆分了不同批次号）
            bkey = (sap_c_clean.upper(), it.storage_loc.strip(), (it.batch_no or "").strip().upper())
            if bkey in seen_in_batch:
                disp_c = mat.get("design_code") or sap_c_clean
                quota_errors.append(
                    f"第 {idx} 行({disp_c})：与第 {seen_in_batch[bkey]} 行物料重复（同一领料单不允许重复物料，请合并数量或删重后再提交）"
                )
                continue
            seen_in_batch[bkey] = idx
            unit_err = _validate_qty_by_unit(float(it.req_qty or 0.0), mat.get("unit") or "")
            if unit_err:
                quota_errors.append(f"第 {idx} 行({mat.get('design_code') or sap_c_clean})：{unit_err}")
                continue
            dup_sig.append((proj_clean, it.order_no.strip(), sap_c_clean, it.storage_loc.strip(), round(float(it.req_qty or 0.0), 3)))
            if info["has_unposted_warning"] and not it_ack:
                unposted_warnings.append({
                    "row": idx,
                    "sap_code": info["sap_code"],
                    "material_name": mat.get("material_name", ""),
                    "records": info["unposted_picking"],
                })
            mk = (info["sap_code"], it.storage_loc)
            pk = (info["sap_code"], it.storage_loc, proj_clean)
            if mk not in rem_free_by_mat:
                rem_free_by_mat[mk] = float(info["free_pool"] or 0.0)
            if pk not in rem_own_by_proj:
                rem_own_by_proj[pk] = float(info["own_allocated_stock"] or 0.0)
            avail_own = rem_own_by_proj[pk]
            avail_free = rem_free_by_mat[mk]
            rem_cap = max(0.0, round(avail_own + avail_free, 4))
            already_mat = used_by_mat.get(mk, 0.0)
            qty = float(it.req_qty or 0.0)
            if mat.get("control_level", "A") == "A" and qty > rem_cap + 1e-6:
                quota_errors.append(
                    f"第 {idx} 行({(mat.get('design_code') or info['sap_code'])})：申请 {qty} 超出剩余可领上限 {rem_cap}"
                    + (f"（同批同料号已占 {already_mat}）" if already_mat > 0 else "")
                )
            use_own = min(avail_own, qty)
            use_free = max(0.0, round(qty - use_own, 4))
            rem_own_by_proj[pk] = max(0.0, round(avail_own - use_own, 4))
            rem_free_by_mat[mk] = max(0.0, round(avail_free - use_free, 4))
            used_by_mat[mk] = round(already_mat + qty, 4)

        if quota_errors:
            raise HTTPException(status_code=400, detail="批量校验拦截：\n" + "\n".join(quota_errors[:8]))
        if not req.confirm_duplicate:
            dup_fno = _check_recent_duplicate_submission(conn, int(user["id"]), dup_sig)
            if dup_fno:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "DUPLICATE_SUBMIT",
                        "existing_flow_no": dup_fno,
                        "message": f"防重拦截：您在 5 分钟内已提交过一模一样的领料单（{dup_fno}，当前尚未作废/完结）。请先核实原单状态，避免在 SAP 重复建单！",
                    },
                )
        if unposted_warnings:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "BATCH_UNPOSTED_SAP_PICKING",
                    "message": f"共有 {len(unposted_warnings)} 个料号存在 SAP 未过账卡单（无 X 标识），请确认后重新提交。",
                    "warnings": unposted_warnings,
                },
            )

        # Pass 2: 生成唯一流程号（同一事务内沿用 Pass 1 配额核验结果，杜绝同批多行写入引发的瀑布漂移误拒）
        init_st = "QUEUED" if req.auto_dispatch_sap else "DRAFT"
        flow_no = _next_flow_no(conn)
        for idx, it in enumerate(req.items, start=1):
            it_copy = it.model_copy(update={"unposted_warning_ack": it.unposted_warning_ack or req.unposted_warning_ack})
            res = _create_single_permit_in_conn(
                conn, it_copy, user, cfg, ts,
                flow_no=flow_no, line_idx=idx, create_queue=False, initial_status=init_st,
                skip_quota_check=True, precomputed_info=pass1_infos[idx], client_request_id=cid,
            )
            if not res.get("ok"):
                raise HTTPException(status_code=400, detail=res.get("message", "创建流程单失败"))
            created.append({"line_no": idx, "permit_no": res["permit_no"], "sap_code": res["sap_code"], "req_qty": it.req_qty})
        if req.auto_dispatch_sap:
            dup_q = conn.execute(
                "SELECT 1 FROM sap_rpa_queue WHERE task_id=? OR (batch_id != '' AND batch_id=?) LIMIT 1",
                (f"TASK-{flow_no}", flow_no),
            ).fetchone()
            if not dup_q:
                conn.execute(
                    "INSERT INTO sap_rpa_queue (task_id, permit_no, batch_id, user_id, task_type, status, created_at) VALUES (?, ?, ?, ?, 'CREATE_PICK', 'QUEUED', ?)",
                    (f"TASK-{flow_no}", flow_no, flow_no, user["id"], ts),
                )

    kicked = kick_rpa_after_submit(f"flow {flow_no} x{len(created)}") if req.auto_dispatch_sap else False
    return {
        "ok": True,
        "flow_no": flow_no,
        "batch_id": flow_no,
        "status": init_st,
        "count": len(created),
        "created": created,
        "rpa_auto_started": kicked,
        "rpa_hint": "" if req.auto_dispatch_sap else "已创建领料流程单（暂不执行 SAP），配额已锁定，可随时点击「执行 SAP 领料」。",
    }


@app.post("/api/permits/batch/{batch_id}/dispatch-sap")
def dispatch_batch_to_sap(batch_id: str, user: dict = Depends(require_module("picking"))):
    """将已创建但尚未执行 SAP 的流程单（DRAFT）随时推入 SAP 自动领料队列"""
    ts = now_str()
    is_designer = str(user.get("role") or "").upper() == "DESIGNER"
    expired_detected = False
    with db_write() as conn:
        if is_designer:
            any_rows = conn.execute(
                "SELECT applicant_id FROM issue_permit WHERE rpa_batch_id = ?",
                (batch_id,),
            ).fetchall()
            if any_rows and any(int(r["applicant_id"] or 0) != int(user["id"]) for r in any_rows):
                raise HTTPException(status_code=403, detail="仅可查看或操作本人提交的领料单")
        rows = conn.execute(
            "SELECT * FROM issue_permit WHERE rpa_batch_id = ? AND status = 'DRAFT' ORDER BY rowid ASC",
            (batch_id,),
        ).fetchall()
        if not rows:
            raise HTTPException(status_code=400, detail="该流程单不存在或已推送至 SAP 队列")
        if user["role"] not in ("ENGINEER_ADMIN", "ADMIN") and any(int(r["applicant_id"] or 0) != int(user["id"]) for r in rows):
            detail_msg = "仅可查看或操作本人提交的领料单" if is_designer else "仅管理员或申请人本人可触发该流程单的 SAP 执行"
            raise HTTPException(status_code=403, detail=detail_msg)

        # 复检 1：是否已超过 expire_at 有效期（过期则提交事务置为 EXPIRED 后再报错）
        if any((r["expire_at"] or "").strip() and (r["expire_at"] or "").strip() < ts for r in rows):
            conn.execute(
                "UPDATE issue_permit SET status='EXPIRED', updated_at=? WHERE rpa_batch_id=? AND status='DRAFT'",
                (ts, batch_id),
            )
            conn.execute(
                "UPDATE issue_audit_trail SET exec_status='EXPIRED' WHERE permit_no=? AND exec_status='DRAFT'",
                (batch_id,),
            )
            expired_detected = True
        else:
            # 复检 2：按最新 sap_stock_snapshot + 他项项目预留（到货归属优先 + 优先级瀑布分配，排除本草稿自身锁定量）复核实时可领配额
            rem_own_dp: dict[tuple[str, str, str], float] = {}
            rem_free_dp: dict[tuple[str, str], float] = {}
            stock_errors: list[str] = []
            for r in rows:
                sc = str(r["sap_code"] or "")
                sl = str(r["storage_loc"] or "1001")
                proj_r = str(r["project_code"] or "").strip().upper()
                need_qty = float(r["req_qty"] or 0.0)
                label = (r["design_code"] or sc or "")
                mat_row = conn.execute("SELECT control_level FROM mdm_material_map WHERE sap_code=?", (sc,)).fetchone()
                ctrl = (mat_row["control_level"] if mat_row else "A") or "A"
                if ctrl != "A":
                    continue
                mk = (sc, sl)
                pk = (sc, sl, proj_r)
                if mk not in rem_free_dp:
                    sq = float((conn.execute(
                        "SELECT COALESCE(SUM(sap_qty),0) AS q FROM sap_stock_snapshot WHERE sap_code=? AND storage_loc=?",
                        (sc, sl),
                    ).fetchone() or {"q": 0})["q"] or 0)
                    uq = float((conn.execute(
                        "SELECT COALESCE(SUM(pick_qty),0) AS q FROM sap_picking_records WHERE sap_code=? AND storage_loc=? AND is_unposted_active=1",
                        (sc, sl),
                    ).fetchone() or {"q": 0})["q"] or 0)
                    other_lq = float((conn.execute(
                        f"SELECT COALESCE(SUM(req_qty),0) AS q FROM issue_permit WHERE sap_code=? AND storage_loc=? AND {_active_permit_lock_sql('issue_permit')} AND rpa_batch_id != ?",
                        (sc, sl, batch_id),
                    ).fetchone() or {"q": 0})["q"] or 0)
                    avail_phys = max(0.0, round(sq - uq - other_lq, 4))
                    resv_list = [dict(x) for x in conn.execute(
                        "SELECT * FROM project_reservation WHERE sap_code=? AND storage_loc=? AND remaining_qty > 0 ORDER BY priority ASC, project_code ASC",
                        (sc, sl),
                    ).fetchall()]
                    alloc_map, free_pool = allocate_project_stock(avail_phys, resv_list)
                    rem_free_dp[mk] = free_pool
                    for p_k_name, p_alloc in alloc_map.items():
                        rem_own_dp[(sc, sl, p_k_name)] = p_alloc
                avail_own = rem_own_dp.get(pk, 0.0)
                avail_free = rem_free_dp.get(mk, 0.0)
                rem_cap = max(0.0, round(avail_own + avail_free, 4))
                if need_qty > rem_cap + 1e-6:
                    shortage = round(need_qty - rem_cap, 4)
                    stock_errors.append(
                        f"物料 {label}({sl}) 项目 {proj_r} 当前实时可领上限仅 {rem_cap}（本项目预留实分 {avail_own} + 公共池 {avail_free}），本单需求 {need_qty}，缺口 {shortage}"
                    )
                use_own = min(avail_own, need_qty)
                use_free = max(0.0, round(need_qty - use_own, 4))
                rem_own_dp[pk] = max(0.0, round(avail_own - use_own, 4))
                rem_free_dp[mk] = max(0.0, round(avail_free - use_free, 4))
            if stock_errors:
                raise HTTPException(status_code=400, detail="推入 SAP 前配额与预留复检不足，已阻断：\n" + "\n".join(stock_errors[:8]))

            applicant_id = int(rows[0]["applicant_id"] or user["id"])
            _ensure_applicant_sap_cred_for_dispatch(conn, applicant_id, load_config())
            conn.execute(
                "UPDATE issue_permit SET status='QUEUED', updated_at=? WHERE rpa_batch_id=? AND status='DRAFT'",
                (ts, batch_id),
            )
            conn.execute(
                "UPDATE issue_audit_trail SET exec_status='QUEUED' WHERE permit_no=? AND exec_status='DRAFT'",
                (batch_id,),
            )
            existing_q = conn.execute(
                "SELECT task_id FROM sap_rpa_queue WHERE task_id=? OR batch_id=? LIMIT 1",
                (f"TASK-{batch_id}", batch_id),
            ).fetchone()
            if existing_q:
                conn.execute(
                    "UPDATE sap_rpa_queue SET status='QUEUED', step_msg='已手动触发执行 SAP 领料', error_msg='', updated_at=? WHERE task_id=?",
                    (ts, existing_q["task_id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO sap_rpa_queue (task_id, permit_no, batch_id, user_id, task_type, status, step_msg, created_at, updated_at) VALUES (?, ?, ?, ?, 'CREATE_PICK', 'QUEUED', '已手动触发执行 SAP 领料', ?, ?)",
                    (f"TASK-{batch_id}", batch_id, batch_id, applicant_id, ts, ts),
                )
    if expired_detected:
        raise HTTPException(status_code=400, detail="领料单已过期，请重新提交")
    kicked = kick_rpa_after_submit(f"dispatch {batch_id}")
    hint = "" if kicked else rpa_auto_hint()
    return {
        "ok": True,
        "flow_no": batch_id,
        "batch_id": batch_id,
        "count": len(rows),
        "status": "QUEUED",
        "rpa_auto_started": kicked,
        "rpa_hint": hint,
        "message": f"流程单 {batch_id}（{len(rows)} 项物料）已推入 SAP 领料队列。",
    }


@app.get("/api/permits/import-template")
def download_permit_import_template(user: dict = Depends(get_current_user)):
    """下载设计师极简 3 列领料批量导入模板（物料编码*、领料数量*、备注；SAP 其余字段自动按申请单表头填充）"""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "领料批量导入模板"
    headers = [
        ("物料编码*", True, 26),
        ("领料数量*", True, 14),
        ("备注", False, 34),
    ]
    for c_idx, (title, is_req, col_w) in enumerate(headers, start=1):
        cell = ws.cell(1, c_idx, title)
        cell.font = Font(name="微软雅黑", size=10, bold=True, color="FF0000" if is_req else "000000")
        cell.fill = PatternFill("solid", fgColor="F5F5F7")
        cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[openpyxl.utils.get_column_letter(c_idx)].width = col_w

    # 预置第 2~500 行物料编码列为文本格式(@)，防止 Excel 自动吞前导零或转科学计数法
    for r_i in range(2, 501):
        ws.cell(r_i, 1).number_format = "@"

    sample = ["0766-60200-001-P01", 1, "选填：用途/机台号（填写时请覆盖或删除本示例行）"]
    for c_idx, val in enumerate(sample, start=1):
        sc = ws.cell(2, c_idx, val)
        sc.font = Font(name="微软雅黑", size=10, italic=True, color="666666")
        if c_idx == 1:
            sc.number_format = "@"

    ws2 = wb.create_sheet("填写说明")
    ws2.column_dimensions["A"].width = 96
    ws2.cell(1, 1, "1. 设计师仅需填写 3 列：物料编码*、领料数量*、备注（选填）；其余 SAP 字段（订单号、工厂、存储地点、移动类型、特殊库存、需求日期等）系统自动按申请单表头填充。").font = Font(name="微软雅黑", bold=True)
    ws2.cell(2, 1, "2. 上传前请先在页面填好申请单表头（领用项目、存储地点、工厂、生产/内部订单号* 等）；系统严格按 AI-Material Data 主数据自动映射 SAP 编码，确保与 SAP 完全一致。").font = Font(name="微软雅黑", color="FF0000", bold=True)
    ws2.cell(3, 1, "3. 同一份导入表格中不允许出现重复物料编码（发现重复将报错拦截，请合并数量或删重后再上传）；兼容旧版 16 列模板。").font = Font(name="微软雅黑")

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=PMCS_Picking_Import_Template.xlsx"},
    )


def _pick_excel_col(cols: list[str], candidates: tuple[str, ...]) -> str:
    col_set = set(cols)
    for name in candidates:
        if name in col_set:
            return name
    return ""


@app.post("/api/permits/batch-preview-excel")
def batch_preview_excel(
    file: UploadFile = File(...),
    project_code: str = Query(default="FB"),
    default_order_no: str = Query(default=""),
    default_storage_loc: str = Query(default=""),
    default_plant: str = Query(default=""),
    default_movement_type: str = Query(default=""),
    default_special_stock: str = Query(default=""),
    default_customer_code: str = Query(default=""),
    default_sales_order: str = Query(default=""),
    default_sales_order_item: str = Query(default=""),
    default_wbs_element: str = Query(default=""),
    default_req_date: str = Query(default=""),
    user: dict = Depends(require_module("picking")),
):
    _validate_upload_filename(file.filename)
    raw = file.file.read()
    try:
        df = pd.read_excel(io.BytesIO(raw), sheet_name=0, dtype=str).fillna("")
    except (zipfile.BadZipFile, OSError, ValueError, KeyError, Exception):
        raise HTTPException(status_code=400, detail=_EXCEL_PARSE_ERROR_MSG)

    # 规范化表头空白字符
    df.columns = [str(c).replace("\ufeff", "").strip() for c in df.columns]
    cols = list(df.columns)
    code_col = _pick_excel_col(cols, ("物料编码*", "物料编码", "物料*", "物料"))
    qty_col = _pick_excel_col(cols, ("领料数量*", "领料数量", "数量*", "数量"))
    remark_col = _pick_excel_col(cols, ("备注", "行备注", "领料备注"))
    if not code_col or not qty_col:
        raise HTTPException(
            status_code=400,
            detail="Excel 缺少必填列「物料编码*」或「领料数量*」，请先下载最新 3 列《领料批量导入模板》后再上传",
        )

    # 校验单头必填项（要求先填表头再导入 Excel；若旧 16 列模板自带订单号也兼容）
    hdr_order = default_order_no.strip()
    hdr_plant = default_plant.strip()
    hdr_loc = default_storage_loc.strip()
    hdr_mv = default_movement_type.strip()
    hdr_sp = default_special_stock.strip().upper()
    hdr_cust = default_customer_code.strip()
    hdr_so = default_sales_order.strip()
    hdr_so_item = default_sales_order_item.strip()
    hdr_wbs = default_wbs_element.strip()
    hdr_req_date = default_req_date.strip()

    order_col = _pick_excel_col(cols, ("订单号*", "订单号"))
    plant_col = _pick_excel_col(cols, ("工厂*", "工厂"))
    loc_col = _pick_excel_col(cols, ("存储地点*", "存储地点"))
    mv_col = _pick_excel_col(cols, ("移动类型",))
    sp_col = _pick_excel_col(cols, ("特殊库存",))
    batch_col = _pick_excel_col(cols, ("批次",))
    cust_col = _pick_excel_col(cols, ("客户",))
    req_date_col = _pick_excel_col(cols, ("需求日期",))
    so_col = _pick_excel_col(cols, ("销售订单号",))
    so_item_col = _pick_excel_col(cols, ("销售订单行项目",))
    wbs_col = _pick_excel_col(cols, ("WBS元素",))
    cc_col = _pick_excel_col(cols, ("成本中心",))
    desc_col = _pick_excel_col(cols, ("物料描述(选填)", "物料描述"))

    # 极简 3 列模板下（无订单号列），必须先填好申请单表头
    if not order_col and not hdr_order:
        raise HTTPException(status_code=400, detail="请先在页面填好申请单表头（生产/内部订单号*），再导入 Excel")
    if not sp_col:
        if hdr_sp == "B" and not hdr_cust:
            raise HTTPException(status_code=400, detail="表头特殊库存为 B，请先填写「客户代码*」再导入 Excel")
        if hdr_sp == "E" and (not hdr_so or not hdr_so_item):
            raise HTTPException(status_code=400, detail="表头特殊库存为 E，请先填写「销售订单号*」和「行项目*」再导入 Excel")
        if hdr_sp == "Q" and not hdr_wbs:
            raise HTTPException(status_code=400, detail="表头特殊库存为 Q，请先填写「WBS 元素*」再导入 Excel")

    cfg = load_config()
    rows_out = []
    seen_mat_rows: dict[str, int] = {}
    duplicate_errors: list[str] = []
    running_preview_used: dict[tuple[str, str, str], float] = {}
    with db_read() as conn:
        for idx, r in df.iterrows():
            excel_row_no = int(idx) + 2
            raw_code_orig = str(r.get(code_col, "") or "")
            raw_code = clean_str(raw_code_orig.replace("\u200b", "").replace("\xa0", ""))
            raw_qty_val = r.get(qty_col, "")
            raw_qty_str = clean_str(raw_qty_val)
            remark = clean_str(r.get(remark_col, "")) if remark_col else ""

            # 统一以页面申请单表头为准（极简 3 列模板直接继承表头；旧 16 列模板若行内留空同样继承表头）
            mv = (clean_str(r.get(mv_col)) if mv_col else "") or hdr_mv or cfg.get("default_movement_type", "261")
            sp = ((clean_str(r.get(sp_col)) if sp_col else "") or hdr_sp).upper()
            order_no = hdr_order or (clean_str(r.get(order_col)) if order_col else "")
            plant = hdr_plant or (clean_str(r.get(plant_col)) if plant_col else "") or cfg.get("default_plant", "3300")
            loc = hdr_loc or (clean_str(r.get(loc_col)) if loc_col else "") or "1001"
            batch_no = clean_str(r.get(batch_col)) if batch_col else ""
            cust = hdr_cust or (clean_str(r.get(cust_col)) if cust_col else "")
            req_date = hdr_req_date or (clean_str(r.get(req_date_col)) if req_date_col else "")
            so = hdr_so or (clean_str(r.get(so_col)) if so_col else "")
            so_item = hdr_so_item or (clean_str(r.get(so_item_col)) if so_item_col else "")
            wbs = hdr_wbs or (clean_str(r.get(wbs_col)) if wbs_col else "")
            cc = clean_str(r.get(cc_col)) if cc_col else ""

            # 跳过纯空行
            if not raw_code and not raw_qty_str and not remark:
                continue

            qty = to_float(raw_qty_val)
            qty_nonfinite = (not raw_qty_str) or (not math.isfinite(qty))
            if not math.isfinite(qty):
                qty = 0.0

            field_errs = []
            if not raw_code:
                field_errs.append("物料编码* 不能为空")
            if qty_nonfinite:
                field_errs.append("领料数量* 必须为有效有限数值")
            try:
                req_obj = PermitApplyReq(
                    project_code=project_code, code=raw_code, storage_loc=loc, req_qty=qty,
                    movement_type=mv, special_stock=sp, order_no=order_no, plant=plant,
                    batch_no=batch_no, cost_center=cc, customer_code=cust, req_date=req_date,
                    sales_order=so, sales_order_item=so_item, wbs_element=wbs, remark=remark,
                )
                for fe in _validate_sap_template_fields(req_obj):
                    if fe not in field_errs:
                        field_errs.append(fe)
            except HTTPException as he:
                msg = str(he.detail or "字段校验失败")
                if msg not in field_errs:
                    field_errs.append(msg)
                qty = 0.0
            except Exception as exc:
                msg = f"字段格式非法：{exc}"
                if msg not in field_errs:
                    field_errs.append(msg)
                qty = 0.0

            info = compute_material_quota(conn, raw_code, loc, project_code) if raw_code else None
            mat = (info["material"] or {}) if info else {}
            sap_code_mapped = str((info or {}).get("sap_code") or "").strip() if mat else ""
            mapping_found = bool(mat and sap_code_mapped)
            if raw_code and not mapping_found:
                field_errs.append(f"物料编码 {raw_code} 未在 AI-Material Data 主数据表中找到有效 SAP 映射关系")
            elif mapping_found and qty > 0:
                u_err = _validate_qty_by_unit(qty, mat.get("unit") or "")
                if u_err:
                    field_errs.append(u_err)

            # 逐行导入严格防重：按映射后的唯一 SAP 编码（或原始物料编码）查重，发现重复直接报错
            is_duplicate = False
            duplicate_of_row = None
            if raw_code:
                dup_key = (sap_code_mapped if mapping_found else raw_code).strip().upper()
                if dup_key in seen_mat_rows:
                    is_duplicate = True
                    duplicate_of_row = seen_mat_rows[dup_key]
                    disp_code = mat.get("design_code") or raw_code
                    dup_msg = f"重复物料编码：{disp_code} 与第 {duplicate_of_row} 行重复（不允许重复，请合并数量或删重后重新上传）"
                    field_errs.append(dup_msg)
                    duplicate_errors.append(f"第{excel_row_no}行: {dup_msg}")
                else:
                    seen_mat_rows[dup_key] = excel_row_no

            quota_ok = True
            quota_msg = ""
            rem_cap_p = info["max_for_project"] if info else 0.0
            if info and mapping_found:
                rk = (sap_code_mapped, loc, project_code.strip().upper())
                already_p = running_preview_used.get(rk, 0.0)
                rem_cap_p = max(0.0, round(info["max_for_project"] - already_p, 4))
                if mat.get("control_level", "A") == "A" and qty > rem_cap_p + 1e-6:
                    quota_ok = False
                    quota_msg = f"超配额：申请 {qty} > 剩余可领 {rem_cap_p}" + (f"（同批已占 {already_p}）" if already_p > 0 else "")
                elif not field_errs:
                    running_preview_used[rk] = round(already_p + qty, 4)

            rows_out.append({
                "row_no": excel_row_no,
                "project_code": project_code,
                "movement_type": mv,
                "special_stock": sp,
                "order_no": order_no,
                "design_code": mat.get("design_code") or raw_code,
                "sap_code": sap_code_mapped,
                "code": mat.get("design_code") or raw_code,
                "unit": mat.get("unit") or "",
                "mapping_found": mapping_found,
                "is_duplicate": is_duplicate,
                "duplicate_of_row": duplicate_of_row,
                "material_name": mat.get("material_name", "") or (clean_str(r.get(desc_col)) if desc_col else ""),
                "plant": plant,
                "storage_loc": loc,
                "batch_no": batch_no,
                "req_qty": qty,
                "customer_code": cust,
                "req_date": req_date,
                "sales_order": so,
                "sales_order_item": so_item,
                "wbs_element": wbs,
                "cost_center": cc,
                "remark": remark,
                "sap_qty": info["sap_qty"] if info else 0,
                "open_po_total": info["open_po_total"] if info else 0,
                "max_for_project": info["max_for_project"] if info else 0,
                "has_unposted": info["has_unposted_warning"] if info else False,
                "unposted_cnt": len(info["unposted_picking"]) if info else 0,
                "field_errors": field_errs,
                "quota_ok": quota_ok,
                "quota_msg": quota_msg,
                "can_submit": len(field_errs) == 0 and quota_ok and not is_duplicate,
            })
    return {
        "items": rows_out,
        "has_duplicates": len(duplicate_errors) > 0,
        "duplicate_errors": duplicate_errors,
        "total_rows": len(rows_out),
    }


@app.get("/api/permits/export-sap-template")
def export_sap_picking_template(status: str = "QUEUED", user: dict = Depends(require_module("picking"))):
    """导出完全符合《计划外领料导入模板.xlsx》规范的 SAP 导入文件（第一页签即数据，红色标注必填列）"""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "生产计划外领料导入模板"

    headers = [
        ("移动类型", False), ("特殊库存", False), ("订单号*", True), ("成本中心", False),
        ("资产编号", False), ("资产次级编号", False), ("工序号", False), ("物料*", True),
        ("物料描述", False), ("工厂*", True), ("存储地点*", True), ("批次", False),
        ("客户", False), ("需求日期", False), ("领料数量*", True), ("销售订单号", False),
        ("销售订单行项目", False), ("WBS元素", False), ("备注", False),
    ]
    for c_idx, (title, is_req) in enumerate(headers, start=1):
        cell = ws.cell(1, c_idx, title)
        cell.font = Font(name="微软雅黑", size=10, bold=True, color="FF0000" if is_req else "000000")
        cell.fill = PatternFill("solid", fgColor="F5F5F7")
        cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[openpyxl.utils.get_column_letter(c_idx)].width = 16 if is_req else 14

    with db_read() as conn:
        sql = "SELECT p.* FROM issue_permit p WHERE 1=1"
        params = []
        if str(user.get("role") or "").upper() == "DESIGNER":
            sql += " AND p.applicant_id = ?"
            params.append(int(user["id"]))
        if status and status != "ALL":
            st_list = [s.strip().upper() for s in status.split(",") if s.strip()]
            if len(st_list) == 1:
                sql += " AND p.status = ?"
                params.append(st_list[0])
            elif st_list:
                sql += f" AND p.status IN ({','.join(['?'] * len(st_list))})"
                params.extend(st_list)
        sql += " ORDER BY p.created_at DESC LIMIT 500"
        rows = conn.execute(sql, params).fetchall()

    if not rows:
        ws.cell(2, 1, "261")
    else:
        for r_idx, r in enumerate(rows, start=2):
            ws.cell(r_idx, 1, _sanitize_excel_cell(r["movement_type"] or "261"))
            ws.cell(r_idx, 2, _sanitize_excel_cell(r["special_stock"] or ""))
            ws.cell(r_idx, 3, _sanitize_excel_cell(r["order_no"] or ""))
            ws.cell(r_idx, 4, _sanitize_excel_cell(r["cost_center"] or ""))
            ws.cell(r_idx, 8, _sanitize_excel_cell(r["sap_code"]))
            ws.cell(r_idx, 9, _sanitize_excel_cell(r["material_name"] or ""))
            ws.cell(r_idx, 10, _sanitize_excel_cell(r["plant"] or "3300"))
            ws.cell(r_idx, 11, _sanitize_excel_cell(r["storage_loc"]))
            ws.cell(r_idx, 12, _sanitize_excel_cell(r["batch_no"] or ""))
            ws.cell(r_idx, 13, _sanitize_excel_cell(r["customer_code"] or ""))
            ws.cell(r_idx, 14, _sanitize_excel_cell(r["req_date"] or ""))
            ws.cell(r_idx, 15, float(r["req_qty"]))
            ws.cell(r_idx, 16, _sanitize_excel_cell(r["sales_order"] or ""))
            ws.cell(r_idx, 17, _sanitize_excel_cell(r["sales_order_item"] or ""))
            ws.cell(r_idx, 18, _sanitize_excel_cell(r["wbs_element"] or ""))
            ws.cell(r_idx, 19, _sanitize_excel_cell(f"[{r['project_code']}|物料编码:{r['design_code'] or r['sap_code']}] {r['remark'] or ''}".strip()))

    ws2 = wb.create_sheet("重要！！填写说明")
    ws2.cell(1, 1, "上传文件时，EXCEL页面需保持在第一个页签，否则上传会报错！！！").font = Font(color="FF0000", bold=True)
    notes = [
        ["领退料类别", "类别描述", "移动类型", "特殊库存类型", "使用业务场景", "填写字段说明"],
        ["生产领料", "计划外领料", "261", "空", "计划外领料（从通用库存）", "261、物料号、工厂、库存地点、领料数量、生产订单号"],
        ["生产领料", "计划外领料", "261", "B", "计划外领料（从B库存）", "261、物料号、工厂、库存地点、领料数量、生产订单号、客户"],
        ["生产领料", "计划外领料", "261", "E", "计划外领料（从E库存）", "261、物料号、工厂、库存地点、领料数量、生产订单号、销售订单、销售订单行"],
        ["生产领料", "计划外领料", "261", "Q", "计划外领料（从Q库存）", "261、物料号、工厂、库存地点、领料数量、生产订单号、WBS编号"],
    ]
    for r_i, row_vals in enumerate(notes, start=3):
        for c_i, v in enumerate(row_vals, start=2):
            ws2.cell(r_i, c_i, v)
    ws2.cell(8, 2, "有批次的物料需要填写批次！！！").font = Font(color="FF0000", bold=True)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=SAP_261_Picking_Import.xlsx"},
    )


@app.get("/api/permits")
def list_permits(status: str = "", project_code: str = "", q: str = "", limit: int = 500, user: dict = Depends(require_module("picking"))):
    eff_limit = min(max(10, limit), 20000)
    with db_read() as conn:
        where_sql = "WHERE 1=1"
        params = []
        if str(user.get("role") or "").upper() == "DESIGNER" and not int(user.get("can_print_all_permits") or 0):
            where_sql += " AND p.applicant_id = ?"
            params.append(int(user["id"]))
        if status and status != "ALL":
            where_sql += " AND p.status = ?"
            params.append(status)
        if project_code and project_code != "ALL":
            where_sql += " AND p.project_code = ?"
            params.append(project_code)
        if q.strip():
            like = f"%{q.strip()}%"
            q_match = "(p.rpa_batch_id LIKE ? OR p.permit_no LIKE ? OR p.sap_pick_no LIKE ? OR p.sap_doc_no LIKE ? OR p.design_code LIKE ? OR p.sap_code LIKE ? OR p.material_name LIKE ? OR p.order_no LIKE ? OR p.applicant_name LIKE ?)"
            sub_q_match = "(rpa_batch_id LIKE ? OR permit_no LIKE ? OR sap_pick_no LIKE ? OR sap_doc_no LIKE ? OR design_code LIKE ? OR sap_code LIKE ? OR material_name LIKE ? OR order_no LIKE ? OR applicant_name LIKE ?)"
            where_sql += f" AND ({q_match} OR (COALESCE(p.rpa_batch_id, '') != '' AND p.rpa_batch_id IN (SELECT DISTINCT rpa_batch_id FROM issue_permit WHERE COALESCE(rpa_batch_id, '') != '' AND {sub_q_match})))"
            params.extend([like] * 18)
        total_lines = conn.execute(f"SELECT COUNT(*) AS c FROM issue_permit p {where_sql}", params).fetchone()["c"]
        sql = f"SELECT p.* FROM issue_permit p {where_sql} ORDER BY p.created_at DESC, p.rowid ASC LIMIT ?"
        rows = [dict(r) for r in conn.execute(sql, params + [eff_limit]).fetchall()]
        # Attach latest RPA queue state & queue position per flow (batch_id) or legacy permit_no (仅按需查活跃队列与当前页单据，避免全表扫描历史队列)
        q_map = {}
        queued_order = []
        for qr in conn.execute(
            "SELECT id, permit_no, batch_id FROM sap_rpa_queue WHERE status IN ('QUEUED', 'PENDING') ORDER BY id ASC"
        ).fetchall():
            key = (qr["batch_id"] or "").strip() or qr["permit_no"]
            if key and key not in queued_order:
                queued_order.append(key)
        pos_map = {k: idx + 1 for idx, k in enumerate(queued_order)}
        if rows:
            page_batches = sorted({(it.get("rpa_batch_id") or "").strip() for it in rows if (it.get("rpa_batch_id") or "").strip()})
            page_pnos = sorted({(it.get("permit_no") or "").strip() for it in rows if (it.get("permit_no") or "").strip()})
            matched_q: list[dict] = []
            for i in range(0, len(page_batches), 400):
                ch = page_batches[i : i + 400]
                ph_q = ",".join("?" for _ in ch)
                matched_q.extend(
                    dict(r) for r in conn.execute(
                        f"SELECT id, task_id, permit_no, batch_id, status, step_msg, error_msg FROM sap_rpa_queue WHERE batch_id IN ({ph_q}) ORDER BY id ASC",
                        ch,
                    ).fetchall()
                )
            for i in range(0, len(page_pnos), 400):
                ch = page_pnos[i : i + 400]
                ph_q = ",".join("?" for _ in ch)
                matched_q.extend(
                    dict(r) for r in conn.execute(
                        f"SELECT id, task_id, permit_no, batch_id, status, step_msg, error_msg FROM sap_rpa_queue WHERE permit_no IN ({ph_q}) ORDER BY id ASC",
                        ch,
                    ).fetchall()
                )
            matched_q.sort(key=lambda x: int(x.get("id") or 0))
            for qrd in matched_q:
                key = (qrd.get("batch_id") or "").strip() or qrd["permit_no"]
                q_map[key] = qrd
                q_map[qrd["permit_no"]] = qrd
        pick_nos = [str(it.get("sap_pick_no") or "").strip() for it in rows if str(it.get("sap_pick_no") or "").strip()]
        appr_map = _approved_pick_no_map(conn, pick_nos)
        pdf_set = _existing_pdf_set()
        for item in rows:
            fkey = (item.get("rpa_batch_id") or "").strip() or item["permit_no"]
            qinfo = q_map.get(fkey) or q_map.get(item["permit_no"])
            item["rpa_status"] = qinfo["status"] if qinfo else ""
            item["rpa_step_msg"] = (qinfo.get("step_msg") or "") if qinfo else ""
            item["rpa_task_id"] = qinfo["task_id"] if qinfo else ""
            item["rpa_queue_pos"] = pos_map.get(fkey, 0)
            pno = str(item.get("sap_pick_no") or "").strip()
            has_pdf = bool((item.get("sap_pdf_path") or "").strip()) or (pno.upper() in pdf_set if pno else False)
            item["has_pdf"] = has_pdf
            if pno and pno.upper() in appr_map:
                ok_exp, _ = appr_map[pno.upper()]
                item["can_export_pdf"] = bool(ok_exp)
            else:
                st_cur = str(item.get("sap_approval_status") or "").strip()
                item["can_export_pdf"] = bool(
                    st_cur in ("批准", "待打印PDF", "已批准")
                    or st_cur.upper() == "APPROVED"
                    or str(item.get("status") or "").upper() == "SUCCESS"
                )
    return {"items": rows, "total_lines": total_lines}


# ==================== SAP RPA 自动领料 & PDF 领料单 ====================
@app.get("/api/permits/{permit_no}/sap-excel")
def download_permit_sap_excel(permit_no: str, user: dict = Depends(require_module("picking"))):
    """下载严格按 SAP 计划外领料模板生成的无空行 Excel（支持直接传流程单号 FL... 或旧版单号）"""
    with db_read() as conn:
        permits = [dict(r) for r in conn.execute(
            "SELECT * FROM issue_permit WHERE rpa_batch_id = ? ORDER BY rowid ASC", (permit_no,)
        ).fetchall()]
        if not permits:
            p = conn.execute("SELECT * FROM issue_permit WHERE permit_no = ?", (permit_no,)).fetchone()
            if not p:
                raise HTTPException(status_code=404, detail="流程单不存在")
            p = dict(p)
            bid = (p.get("rpa_batch_id") or "").strip()
            if bid:
                permits = [dict(r) for r in conn.execute(
                    "SELECT * FROM issue_permit WHERE rpa_batch_id = ? ORDER BY rowid ASC", (bid,)
                ).fetchall()]
            else:
                permits = [p]
        if user["role"] not in ("ENGINEER_ADMIN", "ADMIN", "WAREHOUSE"):
            if any(int(x.get("applicant_id") or 0) != int(user["id"]) for x in permits):
                detail_msg = "仅可查看或操作本人提交的领料单" if str(user.get("role") or "").upper() == "DESIGNER" else "无权下载他人领料单 SAP 模板"
                raise HTTPException(status_code=403, detail=detail_msg)
    out_path = generate_unplanned_picking_excel(permits)
    fname = out_path.name
    try:
        data = out_path.read_bytes()
    finally:
        try:
            out_path.unlink(missing_ok=True)
        except Exception:
            pass
    from urllib.parse import quote
    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


# ==================== General PDF Print Approval & Traceability Center (文件打印申请与审批 · 支持一单多 PDF) ====================
_PRINT_REQ_DESIGNER_MAX_FILES = 10
_PRINT_REQ_DESIGNER_MAX_MB = 20
_PRINT_REQ_DESIGNER_MAX_PAGES = 50
_PRINT_REQ_ADMIN_MAX_FILES = 20
_PRINT_REQ_ADMIN_MAX_MB = 50
_PRINT_REQ_ADMIN_MAX_PAGES = 200
_PRINT_REQ_MAX_COPIES = 5


def _get_print_requests_dir() -> Path:
    d = _db_mod.DB_PATH.parent / "print_requests"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _count_pdf_pages(raw: bytes) -> int:
    """
    纯标准库 PDF 页数解析（兼容常规 PDF 及 PDF 1.5+ FlateDecode 对象流 /ObjStm）：
    1. 优先提取 /Type /Pages 字典中的最大 /Count N（PDF 规范中根节点 /Count 即总页数）；
    2. 同时扫描 FlateDecode 压缩流内的对象流；
    3. 兜底统计 /Type /Page（非 /Pages）出现次数；若仍无法识别（加密等）返回 0 表示未知。
    """
    import zlib

    pages_counts: list[int] = []
    leaf_pages = 0

    re_pages_dict = re.compile(rb"<<(?:(?!(?:<<|>>)).)*?/Type\s*/Pages\b(?:(?!(?:<<|>>)).)*?>>", re.S)
    re_count = re.compile(rb"/Count\s+(\d+)\b")
    re_leaf = re.compile(rb"/Type\s*/Page\b(?!s)")

    def _scan_blob(blob: bytes) -> None:
        nonlocal leaf_pages
        for m in re_pages_dict.finditer(blob):
            cm = re_count.search(m.group(0))
            if cm:
                try:
                    v = int(cm.group(1))
                    if 0 < v < 100000:
                        pages_counts.append(v)
                except Exception:
                    pass
        leaf_pages += len(re_leaf.findall(blob))

    _scan_blob(raw)
    if pages_counts:
        return max(pages_counts)

    re_stream = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.S)
    scanned_streams = 0
    for sm in re_stream.finditer(raw):
        if scanned_streams >= 80:
            break
        chunk = sm.group(1)
        if len(chunk) > 2 * 1024 * 1024:
            continue
        if len(chunk) < 6 or chunk[0] != 0x78:
            continue
        scanned_streams += 1
        try:
            decomp = zlib.decompress(chunk)
        except Exception:
            continue
        if b"/Page" in decomp:
            _scan_blob(decomp)
            if pages_counts:
                return max(pages_counts)

    return max(pages_counts) if pages_counts else leaf_pages


def _next_print_request_no(conn) -> str:
    day = datetime.now().strftime("%Y%m%d")
    prefix = f"PRT{day}"
    row = conn.execute(
        "SELECT request_no FROM print_request WHERE request_no LIKE ? ORDER BY request_no DESC LIMIT 1",
        (f"{prefix}%",),
    ).fetchone()
    seq = 1
    if row and row["request_no"]:
        tail = str(row["request_no"])[len(prefix):]
        if tail.isdigit():
            seq = int(tail) + 1
    return f"{prefix}{seq:04d}"


def _enqueue_print_request_job(job_key: str, copies: int, actor: str, label: str = "") -> dict:
    """将已审批通过的 PDF 附件入队至远端物理打印机直打队列（复用 skzb39 现有打印通道，按入队顺序出纸）"""
    ts = now_str()
    now_ts = time.time()
    n_copies = max(1, min(_PRINT_REQ_MAX_COPIES, int(copies or 1)))
    with _PAPER_PRINT_LOCK:
        cur = _PAPER_PRINT_JOBS.get(job_key)
        if cur and cur.get("status") in ("QUEUED", "RUNNING"):
            cur_age = now_ts - float(cur.get("updated_ts") or cur.get("requested_ts") or 0)
            if cur_age < 180.0:
                return dict(cur)
        job = {
            "pick_no": job_key,
            "plant": "3300",
            "copies": n_copies,
            "need_fetch_pdf": False,
            "is_print_request": True,
            "status": "QUEUED",
            "printer_name": "",
            "message": f"已下发{label}至内网实体打印机（{n_copies} 份），预计 3~5 秒出纸...",
            "error": "",
            "requested_by": actor,
            "requested_at": ts,
            "requested_ts": now_ts,
            "updated_at": ts,
            "updated_ts": now_ts,
        }
        _PAPER_PRINT_JOBS[job_key] = job
        return dict(job)


def _sync_parent_print_status_from_files(conn, request_no: str, ts: str, prn: str = "", actor_name: str = "") -> None:
    """根据子表 print_request_file 的最新状态自动汇总父单 print_request 的 print_status / print_count / 错误摘要"""
    frows = conn.execute(
        "SELECT * FROM print_request_file WHERE request_no = ? ORDER BY file_seq ASC",
        (request_no,),
    ).fetchall()
    if not frows:
        return
    statuses = [str(f["print_status"] or "NONE").upper() for f in frows]
    counts = [int(f["print_count"] or 0) for f in frows]
    min_cnt = min(counts) if counts else 0

    if any(s == "RUNNING" for s in statuses):
        agg_st = "RUNNING"
    elif any(s == "QUEUED" for s in statuses):
        agg_st = "QUEUED"
    elif any(s == "FAILED" for s in statuses):
        agg_st = "FAILED"
    elif all(s == "PRINTED" for s in statuses) and min_cnt > 0:
        agg_st = "PRINTED"
    elif any(c > 0 for c in counts):
        agg_st = "PARTIAL"
    else:
        agg_st = "NONE"

    err_parts = [
        f"#{f['file_seq']} {f['file_name']}: {f['last_print_error']}"
        for f in frows
        if str(f["print_status"] or "").upper() == "FAILED" and (f["last_print_error"] or "").strip()
    ]
    agg_err = "；".join(err_parts[:3])
    last_prn = prn or next((str(f["last_printer"]) for f in reversed(frows) if f["last_printer"]), "")
    last_by = actor_name or next((str(f["last_printed_by"]) for f in reversed(frows) if f["last_printed_by"]), "")
    last_at = max((str(f["last_printed_at"] or "") for f in frows), default="")

    conn.execute(
        """
        UPDATE print_request
        SET print_status = ?, print_count = ?,
            last_printer = COALESCE(NULLIF(?, ''), last_printer),
            last_printed_by = COALESCE(NULLIF(?, ''), last_printed_by),
            last_printed_at = COALESCE(NULLIF(?, ''), last_printed_at),
            last_print_error = ?, updated_at = ?
        WHERE request_no = ?
        """,
        (agg_st, min_cnt, last_prn, last_by, last_at, agg_err, ts, request_no),
    )


def _get_request_files_in_conn(conn, request_no: str) -> list[dict]:
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM print_request_file WHERE request_no = ? ORDER BY file_seq ASC",
            (request_no,),
        ).fetchall()
    ]
    if rows:
        return rows
    # 兜底兼容：若极端情况下父单存在而无子表行，构造只读视图
    pr = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (request_no,)).fetchone()
    if not pr:
        return []
    return [{
        "id": 0,
        "request_no": pr["request_no"],
        "file_seq": 1,
        "job_key": pr["request_no"],
        "file_name": pr["file_name"],
        "pdf_path": pr["pdf_path"],
        "file_size": pr["file_size"],
        "page_count": pr["page_count"],
        "copies": pr["copies"],
        "print_status": pr["print_status"],
        "print_count": pr["print_count"],
        "last_printer": pr["last_printer"],
        "last_printed_by": pr["last_printed_by"],
        "last_printed_at": pr["last_printed_at"],
        "last_print_error": pr["last_print_error"],
    }]


def _is_print_admin(user: dict) -> bool:
    return str(user.get("role") or "").upper() in ("ENGINEER_ADMIN", "ADMIN")


@app.get("/api/print-requests")
def list_print_requests(
    status: str = "ALL",
    project_code: str = "",
    q: str = "",
    user: dict = Depends(require_module("print-center")),
):
    admin_flag = _is_print_admin(user)
    st_u = (status or "ALL").strip().upper()
    proj_u = (project_code or "").strip().upper()
    kw = (q or "").strip()

    with db_read() as conn:
        sql = "SELECT * FROM print_request WHERE 1=1"
        params: list = []
        if not admin_flag:
            sql += " AND applicant_id = ?"
            params.append(int(user["id"]))
        if st_u and st_u != "ALL":
            sql += " AND status = ?"
            params.append(st_u)
        if proj_u and proj_u != "ALL":
            sql += " AND UPPER(project_code) = ?"
            params.append(proj_u)
        if kw:
            like = f"%{kw}%"
            sql += (
                " AND (request_no LIKE ? OR title LIKE ? OR file_name LIKE ? OR applicant_name LIKE ? "
                "OR purpose LIKE ? OR project_code LIKE ? "
                "OR EXISTS (SELECT 1 FROM print_request_file pf WHERE pf.request_no = print_request.request_no AND pf.file_name LIKE ?))"
            )
            params.extend([like, like, like, like, like, like, like])
        sql += " ORDER BY CASE WHEN status='PENDING' THEN 0 ELSE 1 END ASC, id DESC LIMIT 1000"
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        pending_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM print_request WHERE status = 'PENDING'"
                + ("" if admin_flag else " AND applicant_id = ?"),
                () if admin_flag else (int(user["id"]),),
            ).fetchone()[0]
            or 0
        )

        req_nos = [r["request_no"] for r in rows]
        files_map: dict[str, list[dict]] = {}
        for i in range(0, len(req_nos), 400):
            chunk = req_nos[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            for pf in conn.execute(
                f"SELECT * FROM print_request_file WHERE request_no IN ({ph}) ORDER BY request_no ASC, file_seq ASC",
                chunk,
            ).fetchall():
                files_map.setdefault(pf["request_no"], []).append(dict(pf))

    # 合并内存中的实时打印进度与逐份完成统计
    with _PAPER_PRINT_LOCK:
        for r in rows:
            flist = files_map.get(r["request_no"]) or []
            r["file_count"] = max(1, len(flist) if flist else int(r.get("file_count") or 1))
            r["files"] = flist
            done_files = 0
            failed_files = 0
            busy_files = 0
            for f in flist:
                job = _PAPER_PRINT_JOBS.get(f["job_key"])
                if job and job.get("status") in ("QUEUED", "RUNNING"):
                    f["print_status"] = job["status"]
                    busy_files += 1
                fst = str(f.get("print_status") or "NONE").upper()
                if fst == "PRINTED" or int(f.get("print_count") or 0) > 0:
                    done_files += 1
                if fst == "FAILED":
                    failed_files += 1
            r["printed_files"] = done_files
            r["failed_files"] = failed_files
            if busy_files > 0:
                r["print_status"] = "RUNNING" if any(f.get("print_status") == "RUNNING" for f in flist) else "QUEUED"
                r["live_message"] = f"正在按顺序出纸（已完成 {done_files}/{len(flist)} 份）"
            else:
                # 兼容旧单无子表时的内存态
                job_p = _PAPER_PRINT_JOBS.get(r["request_no"])
                if job_p and job_p.get("status") in ("QUEUED", "RUNNING"):
                    r["print_status"] = job_p["status"]
                    r["live_message"] = job_p.get("message") or ""

    return {
        "items": rows,
        "pending_count": pending_cnt,
        "robot_online": _is_remote_robot_online(),
        "limits": {
            "max_files": _PRINT_REQ_ADMIN_MAX_FILES if admin_flag else _PRINT_REQ_DESIGNER_MAX_FILES,
            "max_mb": _PRINT_REQ_ADMIN_MAX_MB if admin_flag else _PRINT_REQ_DESIGNER_MAX_MB,
            "max_pages": _PRINT_REQ_ADMIN_MAX_PAGES if admin_flag else _PRINT_REQ_DESIGNER_MAX_PAGES,
            "max_copies": _PRINT_REQ_MAX_COPIES,
        },
    }


@app.post("/api/print-requests")
def create_print_request(
    files: Optional[list[UploadFile]] = File(default=None),
    file: Optional[UploadFile] = File(default=None),
    title: str = Form(default=""),
    project_code: str = Form(default=""),
    copies: int = Form(default=1),
    copies_json: str = Form(default=""),
    purpose: str = Form(default=""),
    user: dict = Depends(require_module("print-center")),
):
    admin_flag = _is_print_admin(user)
    max_files = _PRINT_REQ_ADMIN_MAX_FILES if admin_flag else _PRINT_REQ_DESIGNER_MAX_FILES
    max_mb = _PRINT_REQ_ADMIN_MAX_MB if admin_flag else _PRINT_REQ_DESIGNER_MAX_MB
    max_pages = _PRINT_REQ_ADMIN_MAX_PAGES if admin_flag else _PRINT_REQ_DESIGNER_MAX_PAGES

    upload_list: list[UploadFile] = []
    if isinstance(files, (list, tuple)):
        upload_list.extend(x for x in files if x is not None)
    if file is not None and hasattr(file, "file"):
        upload_list.append(file)
    if not upload_list:
        raise HTTPException(status_code=400, detail="请至少上传一个 PDF 文件")
    if len(upload_list) > max_files:
        hint = "文件数量过多，请联系管理员协助处理或分批提交" if not admin_flag else "请分批提交"
        raise HTTPException(status_code=400, detail=f"单次申请最多上传 {max_files} 个 PDF（当前 {len(upload_list)} 个）。{hint}")

    copies_int = int(copies) if isinstance(copies, (int, float, str)) else 1
    if copies_int < 1 or copies_int > _PRINT_REQ_MAX_COPIES:
        raise HTTPException(status_code=400, detail=f"单次打印份数必须在 1 ~ {_PRINT_REQ_MAX_COPIES} 份之间")

    per_file_copies: list[int] = []
    cj_str = copies_json.strip() if isinstance(copies_json, str) else ""
    if cj_str:
        try:
            parsed_c = json.loads(cj_str)
            if not isinstance(parsed_c, list) or len(parsed_c) != len(upload_list):
                raise ValueError("长度不匹配")
            for idx_c, cv in enumerate(parsed_c, 1):
                ci = int(cv)
                if ci < 1 or ci > _PRINT_REQ_MAX_COPIES:
                    raise HTTPException(status_code=400, detail=f"第 {idx_c} 个文件的打印份数必须在 1 ~ {_PRINT_REQ_MAX_COPIES} 份之间")
                per_file_copies.append(ci)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=400, detail="逐文件份数参数格式无效")
    else:
        per_file_copies = [copies_int] * len(upload_list)

    # 原子校验全部 PDF，全部通过后再落盘与入库
    prepared: list[dict] = []
    total_size = 0
    total_pages = 0
    for idx_f, uf in enumerate(upload_list, 1):
        orig_name = (uf.filename or f"document_{idx_f}.pdf").strip()
        if not orig_name.lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail=f"第 {idx_f} 个文件「{orig_name}」不是 PDF 格式（仅支持 .pdf）")
        raw = uf.file.read()
        if not raw or not raw.lstrip().startswith(b"%PDF-"):
            raise HTTPException(status_code=400, detail=f"第 {idx_f} 个文件「{orig_name}」不是有效的 PDF 文档（文件头校验失败）")
        fsize = len(raw)
        if fsize > max_mb * 1024 * 1024:
            hint = "超大文件请联系物料管理员协助提交或拆分后上传" if not admin_flag else "文件过大，请拆分后上传"
            raise HTTPException(
                status_code=400,
                detail=f"第 {idx_f} 个文件「{orig_name}」大小为 {fsize / (1024 * 1024):.1f} MB，超出单文件上限（≤ {max_mb} MB）。{hint}",
            )
        pcnt = _count_pdf_pages(raw)
        total_size += fsize
        total_pages += pcnt

        store_bytes = raw
        if len(store_bytes) < 1024:
            pad_len = 1024 - len(store_bytes) + 16
            store_bytes = store_bytes + b"\n% " + (b" " * pad_len) + b"\n"

        prepared.append({
            "seq": idx_f,
            "orig_name": orig_name[:180],
            "file_size": fsize,
            "page_count": pcnt,
            "copies": per_file_copies[idx_f - 1],
            "store_bytes": store_bytes,
        })

    if total_pages > max_pages:
        hint = "超大页数文档请联系物料管理员协助处理或分拆提交" if not admin_flag else "总页数超限，请分拆后上传"
        raise HTTPException(
            status_code=400,
            detail=f"本次上传 {len(prepared)} 个 PDF 合计 {total_pages} 页，超出整单上限（≤ {max_pages} 页）。{hint}",
        )

    first_name = prepared[0]["orig_name"]
    default_title = Path(first_name).stem[:64] + (f" 等 {len(prepared)} 个文件" if len(prepared) > 1 else "")
    clean_title = (title or "").strip()[:80] or default_title
    clean_proj = (project_code or "").strip().upper()[:40]
    clean_purpose = (purpose or "").strip()[:300]
    ts = now_str()
    actor_name = str(user.get("real_name") or user.get("username") or "")

    with db_write() as conn:
        req_no = _next_print_request_no(conn)
        out_dir = _get_print_requests_dir()

        first_rel = ""
        for pf in prepared:
            jk = f"{req_no}_F{pf['seq']:02d}"
            out_file = _safe_resolve_under(out_dir, out_dir / f"{jk}.pdf")
            out_file.write_bytes(pf["store_bytes"])
            rel_path = f"print_requests/{jk}.pdf"
            if pf["seq"] == 1:
                first_rel = rel_path
            conn.execute(
                """
                INSERT INTO print_request_file (
                    request_no, file_seq, job_key, file_name, pdf_path, file_size, page_count, copies,
                    print_status, print_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'NONE', 0, ?, ?)
                """,
                (
                    req_no,
                    pf["seq"],
                    jk,
                    pf["orig_name"],
                    rel_path,
                    pf["file_size"],
                    pf["page_count"],
                    pf["copies"],
                    ts,
                    ts,
                ),
            )

        summary_fname = first_name if len(prepared) == 1 else f"{first_name} 等 {len(prepared)} 个 PDF"
        summary_copies = prepared[0]["copies"] if len({x["copies"] for x in prepared}) == 1 else max(x["copies"] for x in prepared)
        conn.execute(
            """
            INSERT INTO print_request (
                request_no, title, project_code, file_name, pdf_path, file_size, page_count, copies, purpose,
                applicant_id, applicant_name, applicant_dept, status, print_status, file_count, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 'NONE', ?, ?, ?)
            """,
            (
                req_no,
                clean_title,
                clean_proj,
                summary_fname[:180],
                first_rel,
                total_size,
                total_pages,
                summary_copies,
                clean_purpose,
                int(user["id"]),
                actor_name,
                str(user.get("dept") or ""),
                len(prepared),
                ts,
                ts,
            ),
        )
        files_brief = "、".join(
            f"《{x['orig_name']}》({x['page_count'] or '?'}页×{x['copies']}份)" for x in prepared[:5]
        ) + (f" 等共 {len(prepared)} 个文件" if len(prepared) > 5 else "")
        conn.execute(
            """
            INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
            VALUES (?, '提交申请', ?, ?, ?, ?)
            """,
            (
                req_no,
                int(user["id"]),
                actor_name,
                f"上传 {len(prepared)} 个 PDF（合计 {total_pages} 页 / {total_size / 1024:.1f} KB）：{files_brief}"
                + (f"；用途：{clean_purpose}" if clean_purpose else ""),
                ts,
            ),
        )

    return {
        "ok": True,
        "request_no": req_no,
        "file_count": len(prepared),
        "page_count": total_pages,
        "file_size": total_size,
        "message": f"打印申请 {req_no} 已提交（共 {len(prepared)} 个 PDF · 合计 {total_pages} 页），等待管理员审核通过后即可出纸",
    }


@app.get("/api/print-requests/{request_no}")
def get_print_request_detail(request_no: str, user: dict = Depends(require_module("print-center"))):
    safe_no = _sanitize_pick_no(request_no)
    with db_read() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        if not _is_print_admin(user) and int(row["applicant_id"]) != int(user["id"]):
            raise HTTPException(status_code=403, detail="无权查看他人的文件打印申请")
        files = _get_request_files_in_conn(conn, safe_no)
        logs = [
            dict(x)
            for x in conn.execute(
                "SELECT * FROM print_request_log WHERE request_no = ? ORDER BY id DESC LIMIT 150",
                (safe_no,),
            ).fetchall()
        ]
    item = dict(row)
    item["file_count"] = max(1, len(files))
    with _PAPER_PRINT_LOCK:
        for f in files:
            job = _PAPER_PRINT_JOBS.get(f["job_key"])
            if job and job.get("status") in ("QUEUED", "RUNNING"):
                f["print_status"] = job["status"]
                f["live_message"] = job.get("message") or ""
        if any(f.get("print_status") in ("QUEUED", "RUNNING") for f in files):
            item["print_status"] = "RUNNING" if any(f.get("print_status") == "RUNNING" for f in files) else "QUEUED"
    return {
        "item": item,
        "files": files,
        "logs": logs,
        "robot_online": _is_remote_robot_online(),
    }


@app.get("/api/print-requests/{request_no}/pdf")
def preview_print_request_pdf(
    request_no: str,
    file_id: Optional[int] = Query(default=None),
    download: bool = False,
    user: dict = Depends(require_module("print-center")),
):
    safe_no = _sanitize_pick_no(request_no)
    with db_read() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        if not _is_print_admin(user) and int(row["applicant_id"]) != int(user["id"]):
            raise HTTPException(status_code=403, detail="无权查看他人的打印文件")
        fid_val = int(file_id) if isinstance(file_id, int) else None
        if fid_val is not None and fid_val > 0:
            pf = conn.execute(
                "SELECT * FROM print_request_file WHERE request_no = ? AND id = ?",
                (safe_no, fid_val),
            ).fetchone()
            if not pf:
                raise HTTPException(status_code=404, detail="指定的 PDF 附件不存在")
            rel_path = pf["pdf_path"]
            fname = pf["file_name"] or f"{pf['job_key']}.pdf"
            dl_ascii = f"{pf['job_key']}.pdf"
        else:
            pf0 = conn.execute(
                "SELECT * FROM print_request_file WHERE request_no = ? ORDER BY file_seq ASC LIMIT 1",
                (safe_no,),
            ).fetchone()
            rel_path = pf0["pdf_path"] if pf0 else row["pdf_path"]
            fname = (pf0["file_name"] if pf0 else row["file_name"]) or f"{safe_no}.pdf"
            dl_ascii = f"{safe_no}.pdf"

    base_dir = _get_print_requests_dir()
    pdf_file = _safe_resolve_under(base_dir, _db_mod.DB_PATH.parent / rel_path)
    if not pdf_file.exists():
        raise HTTPException(status_code=404, detail="归档 PDF 文件不存在")
    disp_mode = "attachment" if download else "inline"
    return FileResponse(
        str(pdf_file),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"{disp_mode}; filename={dl_ascii}; filename*=UTF-8''{quote(fname)}"
        },
    )


class PrintRequestReviewReq(BaseModel):
    decision: str  # "APPROVE" | "REJECT"
    approve_note: str = ""
    print_now: bool = False


@app.post("/api/print-requests/{request_no}/review")
def review_print_request(
    request_no: str,
    req: PrintRequestReviewReq,
    admin: dict = Depends(require_admin),
):
    safe_no = _sanitize_pick_no(request_no)
    dec = (req.decision or "").strip().upper()
    if dec not in ("APPROVE", "REJECT"):
        raise HTTPException(status_code=400, detail="审批决定仅支持 APPROVE（通过）或 REJECT（驳回）")
    note = (req.approve_note or "").strip()[:300]
    if dec == "REJECT" and not note:
        raise HTTPException(status_code=400, detail="驳回打印申请时请填写驳回原因")

    ts = now_str()
    actor = str(admin.get("real_name") or admin.get("username") or "")
    print_dispatched = False
    dispatched_cnt = 0
    print_warn = ""

    with db_write() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        if row["status"] != "PENDING":
            raise HTTPException(status_code=400, detail=f"该申请单当前状态为「{row['status']}」，无法重复审批")

        files = _get_request_files_in_conn(conn, safe_no)
        new_st = "APPROVED" if dec == "APPROVE" else "REJECTED"
        conn.execute(
            """
            UPDATE print_request
            SET status = ?, approver_id = ?, approver_name = ?, approve_note = ?, approved_at = ?, updated_at = ?
            WHERE request_no = ?
            """,
            (new_st, int(admin["id"]), actor, note, ts, ts, safe_no),
        )
        conn.execute(
            """
            INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                safe_no,
                "审批通过" if dec == "APPROVE" else "审批驳回",
                int(admin["id"]),
                actor,
                note or (f"管理员整单审核通过（共 {len(files)} 个 PDF）" if dec == "APPROVE" else "管理员驳回"),
                ts,
            ),
        )
        _record_admin_audit(
            conn,
            admin,
            "PRINT_REQUEST_APPROVE" if dec == "APPROVE" else "PRINT_REQUEST_REJECT",
            safe_no,
            f"{row['applicant_name']}:{row['title']}",
            f"{'审批通过' if dec == 'APPROVE' else '审批驳回'}《{row['title']}》（{len(files)} 个文件 · 共 {row['page_count']} 页，备注={note or '无'}）",
        )

        if dec == "APPROVE" and req.print_now:
            if _is_remote_robot_online():
                for f in files:
                    _enqueue_print_request_job(
                        f["job_key"],
                        int(f["copies"] or 1),
                        actor,
                        label=f"「#{f['file_seq']} {f['file_name']}」",
                    )
                    if f.get("id"):
                        conn.execute(
                            "UPDATE print_request_file SET print_status = 'QUEUED', last_print_error = '', updated_at = ? WHERE id = ?",
                            (ts, f["id"]),
                        )
                    dispatched_cnt += 1
                conn.execute(
                    "UPDATE print_request SET print_status = 'QUEUED', last_print_error = '', updated_at = ? WHERE request_no = ?",
                    (ts, safe_no),
                )
                conn.execute(
                    """
                    INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
                    VALUES (?, '下发打印', ?, ?, ?, ?)
                    """,
                    (safe_no, int(admin["id"]), actor, f"审批通过并顺次下发全部 {dispatched_cnt} 个 PDF 至实体打印机", ts),
                )
                print_dispatched = True
            else:
                print_warn = "已审批通过，但连接实体打印机的打印助手当前未在线；助手上线后点击「打印纸质单」即可出纸。"

    if dec == "REJECT":
        msg = f"已驳回打印申请 {safe_no}"
    elif print_dispatched:
        msg = f"已批准 {safe_no} 并按顺序下发全部 {dispatched_cnt} 个 PDF 至内网实体打印机"
    elif print_warn:
        msg = print_warn
    else:
        msg = f"已批准打印申请 {safe_no}（共 {len(files)} 个 PDF），申请人或管理员可随时点击「打印」出纸"

    return {
        "ok": True,
        "request_no": safe_no,
        "status": "APPROVED" if dec == "APPROVE" else "REJECTED",
        "print_dispatched": print_dispatched,
        "dispatched_count": dispatched_cnt,
        "message": msg,
    }


@app.post("/api/print-requests/{request_no}/print")
def trigger_print_request_paper(
    request_no: str,
    file_id: Optional[int] = Query(default=None),
    user: dict = Depends(require_module("print-center")),
):
    """
    方案 A（支持一单多附件顺次出纸 + 单附件失败重试/管理员补打）：
    - 仅审批通过（APPROVED）后允许打印；
    - 设计师本人：允许打印尚未出纸的附件（若多文件中个别卡纸失败，重按打印仅重试未出纸文件，不重复打已成功的）；全部出纸后需联系管理员补打；
    - 管理员：支持整单打印/补打，也支持指定 file_id 单份补打，全量写入留痕与审计日志。
    """
    safe_no = _sanitize_pick_no(request_no)
    admin_flag = _is_print_admin(user)
    actor = str(user.get("real_name") or user.get("username") or "")
    ts = now_str()

    with db_read() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        all_files = _get_request_files_in_conn(conn, safe_no)

    if not admin_flag and int(row["applicant_id"]) != int(user["id"]):
        raise HTTPException(status_code=403, detail="无权打印他人的文件申请单")
    if row["status"] != "APPROVED":
        raise HTTPException(status_code=400, detail="仅管理员审批通过（已批准）的文件允许打印")

    fid_val = int(file_id) if isinstance(file_id, int) else None
    if fid_val is not None and fid_val > 0:
        target_files = [f for f in all_files if int(f.get("id") or 0) == fid_val]
        if not target_files:
            raise HTTPException(status_code=404, detail="指定的 PDF 附件不存在")
    else:
        target_files = list(all_files)

    if not admin_flag:
        # 设计师仅允许打印 print_count == 0 的附件（防已成功文件重复出纸浪费）
        pending_for_designer = [f for f in target_files if int(f.get("print_count") or 0) == 0]
        if not pending_for_designer:
            raise HTTPException(
                status_code=400,
                detail="该申请单下的文件均已完成首次打印，为防重复浪费纸张，如需补打（如卡纸/缺纸）请联系管理员补打",
            )
        target_files = pending_for_designer

    if not _is_remote_robot_online():
        raise HTTPException(
            status_code=400,
            detail="连接实体打印机的「SAP 自动领料助手」当前未在线，请先启动该电脑上的助手后再试",
        )

    base_dir = _get_print_requests_dir()
    for f in target_files:
        pdf_file = _safe_resolve_under(base_dir, _db_mod.DB_PATH.parent / f["pdf_path"])
        if not pdf_file.exists():
            raise HTTPException(status_code=404, detail=f"归档 PDF 文件丢失（#{f['file_seq']} {f['file_name']}），无法打印")

    is_reprint = any(int(f.get("print_count") or 0) >= 1 for f in target_files)
    for f in target_files:
        _enqueue_print_request_job(
            f["job_key"],
            int(f["copies"] or 1),
            actor,
            label=f"「#{f['file_seq']} {f['file_name']}」",
        )

    with db_write() as conn:
        for f in target_files:
            if f.get("id"):
                conn.execute(
                    "UPDATE print_request_file SET print_status = 'QUEUED', last_print_error = '', updated_at = ? WHERE id = ?",
                    (ts, f["id"]),
                )
        conn.execute(
            "UPDATE print_request SET print_status = 'QUEUED', last_print_error = '', updated_at = ? WHERE request_no = ?",
            (ts, safe_no),
        )
        scope_txt = (
            f"单份附件「#{target_files[0]['file_seq']} {target_files[0]['file_name']}」（{target_files[0]['copies']} 份）"
            if len(target_files) == 1 and len(all_files) > 1
            else f"共 {len(target_files)} 个 PDF 附件"
        )
        conn.execute(
            """
            INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                safe_no,
                "管理员补打" if is_reprint else "下发打印",
                int(user["id"]),
                actor,
                f"{'管理员发起补打' if is_reprint else '按顺序下发实体打印'}：{scope_txt}",
                ts,
            ),
        )
        if admin_flag:
            _record_admin_audit(
                conn,
                user,
                "PRINT_REQUEST_REPRINT" if is_reprint else "PRINT_REQUEST_PRINT",
                safe_no,
                f"{row['applicant_name']}:{row['title']}",
                f"{'补打' if is_reprint else '打印'}《{row['title']}》：{scope_txt}",
            )

    return {
        "ok": True,
        "request_no": safe_no,
        "dispatched_count": len(target_files),
        "status": "QUEUED",
        "message": f"已按顺序下发 {len(target_files)} 个 PDF 至内网实体打印机，预计 3~5 秒开始出纸...",
    }


@app.get("/api/print-requests/{request_no}/print-status")
def get_print_request_print_status(
    request_no: str,
    user: dict = Depends(require_module("print-center")),
):
    safe_no = _sanitize_pick_no(request_no)
    with db_read() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        if not _is_print_admin(user) and int(row["applicant_id"]) != int(user["id"]):
            raise HTTPException(status_code=403, detail="无权查询该申请单打印状态")
        files = _get_request_files_in_conn(conn, safe_no)

    done_cnt = 0
    fail_cnt = 0
    busy_cnt = 0
    running_cnt = 0
    with _PAPER_PRINT_LOCK:
        for f in files:
            job = _PAPER_PRINT_JOBS.get(f["job_key"])
            if job and job.get("status") in ("QUEUED", "RUNNING"):
                f["print_status"] = job["status"]
                busy_cnt += 1
                if job["status"] == "RUNNING":
                    running_cnt += 1
            fst = str(f.get("print_status") or "NONE").upper()
            if fst == "PRINTED" or int(f.get("print_count") or 0) > 0:
                done_cnt += 1
            elif fst == "FAILED":
                fail_cnt += 1

    if running_cnt > 0:
        eff_st = "RUNNING"
    elif busy_cnt > 0:
        eff_st = "QUEUED"
    elif fail_cnt > 0:
        eff_st = "FAILED"
    elif files and done_cnt == len(files):
        eff_st = "PRINTED"
    else:
        eff_st = row["print_status"] or "NONE"

    return {
        "ok": True,
        "request_no": safe_no,
        "status": eff_st,
        "total_files": len(files),
        "printed_files": done_cnt,
        "failed_files": fail_cnt,
        "printer_name": row["last_printer"] or "",
        "message": f"已完成 {done_cnt}/{len(files)} 个 PDF 出纸" if len(files) > 1 else "",
        "error": row["last_print_error"] or "",
        "print_count": int(row["print_count"] or 0),
        "files": [
            {
                "id": f.get("id"),
                "file_seq": f.get("file_seq"),
                "file_name": f.get("file_name"),
                "print_status": f.get("print_status"),
                "print_count": int(f.get("print_count") or 0),
                "last_print_error": f.get("last_print_error") or "",
            }
            for f in files
        ],
    }


@app.post("/api/print-requests/{request_no}/cancel")
def cancel_print_request(
    request_no: str,
    user: dict = Depends(require_module("print-center")),
):
    safe_no = _sanitize_pick_no(request_no)
    admin_flag = _is_print_admin(user)
    actor = str(user.get("real_name") or user.get("username") or "")
    ts = now_str()

    with db_write() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        if not admin_flag and int(row["applicant_id"]) != int(user["id"]):
            raise HTTPException(status_code=403, detail="仅申请人本人或管理员可撤回申请")
        if row["status"] == "CANCELLED":
            return {"ok": True, "message": "该申请已取消"}
        if not admin_flag and row["status"] != "PENDING":
            raise HTTPException(status_code=400, detail="仅待审批状态的申请支持自行撤回")
        files = _get_request_files_in_conn(conn, safe_no)
        any_printed = int(row["print_count"] or 0) > 0 or any(int(f.get("print_count") or 0) > 0 for f in files)
        if admin_flag and row["status"] == "APPROVED" and any_printed:
            raise HTTPException(status_code=400, detail="已有附件完成打印出纸的记录不可取消（保留完整追溯留痕）")
        if row["status"] == "REJECTED":
            raise HTTPException(status_code=400, detail="已驳回的申请无需取消")

        conn.execute(
            "UPDATE print_request SET status = 'CANCELLED', updated_at = ? WHERE request_no = ?",
            (ts, safe_no),
        )
        conn.execute(
            """
            INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (safe_no, "管理员取消" if admin_flag and int(row["applicant_id"]) != int(user["id"]) else "撤回申请", int(user["id"]), actor, "申请单已取消", ts),
        )
        if admin_flag:
            _record_admin_audit(conn, user, "PRINT_REQUEST_CANCEL", safe_no, row["title"], "取消文件打印申请")
    return {"ok": True, "message": f"已取消打印申请 {safe_no}"}


@app.get("/api/permits/{permit_no}/pdf")
def view_permit_pdf(permit_no: str, user: dict = Depends(get_current_user)):
    """在线预览或下载 SAP 已批准领料单 PDF（支持直接传流程单号 FL... 或旧版单号）"""
    with db_read() as conn:
        p = conn.execute(
            "SELECT permit_no, applicant_id, sap_pick_no, sap_pdf_path FROM issue_permit WHERE (rpa_batch_id = ? OR permit_no = ?) AND sap_pdf_path != '' LIMIT 1",
            (permit_no, permit_no),
        ).fetchone()
        if not p:
            p = conn.execute(
                "SELECT permit_no, applicant_id, sap_pick_no, sap_pdf_path FROM issue_permit WHERE rpa_batch_id = ? OR permit_no = ? LIMIT 1",
                (permit_no, permit_no),
            ).fetchone()
        if not p:
            raise HTTPException(status_code=404, detail="流程单不存在")
        if (
            user["role"] not in ("ENGINEER_ADMIN", "ADMIN", "WAREHOUSE")
            and not int(user.get("can_print_all_permits") or 0)
            and int(p["applicant_id"] or 0) != int(user["id"])
        ):
            detail_msg = "仅可查看或操作本人提交的领料单" if str(user.get("role") or "").upper() == "DESIGNER" else "无权查看他人领料单 PDF"
            raise HTTPException(status_code=403, detail=detail_msg)
        rel = (p["sap_pdf_path"] or "").strip()
        if not rel:
            raise HTTPException(status_code=404, detail="该放行单尚未生成领料单 PDF（可能仍在审批中）")
        pdf_file = _safe_resolve_under(PDF_DIR.parent, PDF_DIR.parent / rel)
        if not pdf_file.exists():
            raise HTTPException(status_code=404, detail="领料单 PDF 文件不存在，请重新触发拉取")
    from urllib.parse import quote
    tag = p['sap_pick_no'] or permit_no
    fname = f"领料单_{tag}.pdf"
    return FileResponse(
        str(pdf_file),
        media_type="application/pdf",
        headers={"Content-Disposition": f"inline; filename=\"{tag}.pdf\"; filename*=UTF-8''{quote(fname)}"},
    )


# ==================== 按 SAP 领料单号一键导出/预览 PDF（支持全部历史领料单与卡单） ====================
_PDF_FETCH_LOCK = threading.Lock()
_PDF_FETCH_JOBS: dict[str, dict] = {}
# 仅由用户手动点击「打印纸质单」触发的实体纸质打印任务队列（绝不自动触发）
_PAPER_PRINT_LOCK = threading.Lock()
_PAPER_PRINT_JOBS: dict[str, dict] = {}


def _sanitize_pick_no(pick_no: str) -> str:
    import re as _re
    s = (pick_no or "").strip().upper()
    if not _re.fullmatch(r"[A-Z0-9_-]{4,32}", s):
        raise HTTPException(status_code=400, detail=f"非法 SAP 领料单号格式: {pick_no}")
    return s


_PDF_SET_LOCK = threading.Lock()
_PDF_SET_CACHE: tuple[str, int, float, frozenset[str]] | None = None


def _invalidate_pdf_set_cache() -> None:
    global _PDF_SET_CACHE
    with _PDF_SET_LOCK:
        _PDF_SET_CACHE = None


def _existing_pdf_set() -> frozenset[str]:
    global _PDF_SET_CACHE
    try:
        if not PDF_DIR.exists():
            return frozenset()
        dir_mtime = PDF_DIR.stat().st_mtime_ns
        now_t = time.monotonic()
        with _PDF_SET_LOCK:
            if (
                _PDF_SET_CACHE is not None
                and _PDF_SET_CACHE[0] == str(PDF_DIR)
                and _PDF_SET_CACHE[1] == dir_mtime
                and (now_t - _PDF_SET_CACHE[2]) <= 3.0
            ):
                return _PDF_SET_CACHE[3]
        pdf_names = frozenset(
            p.stem.upper() for p in PDF_DIR.glob("*.pdf") if p.is_file() and p.stat().st_size > 1024
        )
        with _PDF_SET_LOCK:
            _PDF_SET_CACHE = (str(PDF_DIR), dir_mtime, now_t, pdf_names)
        return pdf_names
    except Exception:
        return frozenset()


def _get_poll_sap_credentials(cfg: dict) -> tuple[str, str]:
    u = (cfg.get("rpa_poll_sap_username") or "").strip()
    p = decrypt_sap_password(cfg.get("rpa_poll_sap_password_enc") or "")
    if u and p:
        return u, p
    with db_read() as conn:
        adm = conn.execute(
            "SELECT sap_username, sap_password_enc FROM sys_user "
            "WHERE role IN ('ENGINEER_ADMIN','ADMIN') AND sap_username != '' AND sap_password_enc != '' LIMIT 1"
        ).fetchone()
        if adm:
            return (adm["sap_username"] or "").strip(), decrypt_sap_password(adm["sap_password_enc"] or "")
    return "", ""


def _is_remote_robot_online() -> bool:
    return bool(_REMOTE_ROBOT_STATE.get("online")) and (time.time() - float(_REMOTE_ROBOT_STATE.get("last_heartbeat_ts") or 0) <= 20.0)


def _check_pick_no_access(user: dict, safe_no: str, perms: list[str]) -> None:
    role = str(user.get("role") or "").upper()
    uid = int(user.get("id") or 0)
    # 凡管理员/仓管、单独开启「代打全员领料单」权限的专员、或拥有「SAP 领料与卡单」(sap-picking) 权限的角色，均可查看/导出/打印列表里任意已批准领料单
    if (
        role in ("ENGINEER_ADMIN", "ADMIN", "WAREHOUSE")
        or int(user.get("can_print_all_permits") or 0) == 1
        or "sap-picking" in perms
        or "unposted" in perms
    ):
        return
    if role == "DESIGNER":
        real_name = str(user.get("real_name") or "").strip()
        with db_read() as conn:
            row = conn.execute(
                "SELECT p.applicant_id FROM issue_permit p WHERE p.sap_pick_no = ? AND p.applicant_id = ? LIMIT 1",
                (safe_no, uid),
            ).fetchone()
            if not row and real_name:
                row = conn.execute(
                    "SELECT id FROM sap_picking_records WHERE pick_no = ? AND TRIM(COALESCE(applicant_name, '')) = ? LIMIT 1",
                    (safe_no, real_name),
                ).fetchone()
        if not row:
            raise HTTPException(status_code=403, detail="仅可查看或操作本人提交的领料单")
        return
    uname = str(user.get("username") or "").strip().lower()
    with db_read() as conn:
        row = conn.execute(
            """
            SELECT p.applicant_id, u.username
            FROM issue_permit p
            LEFT JOIN sys_user u ON p.applicant_id = u.id
            WHERE p.sap_pick_no = ?
              AND ((? != '' AND LOWER(COALESCE(u.username, '')) = ?) OR (? > 0 AND p.applicant_id = ?))
            LIMIT 1
            """,
            (safe_no, uname, uname, uid, uid),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=403, detail="无权访问他人申请的 SAP 领料单 PDF")


@app.get("/api/sap-picking/pdf/{pick_no}")
def view_sap_picking_pdf(
    pick_no: str,
    download: int = 0,
    user: dict = Depends(get_current_user),
):
    """在线预览或直接导出任意 SAP 领料单号（含历史领料单/未过账卡单/新提流程单）的 PDF"""
    perms = _effective_user_permissions(user)
    if user["role"] not in ("ENGINEER_ADMIN", "ADMIN", "WAREHOUSE") and not any(m in perms for m in ("sap-picking", "unposted", "picking")):
        raise HTTPException(status_code=403, detail="当前角色无权查看 SAP 领料单 PDF")
    safe_no = _sanitize_pick_no(pick_no)
    _check_pick_no_access(user, safe_no, perms)
    pdf_file = (PDF_DIR / f"{safe_no}.pdf").resolve()
    if not pdf_file.exists() or pdf_file.stat().st_size < 1024:
        raise HTTPException(status_code=404, detail=f"领料单 {safe_no} 尚未从 SAP 导出 PDF，请先点击「SAP导出查看」")
    from urllib.parse import quote
    fname = f"领料单_{safe_no}.pdf"
    disp = "attachment" if int(download or 0) else "inline"
    return FileResponse(
        str(pdf_file),
        media_type="application/pdf",
        headers={"Content-Disposition": f'{disp}; filename="{safe_no}.pdf"; filename*=UTF-8\'\'{quote(fname)}'},
    )


_APPROVED_STATUS_MARKS = ("批准", "待打印PDF", "已批准", "APPROVED")


def _approved_pick_no_map(conn, pick_nos: list[str]) -> dict[str, tuple[bool, str]]:
    """
    批量判断领料单号是否已通过 SAP 审批（以定期刷新的 sap_picking_records Excel 快照为准，
    未出现在 Excel 快照中时回退检查 issue_permit.sap_approval_status）。
    返回 {PICK_NO_UPPER: (is_approved, status_label)}。
    """
    uniq = list({str(x or "").strip().upper() for x in pick_nos if str(x or "").strip()})
    if not uniq:
        return {}
    out: dict[str, tuple[bool, str]] = {}
    rec_groups: dict[str, list[tuple[str, str]]] = {}
    for idx in range(0, len(uniq), 400):
        chunk = uniq[idx:idx + 400]
        ph = ",".join("?" * len(chunk))
        for r in conn.execute(
            f"SELECT UPPER(TRIM(pick_no)) AS pno, TRIM(COALESCE(approval_status, '')) AS st, TRIM(COALESCE(posted_flag, '')) AS pf FROM sap_picking_records WHERE UPPER(TRIM(pick_no)) IN ({ph})",
            chunk,
        ).fetchall():
            rec_groups.setdefault(r["pno"], []).append((r["st"], r["pf"]))

    missing: list[str] = []
    for pno in uniq:
        rows = rec_groups.get(pno)
        if rows:
            statuses = [st for st, _ in rows if st]
            all_posted = all(pf.upper() == "X" for _, pf in rows)
            if any(st == "拒绝" or "拒" in st or "退回" in st for st in statuses):
                out[pno] = (False, "拒绝")
            elif all_posted or (statuses and all(st == "批准" or st.upper() == "APPROVED" for st in statuses)):
                out[pno] = (True, "批准")
            else:
                out[pno] = (False, statuses[0] if statuses else "准备中")
        else:
            missing.append(pno)

    if missing:
        pm_groups: dict[str, list[tuple[str, str]]] = {}
        for idx in range(0, len(missing), 400):
            chunk = missing[idx:idx + 400]
            ph = ",".join("?" * len(chunk))
            for r in conn.execute(
                f"SELECT UPPER(TRIM(sap_pick_no)) AS pno, TRIM(COALESCE(sap_approval_status, '')) AS ast, TRIM(COALESCE(status, '')) AS st FROM issue_permit WHERE UPPER(TRIM(sap_pick_no)) IN ({ph})",
                chunk,
            ).fetchall():
                pm_groups.setdefault(r["pno"], []).append((r["ast"], r["st"]))
        for pno in missing:
            prows = pm_groups.get(pno)
            if not prows:
                out[pno] = (False, "等待Excel确认")
                continue
            asts = [a for a, _ in prows if a]
            sts = [s.upper() for _, s in prows if s]
            if any(a == "拒绝" or "拒" in a for a in asts):
                out[pno] = (False, "拒绝")
            elif any(s == "SUCCESS" for s in sts) or any(a in _APPROVED_STATUS_MARKS or a.upper() == "APPROVED" for a in asts):
                out[pno] = (True, asts[0] if asts else "批准")
            else:
                out[pno] = (False, asts[0] if asts else "等待Excel确认")
    return out


def _is_pick_no_approved_for_pdf(conn, pick_no: str) -> tuple[bool, str]:
    pno = str(pick_no or "").strip().upper()
    if not pno:
        return (False, "单号为空")
    return _approved_pick_no_map(conn, [pno]).get(pno, (False, "等待Excel确认"))


class FetchPdfReq(BaseModel):
    plant: str = "3300"
    force: bool = False


@app.post("/api/sap-picking/fetch-pdf/{pick_no}")
def trigger_sap_picking_pdf_fetch(
    pick_no: str,
    req: Optional[FetchPdfReq] = None,
    user: dict = Depends(get_current_user),
):
    """一键按领料单号调起 SAP（优先通知在线独立助手，否则本机执行）查询并导出领料单 PDF（仅审批通过后允许导出）"""
    perms = _effective_user_permissions(user)
    if user["role"] not in ("ENGINEER_ADMIN", "ADMIN", "WAREHOUSE") and not any(m in perms for m in ("sap-picking", "unposted", "picking")):
        raise HTTPException(status_code=403, detail="当前角色无权触发 SAP 领料单导出")
    safe_no = _sanitize_pick_no(pick_no)
    _check_pick_no_access(user, safe_no, perms)
    plant = ((req.plant if req else "") or "3300").strip() or "3300"
    force = bool(req.force) if req else False
    if force and user["role"] not in ("ENGINEER_ADMIN", "ADMIN"):
        raise HTTPException(status_code=403, detail="仅管理员可强制删除本地缓存并重新拉取 PDF")
    pdf_file = (PDF_DIR / f"{safe_no}.pdf").resolve()
    if not force and pdf_file.exists() and pdf_file.stat().st_size > 1024:
        return {
            "ok": True,
            "status": "READY",
            "pick_no": safe_no,
            "pdf_url": f"/api/sap-picking/pdf/{safe_no}",
            "download_url": f"/api/sap-picking/pdf/{safe_no}?download=1",
            "message": "本地已缓存该领料单 PDF，可直接预览导出",
        }

    # 硬校验：只有 SAP 审批状态确认「批准」（以定期刷新的 SAP 领料单 Excel 快照为准）才允许触发 SAP 导出 PDF
    with db_read() as conn:
        approved_ok, appr_label = _is_pick_no_approved_for_pdf(conn, safe_no)
    if not approved_ok:
        raise HTTPException(
            status_code=400,
            detail=f"领料单 {safe_no} 当前审批状态为「{appr_label}」，仅审批通过（批准）并同步最新 SAP 领料单 Excel 后方可导出 PDF",
        )

    if force and pdf_file.exists():
        try:
            pdf_file.unlink()
        except Exception:
            pass

    ts = now_str()
    now_ts = time.time()
    robot_online = _is_remote_robot_online()
    any_engine_running = bool(_REMOTE_ROBOT_STATE.get("running") and robot_online) or bool(get_rpa_runtime_status().get("running"))
    with _PDF_FETCH_LOCK:
        cur = _PDF_FETCH_JOBS.get(safe_no)
        if cur and cur.get("status") in ("QUEUED", "RUNNING"):
            cur_upd = float(cur.get("updated_ts") or cur.get("requested_ts") or 0)
            cur_age = now_ts - cur_upd
            # 仅当任务确实活跃时才复用：
            # - RUNNING：必须有引擎正在执行且未超过 3 分钟；若 8000/8010 均已空闲超过 8 秒，视为僵尸状态直接重建 QUEUED！
            # - QUEUED：25 秒内刚入队（等待 3 秒心跳接单）或引擎正在忙其他任务时复用；否则重新入队刷新 requested_ts
            still_alive = False
            if cur.get("status") == "RUNNING":
                still_alive = (any_engine_running and cur_age < 240.0) or (cur_age < 8.0)
            elif cur.get("status") == "QUEUED":
                still_alive = (cur_age < 25.0) or (any_engine_running and cur_age < 240.0)
            if still_alive:
                return {
                    "ok": True,
                    "status": cur["status"],
                    "pick_no": safe_no,
                    "message": cur.get("message") or "该领料单正在队列中等待 SAP 导出...",
                }
        _PDF_FETCH_JOBS[safe_no] = {
            "pick_no": safe_no,
            "plant": plant,
            "status": "QUEUED",
            "message": "已下发至 SAP 助手，正在调起 SAP 查询导出...",
            "error": "",
            "requested_by": user.get("real_name") or user.get("username") or "",
            "requested_at": ts,
            "requested_ts": now_ts,
            "updated_at": ts,
            "updated_ts": now_ts,
        }

    # 优先交由在线的独立 SAP 自动领料助手(8010)通过 3 秒心跳接单执行；未在线则由本机(8000)直接执行
    if robot_online:
        return {
            "ok": True,
            "status": "QUEUED",
            "pick_no": safe_no,
            "via": "robot",
            "message": "已通知在线「SAP 自动领料助手」调起 SAP 导出该领料单，预计 10~25 秒完成",
        }

    def _on_local_st(st: str, msg: str = "", err: str = ""):
        with _PDF_FETCH_LOCK:
            job = _PDF_FETCH_JOBS.get(safe_no)
            if job:
                job.update({"status": st, "message": msg, "error": err, "updated_at": now_str(), "updated_ts": time.time()})

    threading.Thread(
        target=run_fetch_single_pdf_once,
        args=(safe_no, plant, _on_local_st),
        daemon=True,
    ).start()
    return {
        "ok": True,
        "status": "QUEUED",
        "pick_no": safe_no,
        "via": "local",
        "message": "已启动本机 SAP 领料单导出，预计 10~25 秒完成",
    }


@app.get("/api/sap-picking/fetch-pdf/{pick_no}/status")
def get_sap_picking_pdf_status(pick_no: str, user: dict = Depends(get_current_user)):
    """查询指定领料单号 PDF 的导出状态"""
    perms = _effective_user_permissions(user)
    if user["role"] not in ("ENGINEER_ADMIN", "ADMIN", "WAREHOUSE") and not any(m in perms for m in ("sap-picking", "unposted", "picking")):
        raise HTTPException(status_code=403, detail="当前角色无权查询 SAP 领料单 PDF 状态")
    safe_no = _sanitize_pick_no(pick_no)
    _check_pick_no_access(user, safe_no, perms)
    pdf_file = (PDF_DIR / f"{safe_no}.pdf").resolve()
    if pdf_file.exists() and pdf_file.stat().st_size > 1024:
        with _PDF_FETCH_LOCK:
            if safe_no in _PDF_FETCH_JOBS:
                _PDF_FETCH_JOBS[safe_no].update({"status": "READY", "message": "导出完成，可立即查看", "error": "", "updated_at": now_str()})
        return {
            "ok": True,
            "status": "READY",
            "pick_no": safe_no,
            "pdf_url": f"/api/sap-picking/pdf/{safe_no}",
            "download_url": f"/api/sap-picking/pdf/{safe_no}?download=1",
            "message": "导出完成，可立即预览或下载",
            "error": "",
        }
    with _PDF_FETCH_LOCK:
        job = dict(_PDF_FETCH_JOBS.get(safe_no) or {})
    if not job:
        return {"ok": True, "status": "NONE", "pick_no": safe_no, "message": "尚未导出", "error": ""}
    return {"ok": True, **job}


class PrintPaperReq(BaseModel):
    plant: str = "3300"
    copies: int = 1


@app.post("/api/sap-picking/print-paper/{pick_no}")
def trigger_sap_picking_paper_print(
    pick_no: str,
    req: Optional[PrintPaperReq] = None,
    user: dict = Depends(get_current_user),
):
    """手动触发将已批准领料单发送至远端 SAP 助手连接的实体打印机打印纸质单（方式 B：有缓存 PDF 3秒直打，无缓存先拉 PDF 再直打）"""
    perms = _effective_user_permissions(user)
    if user["role"] not in ("ENGINEER_ADMIN", "ADMIN", "WAREHOUSE") and not any(m in perms for m in ("sap-picking", "unposted", "picking")):
        raise HTTPException(status_code=403, detail="当前角色无权触发领料单打印")
    safe_no = _sanitize_pick_no(pick_no)
    _check_pick_no_access(user, safe_no, perms)
    plant = ((req.plant if req else "") or "3300").strip() or "3300"
    copies = max(1, min(5, int((req.copies if req else 1) or 1)))

    # 硬校验：仅审批状态为「批准」的领料单允许打印纸质单
    with db_read() as conn:
        approved_ok, appr_label = _is_pick_no_approved_for_pdf(conn, safe_no)
    if not approved_ok:
        raise HTTPException(
            status_code=400,
            detail=f"领料单 {safe_no} 当前审批状态为「{appr_label}」，仅审批通过（批准）后方可打印纸质单",
        )

    if not _is_remote_robot_online():
        raise HTTPException(
            status_code=400,
            detail="连接实体打印机的「SAP 自动领料助手」当前未在线，请先启动该电脑上的助手后再试",
        )

    pdf_file = (PDF_DIR / f"{safe_no}.pdf").resolve()
    need_fetch_pdf = not (pdf_file.exists() and pdf_file.stat().st_size > 1024)
    ts = now_str()
    now_ts = time.time()
    actor = user.get("real_name") or user.get("username") or ""
    with _PAPER_PRINT_LOCK:
        cur = _PAPER_PRINT_JOBS.get(safe_no)
        if cur and cur.get("status") in ("QUEUED", "RUNNING"):
            cur_age = now_ts - float(cur.get("updated_ts") or cur.get("requested_ts") or 0)
            if cur_age < 180.0:
                return {
                    "ok": True,
                    "status": cur["status"],
                    "pick_no": safe_no,
                    "need_fetch_pdf": bool(cur.get("need_fetch_pdf")),
                    "message": cur.get("message") or "该领料单正在排队打印中...",
                }
        _PAPER_PRINT_JOBS[safe_no] = {
            "pick_no": safe_no,
            "plant": plant,
            "copies": copies,
            "need_fetch_pdf": need_fetch_pdf,
            "status": "QUEUED",
            "printer_name": "",
            "message": "已下发至远端打印机，预计 3~5 秒出纸..." if not need_fetch_pdf else "本地暂无 PDF 缓存，已下发助手先从 SAP 导出 PDF 再自动出纸...",
            "error": "",
            "requested_by": actor,
            "requested_at": ts,
            "requested_ts": now_ts,
            "updated_at": ts,
            "updated_ts": now_ts,
        }
    logger.info("手动纸质打印入队 pick=%s copies=%d need_fetch_pdf=%s actor=%s", safe_no, copies, need_fetch_pdf, actor)
    return {
        "ok": True,
        "status": "QUEUED",
        "pick_no": safe_no,
        "need_fetch_pdf": need_fetch_pdf,
        "message": _PAPER_PRINT_JOBS[safe_no]["message"],
    }


@app.get("/api/sap-picking/print-paper/{pick_no}/status")
def get_sap_picking_paper_print_status(pick_no: str, user: dict = Depends(get_current_user)):
    """查询指定领料单号纸质打印状态"""
    perms = _effective_user_permissions(user)
    if user["role"] not in ("ENGINEER_ADMIN", "ADMIN", "WAREHOUSE") and not any(m in perms for m in ("sap-picking", "unposted", "picking")):
        raise HTTPException(status_code=403, detail="当前角色无权查询打印状态")
    safe_no = _sanitize_pick_no(pick_no)
    _check_pick_no_access(user, safe_no, perms)
    with _PAPER_PRINT_LOCK:
        job = dict(_PAPER_PRINT_JOBS.get(safe_no) or {})
    if not job:
        return {"ok": True, "status": "NONE", "pick_no": safe_no, "message": "暂无打印任务", "error": ""}
    return {"ok": True, **job}


@app.post("/api/permits/{permit_no}/upload-pdf")
def upload_permit_pdf(permit_no: str, file: UploadFile = File(...), user: dict = Depends(get_current_user)):
    """管理员/仓管手动补传领料单 PDF 兜底入口"""
    if user["role"] not in ("ENGINEER_ADMIN", "ADMIN", "WAREHOUSE"):
        raise HTTPException(status_code=403, detail="仅管理员或仓管员可上传领料单 PDF")
    raw_bytes = _validate_pdf_bytes(file.file.read())
    ts = now_str()
    with db_write() as conn:
        p = conn.execute(
            "SELECT permit_no, rpa_batch_id, sap_pick_no FROM issue_permit WHERE permit_no = ? OR rpa_batch_id = ? ORDER BY rowid ASC LIMIT 1",
            (permit_no, permit_no),
        ).fetchone()
        if not p:
            raise HTTPException(status_code=404, detail="放行单不存在")
        bid = (p["rpa_batch_id"] or "").strip()
        raw_tag = (p["sap_pick_no"] or bid or p["permit_no"]).strip()
        tag = re.sub(r"[^A-Za-z0-9_.-]", "_", raw_tag).strip("._") or "permit"
        if ".." in tag:
            raise HTTPException(status_code=400, detail="非法文件路径")
        PDF_DIR.mkdir(parents=True, exist_ok=True)
        out_f = _safe_resolve_under(PDF_DIR, PDF_DIR / f"{tag}.pdf")
        out_f.write_bytes(raw_bytes)
        _invalidate_pdf_set_cache()
        rel = f"pdfs/{tag}.pdf"
        if bid:
            conn.execute(
                "UPDATE issue_permit SET sap_approval_status='批准', sap_pdf_path=?, sap_pdf_synced_at=?, updated_at=? WHERE rpa_batch_id=?",
                (rel, ts, ts, bid),
            )
        else:
            conn.execute(
                "UPDATE issue_permit SET sap_approval_status='批准', sap_pdf_path=?, sap_pdf_synced_at=?, updated_at=? WHERE permit_no=?",
                (rel, ts, ts, p["permit_no"]),
            )
    return {"ok": True, "pdf_path": rel}


def _resolve_default_sap_cred(conn, cfg: dict | None = None) -> tuple[str, str]:
    """解析默认/管理员 SAP 登录账号与密码（优先公共轮询配置，其次回退管理员账号绑定）"""
    c = cfg or load_config()
    u_cfg = (c.get("rpa_poll_sap_username") or "").strip()
    p_cfg = decrypt_sap_password(c.get("rpa_poll_sap_password_enc") or "")
    if u_cfg and p_cfg:
        return u_cfg, p_cfg
    adm = conn.execute(
        "SELECT sap_username, sap_password_enc FROM sys_user "
        "WHERE role IN ('ENGINEER_ADMIN','ADMIN') AND sap_username != '' AND sap_password_enc != '' "
        "ORDER BY id ASC LIMIT 1"
    ).fetchone()
    if adm:
        return (adm["sap_username"] or "").strip(), decrypt_sap_password(adm["sap_password_enc"] or "")
    return "", ""


def _enrich_rpa_queue_rows(conn, limit: int = 1000) -> list[dict]:
    """按流程单汇总 RPA 队列（1个流程单只展示1条任务，附带下挂物料数与摘要）"""
    cfg_q = load_config()
    allow_test_def = bool(cfg_q.get("rpa_test_allow_default_sap_login", False))
    def_sap_user, def_sap_pwd = _resolve_default_sap_cred(conn, cfg_q) if allow_test_def else ("", "")
    has_def_sap = bool(allow_test_def and def_sap_user and def_sap_pwd)
    q_rows = [dict(r) for r in conn.execute(
        """
        SELECT q.*, u.sap_username, u.sap_applicant_id, u.sap_dept_code,
               (u.sap_password_enc != '') AS has_sap_pwd
        FROM sap_rpa_queue q
        LEFT JOIN sys_user u ON q.user_id = u.id
        ORDER BY q.id DESC LIMIT ?
        """,
        (min(max(20, limit), 5000),),
    ).fetchall()]
    batch_ids = list({(r.get("batch_id") or "").strip() for r in q_rows if (r.get("batch_id") or "").strip()})
    permit_nos = list({(r.get("permit_no") or "").strip() for r in q_rows if (r.get("permit_no") or "").strip()})
    lines_by_batch: dict[str, list[dict]] = {}
    lines_by_permit: dict[str, list[dict]] = {}
    for idx in range(0, len(batch_ids), 400):
        chunk = batch_ids[idx:idx + 400]
        ph = ",".join("?" * len(chunk))
        for x in conn.execute(f"SELECT * FROM issue_permit WHERE rpa_batch_id IN ({ph}) ORDER BY rowid ASC", chunk).fetchall():
            xd = dict(x)
            lines_by_batch.setdefault(xd.get("rpa_batch_id") or "", []).append(xd)
    for idx in range(0, len(permit_nos), 400):
        chunk = permit_nos[idx:idx + 400]
        ph = ",".join("?" * len(chunk))
        for x in conn.execute(f"SELECT * FROM issue_permit WHERE permit_no IN ({ph}) ORDER BY rowid ASC", chunk).fetchall():
            xd = dict(x)
            lines_by_permit.setdefault(xd.get("permit_no") or "", []).append(xd)

    seen_flow = set()
    result = []
    for r in q_rows:
        bid = (r.get("batch_id") or "").strip()
        fkey = bid or r["permit_no"]
        if bid and fkey in seen_flow:
            continue
        seen_flow.add(fkey)
        lines = lines_by_batch.get(bid, []) if bid else []
        if not lines:
            lines = lines_by_permit.get(r["permit_no"], [])
        head = lines[0] if lines else {}
        cnt = len(lines)
        total_qty = round(sum(float(x.get("req_qty") or 0) for x in lines), 4) if lines else 0
        first_code = head.get("design_code") or head.get("sap_code") or ""
        first_name = head.get("material_name") or ""
        r["permit_no"] = fkey
        r["item_count"] = cnt
        r["project_code"] = head.get("project_code", "")
        r["design_code"] = f"{first_code} 等{cnt}项" if cnt > 1 else first_code
        r["sap_code"] = head.get("sap_code", "")
        r["material_name"] = f"{first_name}（共{cnt}项物料）" if cnt > 1 else first_name
        r["req_qty"] = total_qty
        r["order_no"] = head.get("order_no", "")
        r["plant"] = head.get("plant", "")
        r["storage_loc"] = head.get("storage_loc", "")
        r["applicant_name"] = head.get("applicant_name", "")
        r["permit_status"] = head.get("status", "")
        r["permit_pick_no"] = next((x.get("sap_pick_no") for x in lines if x.get("sap_pick_no")), "")
        # 仅在测试开关 rpa_test_allow_default_sap_login=True 时临时回显默认测试登录账号；正式系统默认 False 严格禁止借用管理员 SAP
        if allow_test_def and (not (r.get("sap_username") or "").strip() or not r.get("has_sap_pwd")) and has_def_sap:
            r["sap_username"] = f"{def_sap_user}(测试默认)"
            r["has_sap_pwd"] = 1
            r["sap_using_default"] = True
        r["sap_approval_status"] = next((x.get("sap_approval_status") for x in lines if x.get("sap_approval_status")), "")
        r["sap_pdf_path"] = next((x.get("sap_pdf_path") for x in lines if x.get("sap_pdf_path")), "")
        result.append(r)
    return result


@app.get("/api/rpa/status")
def get_rpa_status(user: dict = Depends(require_module("rpa-monitor"))):
    with db_read() as conn:
        rows = _enrich_rpa_queue_rows(conn, limit=1000)
        queued_ids = [
            r["task_id"] for r in conn.execute(
                "SELECT task_id FROM sap_rpa_queue WHERE status IN ('QUEUED', 'PENDING') ORDER BY id ASC"
            ).fetchall()
        ]
    pos_map = {tid: idx + 1 for idx, tid in enumerate(queued_ids)}
    summary = {"queued": 0, "running": 0, "wait_approval": 0, "approved_pdf": 0, "rejected": 0, "failed": 0}
    for r in rows:
        r["sap_pick_no"] = r.get("permit_pick_no") or r.get("sap_pick_no") or ""
        r["queue_pos"] = pos_map.get(r["task_id"], 0)
        r["has_debug_img"] = (DEBUG_DIR / f"{r['task_id']}.png").exists()
        st = r.get("status") or ""
        app_st = r.get("sap_approval_status") or r.get("approval_status") or ""
        if st in ("QUEUED", "PENDING"):
            summary["queued"] += 1
        elif st == "RUNNING":
            summary["running"] += 1
        elif st == "FAILED":
            summary["failed"] += 1
        elif app_st == "批准" or r.get("sap_pdf_path"):
            summary["approved_pdf"] += 1
        elif app_st == "拒绝":
            summary["rejected"] += 1
        elif st in ("WAIT_APPROVAL", "SUCCESS"):
            summary["wait_approval"] += 1
    rt = get_rpa_runtime_status()
    logs = get_rpa_logs(100)
    robot_online = (time.time() - float(_REMOTE_ROBOT_STATE.get("last_heartbeat_ts") or 0)) < 20.0
    robot_info = {
        "online": robot_online,
        "machine": _REMOTE_ROBOT_STATE.get("machine", ""),
        "robot_url": _REMOTE_ROBOT_STATE.get("robot_url", "http://127.0.0.1:8010"),
        "active_profile": _REMOTE_ROBOT_STATE.get("active_profile", ""),
        "last_heartbeat": _REMOTE_ROBOT_STATE.get("last_heartbeat", ""),
    }
    if robot_online and not rt.get("running"):
        if _REMOTE_ROBOT_STATE.get("running"):
            rt = {
                "running": True,
                "current_stage": _REMOTE_ROBOT_STATE.get("current_stage", ""),
                "current_target": _REMOTE_ROBOT_STATE.get("current_target", ""),
                "current_step": _REMOTE_ROBOT_STATE.get("current_step", ""),
                "step_index": _REMOTE_ROBOT_STATE.get("step_index", 0),
                "step_total": _REMOTE_ROBOT_STATE.get("step_total", 0),
                "last_run_at": _REMOTE_ROBOT_STATE.get("last_heartbeat", ""),
                "last_result": _REMOTE_ROBOT_STATE.get("last_result", ""),
            }
        elif _REMOTE_ROBOT_STATE.get("last_result"):
            rt["last_result"] = _REMOTE_ROBOT_STATE.get("last_result", "")
        if _REMOTE_ROBOT_STATE.get("logs"):
            logs = _REMOTE_ROBOT_STATE["logs"][-100:]
    return {
        "runtime": rt,
        "robot": robot_info,
        "summary": summary,
        "logs": logs,
        "items": rows,
    }


@app.get("/api/rpa/tasks/{task_id}/screenshot")
def get_rpa_task_screenshot(task_id: str, user: dict = Depends(require_module("rpa-monitor"))):
    safe_tid = _sanitize_task_id(task_id)
    img_path = _safe_resolve_under(DEBUG_DIR, DEBUG_DIR / f"{safe_tid}.png")
    if not img_path.exists():
        raise HTTPException(status_code=404, detail="该任务暂无失败现场截图")
    return FileResponse(str(img_path), media_type="image/png")


@app.post("/api/rpa/tasks/retry-all-failed")
def retry_all_failed_rpa_tasks(admin: dict = Depends(require_admin)):
    ts = now_str()
    retried = 0
    with db_write() as conn:
        rows = conn.execute(
            "SELECT task_id, permit_no, batch_id, status, sap_pick_no, creation_attempted FROM sap_rpa_queue WHERE status = 'FAILED' AND COALESCE(sap_pick_no, '') = '' AND COALESCE(creation_attempted, 0) = 0"
        ).fetchall()
        for r in rows:
            bid_r = (r["batch_id"] or "").strip()
            blocked = conn.execute(
                "SELECT 1 FROM issue_permit WHERE (permit_no = ? OR (? != '' AND rpa_batch_id = ?)) AND (status IN ('SUCCESS', 'RUNNING', 'CANCELLED', 'MANUAL_VERIFY') OR COALESCE(sap_pick_no, '') != '' OR COALESCE(creation_attempted, 0) = 1) LIMIT 1",
                (r["permit_no"], bid_r, bid_r),
            ).fetchone()
            if blocked:
                continue
            conn.execute(
                "UPDATE sap_rpa_queue SET status='QUEUED', claimed_by='', claimed_at='', step_msg='已重新排队等待执行', error_msg='', updated_at=? WHERE task_id=?",
                (ts, r["task_id"]),
            )
            conn.execute(
                "UPDATE issue_permit SET status='QUEUED', sap_approval_status='', sap_error_msg='', updated_at=? WHERE (permit_no=? OR (? != '' AND rpa_batch_id=?)) AND status NOT IN ('SUCCESS', 'RUNNING', 'CANCELLED', 'MANUAL_VERIFY') AND COALESCE(sap_pick_no, '') = '' AND COALESCE(creation_attempted, 0) = 0",
                (ts, r["permit_no"], bid_r, bid_r),
            )
            retried += 1
    return {"ok": True, "count": retried}


@app.post("/api/rpa/stop")
def stop_rpa_now(admin: dict = Depends(require_admin)):
    request_stop_rpa()
    ts = now_str()
    with _PDF_FETCH_LOCK:
        for j in _PDF_FETCH_JOBS.values():
            if j.get("status") in ("QUEUED", "RUNNING"):
                j.update({"status": "FAILED", "message": "已手动停止", "error": "用户已手动中止当前 SAP 任务", "updated_at": ts})
    return {"ok": True, "message": "已发送停止指令并取消待导出任务，当前步骤将立即中止"}


@app.get("/api/rpa/profiles")
def list_rpa_profiles(user: dict = Depends(require_module("rpa-monitor"))):
    st = rpa_profiles.load_profiles_store()
    return {"active_profile": st["active_profile"], "profiles": st["profiles"], "step_labels": rpa_profiles.STEP_LABELS}


@app.get("/api/rpa/sap-systems")
def list_rpa_sap_systems(user: dict = Depends(require_module("rpa-monitor"))):
    """读取本机 SAP Logon 真实连接清单，供前端下拉选择，避免手写错系统名"""
    from .services import sap_rpa_winauto as wa
    try:
        systems = wa.list_sap_logon_systems()
    except Exception:
        systems = []
    return {"ok": True, "systems": systems, "default": default_sap_system()}


class RpaProfileReq(BaseModel):
    name: str
    sap_system: str = ""
    tcode: str = "ZMMD001"
    desc: str = ""
    activate: bool = True


@app.post("/api/rpa/profiles")
def save_rpa_profile(req: RpaProfileReq, admin: dict = Depends(require_admin)):
    try:
        sys_name = req.sap_system.strip() or default_sap_system() or "S/4生产系统"
        st = rpa_profiles.upsert_profile(req.name, sys_name, req.tcode, req.desc, req.activate)
        if req.activate:
            cfg = load_config()
            cfg["rpa_sap_system"] = sys_name
            cfg["rpa_tcode"] = req.tcode.strip() or "ZMMD001"
            save_config(cfg)
        return {"ok": True, "active_profile": st["active_profile"], "profiles": st["profiles"]}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class RpaActivateProfileReq(BaseModel):
    name: str


@app.post("/api/rpa/profiles/activate")
def activate_rpa_profile(req: RpaActivateProfileReq, admin: dict = Depends(require_admin)):
    try:
        st = rpa_profiles.set_active_profile(req.name)
        prof = st["profiles"][req.name]
        cfg = load_config()
        cfg["rpa_sap_system"] = prof.get("sap_system") or default_sap_system() or "S/4生产系统"
        cfg["rpa_tcode"] = prof.get("tcode") or "ZMMD001"
        save_config(cfg)
        return {"ok": True, "active_profile": st["active_profile"], "profile": prof}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/api/rpa/profiles/{name}")
def remove_rpa_profile(name: str, admin: dict = Depends(require_admin)):
    try:
        st = rpa_profiles.delete_profile(name)
        return {"ok": True, "active_profile": st["active_profile"], "profiles": st["profiles"]}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/api/rpa/profiles/{name}/points/{step_key}")
def clear_rpa_profile_point(name: str, step_key: str, admin: dict = Depends(require_admin)):
    st = rpa_profiles.delete_point(step_key, name)
    return {"ok": True, "profiles": st["profiles"]}


# ==================== 独立 SAP 自动领料助手双向同步 API ====================
def _verify_robot_key(x_robot_key: Optional[str] = Header(default=None)):
    import hmac as _hmac
    expected = _ensure_rpa_sync_key()
    got = (x_robot_key or "").strip()
    if not got or not _hmac.compare_digest(got, expected):
        raise HTTPException(status_code=401, detail="SAP 助手同步密钥不匹配，请在主平台「备份与设置」核对同步密钥")
    return True


class RobotHeartbeatReq(BaseModel):
    machine: str = ""
    robot_url: str = "http://127.0.0.1:8010"
    active_profile: str = ""
    running: bool = False
    current_stage: str = ""
    current_target: str = ""
    current_step: str = ""
    step_index: int = 0
    step_total: int = 0
    last_result: str = ""
    logs: list[dict] = []


@app.post("/api/robot-sync/heartbeat")
def robot_sync_heartbeat(req: RobotHeartbeatReq, _ok: bool = Depends(_verify_robot_key)):
    ts = now_str()
    _REMOTE_ROBOT_STATE.update({
        "online": True,
        "last_heartbeat": ts,
        "last_heartbeat_ts": time.time(),
        "machine": req.machine,
        "robot_url": req.robot_url,
        "active_profile": req.active_profile,
        "running": req.running,
        "current_stage": req.current_stage,
        "current_target": req.current_target,
        "current_step": req.current_step,
        "step_index": req.step_index,
        "step_total": req.step_total,
        "last_result": req.last_result,
        "logs": req.logs[-100:],
    })
    # 当主平台与独立助手均未在执行时，先只读探查是否存在超时僵尸任务，仅真有僵尸任务时才获取 db_write()（消除每5秒空写锁竞争）
    if not req.running and not get_rpa_runtime_status().get("running"):
        try:
            cutoff = (datetime.now() - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
            claim_cutoff = (datetime.now() - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
            with db_read() as rconn:
                has_stale = (
                    rconn.execute(
                        "SELECT 1 FROM sap_rpa_queue WHERE (status='RUNNING' AND COALESCE(sap_pick_no,'')='' AND updated_at != '' AND updated_at < ?) OR (status='CLAIMED' AND claimed_at != '' AND claimed_at < ?) LIMIT 1",
                        (cutoff, claim_cutoff),
                    ).fetchone()
                    is not None
                    or rconn.execute(
                        "SELECT 1 FROM issue_permit WHERE status='RUNNING' AND COALESCE(sap_pick_no,'')='' AND updated_at != '' AND updated_at < ? LIMIT 1",
                        (cutoff,),
                    ).fetchone()
                    is not None
                )
            if has_stale:
                with db_write() as wconn:
                    # 回收超过 15 分钟未被真正开始执行的 CLAIMED 租约回 QUEUED
                    wconn.execute(
                        "UPDATE sap_rpa_queue SET status='QUEUED', claimed_by='', claimed_at='', step_msg='拉单租约超时，已自动释放重排', updated_at=? WHERE status='CLAIMED' AND claimed_at != '' AND claimed_at < ?",
                        (ts, claim_cutoff),
                    )
                    stale = wconn.execute(
                        "SELECT task_id, permit_no, batch_id, creation_attempted FROM sap_rpa_queue WHERE status='RUNNING' AND (sap_pick_no IS NULL OR sap_pick_no='') AND updated_at != '' AND updated_at < ?",
                        (cutoff,),
                    ).fetchall()
                    for sr in stale:
                        created_att = int(sr["creation_attempted"] or 0)
                        next_st = "MANUAL_VERIFY" if created_att else "FAILED"
                        next_app = "待人工核实" if created_att else "失败"
                        msg = (
                            "已触发 SAP 建单动作但超10分钟未收到单号回报，已锁定为待人工核实（防重复建单）"
                            if created_att
                            else "上次执行异常中断（超10分钟无进展），已自动回收为失败，请点击重试"
                        )
                        wconn.execute(
                            "UPDATE sap_rpa_queue SET status=?, step_msg=?, error_msg=?, updated_at=? WHERE task_id=?",
                            (next_st, "待人工核实(防重)" if created_att else "异常中断，请重试", msg, ts, sr["task_id"]),
                        )
                        bid_val = (sr["batch_id"] or sr["permit_no"] or "")
                        wconn.execute(
                            "UPDATE issue_permit SET status=?, sap_approval_status=?, sap_error_msg=?, updated_at=? WHERE (permit_no=? OR (? != '' AND rpa_batch_id=?)) AND status='RUNNING'",
                            (next_st, next_app, msg, ts, sr["permit_no"], bid_val, bid_val),
                        )
                    orphan_running = wconn.execute(
                        """
                        SELECT permit_no, rpa_batch_id, creation_attempted FROM issue_permit
                        WHERE status='RUNNING' AND COALESCE(sap_pick_no, '') = ''
                          AND updated_at != '' AND updated_at < ?
                        """,
                        (cutoff,),
                    ).fetchall()
                    for op in orphan_running:
                        pno_o = op["permit_no"]
                        bid_o = (op["rpa_batch_id"] or "").strip()
                        has_active_q = wconn.execute(
                            "SELECT 1 FROM sap_rpa_queue WHERE (permit_no=? OR (? != '' AND batch_id=?)) AND status='RUNNING' LIMIT 1",
                            (pno_o, bid_o, bid_o),
                        ).fetchone()
                        if not has_active_q:
                            ca_o = int(op["creation_attempted"] or 0)
                            next_st_o = "MANUAL_VERIFY" if ca_o else "FAILED"
                            next_app_o = "待人工核实" if ca_o else "失败"
                            msg_o = (
                                "已触发 SAP 建单动作但超10分钟无进展，已锁定待人工核实（防重复建单）"
                                if ca_o
                                else "上次执行异常中断（超10分钟无进展），已自动回收为失败，请点击重试"
                            )
                            wconn.execute(
                                "UPDATE issue_permit SET status=?, sap_approval_status=?, sap_error_msg=?, updated_at=? WHERE permit_no=? AND status='RUNNING'",
                                (next_st_o, next_app_o, msg_o, ts, pno_o),
                            )
        except Exception:
            pass
    with db_read() as conn:
        q_cnt = conn.execute(
            "SELECT COUNT(*) FROM sap_rpa_queue WHERE status IN ('QUEUED', 'PENDING') AND (task_type='CREATE_PICK' OR task_type IS NULL OR task_type='')"
        ).fetchone()[0]
        p_cnt = conn.execute(
            "SELECT COUNT(DISTINCT sap_pick_no) FROM issue_permit WHERE sap_pick_no != '' AND (sap_pdf_path IS NULL OR sap_pdf_path = '') AND sap_approval_status IN ('待打印PDF', '已批准·PDF待补', '批准')"
        ).fetchone()[0]
    with _PDF_FETCH_LOCK:
        # 若主平台与独立助手当前均处于空闲，自动回收卡死超过 12 秒的僵尸按需 RUNNING 任务，
        # 防止重启助手/断连后某单号永久卡在 RUNNING 导致前端一直显示「SAP导出中...」而后台无反应
        if not req.running and not get_rpa_runtime_status().get("running"):
            now_hb = time.time()
            for j in _PDF_FETCH_JOBS.values():
                if j.get("status") == "RUNNING":
                    upd_ts = float(j.get("updated_ts") or j.get("requested_ts") or 0)
                    if now_hb - upd_ts > 12.0:
                        j.update({
                            "status": "FAILED",
                            "message": "上次导出意外中断，请重新点击「SAP导出查看」",
                            "error": "SAP 助手已空闲但该单未完成回传，已自动释放状态",
                            "updated_at": ts,
                            "updated_ts": now_hb,
                        })
        queued_jobs = [j for j in _PDF_FETCH_JOBS.values() if j.get("status") == "QUEUED"]
        ondemand_cnt = len(queued_jobs)
        ondemand_latest_ts = max((float(j.get("requested_ts") or 0) for j in queued_jobs), default=0.0)
    with _PAPER_PRINT_LOCK:
        if not req.running:
            now_hb = time.time()
            for j in _PAPER_PRINT_JOBS.values():
                if j.get("status") == "RUNNING":
                    upd_ts = float(j.get("updated_ts") or j.get("requested_ts") or 0)
                    if now_hb - upd_ts > 30.0:
                        j.update({
                            "status": "FAILED",
                            "message": "上次纸质打印意外中断，请重新点击打印",
                            "error": "远端助手已空闲但未收到打印完成回报",
                            "updated_at": ts,
                            "updated_ts": now_hb,
                        })
        paper_queued = [j for j in _PAPER_PRINT_JOBS.values() if j.get("status") == "QUEUED"]
        paper_print_cnt = len(paper_queued)
        paper_print_latest_ts = max((float(j.get("requested_ts") or 0) for j in paper_queued), default=0.0)
    cfg = load_config()
    return {
        "ok": True,
        "server_time": ts,
        "queued_create_count": q_cnt,
        "pending_poll_count": p_cnt,
        "ondemand_pdf_count": ondemand_cnt,
        "ondemand_latest_ts": ondemand_latest_ts,
        "paper_print_count": paper_print_cnt,
        "paper_print_latest_ts": paper_print_latest_ts,
        "rpa_enabled": bool(cfg.get("rpa_enabled", False)),
        "rpa_poll_interval_min": int(cfg.get("rpa_poll_interval_min", 15)),
        "rpa_tcode": cfg.get("rpa_tcode") or "ZMMD001",
        "rpa_sap_system": cfg.get("rpa_sap_system") or default_sap_system(),
    }


@app.get("/api/robot-sync/overview")
def robot_sync_overview(_ok: bool = Depends(_verify_robot_key)):
    """供独立 SAP 助手拉取完整队列、统计与任务详情"""
    with db_read() as conn:
        rows = _enrich_rpa_queue_rows(conn, limit=1000)
        queued_ids = [
            r["task_id"] for r in conn.execute(
                "SELECT task_id FROM sap_rpa_queue WHERE status IN ('QUEUED', 'PENDING') ORDER BY id ASC"
            ).fetchall()
        ]
    pos_map = {tid: idx + 1 for idx, tid in enumerate(queued_ids)}
    summary = {"queued": 0, "running": 0, "wait_approval": 0, "approved_pdf": 0, "rejected": 0, "failed": 0}
    for r in rows:
        r["sap_pick_no"] = r.get("permit_pick_no") or r.get("sap_pick_no") or ""
        r["queue_pos"] = pos_map.get(r["task_id"], 0)
        r["has_debug_img"] = (DEBUG_DIR / f"{r['task_id']}.png").exists()
        st = r.get("status") or ""
        app_st = r.get("sap_approval_status") or r.get("approval_status") or ""
        if st in ("QUEUED", "PENDING"):
            summary["queued"] += 1
        elif st == "RUNNING":
            summary["running"] += 1
        elif st == "FAILED":
            summary["failed"] += 1
        elif app_st == "批准" or r.get("sap_pdf_path"):
            summary["approved_pdf"] += 1
        elif app_st == "拒绝":
            summary["rejected"] += 1
        elif st in ("WAIT_APPROVAL", "SUCCESS"):
            summary["wait_approval"] += 1
    return {"ok": True, "summary": summary, "items": rows}


@app.get("/api/robot-sync/pending-create")
def robot_sync_pending_create(
    machine: str = Query(default="robot"),
    _ok: bool = Depends(_verify_robot_key),
):
    """供独立 SAP 助手原子抢占并拉取待建单批次（防双端/并发重复拉取同一批次导致 SAP 重复建单）"""
    ts = now_str()
    claim_cutoff = (datetime.now() - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
    claimer = (machine or "robot").strip()[:64] or "robot"
    with db_write() as conn:
        # 自动回收超 15 分钟未进入 RUNNING 的过期租约
        conn.execute(
            "UPDATE sap_rpa_queue SET status='QUEUED', claimed_by='', claimed_at='', updated_at=? WHERE status='CLAIMED' AND claimed_at != '' AND claimed_at < ?",
            (ts, claim_cutoff),
        )
        tasks = [dict(r) for r in conn.execute(
            "SELECT * FROM sap_rpa_queue WHERE status IN ('QUEUED', 'PENDING') AND (task_type='CREATE_PICK' OR task_type IS NULL OR task_type='') ORDER BY id ASC"
        ).fetchall()]
        groups = []
        seen = set()
        for t in tasks:
            bid = (t.get("batch_id") or "").strip()
            if bid:
                if bid in seen:
                    continue
                seen.add(bid)
                groups.append({"task_id": t["task_id"], "batch_id": bid, "permit_no": t["permit_no"]})
            else:
                groups.append({"task_id": t["task_id"], "batch_id": "", "permit_no": t["permit_no"]})

        cfg = load_config()
        # 严格安全底线：正式系统默认 False（严禁未绑个人 SAP 的用户借用管理员 SAP 账号）；仅显式开启测试开关时允许测试回退
        allow_test_def = bool(cfg.get("rpa_test_allow_default_sap_login", False))
        def_sap_user, def_sap_pwd = _resolve_default_sap_cred(conn, cfg) if allow_test_def else ("", "")
        payload = []
        for g in groups:
            if g["batch_id"]:
                permits = [dict(r) for r in conn.execute(
                    "SELECT * FROM issue_permit WHERE rpa_batch_id = ? AND status NOT IN ('CANCELLED', 'EXPIRED', 'SUCCESS', 'DRAFT', 'MANUAL_VERIFY') ORDER BY rowid ASC", (g["batch_id"],)
                ).fetchall()]
            else:
                permits = []
            if not permits:
                permits = [dict(r) for r in conn.execute(
                    "SELECT * FROM issue_permit WHERE permit_no = ? AND status NOT IN ('CANCELLED', 'EXPIRED', 'SUCCESS', 'DRAFT', 'MANUAL_VERIFY') ORDER BY rowid ASC", (g["permit_no"],)
                ).fetchall()]
            if not permits:
                continue
            # 原子置为 CLAIMED 租约状态，确保并发/双端绝不会拉到同一批次
            conn.execute(
                "UPDATE sap_rpa_queue SET status='CLAIMED', claimed_by=?, claimed_at=?, step_msg=?, updated_at=? WHERE task_id=? AND status IN ('QUEUED', 'PENDING')",
                (claimer, ts, f"已被助手({claimer})抢占拉取，准备执行", ts, g["task_id"]),
            )
            pnos = [p["permit_no"] for p in permits]
            u = conn.execute("SELECT * FROM sys_user WHERE id = ?", (permits[0]["applicant_id"],)).fetchone()
            u = dict(u) if u else {}
            own_sap_u = (u.get("sap_username") or "").strip()
            own_sap_p = decrypt_sap_password(u.get("sap_password_enc") or "")
            use_own = bool(own_sap_u and own_sap_p)
            eff_sap_u = own_sap_u if use_own else (def_sap_user if allow_test_def else "")
            eff_sap_p = own_sap_p if use_own else (def_sap_pwd if allow_test_def else "")
            payload.append({
                "task_id": g["task_id"],
                "flow_no": g["batch_id"] or g["permit_no"],
                "permit_nos": pnos,
                "permits": permits,
                "applicant": {
                    "real_name": u.get("real_name", ""),
                    "dept": u.get("dept", ""),
                    "sap_username": eff_sap_u,
                    "sap_password": eff_sap_p,
                    "sap_using_default": bool(allow_test_def and not use_own and eff_sap_u),
                    "sap_dept_code": (u.get("sap_dept_code") or "").strip(),
                    "sap_applicant_id": (u.get("sap_applicant_id") or "").strip(),
                },
            })
    return {"ok": True, "batches": payload}


@app.get("/api/robot-sync/pending-poll")
def robot_sync_pending_poll(_ok: bool = Depends(_verify_robot_key)):
    """供独立 SAP 助手拉取待轮询审批状态与 PDF 的领料单号及公共轮询 SAP 凭证"""
    cfg = load_config()
    with db_read() as conn:
        rows = [dict(r) for r in conn.execute(
            """
            SELECT DISTINCT sap_pick_no, plant
            FROM issue_permit
            WHERE sap_pick_no != '' AND (sap_pdf_path IS NULL OR sap_pdf_path = '')
              AND status NOT IN ('CANCELLED', 'EXPIRED', 'SUCCESS')
              AND sap_approval_status NOT IN ('拒绝', '已删除', '已关闭')
            ORDER BY updated_at ASC
            """
        ).fetchall()]
        # 本次只挑「Excel 快照已确认批准」且未终态的单去打印 PDF：
        # 审批状态由每日 Excel 回写（approval_sync），助手进 SAP 只做打印，
        # 不再需要逐单查询状态，大幅减少登录与 OCR 操作。
        ready_map = {}
        for r in conn.execute(
            """
            SELECT DISTINCT sap_pick_no, sap_approval_status FROM issue_permit
            WHERE sap_pick_no != '' AND (sap_pdf_path IS NULL OR sap_pdf_path = '')
              AND status NOT IN ('CANCELLED', 'EXPIRED', 'SUCCESS')
              AND sap_approval_status IN ('待打印PDF', '已批准·PDF待补', '批准')
            """
        ).fetchall():
            ready_map[r["sap_pick_no"]] = r["sap_approval_status"]
        rows = [
            {**r, "approved_by_excel": True, "excel_status": ready_map.get(r["sap_pick_no"], "")}
            for r in rows if r["sap_pick_no"] in ready_map
        ]
        # 未单独配置公共轮询账号时，回落到任一管理员/工程师账号的 SAP 绑定
        fallback_user, fallback_pwd = "", ""
        if not (cfg.get("rpa_poll_sap_username") or "").strip():
            adm = conn.execute(
                "SELECT sap_username, sap_password_enc FROM sys_user "
                "WHERE role IN ('ENGINEER_ADMIN','ADMIN') AND sap_username != '' AND sap_password_enc != '' LIMIT 1"
            ).fetchone()
            if adm:
                fallback_user = (adm["sap_username"] or "").strip()
                fallback_pwd = decrypt_sap_password(adm["sap_password_enc"] or "")
    return {
        "ok": True,
        "poll_user": (cfg.get("rpa_poll_sap_username") or "").strip() or fallback_user,
        "poll_password": decrypt_sap_password(cfg.get("rpa_poll_sap_password_enc") or "") or fallback_pwd,
        "tcode": (cfg.get("rpa_tcode") or "ZMMD001").strip(),
        "items": rows,
    }


class RobotReportProgressReq(BaseModel):
    task_id: str = ""
    permit_nos: list[str] = []
    status: str = ""
    step_msg: str = ""
    sap_pick_no: str = ""
    sap_approval_status: str = ""
    error_msg: str = ""
    debug_screenshot_b64: str = ""
    creation_attempted: Optional[bool] = None


@app.post("/api/robot-sync/report-progress")
def robot_sync_report_progress(req: RobotReportProgressReq, _ok: bool = Depends(_verify_robot_key)):
    ts = now_str()
    if req.debug_screenshot_b64 and req.task_id:
        try:
            import base64
            safe_tid = _sanitize_task_id(req.task_id)
            DEBUG_DIR.mkdir(parents=True, exist_ok=True)
            img_out = _safe_resolve_under(DEBUG_DIR, DEBUG_DIR / f"{safe_tid}.png")
            img_out.write_bytes(base64.b64decode(req.debug_screenshot_b64))
        except HTTPException:
            raise
        except Exception:
            pass
    with db_write() as conn:
        # 判别该任务是否已触发过 SAP「创建领料单」动作（持久化防重关键！）
        was_creation_attempted = bool(req.creation_attempted)
        if not was_creation_attempted and req.task_id:
            q_prev = conn.execute(
                "SELECT creation_attempted, sap_pick_no FROM sap_rpa_queue WHERE task_id = ?",
                (req.task_id,),
            ).fetchone()
            if q_prev and int(q_prev["creation_attempted"] or 0) == 1:
                was_creation_attempted = True
        if not was_creation_attempted and req.permit_nos:
            ph_ca = ",".join("?" for _ in req.permit_nos)
            p_ca = conn.execute(
                f"SELECT 1 FROM issue_permit WHERE permit_no IN ({ph_ca}) AND COALESCE(creation_attempted, 0) = 1 LIMIT 1",
                list(req.permit_nos),
            ).fetchone()
            if p_ca:
                was_creation_attempted = True

        # 已点击创建领料单但未识别到单号/回调失败 → 自动升级为 MANUAL_VERIFY（保持锁单且禁止普通重试，彻底杜绝重复建单）
        eff_status = req.status
        eff_app_status = req.sap_approval_status
        eff_step_msg = req.step_msg
        if req.status == "FAILED" and was_creation_attempted and not (req.sap_pick_no or "").strip():
            # 再核查库里是否早先已记录了 sap_pick_no
            has_existing_pick = False
            if req.permit_nos:
                ph_ep = ",".join("?" for _ in req.permit_nos)
                has_existing_pick = conn.execute(
                    f"SELECT 1 FROM issue_permit WHERE permit_no IN ({ph_ep}) AND COALESCE(sap_pick_no, '') != '' LIMIT 1",
                    list(req.permit_nos),
                ).fetchone() is not None
            if not has_existing_pick:
                eff_status = "MANUAL_VERIFY"
                eff_app_status = "待人工核实"
                eff_step_msg = eff_step_msg or "已点创建领料单但未确认单号，已锁定防重，请核实 SAP 后处理"

        for pno in req.permit_nos:
            fields, vals = ["updated_at=?"], [ts]
            if req.creation_attempted:
                fields.append("creation_attempted=1")
            if req.sap_pick_no:
                fields.extend(["sap_pick_no=?", "sap_doc_no=?"])
                vals.extend([req.sap_pick_no, req.sap_pick_no])
            if eff_app_status:
                fields.append("sap_approval_status=?")
                vals.append(eff_app_status)
            if req.error_msg:
                fields.append("sap_error_msg=?")
                vals.append(req.error_msg[:500])
            elif eff_status in ("RUNNING", "WAIT_APPROVAL"):
                fields.append("sap_error_msg=''")
            if eff_status == "RUNNING":
                fields.append("status='RUNNING'")
            elif eff_status == "WAIT_APPROVAL":
                fields.append("status='QUEUED'")
            elif eff_status == "MANUAL_VERIFY":
                fields.append("status='MANUAL_VERIFY'")
            elif eff_status == "FAILED":
                fields.append("status='FAILED'")
            elif eff_status == "CANCELLED":
                fields.append("status='CANCELLED'")
            vals.append(pno)
            conn.execute(f"UPDATE issue_permit SET {', '.join(fields)} WHERE permit_no=?", vals)
        if req.task_id:
            q_fields, q_vals = ["updated_at=?"], [ts]
            if req.creation_attempted:
                q_fields.append("creation_attempted=1")
            if eff_status:
                q_fields.append("status=?")
                q_vals.append(eff_status)
            if eff_step_msg:
                q_fields.append("step_msg=?")
                q_vals.append(eff_step_msg[:300])
            if req.sap_pick_no:
                q_fields.extend(["sap_pick_no=?", "sap_doc_no=?"])
                q_vals.extend([req.sap_pick_no, req.sap_pick_no])
            if eff_app_status:
                q_fields.append("approval_status=?")
                q_vals.append(eff_app_status)
            if req.error_msg:
                q_fields.append("error_msg=?")
                q_vals.append(req.error_msg[:500])
            if eff_status in ("FAILED", "MANUAL_VERIFY"):
                q_fields.append("retry_count=retry_count+1")
            if req.permit_nos:
                ph = ",".join("?" for _ in req.permit_nos)
                conn.execute(
                    f"UPDATE sap_rpa_queue SET {', '.join(q_fields)} WHERE task_id=? OR permit_no IN ({ph})",
                    q_vals + [req.task_id] + list(req.permit_nos),
                )
            else:
                q_vals.append(req.task_id)
                conn.execute(f"UPDATE sap_rpa_queue SET {', '.join(q_fields)} WHERE task_id=?", q_vals)
    return {"ok": True, "effective_status": eff_status}


@app.post("/api/robot-sync/report-approval")
def robot_sync_report_approval(
    sap_pick_no: str = Form(...),
    approval_status: str = Form(...),
    file: Optional[UploadFile] = File(default=None),
    _ok: bool = Depends(_verify_robot_key),
):
    ts = now_str()
    rel_pdf = ""
    safe_pick = _sanitize_pick_no(sap_pick_no)
    if file is not None:
        raw_bytes = _validate_pdf_bytes(file.file.read())
        PDF_DIR.mkdir(parents=True, exist_ok=True)
        out_f = _safe_resolve_under(PDF_DIR, PDF_DIR / f"{safe_pick}.pdf")
        out_f.write_bytes(raw_bytes)
        _invalidate_pdf_set_cache()
        rel_pdf = f"pdfs/{safe_pick}.pdf"
    with db_write() as conn:
        if rel_pdf:
            conn.execute(
                "UPDATE issue_permit SET sap_approval_status=?, sap_pdf_path=?, sap_pdf_synced_at=?, sap_error_msg='', updated_at=? WHERE sap_pick_no=?",
                (approval_status, rel_pdf, ts, ts, sap_pick_no),
            )
            conn.execute(
                "UPDATE sap_rpa_queue SET status='SUCCESS', approval_status=?, pdf_path=?, step_msg='审批已批准，PDF 已回传 PMCS', finished_at=?, updated_at=? WHERE sap_pick_no=?",
                (approval_status, rel_pdf, ts, ts, sap_pick_no),
            )
        else:
            conn.execute(
                "UPDATE issue_permit SET sap_approval_status=?, updated_at=? WHERE sap_pick_no=?",
                (approval_status, ts, sap_pick_no),
            )
            conn.execute(
                "UPDATE sap_rpa_queue SET approval_status=?, step_msg=?, updated_at=? WHERE sap_pick_no=?",
                (approval_status, f"SAP 当前审批状态：{approval_status}", ts, sap_pick_no),
            )
    if rel_pdf:
        with _PDF_FETCH_LOCK:
            key = sap_pick_no.strip().upper()
            if key in _PDF_FETCH_JOBS:
                _PDF_FETCH_JOBS[key].update({"status": "READY", "message": "已从 SAP 导出并回传 PMCS", "error": "", "updated_at": ts})
    return {"ok": True, "pdf_path": rel_pdf}


@app.get("/api/robot-sync/pending-ondemand-pdf")
def robot_sync_pending_ondemand_pdf(_ok: bool = Depends(_verify_robot_key)):
    """供独立 SAP 助手拉取用户点击「SAP导出查看」触发的按需历史领料单 PDF 任务"""
    cfg = load_config()
    poll_u, poll_p = _get_poll_sap_credentials(cfg)
    with _PDF_FETCH_LOCK:
        items = [
            {"sap_pick_no": j["pick_no"], "plant": j.get("plant") or "3300"}
            for j in _PDF_FETCH_JOBS.values()
            if j.get("status") == "QUEUED"
        ]
    return {
        "ok": True,
        "poll_user": poll_u,
        "poll_password": poll_p,
        "tcode": (cfg.get("rpa_tcode") or "ZMMD001").strip(),
        "items": items,
    }


class RobotOndemandReportReq(BaseModel):
    sap_pick_no: str
    status: str = "RUNNING"
    message: str = ""
    error: str = ""


@app.post("/api/robot-sync/report-ondemand-pdf")
def robot_sync_report_ondemand_pdf(req: RobotOndemandReportReq, _ok: bool = Depends(_verify_robot_key)):
    """独立 SAP 助手回传按需历史领料单导出进度/结果"""
    key = (req.sap_pick_no or "").strip().upper()
    ts = now_str()
    with _PDF_FETCH_LOCK:
        job = _PDF_FETCH_JOBS.get(key)
        if not job:
            job = {"pick_no": key, "plant": "3300", "requested_at": ts}
            _PDF_FETCH_JOBS[key] = job
        job.update({
            "status": req.status or job.get("status") or "RUNNING",
            "message": req.message or job.get("message") or "",
            "error": req.error or "",
            "updated_at": ts,
            "updated_ts": time.time(),
        })
    return {"ok": True}


@app.post("/api/robot-sync/cancel-ondemand-pdf")
def robot_sync_cancel_ondemand_pdf(_ok: bool = Depends(_verify_robot_key)):
    """紧急停止时立即清空所有排队/执行中的按需导出任务，彻底防止心跳死循环重拉 SAP"""
    ts = now_str()
    canceled = 0
    with _PDF_FETCH_LOCK:
        for j in _PDF_FETCH_JOBS.values():
            if j.get("status") in ("QUEUED", "RUNNING"):
                j.update({
                    "status": "FAILED",
                    "message": "已紧急停止",
                    "error": "用户已紧急停止 SAP 助手任务",
                    "updated_at": ts,
                })
                canceled += 1
    with _PAPER_PRINT_LOCK:
        for j in _PAPER_PRINT_JOBS.values():
            if j.get("status") in ("QUEUED", "RUNNING"):
                j.update({
                    "status": "FAILED",
                    "message": "已紧急停止",
                    "error": "用户已紧急停止 SAP 助手任务",
                    "updated_at": ts,
                    "updated_ts": time.time(),
                })
                canceled += 1
    return {"ok": True, "canceled": canceled}


@app.get("/api/robot-sync/pending-paper-print")
def robot_sync_pending_paper_print(_ok: bool = Depends(_verify_robot_key)):
    """供独立 SAP 助手拉取用户手动点击触发的纸质领料单打印队列"""
    cfg = load_config()
    poll_u, poll_p = _get_poll_sap_credentials(cfg)
    with _PAPER_PRINT_LOCK:
        items = [
            {
                "sap_pick_no": j["pick_no"],
                "plant": j.get("plant") or "3300",
                "copies": int(j.get("copies") or 1),
                "need_fetch_pdf": bool(j.get("need_fetch_pdf")),
                "requested_by": j.get("requested_by") or "",
            }
            for j in _PAPER_PRINT_JOBS.values()
            if j.get("status") == "QUEUED"
        ]
    return {
        "ok": True,
        "poll_user": poll_u,
        "poll_password": poll_p,
        "tcode": (cfg.get("rpa_tcode") or "ZMMD001").strip(),
        "items": items,
    }


@app.get("/api/robot-sync/pdf/{pick_no}")
def robot_sync_download_cached_pdf(pick_no: str, _ok: bool = Depends(_verify_robot_key)):
    """供独立 SAP 助手下载主平台已缓存的领料单 PDF 或已审批通过的文件打印申请 PDF（含一单多附件 _F01/_F02），实现 3 秒直打实体纸质单"""
    safe_no = _sanitize_pick_no(pick_no)
    if safe_no.startswith("PRT"):
        with db_read() as conn:
            pf = conn.execute(
                """
                SELECT pf.job_key, pf.pdf_path, pr.request_no, pr.status
                FROM print_request_file pf
                JOIN print_request pr ON pr.request_no = pf.request_no
                WHERE pf.job_key = ?
                """,
                (safe_no,),
            ).fetchone()
            if pf:
                target_status = pf["status"]
                target_rel = pf["pdf_path"]
            else:
                pr = conn.execute(
                    "SELECT request_no, status, pdf_path FROM print_request WHERE request_no = ?",
                    (safe_no,),
                ).fetchone()
                if not pr:
                    raise HTTPException(status_code=404, detail=f"打印申请单 {safe_no} 不存在")
                target_status = pr["status"]
                target_rel = pr["pdf_path"]
        if target_status != "APPROVED":
            raise HTTPException(status_code=403, detail=f"打印申请单 {safe_no} 当前状态为 {target_status}，仅审批通过后允许打印")
        base_dir = _get_print_requests_dir()
        pdf_file = _safe_resolve_under(base_dir, _db_mod.DB_PATH.parent / target_rel)
        if not pdf_file.exists() or pdf_file.stat().st_size < 1024:
            raise HTTPException(status_code=404, detail=f"打印申请单 {safe_no} PDF 文件缺失")
        return FileResponse(str(pdf_file), media_type="application/pdf", filename=f"{safe_no}.pdf")
    pdf_file = (PDF_DIR / f"{safe_no}.pdf").resolve()
    if not pdf_file.exists() or pdf_file.stat().st_size < 1024:
        raise HTTPException(status_code=404, detail=f"主平台未缓存领料单 {safe_no} PDF")
    return FileResponse(str(pdf_file), media_type="application/pdf", filename=f"{safe_no}.pdf")


class RobotPaperPrintReportReq(BaseModel):
    sap_pick_no: str
    status: str = "RUNNING"
    printer_name: str = ""
    message: str = ""
    error: str = ""


@app.post("/api/robot-sync/report-paper-print")
def robot_sync_report_paper_print(req: RobotPaperPrintReportReq, _ok: bool = Depends(_verify_robot_key)):
    """独立 SAP 助手回传纸质打印进度与结果（同时支持 SAP 领料单、PRT 单文件及 PRT_F01 多附件打印申请）"""
    key = (req.sap_pick_no or "").strip().upper()
    ts = now_str()
    actor_name = ""
    with _PAPER_PRINT_LOCK:
        job = _PAPER_PRINT_JOBS.get(key)
        if not job:
            job = {"pick_no": key, "plant": "3300", "copies": 1, "requested_at": ts}
            _PAPER_PRINT_JOBS[key] = job
        actor_name = str(job.get("requested_by") or "")
        job.update({
            "status": req.status or job.get("status") or "RUNNING",
            "printer_name": req.printer_name or job.get("printer_name") or "",
            "message": req.message or job.get("message") or "",
            "error": req.error or "",
            "updated_at": ts,
            "updated_ts": time.time(),
        })
    if key.startswith("PRT"):
        st_u = (req.status or "RUNNING").strip().upper()
        prn = (req.printer_name or "").strip()
        err_s = (req.error or "").strip()
        msg_s = (req.message or "").strip()
        with db_write() as conn:
            pf = conn.execute(
                "SELECT * FROM print_request_file WHERE job_key = ?",
                (key,),
            ).fetchone()
            if pf:
                req_no = pf["request_no"]
                ftag = f"[#{pf['file_seq']} {pf['file_name']}]"
                if st_u == "PRINTED":
                    conn.execute(
                        """
                        UPDATE print_request_file
                        SET print_status = 'PRINTED', print_count = print_count + 1,
                            last_printer = COALESCE(NULLIF(?, ''), last_printer),
                            last_printed_by = COALESCE(NULLIF(?, ''), last_printed_by),
                            last_printed_at = ?, last_print_error = '', updated_at = ?
                        WHERE id = ?
                        """,
                        (prn, actor_name, ts, ts, pf["id"]),
                    )
                    prn_lbl = prn or "默认"
                    conn.execute(
                        """
                        INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
                        VALUES (?, '出纸成功', 0, ?, ?, ?)
                        """,
                        (req_no, actor_name or "打印助手", f"{ftag} {msg_s or f'实体打印机「{prn_lbl}」出纸完成'}", ts),
                    )
                elif st_u == "FAILED":
                    conn.execute(
                        """
                        UPDATE print_request_file
                        SET print_status = 'FAILED',
                            last_printer = COALESCE(NULLIF(?, ''), last_printer),
                            last_print_error = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (prn, err_s or msg_s or "打印失败", ts, pf["id"]),
                    )
                    conn.execute(
                        """
                        INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
                        VALUES (?, '出纸失败', 0, ?, ?, ?)
                        """,
                        (req_no, actor_name or "打印助手", f"{ftag} {err_s or msg_s or '打印失败'}", ts),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE print_request_file
                        SET print_status = 'RUNNING',
                            last_printer = COALESCE(NULLIF(?, ''), last_printer),
                            last_print_error = '', updated_at = ?
                        WHERE id = ?
                        """,
                        (prn, ts, pf["id"]),
                    )
                _sync_parent_print_status_from_files(conn, req_no, ts, prn=prn, actor_name=actor_name)
            else:
                # 兜底兼容旧版直接以 request_no 下发的单文件任务
                pr = conn.execute("SELECT id, print_count FROM print_request WHERE request_no = ?", (key,)).fetchone()
                if pr:
                    if st_u == "PRINTED":
                        conn.execute(
                            """
                            UPDATE print_request
                            SET print_status = 'PRINTED', print_count = print_count + 1,
                                last_printer = COALESCE(NULLIF(?, ''), last_printer),
                                last_printed_by = COALESCE(NULLIF(?, ''), last_printed_by),
                                last_printed_at = ?, last_print_error = '', updated_at = ?
                            WHERE request_no = ?
                            """,
                            (prn, actor_name, ts, ts, key),
                        )
                        conn.execute(
                            """
                            INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
                            VALUES (?, '出纸成功', 0, ?, ?, ?)
                            """,
                            (key, actor_name or "打印助手", msg_s or f"实体打印机「{prn or '默认'}」出纸完成", ts),
                        )
                    elif st_u == "FAILED":
                        conn.execute(
                            """
                            UPDATE print_request
                            SET print_status = 'FAILED',
                                last_printer = COALESCE(NULLIF(?, ''), last_printer),
                                last_print_error = ?, updated_at = ?
                            WHERE request_no = ?
                            """,
                            (prn, err_s or msg_s or "打印失败", ts, key),
                        )
                        conn.execute(
                            """
                            INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
                            VALUES (?, '出纸失败', 0, ?, ?, ?)
                            """,
                            (key, actor_name or "打印助手", err_s or msg_s or "打印失败", ts),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE print_request
                            SET print_status = 'RUNNING',
                                last_printer = COALESCE(NULLIF(?, ''), last_printer),
                                last_print_error = '', updated_at = ?
                            WHERE request_no = ?
                            """,
                            (prn, ts, key),
                        )
    if req.status in ("PRINTED", "FAILED"):
        logger.info("纸质打印回报 pick=%s status=%s printer=%s err=%s", key, req.status, req.printer_name, req.error)
    return {"ok": True}


@app.post("/api/robot-sync/retry-task/{task_id}")
def robot_sync_retry_task(task_id: str, _ok: bool = Depends(_verify_robot_key)):
    ts = now_str()
    with db_write() as conn:
        if task_id == "__ALL_FAILED__":
            rows = conn.execute(
                "SELECT task_id, permit_no, batch_id, status, sap_pick_no, creation_attempted FROM sap_rpa_queue WHERE status='FAILED' AND COALESCE(sap_pick_no, '') = '' AND COALESCE(creation_attempted, 0) = 0"
            ).fetchall()
            retried = 0
            for r in rows:
                bid_r = (r["batch_id"] or "").strip()
                blocked = conn.execute(
                    "SELECT 1 FROM issue_permit WHERE (permit_no = ? OR (? != '' AND rpa_batch_id = ?)) AND (status IN ('SUCCESS', 'RUNNING', 'CANCELLED', 'MANUAL_VERIFY') OR COALESCE(sap_pick_no, '') != '' OR COALESCE(creation_attempted, 0) = 1) LIMIT 1",
                    (r["permit_no"], bid_r, bid_r),
                ).fetchone()
                if blocked:
                    continue
                conn.execute("UPDATE sap_rpa_queue SET status='QUEUED', claimed_by='', claimed_at='', step_msg='已由独立助手重新排队', error_msg='', updated_at=? WHERE task_id=?", (ts, r["task_id"]))
                conn.execute("UPDATE issue_permit SET status='QUEUED', sap_approval_status='', sap_error_msg='', updated_at=? WHERE (permit_no=? OR (? != '' AND rpa_batch_id=?)) AND status NOT IN ('SUCCESS', 'RUNNING', 'CANCELLED', 'MANUAL_VERIFY') AND COALESCE(sap_pick_no, '') = '' AND COALESCE(creation_attempted, 0) = 0", (ts, r["permit_no"], bid_r, bid_r))
                retried += 1
            return {"ok": True, "count": retried}
        row = conn.execute("SELECT task_id, permit_no, batch_id, status, sap_pick_no, creation_attempted FROM sap_rpa_queue WHERE task_id=?", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="任务不存在")
        bid = (row["batch_id"] or "").strip()
        if bid:
            brows = conn.execute("SELECT task_id, permit_no, status, sap_pick_no, creation_attempted FROM sap_rpa_queue WHERE batch_id=?", (bid,)).fetchall()
        else:
            brows = [row]
        _check_rpa_task_retryable(conn, brows, bid, force_after_verify=False)
        for r in brows:
            conn.execute("UPDATE sap_rpa_queue SET status='QUEUED', claimed_by='', claimed_at='', step_msg='已由独立助手重新排队', error_msg='', updated_at=? WHERE task_id=?", (ts, r["task_id"]))
            conn.execute("UPDATE issue_permit SET status='QUEUED', sap_approval_status='', sap_error_msg='', updated_at=? WHERE permit_no=? OR rpa_batch_id=?", (ts, r["permit_no"], bid or r["permit_no"]))
    return {"ok": True, "count": len(brows)}


@app.post("/api/rpa/trigger-create")
def trigger_rpa_create(admin: dict = Depends(require_admin)):
    """后台异步触发阶段一：执行队列中待创建的 SAP 领料单"""
    if get_rpa_runtime_status().get("running"):
        return {"ok": False, "message": "SAP RPA 引擎正在执行中，请稍候"}
    threading.Thread(target=run_pending_create_queue_once, daemon=True).start()
    return {"ok": True, "message": "已启动阶段一：自动注销切号登录 SAP 创建领料单并提交审批"}


@app.post("/api/rpa/trigger-poll-pdf")
def trigger_rpa_poll_pdf(admin: dict = Depends(require_admin)):
    """后台异步触发阶段二：使用管理员/公共 SAP 账号批量轮询审批状态并拉取已批准 PDF"""
    if get_rpa_runtime_status().get("running"):
        return {"ok": False, "message": "SAP RPA 引擎正在执行中，请稍候"}
    threading.Thread(target=run_poll_pdf_once, daemon=True).start()
    return {"ok": True, "message": "已启动阶段二：批量核实 SAP 审批状态并拉取已批准领料单 PDF"}


@app.post("/api/rpa/tasks/{task_id}/retry")
def retry_rpa_task(
    task_id: str,
    force_after_verify: bool = Query(default=False),
    admin: dict = Depends(require_admin),
):
    ts = now_str()
    with db_write() as conn:
        row = conn.execute("SELECT task_id, permit_no, batch_id, status, sap_pick_no, creation_attempted FROM sap_rpa_queue WHERE task_id = ?", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="RPA 任务不存在")
        bid = (row["batch_id"] or "").strip()
        if bid:
            brows = conn.execute("SELECT task_id, permit_no, status, sap_pick_no, creation_attempted FROM sap_rpa_queue WHERE batch_id=?", (bid,)).fetchall()
        else:
            brows = [row]
        _check_rpa_task_retryable(conn, brows, bid, force_after_verify=force_after_verify)
        for r in brows:
            conn.execute("UPDATE sap_rpa_queue SET status='QUEUED', creation_attempted=0, claimed_by='', claimed_at='', step_msg='已重新排队等待执行', error_msg='', updated_at=? WHERE task_id=?", (ts, r["task_id"]))
            conn.execute("UPDATE issue_permit SET status='QUEUED', creation_attempted=0, sap_approval_status='', sap_error_msg='', updated_at=? WHERE permit_no=? OR rpa_batch_id=?", (ts, r["permit_no"], bid or r["permit_no"]))
        if force_after_verify:
            _record_admin_audit(conn, admin, "RPA_FORCE_RETRY_AFTER_VERIFY", task_id, bid or task_id, "管理员核实 SAP 未建单后二次确认强行重试")
    return {"ok": True, "count": len(brows)}


class ConfirmIssuedReq(BaseModel):
    sap_doc_no: str = ""


@app.post("/api/permits/batch/{batch_id}/confirm-issued")
def confirm_batch_permits_issued(
    batch_id: str,
    req: ConfirmIssuedReq,
    user: dict = Depends(get_current_user),
):
    """整单确认过账核销（将同一流程单下所有未终态放行子单一次性核销并核减项目预留）"""
    if user["role"] not in ("ENGINEER_ADMIN", "ADMIN", "WAREHOUSE"):
        raise HTTPException(status_code=403, detail="仅物料管理员或仓管员可执行过账核销")
    ts = now_str()
    doc_no = (req.sap_doc_no or "").strip()
    updated = 0
    with db_write() as conn:
        rows = conn.execute(
            "SELECT * FROM issue_permit WHERE rpa_batch_id=? AND status NOT IN ('DRAFT', 'SUCCESS', 'CANCELLED', 'EXPIRED')",
            (batch_id,),
        ).fetchall()
        if not rows:
            raise HTTPException(status_code=400, detail="该流程单下无可核销的待执行明细（待手动执行草稿请先执行 SAP 领料）")
        for p in rows:
            final_doc = doc_no or (p["sap_pick_no"] or p["sap_doc_no"] or "MANUAL_OK")
            conn.execute(
                "UPDATE issue_permit SET status='SUCCESS', sap_doc_no=?, updated_at=? WHERE permit_no=?",
                (final_doc, ts, p["permit_no"]),
            )
            conn.execute(
                "UPDATE issue_audit_trail SET exec_status='SUCCESS', sap_doc_no=? WHERE permit_no IN (?, ?) AND sap_code=? AND storage_loc=? AND exec_status NOT IN ('SUCCESS', 'CANCELLED')",
                (final_doc, p["permit_no"], batch_id, p["sap_code"], p["storage_loc"]),
            )
            conn.execute(
                "UPDATE sap_rpa_queue SET status='SUCCESS', sap_doc_no=?, finished_at=?, updated_at=? WHERE permit_no=? OR batch_id=?",
                (final_doc, ts, ts, p["permit_no"], batch_id),
            )
            resv = conn.execute(
                "SELECT * FROM project_reservation WHERE project_code=? AND sap_code=? AND storage_loc=?",
                (p["project_code"], p["sap_code"], p["storage_loc"]),
            ).fetchone()
            if resv and float(resv["remaining_qty"]) > 0:
                deduct = min(float(resv["remaining_qty"]), float(p["req_qty"]))
                new_cons = round(float(resv["consumed_qty"]) + deduct, 4)
                new_rem = max(0.0, round(float(resv["target_qty"]) - new_cons, 4))
                new_arr = max(0.0, round(float(resv["arrived_locked_qty"] or 0) - deduct, 4))
                new_arr = min(new_arr, new_rem)
                conn.execute(
                    "UPDATE project_reservation SET consumed_qty=?, remaining_qty=?, arrived_locked_qty=?, updated_by=?, updated_at=? WHERE id=?",
                    (new_cons, new_rem, new_arr, user["real_name"], ts, resv["id"]),
                )
                conn.execute(
                    "INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (p["project_code"], p["sap_code"], p["storage_loc"], "领料核减", float(resv["remaining_qty"]), new_rem, f"流程单整单核销:{batch_id}/{p['permit_no']}", user["real_name"], ts),
                )
            updated += 1
        _record_admin_audit(
            conn, user, "PERMIT_BATCH_CONFIRM_ISSUED", batch_id, batch_id,
            f"整单手动核销 {updated} 条明细（凭证号={doc_no or '默认'}）",
        )
    return {"ok": True, "count": updated}


@app.post("/api/permits/batch/{batch_id}/cancel")
def cancel_batch_permits(
    batch_id: str,
    user: dict = Depends(get_current_user),
):
    """整单取消流程单（释放该流程单下所有未核销子单的冻结配额）"""
    ts = now_str()
    cancelled = 0
    is_designer = str(user.get("role") or "").upper() == "DESIGNER"
    with db_write() as conn:
        if is_designer:
            any_rows = conn.execute(
                "SELECT applicant_id FROM issue_permit WHERE rpa_batch_id=?",
                (batch_id,),
            ).fetchall()
            if any_rows and any(int(p["applicant_id"] or 0) != int(user["id"]) for p in any_rows):
                raise HTTPException(status_code=403, detail="仅可查看或操作本人提交的领料单")
        rows = conn.execute(
            "SELECT * FROM issue_permit WHERE rpa_batch_id=? AND status NOT IN ('SUCCESS', 'CANCELLED', 'EXPIRED')",
            (batch_id,),
        ).fetchall()
        if not rows:
            raise HTTPException(status_code=400, detail="该流程单下无可取消的明细")
        if user["role"] not in ("ENGINEER_ADMIN", "ADMIN") and any(int(p["applicant_id"] or 0) != int(user["id"]) for p in rows):
            detail_msg = "仅可查看或操作本人提交的领料单" if is_designer else "仅管理员或申请人本人可取消该流程单"
            raise HTTPException(status_code=403, detail=detail_msg)
        if any((p["sap_pick_no"] or "").strip() for p in rows):
            raise HTTPException(status_code=400, detail="该流程单已在 SAP 生成真实领料单号，禁止直接取消，请先在 SAP 侧删除/冲销后再处理")
        running_q = conn.execute(
            "SELECT 1 FROM sap_rpa_queue WHERE (batch_id=? OR permit_no=?) AND status='RUNNING' LIMIT 1",
            (batch_id, batch_id),
        ).fetchone()
        if running_q or any((p["status"] or "") == "RUNNING" for p in rows):
            raise HTTPException(status_code=400, detail="该流程单正在由 SAP 助手执行中，请先停止或等待本次执行结束后再取消")
        for p in rows:
            conn.execute(
                "UPDATE issue_permit SET status='CANCELLED', updated_at=? WHERE permit_no=?",
                (ts, p["permit_no"]),
            )
            conn.execute(
                "UPDATE issue_audit_trail SET exec_status='CANCELLED' WHERE permit_no IN (?, ?) AND sap_code=? AND storage_loc=? AND exec_status NOT IN ('SUCCESS', 'CANCELLED')",
                (p["permit_no"], batch_id, p["sap_code"], p["storage_loc"]),
            )
            conn.execute(
                "UPDATE sap_rpa_queue SET status='CANCELLED', finished_at=?, updated_at=? WHERE permit_no=? OR batch_id=?",
                (ts, ts, p["permit_no"], batch_id),
            )
            cancelled += 1
        if user["role"] in ("ENGINEER_ADMIN", "ADMIN"):
            _record_admin_audit(
                conn, user, "PERMIT_BATCH_CANCEL", batch_id, batch_id,
                f"管理员整单取消流程单（共 {cancelled} 条明细）",
            )
    return {"ok": True, "count": cancelled}


@app.post("/api/permits/{permit_no}/confirm-issued")
def confirm_permit_issued(permit_no: str, req: ConfirmIssuedReq, user: dict = Depends(get_current_user)):
    """Phase 1 手动确认过账/核销（仅管理员或仓管角色可执行；终态单据禁止核销）"""
    if user["role"] not in ("ENGINEER_ADMIN", "ADMIN", "WAREHOUSE"):
        raise HTTPException(status_code=403, detail="仅物料管理员或仓管员可执行过账核销")
    ts = now_str()
    with db_write() as conn:
        p = conn.execute("SELECT * FROM issue_permit WHERE permit_no = ?", (permit_no,)).fetchone()
        if not p:
            raise HTTPException(status_code=404, detail="放行单不存在")
        if p["status"] == "SUCCESS":
            return {"ok": True, "message": "该单已核销"}
        if p["status"] in ("DRAFT", "CANCELLED", "EXPIRED"):
            raise HTTPException(status_code=400, detail="待手动执行草稿、已取消或已过期的单据无法核销")
        doc_no = req.sap_doc_no.strip() or "MANUAL_OK"
        bid = (p["rpa_batch_id"] or "").strip()
        conn.execute(
            "UPDATE issue_permit SET status='SUCCESS', sap_doc_no=?, updated_at=? WHERE permit_no=?",
            (doc_no, ts, permit_no),
        )
        cur_a = conn.execute(
            "UPDATE issue_audit_trail SET exec_status='SUCCESS', sap_doc_no=? WHERE permit_no=?",
            (doc_no, permit_no),
        )
        if cur_a.rowcount == 0 and bid:
            audit_row = conn.execute(
                "SELECT id FROM issue_audit_trail WHERE permit_no=? AND sap_code=? AND storage_loc=? AND ABS(req_qty - ?) < 1e-6 AND exec_status NOT IN ('SUCCESS', 'CANCELLED', 'EXPIRED') ORDER BY id ASC LIMIT 1",
                (bid, p["sap_code"], p["storage_loc"], float(p["req_qty"])),
            ).fetchone()
            if audit_row:
                conn.execute(
                    "UPDATE issue_audit_trail SET exec_status='SUCCESS', sap_doc_no=? WHERE id=?",
                    (doc_no, audit_row["id"]),
                )
        conn.execute(
            "UPDATE sap_rpa_queue SET status='SUCCESS', sap_doc_no=?, finished_at=?, updated_at=? WHERE permit_no=?",
            (doc_no, ts, ts, permit_no),
        )
        if bid:
            rem_cnt = conn.execute(
                "SELECT COUNT(*) FROM issue_permit WHERE rpa_batch_id=? AND status NOT IN ('SUCCESS', 'CANCELLED', 'EXPIRED')",
                (bid,),
            ).fetchone()[0]
            if rem_cnt == 0:
                conn.execute(
                    "UPDATE sap_rpa_queue SET status='SUCCESS', sap_doc_no=?, finished_at=?, updated_at=? WHERE (batch_id=? OR permit_no=?) AND status NOT IN ('SUCCESS', 'CANCELLED')",
                    (doc_no, ts, ts, bid, bid),
                )
        # 若该领料归属受保护项目，实时核减该项目预留数
        resv = conn.execute(
            "SELECT * FROM project_reservation WHERE project_code=? AND sap_code=? AND storage_loc=?",
            (p["project_code"], p["sap_code"], p["storage_loc"]),
        ).fetchone()
        if resv and float(resv["remaining_qty"]) > 0:
            deduct = min(float(resv["remaining_qty"]), float(p["req_qty"]))
            new_cons = round(float(resv["consumed_qty"]) + deduct, 4)
            new_rem = max(0.0, round(float(resv["target_qty"]) - new_cons, 4))
            new_arr = max(0.0, round(float(resv["arrived_locked_qty"] or 0) - deduct, 4))
            new_arr = min(new_arr, new_rem)
            conn.execute(
                "UPDATE project_reservation SET consumed_qty=?, remaining_qty=?, arrived_locked_qty=?, updated_by=?, updated_at=? WHERE id=?",
                (new_cons, new_rem, new_arr, user["real_name"], ts, resv["id"]),
            )
            conn.execute(
                "INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (p["project_code"], p["sap_code"], p["storage_loc"], "领料核减", float(resv["remaining_qty"]), new_rem, f"放行单核销:{permit_no}", user["real_name"], ts),
            )
        _record_admin_audit(
            conn, user, "PERMIT_CONFIRM_ISSUED", permit_no, p["sap_code"],
            f"单行手动核销（凭证号={doc_no}，数量={p['req_qty']}）",
        )
    return {"ok": True}


@app.post("/api/permits/{permit_no}/cancel")
def cancel_permit(permit_no: str, user: dict = Depends(get_current_user)):
    ts = now_str()
    with db_write() as conn:
        p = conn.execute("SELECT * FROM issue_permit WHERE permit_no = ?", (permit_no,)).fetchone()
        if not p:
            raise HTTPException(status_code=404, detail="放行单不存在")
        if user["role"] not in ("ENGINEER_ADMIN", "ADMIN") and int(p["applicant_id"] or 0) != int(user["id"]):
            detail_msg = "仅可查看或操作本人提交的领料单" if str(user.get("role") or "").upper() == "DESIGNER" else "仅管理员或申请人本人可取消该放行单"
            raise HTTPException(status_code=403, detail=detail_msg)
        if p["status"] in ("SUCCESS", "CANCELLED", "EXPIRED"):
            raise HTTPException(status_code=400, detail=f"当前状态({p['status']})为终态，无法取消")
        bid = (p["rpa_batch_id"] or "").strip()
        has_batch_pick = (
            conn.execute(
                "SELECT 1 FROM issue_permit WHERE rpa_batch_id=? AND COALESCE(sap_pick_no, '') != '' LIMIT 1",
                (bid,),
            ).fetchone()
            if bid
            else None
        )
        if (p["sap_pick_no"] or "").strip() or has_batch_pick:
            raise HTTPException(status_code=400, detail="该单据或同批次已在 SAP 生成真实领料单号，禁止直接取消，请先在 SAP 侧处理")
        running_q = conn.execute(
            "SELECT 1 FROM sap_rpa_queue WHERE (permit_no=? OR (? != '' AND batch_id=?)) AND status='RUNNING' LIMIT 1",
            (permit_no, bid, bid),
        ).fetchone()
        if running_q or p["status"] == "RUNNING":
            raise HTTPException(status_code=400, detail="该单据正在由 SAP 助手执行中，暂不可取消")
        conn.execute("UPDATE issue_permit SET status='CANCELLED', updated_at=? WHERE permit_no=?", (ts, permit_no))
        cur_a = conn.execute("UPDATE issue_audit_trail SET exec_status='CANCELLED' WHERE permit_no=?", (permit_no,))
        if cur_a.rowcount == 0 and bid:
            audit_row = conn.execute(
                "SELECT id FROM issue_audit_trail WHERE permit_no=? AND sap_code=? AND storage_loc=? AND ABS(req_qty - ?) < 1e-6 AND exec_status NOT IN ('SUCCESS', 'CANCELLED', 'EXPIRED') ORDER BY id ASC LIMIT 1",
                (bid, p["sap_code"], p["storage_loc"], float(p["req_qty"])),
            ).fetchone()
            if audit_row:
                conn.execute("UPDATE issue_audit_trail SET exec_status='CANCELLED' WHERE id=?", (audit_row["id"],))
        conn.execute(
            "UPDATE sap_rpa_queue SET status='CANCELLED', finished_at=?, updated_at=? WHERE permit_no=?",
            (ts, ts, permit_no),
        )
        if bid:
            rem_cnt = conn.execute(
                "SELECT COUNT(*) FROM issue_permit WHERE rpa_batch_id=? AND status NOT IN ('SUCCESS', 'CANCELLED', 'EXPIRED')",
                (bid,),
            ).fetchone()[0]
            if rem_cnt == 0:
                has_succ = conn.execute(
                    "SELECT 1 FROM issue_permit WHERE rpa_batch_id=? AND status='SUCCESS' LIMIT 1",
                    (bid,),
                ).fetchone()
                final_q_status = "SUCCESS" if has_succ else "CANCELLED"
                conn.execute(
                    "UPDATE sap_rpa_queue SET status=?, finished_at=?, updated_at=? WHERE (batch_id=? OR permit_no=?) AND status NOT IN ('SUCCESS', 'CANCELLED')",
                    (final_q_status, ts, ts, bid, bid),
                )
    return {"ok": True}


# ==================== Borrow Requests (跨项目特批借调) ====================
class BorrowApplyReq(BaseModel):
    from_project: str
    to_project: str
    sap_code: str = ""
    code: str = ""
    storage_loc: str = "1001"
    req_qty: float
    reason: str = ""
    replenish_po_no: str = ""


@app.post("/api/borrows/apply")
def apply_borrow(req: BorrowApplyReq, user: dict = Depends(get_current_user)):
    role = str(user.get("role") or "").upper()
    perms = get_role_permissions(role)
    if not (role in ("ENGINEER_ADMIN", "ADMIN") or "borrows" in perms or ("picking" in perms and role != "WAREHOUSE")):
        raise HTTPException(status_code=403, detail="当前角色无权发起跨项目借调申请")
    _ensure_finite_qty(req.req_qty)
    if req.req_qty <= 0:
        raise HTTPException(status_code=400, detail="借调数量必须大于 0")
    from_p = req.from_project.strip().upper()
    to_p = req.to_project.strip().upper()
    if not from_p or not to_p:
        raise HTTPException(status_code=400, detail="借出项目和借入项目不能为空")
    if from_p == to_p:
        raise HTTPException(status_code=400, detail="借出项目与借入项目不能相同")
    sl = (req.storage_loc or "").strip()
    if not sl or sl.upper() == "ALL":
        raise HTTPException(status_code=400, detail="跨项目借调必须指定具体库位（不能选择全部库位 ALL）")
    raw_code = (req.sap_code or req.code or "").strip()
    if not raw_code:
        raise HTTPException(status_code=400, detail="物料编码不能为空")
    ts = now_str()
    with db_write() as conn:
        m = resolve_material_from_ai_master(conn, raw_code)
        resolved_sap = m["sap_code"] if m else raw_code
        from_resv = conn.execute(
            "SELECT remaining_qty FROM project_reservation WHERE UPPER(project_code) = UPPER(?) AND sap_code = ? AND storage_loc = ? AND remaining_qty > 0",
            (from_p, resolved_sap, sl),
        ).fetchone()
        if not from_resv or float(from_resv["remaining_qty"] or 0) <= 0:
            raise HTTPException(status_code=400, detail=f"借出项目 {from_p} 在库位 {sl} 没有该物料的有效剩余预留，无法发起借调")
        conn.execute(
            """
            INSERT INTO borrow_request (
                from_project, to_project, sap_code, design_code, material_name, storage_loc,
                req_qty, applicant_id, applicant_name, reason, replenish_po_no, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
            """,
            (
                from_p, to_p, resolved_sap,
                m["design_code"] if m else "", m["material_name"] if m else "",
                sl, req.req_qty, user["id"], user["real_name"], req.reason, req.replenish_po_no, ts, ts,
            ),
        )
    return {"ok": True, "sap_code": resolved_sap}


@app.get("/api/borrows")
def list_borrows(status: str = "", user: dict = Depends(require_module("borrows"))):
    with db_read() as conn:
        sql = "SELECT * FROM borrow_request WHERE 1=1"
        params = []
        if status and status != "ALL":
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY id DESC LIMIT 5000"
        rows = conn.execute(sql, params).fetchall()
    return {"items": [dict(r) for r in rows]}


@app.get("/api/borrows/my-approved")
def list_my_approved_borrows(days: int = 14, user: dict = Depends(require_any_module("picking", "borrows"))):
    """供申请人（含设计人员）查看近期已获批的跨项目借调，支持一键带参新建领料单"""
    since = (datetime.now() - timedelta(days=max(1, min(90, int(days))))).strftime("%Y-%m-%d %H:%M:%S")
    with db_read() as conn:
        rows = conn.execute(
            """
            SELECT * FROM borrow_request
            WHERE applicant_id = ? AND status = 'APPROVED' AND updated_at >= ?
            ORDER BY updated_at DESC LIMIT 20
            """,
            (int(user["id"]), since),
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


class BorrowReviewReq(BaseModel):
    action: str  # APPROVE / REJECT
    approve_note: str = ""
    replenish_po_no: str = ""


@app.post("/api/borrows/{bid}/review")
def review_borrow(bid: int, req: BorrowReviewReq, admin: dict = Depends(require_admin)):
    ts = now_str()
    with db_write() as conn:
        b = conn.execute("SELECT * FROM borrow_request WHERE id = ?", (bid,)).fetchone()
        if not b or b["status"] != "PENDING":
            raise HTTPException(status_code=400, detail="借调单不存在或已处理")
        action = (req.action or "").strip().upper()
        if action not in ("APPROVE", "REJECT"):
            raise HTTPException(status_code=400, detail="非法审批动作，仅支持 APPROVE 或 REJECT")
        if action == "REJECT":
            conn.execute(
                "UPDATE borrow_request SET status='REJECTED', approver_name=?, approve_note=?, updated_at=? WHERE id=?",
                (admin["real_name"], req.approve_note, ts, bid),
            )
            _record_admin_audit(
                conn, admin, "BORROW_REJECT", bid, b["sap_code"],
                f"驳回借调 {b['from_project']}→{b['to_project']} 数量={b['req_qty']}（{req.approve_note}）",
            )
            return {"ok": True, "status": "REJECTED"}

        # APPROVE: 原子划转 —— 从 from_project 扣减预留及到货归属，并同步划拨写入 to_project（防第三项目抢占）
        resv = conn.execute(
            "SELECT * FROM project_reservation WHERE UPPER(project_code)=UPPER(?) AND sap_code=? AND storage_loc=?",
            (b["from_project"], b["sap_code"], b["storage_loc"]),
        ).fetchone()
        if not resv or float(resv["remaining_qty"] or 0) <= 0:
            raise HTTPException(status_code=400, detail=f"借出方项目 {b['from_project']} 当前已无可划转的剩余预留")

        before_q = float(resv["remaining_qty"])
        req_q = float(b["req_qty"] or 0)
        if before_q + 1e-6 < req_q:
            raise HTTPException(status_code=400, detail=f"借出方项目 {b['from_project']} 当前剩余预留仅 {before_q}，不足申请借调数量 {req_q}，请驳回或调整预留后重试")
        transfer = round(req_q, 4)
        from_arr = float(resv["arrived_locked_qty"] or 0)
        arr_transfer = round(min(from_arr, transfer), 4)

        new_from_target = max(0.0, round(float(resv["target_qty"]) - transfer, 4))
        new_from_rem = max(0.0, round(before_q - transfer, 4))
        new_from_arr = max(0.0, round(from_arr - arr_transfer, 4))
        conn.execute(
            "UPDATE project_reservation SET target_qty=?, remaining_qty=?, arrived_locked_qty=?, updated_by=?, updated_at=? WHERE id=?",
            (new_from_target, new_from_rem, new_from_arr, admin["real_name"], ts, resv["id"]),
        )
        conn.execute(
            "INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (b["from_project"], b["sap_code"], b["storage_loc"], "特批借出", before_q, new_from_rem, f"借调给{b['to_project']}({req.approve_note})", admin["real_name"], ts),
        )

        # 同步划拨给借入方 to_project（连同到货归属一并划转，审批通过即刻可领）
        to_resv = conn.execute(
            "SELECT * FROM project_reservation WHERE UPPER(project_code)=UPPER(?) AND sap_code=? AND storage_loc=?",
            (b["to_project"], b["sap_code"], b["storage_loc"]),
        ).fetchone()
        if to_resv:
            to_before = float(to_resv["remaining_qty"] or 0)
            to_new_rem = round(to_before + transfer, 4)
            to_new_target = round(float(to_resv["target_qty"] or 0) + transfer, 4)
            to_new_arr = round(float(to_resv["arrived_locked_qty"] or 0) + arr_transfer, 4)
            conn.execute(
                "UPDATE project_reservation SET target_qty=?, remaining_qty=?, arrived_locked_qty=?, updated_by=?, updated_at=? WHERE id=?",
                (to_new_target, to_new_rem, to_new_arr, admin["real_name"], ts, to_resv["id"]),
            )
        else:
            to_before = 0.0
            to_new_rem = transfer
            conn.execute(
                """INSERT INTO project_reservation
                   (project_code, sap_code, storage_loc, target_qty, consumed_qty, remaining_qty, arrived_locked_qty, lock_source, priority, remark, updated_by, updated_at)
                   VALUES (?, ?, ?, ?, 0, ?, ?, 'MANUAL', 1, ?, ?, ?)""",
                (b["to_project"], b["sap_code"], b["storage_loc"], transfer, transfer, arr_transfer, f"从{b['from_project']}特批借入", admin["real_name"], ts),
            )
        conn.execute(
            "INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (b["to_project"], b["sap_code"], b["storage_loc"], "特批借入", to_before, to_new_rem, f"从{b['from_project']}借入({req.approve_note})", admin["real_name"], ts),
        )
        conn.execute(
            "UPDATE borrow_request SET status='APPROVED', approver_name=?, approve_note=?, replenish_po_no=COALESCE(NULLIF(?,''), replenish_po_no), updated_at=? WHERE id=?",
            (admin["real_name"], req.approve_note, req.replenish_po_no, ts, bid),
        )
        _record_admin_audit(
            conn, admin, "BORROW_APPROVE", bid, b["sap_code"],
            f"批准特批借调 {b['from_project']}→{b['to_project']} 数量={transfer}（{req.approve_note}）",
        )
    return {"ok": True, "status": "APPROVED"}


# ==================== Picking & Audit & Variance ====================
def _calc_unposted_age_days(create_date_str: str) -> Optional[int]:
    s = (create_date_str or "").strip().replace(".", "-").replace("/", "-")[:10]
    if not s or len(s) < 8:
        return None
    try:
        dt = datetime.strptime(s, "%Y-%m-%d").date()
        return max(0, (datetime.now().date() - dt).days)
    except Exception:
        return None


def _query_unposted_picking_items(conn, storage_loc: str = "ALL", q: str = "", min_age_days: int = 0) -> tuple[list[dict], dict]:
    sql = """
        SELECT p.*, COALESCE(m.design_code, '') AS design_code, COALESCE(m.material_name, p.material_desc) AS master_name
        FROM sap_picking_records p
        LEFT JOIN mdm_material_map m ON p.sap_code = m.sap_code
        WHERE p.is_unposted_active = 1
    """
    params = []
    if storage_loc and storage_loc != "ALL":
        sql += " AND p.storage_loc = ?"
        params.append(storage_loc)
    if q.strip():
        like = f"%{q.strip()}%"
        sql += " AND (p.sap_code LIKE ? OR m.design_code LIKE ? OR p.pick_no LIKE ? OR p.applicant_name LIKE ? OR p.material_desc LIKE ? OR p.order_no LIKE ?)"
        params.extend([like, like, like, like, like, like])
    sql += " ORDER BY p.create_date ASC, p.pick_no ASC"
    rows = conn.execute(sql, params).fetchall()
    pdf_set = _existing_pdf_set()
    all_items = []
    for r in rows:
        d = dict(r)
        d["has_pdf"] = (d.get("pick_no") or "").strip().upper() in pdf_set
        st_v = (d.get("approval_status") or "").strip()
        pf_v = (d.get("posted_flag") or "").strip().upper()
        del_v = (d.get("deleted_flag") or "").strip().upper()
        d["can_export_pdf"] = (del_v != "X") and bool(st_v == "批准" or st_v.upper() == "APPROVED" or pf_v == "X")
        age_d = _calc_unposted_age_days(d.get("create_date") or "")
        d["age_days"] = age_d
        d["age_level"] = "critical" if (age_d is not None and age_d >= 30) else ("warn" if (age_d is not None and age_d >= 7) else "normal")
        all_items.append(d)
    summary = {
        "total": len(all_items),
        "over_7d": sum(1 for x in all_items if (x["age_days"] or 0) >= 7),
        "over_30d": sum(1 for x in all_items if (x["age_days"] or 0) >= 30),
        "total_qty": round(sum(float(x.get("pick_qty") or 0) for x in all_items), 4),
    }
    min_d = max(0, int(min_age_days or 0))
    filtered = [x for x in all_items if (x["age_days"] is not None and x["age_days"] >= min_d)] if min_d > 0 else all_items
    return filtered, summary


@app.get("/api/picking/unposted")
def list_unposted_picking(
    storage_loc: str = "ALL",
    q: str = "",
    min_age_days: int = 0,
    user: dict = Depends(require_module("unposted")),
):
    with db_read() as conn:
        items, summary = _query_unposted_picking_items(conn, storage_loc=storage_loc, q=q, min_age_days=min_age_days)
    return {"items": items, "summary": summary}


@app.get("/api/picking/unposted/export")
def export_unposted_picking_excel(
    storage_loc: str = "ALL",
    q: str = "",
    min_age_days: int = 0,
    user: dict = Depends(require_any_module("unposted", "sap-picking")),
):
    """一键导出未过账卡单催办清单 (.xlsx)，含卡单账龄与超期分层"""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from urllib.parse import quote

    with db_read() as conn:
        items, _ = _query_unposted_picking_items(conn, storage_loc=storage_loc, q=q, min_age_days=min_age_days)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "未过账卡单催办清单"
    headers = ["超期等级", "卡单天数", "SAP领料单号", "审批状态", "申请人", "申请部门", "物料编码", "SAP物料号", "物料描述", "库位", "领料数量", "生产订单", "创建日期"]
    ws.append(headers)
    h_fill = PatternFill(start_color="B91C1C", end_color="B91C1C", fill_type="solid")
    h_font = Font(color="FFFFFF", bold=True)
    for col_idx in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=col_idx)
        c.fill = h_fill
        c.font = h_font
        c.alignment = Alignment(horizontal="center", vertical="center")
    lvl_cn = {"critical": "超30天(严重)", "warn": "超7天(预警)", "normal": "7天内"}
    for it in items:
        ws.append([
            lvl_cn.get(it.get("age_level"), "7天内"),
            it.get("age_days") if it.get("age_days") is not None else "",
            _sanitize_excel_cell(it.get("pick_no") or ""),
            _sanitize_excel_cell(it.get("approval_status") or ""),
            _sanitize_excel_cell(it.get("applicant_name") or ""),
            _sanitize_excel_cell(it.get("applicant_dept") or ""),
            _sanitize_excel_cell(it.get("design_code") or ""),
            _sanitize_excel_cell(it.get("sap_code") or ""),
            _sanitize_excel_cell(it.get("master_name") or it.get("material_desc") or ""),
            _sanitize_excel_cell(it.get("storage_loc") or ""),
            float(it.get("pick_qty") or 0),
            _sanitize_excel_cell(it.get("order_no") or ""),
            _sanitize_excel_cell(it.get("create_date") or ""),
        ])
    for col_idx, width in enumerate((15, 10, 18, 12, 12, 16, 22, 18, 36, 8, 10, 14, 14), start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = width
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    tag = f"_超{min_age_days}天" if min_age_days > 0 else ""
    fname = f"SAP未过账卡单催办清单{tag}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@app.get("/api/sap-picking/records")
def list_sap_picking_records(
    posted_filter: str = "ALL",
    storage_loc: str = "ALL",
    approval_status: str = "ALL",
    q: str = "",
    limit: int = 1500,
    page: int = 1,
    page_size: int = 0,
    sort_by: str = "",
    sort_dir: str = "desc",
    col_filters: str = "",
    user: dict = Depends(require_module("sap-picking")),
):
    """查询全量 SAP 领料详情（支持服务端分页、全库排序与列筛选，无截断上限）"""
    cf = _parse_col_filters(col_filters)
    dir_sql = "ASC" if (sort_dir or "").lower() == "asc" else "DESC"
    q_clean = (q or "").strip()

    where_sql = "WHERE 1=1"
    params: list = []
    needs_mat_join = False
    pf = (posted_filter or "ALL").upper()
    if pf == "POSTED":
        where_sql += " AND p.posted_flag = 'X'"
    elif pf == "UNPOSTED":
        where_sql += " AND p.is_unposted_active = 1"
    elif pf == "NOT_POSTED_ALL":
        where_sql += " AND (p.posted_flag IS NULL OR p.posted_flag != 'X')"

    if storage_loc and storage_loc != "ALL":
        where_sql += " AND p.storage_loc = ?"
        params.append(storage_loc)
    if approval_status and approval_status != "ALL":
        where_sql += " AND p.approval_status = ?"
        params.append(approval_status)
    if q_clean:
        like = f"%{q_clean}%"
        needs_mat_join = True
        where_sql += " AND (p.sap_code LIKE ? OR m.design_code LIKE ? OR m.material_name LIKE ? OR p.pick_no LIKE ? OR p.order_no LIKE ? OR p.order_desc LIKE ? OR p.applicant_name LIKE ? OR p.material_desc LIKE ?)"
        params.extend([like] * 8)

    for col_k, vals in cf.items():
        if len(vals) == 0:
            where_sql += " AND 1=0"
            continue
        if col_k == "storage_loc":
            norm = ["" if v == "(空白)" else v for v in vals]
            ph = ",".join("?" * len(norm))
            where_sql += f" AND COALESCE(p.storage_loc, '') IN ({ph})"
            params.extend(norm)
        elif col_k == "approval_status":
            norm = ["" if v == "(空白)" else v for v in vals]
            ph = ",".join("?" * len(norm))
            where_sql += f" AND COALESCE(p.approval_status, '') IN ({ph})"
            params.extend(norm)
        elif col_k == "applicant_name":
            norm = ["" if v == "(空白)" else v for v in vals]
            ph = ",".join("?" * len(norm))
            where_sql += f" AND COALESCE(p.applicant_name, '') IN ({ph})"
            params.extend(norm)
        elif col_k == "create_date":
            norm = ["" if v == "(空白)" else v for v in vals]
            ph = ",".join("?" * len(norm))
            where_sql += f" AND COALESCE(p.create_date, '') IN ({ph})"
            params.extend(norm)
        elif col_k == "pick_no":
            norm = ["" if v == "(空白)" else v for v in vals]
            ph = ",".join("?" * len(norm))
            where_sql += f" AND COALESCE(p.pick_no, '') IN ({ph})"
            params.extend(norm)
        elif col_k == "design_code":
            needs_mat_join = True
            norm = ["" if v == "(空白)" else v for v in vals]
            ph = ",".join("?" * len(norm))
            where_sql += f" AND COALESCE(m.design_code, '') IN ({ph})"
            params.extend(norm)
        elif col_k == "posted_flag":
            parts = []
            if "已删除" in vals:
                parts.append("COALESCE(p.deleted_flag, '') = 'X'")
            if "已过账" in vals:
                parts.append("(COALESCE(p.deleted_flag, '') != 'X' AND p.posted_flag = 'X')")
            if "已关闭" in vals:
                parts.append("(COALESCE(p.deleted_flag, '') != 'X' AND COALESCE(p.posted_flag, '') != 'X' AND COALESCE(p.closed_flag, '') = 'X')")
            if "卡单" in vals:
                parts.append("(COALESCE(p.deleted_flag, '') != 'X' AND COALESCE(p.posted_flag, '') != 'X' AND p.is_unposted_active = 1)")
            if "未过账" in vals:
                parts.append("(COALESCE(p.deleted_flag, '') != 'X' AND COALESCE(p.closed_flag, '') != 'X' AND COALESCE(p.posted_flag, '') != 'X' AND p.is_unposted_active = 0)")
            if parts:
                where_sql += " AND (" + " OR ".join(parts) + ")"
            else:
                where_sql += " AND 1=0"

    sort_map = {
        "pick_no": f"p.pick_no {dir_sql}, p.id {dir_sql}",
        "design_code": f"COALESCE(m.design_code, p.sap_code) {dir_sql}, p.id DESC",
        "master_name": f"COALESCE(m.material_name, p.material_desc) {dir_sql}, p.id DESC",
        "storage_loc": f"p.storage_loc {dir_sql}, p.id DESC",
        "pick_qty": f"p.pick_qty {dir_sql}, p.id DESC",
        "posted_flag": f"CASE WHEN COALESCE(p.deleted_flag,'')='X' THEN -2 WHEN COALESCE(p.posted_flag,'')='X' THEN 2 WHEN p.is_unposted_active=1 THEN 1 WHEN COALESCE(p.closed_flag,'')='X' THEN -1 ELSE 0 END {dir_sql}, p.id DESC",
        "approval_status": f"p.approval_status {dir_sql}, p.id DESC",
        "applicant_name": f"p.applicant_name {dir_sql}, p.id DESC",
        "create_date": f"p.create_date {dir_sql}, p.id {dir_sql}",
    }
    order_sql = sort_map.get(sort_by, "p.create_date DESC, p.id DESC")

    use_paging = page_size > 0
    eff_page = max(1, page)
    eff_ps = min(max(10, page_size), 500) if use_paging else min(max(50, limit), 50000)
    facets: dict = {}

    with db_read() as conn:
        def _load_pick_stats():
            if storage_loc and storage_loc != "ALL":
                t_all = conn.execute("SELECT COUNT(*) AS c FROM sap_picking_records WHERE storage_loc = ?", (storage_loc,)).fetchone()["c"]
                p_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_picking_records WHERE storage_loc = ? AND posted_flag = 'X'", (storage_loc,)).fetchone()["c"]
                u_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_picking_records WHERE storage_loc = ? AND is_unposted_active = 1", (storage_loc,)).fetchone()["c"]
            else:
                t_all = conn.execute("SELECT COUNT(*) AS c FROM sap_picking_records").fetchone()["c"]
                p_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_picking_records WHERE posted_flag = 'X'").fetchone()["c"]
                u_cnt = conn.execute("SELECT COUNT(*) AS c FROM sap_picking_records WHERE is_unposted_active = 1").fetchone()["c"]
            return t_all, p_cnt, u_cnt

        total_all, posted_cnt, unposted_cnt = _get_snapshot_cached(
            conn, ("sap_picking_stats", storage_loc or "ALL"), _load_pick_stats, ttl_sec=30.0
        )

        if needs_mat_join:
            matched_cnt = conn.execute(
                f"SELECT COUNT(*) AS c FROM sap_picking_records p LEFT JOIN mdm_material_map m ON p.sap_code = m.sap_code {where_sql}",
                params,
            ).fetchone()["c"]
        else:
            matched_cnt = conn.execute(
                f"SELECT COUNT(*) AS c FROM sap_picking_records p {where_sql}",
                params,
            ).fetchone()["c"]

        base_select = f"""
            SELECT p.*, COALESCE(m.design_code, '') AS design_code, COALESCE(m.material_name, p.material_desc) AS master_name
            FROM sap_picking_records p
            LEFT JOIN mdm_material_map m ON p.sap_code = m.sap_code
            {where_sql}
            ORDER BY {order_sql}
        """
        if use_paging:
            total_pages = max(1, (matched_cnt + eff_ps - 1) // eff_ps)
            if eff_page > total_pages:
                eff_page = total_pages
            offset = (eff_page - 1) * eff_ps
            rows = conn.execute(base_select + " LIMIT ? OFFSET ?", params + [eff_ps, offset]).fetchall()
            def _load_pick_facets():
                loc_scope_where = "WHERE 1=1"
                loc_scope_params: list = []
                if storage_loc and storage_loc != "ALL":
                    loc_scope_where += " AND storage_loc = ?"
                    loc_scope_params.append(storage_loc)
                return {
                    "storage_loc": [
                        [r["v"], int(r["c"])]
                        for r in conn.execute(
                            "SELECT COALESCE(NULLIF(storage_loc, ''), '(空白)') AS v, COUNT(*) AS c FROM sap_picking_records GROUP BY v ORDER BY c DESC, v ASC"
                        ).fetchall()
                    ],
                    "posted_flag": [
                        [r["v"], int(r["c"])]
                        for r in conn.execute(
                            f"SELECT CASE WHEN COALESCE(deleted_flag,'')='X' THEN '已删除' WHEN posted_flag='X' THEN '已过账' WHEN COALESCE(closed_flag,'')='X' THEN '已关闭' WHEN is_unposted_active=1 THEN '卡单' ELSE '未过账' END AS v, COUNT(*) AS c FROM sap_picking_records {loc_scope_where} GROUP BY v ORDER BY c DESC",
                            loc_scope_params,
                        ).fetchall()
                    ],
                    "approval_status": [
                        [r["v"], int(r["c"])]
                        for r in conn.execute(
                            f"SELECT COALESCE(NULLIF(approval_status, ''), '(空白)') AS v, COUNT(*) AS c FROM sap_picking_records {loc_scope_where} GROUP BY v ORDER BY c DESC, v ASC",
                            loc_scope_params,
                        ).fetchall()
                    ],
                    "applicant_name": [
                        [r["v"], int(r["c"])]
                        for r in conn.execute(
                            f"SELECT COALESCE(NULLIF(applicant_name, ''), '(空白)') AS v, COUNT(*) AS c FROM sap_picking_records {loc_scope_where} GROUP BY v ORDER BY c DESC, v ASC LIMIT 150",
                            loc_scope_params,
                        ).fetchall()
                    ],
                    "create_date": [
                        [r["v"], int(r["c"])]
                        for r in conn.execute(
                            f"SELECT COALESCE(NULLIF(create_date, ''), '(空白)') AS v, COUNT(*) AS c FROM sap_picking_records {loc_scope_where} GROUP BY v ORDER BY v DESC LIMIT 150",
                            loc_scope_params,
                        ).fetchall()
                    ],
                }
            facets = _get_snapshot_cached(
                conn, ("sap_picking_facets", storage_loc or "ALL"), _load_pick_facets, ttl_sec=30.0
            )
        else:
            rows = conn.execute(base_select + " LIMIT ?", params + [eff_ps]).fetchall()

    pdf_set = _existing_pdf_set()
    items = []
    for r in rows:
        d = dict(r)
        d["has_pdf"] = (d.get("pick_no") or "").strip().upper() in pdf_set
        st_v = (d.get("approval_status") or "").strip()
        pf_v = (d.get("posted_flag") or "").strip().upper()
        del_v = (d.get("deleted_flag") or "").strip().upper()
        d["can_export_pdf"] = (del_v != "X") and bool(st_v == "批准" or st_v.upper() == "APPROVED" or pf_v == "X")
        items.append(d)
    resp = {
        "stats": {
            "total_all": total_all,
            "posted_cnt": posted_cnt,
            "unposted_cnt": unposted_cnt,
            "matched_cnt": matched_cnt,
        },
        "total": matched_cnt,
        "items": items,
    }
    if use_paging:
        resp["page"] = eff_page
        resp["page_size"] = eff_ps
        resp["facets"] = facets
    return resp


@app.get("/api/audit/trails")
def list_audit_trails(
    project_code: str = "",
    q: str = "",
    limit: int = 2000,
    page: int = 1,
    page_size: int = 0,
    sort_by: str = "",
    sort_dir: str = "desc",
    col_filters: str = "",
    user: dict = Depends(require_module("audit")),
):
    cf = _parse_col_filters(col_filters)
    dir_sql = "ASC" if (sort_dir or "").lower() == "asc" else "DESC"
    where_sql = "WHERE 1=1"
    params: list = []
    if project_code and project_code != "ALL":
        where_sql += " AND project_code = ?"
        params.append(project_code)
    if q.strip():
        like = f"%{q.strip()}%"
        where_sql += " AND (permit_no LIKE ? OR sap_code LIKE ? OR design_code LIKE ? OR material_name LIKE ? OR project_code LIKE ? OR applicant_name LIKE ? OR sap_doc_no LIKE ?)"
        params.extend([like] * 7)
    for col_k, vals in cf.items():
        if len(vals) == 0:
            where_sql += " AND 1=0"
            continue
        if col_k in ("project_code", "applicant_name", "storage_loc", "exec_status", "permit_no", "design_code"):
            norm = ["" if v == "(空白)" else v for v in vals]
            ph = ",".join("?" * len(norm))
            where_sql += f" AND COALESCE({col_k}, '') IN ({ph})"
            params.extend(norm)
        elif col_k == "had_unposted_warning":
            has_yes = "有卡单" in vals
            has_no = "正常" in vals
            if has_yes and not has_no:
                where_sql += " AND COALESCE(had_unposted_warning, 0) != 0"
            elif has_no and not has_yes:
                where_sql += " AND COALESCE(had_unposted_warning, 0) = 0"
            elif not has_yes and not has_no:
                where_sql += " AND 1=0"

    sort_map = {
        "permit_no": f"permit_no {dir_sql}, id DESC",
        "project_code": f"project_code {dir_sql}, id DESC",
        "applicant_name": f"applicant_name {dir_sql}, id DESC",
        "design_code": f"design_code {dir_sql}, id DESC",
        "material_name": f"material_name {dir_sql}, id DESC",
        "req_qty": f"req_qty {dir_sql}, id DESC",
        "snap_sap_qty": f"snap_sap_qty {dir_sql}, id DESC",
        "had_unposted_warning": f"COALESCE(had_unposted_warning, 0) {dir_sql}, id DESC",
        "exec_status": f"exec_status {dir_sql}, id DESC",
        "sap_doc_no": f"sap_doc_no {dir_sql}, id DESC",
    }
    order_sql = sort_map.get(sort_by, "id DESC")
    use_paging = page_size > 0
    eff_page = max(1, page)
    eff_ps = min(max(10, page_size), 500) if use_paging else min(max(10, limit), 20000)

    with db_read() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS c FROM issue_audit_trail {where_sql}", params).fetchone()["c"]
        if use_paging:
            total_pages = max(1, (total + eff_ps - 1) // eff_ps)
            if eff_page > total_pages:
                eff_page = total_pages
            offset = (eff_page - 1) * eff_ps
            rows = conn.execute(
                f"SELECT * FROM issue_audit_trail {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                params + [eff_ps, offset],
            ).fetchall()
            facets = {
                "project_code": [[r["v"], int(r["c"])] for r in conn.execute("SELECT COALESCE(NULLIF(project_code,''), '(空白)') AS v, COUNT(*) AS c FROM issue_audit_trail GROUP BY v ORDER BY c DESC").fetchall()],
                "applicant_name": [[r["v"], int(r["c"])] for r in conn.execute("SELECT COALESCE(NULLIF(applicant_name,''), '(空白)') AS v, COUNT(*) AS c FROM issue_audit_trail GROUP BY v ORDER BY c DESC LIMIT 100").fetchall()],
                "exec_status": [[r["v"], int(r["c"])] for r in conn.execute("SELECT COALESCE(NULLIF(exec_status,''), '(空白)') AS v, COUNT(*) AS c FROM issue_audit_trail GROUP BY v ORDER BY c DESC").fetchall()],
                "had_unposted_warning": [[r["v"], int(r["c"])] for r in conn.execute("SELECT CASE WHEN COALESCE(had_unposted_warning, 0) != 0 THEN '有卡单' ELSE '正常' END AS v, COUNT(*) AS c FROM issue_audit_trail GROUP BY v ORDER BY c DESC").fetchall()],
            }
            return {"items": [dict(r) for r in rows], "total": total, "page": eff_page, "page_size": eff_ps, "facets": facets}
        rows = conn.execute(
            f"SELECT * FROM issue_audit_trail {where_sql} ORDER BY {order_sql} LIMIT ?",
            params + [eff_ps],
        ).fetchall()
    return {"items": [dict(r) for r in rows], "total": total}


@app.get("/api/alerts/variance")
def list_variance_alerts(user: dict = Depends(require_module("audit"))):
    with db_read() as conn:
        rows = conn.execute(
            """
            SELECT v.*, COALESCE(m.design_code,'') AS design_code, COALESCE(m.material_name,'') AS material_name
            FROM stock_variance_alert v
            LEFT JOIN mdm_material_map m ON v.sap_code = m.sap_code
            ORDER BY v.id DESC LIMIT 5000
            """
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


class ResolveAlertReq(BaseModel):
    handled_note: str = "已核查"


class BatchResolveAlertReq(BaseModel):
    ids: list[int]
    handled_note: str = "已批量核查销警"


@app.post("/api/alerts/variance/batch-resolve")
def batch_resolve_variance_alerts(req: BatchResolveAlertReq, admin: dict = Depends(require_admin)):
    clean_ids = sorted({int(x) for x in (req.ids or []) if int(x) > 0})
    if not clean_ids:
        raise HTTPException(status_code=400, detail="请至少选择一条未处理预警")
    note = (req.handled_note or "").strip() or "已批量核查销警"
    ph = ",".join("?" * len(clean_ids))
    with db_write() as conn:
        cur = conn.execute(
            f"UPDATE stock_variance_alert SET alert_status='RESOLVED', handled_note=? WHERE id IN ({ph}) AND alert_status='OPEN'",
            [note] + clean_ids,
        )
        _record_admin_audit(
            conn, admin, "VARIANCE_BATCH_RESOLVE", clean_ids[:50], "",
            f"批量核查销警 {cur.rowcount} 条（说明={note}）",
        )
    return {"ok": True, "resolved_count": cur.rowcount}


@app.post("/api/alerts/variance/{aid}/resolve")
def resolve_variance_alert(aid: int, req: ResolveAlertReq, admin: dict = Depends(require_admin)):
    with db_write() as conn:
        cur = conn.execute("UPDATE stock_variance_alert SET alert_status='RESOLVED', handled_note=? WHERE id=?", (req.handled_note, aid))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="库存异常预警记录不存在")
        _record_admin_audit(conn, admin, "VARIANCE_RESOLVE", aid, "", f"核查销警（说明={req.handled_note}）")
    return {"ok": True}


# ==================== Data Sync & Backup ====================
@app.post("/api/data/scan-inbox")
def trigger_scan_inbox(force: bool = False, admin: dict = Depends(require_admin)):
    perform_hot_backup("pre_sync")
    results = scan_inbox_once(force=force)
    return {"ok": True, "results": results}


class ScanSourceReq(BaseModel):
    source_type: str = "material_summary"  # material_summary | purchase_list
    force: bool = True


def _inspect_watch_dir(raw_dir: str, fallback: str) -> dict:
    """只读检查指定监控目录是否存在及其中的最新 Excel 文件（不创建目录）"""
    val = (raw_dir or "").strip() or fallback
    d = Path(val)
    if not d.is_absolute():
        d = BASE_DIR / d
    info = {
        "raw": val,
        "resolved": str(d),
        "exists": False,
        "excel_count": 0,
        "latest_file": "",
    }
    try:
        if d.exists() and d.is_dir():
            info["exists"] = True
            excels = sorted(
                [f for f in d.iterdir() if f.is_file() and f.suffix.lower() in (".xlsx", ".xls") and not f.name.startswith("~$")],
                key=lambda f: f.stat().st_mtime,
                reverse=True,
            )
            info["excel_count"] = len(excels)
            if excels:
                info["latest_file"] = excels[0].name
    except Exception:
        pass
    return info


@app.get("/api/data/browse-dirs")
def browse_server_dirs(path: str = "", admin: dict = Depends(require_admin)):
    """供管理员在前端浏览内网服务器本机盘符、文件夹及共享目录，便于指定监控文件夹"""
    raw = (path or "").strip().strip('"').strip("'")
    if not raw:
        drives = []
        if os.name == "nt":
            import string
            for letter in string.ascii_uppercase:
                root = f"{letter}:\\"
                try:
                    if os.path.exists(root):
                        drives.append({"name": f"本地磁盘 ({letter}:)", "path": root})
                except Exception:
                    pass
        else:
            drives.append({"name": "/", "path": "/"})
        shortcuts = [
            {"name": "系统默认：物料汇总收件箱", "path": str((BASE_DIR / "data" / "inbox" / "material_summary").resolve())},
            {"name": "系统默认：采购清单收件箱", "path": str((BASE_DIR / "data" / "inbox" / "purchase_list").resolve())},
            {"name": "项目根目录", "path": str(BASE_DIR.resolve())},
        ]
        return {
            "ok": True,
            "is_root": True,
            "current": "",
            "parent": "",
            "dirs": drives,
            "shortcuts": shortcuts,
            "excel_files": [],
            "excel_count": 0,
        }

    p = Path(raw)
    if not p.is_absolute():
        p = BASE_DIR / p
    try:
        if not p.exists() or not p.is_dir():
            raise HTTPException(status_code=400, detail=f"目录不存在或无法访问：{p}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"无法访问目录 {p}：{e}")

    dirs = []
    excels = []
    try:
        for entry in p.iterdir():
            try:
                if entry.is_dir():
                    if entry.name.startswith("$") or entry.name in ("System Volume Information",):
                        continue
                    dirs.append({"name": entry.name, "path": str(entry)})
                elif entry.is_file() and entry.suffix.lower() in (".xlsx", ".xls") and not entry.name.startswith("~$"):
                    st = entry.stat()
                    excels.append({
                        "name": entry.name,
                        "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                        "ts": st.st_mtime,
                    })
            except Exception:
                continue
    except PermissionError:
        raise HTTPException(status_code=403, detail=f"没有权限读取目录：{p}")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"读取目录失败：{e}")

    dirs.sort(key=lambda x: x["name"].lower())
    excels.sort(key=lambda x: x["ts"], reverse=True)
    parent_p = p.parent
    parent_str = "" if str(parent_p) == str(p) else str(parent_p)
    return {
        "ok": True,
        "is_root": False,
        "current": str(p),
        "parent": parent_str,
        "dirs": dirs[:250],
        "shortcuts": [],
        "excel_files": [{"name": x["name"], "mtime": x["mtime"]} for x in excels[:20]],
        "excel_count": len(excels),
    }


@app.post("/api/data/scan-source")
def trigger_scan_source(req: ScanSourceReq, admin: dict = Depends(require_admin)):
    if req.source_type not in ("material_summary", "purchase_list"):
        raise HTTPException(status_code=400, detail="source_type 仅支持 material_summary 或 purchase_list")
    perform_hot_backup("pre_sync")
    results = scan_source_dir(req.source_type, force=req.force)
    if req.source_type == "material_summary":
        try:
            from .services.approval_sync import sync_approval_from_picking_records
            sync_res = sync_approval_from_picking_records()
            results.append({"source": "approval_sync", "result": sync_res})
        except Exception as e:
            results.append({"source": "approval_sync", "error": str(e)})
    return {"ok": True, "source_type": req.source_type, "results": results}


@app.post("/api/data/upload")
def upload_excel_data(
    file: UploadFile = File(...),
    source_type: str = Query(default="auto"),
    force_override: bool = Query(default=False),
    admin: dict = Depends(require_admin),
):
    cfg = load_config()
    if source_type == "material_summary":
        target_dir = resolve_watch_dir(cfg.get("material_summary_dir", ""), "data/inbox/material_summary")
    elif source_type == "purchase_list":
        target_dir = resolve_watch_dir(cfg.get("purchase_list_dir", ""), "data/inbox/purchase_list")
    else:
        target_dir = resolve_watch_dir(cfg.get("inbox_dir", ""), "data/inbox")
    raw_name = _validate_upload_filename(file.filename)
    if not raw_name or Path(raw_name).suffix.lower() not in (".xlsx", ".xlsm", ".xls"):
        raise HTTPException(status_code=400, detail="仅允许上传合法的 Excel 文件（.xlsx/.xlsm/.xls）")
    target = _safe_resolve_under(target_dir, target_dir / raw_name)
    content = file.file.read()
    target.write_bytes(content)
    perform_hot_backup("pre_upload")
    try:
        # force=True 仅跳过 MD5 重复检查；绝不自动绕过残缺表熔断（需人工显式传 force_override=True）
        if source_type == "material_summary":
            res = import_material_summary_workbook(target, force=True, bypass_circuit_breaker=force_override)
        elif source_type == "purchase_list":
            res = import_purchase_list_workbook(target, force=True, bypass_circuit_breaker=force_override)
        else:
            res = detect_and_import_excel(target, force=True, bypass_circuit_breaker=force_override)
    except HTTPException:
        raise
    except ValueError as ve:
        try:
            if target.exists():
                target.unlink()
        except Exception:
            pass
        msg = str(ve)
        if "熔断拦截" in msg:
            raise HTTPException(status_code=400, detail=msg)
        raise HTTPException(status_code=400, detail=_EXCEL_PARSE_ERROR_MSG)
    except (zipfile.BadZipFile, OSError, KeyError, Exception):
        try:
            if target.exists():
                target.unlink()
        except Exception:
            pass
        raise HTTPException(status_code=400, detail=_EXCEL_PARSE_ERROR_MSG)
    # 手动上传《物料数据汇总》成功后同步触发审批与过账回写，保持与定时扫描一致
    if source_type in ("material_summary", "auto") and isinstance(res, dict) and not res.get("error"):
        try:
            from .services.approval_sync import sync_approval_from_picking_records
            res["approval_sync"] = sync_approval_from_picking_records()
        except Exception as e:
            logger.warning("手动上传后触发审批状态回写异常: %s", e)
    return {"ok": True, "source_type": source_type, "result": res}


@app.get("/api/data/logs")
def ingest_logs(user: dict = Depends(require_module("sync"))):
    cfg = load_config()
    with db_read() as conn:
        rows = conn.execute("SELECT * FROM file_ingest_log ORDER BY id DESC LIMIT 500").fetchall()
        data_health = _compute_data_health(conn, cfg)
    return {"items": [dict(r) for r in rows], "data_health": data_health}


@app.get("/api/data/missing-mdm/export")
def export_missing_mdm_excel(user: dict = Depends(require_module("sync"))):
    """导出缺失 mdm_material_map 主数据映射的 SAP 编码清单 (.xlsx)：含领料记录与库存快照双 Sheet"""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    with db_read() as conn:
        rows = conn.execute(
            """
            SELECT s.sap_code,
                   MAX(COALESCE(s.material_desc, '')) AS material_desc,
                   COUNT(*) AS record_cnt,
                   MAX(COALESCE(s.storage_loc, '')) AS storage_loc,
                   MAX(COALESCE(s.pick_no, '')) AS latest_pick_no,
                   MAX(COALESCE(s.create_date, '')) AS latest_create_date
            FROM sap_picking_records s
            LEFT JOIN mdm_material_map m ON m.sap_code = s.sap_code
            WHERE m.sap_code IS NULL AND COALESCE(s.sap_code, '') != ''
            GROUP BY s.sap_code
            ORDER BY record_cnt DESC, s.sap_code ASC
            """
        ).fetchall()
        stock_rows = conn.execute(
            """
            SELECT s.sap_code,
                   MAX(COALESCE(s.design_code, '')) AS design_code,
                   GROUP_CONCAT(DISTINCT s.storage_loc) AS storage_locs,
                   ROUND(SUM(s.sap_qty), 4) AS total_qty,
                   MAX(COALESCE(s.unit, '')) AS unit,
                   MAX(COALESCE(s.synced_at, '')) AS synced_at
            FROM sap_stock_snapshot s
            LEFT JOIN mdm_material_map m ON m.sap_code = s.sap_code
            WHERE m.sap_code IS NULL AND COALESCE(s.sap_code, '') != ''
            GROUP BY s.sap_code
            ORDER BY total_qty DESC, s.sap_code ASC
            """
        ).fetchall()

    wb = openpyxl.Workbook()
    h_fill = PatternFill(start_color="1D4ED8", end_color="1D4ED8", fill_type="solid")
    h_font = Font(color="FFFFFF", bold=True)

    ws_stk = wb.active
    ws_stk.title = "库存缺主数据映射清单"
    stk_headers = ["SAP物料编码", "库存快照图号", "分布库位", "当前库存合计", "单位", "最近同步时间"]
    ws_stk.append(stk_headers)
    for col_idx in range(1, len(stk_headers) + 1):
        cell = ws_stk.cell(row=1, column=col_idx)
        cell.fill = h_fill
        cell.font = h_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for r in stock_rows:
        ws_stk.append([
            _sanitize_excel_cell(r["sap_code"] or ""),
            _sanitize_excel_cell(r["design_code"] or ""),
            _sanitize_excel_cell(r["storage_locs"] or ""),
            float(r["total_qty"] or 0),
            _sanitize_excel_cell(r["unit"] or ""),
            _sanitize_excel_cell(r["synced_at"] or ""),
        ])
    for col_idx, width in enumerate((22, 24, 14, 14, 8, 20), start=1):
        ws_stk.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = width

    ws = wb.create_sheet(title="领料缺主数据映射清单")
    headers = ["SAP物料编码", "SAP领料描述", "出现领料行数", "库位", "最近关联领料单号", "最近领料日期"]
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = h_fill
        cell.font = h_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for r in rows:
        ws.append([
            _sanitize_excel_cell(r["sap_code"] or ""),
            _sanitize_excel_cell(r["material_desc"] or ""),
            int(r["record_cnt"] or 0),
            _sanitize_excel_cell(r["storage_loc"] or ""),
            _sanitize_excel_cell(r["latest_pick_no"] or ""),
            _sanitize_excel_cell(r["latest_create_date"] or ""),
        ])
    for col_idx, width in enumerate((22, 42, 14, 10, 18, 16), start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = width
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = f"缺失MDM主数据映射清单_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    enc_name = quote(fname)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{enc_name}"},
    )


@app.post("/api/backup/run")
def run_backup(admin: dict = Depends(require_admin)):
    res = perform_hot_backup("manual")
    with db_write() as conn:
        _record_admin_audit(
            conn, admin, "BACKUP_MANUAL", res.get("name", ""), "",
            f"手动热备份 size={res.get('size_kb')}KB quick_check={res.get('quick_check')} secondary={res.get('secondary_synced')}",
        )
    return {"ok": True, "backup": res}


@app.get("/api/backup/list")
def get_backups(admin: dict = Depends(require_admin)):
    cfg = load_config()
    cfg["has_rpa_poll_pwd"] = bool(cfg.get("rpa_poll_sap_password_enc"))
    safe_cfg = {k: v for k, v in cfg.items() if k != "rpa_poll_sap_password_enc"}
    return {"items": list_backups(), "config": safe_cfg}


@app.get("/api/config")
def get_app_config(user: dict = Depends(get_current_user)):
    cfg = load_config()
    with db_read() as conn:
        sap_defaults, picking_projects, reserved_projects = _build_sap_defaults_and_reserved(conn, cfg)
    is_admin = user.get("role") in ("ENGINEER_ADMIN", "ADMIN")
    if is_admin:
        cfg["rpa_sync_key"] = _ensure_rpa_sync_key()
        cfg["has_rpa_poll_pwd"] = bool(cfg.get("rpa_poll_sap_password_enc"))
        safe_cfg = {k: v for k, v in cfg.items() if k != "rpa_poll_sap_password_enc"}
        return {
            "config": safe_cfg,
            "sap_defaults": sap_defaults,
            "projects": picking_projects,
            "reserved_projects": reserved_projects,
        }
    public_keys = (
        "default_storage_loc", "default_plant", "plants",
        "picking_projects", "picking_orders",
        "default_movement_type", "editable_movement_types", "allow_edit_movement_type",
        "rpa_enabled", "rpa_tcode", "rpa_poll_interval_min",
        "sync_enabled", "sync_schedule_mode", "sync_window_start", "sync_window_end",
        "sync_daily_times", "sync_interval_minutes", "permit_expire_hours",
    )
    safe_cfg = {k: cfg.get(k) for k in public_keys if k in cfg}
    return {
        "config": safe_cfg,
        "sap_defaults": sap_defaults,
        "projects": picking_projects,
        "reserved_projects": reserved_projects,
    }


class UpdateConfigReq(BaseModel):
    secondary_backup_dir: Optional[str] = None
    default_storage_loc: Optional[str] = None
    folder_scan_interval_sec: Optional[int] = None
    backup_keep_days: Optional[int] = None
    material_summary_dir: Optional[str] = None
    purchase_list_dir: Optional[str] = None
    sync_enabled: Optional[bool] = None
    auto_lock_po_arrival: Optional[bool] = None
    sync_interval_minutes: Optional[int] = None
    sync_schedule_mode: Optional[str] = None
    sync_window_start: Optional[str] = None
    sync_window_end: Optional[str] = None
    sync_daily_times: Optional[list[str]] = None
    default_plant: Optional[str] = None
    plants: Optional[list[str]] = None
    picking_projects: Optional[list[str]] = None
    picking_orders: Optional[list[dict]] = None
    rpa_enabled: Optional[bool] = None
    rpa_guided_teach: Optional[bool] = None
    rpa_tcode: Optional[str] = None
    rpa_sap_system: Optional[str] = None
    rpa_poll_interval_min: Optional[int] = None
    rpa_poll_sap_username: Optional[str] = None
    rpa_poll_sap_password: Optional[str] = None
    rpa_step_archive: Optional[bool] = None
    sync_stale_alert_hours: Optional[int] = None


@app.put("/api/config")
def update_app_config(req: UpdateConfigReq, admin: dict = Depends(require_admin)):
    cfg = load_config()
    if req.secondary_backup_dir is not None:
        cfg["secondary_backup_dir"] = req.secondary_backup_dir.strip()
    if req.default_storage_loc is not None:
        cfg["default_storage_loc"] = req.default_storage_loc.strip()
    if req.folder_scan_interval_sec is not None:
        if int(req.folder_scan_interval_sec) < 10:
            raise HTTPException(status_code=400, detail="folder_scan_interval_sec 不能小于 10 秒")
        cfg["folder_scan_interval_sec"] = int(req.folder_scan_interval_sec)
    if req.backup_keep_days is not None:
        if int(req.backup_keep_days) < 3:
            raise HTTPException(status_code=400, detail="backup_keep_days 不能小于 3 天")
        cfg["backup_keep_days"] = int(req.backup_keep_days)
    if req.material_summary_dir is not None:
        cfg["material_summary_dir"] = req.material_summary_dir.strip().strip('"').strip("'") or "data/inbox/material_summary"
    if req.purchase_list_dir is not None:
        cfg["purchase_list_dir"] = req.purchase_list_dir.strip().strip('"').strip("'") or "data/inbox/purchase_list"
    if req.sync_enabled is not None:
        cfg["sync_enabled"] = bool(req.sync_enabled)
    if req.auto_lock_po_arrival is not None:
        cfg["auto_lock_po_arrival"] = bool(req.auto_lock_po_arrival)
    if req.rpa_step_archive is not None:
        cfg["rpa_step_archive"] = bool(req.rpa_step_archive)
    if req.sync_stale_alert_hours is not None:
        cfg["sync_stale_alert_hours"] = max(1, min(720, int(req.sync_stale_alert_hours)))
    if req.sync_interval_minutes is not None:
        mins = int(req.sync_interval_minutes)
        if mins < 1:
            raise HTTPException(status_code=400, detail="sync_interval_minutes 不能小于 1 分钟")
        cfg["sync_interval_minutes"] = mins
        cfg["folder_scan_interval_sec"] = mins * 60
    if req.sync_schedule_mode is not None:
        mode_val = req.sync_schedule_mode.strip()
        if mode_val not in ("daily_times", "window_interval", "daily_window"):
            raise HTTPException(status_code=400, detail="sync_schedule_mode 仅支持 daily_times 或 window_interval")
        cfg["sync_schedule_mode"] = mode_val
    if req.sync_window_start is not None:
        ws = req.sync_window_start.strip()
        if not _HHMM_RE.fullmatch(ws):
            raise HTTPException(status_code=400, detail="sync_window_start 必须为 HH:MM 格式")
        cfg["sync_window_start"] = ws
    if req.sync_window_end is not None:
        we = req.sync_window_end.strip()
        if not _HHMM_RE.fullmatch(we):
            raise HTTPException(status_code=400, detail="sync_window_end 必须为 HH:MM 格式")
        cfg["sync_window_end"] = we
    if req.sync_daily_times is not None:
        cleaned_times = []
        for t in req.sync_daily_times:
            tv = (t or "").strip()
            if not _HHMM_RE.fullmatch(tv):
                raise HTTPException(status_code=400, detail=f"sync_daily_times 存在非法时间格式：{t}")
            cleaned_times.append(tv)
        cfg["sync_daily_times"] = cleaned_times
    if req.default_plant is not None:
        cfg["default_plant"] = req.default_plant.strip() or "3300"
    if req.plants is not None:
        plants_clean = list(dict.fromkeys(x.strip() for x in req.plants if x and x.strip()))
        for pl in plants_clean:
            if len(pl) > 32:
                raise HTTPException(status_code=400, detail=f"工厂编码长度不能超过 32 个字符：{pl[:20]}...")
        new_plants = plants_clean or ["3300"]
        old_plants = [str(x).strip() for x in (cfg.get("plants") or []) if str(x).strip()]
        removed_plants = [pl for pl in old_plants if pl not in new_plants]
        if removed_plants:
            with db_read() as conn:
                for rp in removed_plants:
                    used_cnt = conn.execute(
                        "SELECT COUNT(*) AS c FROM issue_permit WHERE plant = ? AND status NOT IN ('SUCCESS', 'CANCELLED', 'EXPIRED', 'FAILED')",
                        (rp,),
                    ).fetchone()["c"]
                    if int(used_cnt or 0) > 0:
                        raise HTTPException(status_code=400, detail=f"工厂 {rp} 仍有 {used_cnt} 条未终态领料单引用，无法移除")
        cfg["plants"] = new_plants
        if cfg.get("default_plant") not in cfg["plants"]:
            cfg["default_plant"] = cfg["plants"][0]
    if req.picking_projects is not None:
        projs_clean = list(dict.fromkeys(x.strip() for x in req.picking_projects if x and x.strip()))
        for pj in projs_clean:
            if len(pj) > 32:
                raise HTTPException(status_code=400, detail=f"项目编码长度不能超过 32 个字符：{pj[:20]}...")
        old_projs = [str(x).strip() for x in (cfg.get("picking_projects") or []) if str(x).strip()]
        removed_projs = [pj for pj in old_projs if pj not in projs_clean]
        if removed_projs:
            with db_read() as conn:
                for rp in removed_projs:
                    resv_cnt = conn.execute(
                        "SELECT COUNT(*) AS c FROM project_reservation WHERE project_code = ? AND remaining_qty > 0",
                        (rp,),
                    ).fetchone()["c"]
                    if int(resv_cnt or 0) > 0:
                        raise HTTPException(status_code=400, detail=f"项目 {rp} 在项目预留池中仍有 {resv_cnt} 条有效预留，无法移除")
                    permit_cnt = conn.execute(
                        "SELECT COUNT(*) AS c FROM issue_permit WHERE project_code = ? AND status NOT IN ('SUCCESS', 'CANCELLED', 'EXPIRED', 'FAILED')",
                        (rp,),
                    ).fetchone()["c"]
                    if int(permit_cnt or 0) > 0:
                        raise HTTPException(status_code=400, detail=f"项目 {rp} 仍有 {permit_cnt} 条未终态领料单引用，无法移除")
        cfg["picking_projects"] = projs_clean
    if req.picking_orders is not None:
        cfg["picking_orders"] = [
            {
                "order_no": clean_str(x.get("order_no")),
                "desc": clean_str(x.get("desc")),
                "project_code": clean_str(x.get("project_code")),
            }
            for x in req.picking_orders
            if clean_str(x.get("order_no"))
        ]
    if req.rpa_enabled is not None:
        cfg["rpa_enabled"] = bool(req.rpa_enabled)
    if req.rpa_guided_teach is not None:
        cfg["rpa_guided_teach"] = bool(req.rpa_guided_teach)
    if req.rpa_tcode is not None:
        cfg["rpa_tcode"] = req.rpa_tcode.strip() or "ZMMD001"
    if req.rpa_sap_system is not None:
        cfg["rpa_sap_system"] = req.rpa_sap_system.strip() or default_sap_system()
    if req.rpa_poll_interval_min is not None:
        if int(req.rpa_poll_interval_min) < 2:
            raise HTTPException(status_code=400, detail="rpa_poll_interval_min 不能小于 2 分钟")
        cfg["rpa_poll_interval_min"] = int(req.rpa_poll_interval_min)
    if req.rpa_poll_sap_username is not None:
        cfg["rpa_poll_sap_username"] = req.rpa_poll_sap_username.strip()
    if req.rpa_poll_sap_password:
        cfg["rpa_poll_sap_password_enc"] = encrypt_sap_password(req.rpa_poll_sap_password)
    cfg["has_rpa_poll_pwd"] = bool(cfg.get("rpa_poll_sap_password_enc"))
    save_config(cfg)
    changed_keys = sorted(
        k for k, v in req.model_dump(exclude_none=True).items()
        if k != "rpa_poll_sap_password" or bool(v)
    )
    if changed_keys:
        with db_write() as conn:
            _record_admin_audit(
                conn, admin, "CONFIG_UPDATE", "", ",".join(changed_keys),
                f"更新系统配置项：{', '.join(changed_keys)}",
            )
    dir_check = {}
    if req.material_summary_dir is not None:
        dir_check["material_summary_dir"] = _inspect_watch_dir(cfg.get("material_summary_dir", ""), "data/inbox/material_summary")
    if req.purchase_list_dir is not None:
        dir_check["purchase_list_dir"] = _inspect_watch_dir(cfg.get("purchase_list_dir", ""), "data/inbox/purchase_list")
    safe_cfg = {k: v for k, v in cfg.items() if k != "rpa_poll_sap_password_enc"}
    return {"ok": True, "config": safe_cfg, "dir_check": dir_check}


@app.get("/api/backup/export-excel")
def download_full_excel(user: dict = Depends(require_module("backup"))):
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = BASE_DIR / "data" / "backups" / f"PMCS_全量台账_{ts}.xlsx"
    fname = out.name
    export_full_ledger_excel(out)
    try:
        data = out.read_bytes()
    finally:
        try:
            out.unlink(missing_ok=True)
        except Exception:
            pass
    from urllib.parse import quote
    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


# ==================== General PDF Print Approval & Traceability Center (文件打印申请与审批 · 支持一单多 PDF) ====================
_PRINT_REQ_DESIGNER_MAX_FILES = 10
_PRINT_REQ_DESIGNER_MAX_MB = 20
_PRINT_REQ_DESIGNER_MAX_PAGES = 50
_PRINT_REQ_ADMIN_MAX_FILES = 20
_PRINT_REQ_ADMIN_MAX_MB = 50
_PRINT_REQ_ADMIN_MAX_PAGES = 200
_PRINT_REQ_MAX_COPIES = 5


def _get_print_requests_dir() -> Path:
    d = _db_mod.DB_PATH.parent / "print_requests"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _count_pdf_pages(raw: bytes) -> int:
    """
    纯标准库 PDF 页数解析（兼容常规 PDF 及 PDF 1.5+ FlateDecode 对象流 /ObjStm）：
    1. 优先提取 /Type /Pages 字典中的最大 /Count N（PDF 规范中根节点 /Count 即总页数）；
    2. 同时扫描 FlateDecode 压缩流内的对象流；
    3. 兜底统计 /Type /Page（非 /Pages）出现次数；若仍无法识别（加密等）返回 0 表示未知。
    """
    import zlib

    pages_counts: list[int] = []
    leaf_pages = 0

    re_pages_dict = re.compile(rb"<<(?:(?!(?:<<|>>)).)*?/Type\s*/Pages\b(?:(?!(?:<<|>>)).)*?>>", re.S)
    re_count = re.compile(rb"/Count\s+(\d+)\b")
    re_leaf = re.compile(rb"/Type\s*/Page\b(?!s)")

    def _scan_blob(blob: bytes) -> None:
        nonlocal leaf_pages
        for m in re_pages_dict.finditer(blob):
            cm = re_count.search(m.group(0))
            if cm:
                try:
                    v = int(cm.group(1))
                    if 0 < v < 100000:
                        pages_counts.append(v)
                except Exception:
                    pass
        leaf_pages += len(re_leaf.findall(blob))

    _scan_blob(raw)
    if pages_counts:
        return max(pages_counts)

    re_stream = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.S)
    scanned_streams = 0
    for sm in re_stream.finditer(raw):
        if scanned_streams >= 80:
            break
        chunk = sm.group(1)
        if len(chunk) > 2 * 1024 * 1024:
            continue
        if len(chunk) < 6 or chunk[0] != 0x78:
            continue
        scanned_streams += 1
        try:
            decomp = zlib.decompress(chunk)
        except Exception:
            continue
        if b"/Page" in decomp:
            _scan_blob(decomp)
            if pages_counts:
                return max(pages_counts)

    return max(pages_counts) if pages_counts else leaf_pages


def _next_print_request_no(conn) -> str:
    day = datetime.now().strftime("%Y%m%d")
    prefix = f"PRT{day}"
    row = conn.execute(
        "SELECT request_no FROM print_request WHERE request_no LIKE ? ORDER BY request_no DESC LIMIT 1",
        (f"{prefix}%",),
    ).fetchone()
    seq = 1
    if row and row["request_no"]:
        tail = str(row["request_no"])[len(prefix):]
        if tail.isdigit():
            seq = int(tail) + 1
    return f"{prefix}{seq:04d}"


def _enqueue_print_request_job(job_key: str, copies: int, actor: str, label: str = "") -> dict:
    """将已审批通过的 PDF 附件入队至远端物理打印机直打队列（复用 skzb39 现有打印通道，按入队顺序出纸）"""
    ts = now_str()
    now_ts = time.time()
    n_copies = max(1, min(_PRINT_REQ_MAX_COPIES, int(copies or 1)))
    with _PAPER_PRINT_LOCK:
        cur = _PAPER_PRINT_JOBS.get(job_key)
        if cur and cur.get("status") in ("QUEUED", "RUNNING"):
            cur_age = now_ts - float(cur.get("updated_ts") or cur.get("requested_ts") or 0)
            if cur_age < 180.0:
                return dict(cur)
        job = {
            "pick_no": job_key,
            "plant": "3300",
            "copies": n_copies,
            "need_fetch_pdf": False,
            "is_print_request": True,
            "status": "QUEUED",
            "printer_name": "",
            "message": f"已下发{label}至内网实体打印机（{n_copies} 份），预计 3~5 秒出纸...",
            "error": "",
            "requested_by": actor,
            "requested_at": ts,
            "requested_ts": now_ts,
            "updated_at": ts,
            "updated_ts": now_ts,
        }
        _PAPER_PRINT_JOBS[job_key] = job
        return dict(job)


def _sync_parent_print_status_from_files(conn, request_no: str, ts: str, prn: str = "", actor_name: str = "") -> None:
    """根据子表 print_request_file 的最新状态自动汇总父单 print_request 的 print_status / print_count / 错误摘要"""
    frows = conn.execute(
        "SELECT * FROM print_request_file WHERE request_no = ? ORDER BY file_seq ASC",
        (request_no,),
    ).fetchall()
    if not frows:
        return
    statuses = [str(f["print_status"] or "NONE").upper() for f in frows]
    counts = [int(f["print_count"] or 0) for f in frows]
    min_cnt = min(counts) if counts else 0

    if any(s == "RUNNING" for s in statuses):
        agg_st = "RUNNING"
    elif any(s == "QUEUED" for s in statuses):
        agg_st = "QUEUED"
    elif any(s == "FAILED" for s in statuses):
        agg_st = "FAILED"
    elif all(s == "PRINTED" for s in statuses) and min_cnt > 0:
        agg_st = "PRINTED"
    elif any(c > 0 for c in counts):
        agg_st = "PARTIAL"
    else:
        agg_st = "NONE"

    err_parts = [
        f"#{f['file_seq']} {f['file_name']}: {f['last_print_error']}"
        for f in frows
        if str(f["print_status"] or "").upper() == "FAILED" and (f["last_print_error"] or "").strip()
    ]
    agg_err = "；".join(err_parts[:3])
    last_prn = prn or next((str(f["last_printer"]) for f in reversed(frows) if f["last_printer"]), "")
    last_by = actor_name or next((str(f["last_printed_by"]) for f in reversed(frows) if f["last_printed_by"]), "")
    last_at = max((str(f["last_printed_at"] or "") for f in frows), default="")

    conn.execute(
        """
        UPDATE print_request
        SET print_status = ?, print_count = ?,
            last_printer = COALESCE(NULLIF(?, ''), last_printer),
            last_printed_by = COALESCE(NULLIF(?, ''), last_printed_by),
            last_printed_at = COALESCE(NULLIF(?, ''), last_printed_at),
            last_print_error = ?, updated_at = ?
        WHERE request_no = ?
        """,
        (agg_st, min_cnt, last_prn, last_by, last_at, agg_err, ts, request_no),
    )


def _get_request_files_in_conn(conn, request_no: str) -> list[dict]:
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM print_request_file WHERE request_no = ? ORDER BY file_seq ASC",
            (request_no,),
        ).fetchall()
    ]
    if rows:
        return rows
    # 兜底兼容：若极端情况下父单存在而无子表行，构造只读视图
    pr = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (request_no,)).fetchone()
    if not pr:
        return []
    return [{
        "id": 0,
        "request_no": pr["request_no"],
        "file_seq": 1,
        "job_key": pr["request_no"],
        "file_name": pr["file_name"],
        "pdf_path": pr["pdf_path"],
        "file_size": pr["file_size"],
        "page_count": pr["page_count"],
        "copies": pr["copies"],
        "print_status": pr["print_status"],
        "print_count": pr["print_count"],
        "last_printer": pr["last_printer"],
        "last_printed_by": pr["last_printed_by"],
        "last_printed_at": pr["last_printed_at"],
        "last_print_error": pr["last_print_error"],
    }]


def _is_print_admin(user: dict) -> bool:
    return str(user.get("role") or "").upper() in ("ENGINEER_ADMIN", "ADMIN")


@app.get("/api/print-requests")
def list_print_requests(
    status: str = "ALL",
    project_code: str = "",
    q: str = "",
    user: dict = Depends(require_module("print-center")),
):
    admin_flag = _is_print_admin(user)
    st_u = (status or "ALL").strip().upper()
    proj_u = (project_code or "").strip().upper()
    kw = (q or "").strip()

    with db_read() as conn:
        sql = "SELECT * FROM print_request WHERE 1=1"
        params: list = []
        if not admin_flag:
            sql += " AND applicant_id = ?"
            params.append(int(user["id"]))
        if st_u and st_u != "ALL":
            sql += " AND status = ?"
            params.append(st_u)
        if proj_u and proj_u != "ALL":
            sql += " AND UPPER(project_code) = ?"
            params.append(proj_u)
        if kw:
            like = f"%{kw}%"
            sql += (
                " AND (request_no LIKE ? OR title LIKE ? OR file_name LIKE ? OR applicant_name LIKE ? "
                "OR purpose LIKE ? OR project_code LIKE ? "
                "OR EXISTS (SELECT 1 FROM print_request_file pf WHERE pf.request_no = print_request.request_no AND pf.file_name LIKE ?))"
            )
            params.extend([like, like, like, like, like, like, like])
        sql += " ORDER BY CASE WHEN status='PENDING' THEN 0 ELSE 1 END ASC, id DESC LIMIT 1000"
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        pending_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM print_request WHERE status = 'PENDING'"
                + ("" if admin_flag else " AND applicant_id = ?"),
                () if admin_flag else (int(user["id"]),),
            ).fetchone()[0]
            or 0
        )

        req_nos = [r["request_no"] for r in rows]
        files_map: dict[str, list[dict]] = {}
        for i in range(0, len(req_nos), 400):
            chunk = req_nos[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            for pf in conn.execute(
                f"SELECT * FROM print_request_file WHERE request_no IN ({ph}) ORDER BY request_no ASC, file_seq ASC",
                chunk,
            ).fetchall():
                files_map.setdefault(pf["request_no"], []).append(dict(pf))

    # 合并内存中的实时打印进度与逐份完成统计
    with _PAPER_PRINT_LOCK:
        for r in rows:
            flist = files_map.get(r["request_no"]) or []
            r["file_count"] = max(1, len(flist) if flist else int(r.get("file_count") or 1))
            r["files"] = flist
            done_files = 0
            failed_files = 0
            busy_files = 0
            for f in flist:
                job = _PAPER_PRINT_JOBS.get(f["job_key"])
                if job and job.get("status") in ("QUEUED", "RUNNING"):
                    f["print_status"] = job["status"]
                    busy_files += 1
                fst = str(f.get("print_status") or "NONE").upper()
                if fst == "PRINTED" or int(f.get("print_count") or 0) > 0:
                    done_files += 1
                if fst == "FAILED":
                    failed_files += 1
            r["printed_files"] = done_files
            r["failed_files"] = failed_files
            if busy_files > 0:
                r["print_status"] = "RUNNING" if any(f.get("print_status") == "RUNNING" for f in flist) else "QUEUED"
                r["live_message"] = f"正在按顺序出纸（已完成 {done_files}/{len(flist)} 份）"
            else:
                # 兼容旧单无子表时的内存态
                job_p = _PAPER_PRINT_JOBS.get(r["request_no"])
                if job_p and job_p.get("status") in ("QUEUED", "RUNNING"):
                    r["print_status"] = job_p["status"]
                    r["live_message"] = job_p.get("message") or ""

    return {
        "items": rows,
        "pending_count": pending_cnt,
        "robot_online": _is_remote_robot_online(),
        "limits": {
            "max_files": _PRINT_REQ_ADMIN_MAX_FILES if admin_flag else _PRINT_REQ_DESIGNER_MAX_FILES,
            "max_mb": _PRINT_REQ_ADMIN_MAX_MB if admin_flag else _PRINT_REQ_DESIGNER_MAX_MB,
            "max_pages": _PRINT_REQ_ADMIN_MAX_PAGES if admin_flag else _PRINT_REQ_DESIGNER_MAX_PAGES,
            "max_copies": _PRINT_REQ_MAX_COPIES,
        },
    }


@app.post("/api/print-requests")
def create_print_request(
    files: Optional[list[UploadFile]] = File(default=None),
    file: Optional[UploadFile] = File(default=None),
    title: str = Form(default=""),
    project_code: str = Form(default=""),
    copies: int = Form(default=1),
    copies_json: str = Form(default=""),
    purpose: str = Form(default=""),
    user: dict = Depends(require_module("print-center")),
):
    admin_flag = _is_print_admin(user)
    max_files = _PRINT_REQ_ADMIN_MAX_FILES if admin_flag else _PRINT_REQ_DESIGNER_MAX_FILES
    max_mb = _PRINT_REQ_ADMIN_MAX_MB if admin_flag else _PRINT_REQ_DESIGNER_MAX_MB
    max_pages = _PRINT_REQ_ADMIN_MAX_PAGES if admin_flag else _PRINT_REQ_DESIGNER_MAX_PAGES

    upload_list: list[UploadFile] = []
    if isinstance(files, (list, tuple)):
        upload_list.extend(x for x in files if x is not None)
    if file is not None and hasattr(file, "file"):
        upload_list.append(file)
    if not upload_list:
        raise HTTPException(status_code=400, detail="请至少上传一个 PDF 文件")
    if len(upload_list) > max_files:
        hint = "文件数量过多，请联系管理员协助处理或分批提交" if not admin_flag else "请分批提交"
        raise HTTPException(status_code=400, detail=f"单次申请最多上传 {max_files} 个 PDF（当前 {len(upload_list)} 个）。{hint}")

    copies_int = int(copies) if isinstance(copies, (int, float, str)) else 1
    if copies_int < 1 or copies_int > _PRINT_REQ_MAX_COPIES:
        raise HTTPException(status_code=400, detail=f"单次打印份数必须在 1 ~ {_PRINT_REQ_MAX_COPIES} 份之间")

    per_file_copies: list[int] = []
    cj_str = copies_json.strip() if isinstance(copies_json, str) else ""
    if cj_str:
        try:
            parsed_c = json.loads(cj_str)
            if not isinstance(parsed_c, list) or len(parsed_c) != len(upload_list):
                raise ValueError("长度不匹配")
            for idx_c, cv in enumerate(parsed_c, 1):
                ci = int(cv)
                if ci < 1 or ci > _PRINT_REQ_MAX_COPIES:
                    raise HTTPException(status_code=400, detail=f"第 {idx_c} 个文件的打印份数必须在 1 ~ {_PRINT_REQ_MAX_COPIES} 份之间")
                per_file_copies.append(ci)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=400, detail="逐文件份数参数格式无效")
    else:
        per_file_copies = [copies_int] * len(upload_list)

    # 原子校验全部 PDF，全部通过后再落盘与入库
    prepared: list[dict] = []
    total_size = 0
    total_pages = 0
    for idx_f, uf in enumerate(upload_list, 1):
        orig_name = (uf.filename or f"document_{idx_f}.pdf").strip()
        if not orig_name.lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail=f"第 {idx_f} 个文件「{orig_name}」不是 PDF 格式（仅支持 .pdf）")
        raw = uf.file.read()
        if not raw or not raw.lstrip().startswith(b"%PDF-"):
            raise HTTPException(status_code=400, detail=f"第 {idx_f} 个文件「{orig_name}」不是有效的 PDF 文档（文件头校验失败）")
        fsize = len(raw)
        if fsize > max_mb * 1024 * 1024:
            hint = "超大文件请联系物料管理员协助提交或拆分后上传" if not admin_flag else "文件过大，请拆分后上传"
            raise HTTPException(
                status_code=400,
                detail=f"第 {idx_f} 个文件「{orig_name}」大小为 {fsize / (1024 * 1024):.1f} MB，超出单文件上限（≤ {max_mb} MB）。{hint}",
            )
        pcnt = _count_pdf_pages(raw)
        total_size += fsize
        total_pages += pcnt

        store_bytes = raw
        if len(store_bytes) < 1024:
            pad_len = 1024 - len(store_bytes) + 16
            store_bytes = store_bytes + b"\n% " + (b" " * pad_len) + b"\n"

        prepared.append({
            "seq": idx_f,
            "orig_name": orig_name[:180],
            "file_size": fsize,
            "page_count": pcnt,
            "copies": per_file_copies[idx_f - 1],
            "store_bytes": store_bytes,
        })

    if total_pages > max_pages:
        hint = "超大页数文档请联系物料管理员协助处理或分拆提交" if not admin_flag else "总页数超限，请分拆后上传"
        raise HTTPException(
            status_code=400,
            detail=f"本次上传 {len(prepared)} 个 PDF 合计 {total_pages} 页，超出整单上限（≤ {max_pages} 页）。{hint}",
        )

    first_name = prepared[0]["orig_name"]
    default_title = Path(first_name).stem[:64] + (f" 等 {len(prepared)} 个文件" if len(prepared) > 1 else "")
    clean_title = (title or "").strip()[:80] or default_title
    clean_proj = (project_code or "").strip().upper()[:40]
    clean_purpose = (purpose or "").strip()[:300]
    ts = now_str()
    actor_name = str(user.get("real_name") or user.get("username") or "")

    with db_write() as conn:
        req_no = _next_print_request_no(conn)
        out_dir = _get_print_requests_dir()

        first_rel = ""
        for pf in prepared:
            jk = f"{req_no}_F{pf['seq']:02d}"
            out_file = _safe_resolve_under(out_dir, out_dir / f"{jk}.pdf")
            out_file.write_bytes(pf["store_bytes"])
            rel_path = f"print_requests/{jk}.pdf"
            if pf["seq"] == 1:
                first_rel = rel_path
            conn.execute(
                """
                INSERT INTO print_request_file (
                    request_no, file_seq, job_key, file_name, pdf_path, file_size, page_count, copies,
                    print_status, print_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'NONE', 0, ?, ?)
                """,
                (
                    req_no,
                    pf["seq"],
                    jk,
                    pf["orig_name"],
                    rel_path,
                    pf["file_size"],
                    pf["page_count"],
                    pf["copies"],
                    ts,
                    ts,
                ),
            )

        summary_fname = first_name if len(prepared) == 1 else f"{first_name} 等 {len(prepared)} 个 PDF"
        summary_copies = prepared[0]["copies"] if len({x["copies"] for x in prepared}) == 1 else max(x["copies"] for x in prepared)
        conn.execute(
            """
            INSERT INTO print_request (
                request_no, title, project_code, file_name, pdf_path, file_size, page_count, copies, purpose,
                applicant_id, applicant_name, applicant_dept, status, print_status, file_count, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 'NONE', ?, ?, ?)
            """,
            (
                req_no,
                clean_title,
                clean_proj,
                summary_fname[:180],
                first_rel,
                total_size,
                total_pages,
                summary_copies,
                clean_purpose,
                int(user["id"]),
                actor_name,
                str(user.get("dept") or ""),
                len(prepared),
                ts,
                ts,
            ),
        )
        files_brief = "、".join(
            f"《{x['orig_name']}》({x['page_count'] or '?'}页×{x['copies']}份)" for x in prepared[:5]
        ) + (f" 等共 {len(prepared)} 个文件" if len(prepared) > 5 else "")
        conn.execute(
            """
            INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
            VALUES (?, '提交申请', ?, ?, ?, ?)
            """,
            (
                req_no,
                int(user["id"]),
                actor_name,
                f"上传 {len(prepared)} 个 PDF（合计 {total_pages} 页 / {total_size / 1024:.1f} KB）：{files_brief}"
                + (f"；用途：{clean_purpose}" if clean_purpose else ""),
                ts,
            ),
        )

    return {
        "ok": True,
        "request_no": req_no,
        "file_count": len(prepared),
        "page_count": total_pages,
        "file_size": total_size,
        "message": f"打印申请 {req_no} 已提交（共 {len(prepared)} 个 PDF · 合计 {total_pages} 页），等待管理员审核通过后即可出纸",
    }


@app.get("/api/print-requests/{request_no}")
def get_print_request_detail(request_no: str, user: dict = Depends(require_module("print-center"))):
    safe_no = _sanitize_pick_no(request_no)
    with db_read() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        if not _is_print_admin(user) and int(row["applicant_id"]) != int(user["id"]):
            raise HTTPException(status_code=403, detail="无权查看他人的文件打印申请")
        files = _get_request_files_in_conn(conn, safe_no)
        logs = [
            dict(x)
            for x in conn.execute(
                "SELECT * FROM print_request_log WHERE request_no = ? ORDER BY id DESC LIMIT 150",
                (safe_no,),
            ).fetchall()
        ]
    item = dict(row)
    item["file_count"] = max(1, len(files))
    with _PAPER_PRINT_LOCK:
        for f in files:
            job = _PAPER_PRINT_JOBS.get(f["job_key"])
            if job and job.get("status") in ("QUEUED", "RUNNING"):
                f["print_status"] = job["status"]
                f["live_message"] = job.get("message") or ""
        if any(f.get("print_status") in ("QUEUED", "RUNNING") for f in files):
            item["print_status"] = "RUNNING" if any(f.get("print_status") == "RUNNING" for f in files) else "QUEUED"
    return {
        "item": item,
        "files": files,
        "logs": logs,
        "robot_online": _is_remote_robot_online(),
    }


@app.get("/api/print-requests/{request_no}/pdf")
def preview_print_request_pdf(
    request_no: str,
    file_id: Optional[int] = Query(default=None),
    download: bool = False,
    user: dict = Depends(require_module("print-center")),
):
    safe_no = _sanitize_pick_no(request_no)
    with db_read() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        if not _is_print_admin(user) and int(row["applicant_id"]) != int(user["id"]):
            raise HTTPException(status_code=403, detail="无权查看他人的打印文件")
        fid_val = int(file_id) if isinstance(file_id, int) else None
        if fid_val is not None and fid_val > 0:
            pf = conn.execute(
                "SELECT * FROM print_request_file WHERE request_no = ? AND id = ?",
                (safe_no, fid_val),
            ).fetchone()
            if not pf:
                raise HTTPException(status_code=404, detail="指定的 PDF 附件不存在")
            rel_path = pf["pdf_path"]
            fname = pf["file_name"] or f"{pf['job_key']}.pdf"
            dl_ascii = f"{pf['job_key']}.pdf"
        else:
            pf0 = conn.execute(
                "SELECT * FROM print_request_file WHERE request_no = ? ORDER BY file_seq ASC LIMIT 1",
                (safe_no,),
            ).fetchone()
            rel_path = pf0["pdf_path"] if pf0 else row["pdf_path"]
            fname = (pf0["file_name"] if pf0 else row["file_name"]) or f"{safe_no}.pdf"
            dl_ascii = f"{safe_no}.pdf"

    base_dir = _get_print_requests_dir()
    pdf_file = _safe_resolve_under(base_dir, _db_mod.DB_PATH.parent / rel_path)
    if not pdf_file.exists():
        raise HTTPException(status_code=404, detail="归档 PDF 文件不存在")
    disp_mode = "attachment" if download else "inline"
    return FileResponse(
        str(pdf_file),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"{disp_mode}; filename={dl_ascii}; filename*=UTF-8''{quote(fname)}"
        },
    )


class PrintRequestReviewReq(BaseModel):
    decision: str  # "APPROVE" | "REJECT"
    approve_note: str = ""
    print_now: bool = False


@app.post("/api/print-requests/{request_no}/review")
def review_print_request(
    request_no: str,
    req: PrintRequestReviewReq,
    admin: dict = Depends(require_admin),
):
    safe_no = _sanitize_pick_no(request_no)
    dec = (req.decision or "").strip().upper()
    if dec not in ("APPROVE", "REJECT"):
        raise HTTPException(status_code=400, detail="审批决定仅支持 APPROVE（通过）或 REJECT（驳回）")
    note = (req.approve_note or "").strip()[:300]
    if dec == "REJECT" and not note:
        raise HTTPException(status_code=400, detail="驳回打印申请时请填写驳回原因")

    ts = now_str()
    actor = str(admin.get("real_name") or admin.get("username") or "")
    print_dispatched = False
    dispatched_cnt = 0
    print_warn = ""

    with db_write() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        if row["status"] != "PENDING":
            raise HTTPException(status_code=400, detail=f"该申请单当前状态为「{row['status']}」，无法重复审批")

        files = _get_request_files_in_conn(conn, safe_no)
        new_st = "APPROVED" if dec == "APPROVE" else "REJECTED"
        conn.execute(
            """
            UPDATE print_request
            SET status = ?, approver_id = ?, approver_name = ?, approve_note = ?, approved_at = ?, updated_at = ?
            WHERE request_no = ?
            """,
            (new_st, int(admin["id"]), actor, note, ts, ts, safe_no),
        )
        conn.execute(
            """
            INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                safe_no,
                "审批通过" if dec == "APPROVE" else "审批驳回",
                int(admin["id"]),
                actor,
                note or (f"管理员整单审核通过（共 {len(files)} 个 PDF）" if dec == "APPROVE" else "管理员驳回"),
                ts,
            ),
        )
        _record_admin_audit(
            conn,
            admin,
            "PRINT_REQUEST_APPROVE" if dec == "APPROVE" else "PRINT_REQUEST_REJECT",
            safe_no,
            f"{row['applicant_name']}:{row['title']}",
            f"{'审批通过' if dec == 'APPROVE' else '审批驳回'}《{row['title']}》（{len(files)} 个文件 · 共 {row['page_count']} 页，备注={note or '无'}）",
        )

        if dec == "APPROVE" and req.print_now:
            if _is_remote_robot_online():
                for f in files:
                    _enqueue_print_request_job(
                        f["job_key"],
                        int(f["copies"] or 1),
                        actor,
                        label=f"「#{f['file_seq']} {f['file_name']}」",
                    )
                    if f.get("id"):
                        conn.execute(
                            "UPDATE print_request_file SET print_status = 'QUEUED', last_print_error = '', updated_at = ? WHERE id = ?",
                            (ts, f["id"]),
                        )
                    dispatched_cnt += 1
                conn.execute(
                    "UPDATE print_request SET print_status = 'QUEUED', last_print_error = '', updated_at = ? WHERE request_no = ?",
                    (ts, safe_no),
                )
                conn.execute(
                    """
                    INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
                    VALUES (?, '下发打印', ?, ?, ?, ?)
                    """,
                    (safe_no, int(admin["id"]), actor, f"审批通过并顺次下发全部 {dispatched_cnt} 个 PDF 至实体打印机", ts),
                )
                print_dispatched = True
            else:
                print_warn = "已审批通过，但连接实体打印机的打印助手当前未在线；助手上线后点击「打印纸质单」即可出纸。"

    if dec == "REJECT":
        msg = f"已驳回打印申请 {safe_no}"
    elif print_dispatched:
        msg = f"已批准 {safe_no} 并按顺序下发全部 {dispatched_cnt} 个 PDF 至内网实体打印机"
    elif print_warn:
        msg = print_warn
    else:
        msg = f"已批准打印申请 {safe_no}（共 {len(files)} 个 PDF），申请人或管理员可随时点击「打印」出纸"

    return {
        "ok": True,
        "request_no": safe_no,
        "status": "APPROVED" if dec == "APPROVE" else "REJECTED",
        "print_dispatched": print_dispatched,
        "dispatched_count": dispatched_cnt,
        "message": msg,
    }


@app.post("/api/print-requests/{request_no}/print")
def trigger_print_request_paper(
    request_no: str,
    file_id: Optional[int] = Query(default=None),
    user: dict = Depends(require_module("print-center")),
):
    """
    方案 A（支持一单多附件顺次出纸 + 单附件失败重试/管理员补打）：
    - 仅审批通过（APPROVED）后允许打印；
    - 设计师本人：允许打印尚未出纸的附件（若多文件中个别卡纸失败，重按打印仅重试未出纸文件，不重复打已成功的）；全部出纸后需联系管理员补打；
    - 管理员：支持整单打印/补打，也支持指定 file_id 单份补打，全量写入留痕与审计日志。
    """
    safe_no = _sanitize_pick_no(request_no)
    admin_flag = _is_print_admin(user)
    actor = str(user.get("real_name") or user.get("username") or "")
    ts = now_str()

    with db_read() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        all_files = _get_request_files_in_conn(conn, safe_no)

    if not admin_flag and int(row["applicant_id"]) != int(user["id"]):
        raise HTTPException(status_code=403, detail="无权打印他人的文件申请单")
    if row["status"] != "APPROVED":
        raise HTTPException(status_code=400, detail="仅管理员审批通过（已批准）的文件允许打印")

    fid_val = int(file_id) if isinstance(file_id, int) else None
    if fid_val is not None and fid_val > 0:
        target_files = [f for f in all_files if int(f.get("id") or 0) == fid_val]
        if not target_files:
            raise HTTPException(status_code=404, detail="指定的 PDF 附件不存在")
    else:
        target_files = list(all_files)

    if not admin_flag:
        # 设计师仅允许打印 print_count == 0 的附件（防已成功文件重复出纸浪费）
        pending_for_designer = [f for f in target_files if int(f.get("print_count") or 0) == 0]
        if not pending_for_designer:
            raise HTTPException(
                status_code=400,
                detail="该申请单下的文件均已完成首次打印，为防重复浪费纸张，如需补打（如卡纸/缺纸）请联系管理员补打",
            )
        target_files = pending_for_designer

    if not _is_remote_robot_online():
        raise HTTPException(
            status_code=400,
            detail="连接实体打印机的「SAP 自动领料助手」当前未在线，请先启动该电脑上的助手后再试",
        )

    base_dir = _get_print_requests_dir()
    for f in target_files:
        pdf_file = _safe_resolve_under(base_dir, _db_mod.DB_PATH.parent / f["pdf_path"])
        if not pdf_file.exists():
            raise HTTPException(status_code=404, detail=f"归档 PDF 文件丢失（#{f['file_seq']} {f['file_name']}），无法打印")

    is_reprint = any(int(f.get("print_count") or 0) >= 1 for f in target_files)
    for f in target_files:
        _enqueue_print_request_job(
            f["job_key"],
            int(f["copies"] or 1),
            actor,
            label=f"「#{f['file_seq']} {f['file_name']}」",
        )

    with db_write() as conn:
        for f in target_files:
            if f.get("id"):
                conn.execute(
                    "UPDATE print_request_file SET print_status = 'QUEUED', last_print_error = '', updated_at = ? WHERE id = ?",
                    (ts, f["id"]),
                )
        conn.execute(
            "UPDATE print_request SET print_status = 'QUEUED', last_print_error = '', updated_at = ? WHERE request_no = ?",
            (ts, safe_no),
        )
        scope_txt = (
            f"单份附件「#{target_files[0]['file_seq']} {target_files[0]['file_name']}」（{target_files[0]['copies']} 份）"
            if len(target_files) == 1 and len(all_files) > 1
            else f"共 {len(target_files)} 个 PDF 附件"
        )
        conn.execute(
            """
            INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                safe_no,
                "管理员补打" if is_reprint else "下发打印",
                int(user["id"]),
                actor,
                f"{'管理员发起补打' if is_reprint else '按顺序下发实体打印'}：{scope_txt}",
                ts,
            ),
        )
        if admin_flag:
            _record_admin_audit(
                conn,
                user,
                "PRINT_REQUEST_REPRINT" if is_reprint else "PRINT_REQUEST_PRINT",
                safe_no,
                f"{row['applicant_name']}:{row['title']}",
                f"{'补打' if is_reprint else '打印'}《{row['title']}》：{scope_txt}",
            )

    return {
        "ok": True,
        "request_no": safe_no,
        "dispatched_count": len(target_files),
        "status": "QUEUED",
        "message": f"已按顺序下发 {len(target_files)} 个 PDF 至内网实体打印机，预计 3~5 秒开始出纸...",
    }


@app.get("/api/print-requests/{request_no}/print-status")
def get_print_request_print_status(
    request_no: str,
    user: dict = Depends(require_module("print-center")),
):
    safe_no = _sanitize_pick_no(request_no)
    with db_read() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        if not _is_print_admin(user) and int(row["applicant_id"]) != int(user["id"]):
            raise HTTPException(status_code=403, detail="无权查询该申请单打印状态")
        files = _get_request_files_in_conn(conn, safe_no)

    done_cnt = 0
    fail_cnt = 0
    busy_cnt = 0
    running_cnt = 0
    with _PAPER_PRINT_LOCK:
        for f in files:
            job = _PAPER_PRINT_JOBS.get(f["job_key"])
            if job and job.get("status") in ("QUEUED", "RUNNING"):
                f["print_status"] = job["status"]
                busy_cnt += 1
                if job["status"] == "RUNNING":
                    running_cnt += 1
            fst = str(f.get("print_status") or "NONE").upper()
            if fst == "PRINTED" or int(f.get("print_count") or 0) > 0:
                done_cnt += 1
            elif fst == "FAILED":
                fail_cnt += 1

    if running_cnt > 0:
        eff_st = "RUNNING"
    elif busy_cnt > 0:
        eff_st = "QUEUED"
    elif fail_cnt > 0:
        eff_st = "FAILED"
    elif files and done_cnt == len(files):
        eff_st = "PRINTED"
    else:
        eff_st = row["print_status"] or "NONE"

    return {
        "ok": True,
        "request_no": safe_no,
        "status": eff_st,
        "total_files": len(files),
        "printed_files": done_cnt,
        "failed_files": fail_cnt,
        "printer_name": row["last_printer"] or "",
        "message": f"已完成 {done_cnt}/{len(files)} 个 PDF 出纸" if len(files) > 1 else "",
        "error": row["last_print_error"] or "",
        "print_count": int(row["print_count"] or 0),
        "files": [
            {
                "id": f.get("id"),
                "file_seq": f.get("file_seq"),
                "file_name": f.get("file_name"),
                "print_status": f.get("print_status"),
                "print_count": int(f.get("print_count") or 0),
                "last_print_error": f.get("last_print_error") or "",
            }
            for f in files
        ],
    }


@app.post("/api/print-requests/{request_no}/cancel")
def cancel_print_request(
    request_no: str,
    user: dict = Depends(require_module("print-center")),
):
    safe_no = _sanitize_pick_no(request_no)
    admin_flag = _is_print_admin(user)
    actor = str(user.get("real_name") or user.get("username") or "")
    ts = now_str()

    with db_write() as conn:
        row = conn.execute("SELECT * FROM print_request WHERE request_no = ?", (safe_no,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="打印申请单不存在")
        if not admin_flag and int(row["applicant_id"]) != int(user["id"]):
            raise HTTPException(status_code=403, detail="仅申请人本人或管理员可撤回申请")
        if row["status"] == "CANCELLED":
            return {"ok": True, "message": "该申请已取消"}
        if not admin_flag and row["status"] != "PENDING":
            raise HTTPException(status_code=400, detail="仅待审批状态的申请支持自行撤回")
        files = _get_request_files_in_conn(conn, safe_no)
        any_printed = int(row["print_count"] or 0) > 0 or any(int(f.get("print_count") or 0) > 0 for f in files)
        if admin_flag and row["status"] == "APPROVED" and any_printed:
            raise HTTPException(status_code=400, detail="已有附件完成打印出纸的记录不可取消（保留完整追溯留痕）")
        if row["status"] == "REJECTED":
            raise HTTPException(status_code=400, detail="已驳回的申请无需取消")

        conn.execute(
            "UPDATE print_request SET status = 'CANCELLED', updated_at = ? WHERE request_no = ?",
            (ts, safe_no),
        )
        conn.execute(
            """
            INSERT INTO print_request_log (request_no, action_type, operator_id, operator_name, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (safe_no, "管理员取消" if admin_flag and int(row["applicant_id"]) != int(user["id"]) else "撤回申请", int(user["id"]), actor, "申请单已取消", ts),
        )
        if admin_flag:
            _record_admin_audit(conn, user, "PRINT_REQUEST_CANCEL", safe_no, row["title"], "取消文件打印申请")
    return {"ok": True, "message": f"已取消打印申请 {safe_no}"}

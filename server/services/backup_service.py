import copy
import json
import logging
import os
import shutil
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
import pandas as pd

from ..database import BASE_DIR, DB_PATH, WRITE_LOCK, db_read

logger = logging.getLogger("pmcs.backup")

_ENV_CFG = (os.environ.get("PMCS_CONFIG_PATH") or "").strip()
_ENV_KEY = (os.environ.get("PMCS_SECRET_KEY_PATH") or "").strip()
CONFIG_PATH = Path(_ENV_CFG) if _ENV_CFG else (BASE_DIR / "config" / "app_config.json")
SECRET_KEY_PATH = Path(_ENV_KEY) if _ENV_KEY else (BASE_DIR / "config" / "secret.key")
_CFG_LOCK = threading.Lock()
_CFG_CACHE_SIG: tuple | None = None
_CFG_CACHE_DATA: dict = {}


def load_config() -> dict:
    global _CFG_CACHE_SIG, _CFG_CACHE_DATA
    with _CFG_LOCK:
        if not CONFIG_PATH.exists():
            _CFG_CACHE_SIG = None
            _CFG_CACHE_DATA = {}
            return {}
        st = CONFIG_PATH.stat()
        sig = (str(CONFIG_PATH), st.st_mtime_ns, st.st_size)
        if _CFG_CACHE_SIG == sig:
            return copy.deepcopy(_CFG_CACHE_DATA)
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        _CFG_CACHE_SIG = sig
        _CFG_CACHE_DATA = data
        return copy.deepcopy(data)


def save_config(cfg: dict):
    global _CFG_CACHE_SIG, _CFG_CACHE_DATA
    with _CFG_LOCK:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        data = json.dumps(cfg, ensure_ascii=False, indent=2)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_PATH)
        try:
            st = CONFIG_PATH.stat()
            _CFG_CACHE_SIG = (str(CONFIG_PATH), st.st_mtime_ns, st.st_size)
            _CFG_CACHE_DATA = copy.deepcopy(cfg)
        except Exception:
            _CFG_CACHE_SIG = None
            _CFG_CACHE_DATA = {}


def perform_hot_backup(reason: str = "manual") -> dict:
    cfg = load_config()
    backup_root = BASE_DIR / cfg.get("backup_dir", "data/backups")
    backup_root.mkdir(parents=True, exist_ok=True)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    folder = backup_root / f"backup_{ts}_{reason}"
    folder.mkdir(parents=True, exist_ok=True)
    dst_db = folder / "pmcs.db"

    quick_check = "unknown"
    with WRITE_LOCK:
        src = sqlite3.connect(str(DB_PATH), timeout=30.0)
        dst = sqlite3.connect(str(dst_db))
        try:
            src.backup(dst)
            qc_row = dst.execute("PRAGMA quick_check").fetchone()
            quick_check = str(qc_row[0]) if qc_row else "unknown"
        finally:
            dst.close()
            src.close()

    if quick_check.lower() != "ok":
        logger.error("热备份完整性校验失败(%s): quick_check=%s", folder.name, quick_check)
        shutil.rmtree(folder, ignore_errors=True)
        raise RuntimeError(f"热备份数据库完整性校验失败: {quick_check}")

    # Copy config files including secret.key so disaster recovery can decrypt SAP credentials
    if CONFIG_PATH.exists():
        shutil.copy2(CONFIG_PATH, folder / "app_config.json")
    if SECRET_KEY_PATH.exists():
        shutil.copy2(SECRET_KEY_PATH, folder / "secret.key")

    secondary_synced = False
    secondary_error = ""
    sec_dir = (cfg.get("secondary_backup_dir") or "").strip()
    if sec_dir:
        try:
            sec_path = Path(sec_dir) / folder.name
            shutil.copytree(folder, sec_path, dirs_exist_ok=True)
            secondary_synced = True
        except Exception as e:
            secondary_synced = False
            secondary_error = str(e)
            logger.error("异地/双份备份同步失败 target=%s: %s", sec_dir, e)

    size_kb = round(dst_db.stat().st_size / 1024, 1) if dst_db.exists() else 0
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    meta = {
        "name": folder.name,
        "reason": reason,
        "size_kb": size_kb,
        "quick_check": quick_check,
        "secondary_synced": secondary_synced,
        "secondary_error": secondary_error,
        "created_at": created_at,
    }
    try:
        (folder / "backup_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning("写入备份元数据失败(%s): %s", folder.name, e)

    # Rolling cleanup
    keep_days = int(cfg.get("backup_keep_days", 30))
    cutoff = datetime.now() - timedelta(days=keep_days)
    for item in backup_root.iterdir():
        if item.is_dir() and item.name.startswith("backup_"):
            try:
                mtime = datetime.fromtimestamp(item.stat().st_mtime)
                if mtime < cutoff:
                    shutil.rmtree(item, ignore_errors=True)
            except Exception:
                pass

    logger.info(
        "热备份完成 name=%s reason=%s size=%.1fKB quick_check=%s secondary=%s",
        folder.name, reason, size_kb, quick_check, secondary_synced,
    )
    return {
        "name": folder.name,
        "path": str(folder),
        "size_kb": size_kb,
        "quick_check": quick_check,
        "secondary_synced": secondary_synced,
        "secondary_error": secondary_error,
        "created_at": created_at,
    }


def list_backups() -> list[dict]:
    cfg = load_config()
    backup_root = BASE_DIR / cfg.get("backup_dir", "data/backups")
    if not backup_root.exists():
        return []
    out = []
    for item in sorted(backup_root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if item.is_dir() and item.name.startswith("backup_"):
            db_f = item / "pmcs.db"
            size_kb = round(db_f.stat().st_size / 1024, 1) if db_f.exists() else 0
            meta = {}
            meta_f = item / "backup_meta.json"
            if meta_f.exists():
                try:
                    meta = json.loads(meta_f.read_text(encoding="utf-8"))
                except Exception:
                    meta = {}
            out.append({
                "name": item.name,
                "size_kb": size_kb,
                "quick_check": meta.get("quick_check", ""),
                "secondary_synced": bool(meta.get("secondary_synced", False)),
                "created_at": datetime.fromtimestamp(item.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })
    return out[:50]


_EXCEL_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_excel_cell(val):
    if isinstance(val, str) and val and val[0] in _EXCEL_FORMULA_PREFIXES:
        return "'" + val
    return val


def _sanitize_df_for_excel(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in out.columns:
        if out[col].dtype == object or str(out[col].dtype).startswith("string"):
            out[col] = out[col].map(_sanitize_excel_cell)
    return out


def export_full_ledger_excel(out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with db_read() as conn:
        df_resv = pd.read_sql_query(
            """
            SELECT r.project_code AS 项目, r.sap_code AS SAP编码, COALESCE(m.design_code,'') AS 设计物料编码,
                   COALESCE(m.material_name,'') AS 物料名称, r.storage_loc AS 存储地点,
                   r.target_qty AS 目标预留数, r.consumed_qty AS 已核减数, r.remaining_qty AS 剩余预留数,
                   COALESCE(s.sap_qty, 0) AS 当前SAP库存, r.priority AS 优先级, r.remark AS 备注,
                   r.updated_by AS 更新人, r.updated_at AS 更新时间
            FROM project_reservation r
            LEFT JOIN mdm_material_map m ON r.sap_code = m.sap_code
            LEFT JOIN sap_stock_snapshot s ON r.sap_code = s.sap_code AND r.storage_loc = s.storage_loc
            ORDER BY r.project_code, r.sap_code
            """,
            conn,
        )
        df_audit = pd.read_sql_query(
            """
            SELECT permit_no AS 放行单号, project_code AS 领用项目, applicant_name AS 申请人,
                   sap_username AS SAP账号, sap_code AS SAP编码, design_code AS 设计物料编码,
                   material_name AS 物料名称, storage_loc AS 存储地点, req_qty AS 申请数量,
                   snap_sap_qty AS 领料前SAP库存, snap_proj_resv AS 本项目预留快照,
                   snap_other_resv AS 他项目预留快照, snap_free_qty AS 自由池快照,
                   CASE WHEN had_unposted_warning=1 THEN '有未过账预警(已复核)' ELSE '无' END AS SAP未过账提示,
                   sap_doc_no AS SAP单据号, exec_status AS 状态, remark AS 备注, created_at AS 提交时间
            FROM issue_audit_trail
            ORDER BY id DESC
            """,
            conn,
        )
        df_chg = pd.read_sql_query(
            """
            SELECT created_at AS 时间, operator_name AS 操作人, project_code AS 项目,
                   sap_code AS SAP编码, storage_loc AS 存储地点, action_type AS 动作,
                   before_qty AS 变更前预留, after_qty AS 变更后预留, reason AS 原因
            FROM reservation_change_log
            ORDER BY id DESC
            """,
            conn,
        )
        df_unpost = pd.read_sql_query(
            """
            SELECT pick_no AS 领料单号, order_no AS 订单编号, approval_status AS 审批状态,
                   applicant_name AS 申请人姓名, storage_loc AS 存储地点, sap_code AS 物料编号,
                   material_desc AS 物料描述, pick_qty AS 领料数量, create_date AS 创建日期,
                   order_desc AS 订单描述
            FROM sap_picking_records
            WHERE is_unposted_active = 1
            ORDER BY create_date DESC
            """,
            conn,
        )
        df_var = pd.read_sql_query(
            """
            SELECT detected_at AS 发现时间, sap_code AS SAP编码, storage_loc AS 存储地点,
                   prev_qty AS 上期库存, platform_issued_qty AS 期间平台领料, curr_qty AS 本期库存,
                   unexplained_drop AS 异常减少量, alert_status AS 状态, handled_note AS 处理备注
            FROM stock_variance_alert
            ORDER BY id DESC
            """,
            conn,
        )

    with pd.ExcelWriter(out_path, engine="openpyxl") as writer:
        _sanitize_df_for_excel(df_resv).to_excel(writer, sheet_name="1_项目预留调控池", index=False)
        _sanitize_df_for_excel(df_audit).to_excel(writer, sheet_name="2_平台领料留痕总表", index=False)
        _sanitize_df_for_excel(df_unpost).to_excel(writer, sheet_name="3_SAP未过账卡单预警", index=False)
        _sanitize_df_for_excel(df_chg).to_excel(writer, sheet_name="4_预留调控日志", index=False)
        _sanitize_df_for_excel(df_var).to_excel(writer, sheet_name="5_库存异常减少预警", index=False)
    return out_path

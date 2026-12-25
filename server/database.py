import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .crypto_utils import hash_login_password

BASE_DIR = Path(__file__).resolve().parent.parent
_ENV_DB = (os.environ.get("PMCS_DB_PATH") or "").strip()
DB_PATH = Path(_ENV_DB) if _ENV_DB else (BASE_DIR / "data" / "pmcs.db")
WRITE_LOCK = threading.RLock()


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=15000;")
    conn.execute("PRAGMA cache_size=-64000;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def db_write():
    with WRITE_LOCK:
        conn = get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


@contextmanager
def db_read():
    conn = get_conn()
    try:
        yield conn
    finally:
        conn.close()


DDL = """
CREATE TABLE IF NOT EXISTS sys_user (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    real_name TEXT NOT NULL,
    dept TEXT DEFAULT '',
    role TEXT NOT NULL DEFAULT 'DESIGNER',
    sap_username TEXT DEFAULT '',
    sap_password_enc TEXT DEFAULT '',
    sap_client TEXT DEFAULT '800',
    sap_applicant_id TEXT DEFAULT '',
    hr_user_id TEXT DEFAULT '',
    sap_dept_code TEXT DEFAULT '',
    org_unit_code TEXT DEFAULT '',
    org_unit_name TEXT DEFAULT '',
    company_code TEXT DEFAULT '3300',
    can_print_all_permits INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mdm_material_map (
    sap_code TEXT PRIMARY KEY,
    design_code TEXT NOT NULL DEFAULT '',
    mdm_code TEXT DEFAULT '',
    material_name TEXT DEFAULT '',
    category TEXT DEFAULT '',
    major_category TEXT DEFAULT '',
    spec TEXT DEFAULT '',
    unit TEXT DEFAULT '',
    brand TEXT DEFAULT '',
    brand_model TEXT DEFAULT '',
    part_type TEXT DEFAULT '',
    material_type TEXT DEFAULT '',
    control_level TEXT NOT NULL DEFAULT 'A',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mat_design ON mdm_material_map(design_code);
CREATE INDEX IF NOT EXISTS idx_mat_mdm ON mdm_material_map(mdm_code);
CREATE INDEX IF NOT EXISTS idx_mat_name ON mdm_material_map(material_name);
CREATE INDEX IF NOT EXISTS idx_mat_part_type ON mdm_material_map(part_type);

CREATE TABLE IF NOT EXISTS sap_stock_snapshot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sap_code TEXT NOT NULL,
    design_code TEXT DEFAULT '',
    storage_loc TEXT NOT NULL,
    storage_desc TEXT DEFAULT '',
    bin_loc TEXT DEFAULT '',
    sap_qty REAL NOT NULL DEFAULT 0,
    prev_sap_qty REAL NOT NULL DEFAULT 0,
    unit TEXT DEFAULT '',
    source_file TEXT DEFAULT '',
    synced_at TEXT NOT NULL,
    UNIQUE(sap_code, storage_loc)
);
CREATE INDEX IF NOT EXISTS idx_stock_sap ON sap_stock_snapshot(sap_code);
CREATE INDEX IF NOT EXISTS idx_stock_loc ON sap_stock_snapshot(storage_loc);

CREATE TABLE IF NOT EXISTS sap_po_open (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_code TEXT NOT NULL DEFAULT '',
    oa_no TEXT DEFAULT '',
    design_code TEXT DEFAULT '',
    sap_code TEXT NOT NULL,
    material_name TEXT DEFAULT '',
    spec TEXT DEFAULT '',
    open_qty REAL NOT NULL DEFAULT 0,
    unit TEXT DEFAULT '',
    req_date TEXT DEFAULT '',
    contract_delivery TEXT DEFAULT '',
    po_status TEXT DEFAULT '',
    af_status TEXT DEFAULT '',
    contract_no TEXT DEFAULT '',
    designer_name TEXT DEFAULT '',
    buyer TEXT DEFAULT '',
    supplier TEXT DEFAULT '',
    remark TEXT DEFAULT '',
    synced_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_po_sap ON sap_po_open(sap_code);
CREATE INDEX IF NOT EXISTS idx_po_proj ON sap_po_open(project_code);

CREATE TABLE IF NOT EXISTS sap_picking_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pick_no TEXT NOT NULL,
    pick_item TEXT DEFAULT '',
    order_no TEXT DEFAULT '',
    order_desc TEXT DEFAULT '',
    approval_status TEXT DEFAULT '',
    posted_flag TEXT DEFAULT '',
    deleted_flag TEXT DEFAULT '',
    closed_flag TEXT DEFAULT '',
    applicant_name TEXT DEFAULT '',
    applicant_dept TEXT DEFAULT '',
    creator_sap_user TEXT DEFAULT '',
    storage_loc TEXT DEFAULT '',
    sap_code TEXT NOT NULL,
    material_desc TEXT DEFAULT '',
    pick_qty REAL NOT NULL DEFAULT 0,
    posted_qty REAL NOT NULL DEFAULT 0,
    unit TEXT DEFAULT '',
    move_type TEXT DEFAULT '',
    material_doc TEXT DEFAULT '',
    create_date TEXT DEFAULT '',
    post_date TEXT DEFAULT '',
    header_remark TEXT DEFAULT '',
    is_unposted_active INTEGER NOT NULL DEFAULT 0,
    synced_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pick_sap ON sap_picking_records(sap_code);
CREATE INDEX IF NOT EXISTS idx_pick_unposted ON sap_picking_records(is_unposted_active, sap_code);
CREATE INDEX IF NOT EXISTS idx_pick_date_id ON sap_picking_records(create_date DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_pick_loc_date ON sap_picking_records(storage_loc, create_date DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_pick_posted ON sap_picking_records(posted_flag, create_date DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_pick_no ON sap_picking_records(pick_no);

CREATE TABLE IF NOT EXISTS project_reservation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_code TEXT NOT NULL,
    sap_code TEXT NOT NULL,
    storage_loc TEXT NOT NULL DEFAULT '1001',
    target_qty REAL NOT NULL DEFAULT 0,
    consumed_qty REAL NOT NULL DEFAULT 0,
    remaining_qty REAL NOT NULL DEFAULT 0,
    arrived_locked_qty REAL NOT NULL DEFAULT 0,
    borrow_deferred_qty REAL NOT NULL DEFAULT 0,
    lock_source TEXT NOT NULL DEFAULT 'MANUAL',
    priority INTEGER NOT NULL DEFAULT 1,
    remark TEXT DEFAULT '',
    updated_by TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(project_code, sap_code, storage_loc)
);
CREATE INDEX IF NOT EXISTS idx_resv_sap ON project_reservation(sap_code);
CREATE INDEX IF NOT EXISTS idx_resv_proj ON project_reservation(project_code);

CREATE TABLE IF NOT EXISTS po_arrival_lock_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_code TEXT NOT NULL,
    sap_code TEXT NOT NULL,
    design_code TEXT DEFAULT '',
    storage_loc TEXT NOT NULL DEFAULT '1001',
    arrived_qty REAL NOT NULL DEFAULT 0,
    locked_qty REAL NOT NULL DEFAULT 0,
    oa_nos TEXT DEFAULT '',
    file_name TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reservation_change_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_code TEXT NOT NULL,
    sap_code TEXT NOT NULL,
    storage_loc TEXT NOT NULL DEFAULT '1001',
    action_type TEXT NOT NULL,
    before_qty REAL NOT NULL DEFAULT 0,
    after_qty REAL NOT NULL DEFAULT 0,
    reason TEXT DEFAULT '',
    operator_name TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS issue_permit (
    permit_no TEXT PRIMARY KEY,
    project_code TEXT NOT NULL,
    sap_code TEXT NOT NULL,
    design_code TEXT DEFAULT '',
    material_name TEXT DEFAULT '',
    storage_loc TEXT NOT NULL DEFAULT '1001',
    req_qty REAL NOT NULL,
    applicant_id INTEGER NOT NULL,
    applicant_name TEXT NOT NULL,
    sap_username TEXT DEFAULT '',
    unposted_warning_ack INTEGER NOT NULL DEFAULT 0,
    unposted_warning_detail TEXT DEFAULT '',
    borrow_from_project TEXT DEFAULT '',
    movement_type TEXT NOT NULL DEFAULT '261',
    special_stock TEXT DEFAULT '',
    order_no TEXT NOT NULL DEFAULT '',
    plant TEXT NOT NULL DEFAULT '3300',
    batch_no TEXT DEFAULT '',
    cost_center TEXT DEFAULT '',
    customer_code TEXT DEFAULT '',
    req_date TEXT DEFAULT '',
    sales_order TEXT DEFAULT '',
    sales_order_item TEXT DEFAULT '',
    wbs_element TEXT DEFAULT '',
    remark TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'LOCKED',
    sap_doc_no TEXT DEFAULT '',
    sap_pick_no TEXT DEFAULT '',
    sap_approval_status TEXT DEFAULT '',
    sap_error_msg TEXT DEFAULT '',
    sap_pdf_path TEXT DEFAULT '',
    sap_pdf_synced_at TEXT DEFAULT '',
    rpa_batch_id TEXT DEFAULT '',
    creation_attempted INTEGER NOT NULL DEFAULT 0,
    client_request_id TEXT DEFAULT '',
    expire_at TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_permit_sap ON issue_permit(sap_code, status);
CREATE INDEX IF NOT EXISTS idx_permit_created ON issue_permit(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_permit_batch ON issue_permit(rpa_batch_id);
CREATE INDEX IF NOT EXISTS idx_permit_pick_no ON issue_permit(sap_pick_no);

CREATE TABLE IF NOT EXISTS sap_rpa_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT UNIQUE NOT NULL,
    permit_no TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    task_type TEXT NOT NULL DEFAULT 'CREATE_PICK',
    batch_id TEXT DEFAULT '',
    sap_doc_no TEXT DEFAULT '',
    sap_pick_no TEXT DEFAULT '',
    approval_status TEXT DEFAULT '',
    pdf_path TEXT DEFAULT '',
    excel_path TEXT DEFAULT '',
    retry_count INTEGER NOT NULL DEFAULT 0,
    creation_attempted INTEGER NOT NULL DEFAULT 0,
    claimed_by TEXT DEFAULT '',
    claimed_at TEXT DEFAULT '',
    step_msg TEXT DEFAULT '',
    error_msg TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT DEFAULT '',
    finished_at TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_rpa_permit ON sap_rpa_queue(permit_no);
CREATE INDEX IF NOT EXISTS idx_rpa_status ON sap_rpa_queue(status);
CREATE INDEX IF NOT EXISTS idx_rpa_batch ON sap_rpa_queue(batch_id);
CREATE INDEX IF NOT EXISTS idx_rpa_pick_no ON sap_rpa_queue(sap_pick_no);

CREATE TABLE IF NOT EXISTS borrow_request (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_project TEXT NOT NULL,
    to_project TEXT NOT NULL,
    sap_code TEXT NOT NULL,
    design_code TEXT DEFAULT '',
    material_name TEXT DEFAULT '',
    storage_loc TEXT NOT NULL DEFAULT '1001',
    req_qty REAL NOT NULL,
    applicant_id INTEGER NOT NULL,
    applicant_name TEXT NOT NULL,
    reason TEXT DEFAULT '',
    replenish_po_no TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'PENDING',
    approver_name TEXT DEFAULT '',
    approve_note TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS issue_audit_trail (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    permit_no TEXT NOT NULL,
    project_code TEXT NOT NULL,
    applicant_name TEXT NOT NULL,
    sap_username TEXT DEFAULT '',
    sap_code TEXT NOT NULL,
    design_code TEXT DEFAULT '',
    material_name TEXT DEFAULT '',
    storage_loc TEXT NOT NULL DEFAULT '1001',
    req_qty REAL NOT NULL,
    snap_sap_qty REAL NOT NULL DEFAULT 0,
    snap_proj_resv REAL NOT NULL DEFAULT 0,
    snap_other_resv REAL NOT NULL DEFAULT 0,
    snap_free_qty REAL NOT NULL DEFAULT 0,
    had_unposted_warning INTEGER NOT NULL DEFAULT 0,
    sap_doc_no TEXT DEFAULT '',
    exec_status TEXT NOT NULL DEFAULT 'QUEUED',
    remark TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_sap ON issue_audit_trail(sap_code);
CREATE INDEX IF NOT EXISTS idx_audit_proj ON issue_audit_trail(project_code);
CREATE INDEX IF NOT EXISTS idx_audit_created ON issue_audit_trail(created_at DESC);

CREATE TABLE IF NOT EXISTS stock_variance_alert (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sap_code TEXT NOT NULL,
    storage_loc TEXT NOT NULL,
    prev_qty REAL NOT NULL,
    platform_issued_qty REAL NOT NULL,
    curr_qty REAL NOT NULL,
    unexplained_drop REAL NOT NULL,
    alert_status TEXT NOT NULL DEFAULT 'OPEN',
    handled_note TEXT DEFAULT '',
    detected_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_ingest_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_type TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_md5 TEXT NOT NULL,
    rows_ok INTEGER NOT NULL DEFAULT 0,
    rows_warn INTEGER NOT NULL DEFAULT 0,
    detail TEXT DEFAULT '',
    ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admin_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_type TEXT NOT NULL,
    actor_id INTEGER NOT NULL DEFAULT 0,
    actor_username TEXT NOT NULL DEFAULT '',
    actor_name TEXT NOT NULL DEFAULT '',
    target_ids TEXT NOT NULL DEFAULT '',
    target_usernames TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_admin_audit_created ON admin_audit_log(created_at DESC);

CREATE TABLE IF NOT EXISTS print_request (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_no TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    project_code TEXT DEFAULT '',
    file_name TEXT NOT NULL,
    pdf_path TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    page_count INTEGER NOT NULL DEFAULT 0,
    copies INTEGER NOT NULL DEFAULT 1,
    purpose TEXT DEFAULT '',
    applicant_id INTEGER NOT NULL,
    applicant_name TEXT NOT NULL,
    applicant_dept TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'PENDING',
    approver_id INTEGER DEFAULT 0,
    approver_name TEXT DEFAULT '',
    approve_note TEXT DEFAULT '',
    approved_at TEXT DEFAULT '',
    print_status TEXT NOT NULL DEFAULT 'NONE',
    print_count INTEGER NOT NULL DEFAULT 0,
    last_printer TEXT DEFAULT '',
    last_printed_by TEXT DEFAULT '',
    last_printed_at TEXT DEFAULT '',
    last_print_error TEXT DEFAULT '',
    file_count INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_print_req_status ON print_request(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_print_req_applicant ON print_request(applicant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS print_request_file (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_no TEXT NOT NULL,
    file_seq INTEGER NOT NULL DEFAULT 1,
    job_key TEXT NOT NULL UNIQUE,
    file_name TEXT NOT NULL,
    pdf_path TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    page_count INTEGER NOT NULL DEFAULT 0,
    copies INTEGER NOT NULL DEFAULT 1,
    print_status TEXT NOT NULL DEFAULT 'NONE',
    print_count INTEGER NOT NULL DEFAULT 0,
    last_printer TEXT DEFAULT '',
    last_printed_by TEXT DEFAULT '',
    last_printed_at TEXT DEFAULT '',
    last_print_error TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_print_file_req ON print_request_file(request_no, file_seq ASC);

CREATE TABLE IF NOT EXISTS print_request_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_no TEXT NOT NULL,
    action_type TEXT NOT NULL,
    operator_id INTEGER DEFAULT 0,
    operator_name TEXT NOT NULL DEFAULT '',
    detail TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_print_log_no ON print_request_log(request_no, id DESC);
"""


def init_db():
    with WRITE_LOCK:
        _c = get_conn()
        try:
            _c.execute("PRAGMA journal_mode=WAL;")
        finally:
            _c.close()
    with db_write() as conn:
        conn.executescript(DDL)
        existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(issue_permit)").fetchall()}
        for col, col_def in [
            ("movement_type", "TEXT NOT NULL DEFAULT '261'"),
            ("special_stock", "TEXT DEFAULT ''"),
            ("order_no", "TEXT NOT NULL DEFAULT ''"),
            ("plant", "TEXT NOT NULL DEFAULT '3300'"),
            ("batch_no", "TEXT DEFAULT ''"),
            ("cost_center", "TEXT DEFAULT ''"),
            ("customer_code", "TEXT DEFAULT ''"),
            ("req_date", "TEXT DEFAULT ''"),
            ("sales_order", "TEXT DEFAULT ''"),
            ("sales_order_item", "TEXT DEFAULT ''"),
            ("wbs_element", "TEXT DEFAULT ''"),
            ("sap_pick_no", "TEXT DEFAULT ''"),
            ("sap_approval_status", "TEXT DEFAULT ''"),
            ("sap_error_msg", "TEXT DEFAULT ''"),
            ("sap_pdf_path", "TEXT DEFAULT ''"),
            ("sap_pdf_synced_at", "TEXT DEFAULT ''"),
            ("rpa_batch_id", "TEXT DEFAULT ''"),
            ("creation_attempted", "INTEGER NOT NULL DEFAULT 0"),
            ("client_request_id", "TEXT DEFAULT ''"),
        ]:
            if col not in existing_cols:
                conn.execute(f"ALTER TABLE issue_permit ADD COLUMN {col} {col_def}")
        user_cols = {r[1] for r in conn.execute("PRAGMA table_info(sys_user)").fetchall()}
        for col, col_def in [
            ("sap_applicant_id", "TEXT DEFAULT ''"),
            ("hr_user_id", "TEXT DEFAULT ''"),
            ("sap_dept_code", "TEXT DEFAULT ''"),
            ("org_unit_code", "TEXT DEFAULT ''"),
            ("org_unit_name", "TEXT DEFAULT ''"),
            ("company_code", "TEXT DEFAULT '3300'"),
            ("can_print_all_permits", "INTEGER NOT NULL DEFAULT 0"),
        ]:
            if col not in user_cols:
                conn.execute(f"ALTER TABLE sys_user ADD COLUMN {col} {col_def}")
        rpa_cols = {r[1] for r in conn.execute("PRAGMA table_info(sap_rpa_queue)").fetchall()}
        for col, col_def in [
            ("task_type", "TEXT NOT NULL DEFAULT 'CREATE_PICK'"),
            ("batch_id", "TEXT DEFAULT ''"),
            ("sap_pick_no", "TEXT DEFAULT ''"),
            ("approval_status", "TEXT DEFAULT ''"),
            ("pdf_path", "TEXT DEFAULT ''"),
            ("excel_path", "TEXT DEFAULT ''"),
            ("retry_count", "INTEGER NOT NULL DEFAULT 0"),
            ("creation_attempted", "INTEGER NOT NULL DEFAULT 0"),
            ("claimed_by", "TEXT DEFAULT ''"),
            ("claimed_at", "TEXT DEFAULT ''"),
            ("step_msg", "TEXT DEFAULT ''"),
            ("updated_at", "TEXT DEFAULT ''"),
        ]:
            if col not in rpa_cols:
                conn.execute(f"ALTER TABLE sap_rpa_queue ADD COLUMN {col} {col_def}")
        pr_cols = {r[1] for r in conn.execute("PRAGMA table_info(print_request)").fetchall()}
        if "file_count" not in pr_cols:
            conn.execute("ALTER TABLE print_request ADD COLUMN file_count INTEGER NOT NULL DEFAULT 1")
        resv_cols = {r[1] for r in conn.execute("PRAGMA table_info(project_reservation)").fetchall()}
        if "borrow_deferred_qty" not in resv_cols:
            conn.execute("ALTER TABLE project_reservation ADD COLUMN borrow_deferred_qty REAL NOT NULL DEFAULT 0")
        # 兼容历史单文件打印申请：自动回填至 print_request_file 子表
        legacy_prs = conn.execute(
            """
            SELECT pr.*
            FROM print_request pr
            WHERE NOT EXISTS (SELECT 1 FROM print_request_file pf WHERE pf.request_no = pr.request_no)
            """
        ).fetchall()
        for lpr in legacy_prs:
            jk = f"{lpr['request_no']}_F01"
            conn.execute(
                """
                INSERT OR IGNORE INTO print_request_file (
                    request_no, file_seq, job_key, file_name, pdf_path, file_size, page_count, copies,
                    print_status, print_count, last_printer, last_printed_by, last_printed_at, last_print_error,
                    created_at, updated_at
                ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lpr["request_no"], jk, lpr["file_name"], lpr["pdf_path"], lpr["file_size"], lpr["page_count"],
                    lpr["copies"], lpr["print_status"], lpr["print_count"], lpr["last_printer"],
                    lpr["last_printed_by"], lpr["last_printed_at"], lpr["last_print_error"],
                    lpr["created_at"], lpr["updated_at"],
                ),
            )
        cur = conn.execute("SELECT COUNT(*) AS c FROM sys_user")
        if cur.fetchone()["c"] == 0:
            ts = now_str()
            conn.execute(
                """
                INSERT INTO sys_user (username, password_hash, real_name, dept, role, sap_username, sap_client, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                ("admin", hash_login_password("admin123"), "物料管理工程师(管理员)", "供应链/物料管理", "ENGINEER_ADMIN", "ADMIN_SAP", "800", ts, ts),
            )
            conn.execute(
                """
                INSERT INTO sys_user (username, password_hash, real_name, dept, role, sap_username, sap_client, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                ("designer1", hash_login_password("123456"), "张工(示例设计师)", "键合研发部", "DESIGNER", "3300MM001", "800", ts, ts),
            )
        # 性能加速索引（部分索引与覆盖索引，万级~十万级数据保持毫秒级查询，零业务变更）
        for idx_sql in (
            "CREATE INDEX IF NOT EXISTS idx_permit_active_lock ON issue_permit(sap_code, storage_loc, req_qty) WHERE status IN ('DRAFT','LOCKED','QUEUED','RUNNING','MANUAL_VERIFY')",
            "CREATE INDEX IF NOT EXISTS idx_permit_applicant_created ON issue_permit(applicant_id, created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_permit_status_created ON issue_permit(status, created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_rpa_queue_active ON sap_rpa_queue(status, id) WHERE status IN ('QUEUED','PENDING','CLAIMED','RUNNING')",
            "CREATE INDEX IF NOT EXISTS idx_pick_sap_loc_unposted ON sap_picking_records(sap_code, storage_loc, pick_qty) WHERE is_unposted_active = 1",
            "CREATE INDEX IF NOT EXISTS idx_pick_no_flags ON sap_picking_records(pick_no, deleted_flag, posted_flag, closed_flag, approval_status)",
            "CREATE INDEX IF NOT EXISTS idx_pick_loc_posted ON sap_picking_records(storage_loc, posted_flag)",
            "CREATE INDEX IF NOT EXISTS idx_resv_active_lookup ON project_reservation(sap_code, storage_loc, project_code, remaining_qty, priority) WHERE remaining_qty > 0",
            "CREATE INDEX IF NOT EXISTS idx_po_sap_qty ON sap_po_open(sap_code, open_qty)",
            "CREATE INDEX IF NOT EXISTS idx_stock_loc_sap_qty ON sap_stock_snapshot(storage_loc, sap_code, sap_qty)",
        ):
            conn.execute(idx_sql)
        conn.execute("PRAGMA optimize;")

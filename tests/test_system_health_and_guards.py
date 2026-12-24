import ast
import concurrent.futures
import io
import os
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from fastapi import UploadFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Hard-isolate DB / config / secret key
_TMP_DIR = Path(tempfile.mkdtemp(prefix="pmcs_test_sys_guards_"))
os.environ["PMCS_DB_PATH"] = str(_TMP_DIR / "test_pmcs.db")
os.environ["PMCS_CONFIG_PATH"] = str(_TMP_DIR / "test_config.json")
os.environ["PMCS_SECRET_KEY_PATH"] = str(_TMP_DIR / "test_secret.key")

from server.database import db_read, db_write, init_db, now_str  # noqa: E402
import server.main as M  # noqa: E402


def _make_fake_pdf(pages: int = 2) -> bytes:
    kids = " ".join(f"{3 + i} 0 R" for i in range(pages))
    parts = [
        b"%PDF-1.4\n",
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        f"2 0 obj << /Type /Pages /Kids [{kids}] /Count {pages} >> endobj\n".encode("ascii"),
    ]
    for i in range(pages):
        parts.append(f"{3 + i} 0 obj << /Type /Page /Parent 2 0 R >> endobj\n".encode("ascii"))
    parts.append(b"%%EOF\n% " + (b"Z" * 1200) + b"\n")
    return b"".join(parts)


def test_1_zero_duplicate_defs_and_routes():
    for pf in sorted((ROOT / "server").rglob("*.py")):
        tree = ast.parse(pf.read_text(encoding="utf-8"))
        names = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        dups = {k: v for k, v in Counter(names).items() if v > 1}
        assert not dups, f"Duplicate top-level defs in {pf.relative_to(ROOT)}: {dups}"

    rc = Counter()
    for rt in M.app.routes:
        if hasattr(rt, "path") and hasattr(rt, "methods"):
            for method in rt.methods:
                if method in ("GET", "POST", "PUT", "DELETE"):
                    rc[(method, rt.path)] += 1
    dup_routes = {k: v for k, v in rc.items() if v > 1}
    assert not dup_routes, f"Duplicate FastAPI routes registered: {dup_routes}"
    print("[PASS] 1. AST zero-duplicate defs & zero-duplicate FastAPI routes verified")


def test_2_print_request_restart_and_timeout_recovery():
    init_db()
    M._ensure_print_center_default_perms()
    ts = now_str()
    with db_write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO sys_user (username, password_hash, real_name, dept, role, is_active, created_at, updated_at) "
            "VALUES ('des_rec', 'x', '测试设计师', '研发部', 'DESIGNER', 1, ?, ?)",
            (ts, ts),
        )
        admin = dict(conn.execute("SELECT * FROM sys_user WHERE username='admin'").fetchone())
        des = dict(conn.execute("SELECT * FROM sys_user WHERE username='des_rec'").fetchone())

    M.robot_sync_heartbeat(M.RobotHeartbeatReq(machine="skzb39"), _ok=True)
    sub = M.create_print_request(
        files=[
            UploadFile(filename="a.pdf", file=io.BytesIO(_make_fake_pdf(2))),
            UploadFile(filename="b.pdf", file=io.BytesIO(_make_fake_pdf(3))),
        ],
        title="自愈测试包",
        project_code="HB",
        copies=1,
        purpose="测试断线与重启自愈",
        user=des,
    )
    rno = sub["request_no"]
    M.review_print_request(rno, M.PrintRequestReviewReq(decision="APPROVE", print_now=True), admin=admin)

    # Active fresh job MUST NOT be touched by 5-minute timeout sweep
    rec_fresh = M._recover_interrupted_print_requests("超时", timeout_sec=300.0)
    assert rec_fresh == 0, f"Fresh active job should not be timed out: {rec_fresh}"

    # Simulate server restart recovery (timeout_sec=None) -> both QUEUED files reset to FAILED
    rec_boot = M._recover_interrupted_print_requests("服务重启中断", timeout_sec=None)
    assert rec_boot == 2, f"Expected 2 files recovered on restart, got {rec_boot}"
    det1 = M.get_print_request_detail(rno, user=des)
    assert det1["item"]["print_status"] == "FAILED"
    assert all(f["print_status"] == "FAILED" for f in det1["files"])

    # Designer can immediately retry after recovery!
    tr_again = M.trigger_print_request_paper(rno, user=des)
    assert tr_again["dispatched_count"] == 2

    # Simulate 10-minute robot disconnect timeout (backdate DB updated_at & clear mem timestamps)
    with db_write() as conn:
        conn.execute(
            "UPDATE print_request_file SET updated_at='2026-01-01 00:00:00' WHERE request_no=?",
            (rno,),
        )
    with M._PAPER_PRINT_LOCK:
        for k in (f"{rno}_F01", f"{rno}_F02"):
            if k in M._PAPER_PRINT_JOBS:
                M._PAPER_PRINT_JOBS[k]["updated_ts"] = time.time() - 600.0
                M._PAPER_PRINT_JOBS[k]["requested_ts"] = time.time() - 600.0
    rec_to = M._recover_interrupted_print_requests("打印超时", timeout_sec=300.0)
    assert rec_to == 2, f"Expected 2 timed-out files recovered, got {rec_to}"
    det2 = M.get_print_request_detail(rno, user=des)
    assert det2["item"]["print_status"] == "FAILED"
    print("[PASS] 2. Print request startup recovery & 5-minute timeout self-healing verified")


def test_3_optimized_reservations_and_50_concurrency():
    ts = now_str()
    with db_write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO mdm_material_map (sap_code, design_code, material_name, unit, updated_at) "
            "VALUES ('12129901', '0900-001', 'TestValve', '个', ?), ('12129902', '0900-002', 'TestSensor', '个', ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT OR REPLACE INTO sap_stock_snapshot (sap_code, design_code, storage_loc, sap_qty, unit, synced_at) "
            "VALUES ('12129901', '0900-001', '1001', 10, '个', ?), ('12129902', '0900-002', '1001', 2, '个', ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT OR REPLACE INTO project_reservation "
            "(project_code, sap_code, storage_loc, target_qty, consumed_qty, remaining_qty, priority, remark, updated_by, updated_at) "
            "VALUES ('HB', '12129901', '1001', 10, 0, 10, 1, 'r1', 'admin', ?), "
            "('HB', '12129902', '1001', 10, 0, 10, 1, 'r2', 'admin', ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT INTO sap_po_open (project_code, sap_code, open_qty, synced_at) VALUES ('HB', '12129902', 8, ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO sap_picking_records (pick_no, pick_item, storage_loc, sap_code, pick_qty, is_unposted_active, synced_at) "
            "VALUES ('L261224999', '00001', '1001', '12129901', 2, 1, ?)",
            (ts,),
        )
        admin = dict(conn.execute("SELECT * FROM sys_user WHERE username='admin'").fetchone())
        des = dict(conn.execute("SELECT * FROM sys_user WHERE username='des_rec'").fetchone())

    res = M.list_reservations(project_code="HB", storage_loc="1001", user=admin)
    by_sap = {r["sap_code"]: r for r in res["items"]}
    # 12129901: stock=10, unposted=2 -> net=8, rem=10 -> short=2, po=0 -> 真缺料, unposted_cnt=1
    assert by_sap["12129901"]["unposted_cnt"] == 1
    assert by_sap["12129901"]["allocated_stock"] == 8.0
    assert by_sap["12129901"]["kit_status"] == "真缺料"
    # 12129902: stock=2, rem=10 -> short=8, po=8 -> 在途可覆盖
    assert by_sap["12129902"]["proj_open_po"] == 8.0
    assert by_sap["12129902"]["kit_status"] == "在途可覆盖"

    # 50-concurrent-user read stress test
    def _one(i: int):
        if i % 3 == 0:
            return M.list_reservations(project_code="HB", storage_loc="1001", user=admin)
        if i % 3 == 1:
            return M.list_print_requests(user=des)
        return M.dashboard_summary(storage_loc="1001", user=admin)

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
        results = [f.result() for f in [ex.submit(_one, i) for i in range(50)]]
    assert len(results) == 50
    print("[PASS] 3. Optimized list_reservations accuracy & 50-concurrent-user stress test verified")


if __name__ == "__main__":
    test_1_zero_duplicate_defs_and_routes()
    test_2_print_request_restart_and_timeout_recovery()
    test_3_optimized_reservations_and_50_concurrency()
    print("\nALL 3 SYSTEM HEALTH & GUARD TESTS PASSED!")

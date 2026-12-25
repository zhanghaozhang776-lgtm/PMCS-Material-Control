"""
PMCS 核心后端自动化回归测试（完全隔离临时数据库，绝不触碰线上 data/pmcs.db）。
运行方式：python -m unittest tests/test_core_backend.py -v
"""
import ast
import importlib
import json
import py_compile
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.database as db_mod
from server.services.approval_sync import sync_approval_from_picking_records


def _extract_main_functions(names: set[str], extra_globals: dict | None = None) -> dict:
    src = (ROOT / "server" / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    ns = dict(extra_globals or {})
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            seg = ast.get_source_segment(src, node)
            exec(compile(seg, "server/main.py", "exec"), ns)
    return ns


class TestPMCSCoreBackend(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._td.name)
        self.tmp_db = self.tmp_dir / "test_pmcs.db"
        self._orig_db_path = db_mod.DB_PATH
        db_mod.DB_PATH = self.tmp_db
        db_mod.init_db()

    def tearDown(self):
        db_mod.DB_PATH = self._orig_db_path
        self._td.cleanup()

    def test_01_py_compile_all_core_server_files(self):
        targets = [
            ROOT / "server" / "main.py",
            ROOT / "server" / "database.py",
            ROOT / "server" / "services" / "importer.py",
            ROOT / "server" / "services" / "approval_sync.py",
            ROOT / "server" / "services" / "backup_service.py",
        ]
        for p in targets:
            py_compile.compile(str(p), doraise=True)

    def test_02_lock_quota_double_deduction_and_approval_sync_lifecycle(self):
        from typing import Optional
        ns = _extract_main_functions(
            {
                "_active_permit_lock_sql",
                "allocate_project_stock",
                "_get_pending_locks_by_project",
                "_apply_pending_locks_to_reservations",
                "resolve_material_from_ai_master",
                "compute_material_quota",
            },
            extra_globals={"Optional": Optional},
        )
        _active_permit_lock_sql = ns["_active_permit_lock_sql"]
        compute_material_quota = ns["compute_material_quota"]

        with db_mod.db_write() as conn:
            conn.execute(
                "INSERT INTO mdm_material_map (sap_code, design_code, material_name, unit, control_level, updated_at) "
                "VALUES ('MAT001', 'DES001', 'Test Bolt', 'EA', 'A', '2026-12-16 08:00:00')"
            )
            conn.execute(
                "INSERT INTO sap_stock_snapshot (sap_code, design_code, storage_loc, sap_qty, unit, synced_at) "
                "VALUES ('MAT001', 'DES001', '1001', 10.0, 'EA', '2026-12-16 08:00:00')"
            )
            conn.execute(
                "INSERT INTO project_reservation (project_code, sap_code, storage_loc, target_qty, consumed_qty, remaining_qty, arrived_locked_qty, priority, updated_by, updated_at) "
                "VALUES ('PRJ1', 'MAT001', '1001', 5.0, 0.0, 5.0, 5.0, 1, 'test', '2026-12-16 08:00:00')"
            )
            conn.execute(
                "INSERT INTO issue_permit (permit_no, rpa_batch_id, applicant_id, applicant_name, project_code, sap_code, design_code, storage_loc, req_qty, status, sap_pick_no, sap_approval_status, created_at, updated_at) "
                "VALUES ('P001#1', 'B001', 1, 'tester', 'PRJ1', 'MAT001', 'DES001', '1001', 3.0, 'QUEUED', '', '', '2026-12-16 08:01:00', '2026-12-16 08:01:00')"
            )
            conn.execute(
                "INSERT INTO issue_audit_trail (permit_no, applicant_name, project_code, sap_code, storage_loc, req_qty, exec_status, created_at) "
                "VALUES ('B001', 'tester', 'PRJ1', 'MAT001', '1001', 3.0, 'QUEUED', '2026-12-16 08:01:00')"
            )
            conn.execute(
                "INSERT INTO sap_rpa_queue (task_id, permit_no, batch_id, user_id, status, approval_status, created_at, updated_at) "
                "VALUES ('TASK-B001', 'P001#1', 'B001', 1, 'QUEUED', '', '2026-12-16 08:01:00', '2026-12-16 08:01:00')"
            )

        # Before SAP sync: platform locks 3
        with db_mod.db_read() as conn:
            q = compute_material_quota(conn, "MAT001", "1001", "PRJ1")
            self.assertEqual((q["locked_qty"], q["unposted_qty"], q["available_physical"]), (3.0, 0.0, 7.0))

        # After SAP slip created & synced into sap_picking_records: NO double deduction!
        with db_mod.db_write() as conn:
            conn.execute("UPDATE issue_permit SET sap_pick_no='L1001', sap_approval_status='准备中' WHERE permit_no='P001#1'")
            conn.execute("UPDATE sap_rpa_queue SET status='WAIT_APPROVAL', sap_pick_no='L1001' WHERE task_id='TASK-B001'")
            conn.execute(
                "INSERT INTO sap_picking_records (pick_no, pick_item, approval_status, posted_flag, deleted_flag, closed_flag, storage_loc, sap_code, pick_qty, is_unposted_active, synced_at) "
                "VALUES ('L1001', '1', '准备中', '', '', '', '1001', 'MAT001', 3.0, 1, '2026-12-16 08:05:00')"
            )
        with db_mod.db_read() as conn:
            q = compute_material_quota(conn, "MAT001", "1001", "PRJ1")
            self.assertEqual((q["locked_qty"], q["unposted_qty"], q["available_physical"]), (0.0, 3.0, 7.0))
            sub_lq = conn.execute(
                f"SELECT COALESCE((SELECT SUM(req_qty) FROM issue_permit p WHERE p.sap_code='MAT001' AND {_active_permit_lock_sql('p')}), 0)"
            ).fetchone()[0]
            self.assertEqual(sub_lq, 0.0)

        # OA reject -> CANCELLED across permit/audit/queue
        with db_mod.db_write() as conn:
            conn.execute("UPDATE sap_picking_records SET approval_status='拒绝', is_unposted_active=0 WHERE pick_no='L1001'")
        st = sync_approval_from_picking_records()
        self.assertEqual(st["rejected"], 1)
        with db_mod.db_read() as conn:
            self.assertEqual(conn.execute("SELECT status FROM issue_permit WHERE permit_no='P001#1'").fetchone()[0], "CANCELLED")
            self.assertEqual(conn.execute("SELECT status FROM sap_rpa_queue WHERE task_id='TASK-B001'").fetchone()[0], "CANCELLED")
            self.assertEqual(compute_material_quota(conn, "MAT001", "1001", "PRJ1")["available_physical"], 10.0)

        # Deleted / Closed / Posted+Closed / Half-success FAILED healing
        with db_mod.db_write() as conn:
            # Deleted
            conn.execute(
                "INSERT INTO issue_permit (permit_no, rpa_batch_id, applicant_id, applicant_name, project_code, sap_code, design_code, storage_loc, req_qty, status, sap_pick_no, sap_approval_status, created_at, updated_at) "
                "VALUES ('P002#1', 'B002', 1, 't', 'PRJ1', 'MAT001', 'DES001', '1001', 1.0, 'QUEUED', 'L1002', '准备中', '2026-12-16 08:10:00', '2026-12-16 08:10:00')"
            )
            conn.execute(
                "INSERT INTO sap_picking_records (pick_no, pick_item, approval_status, posted_flag, deleted_flag, closed_flag, storage_loc, sap_code, pick_qty, is_unposted_active, synced_at) "
                "VALUES ('L1002', '1', '准备中', '', 'X', '', '1001', 'MAT001', 1.0, 0, '2026-12-16 08:15:00')"
            )
            # Closed (unposted)
            conn.execute(
                "INSERT INTO issue_permit (permit_no, rpa_batch_id, applicant_id, applicant_name, project_code, sap_code, design_code, storage_loc, req_qty, status, sap_pick_no, sap_approval_status, created_at, updated_at) "
                "VALUES ('P003#1', 'B003', 1, 't', 'PRJ1', 'MAT001', 'DES001', '1001', 1.0, 'QUEUED', 'L1003', '批准', '2026-12-16 08:10:00', '2026-12-16 08:10:00')"
            )
            conn.execute(
                "INSERT INTO sap_picking_records (pick_no, pick_item, approval_status, posted_flag, deleted_flag, closed_flag, storage_loc, sap_code, pick_qty, is_unposted_active, synced_at) "
                "VALUES ('L1003', '1', '批准', '', '', 'X', '1001', 'MAT001', 1.0, 0, '2026-12-16 08:15:00')"
            )
            # Posted + Closed -> MUST reconcile SUCCESS, NOT cancel
            conn.execute(
                "INSERT INTO issue_permit (permit_no, rpa_batch_id, applicant_id, applicant_name, project_code, sap_code, design_code, storage_loc, req_qty, status, sap_pick_no, sap_approval_status, created_at, updated_at) "
                "VALUES ('P004#1', 'B004', 1, 't', 'PRJ1', 'MAT001', 'DES001', '1001', 2.0, 'QUEUED', 'L1004', '批准', '2026-12-16 08:10:00', '2026-12-16 08:10:00')"
            )
            conn.execute(
                "INSERT INTO sap_picking_records (pick_no, pick_item, approval_status, posted_flag, deleted_flag, closed_flag, material_doc, storage_loc, sap_code, pick_qty, is_unposted_active, synced_at) "
                "VALUES ('L1004', '1', '批准', 'X', '', 'X', 'MDOC88', '1001', 'MAT001', 2.0, 0, '2026-12-16 08:15:00')"
            )
            # Half-success FAILED with valid sap_pick_no -> MUST auto-heal to QUEUED & WAIT_APPROVAL
            conn.execute(
                "INSERT INTO issue_permit (permit_no, rpa_batch_id, applicant_id, applicant_name, project_code, sap_code, design_code, storage_loc, req_qty, status, sap_pick_no, sap_approval_status, created_at, updated_at) "
                "VALUES ('P005#1', 'B005', 1, 't', 'PRJ1', 'MAT001', 'DES001', '1001', 1.0, 'FAILED', 'L1005', '准备中', '2026-12-16 08:10:00', '2026-12-16 08:10:00')"
            )
            conn.execute(
                "INSERT INTO issue_audit_trail (permit_no, applicant_name, project_code, sap_code, storage_loc, req_qty, exec_status, created_at) "
                "VALUES ('B005', 't', 'PRJ1', 'MAT001', '1001', 1.0, 'FAILED', '2026-12-16 08:10:00')"
            )
            conn.execute(
                "INSERT INTO sap_rpa_queue (task_id, permit_no, batch_id, user_id, status, sap_pick_no, approval_status, created_at, updated_at) "
                "VALUES ('TASK-B005', 'P005#1', 'B005', 1, 'FAILED', 'L1005', '准备中', '2026-12-16 08:10:00', '2026-12-16 08:10:00')"
            )
            conn.execute(
                "INSERT INTO sap_picking_records (pick_no, pick_item, approval_status, posted_flag, deleted_flag, closed_flag, storage_loc, sap_code, pick_qty, is_unposted_active, synced_at) "
                "VALUES ('L1005', '1', '准备中', '', '', '', '1001', 'MAT001', 1.0, 1, '2026-12-16 08:15:00')"
            )

        st1 = sync_approval_from_picking_records()
        st2 = sync_approval_from_picking_records()
        self.assertEqual(st1["deleted_closed_released"], 2)
        self.assertEqual(st1["posted_reconciled"], 1)
        self.assertEqual(st1["failed_healed"], 1)
        self.assertEqual(st2["updated"], 0)
        with db_mod.db_read() as conn:
            self.assertEqual(tuple(conn.execute("SELECT status, sap_approval_status FROM issue_permit WHERE permit_no='P002#1'").fetchone()), ("CANCELLED", "已删除"))
            self.assertEqual(tuple(conn.execute("SELECT status, sap_approval_status FROM issue_permit WHERE permit_no='P003#1'").fetchone()), ("CANCELLED", "已关闭"))
            self.assertEqual(tuple(conn.execute("SELECT status, sap_doc_no FROM issue_permit WHERE permit_no='P004#1'").fetchone()), ("SUCCESS", "MDOC88"))
            self.assertEqual(tuple(conn.execute("SELECT status, sap_approval_status FROM issue_permit WHERE permit_no='P005#1'").fetchone()), ("QUEUED", "准备中"))
            self.assertEqual(conn.execute("SELECT exec_status FROM issue_audit_trail WHERE permit_no='B005'").fetchone()[0], "QUEUED")
            self.assertEqual(conn.execute("SELECT status FROM sap_rpa_queue WHERE task_id='TASK-B005'").fetchone()[0], "WAIT_APPROVAL")
            rv = conn.execute("SELECT consumed_qty, remaining_qty FROM project_reservation WHERE project_code='PRJ1'").fetchone()
            self.assertEqual((rv["consumed_qty"], rv["remaining_qty"]), (2.0, 3.0))

    def test_03_importer_circuit_breaker_and_stock_zeroing(self):
        # Test circuit breaker logic directly (always works even without pandas)
        imp_src = (ROOT / "server" / "services" / "importer.py").read_text(encoding="utf-8")
        tree = ast.parse(imp_src)
        import logging as _lg
        ns = {"logger": _lg.getLogger("test.importer")}
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "_check_import_circuit_breaker":
                exec(compile(ast.get_source_segment(imp_src, node), "importer.py", "exec"), ns)
        cb = ns["_check_import_circuit_breaker"]

        # Should block 0 rows or >80% drop when prev >= 100
        with self.assertRaises(ValueError):
            cb("SAP领料快照", 500, 0, force=False)
        with self.assertRaises(ValueError):
            cb("SAP领料快照", 500, 50, force=False)
        # Normal drop (<=80%) or small table or force=True should pass
        cb("SAP领料快照", 500, 450, force=False)
        cb("SAP领料快照", 20, 0, force=False)
        cb("SAP领料快照", 500, 0, force=True)

        # Full workbook test if pandas + openpyxl are installed
        if importlib.util.find_spec("pandas") and importlib.util.find_spec("openpyxl"):
            import openpyxl
            import server.services.importer as imp_mod
            with db_mod.db_write() as conn:
                conn.execute(
                    "INSERT INTO sap_stock_snapshot (sap_code, design_code, storage_loc, sap_qty, prev_sap_qty, unit, synced_at) "
                    "VALUES ('MAT_VANISHED', 'D_VAN', '1001', 5.0, 5.0, 'EA', '2026-12-15 18:00:00')"
                )
                conn.execute(
                    "INSERT INTO sap_stock_snapshot (sap_code, design_code, storage_loc, sap_qty, prev_sap_qty, unit, synced_at) "
                    "VALUES ('MAT_KEPT', 'D_KEPT', '1001', 8.0, 8.0, 'EA', '2026-12-15 18:00:00')"
                )
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "SAP Inventory"
            ws.append(["物料", "内控编码", "存储地点", "仓储地点的描述", "库存仓位", "非限制使用的库存", "基本计量单位"])
            ws.append(["MAT_KEPT", "D_KEPT", "1001", "主仓", "A1", 8, "EA"])
            xl = self.tmp_dir / "summary_zero_test.xlsx"
            wb.save(xl)
            res = imp_mod.import_material_summary_workbook(xl, force=False)
            self.assertEqual(res.get("inventory_zeroed"), 1)
            with db_mod.db_read() as conn:
                van = conn.execute("SELECT sap_qty, prev_sap_qty FROM sap_stock_snapshot WHERE sap_code='MAT_VANISHED'").fetchone()
                self.assertEqual((van["sap_qty"], van["prev_sap_qty"]), (0.0, 5.0))
                alert = conn.execute("SELECT unexplained_drop, alert_status FROM stock_variance_alert WHERE sap_code='MAT_VANISHED'").fetchone()
                self.assertEqual((alert["unexplained_drop"], alert["alert_status"]), (5.0, "OPEN"))

    def test_04_hot_backup_quick_check_and_metadata(self):
        if not importlib.util.find_spec("pandas"):
            # Test backup core SQLite quick_check directly without pandas
            dst_db = self.tmp_dir / "bak.db"
            s = sqlite3.connect(str(self.tmp_db))
            d = sqlite3.connect(str(dst_db))
            try:
                s.backup(d)
                self.assertEqual(d.execute("PRAGMA quick_check").fetchone()[0], "ok")
            finally:
                d.close()
                s.close()
            return

        import server.services.backup_service as bak_mod
        orig_base = bak_mod.BASE_DIR
        orig_db = bak_mod.DB_PATH
        orig_cfg = bak_mod.CONFIG_PATH
        try:
            bak_mod.BASE_DIR = self.tmp_dir
            bak_mod.DB_PATH = self.tmp_db
            bak_mod.CONFIG_PATH = self.tmp_dir / "config" / "app_config.json"
            bak_mod.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            sec_dir = self.tmp_dir / "sec_bak"
            bak_mod.save_config({"backup_dir": "backups", "secondary_backup_dir": str(sec_dir), "backup_keep_days": 30})
            res = bak_mod.perform_hot_backup("unit_test")
            self.assertEqual(res["quick_check"], "ok")
            self.assertTrue(res["secondary_synced"])
            self.assertTrue((Path(res["path"]) / "backup_meta.json").exists())
            items = bak_mod.list_backups()
            self.assertTrue(any(i["name"] == res["name"] and i["quick_check"] == "ok" and i["secondary_synced"] for i in items))
        finally:
            bak_mod.BASE_DIR = orig_base
            bak_mod.DB_PATH = orig_db
            bak_mod.CONFIG_PATH = orig_cfg

    def test_05_security_contracts_rate_limit_and_audit_coverage(self):
        main_src = (ROOT / "server" / "main.py").read_text(encoding="utf-8")
        # 1. No ?token= Query auth left in get_current_user
        self.assertIn("def get_current_user(authorization: Optional[str] = Header(default=None)) -> dict:", main_src)
        # 2. RotatingFileHandler configured
        self.assertIn("RotatingFileHandler", main_src)
        # 3. pending-poll filters terminal statuses
        pp_idx = main_src.find("def robot_sync_pending_poll")
        pp_block = main_src[pp_idx:pp_idx + 1800]
        self.assertGreaterEqual(pp_block.count("status NOT IN ('CANCELLED', 'EXPIRED', 'SUCCESS')"), 2)
        # 4. admin_audit_log wired across >= 10 admin operations
        self.assertGreaterEqual(main_src.count("_record_admin_audit("), 12)
        # 5. Login rate-limiter blocks after 5 failed attempts & clears on success
        class _FakeHTTPExc(Exception):
            def __init__(self, status_code, detail=""):
                super().__init__(detail)
                self.status_code = status_code
                self.detail = detail

        import logging as _lg
        import threading as _th
        ns = _extract_main_functions(
            {"_check_login_rate_limit", "_record_login_failure", "_clear_login_failures"},
            {
                "time": time,
                "HTTPException": _FakeHTTPExc,
                "logger": _lg.getLogger("test.auth"),
                "_LOGIN_FAIL_LOCK": _th.Lock(),
                "_LOGIN_FAIL_WINDOW_SEC": 300,
                "_LOGIN_FAIL_MAX": 5,
                "_LOGIN_FAIL_HISTORY": {},
            },
        )
        key = "10.0.0.1:tester"
        for _ in range(5):
            ns["_check_login_rate_limit"](key)
            ns["_record_login_failure"](key)
        with self.assertRaises(_FakeHTTPExc) as ctx:
            ns["_check_login_rate_limit"](key)
        self.assertEqual(ctx.exception.status_code, 429)
        ns["_clear_login_failures"](key)
        ns["_check_login_rate_limit"](key)

    def test_06_process_optimizations_sap_guard_age_and_variance_offset(self):
        class _FakeHTTPExc(Exception):
            def __init__(self, status_code, detail=""):
                super().__init__(str(detail))
                self.status_code = status_code
                self.detail = detail

        from datetime import datetime as _dt, timedelta as _td
        from typing import Optional as _Opt
        ns = _extract_main_functions(
            {"_ensure_applicant_sap_cred_for_dispatch", "_calc_unposted_age_days"},
            {"HTTPException": _FakeHTTPExc, "datetime": _dt, "Optional": _Opt},
        )
        ensure_sap = ns["_ensure_applicant_sap_cred_for_dispatch"]
        calc_age = ns["_calc_unposted_age_days"]

        # 1. Unbound user MUST be blocked in production (rpa_test_allow_default_sap_login=False)
        with db_mod.db_write() as conn:
            conn.execute(
                "INSERT INTO sys_user (id, username, password_hash, real_name, role, sap_username, sap_password_enc, is_active, created_at, updated_at) "
                "VALUES (10, 'u_unbound', 'x', '未绑用户', 'DESIGNER', '', '', 1, '2026-12-16 09:00:00', '2026-12-16 09:00:00')"
            )
            conn.execute(
                "INSERT INTO sys_user (id, username, password_hash, real_name, role, sap_username, sap_password_enc, is_active, created_at, updated_at) "
                "VALUES (11, 'u_bound', 'x', '已绑用户', 'DESIGNER', '3300PP999', 'enc_ok', 1, '2026-12-16 09:00:00', '2026-12-16 09:00:00')"
            )
            with self.assertRaises(_FakeHTTPExc) as ctx:
                ensure_sap(conn, 10, {"rpa_test_allow_default_sap_login": False})
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertEqual(ctx.exception.detail.get("code"), "MISSING_SAP_CRED")
            # Bound user passes
            ensure_sap(conn, 11, {"rpa_test_allow_default_sap_login": False})
            # Test override flag passes
            ensure_sap(conn, 10, {"rpa_test_allow_default_sap_login": True})

        # 2. Unposted age calculation
        d40 = (_dt.now() - _td(days=40)).strftime("%Y.%m.%d")
        d10 = (_dt.now() - _td(days=10)).strftime("%Y-%m-%d")
        self.assertGreaterEqual(calc_age(d40), 39)
        self.assertGreaterEqual(calc_age(d10), 9)
        self.assertIsNone(calc_age(""))

        # 3. SAP posted offset prevents false-positive stock_variance_alert
        if importlib.util.find_spec("pandas") and importlib.util.find_spec("openpyxl"):
            import openpyxl
            import server.services.importer as imp_mod
            with db_mod.db_write() as conn:
                conn.execute(
                    "INSERT INTO sap_stock_snapshot (sap_code, design_code, storage_loc, sap_qty, prev_sap_qty, unit, synced_at) "
                    "VALUES ('MAT_POSTED', 'D_POST', '1001', 10.0, 10.0, 'EA', '2026-12-15 18:00:00')"
                )
            wb = openpyxl.Workbook()
            ws_inv = wb.active
            ws_inv.title = "SAP Inventory"
            ws_inv.append(["物料", "内控编码", "存储地点", "仓储地点的描述", "库存仓位", "非限制使用的库存", "基本计量单位"])
            ws_inv.append(["MAT_POSTED", "D_POST", "1001", "主仓", "A1", 6, "EA"])
            ws_pk = wb.create_sheet(title="SAP Picking")
            ws_pk.append(["领料单号", "领料单行项目", "订单编号", "订单描述", "审批状态", "过账发货", "删除标识", "关闭状态", "申请人姓名", "申请部门名称", "创建者", "存储地点", "物料编号", "物料描述", "领料数量", "领料单过账数量", "单位", "移动类型", "物料凭证", "创建日期", "过账日期", "抬头备注"])
            ws_pk.append(["L999", "1", "100097593", "DESC", "批准", "X", "", "", "张三", "产品部", "U1", "1001", "MAT_POSTED", "Bolt", 4, 4, "EA", "261", "DOC1", "2026.12.16", "2026.12.16", ""])
            xl = self.tmp_dir / "summary_offset_test.xlsx"
            wb.save(xl)
            res = imp_mod.import_material_summary_workbook(xl, force=False)
            self.assertEqual(res.get("variance_alerts"), 0)
            with db_mod.db_read() as conn:
                cnt = conn.execute("SELECT COUNT(*) FROM stock_variance_alert WHERE sap_code='MAT_POSTED'").fetchone()[0]
                self.assertEqual(cnt, 0)

        # 4. Endpoint presence checks in main.py
        main_src = (ROOT / "server" / "main.py").read_text(encoding="utf-8")
        for ep in ("/api/picking/unposted/export", "/api/alerts/variance/batch-resolve", "/api/borrows/my-approved", "stock_missing_mdm"):
            self.assertIn(ep, main_src)


if __name__ == "__main__":
    unittest.main()

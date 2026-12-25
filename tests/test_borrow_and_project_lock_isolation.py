"""
Isolated tests for:
1. Per-project pending lock deduction (platform locks + SAP unposted linked locks) across all 5 quota call sites.
2. Automatic borrow replenishment: public pool direct refill -> delayed public pool auto-refill -> PO arrival coverage,
   with strict third-project protection and over-lending guard.
3. Borrow pick progress tracking & automatic hiding/reappearing of /api/borrows/my-approved banner.
4. General public-pool pending lock -> SAP posted auto-reconcile -> OA reject/cancel release lifecycle.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TMP_DIR = Path(tempfile.mkdtemp(prefix="pmcs_borrow_lock_test_"))
os.environ["PMCS_DB_PATH"] = str(TMP_DIR / "test.db")
os.environ["PMCS_CONFIG_PATH"] = str(TMP_DIR / "config.json")
os.environ["PMCS_SECRET_KEY_PATH"] = str(TMP_DIR / "secret.key")

from fastapi import HTTPException  # noqa: E402
from server import database as db  # noqa: E402
from server import main  # noqa: E402
from server.services import approval_sync  # noqa: E402


class TestBorrowAndProjectLockIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        with db.db_write() as conn:
            ts = db.now_str()
            # Ensure designer user exists
            conn.execute(
                """
                INSERT OR IGNORE INTO sys_user
                (username, password_hash, real_name, dept, role, sap_username, sap_client, is_active, created_at, updated_at)
                VALUES ('huqiang', ?, '胡强', '研发部', 'DESIGNER', 'HQ_SAP', '800', 1, ?, ?)
                """,
                (db.hash_login_password("123456"), ts, ts),
            )
            cls.admin = dict(conn.execute("SELECT * FROM sys_user WHERE username='admin'").fetchone())
            cls.designer = dict(conn.execute("SELECT * FROM sys_user WHERE username='huqiang'").fetchone())

    def setUp(self):
        with db.db_write() as conn:
            for tbl in (
                "mdm_material_map",
                "sap_stock_snapshot",
                "sap_po_open",
                "sap_picking_records",
                "project_reservation",
                "borrow_request",
                "issue_permit",
                "sap_rpa_queue",
                "reservation_change_log",
                "issue_audit_trail",
            ):
                conn.execute(f"DELETE FROM {tbl}")

    def _seed_material(self, sap_code: str, design_code: str, sap_qty: float, loc: str = "1001"):
        ts = db.now_str()
        with db.db_write() as conn:
            conn.execute(
                """
                INSERT INTO mdm_material_map (sap_code, design_code, mdm_code, material_name, unit, part_type, control_level, updated_at)
                VALUES (?, ?, ?, ?, '件', '外购件', 'A', ?)
                """,
                (sap_code, design_code, sap_code, f"测试物料-{design_code}", ts),
            )
            conn.execute(
                """
                INSERT INTO sap_stock_snapshot (sap_code, storage_loc, sap_qty, bin_loc, storage_desc, synced_at)
                VALUES (?, ?, ?, 'A-01', '键合原材料库', ?)
                """,
                (sap_code, loc, sap_qty, ts),
            )

    def _seed_resv(self, proj: str, sap_code: str, qty: float, loc: str = "1001", priority: int = 1, arr: float = 0.0):
        ts = db.now_str()
        with db.db_write() as conn:
            conn.execute(
                """
                INSERT INTO project_reservation
                (project_code, sap_code, storage_loc, target_qty, consumed_qty, remaining_qty, arrived_locked_qty, borrow_deferred_qty, lock_source, priority, remark, updated_by, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?, 0, 'MANUAL', ?, '', 'admin', ?)
                """,
                (proj, sap_code, loc, qty, qty, arr, priority, ts),
            )

    def _seed_po(self, proj: str, sap_code: str, open_qty: float, oa_no: str = "OA-001"):
        ts = db.now_str()
        with db.db_write() as conn:
            conn.execute(
                """
                INSERT INTO sap_po_open (project_code, oa_no, sap_code, design_code, open_qty, contract_delivery, synced_at)
                VALUES (?, ?, ?, '', ?, '2027-01-10', ?)
                """,
                (proj, oa_no, sap_code, open_qty, ts),
            )

    def test_01_real_borrow_no_double_pick_and_banner_autohide(self):
        """Real case: SAP=8, HB=8, PO(HB)=3 -> HB->FB x1 -> FB submits 1 -> FB 2nd submit BLOCKED, HB=7 protected, banner hidden."""
        sap = "1212110000819"
        des = "0740-60200-024-T01"
        self._seed_material(sap, des, 8.0)
        self._seed_resv("HB", sap, 8.0)
        self._seed_po("HB", sap, 3.0, "OA-HB-01")

        # 1. Designer applies borrow HB -> FB x 1
        main.apply_borrow(
            main.BorrowApplyReq(from_project="HB", to_project="FB", sap_code=sap, storage_loc="1001", req_qty=1.0, reason="紧急借用"),
            user=self.designer,
        )
        with db.db_read() as conn:
            bid = conn.execute("SELECT id FROM borrow_request ORDER BY id DESC LIMIT 1").fetchone()["id"]

        # 2. Admin approves borrow (automatic mode: public pool=0 -> HB keeps target=8 with deferred=1, FB gets 1)
        rev = main.review_borrow(bid, main.BorrowReviewReq(action="APPROVE", approve_note="同意"), admin=self.admin)
        self.assertTrue(rev["ok"])
        self.assertEqual(rev["public_cover"], 0.0)
        self.assertEqual(rev["lender_gap"], 1.0)

        with db.db_read() as conn:
            q_fb = main.compute_material_quota(conn, sap, "1001", "FB")
            q_hb = main.compute_material_quota(conn, sap, "1001", "HB")
        self.assertEqual(q_fb["max_for_project"], 1.0)
        self.assertEqual(q_hb["max_for_project"], 7.0)
        self.assertEqual(q_hb["own_reserved"], 8.0)
        self.assertEqual(q_hb["free_pool"], 0.0)

        # Reservation list shows HB as '在途可覆盖' (shortage=1, open_po=3)
        resv_list = main.list_reservations(storage_loc="1001", user=self.admin)["items"]
        by_p = {r["project_code"]: r for r in resv_list}
        self.assertEqual(by_p["HB"]["kit_status"], "在途可覆盖")
        self.assertEqual(by_p["HB"]["allocated_stock"], 7.0)
        self.assertEqual(by_p["FB"]["allocated_stock"], 1.0)

        # Banner shows unpicked borrow
        my_app = main.list_my_approved_borrows(days=14, user=self.designer)["items"]
        self.assertEqual(len(my_app), 1)
        self.assertEqual(my_app[0]["remaining_borrow_qty"], 1.0)
        self.assertFalse(my_app[0]["is_picked"])

        # 3. Designer submits 1st picking permit for FB x 1 (DRAFT / LOCKED pending OA)
        p1 = main.apply_issue_permit(
            main.PermitApplyReq(
                project_code="FB",
                code=des,
                storage_loc="1001",
                req_qty=1.0,
                order_no="100097593",
                auto_dispatch_sap=False, confirm_duplicate=True,
                remark=f"特批借调#{bid}(HB→FB)",
            ),
            user=self.designer,
        )
        p1_no = p1["permit_no"]

        # 4. Verify quota across ALL views: FB max_for_project MUST be 0, HB MUST stay 7!
        with db.db_read() as conn:
            q_fb2 = main.compute_material_quota(conn, sap, "1001", "FB")
            q_hb2 = main.compute_material_quota(conn, sap, "1001", "HB")
        self.assertEqual(q_fb2["max_for_project"], 0.0)
        self.assertEqual(q_fb2["own_pending_lock"], 1.0)
        self.assertEqual(q_hb2["max_for_project"], 7.0)
        self.assertEqual(q_hb2["own_allocated_stock"], 7.0)

        s_all = main.search_materials(q=des, storage_loc="1001", project_code="", user=self.admin)["items"][0]
        self.assertEqual(s_all["available_physical"], 7.0)
        self.assertEqual(s_all["total_reserved"], 8.0)
        self.assertEqual(s_all["other_reserved"], 8.0)

        s_fb = main.search_materials(q=des, storage_loc="1001", project_code="FB", user=self.designer)["items"][0]
        self.assertEqual(s_fb["max_for_project"], 0.0)
        self.assertEqual(s_fb["own_pending_lock"], 1.0)
        self.assertEqual(s_fb["own_reserved"], 0.0)

        sug_fb = main.suggest_materials(q=des, storage_loc="1001", project_code="FB", user=self.designer)["items"][0]
        self.assertEqual(sug_fb["max_for_project"], 0.0)
        self.assertEqual(sug_fb["own_pending_lock"], 1.0)

        resv_list2 = main.list_reservations(storage_loc="1001", user=self.admin)["items"]
        by_p2 = {r["project_code"]: r for r in resv_list2}
        self.assertEqual(by_p2["FB"]["kit_status"], "现货充足")
        self.assertEqual(by_p2["FB"]["pending_lock_qty"], 1.0)
        self.assertEqual(by_p2["FB"]["effective_consumed_qty"], 1.0)
        self.assertEqual(by_p2["FB"]["effective_remaining_qty"], 0.0)
        self.assertEqual(by_p2["FB"]["net_physical_stock"], 7.0)
        self.assertEqual(by_p2["HB"]["net_physical_stock"], 7.0)
        self.assertEqual(by_p2["HB"]["target_qty"], 8.0)
        self.assertEqual(by_p2["HB"]["effective_consumed_qty"], 0.0)
        self.assertEqual(by_p2["HB"]["allocated_stock"], 7.0)
        self.assertEqual(by_p2["HB"]["kit_status"], "在途可覆盖")

        # 5. Duplicate 2nd FB x 1 submission MUST be BLOCKED!
        with self.assertRaises(HTTPException) as ctx:
            main.apply_issue_permit(
                main.PermitApplyReq(
                    project_code="FB",
                    code=des,
                    storage_loc="1001",
                    req_qty=1.0,
                    order_no="100097593",
                    auto_dispatch_sap=False, confirm_duplicate=True,
                ),
                user=self.designer,
            )
        self.assertEqual(ctx.exception.status_code, 400)

        # 6. Banner auto-hides & borrow list shows is_picked=True
        self.assertEqual(len(main.list_my_approved_borrows(days=14, user=self.designer)["items"]), 0)
        b_list = main.list_borrows(status="ALL", user=self.admin)["items"]
        self.assertTrue(b_list[0]["is_picked"])
        self.assertEqual(b_list[0]["picked_qty"], 1.0)

        # 7. Simulate SAP picking sync pulling p1 into sap_picking_records (is_unposted_active=1): Part B attribution must still block FB!
        with db.db_write() as conn:
            conn.execute("UPDATE issue_permit SET status='QUEUED', sap_pick_no='L26122500501' WHERE permit_no=?", (p1_no,))
            conn.execute(
                """
                INSERT INTO sap_picking_records
                (pick_no, sap_code, storage_loc, pick_qty, approval_status, posted_flag, deleted_flag, is_unposted_active, create_date, synced_at)
                VALUES ('L26122500501', ?, '1001', 1.0, '准备中', '', '', 1, '2026-12-25', ?)
                """,
                (sap, db.now_str()),
            )
        with db.db_read() as conn:
            q_fb3 = main.compute_material_quota(conn, sap, "1001", "FB")
            q_hb3 = main.compute_material_quota(conn, sap, "1001", "HB")
        self.assertEqual(q_fb3["max_for_project"], 0.0)
        self.assertEqual(q_fb3["own_pending_lock"], 1.0)
        self.assertEqual(q_hb3["max_for_project"], 7.0)

        # 8. Simulate OA reject -> SAP picking becomes inactive -> FB immediately recovers 1 & banner reappears!
        with db.db_write() as conn:
            conn.execute("UPDATE sap_picking_records SET approval_status='拒绝', is_unposted_active=0 WHERE pick_no='L26122500501'")
            conn.execute("UPDATE issue_permit SET sap_approval_status='拒绝' WHERE permit_no=?", (p1_no,))
        with db.db_read() as conn:
            q_fb4 = main.compute_material_quota(conn, sap, "1001", "FB")
        self.assertEqual(q_fb4["max_for_project"], 1.0)
        self.assertEqual(len(main.list_my_approved_borrows(days=14, user=self.designer)["items"]), 1)

    def test_02_public_pool_direct_and_delayed_auto_refill(self):
        """Public pool has stock -> directly refills lender; public pool arrives later -> Step 3 auto-refills lender."""
        sap1 = "1212110001001"
        self._seed_material(sap1, "DES-PUB-1", 9.0)
        self._seed_resv("HB", sap1, 8.0)

        main.apply_borrow(
            main.BorrowApplyReq(from_project="HB", to_project="FB", sap_code=sap1, storage_loc="1001", req_qty=1.0),
            user=self.designer,
        )
        with db.db_read() as conn:
            bid1 = conn.execute("SELECT id FROM borrow_request ORDER BY id DESC LIMIT 1").fetchone()["id"]
        rev1 = main.review_borrow(bid1, main.BorrowReviewReq(action="APPROVE"), admin=self.admin)
        self.assertEqual(rev1["public_cover"], 1.0)
        self.assertEqual(rev1["lender_gap"], 0.0)

        with db.db_read() as conn:
            q_hb = main.compute_material_quota(conn, sap1, "1001", "HB")
            q_fb = main.compute_material_quota(conn, sap1, "1001", "FB")
        self.assertEqual(q_hb["own_allocated_stock"], 8.0)
        self.assertEqual(q_fb["own_allocated_stock"], 1.0)
        self.assertEqual(q_hb["free_pool"], 0.0)

        # Delayed public pool arrival: start at sap=8, borrow 1 -> HB=7, then stock increases to 9 -> HB auto-refills to 8!
        sap2 = "1212110001002"
        self._seed_material(sap2, "DES-PUB-2", 8.0)
        self._seed_resv("HB", sap2, 8.0)
        main.apply_borrow(
            main.BorrowApplyReq(from_project="HB", to_project="FB", sap_code=sap2, storage_loc="1001", req_qty=1.0),
            user=self.designer,
        )
        with db.db_read() as conn:
            bid2 = conn.execute("SELECT id FROM borrow_request ORDER BY id DESC LIMIT 1").fetchone()["id"]
        main.review_borrow(bid2, main.BorrowReviewReq(action="APPROVE"), admin=self.admin)

        with db.db_read() as conn:
            self.assertEqual(main.compute_material_quota(conn, sap2, "1001", "HB")["own_allocated_stock"], 7.0)
        # Stock rises 8 -> 9 (1 free unit arrives)
        with db.db_write() as conn:
            conn.execute("UPDATE sap_stock_snapshot SET sap_qty=9.0 WHERE sap_code=?", (sap2,))
        with db.db_read() as conn:
            q_hb_after = main.compute_material_quota(conn, sap2, "1001", "HB")
        self.assertEqual(q_hb_after["own_allocated_stock"], 8.0)
        self.assertEqual(q_hb_after["free_pool"], 0.0)

    def test_03_third_project_protected_and_overlend_blocked(self):
        """HB lends 1 to FB when SAP=13, HB=8, PC=5: PC MUST keep all 5, HB drops to 7, and MC cannot over-borrow 8 from HB."""
        sap = "1212110002001"
        self._seed_material(sap, "DES-PC-1", 13.0)
        self._seed_resv("HB", sap, 8.0, priority=1)
        self._seed_resv("PC", sap, 5.0, priority=1)

        main.apply_borrow(
            main.BorrowApplyReq(from_project="HB", to_project="FB", sap_code=sap, storage_loc="1001", req_qty=1.0),
            user=self.designer,
        )
        with db.db_read() as conn:
            bid = conn.execute("SELECT id FROM borrow_request ORDER BY id DESC LIMIT 1").fetchone()["id"]
        main.review_borrow(bid, main.BorrowReviewReq(action="APPROVE"), admin=self.admin)

        with db.db_read() as conn:
            q_fb = main.compute_material_quota(conn, sap, "1001", "FB")
            q_hb = main.compute_material_quota(conn, sap, "1001", "HB")
            q_pc = main.compute_material_quota(conn, sap, "1001", "PC")
        self.assertEqual(q_fb["own_allocated_stock"], 1.0)
        self.assertEqual(q_hb["own_allocated_stock"], 7.0)
        self.assertEqual(q_pc["own_allocated_stock"], 5.0)
        self.assertEqual(q_pc["free_pool"], 0.0)

        # Over-lending guard: MC tries to borrow 8 from HB (HB only has 7 allocated left) -> MUST fail!
        main.apply_borrow(
            main.BorrowApplyReq(from_project="HB", to_project="MC", sap_code=sap, storage_loc="1001", req_qty=8.0),
            user=self.designer,
        )
        with db.db_read() as conn:
            bid_over = conn.execute("SELECT id FROM borrow_request ORDER BY id DESC LIMIT 1").fetchone()["id"]
        with self.assertRaises(HTTPException) as ctx:
            main.review_borrow(bid_over, main.BorrowReviewReq(action="APPROVE"), admin=self.admin)
        self.assertEqual(ctx.exception.status_code, 400)

    def test_04_general_pool_pending_lock_post_and_cancel_lifecycle(self):
        """8 in stock, submit 2 pending -> next person can pick 6; post -> stays 6; cancel -> recovers to 8."""
        sap = "1212110003001"
        des = "DES-POOL-1"
        self._seed_material(sap, des, 8.0)

        p1 = main.apply_issue_permit(
            main.PermitApplyReq(project_code="HB", code=des, storage_loc="1001", req_qty=2.0, order_no="ORD-1", auto_dispatch_sap=False, confirm_duplicate=True),
            user=self.designer,
        )
        with db.db_read() as conn:
            self.assertEqual(main.compute_material_quota(conn, sap, "1001", "FB")["max_for_project"], 6.0)
        # Picking 7 must fail
        with self.assertRaises(HTTPException):
            main.apply_issue_permit(
                main.PermitApplyReq(project_code="FB", code=des, storage_loc="1001", req_qty=7.0, order_no="ORD-2", auto_dispatch_sap=False, confirm_duplicate=True),
                user=self.designer,
            )
        # Cancel p1 -> recovers to 8
        main.cancel_permit(p1["permit_no"], user=self.designer)
        with db.db_read() as conn:
            self.assertEqual(main.compute_material_quota(conn, sap, "1001", "FB")["max_for_project"], 8.0)

        # Re-submit 2, simulate SAP posting (sap_qty 8 -> 6, posted_flag='X') + auto_reconcile -> available stays 6
        p2 = main.apply_issue_permit(
            main.PermitApplyReq(project_code="HB", code=des, storage_loc="1001", req_qty=2.0, order_no="ORD-1", auto_dispatch_sap=False, confirm_duplicate=True),
            user=self.designer,
        )
        with db.db_write() as conn:
            conn.execute("UPDATE issue_permit SET status='QUEUED', sap_pick_no='L26122500999' WHERE permit_no=?", (p2["permit_no"],))
            conn.execute("UPDATE sap_stock_snapshot SET sap_qty=6.0 WHERE sap_code=?", (sap,))
            conn.execute(
                """
                INSERT INTO sap_picking_records
                (pick_no, sap_code, storage_loc, pick_qty, posted_qty, approval_status, posted_flag, deleted_flag, is_unposted_active, create_date, synced_at)
                VALUES ('L26122500999', ?, '1001', 2.0, 2.0, '批准', 'X', '', 0, '2026-12-25', ?)
                """,
                (sap, db.now_str()),
            )
        stats = approval_sync.sync_approval_from_picking_records()
        self.assertGreaterEqual(stats["posted_reconciled"], 1)
        with db.db_read() as conn:
            p2_row = conn.execute("SELECT status FROM issue_permit WHERE permit_no=?", (p2["permit_no"],)).fetchone()
            self.assertEqual(p2_row["status"], "SUCCESS")
            self.assertEqual(main.compute_material_quota(conn, sap, "1001", "FB")["max_for_project"], 6.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

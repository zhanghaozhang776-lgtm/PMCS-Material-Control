import io
import os
import sys
import tempfile
import time
from pathlib import Path

from fastapi import HTTPException, UploadFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Strictly isolate DB / config / secret key into a fresh temp directory
_TMP_DIR = Path(tempfile.mkdtemp(prefix="pmcs_test_print_reconcile_"))
os.environ["PMCS_DB_PATH"] = str(_TMP_DIR / "test_pmcs.db")
os.environ["PMCS_CONFIG_PATH"] = str(_TMP_DIR / "test_config.json")
os.environ["PMCS_SECRET_KEY_PATH"] = str(_TMP_DIR / "test_secret.key")

from server.database import db_read, db_write, init_db, now_str  # noqa: E402
from server.services.approval_sync import sync_approval_from_picking_records  # noqa: E402
from server.main import (  # noqa: E402
    PrintRequestReviewReq,
    RobotHeartbeatReq,
    RobotPaperPrintReportReq,
    _count_pdf_pages,
    _ensure_print_center_default_perms,
    cancel_print_request,
    create_print_request,
    get_print_request_detail,
    get_print_request_print_status,
    get_role_permissions,
    list_print_requests,
    preview_print_request_pdf,
    review_print_request,
    robot_sync_download_cached_pdf,
    robot_sync_heartbeat,
    robot_sync_pending_paper_print,
    robot_sync_report_paper_print,
    trigger_print_request_paper,
)


def _make_fake_pdf(page_count: int = 3, pad_bytes: int = 1200) -> bytes:
    kids = " ".join(f"{3 + i} 0 R" for i in range(page_count))
    parts = [
        b"%PDF-1.4\n",
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        f"2 0 obj << /Type /Pages /Kids [{kids}] /Count {page_count} >> endobj\n".encode("ascii"),
    ]
    for i in range(page_count):
        parts.append(f"{3 + i} 0 obj << /Type /Page /Parent 2 0 R >> endobj\n".encode("ascii"))
    parts.append(b"%%EOF\n")
    raw = b"".join(parts)
    if len(raw) < pad_bytes:
        raw += b"% " + (b"X" * (pad_bytes - len(raw))) + b"\n"
    return raw


def _make_upload(filename: str, raw: bytes) -> UploadFile:
    return UploadFile(filename=filename, file=io.BytesIO(raw))


def _assert_http_err(fn, status_code: int, substr: str):
    try:
        fn()
    except HTTPException as exc:
        assert exc.status_code == status_code, f"Expected {status_code}, got {exc.status_code}: {exc.detail}"
        assert substr in str(exc.detail), f"Expected {substr!r} in {exc.detail!r}"
        return
    raise AssertionError(f"Expected HTTPException {status_code} containing {substr!r}, but succeeded")


def _seed_users() -> tuple[dict, dict, dict]:
    init_db()
    _ensure_print_center_default_perms()
    ts = now_str()
    with db_write() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO sys_user (username, password_hash, real_name, dept, role, is_active, created_at, updated_at)
            VALUES
            ('designer1', 'x', '张设计师', '研发一部', 'DESIGNER', 1, ?, ?),
            ('designer2', 'x', '李设计师', '研发二部', 'DESIGNER', 1, ?, ?)
            """,
            (ts, ts, ts, ts),
        )
        admin = dict(conn.execute("SELECT * FROM sys_user WHERE username='admin'").fetchone())
        d1 = dict(conn.execute("SELECT * FROM sys_user WHERE username='designer1'").fetchone())
        d2 = dict(conn.execute("SELECT * FROM sys_user WHERE username='designer2'").fetchone())
    return admin, d1, d2


def test_auto_reconcile():
    ts = now_str()
    with db_write() as conn:
        # Project reservation for FB / 12120001 / 1001 (target=30, remaining=30)
        conn.execute(
            """
            INSERT OR REPLACE INTO project_reservation
            (project_code, sap_code, storage_loc, target_qty, consumed_qty, remaining_qty, priority, remark, updated_by, updated_at)
            VALUES ('FB', '12120001', '1001', 30, 0, 30, 1, 'auto-reconcile-test', 'admin', ?),
                   ('FB', '12120002', '1001', 15, 0, 15, 1, 'partial-post-test', 'admin', ?)
            """,
            (ts, ts),
        )
        # Flow with 2 lines on same sap_pick_no L26122400174:
        # Line 1 posted (posted_flag='X', posted_qty=10), Line 2 still unposted!
        conn.execute(
            """
            INSERT INTO issue_permit (
                permit_no, project_code, sap_code, design_code, material_name, storage_loc, req_qty,
                applicant_id, applicant_name, status, sap_pick_no, sap_approval_status, rpa_batch_id, created_at, updated_at
            ) VALUES
            ('PM-AUTO-1', 'FB', '12120001', 'D-001', 'Mat1', '1001', 10, 1, '张设计师', 'QUEUED', 'L26122400174', '批准', 'FL202612240001', ?, ?),
            ('PM-AUTO-2', 'FB', '12120002', 'D-002', 'Mat2', '1001', 5, 1, '张设计师', 'QUEUED', 'L26122400174', '批准', 'FL202612240001', ?, ?)
            """,
            (ts, ts, ts, ts),
        )
        conn.execute(
            """
            INSERT INTO sap_picking_records (
                pick_no, pick_item, approval_status, posted_flag, deleted_flag, closed_flag,
                storage_loc, sap_code, pick_qty, posted_qty, material_doc, is_unposted_active, synced_at
            ) VALUES
            ('L26122400174', '00001', '批准', 'X', '', '', '1001', '12120001', 10, 10, '4900112233', 0, ?),
            ('L26122400174', '00002', '批准', '', '', '', '1001', '12120002', 5, 0, '', 1, ?)
            """,
            (ts, ts),
        )

    # First sync: Line 1 auto-reconciles, Line 2 stays open!
    res1 = sync_approval_from_picking_records()
    assert res1["posted_reconciled"] == 1, res1
    with db_read() as conn:
        p1 = dict(conn.execute("SELECT * FROM issue_permit WHERE permit_no='PM-AUTO-1'").fetchone())
        p2 = dict(conn.execute("SELECT * FROM issue_permit WHERE permit_no='PM-AUTO-2'").fetchone())
        r1 = dict(conn.execute("SELECT * FROM project_reservation WHERE sap_code='12120001'").fetchone())
        r2 = dict(conn.execute("SELECT * FROM project_reservation WHERE sap_code='12120002'").fetchone())
    assert p1["status"] == "SUCCESS" and p1["sap_doc_no"] == "4900112233"
    assert p2["status"] == "QUEUED"
    assert r1["consumed_qty"] == 10.0 and r1["remaining_qty"] == 20.0
    assert r2["consumed_qty"] == 0.0 and r2["remaining_qty"] == 15.0

    # Idempotency: re-running sync MUST NOT double-deduct Line 1!
    res_idem = sync_approval_from_picking_records()
    assert res_idem["posted_reconciled"] == 0
    with db_read() as conn:
        r1_again = dict(conn.execute("SELECT * FROM project_reservation WHERE sap_code='12120001'").fetchone())
    assert r1_again["consumed_qty"] == 10.0 and r1_again["remaining_qty"] == 20.0

    # Now Line 2 posts in SAP -> auto-reconciles Line 2 as well!
    with db_write() as conn:
        conn.execute(
            "UPDATE sap_picking_records SET posted_flag='X', posted_qty=5, material_doc='4900112299', is_unposted_active=0 WHERE pick_no='L26122400174' AND sap_code='12120002'"
        )
    res2 = sync_approval_from_picking_records()
    assert res2["posted_reconciled"] == 1
    with db_read() as conn:
        p2_after = dict(conn.execute("SELECT * FROM issue_permit WHERE permit_no='PM-AUTO-2'").fetchone())
        r2_after = dict(conn.execute("SELECT * FROM project_reservation WHERE sap_code='12120002'").fetchone())
    assert p2_after["status"] == "SUCCESS" and p2_after["sap_doc_no"] == "4900112299"
    assert r2_after["consumed_qty"] == 5.0 and r2_after["remaining_qty"] == 10.0
    print("[PASS] 1. Line-level & full SAP auto-reconciliation + idempotency verified")


def test_print_center(admin: dict, d1: dict, d2: dict):
    # Verify default permissions include print-center for DESIGNER
    assert "print-center" in get_role_permissions("DESIGNER")

    # Verify PDF page counting
    assert _count_pdf_pages(_make_fake_pdf(12)) == 12
    assert _count_pdf_pages(_make_fake_pdf(55)) == 55

    # Reject non-PDF file
    _assert_http_err(
        lambda: create_print_request(
            file=_make_upload("spec.docx", b"PK\x03\x04fake"),
            title="非法格式",
            project_code="HB",
            copies=1,
            purpose="测试",
            user=d1,
        ),
        400,
        "PDF",
    )

    # Reject >50 pages for designer
    _assert_http_err(
        lambda: create_print_request(
            file=_make_upload("huge.pdf", _make_fake_pdf(55)),
            title="超大文档",
            project_code="HB",
            copies=1,
            purpose="测试超页",
            user=d1,
        ),
        400,
        "50 页",
    )

    # Admin CAN submit >50 pages (up to 200 pages)
    adm_big = create_print_request(
        file=_make_upload("big_admin.pdf", _make_fake_pdf(60)),
        title="管理员代提大手册",
        project_code="HB",
        copies=1,
        purpose="超大文件管理员代提",
        user=admin,
    )
    assert adm_big["ok"] is True and adm_big["page_count"] == 60

    # Designer1 submits valid 4-page PDF (2 copies)
    sub = create_print_request(
        file=_make_upload("drawing_v2.pdf", _make_fake_pdf(4, pad_bytes=500)),  # also verifies <1024 byte auto-padding
        title="HB装配图纸V2",
        project_code="HB",
        copies=2,
        purpose="产线装配核对",
        user=d1,
    )
    req_no = sub["request_no"]
    assert req_no.startswith("PRT") and sub["page_count"] == 4
    print("[PASS] 2. Print request upload validation (PDF-only, page limit, admin override) verified")

    # Visibility & authorization isolation: d2 CANNOT see or preview d1's request; robot CANNOT download unapproved PDF!
    assert len(list_print_requests(user=d2)["items"]) == 0
    _assert_http_err(lambda: get_print_request_detail(req_no, user=d2), 403, "无权")
    _assert_http_err(lambda: preview_print_request_pdf(req_no, user=d2), 403, "无权")
    _assert_http_err(lambda: robot_sync_download_cached_pdf(req_no, _ok=True), 403, "审批通过")
    _assert_http_err(lambda: trigger_print_request_paper(req_no, user=d1), 400, "审批通过")
    print("[PASS] 3. Strict approval gate & designer privacy isolation verified")

    # Simulate remote robot online via real heartbeat endpoint
    robot_sync_heartbeat(RobotHeartbeatReq(robot_id="skzb39-test", hostname="skzb39"), _ok=True)

    # Admin reviews: APPROVE (only approve, print_now=False) -> Designer triggers first print (Scheme A)
    rev = review_print_request(
        req_no,
        PrintRequestReviewReq(decision="APPROVE", approve_note="图纸内容核对无误，同意打印", print_now=False),
        admin=admin,
    )
    assert rev["status"] == "APPROVED" and rev["print_dispatched"] is False

    # Now designer1 triggers print (first print allowed in Scheme A)
    p_res = trigger_print_request_paper(req_no, user=d1)
    assert p_res["ok"] is True and p_res["status"] == "QUEUED"

    # Robot polls pending-paper-print -> sees PRT_F01 job with need_fetch_pdf=False & copies=2
    pending = robot_sync_pending_paper_print(_ok=True)
    job_key_1 = f"{req_no}_F01"
    matched = [x for x in pending["items"] if x["sap_pick_no"] == job_key_1]
    assert len(matched) == 1 and matched[0]["need_fetch_pdf"] is False and matched[0]["copies"] == 2

    # Robot downloads approved PDF cleanly (padded >= 1024 bytes)
    fresp = robot_sync_download_cached_pdf(job_key_1, _ok=True)
    assert Path(fresp.path).stat().st_size >= 1024

    # Robot reports PRINTED -> print_count becomes 1, status PRINTED, log recorded
    robot_sync_report_paper_print(
        RobotPaperPrintReportReq(
            sap_pick_no=job_key_1,
            status="PRINTED",
            printer_name="HP LaserJet Pro M402-M403 PCL 6",
            message="已成功出纸 4 页 × 2 份",
        ),
        _ok=True,
    )
    st_after = get_print_request_print_status(req_no, user=d1)
    assert st_after["status"] == "PRINTED" and st_after["print_count"] == 1
    print("[PASS] 4. Scheme A approve -> designer print -> robot download/print/report verified")

    # Scheme A guard: designer CANNOT re-print a 2nd time, MUST contact admin; admin CAN reprint!
    _assert_http_err(lambda: trigger_print_request_paper(req_no, user=d1), 400, "首次打印")
    reprint_res = trigger_print_request_paper(req_no, user=admin)
    assert reprint_res["ok"] is True
    robot_sync_report_paper_print(
        RobotPaperPrintReportReq(
            sap_pick_no=job_key_1,
            status="PRINTED",
            printer_name="HP LaserJet Pro M402-M403 PCL 6",
            message="管理员补打完成",
        ),
        _ok=True,
    )
    det = get_print_request_detail(req_no, user=admin)
    assert det["item"]["print_count"] == 2
    log_actions = [x["action_type"] for x in det["logs"]]
    for expected in ("提交申请", "审批通过", "下发打印", "管理员补打", "出纸成功"):
        assert expected in log_actions, f"Missing {expected} in {log_actions}"
    print("[PASS] 5. Designer 1-time limit + Admin reprint + full traceability log verified")

    # Approve-and-print-now flow + Reject + Cancel flows
    sub2 = create_print_request(
        file=_make_upload("bom_check.pdf", _make_fake_pdf(2)),
        title="核对清单",
        project_code="FB",
        copies=1,
        purpose="现场核对",
        user=d1,
    )
    rev_now = review_print_request(
        sub2["request_no"],
        PrintRequestReviewReq(decision="APPROVE", approve_note="同意并直打", print_now=True),
        admin=admin,
    )
    assert rev_now["print_dispatched"] is True

    sub3 = create_print_request(
        file=_make_upload("wrong.pdf", _make_fake_pdf(3)),
        title="错版图纸",
        project_code="FB",
        copies=1,
        purpose="误传",
        user=d1,
    )
    cancel_res = cancel_print_request(sub3["request_no"], user=d1)
    assert cancel_res["ok"] is True

    sub4 = create_print_request(
        file=_make_upload("reject_me.pdf", _make_fake_pdf(3)),
        title="无关材料",
        project_code="",
        copies=1,
        purpose="私用",
        user=d1,
    )
    _assert_http_err(
        lambda: review_print_request(sub4["request_no"], PrintRequestReviewReq(decision="REJECT", approve_note=""), admin=admin),
        400,
        "驳回原因",
    )
    rej_res = review_print_request(
        sub4["request_no"],
        PrintRequestReviewReq(decision="REJECT", approve_note="非工作资料不予打印"),
        admin=admin,
    )
    assert rej_res["status"] == "REJECTED"
    print("[PASS] 6. Approve-and-print-now, self-cancel, and mandatory-reason reject verified")

    # 7. Multi-PDF bundle: limits check (11 files blocked, combined 60 pages blocked) + 3-PDF sequential print + partial retry + single-file admin reprint
    _assert_http_err(
        lambda: create_print_request(
            files=[_make_upload(f"f{i}.pdf", _make_fake_pdf(1)) for i in range(11)],
            title="超数量测试",
            project_code="HB",
            copies=1,
            purpose="测试",
            user=d1,
        ),
        400,
        "10 个",
    )
    _assert_http_err(
        lambda: create_print_request(
            files=[_make_upload(f"big{i}.pdf", _make_fake_pdf(20)) for i in range(3)],
            title="合计超页测试",
            project_code="HB",
            copies=1,
            purpose="测试",
            user=d1,
        ),
        400,
        "50 页",
    )

    multi = create_print_request(
        files=[
            _make_upload("01_装配图.pdf", _make_fake_pdf(3)),
            _make_upload("02_BOM清单.pdf", _make_fake_pdf(5)),
            _make_upload("03_检验卡.pdf", _make_fake_pdf(2)),
        ],
        copies_json="[2, 1, 3]",
        title="HB 资料打包",
        project_code="HB",
        purpose="产线整套资料",
        user=d1,
    )
    m_no = multi["request_no"]
    assert multi["file_count"] == 3 and multi["page_count"] == 10

    # Unapproved sub-file blocked on robot sync download
    _assert_http_err(lambda: robot_sync_download_cached_pdf(f"{m_no}_F02", _ok=True), 403, "审批通过")

    # Admin reviews & approves (only approve), then previews file #2 by file_id
    det_m = get_print_request_detail(m_no, user=admin)
    assert len(det_m["files"]) == 3
    f2_id = det_m["files"][1]["id"]
    p_resp2 = preview_print_request_pdf(m_no, file_id=f2_id, user=admin)
    assert Path(p_resp2.path).exists()

    review_print_request(m_no, PrintRequestReviewReq(decision="APPROVE", approve_note="3份全部通过", print_now=False), admin=admin)

    # Designer triggers whole-bundle print -> 3 jobs enqueued in exact order F01, F02, F03
    tr_m = trigger_print_request_paper(m_no, user=d1)
    assert tr_m["dispatched_count"] == 3
    pend_m = [x for x in robot_sync_pending_paper_print(_ok=True)["items"] if x["sap_pick_no"].startswith(m_no)]
    assert [x["sap_pick_no"] for x in pend_m] == [f"{m_no}_F01", f"{m_no}_F02", f"{m_no}_F03"]
    assert [x["copies"] for x in pend_m] == [2, 1, 3]

    # Simulate F01 PRINTED, F02 FAILED (paper jam), F03 PRINTED
    robot_sync_report_paper_print(RobotPaperPrintReportReq(sap_pick_no=f"{m_no}_F01", status="PRINTED", printer_name="HP M403d"), _ok=True)
    robot_sync_report_paper_print(RobotPaperPrintReportReq(sap_pick_no=f"{m_no}_F02", status="FAILED", printer_name="HP M403d", error="卡纸"), _ok=True)
    robot_sync_report_paper_print(RobotPaperPrintReportReq(sap_pick_no=f"{m_no}_F03", status="PRINTED", printer_name="HP M403d"), _ok=True)

    st_partial = get_print_request_print_status(m_no, user=d1)
    assert st_partial["status"] == "FAILED" and st_partial["printed_files"] == 2 and st_partial["failed_files"] == 1

    # Designer retries whole request -> ONLY unprinted F02 is enqueued (F01 & F03 NOT wasted!)
    tr_retry = trigger_print_request_paper(m_no, user=d1)
    assert tr_retry["dispatched_count"] == 1
    robot_sync_report_paper_print(RobotPaperPrintReportReq(sap_pick_no=f"{m_no}_F02", status="PRINTED", printer_name="HP M403d"), _ok=True)

    st_done = get_print_request_print_status(m_no, user=d1)
    assert st_done["status"] == "PRINTED" and st_done["printed_files"] == 3 and st_done["print_count"] == 1

    # Designer now blocked from reprinting; Admin can single-file reprint just F02!
    _assert_http_err(lambda: trigger_print_request_paper(m_no, user=d1), 400, "首次打印")
    tr_one = trigger_print_request_paper(m_no, file_id=f2_id, user=admin)
    assert tr_one["dispatched_count"] == 1
    robot_sync_report_paper_print(RobotPaperPrintReportReq(sap_pick_no=f"{m_no}_F02", status="PRINTED", printer_name="HP M403d"), _ok=True)
    det_final = get_print_request_detail(m_no, user=admin)
    assert [f["print_count"] for f in det_final["files"]] == [1, 2, 1]
    print("[PASS] 7. Multi-PDF bundle (limits, sequential order, partial retry, single-file admin reprint) verified")


if __name__ == "__main__":
    admin, d1, d2 = _seed_users()
    test_auto_reconcile()
    test_print_center(admin, d1, d2)
    print("\nALL 6 AUTO-RECONCILE & PRINT-CENTER TESTS PASSED!")

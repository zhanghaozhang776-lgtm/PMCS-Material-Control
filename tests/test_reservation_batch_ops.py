import asyncio
import io
import os
import sys
import tempfile
from pathlib import Path

import openpyxl
from fastapi import HTTPException, UploadFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Hard-isolate DB / config / secret key into a fresh temp directory before importing server
_TMP_DIR = Path(tempfile.mkdtemp(prefix="pmcs_test_resv_batch_"))
os.environ["PMCS_DB_PATH"] = str(_TMP_DIR / "test_pmcs.db")
os.environ["PMCS_CONFIG_PATH"] = str(_TMP_DIR / "test_config.json")
os.environ["PMCS_SECRET_KEY_PATH"] = str(_TMP_DIR / "test_secret.key")

from server.database import db_read, db_write, init_db  # noqa: E402
from server.main import (  # noqa: E402
    ReservationBatchDeleteReq,
    ReservationBatchUpdateReq,
    batch_delete_reservations,
    batch_import_reservations,
    batch_update_reservations,
    download_reservation_template,
    export_reservations_excel,
    list_reservations,
    preview_batch_import_reservations,
)


def _make_xlsx_bytes(headers: list[str], rows: list[list]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_upload(filename: str, raw: bytes) -> UploadFile:
    return UploadFile(filename=filename, file=io.BytesIO(raw))


async def _read_streaming_response(resp) -> bytes:
    chunks = []
    async for chunk in resp.body_iterator:
        chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
    return b"".join(chunks)


def _seed_test_data() -> dict:
    init_db()
    with db_write() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO mdm_material_map
            (sap_code, design_code, material_name, spec, unit, category, control_level, updated_at)
            VALUES
            ('1212120000101', '0766-60200-001-P01', 'Silencer,AN15-C08', 'AN15-C08', '个', '外购件', 'A', '2026-12-23 09:00:00'),
            ('1212120000202', '0766-60200-002-P02', 'Valve,SY5120', 'SY5120', '个', '外购件', 'A', '2026-12-23 09:00:00'),
            ('1212120000303', '0766-60200-003-P03', 'Screw,M4', 'M4', 'PCS', '标准件', 'A', '2026-12-23 09:00:00'),
            ('1212120000404', '0766-60200-004-P04', 'Sensor,E2E', 'E2E', '个', '外购件', 'A', '2026-12-23 09:00:00'),
            ('1212120000505', '0766-60200-005-P05', 'Bearing,608', '608', '个', '外购件', 'A', '2026-12-23 09:00:00')
            """
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO sap_stock_snapshot
            (sap_code, design_code, storage_loc, sap_qty, unit, synced_at)
            VALUES
            ('1212120000101', '0766-60200-001-P01', '1001', 100.0, '个', '2026-12-23 09:00:00'),
            ('1212120000202', '0766-60200-002-P02', '1001', 50.0, '个', '2026-12-23 09:00:00'),
            ('1212120000303', '0766-60200-003-P03', '1001', 200.0, 'PCS', '2026-12-23 09:00:00'),
            ('1212120000404', '0766-60200-004-P04', '1004', 80.0, '个', '2026-12-23 09:00:00')
            """
        )
        admin_row = conn.execute("SELECT * FROM sys_user WHERE username='admin' LIMIT 1").fetchone()
        return dict(admin_row)


def _assert_raises_400(fn, expect_substr: str):
    try:
        fn()
    except HTTPException as exc:
        assert exc.status_code == 400, f"expected 400, got {exc.status_code}: {exc.detail}"
        assert expect_substr in str(exc.detail), f"expected {expect_substr!r} in {exc.detail!r}"
        return
    raise AssertionError(f"Expected HTTPException 400 containing {expect_substr!r}, but succeeded")


def run_all_tests():
    admin = _seed_test_data()

    # 1. Template download check
    tpl_resp = download_reservation_template(user=admin)
    tpl_bytes = asyncio.run(_read_streaming_response(tpl_resp))
    wb = openpyxl.load_workbook(io.BytesIO(tpl_bytes))
    assert wb.sheetnames == ["项目预留导入模版", "填写说明"], wb.sheetnames
    ws = wb["项目预留导入模版"]
    hdrs = [ws.cell(1, c).value for c in range(1, 6)]
    assert hdrs == ["项目", "物料编码*", "预留数量*", "优先级", "备注"], hdrs
    assert ws.cell(2, 2).number_format == "@"
    assert ws.cell(500, 2).number_format == "@"
    print("[PASS] 1. Template download format & @ text cells verified")

    # 2. Preview does NOT write to DB, Commit writes accurately with AI-Material Data mapping
    init_xlsx = _make_xlsx_bytes(
        ["项目", "物料编码*", "预留数量*", "优先级", "备注"],
        [
            ["HB", "0766-60200-001-P01", 10, 1, "HB-1"],
            ["HB", "0766-60200-002-P02", 8, 2, "HB-2"],
            ["FB", "0766-60200-003-P03", 20, 1, "FB-1"],
            ["HB", "0766-60200-005-P05", 0, 1, "zero new should skip"],
        ],
    )
    prev = preview_batch_import_reservations(
        file=_make_upload("init.xlsx", init_xlsx),
        default_project="HB",
        storage_loc="1001",
        mode="merge",
        delete_on_zero=True,
        admin=admin,
    )
    assert prev["can_commit"] is True
    assert prev["summary"]["to_add"] == 3
    assert prev["summary"]["skipped_zero_new"] == 1
    assert len(list_reservations(project_code="ALL", storage_loc="ALL", user=admin)["items"]) == 0, "Preview must not write DB"

    imp = batch_import_reservations(
        file=_make_upload("init.xlsx", init_xlsx),
        default_project="HB",
        storage_loc="1001",
        mode="merge",
        delete_on_zero=True,
        admin=admin,
    )
    assert imp["ok"] is True and imp["added"] == 3 and imp["skipped_zero_new"] == 1
    rows = list_reservations(project_code="ALL", storage_loc="ALL", user=admin)["items"]
    assert len(rows) == 3
    sap_set = {(r["project_code"], r["sap_code"], r["target_qty"], r["priority"]) for r in rows}
    assert sap_set == {
        ("HB", "1212120000101", 10.0, 1),
        ("HB", "1212120000202", 8.0, 2),
        ("FB", "1212120000303", 20.0, 1),
    }, sap_set
    print("[PASS] 2. Merge import preview (read-only) + commit + skip-zero-new verified")

    # Simulate historical consumption on HB / 1212120000202 so consumed_qty > 0 warning is tested
    with db_write() as conn:
        conn.execute(
            "UPDATE project_reservation SET consumed_qty = 3, remaining_qty = 5 WHERE project_code='HB' AND sap_code='1212120000202'"
        )

    # 3. Export current HB reservations -> modify in Excel (update qty, set 1 row to 0, append new row) -> preview -> re-import
    exp_resp = export_reservations_excel(project_code="HB", storage_loc="1001", user=admin)
    exp_bytes = asyncio.run(_read_streaming_response(exp_resp))
    ewb = openpyxl.load_workbook(io.BytesIO(exp_bytes))
    ews = ewb["项目预留明细"]
    exp_hdrs = [ews.cell(1, c).value for c in range(1, 11)]
    assert exp_hdrs == [
        "项目", "库位", "物料编码*", "SAP编码(参考)", "物料名称(参考)",
        "已消耗(参考)", "原预留数量(参考)", "预留数量*", "优先级", "备注",
    ], exp_hdrs
    non_empty_data_rows = [r for r in range(2, ews.max_row + 1) if ews.cell(r, 3).value]
    assert len(non_empty_data_rows) == 2, f"Expected 2 HB data rows, got {len(non_empty_data_rows)}"
    assert ews.cell(2, 3).number_format == "@"
    assert ews.cell(500, 3).number_format == "@"

    # Modify rows in exported sheet
    for r_i in non_empty_data_rows:
        code = ews.cell(r_i, 3).value
        if code == "0766-60200-001-P01":
            ews.cell(r_i, 8).value = 25   # update 10 -> 25
            ews.cell(r_i, 9).value = 3    # priority 1 -> 3
            ews.cell(r_i, 10).value = "updated-via-excel"
        elif code == "0766-60200-002-P02":
            ews.cell(r_i, 8).value = 0    # set to 0 -> direct delete with prompt!
    # Append new row on next blank row (row 4) just like a user typing in Excel
    new_r = max(non_empty_data_rows) + 1
    for c_i, val in enumerate(["HB", "1001", "0766-60200-004-P04", "", "", "", "", 12, 2, "added-via-roundtrip"], start=1):
        ews.cell(new_r, c_i).value = val
    ebuf = io.BytesIO()
    ewb.save(ebuf)
    roundtrip_bytes = ebuf.getvalue()

    prev2 = preview_batch_import_reservations(
        file=_make_upload("roundtrip.xlsx", roundtrip_bytes),
        default_project="HB",
        storage_loc="1001",
        mode="merge",
        delete_on_zero=True,
        admin=admin,
    )
    assert prev2["can_commit"] is True
    assert prev2["summary"]["to_update_changed"] == 1
    assert prev2["summary"]["to_delete_zero"] == 1
    assert prev2["summary"]["to_add"] == 1
    assert prev2["summary"]["consumed_delete_cnt"] == 1
    del_zero_preview = [x for x in prev2["preview_rows"] if x["action"] == "delete_zero"]
    assert len(del_zero_preview) == 1 and "直接删除" in del_zero_preview[0]["note"] and "已消耗 3" in del_zero_preview[0]["note"]

    imp2 = batch_import_reservations(
        file=_make_upload("roundtrip.xlsx", roundtrip_bytes),
        default_project="HB",
        storage_loc="1001",
        mode="merge",
        delete_on_zero=True,
        admin=admin,
    )
    assert imp2["deleted_zero"] == 1 and imp2["added"] == 1 and imp2["updated"] == 1
    assert "因数量为 0 直接删除 1 条" in imp2["message"], imp2["message"]
    hb_rows = list_reservations(project_code="HB", storage_loc="1001", user=admin)["items"]
    assert {(r["sap_code"], r["target_qty"], r["priority"], r["remark"]) for r in hb_rows} == {
        ("1212120000101", 25.0, 3, "updated-via-excel"),
        ("1212120000404", 12.0, 2, "added-via-roundtrip"),
    }
    with db_read() as conn:
        zlog = conn.execute(
            "SELECT * FROM reservation_change_log WHERE action_type='批量导入调零删除' AND sap_code='1212120000202'"
        ).fetchall()
        assert len(zlog) == 1
    print("[PASS] 3. Export -> Excel edit (update + qty=0 direct delete with prompt + add) -> Re-import verified")

    # 4. Duplicate material detection (design_code + sap_code alias collision)
    dup_xlsx = _make_xlsx_bytes(
        ["项目", "物料编码*", "预留数量*"],
        [
            ["HB", "0766-60200-001-P01", 5],
            ["HB", "1212120000101", 6],
        ],
    )
    prev_dup = preview_batch_import_reservations(
        file=_make_upload("dup.xlsx", dup_xlsx),
        default_project="HB",
        storage_loc="1001",
        mode="merge",
        delete_on_zero=True,
        admin=admin,
    )
    assert prev_dup["can_commit"] is False
    assert any("重复" in e for e in prev_dup["errors"]), prev_dup["errors"]
    _assert_raises_400(
        lambda: batch_import_reservations(
            file=_make_upload("dup.xlsx", dup_xlsx),
            default_project="HB",
            storage_loc="1001",
            mode="merge",
            delete_on_zero=True,
            admin=admin,
        ),
        "重复",
    )
    print("[PASS] 4. Duplicate material (design_code vs sap_code) blocked cleanly")

    # 5. Warehouse mismatch blocked; BY_FILE routes multi-warehouse cleanly
    loc_xlsx = _make_xlsx_bytes(
        ["项目", "库位", "物料编码*", "预留数量*"],
        [
            ["HB", "1004", "0766-60200-004-P04", 9],
        ],
    )
    _assert_raises_400(
        lambda: batch_import_reservations(
            file=_make_upload("loc_mismatch.xlsx", loc_xlsx),
            default_project="HB",
            storage_loc="1001",
            mode="merge",
            delete_on_zero=True,
            admin=admin,
        ),
        "库位",
    )
    imp_byfile = batch_import_reservations(
        file=_make_upload("loc_byfile.xlsx", loc_xlsx),
        default_project="HB",
        storage_loc="BY_FILE",
        mode="merge",
        delete_on_zero=True,
        admin=admin,
    )
    assert imp_byfile["added"] == 1
    assert len(list_reservations(project_code="HB", storage_loc="1004", user=admin)["items"]) == 1
    print("[PASS] 5. Warehouse mismatch protection & BY_FILE multi-warehouse import verified")

    # 6. Replace-project mode: cross-project guard + exact scoped wipe (keeps FB and HB/1004 intact)
    cross_proj_xlsx = _make_xlsx_bytes(
        ["项目", "物料编码*", "预留数量*"],
        [
            ["HB", "0766-60200-001-P01", 30],
            ["FB", "0766-60200-003-P03", 15],
        ],
    )
    _assert_raises_400(
        lambda: batch_import_reservations(
            file=_make_upload("cross.xlsx", cross_proj_xlsx),
            default_project="HB",
            storage_loc="1001",
            mode="replace_project",
            delete_on_zero=True,
            admin=admin,
        ),
        "不一致",
    )
    replace_xlsx = _make_xlsx_bytes(
        ["项目", "物料编码*", "预留数量*"],
        [
            ["HB", "0766-60200-001-P01", 30],
            ["HB", "0766-60200-005-P05", 7],
        ],
    )
    prev_rep = preview_batch_import_reservations(
        file=_make_upload("replace.xlsx", replace_xlsx),
        default_project="HB",
        storage_loc="1001",
        mode="replace_project",
        delete_on_zero=True,
        admin=admin,
    )
    assert prev_rep["can_commit"] is True
    assert prev_rep["summary"]["to_delete_replace"] == 1  # 1212120000404 in HB/1001
    assert prev_rep["summary"]["to_add"] == 1             # 1212120000505
    assert prev_rep["summary"]["to_update_changed"] == 1  # 1212120000101
    imp_rep = batch_import_reservations(
        file=_make_upload("replace.xlsx", replace_xlsx),
        default_project="HB",
        storage_loc="1001",
        mode="replace_project",
        delete_on_zero=True,
        admin=admin,
    )
    assert imp_rep["deleted_replace"] == 1
    assert {r["sap_code"] for r in list_reservations(project_code="HB", storage_loc="1001", user=admin)["items"]} == {
        "1212120000101",
        "1212120000505",
    }
    # Ensure FB/1001 and HB/1004 untouched
    assert len(list_reservations(project_code="FB", storage_loc="1001", user=admin)["items"]) == 1
    assert len(list_reservations(project_code="HB", storage_loc="1004", user=admin)["items"]) == 1
    print("[PASS] 6. Replace-project mode (cross-project guard + scoped cleanup) verified")

    # 7. Multi-select Batch Update (delta reduces one row to 0 -> direct delete with prompt; other updated)
    hb1001 = list_reservations(project_code="HB", storage_loc="1001", user=admin)["items"]
    hb_ids = [int(r["id"]) for r in hb1001]
    upd_res = batch_update_reservations(
        ReservationBatchUpdateReq(
            ids=hb_ids,
            qty_mode="delta",
            qty_value=-10,  # 30->20 (kept), 7->0 (deleted!)
            delete_on_zero=True,
            priority=4,
            remark_mode="append",
            remark="批量调减",
            reason="测试批量调减",
        ),
        admin=admin,
    )
    assert upd_res["updated"] == 1 and upd_res["deleted_zero"] == 1
    assert "因目标预留数量为 0 直接删除 1 条" in upd_res["message"], upd_res["message"]
    hb1001_after = list_reservations(project_code="HB", storage_loc="1001", user=admin)["items"]
    assert len(hb1001_after) == 1
    assert hb1001_after[0]["sap_code"] == "1212120000101"
    assert hb1001_after[0]["target_qty"] == 20.0
    assert hb1001_after[0]["priority"] == 4
    assert "批量调减" in hb1001_after[0]["remark"]
    print("[PASS] 7. Multi-select batch-update (delta + zero-delete prompt + priority + remark append) verified")

    # 8. Multi-select Batch Release & Single/Multi Batch Delete & Project Clear
    fb_rows = list_reservations(project_code="FB", storage_loc="1001", user=admin)["items"]
    rel_res = batch_delete_reservations(
        ReservationBatchDeleteReq(ids=[int(fb_rows[0]["id"])], mode="release", reason="测试批量释放"),
        admin=admin,
    )
    assert rel_res["released"] == 1 and rel_res["deleted"] == 0
    fb_after_rel = list_reservations(project_code="FB", storage_loc="1001", user=admin)["items"]
    assert len(fb_after_rel) == 1 and fb_after_rel[0]["remaining_qty"] == 0.0

    # Delete FB row physically (single-row delete)
    del_single = batch_delete_reservations(
        ReservationBatchDeleteReq(ids=[int(fb_after_rel[0]["id"])], mode="delete", reason="管理员单行删除"),
        admin=admin,
    )
    assert del_single["deleted"] == 1
    assert len(list_reservations(project_code="FB", storage_loc="ALL", user=admin)["items"]) == 0

    # Clear HB across ALL storage locs (currently has HB/1001 and HB/1004)
    clr_proj = batch_delete_reservations(
        ReservationBatchDeleteReq(project_code="HB", storage_loc="ALL", mode="delete", reason="整项目清空重导"),
        admin=admin,
    )
    assert clr_proj["deleted"] == 2
    assert len(list_reservations(project_code="ALL", storage_loc="ALL", user=admin)["items"]) == 0

    with db_read() as conn:
        log_acts = {
            r["action_type"]
            for r in conn.execute("SELECT DISTINCT action_type FROM reservation_change_log").fetchall()
        }
        for must_have in ("批量导入新增", "批量导入更新", "批量导入调零删除", "批量导入覆盖删除", "批量调控", "批量调零删除", "批量释放", "删除预留", "按项目清空"):
            assert must_have in log_acts, f"Missing log action {must_have} in {log_acts}"
        audit_cnt = conn.execute("SELECT COUNT(*) FROM admin_audit_log WHERE action_type LIKE 'RESERVATION_%'").fetchone()[0]
        assert audit_cnt >= 6, f"Expected >=6 reservation audit entries, got {audit_cnt}"
    print("[PASS] 8. Batch release, single/multi delete, project clear & full audit/change logs verified")
    print("\nALL 8 RESERVATION BATCH OPERATION TESTS PASSED!")


if __name__ == "__main__":
    run_all_tests()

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
_TMP_DIR = Path(tempfile.mkdtemp(prefix="pmcs_test_3col_"))
os.environ["PMCS_DB_PATH"] = str(_TMP_DIR / "test_pmcs.db")
os.environ["PMCS_CONFIG_PATH"] = str(_TMP_DIR / "test_config.json")
os.environ["PMCS_SECRET_KEY_PATH"] = str(_TMP_DIR / "test_secret.key")

from server.database import db_write, init_db  # noqa: E402
from server.main import (  # noqa: E402
    BatchPermitReq,
    PermitApplyReq,
    batch_apply_permits,
    batch_preview_excel,
    download_permit_import_template,
)
from server.services.sap_template_gen import generate_unplanned_picking_excel  # noqa: E402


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
            ('1212120000101', '0766-60200-001-P01', 'Silencer,AN15-C08', 'AN15-C08', '个', '外购件', 'A', '2026-12-21 19:00:00'),
            ('1212120000202', '0766-60200-002-P02', 'Cable,2.5mm', '2.5mm', '米', '线材', 'A', '2026-12-21 19:00:00'),
            ('1212120000303', '0766-60200-003-P03', 'Screw,M4', 'M4', 'PCS', '标准件', 'A', '2026-12-21 19:00:00')
            """
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO sap_stock_snapshot
            (sap_code, design_code, storage_loc, sap_qty, unit, synced_at)
            VALUES
            ('1212120000101', '0766-60200-001-P01', '1001', 100.0, '个', '2026-12-21 19:00:00'),
            ('1212120000202', '0766-60200-002-P02', '1001', 50.0, '米', '2026-12-21 19:00:00'),
            ('1212120000303', '0766-60200-003-P03', '1001', 200.0, 'PCS', '2026-12-21 19:00:00')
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
    raise AssertionError(f"Expected HTTPException 400 containing {expect_substr!r}, but call succeeded")


def run_all_tests():
    admin_user = _seed_test_data()

    # 1. Verify 3-column template download
    resp = download_permit_import_template(user=admin_user)
    tpl_bytes = asyncio.run(_read_streaming_response(resp))
    wb = openpyxl.load_workbook(io.BytesIO(tpl_bytes))
    assert wb.sheetnames == ["领料批量导入模板", "填写说明"]
    ws = wb["领料批量导入模板"]
    got_headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    assert got_headers == ["物料编码*", "领料数量*", "备注"], f"unexpected headers: {got_headers}"
    assert ws.cell(2, 1).number_format == "@"
    print("[PASS] 1. 极简 3 列模板表头与文本格式校验通过")

    # 2. Verify header-first enforcement (missing order_no rejected with 400)
    xlsx_ok = _make_xlsx_bytes(
        ["物料编码*", "领料数量*", "备注"],
        [
            ["0766-60200-001-P01", 3, "机台A装配"],
            ["0766-60200-002-P02", 2.5, "线缆裁剪"],
        ],
    )
    _assert_raises_400(
        lambda: batch_preview_excel(
            file=_make_upload("t.xlsx", xlsx_ok),
            project_code="FB",
            default_order_no="",
            default_storage_loc="1001",
            default_plant="3300",
            default_movement_type="261",
            default_special_stock="",
            default_customer_code="",
            default_sales_order="",
            default_sales_order_item="",
            default_wbs_element="",
            default_req_date="2026-12-22",
            user=admin_user,
        ),
        "订单号",
    )
    print("[PASS] 2. 未填表头订单号先导 Excel 时正确拦截 (400)")

    # 3. Verify special stock E conditional header check
    _assert_raises_400(
        lambda: batch_preview_excel(
            file=_make_upload("t.xlsx", xlsx_ok),
            project_code="FB",
            default_order_no="100097593",
            default_storage_loc="1001",
            default_plant="3300",
            default_movement_type="261",
            default_special_stock="E",
            default_customer_code="",
            default_sales_order="",
            default_sales_order_item="",
            default_wbs_element="",
            default_req_date="2026-12-22",
            user=admin_user,
        ),
        "销售订单号",
    )
    print("[PASS] 3. 特殊库存 E 表头缺必填字段时正确拦截 (400)")

    # 4. Verify valid 3-col Excel import inherits ALL header fields & maps exact SAP codes
    data_ok = batch_preview_excel(
        file=_make_upload("ok.xlsx", xlsx_ok),
        project_code="FB",
        default_order_no="100097593",
        default_storage_loc="1001",
        default_plant="3300",
        default_movement_type="261",
        default_special_stock="Q",
        default_customer_code="",
        default_sales_order="",
        default_sales_order_item="",
        default_wbs_element="WBS-FB-01",
        default_req_date="2026-12-22",
        user=admin_user,
    )
    assert data_ok["has_duplicates"] is False
    assert len(data_ok["items"]) == 2
    it0, it1 = data_ok["items"]
    assert it0["sap_code"] == "1212120000101" and it0["unit"] == "个" and it0["can_submit"] is True
    assert it0["order_no"] == "100097593" and it0["plant"] == "3300" and it0["storage_loc"] == "1001"
    assert it0["special_stock"] == "Q" and it0["wbs_element"] == "WBS-FB-01" and it0["req_date"] == "2026-12-22"
    assert it1["sap_code"] == "1212120000202" and it1["req_qty"] == 2.5 and it1["unit"] == "米" and it1["can_submit"] is True
    print("[PASS] 4. 3 列极简模板正确继承全部申请单表头并精准映射 SAP 编码")

    # 5. Verify duplicate material detection (both identical design_code AND design_code + sap_code alias!)
    xlsx_dup = _make_xlsx_bytes(
        ["物料编码*", "领料数量*", "备注"],
        [
            ["0766-60200-001-P01", 2, "行1"],
            ["0766-60200-002-P02", 1.5, "行2"],
            ["0766-60200-001-P01", 4, "重复设计编码"],
            ["1212120000202", 1.0, "跨别名重复SAP编码"],
        ],
    )
    d_dup = batch_preview_excel(
        file=_make_upload("dup.xlsx", xlsx_dup),
        project_code="FB",
        default_order_no="100097593",
        default_storage_loc="1001",
        default_plant="3300",
        default_movement_type="261",
        default_special_stock="",
        default_customer_code="",
        default_sales_order="",
        default_sales_order_item="",
        default_wbs_element="",
        default_req_date="2026-12-22",
        user=admin_user,
    )
    assert d_dup["has_duplicates"] is True
    assert len(d_dup["duplicate_errors"]) == 2
    assert d_dup["items"][2]["is_duplicate"] is True and d_dup["items"][2]["duplicate_of_row"] == 2
    assert d_dup["items"][3]["is_duplicate"] is True and d_dup["items"][3]["duplicate_of_row"] == 3
    assert d_dup["items"][2]["can_submit"] is False and d_dup["items"][3]["can_submit"] is False
    print("[PASS] 5. 同文件重复物料（含设计编码+SAP编码跨别名重复）全部精准报错拦截")

    # 6. Verify unit precision error & unmapped code rejection
    xlsx_bad = _make_xlsx_bytes(
        ["物料编码*", "领料数量*", "备注"],
        [
            ["0766-60200-001-P01", 1.5, "整数单位填小数"],
            ["9999-NOT-EXIST", 1, "未映射物料"],
        ],
    )
    d_bad = batch_preview_excel(
        file=_make_upload("bad.xlsx", xlsx_bad),
        project_code="FB",
        default_order_no="100097593",
        default_storage_loc="1001",
        default_plant="3300",
        default_movement_type="261",
        default_special_stock="",
        default_customer_code="",
        default_sales_order="",
        default_sales_order_item="",
        default_wbs_element="",
        default_req_date="2026-12-22",
        user=admin_user,
    )
    b_items = d_bad["items"]
    assert any("不允许小数" in e for e in b_items[0]["field_errors"])
    assert any("映射" in e for e in b_items[1]["field_errors"])
    print("[PASS] 6. 整数单位填小数与未映射物料均严格拦截")

    # 7. Verify legacy 16-col template backward compatibility
    xlsx_legacy = _make_xlsx_bytes(
        ["移动类型", "特殊库存", "订单号*", "物料编码*", "物料描述(选填)", "工厂*", "存储地点*", "批次", "领料数量*", "需求日期", "客户", "销售订单号", "销售订单行项目", "WBS元素", "成本中心", "备注"],
        [["261", "", "100097593", "0766-60200-003-P03", "Screw", "3300", "1001", "", 10, "2026-12-21", "", "", "", "", "", "旧模板兼容"]],
    )
    d_leg = batch_preview_excel(
        file=_make_upload("legacy.xlsx", xlsx_legacy),
        project_code="FB",
        default_order_no="100097593",
        default_storage_loc="1001",
        default_plant="3300",
        default_movement_type="261",
        default_special_stock="",
        default_customer_code="",
        default_sales_order="",
        default_sales_order_item="",
        default_wbs_element="",
        default_req_date="",
        user=admin_user,
    )
    assert d_leg["items"][0]["sap_code"] == "1212120000303"
    print("[PASS] 7. 旧版 16 列模板向后兼容通过")

    # 8. Verify batch-apply rejects duplicate materials directly (400)
    _assert_raises_400(
        lambda: batch_apply_permits(
            BatchPermitReq(
                auto_dispatch_sap=False,
                items=[
                    PermitApplyReq(project_code="FB", code="0766-60200-001-P01", storage_loc="1001", req_qty=2, movement_type="261", order_no="100097593", plant="3300"),
                    PermitApplyReq(project_code="FB", code="1212120000101", storage_loc="1001", req_qty=3, movement_type="261", order_no="100097593", plant="3300"),
                ],
            ),
            user=admin_user,
        ),
        "重复",
    )
    print("[PASS] 8. batch-apply 后端落库前二次防重拦截通过 (400)")

    # 9. Submit clean batch from step 4 preview and verify generated 19-col SAP upload Excel cell-by-cell
    req_items = [
        PermitApplyReq(
            project_code=it["project_code"],
            code=it["sap_code"],
            storage_loc=it["storage_loc"],
            req_qty=it["req_qty"],
            movement_type=it["movement_type"],
            special_stock=it["special_stock"],
            order_no=it["order_no"],
            plant=it["plant"],
            batch_no=it["batch_no"],
            customer_code=it["customer_code"],
            req_date=it["req_date"],
            sales_order=it["sales_order"],
            sales_order_item=it["sales_order_item"],
            wbs_element=it["wbs_element"],
            remark=it["remark"],
        )
        for it in data_ok["items"]
    ]
    res_sub = batch_apply_permits(
        BatchPermitReq(auto_dispatch_sap=False, items=req_items),
        user=admin_user,
    )
    assert res_sub["ok"] is True and res_sub["count"] == 2
    flow_no = res_sub["flow_no"]

    # Fetch stored DB rows and generate exact SAP 19-column upload Excel
    with db_write() as conn:
        db_permits = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM issue_permit WHERE rpa_batch_id = ? ORDER BY rowid ASC", (flow_no,)
            ).fetchall()
        ]
    assert len(db_permits) == 2
    sap_xlsx = generate_unplanned_picking_excel(db_permits, out_dir=_TMP_DIR)
    swb = openpyxl.load_workbook(sap_xlsx)
    assert swb.active == swb.worksheets[0]
    sws = swb.worksheets[0]
    assert sws.max_row == 3, f"Expected exact 3 rows (1 header + 2 data), got {sws.max_row}"
    # Row 2 assertions
    assert str(sws.cell(2, 1).value) == "261"
    assert sws.cell(2, 2).value == "Q"
    assert str(sws.cell(2, 3).value) == "100097593"
    assert str(sws.cell(2, 8).value) == "1212120000101"  # Exact SAP code, NOT design code!
    assert str(sws.cell(2, 10).value) == "3300"
    assert str(sws.cell(2, 11).value) == "1001"
    assert str(sws.cell(2, 14).value) == "20261222"
    assert sws.cell(2, 15).value == 3
    assert sws.cell(2, 18).value == "WBS-FB-01"
    assert "机台A装配" in str(sws.cell(2, 19).value) and f"[PMCS:{flow_no}]" in str(sws.cell(2, 19).value)
    # Row 3 assertions
    assert str(sws.cell(3, 8).value) == "1212120000202"
    assert sws.cell(3, 15).value == 2.5
    assert "线缆裁剪" in str(sws.cell(3, 19).value)
    print(f"[PASS] 9. 端到端 SAP 19 列上传模板逐单元格核对 100% 精准无误 ({sap_xlsx.name})")
    print("ALL 9/9 TESTS PASSED!")


if __name__ == "__main__":
    run_all_tests()

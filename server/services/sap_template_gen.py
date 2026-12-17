"""
SAP 计划外领料导入模板生成器（严格遵循官方 19 列格式与有效行数规范）

关键红线：
1. 必须基于官方模板 `templates/计划外领料导入模板.xlsx` 生成，保留原始表头、Sheet 名及说明页签。
2. 必须清除原模板第 2 行起残留的预填 `261` 空行：提交几条物料就严格只写几行有效数据，绝不留空行（否则 SAP 上载必报红灯错误）。
3. 保存时必须将活动页签（wb.active）锁定在第 1 个页签 `生产计划外领料导入模板`（否则 SAP 上载报错）。
"""
from copy import copy
from datetime import datetime
from pathlib import Path
import openpyxl

BASE_DIR = Path(__file__).resolve().parents[2]
OFFICIAL_TEMPLATE = BASE_DIR / "templates" / "计划外领料导入模板.xlsx"
RPA_EXCEL_DIR = BASE_DIR / "data" / "rpa_excels"

HEADERS_19 = [
    "移动类型", "特殊库存", "订单号*", "成本中心", "资产编号", "资产次级编号",
    "工序号", "物料*", "物料描述", "工厂*", "存储地点*", "批次", "客户",
    "需求日期", "领料数量*", "销售订单号", "销售订单行项目", "WBS元素", "备注",
]


def _normalize_req_date(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return datetime.now().strftime("%Y%m%d")
    s_clean = s.replace("-", "").replace("/", "").replace(".", "")
    if len(s_clean) == 8 and s_clean.isdigit():
        return s_clean
    return s


def _normalize_mv(val) -> int:
    s = str(val or "261").strip()
    try:
        return int(float(s))
    except Exception:
        return 261


def _normalize_qty(val):
    q = float(val or 0)
    # 对齐 SAP MENGE (DEC 13,3) 精度上限：整数输出 int，小数最多保留 3 位
    return int(round(q)) if abs(q - round(q)) < 1e-6 else round(q, 3)


_EXCEL_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_excel_cell(val):
    if isinstance(val, str) and val and val[0] in _EXCEL_FORMULA_PREFIXES:
        return "'" + val
    return val


def generate_unplanned_picking_excel(
    permits: list[dict],
    out_path: Path | None = None,
    out_dir: Path | str | None = None,
) -> Path:
    """
    将 1 条或多条放行单明细生成为严格符合 SAP《计划外领料导入模板》的 .xlsx 文件。
    返回生成的绝对路径。

    out_dir: 可选输出目录（独立 SAP 助手调用时传入自己的 cache_excels，避免写到主平台目录）。
    """
    if not permits:
        raise ValueError("生成 SAP 领料模板失败：明细列表为空")

    RPA_EXCEL_DIR.mkdir(parents=True, exist_ok=True)
    if out_path is None:
        target_dir = Path(out_dir) if out_dir else RPA_EXCEL_DIR
        target_dir.mkdir(parents=True, exist_ok=True)
        first_pno = str(permits[0].get("rpa_batch_id") or permits[0].get("permit_no") or "BATCH").strip().split("#")[0]
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = target_dir / f"SAP领料上传_{first_pno}_{len(permits)}行_{ts}.xlsx"
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if OFFICIAL_TEMPLATE.exists():
        wb = openpyxl.load_workbook(OFFICIAL_TEMPLATE)
        ws = wb.worksheets[0]
        # 记录第 2 行原始样式以便新行继承，然后彻底删除第 2 行起所有预填行
        row2_styles = []
        for col_idx in range(1, 20):
            c = ws.cell(2, col_idx)
            row2_styles.append((
                copy(c.font) if c.has_style else None,
                copy(c.border) if c.has_style else None,
                copy(c.alignment) if c.has_style else None,
                c.number_format if c.has_style else None,
            ))
        if ws.max_row >= 2:
            ws.delete_rows(2, ws.max_row - 1)
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "生产计划外领料导入模板"
        ws.append(HEADERS_19)
        row2_styles = [None] * 19

    for idx, p in enumerate(permits, start=2):
        flow_tag_id = str(p.get("rpa_batch_id") or p.get("permit_no") or "").strip().split("#")[0]
        raw_remark = str(p.get("remark") or "").strip()
        pmcs_tag = f"[PMCS:{flow_tag_id}]" if flow_tag_id else ""
        if pmcs_tag and pmcs_tag not in raw_remark:
            merged_remark = f"{raw_remark} {pmcs_tag}".strip() if raw_remark else pmcs_tag
        else:
            merged_remark = raw_remark
        row_vals = [
            _normalize_mv(p.get("movement_type", "261")),
            str(p.get("special_stock") or "").strip().upper() or None,
            str(p.get("order_no") or "").strip(),
            str(p.get("cost_center") or "").strip() or None,
            None,  # 资产编号
            None,  # 资产次级编号
            None,  # 工序号
            str(p.get("sap_code") or "").strip(),
            str(p.get("material_name") or "").strip() or None,
            str(p.get("plant") or "3300").strip(),
            str(p.get("storage_loc") or "1001").strip(),
            str(p.get("batch_no") or "").strip() or None,
            str(p.get("customer_code") or "").strip() or None,
            _normalize_req_date(p.get("req_date", "")),
            _normalize_qty(p.get("req_qty", 0)),
            str(p.get("sales_order") or "").strip() or None,
            str(p.get("sales_order_item") or "").strip() or None,
            str(p.get("wbs_element") or "").strip() or None,
            merged_remark or None,
        ]
        for col_idx, val in enumerate(row_vals, start=1):
            cell = ws.cell(idx, col_idx, value=_sanitize_excel_cell(val))
            st = row2_styles[col_idx - 1]
            if st:
                font, border, align, num_fmt = st
                if font:
                    cell.font = copy(font)
                if border:
                    cell.border = copy(border)
                if align:
                    cell.alignment = copy(align)
                # 文本编码列强制文本格式，防止 SAP 料号/订单号变科学计数法
                if col_idx in (3, 8, 10, 11, 12, 13, 14, 16, 17, 18):
                    cell.number_format = "@"
                elif num_fmt:
                    cell.number_format = num_fmt

    # 强制活动页签停留在第一个页签（SAP 硬性要求）
    wb.active = 0
    for i, sheet in enumerate(wb.worksheets):
        sheet.views.sheetView[0].tabSelected = (i == 0)

    wb.save(out_path)
    wb.close()
    return out_path.resolve()

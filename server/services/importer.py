import hashlib
import logging
import time
from pathlib import Path
import openpyxl
import pandas as pd

from ..database import BASE_DIR, db_read, db_write, now_str
from .backup_service import load_config, perform_hot_backup

logger = logging.getLogger("pmcs.importer")


def _check_import_circuit_breaker(
    table_label: str,
    prev_count: int,
    new_count: int,
    force: bool = False,
    min_prev: int = 100,
    max_drop_ratio: float = 0.80,
) -> None:
    """
    空表/断崖跌落熔断保护：防止上游导出残缺/空表把全量库存、未过账卡单或在途 PO 瞬间清空。
    当原表有效行数 >= min_prev 且新表为空或降幅超过 max_drop_ratio 时拦截（force=True 可人工强覆盖）。
    """
    if prev_count < min_prev:
        return
    drop_ratio = (prev_count - new_count) / float(prev_count) if prev_count > 0 else 0.0
    if new_count == 0 or drop_ratio > max_drop_ratio:
        msg = (
            f"熔断拦截：{table_label} 原有 {prev_count} 条，本次仅解析到 {new_count} 条"
            f"（降幅 {drop_ratio * 100:.1f}% > {int(max_drop_ratio * 100)}%），疑似导出空表或残缺文件！"
        )
        if force:
            logger.warning("%s（已启用 force=True 强制覆盖）", msg)
            return
        logger.error(msg)
        raise ValueError(msg + "已拒绝覆盖，请核实源文件后再导入（确需覆盖请手工强制导入）。")


def clean_str(val) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    if s.lower() in ("nan", "none", "nat"):
        return ""
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s


def to_float(val) -> float:
    s = clean_str(val).replace(",", "")
    if not s:
        return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


def file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def wait_file_ready(path: Path, retries: int = 3) -> bool:
    for _ in range(retries):
        try:
            s1 = path.stat().st_size
            time.sleep(0.3)
            s2 = path.stat().st_size
            if s1 == s2 and s1 > 0:
                with path.open("rb"):
                    return True
        except PermissionError:
            time.sleep(0.8)
        except Exception:
            return False
    return False


def _already_ingested(md5: str) -> bool:
    with db_read() as conn:
        row = conn.execute("SELECT 1 FROM file_ingest_log WHERE file_md5 = ? LIMIT 1", (md5,)).fetchone()
        return row is not None


def import_material_summary_workbook(path: Path, force: bool = False, bypass_circuit_breaker: bool = False) -> dict:
    """
    导入《物料数据汇总.xlsx》：AI-Material Data / SAP Inventory / SAP Picking
    - force=True：仅跳过同文件 MD5 去重（用于人工重新上传/强制重扫），**不绕过熔断保护**；
    - bypass_circuit_breaker=True：仅在人工显式确认覆盖残缺表时才绕过断崖熔断。
    """
    md5 = file_md5(path)
    if not force and _already_ingested(md5):
        return {"skipped": True, "reason": "文件内容未变化(MD5一致)", "file": path.name}

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheets = wb.sheetnames
    finally:
        wb.close()

    ts = now_str()
    stats = {"file": path.name, "sheets": [], "material_rows": 0, "inventory_rows": 0, "picking_rows": 0, "unposted_active": 0, "variance_alerts": 0, "missing_mdm": 0}

    # 先全量在内存中解析 3 个 Sheet，全部成功后再通过单个原子事务写入数据库，避免中途失败留下跨表脏状态
    rows_to_insert = None
    missing_mdm = 0
    if "AI-Material Data" in sheets:
        df = pd.read_excel(path, sheet_name="AI-Material Data", dtype=str)
        rows_to_insert = []
        for _, r in df.iterrows():
            design_code = clean_str(r.get("物料编码"))
            mdm_code = clean_str(r.get("MDM编码"))
            part_type = clean_str(r.get("类型"))
            if not design_code and not mdm_code:
                continue
            # 核心编码归一规则：只要 MDM编码非空，sap_code = MDM编码；否则 sap_code = 物料编码
            sap_code = mdm_code if mdm_code else design_code
            if ("外购" in part_type or "标准" in part_type or "purchased" in part_type.lower()) and not mdm_code:
                missing_mdm += 1
            rows_to_insert.append((
                sap_code,
                design_code,
                mdm_code,
                clean_str(r.get("物料名称")),
                clean_str(r.get("零部件类别")),
                clean_str(r.get("零部件大类")),
                clean_str(r.get("规格描述")),
                clean_str(r.get("单位")) or clean_str(r.get("基本计量单位")),
                clean_str(r.get("品牌1")),
                clean_str(r.get("品牌1型号")),
                part_type,
                clean_str(r.get("物料类型")),
                ts,
            ))

    agg: dict[tuple[str, str], dict] | None = None
    if "SAP Inventory" in sheets:
        df_inv = pd.read_excel(path, sheet_name="SAP Inventory", dtype=str)
        agg = {}
        for _, r in df_inv.iterrows():
            sap_code = clean_str(r.get("物料"))
            loc = clean_str(r.get("存储地点")) or "1001"
            if not sap_code:
                continue
            qty = to_float(r.get("非限制使用的库存"))
            key = (sap_code, loc)
            if key not in agg:
                agg[key] = {
                    "design_code": clean_str(r.get("内控编码")),
                    "storage_desc": clean_str(r.get("仓储地点的描述")),
                    "bin_loc": clean_str(r.get("库存仓位")),
                    "qty": qty,
                    "unit": clean_str(r.get("基本计量单位")),
                }
            else:
                agg[key]["qty"] += qty
                if not agg[key]["bin_loc"]:
                    agg[key]["bin_loc"] = clean_str(r.get("库存仓位"))

    pick_rows = None
    unposted_cnt = 0
    if "SAP Picking" in sheets:
        df_pick = pd.read_excel(path, sheet_name="SAP Picking", dtype=str)
        pick_rows = []
        for _, r in df_pick.iterrows():
            sap_code = clean_str(r.get("物料编号"))
            pick_no = clean_str(r.get("领料单号"))
            if not sap_code and not pick_no:
                continue
            posted_flag = clean_str(r.get("过账发货")).upper()
            deleted_flag = clean_str(r.get("删除标识")).upper()
            closed_flag = clean_str(r.get("关闭状态")).upper()
            approval_status = clean_str(r.get("审批状态"))

            # 核心业务规则：过账发货无 X 标识，且未删除、未拒绝、未关闭 -> SAP未过账活跃卡单！
            is_unposted_active = 1 if (
                posted_flag != "X"
                and deleted_flag != "X"
                and closed_flag != "X"
                and "拒绝" not in approval_status
            ) else 0
            if is_unposted_active:
                unposted_cnt += 1

            pick_rows.append((
                pick_no,
                clean_str(r.get("领料单行项目")),
                clean_str(r.get("订单编号")),
                clean_str(r.get("订单描述")),
                approval_status,
                posted_flag,
                deleted_flag,
                closed_flag,
                clean_str(r.get("申请人姓名")),
                clean_str(r.get("申请部门名称")),
                clean_str(r.get("创建者")),
                clean_str(r.get("存储地点")),
                sap_code,
                clean_str(r.get("物料描述")),
                to_float(r.get("领料数量")),
                to_float(r.get("领料单过账数量")),
                clean_str(r.get("单位")),
                clean_str(r.get("移动类型")),
                clean_str(r.get("物料凭证")),
                clean_str(r.get("创建日期")),
                clean_str(r.get("过账日期")),
                clean_str(r.get("抬头备注")),
                is_unposted_active,
                ts,
            ))

    alerts_added = 0
    with db_write() as conn:
        if rows_to_insert is not None:
            new_sap_set = {r[0] for r in rows_to_insert if r[0]}
            prev_mdm_cnt = int(conn.execute("SELECT COUNT(*) FROM mdm_material_map").fetchone()[0] or 0)
            _check_import_circuit_breaker(
                "主数据映射表(mdm_material_map / AI-Material Data)",
                prev_mdm_cnt,
                len(new_sap_set),
                force=bypass_circuit_breaker,
                min_prev=100,
                max_drop_ratio=0.80,
            )
            conn.executemany(
                """
                INSERT INTO mdm_material_map (
                    sap_code, design_code, mdm_code, material_name, category, major_category,
                    spec, unit, brand, brand_model, part_type, material_type, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sap_code) DO UPDATE SET
                    design_code = CASE WHEN excluded.design_code != '' THEN excluded.design_code ELSE mdm_material_map.design_code END,
                    mdm_code = excluded.mdm_code,
                    material_name = excluded.material_name,
                    category = excluded.category,
                    major_category = excluded.major_category,
                    spec = excluded.spec,
                    unit = excluded.unit,
                    brand = excluded.brand,
                    brand_model = excluded.brand_model,
                    part_type = excluded.part_type,
                    material_type = excluded.material_type,
                    updated_at = excluded.updated_at
                """,
                rows_to_insert,
            )
            # 1) 编码升级清理：若某物料原先无 MDM 码（旧行 sap_code=design_code, mdm_code=''），现已获得正式 MDM 码，立即清除旧兜底行
            upgraded_old_saps = [
                (r[1],) for r in rows_to_insert
                if r[2] and r[1] and r[2] != r[1] and r[1] not in new_sap_set
            ]
            if upgraded_old_saps:
                conn.executemany(
                    "DELETE FROM mdm_material_map WHERE sap_code = ? AND COALESCE(mdm_code, '') = ''",
                    upgraded_old_saps,
                )
            # 2) 全量快照同步清理：以 AI-Material Data 为唯一权威主数据，清除已从源表删改移除的过期映射行
            cleaned_stale = 0
            if new_sap_set:
                conn.execute("CREATE TEMP TABLE IF NOT EXISTS _tmp_ai_mdm_saps (sap_code TEXT PRIMARY KEY)")
                conn.execute("DELETE FROM _tmp_ai_mdm_saps")
                conn.executemany(
                    "INSERT OR IGNORE INTO _tmp_ai_mdm_saps (sap_code) VALUES (?)",
                    [(sc,) for sc in new_sap_set],
                )
                cur_del = conn.execute(
                    "DELETE FROM mdm_material_map WHERE sap_code NOT IN (SELECT sap_code FROM _tmp_ai_mdm_saps)"
                )
                cleaned_stale = int(cur_del.rowcount or 0)
                conn.execute("DROP TABLE IF EXISTS _tmp_ai_mdm_saps")
            stats["material_rows"] = len(rows_to_insert)
            stats["material_cleaned"] = cleaned_stale
            stats["missing_mdm"] = missing_mdm
            stats["sheets"].append("AI-Material Data")

        if agg is not None:
            # 编码以 AI-Material Data 为唯一权威源：用 mdm_material_map 的 design_code 覆盖 SAP 侧可能存在的垃圾内控码
            mdm_design_by_sap = {
                str(r["sap_code"]): str(r["design_code"] or "")
                for r in conn.execute("SELECT sap_code, design_code FROM mdm_material_map WHERE design_code != ''").fetchall()
            }

            # 用同批次 SAP Picking 中已过账（posted_flag='X'）记录对冲合理发料减量，大幅降低异动预警误报
            sap_posted_by_key: dict[tuple[str, str], list[tuple[str, float]]] = {}
            if pick_rows:
                for pr in pick_rows:
                    if pr[5] == "X":  # posted_flag
                        p_loc = pr[11] or "1001"
                        p_sap = pr[12] or ""
                        p_qty = float(pr[15] or pr[14] or 0)
                        p_date = str(pr[20] or pr[19] or "").strip().replace(".", "-").replace("/", "-")[:10]
                        if p_sap and p_qty > 0:
                            sap_posted_by_key.setdefault((p_sap, p_loc), []).append((p_date, p_qty))

            def _sap_posted_since(sap_c: str, sloc: str, since_ts: str) -> float:
                since_day = str(since_ts or "")[:10]
                if not since_day:
                    return 0.0
                return round(
                    sum(q for d, q in sap_posted_by_key.get((sap_c, sloc), []) if d and d >= since_day),
                    4,
                )

            # 一次性批量预拉平台已核销放行单，彻底消除 12,891 行循环内逐条 SELECT 导致的长事务锁库
            issued_by_key: dict[tuple[str, str], list[tuple[str, float]]] = {}
            for ir in conn.execute(
                "SELECT sap_code, storage_loc, req_qty, updated_at FROM issue_permit WHERE status = 'SUCCESS'"
            ).fetchall():
                issued_by_key.setdefault((ir["sap_code"], ir["storage_loc"]), []).append(
                    (str(ir["updated_at"] or ""), float(ir["req_qty"] or 0))
                )

            def _platform_issued_since(sap_c: str, sloc: str, since_ts: str) -> float:
                if not since_ts:
                    return 0.0
                return round(
                    sum(q for u_ts, q in issued_by_key.get((sap_c, sloc), []) if u_ts >= since_ts),
                    4,
                )

            old_rows = conn.execute("SELECT sap_code, storage_loc, sap_qty, synced_at FROM sap_stock_snapshot").fetchall()
            old_map = {(x["sap_code"], x["storage_loc"]): (float(x["sap_qty"] or 0), x["synced_at"]) for x in old_rows}
            prev_pos_cnt = sum(1 for v in old_map.values() if v[0] > 0)
            new_pos_cnt = sum(1 for info in agg.values() if float(info["qty"] or 0) > 0)
            _check_import_circuit_breaker(
                "SAP库存快照(sap_stock_snapshot)", prev_pos_cnt, new_pos_cnt, force=bypass_circuit_breaker, min_prev=100, max_drop_ratio=0.80
            )

            stock_upsert_rows = []
            variance_insert_rows = []
            for (sap_code, loc), info in agg.items():
                prev_qty = old_map.get((sap_code, loc), (info["qty"], None))[0]
                prev_sync = old_map.get((sap_code, loc), (info["qty"], None))[1]

                if prev_sync and info["qty"] < prev_qty:
                    cur_issued = _platform_issued_since(sap_code, loc, prev_sync)
                    explained = max(cur_issued, _sap_posted_since(sap_code, loc, prev_sync))
                    unexplained = round((prev_qty - explained) - info["qty"], 4)
                    if unexplained > 0.0001:
                        variance_insert_rows.append((sap_code, loc, prev_qty, explained, info["qty"], unexplained, ts))
                        alerts_added += 1

                # 以 AI-Material Data 内控编码为主，压制 SAP 库存表中的垃圾内控编码
                auth_design_code = mdm_design_by_sap.get(sap_code) or info["design_code"]
                stock_upsert_rows.append(
                    (sap_code, auth_design_code, loc, info["storage_desc"], info["bin_loc"], info["qty"], prev_qty, info["unit"], path.name, ts)
                )

            conn.executemany(
                """
                INSERT INTO sap_stock_snapshot (
                    sap_code, design_code, storage_loc, storage_desc, bin_loc, sap_qty, prev_sap_qty, unit, source_file, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sap_code, storage_loc) DO UPDATE SET
                    design_code = excluded.design_code,
                    storage_desc = excluded.storage_desc,
                    bin_loc = excluded.bin_loc,
                    prev_sap_qty = sap_stock_snapshot.sap_qty,
                    sap_qty = excluded.sap_qty,
                    unit = excluded.unit,
                    source_file = excluded.source_file,
                    synced_at = excluded.synced_at
                """,
                stock_upsert_rows,
            )

            # 清零归零保护：上次有正库存、本次 SAP 导出中已消失的料号，必须显式归零，杜绝假库存残留
            zeroed_keys = []
            for (sap_code, loc), (prev_qty, prev_sync) in old_map.items():
                if (sap_code, loc) in agg or prev_qty <= 0:
                    continue
                if prev_sync:
                    cur_issued = _platform_issued_since(sap_code, loc, prev_sync)
                    explained = max(cur_issued, _sap_posted_since(sap_code, loc, prev_sync))
                    unexplained = round((prev_qty - explained) - 0.0, 4)
                    if unexplained > 0.0001:
                        variance_insert_rows.append((sap_code, loc, prev_qty, explained, 0.0, unexplained, ts))
                        alerts_added += 1
                zeroed_keys.append((path.name, ts, sap_code, loc))

            if zeroed_keys:
                conn.executemany(
                    """
                    UPDATE sap_stock_snapshot
                    SET prev_sap_qty = sap_qty, sap_qty = 0, source_file = ?, synced_at = ?
                    WHERE sap_code = ? AND storage_loc = ?
                    """,
                    zeroed_keys,
                )
            if variance_insert_rows:
                conn.executemany(
                    """
                    INSERT INTO stock_variance_alert (
                        sap_code, storage_loc, prev_qty, platform_issued_qty, curr_qty, unexplained_drop, alert_status, detected_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?)
                    """,
                    variance_insert_rows,
                )
            zeroed_rows = len(zeroed_keys)

            stats["inventory_rows"] = len(agg)
            stats["inventory_zeroed"] = zeroed_rows
            stats["variance_alerts"] = alerts_added
            stats["sheets"].append("SAP Inventory")

        if pick_rows is not None:
            prev_pick_cnt = int(conn.execute("SELECT COUNT(*) FROM sap_picking_records").fetchone()[0] or 0)
            _check_import_circuit_breaker(
                "SAP领料快照(sap_picking_records)", prev_pick_cnt, len(pick_rows), force=bypass_circuit_breaker, min_prev=100, max_drop_ratio=0.80
            )
            conn.execute("DELETE FROM sap_picking_records")
            conn.executemany(
                """
                INSERT INTO sap_picking_records (
                    pick_no, pick_item, order_no, order_desc, approval_status, posted_flag, deleted_flag, closed_flag,
                    applicant_name, applicant_dept, creator_sap_user, storage_loc, sap_code, material_desc,
                    pick_qty, posted_qty, unit, move_type, material_doc, create_date, post_date, header_remark,
                    is_unposted_active, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                pick_rows,
            )
            stats["picking_rows"] = len(pick_rows)
            stats["unposted_active"] = unposted_cnt
            stats["sheets"].append("SAP Picking")

        zero_note = f" (清零:{stats.get('inventory_zeroed', 0)})" if stats.get("inventory_zeroed") else ""
        conn.execute(
            """
            INSERT INTO file_ingest_log (file_type, file_name, file_md5, rows_ok, rows_warn, detail, ingested_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "物料数据汇总",
                path.name,
                md5,
                stats["material_rows"] + stats["inventory_rows"] + stats["picking_rows"],
                stats["unposted_active"] + stats["missing_mdm"],
                f"主数据:{stats['material_rows']} | 库存:{stats['inventory_rows']}{zero_note} | 领料:{stats['picking_rows']} (未过账预警:{stats['unposted_active']}) | 缺MDM:{stats['missing_mdm']}",
                ts,
            ),
        )
    return stats


def import_purchase_list_workbook(path: Path, force: bool = False, bypass_circuit_breaker: bool = False) -> dict:
    """导入《采购清单_*.xlsx》：严格按 AF 列(索引31)剔除 已取消 和 已入库；编码优先以 AI-Material Data 为主"""
    md5 = file_md5(path)
    if not force and _already_ingested(md5):
        return {"skipped": True, "reason": "文件内容未变化(MD5一致)", "file": path.name}

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet_name = "采购清单" if "采购清单" in wb.sheetnames else wb.sheetnames[0]
    wb.close()

    df = pd.read_excel(path, sheet_name=sheet_name, dtype=str)
    ts = now_str()

    # 构建 AI-Material Data 权威映射（大小写归一，优先取带正式 MDM 码的映射）
    with db_read() as conn:
        dmap: dict[str, str] = {}
        for r in conn.execute(
            """
            SELECT design_code, sap_code, mdm_code
            FROM mdm_material_map
            WHERE design_code != ''
            ORDER BY CASE WHEN COALESCE(mdm_code, '') != '' THEN 1 ELSE 0 END ASC
            """
        ).fetchall():
            dc_key = str(r["design_code"] or "").strip().upper()
            if dc_key:
                dmap[dc_key] = str(r["sap_code"] or "").strip()

    po_rows = []
    excluded_received = 0
    excluded_cancelled = 0
    received_by_oa = {}  # (oa_no, sap_code, project_code) -> qty
    received_design = {}
    has_af = df.shape[1] >= 32

    for _, r in df.iterrows():
        af_val = clean_str(r.iloc[31]) if has_af else clean_str(r.get("SAP入库"))
        if af_val == "已取消":
            excluded_cancelled += 1
            continue

        raw_sap_code = clean_str(r.get("SAP料号"))
        design_code = clean_str(r.get("内控料号"))
        # 核心编码优先级：以 AI-Material Data 映射为唯一权威，压制采购表/SAP 侧可能存在的错误/垃圾料号
        ai_sap = dmap.get(design_code.upper(), "") if design_code else ""
        sap_code = ai_sap or raw_sap_code or design_code
        if not sap_code:
            if af_val == "已入库":
                excluded_received += 1
            continue

        qty = to_float(r.get("数量"))
        if qty <= 0:
            if af_val == "已入库":
                excluded_received += 1
            continue

        proj_val = clean_str(r.get("项目")).upper()
        oa_val = clean_str(r.get("OA申请号"))

        if af_val == "已入库":
            excluded_received += 1
            if proj_val:
                k = (oa_val, sap_code, proj_val)
                received_by_oa[k] = round(received_by_oa.get(k, 0.0) + qty, 4)
                if design_code:
                    received_design[(sap_code, proj_val)] = design_code
            continue

        po_rows.append((
            proj_val,
            oa_val,
            design_code,
            sap_code,
            clean_str(r.get("物料名称")),
            clean_str(r.get("规格型号")),
            qty,
            clean_str(r.get("单位")),
            clean_str(r.get("项目需求日")),
            clean_str(r.get("合同交期")),
            clean_str(r.get("采购状态")),
            af_val or "在途",
            clean_str(r.get("合同号")),
            clean_str(r.get("对接人/设计")),
            clean_str(r.get("采购员")),
            clean_str(r.get("下单供方")),
            clean_str(r.get("备注")),
            ts,
        ))

    cfg = load_config()
    auto_lock_enabled = cfg.get("auto_lock_po_arrival", True)
    auto_locked_cnt = 0

    with db_write() as conn:
        prev_po_cnt = int(conn.execute("SELECT COUNT(*) FROM sap_po_open").fetchone()[0] or 0)
        _check_import_circuit_breaker(
            "采购在途清单(sap_po_open)", prev_po_cnt, len(po_rows), force=bypass_circuit_breaker, min_prev=50, max_drop_ratio=0.80
        )
        # 按 (oa_no, sap_code, project_code) 细粒度快照上一期在途，避免同期新下单抵消总量差值导致漏锁
        prev_open_by_oa = {}
        for pr in conn.execute("SELECT COALESCE(oa_no,'') AS oa_no, sap_code, project_code, SUM(open_qty) AS q FROM sap_po_open WHERE project_code != '' GROUP BY COALESCE(oa_no,''), sap_code, project_code").fetchall():
            prev_open_by_oa[(pr["oa_no"], pr["sap_code"], pr["project_code"])] = float(pr["q"] or 0)

        conn.execute("DELETE FROM sap_po_open")
        conn.executemany(
            """
            INSERT INTO sap_po_open (
                project_code, oa_no, design_code, sap_code, material_name, spec, open_qty, unit,
                req_date, contract_delivery, po_status, af_status, contract_no, designer_name,
                buyer, supplier, remark, synced_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            po_rows,
        )

        # 在途入库自动防抢料：按 (oa_no, sap_code, project_code) 精确识别新入库，并结合 po_arrival_lock_log 去重
        if auto_lock_enabled and prev_open_by_oa and received_by_oa:
            new_open_by_oa = {}
            for row in po_rows:
                p_proj, p_oa, p_sap, p_qty = row[0], row[1] or "", row[3], float(row[6] or 0)
                if p_proj:
                    k_oa = (p_oa, p_sap, p_proj)
                    new_open_by_oa[k_oa] = round(new_open_by_oa.get(k_oa, 0.0) + p_qty, 4)

            # 读取已锁定过的 (oa_no, sap_code, project_code) 防止重复导入重复叠加
            already_locked_oas = set()
            for lr in conn.execute("SELECT oa_nos, sap_code, project_code FROM po_arrival_lock_log WHERE oa_nos != ''").fetchall():
                for tok in str(lr["oa_nos"] or "").split(","):
                    tok = tok.strip()
                    if tok:
                        already_locked_oas.add((tok, lr["sap_code"], lr["project_code"]))

            # 按 (sap_code, project_code) 汇总本次各 OA 新入库量
            arrived_agg = {}  # (sap_code, proj) -> [qty, set(oa_no)]
            for (oa_no, sap_code, proj), prev_q in prev_open_by_oa.items():
                rec_q = received_by_oa.get((oa_no, sap_code, proj), 0.0)
                if rec_q <= 0:
                    continue
                if oa_no and (oa_no, sap_code, proj) in already_locked_oas:
                    continue
                dropped = round(prev_q - new_open_by_oa.get((oa_no, sap_code, proj), 0.0), 4)
                if dropped <= 0:
                    continue
                inc = round(min(dropped, rec_q), 4)
                if inc <= 0:
                    continue
                entry = arrived_agg.setdefault((sap_code, proj), [0.0, set()])
                entry[0] = round(entry[0] + inc, 4)
                if oa_no:
                    entry[1].add(oa_no)

            for (sap_code, proj), (newly_arrived, oa_set) in arrived_agg.items():
                if newly_arrived <= 0:
                    continue
                ex_row = conn.execute(
                    "SELECT * FROM project_reservation WHERE UPPER(project_code)=UPPER(?) AND sap_code=? ORDER BY remaining_qty DESC LIMIT 1",
                    (proj, sap_code),
                ).fetchone()
                if ex_row:
                    loc = ex_row["storage_loc"]
                    before_rem = float(ex_row["remaining_qty"] or 0)
                    before_arr = float(ex_row["arrived_locked_qty"] or 0)
                    before_def = float(ex_row["borrow_deferred_qty"] or 0)
                    new_arr = round(before_arr + newly_arrived, 4)
                    new_rem = max(before_rem, new_arr)
                    new_def = min(new_rem, max(0.0, round(before_def - newly_arrived, 4)))
                    new_target = round(float(ex_row["consumed_qty"] or 0) + new_rem, 4)
                    new_src = "MERGED" if ex_row["lock_source"] == "MANUAL" else "AUTO_PO_ARRIVAL"
                    conn.execute(
                        "UPDATE project_reservation SET target_qty=?, remaining_qty=?, arrived_locked_qty=?, borrow_deferred_qty=?, lock_source=?, updated_by='系统自动(在途入库)', updated_at=? WHERE id=?",
                        (new_target, new_rem, new_arr, new_def, new_src, ts, ex_row["id"]),
                    )
                else:
                    s_loc_row = conn.execute(
                        "SELECT storage_loc FROM sap_stock_snapshot WHERE sap_code=? ORDER BY sap_qty DESC LIMIT 1",
                        (sap_code,),
                    ).fetchone()
                    loc = s_loc_row["storage_loc"] if s_loc_row else (cfg.get("default_storage_loc") or "1001")
                    before_rem = 0.0
                    new_rem = newly_arrived
                    conn.execute(
                        """INSERT INTO project_reservation
                           (project_code, sap_code, storage_loc, target_qty, consumed_qty, remaining_qty, arrived_locked_qty, lock_source, priority, remark, updated_by, updated_at)
                           VALUES (?, ?, ?, ?, 0, ?, ?, 'AUTO_PO_ARRIVAL', 2, '在途入库自动防抢锁定', '系统自动(在途入库)', ?)""",
                        (proj, sap_code, loc, newly_arrived, newly_arrived, newly_arrived, ts),
                    )

                oas_str = ",".join(sorted(oa_set))
                dcode = received_design.get((sap_code, proj), "")
                conn.execute(
                    "INSERT INTO po_arrival_lock_log (project_code, sap_code, design_code, storage_loc, arrived_qty, locked_qty, oa_nos, file_name, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (proj, sap_code, dcode, loc, newly_arrived, newly_arrived, oas_str, path.name, ts),
                )
                conn.execute(
                    "INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (proj, sap_code, loc, "在途入库自动锁", before_rem, new_rem, f"采购清单AF已入库({oas_str or path.name})", "系统自动", ts),
                )
                auto_locked_cnt += 1

        conn.execute(
            """
            INSERT INTO file_ingest_log (file_type, file_name, file_md5, rows_ok, rows_warn, detail, ingested_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "采购在途清单",
                path.name,
                md5,
                len(po_rows),
                0,
                f"有效在途:{len(po_rows)} | 剔除已入库:{excluded_received} | 剔除已取消:{excluded_cancelled} | 在途入库自动锁:{auto_locked_cnt}",
                ts,
            ),
        )

    return {
        "file": path.name,
        "open_po_rows": len(po_rows),
        "excluded_received": excluded_received,
        "excluded_cancelled": excluded_cancelled,
    }


def detect_and_import_excel(path: Path, force: bool = False, bypass_circuit_breaker: bool = False) -> dict:
    if not wait_file_ready(path):
        return {"error": f"文件被占用或为空: {path.name}"}
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheets = wb.sheetnames
    wb.close()

    if any(s in sheets for s in ("AI-Material Data", "SAP Inventory", "SAP Picking")):
        return import_material_summary_workbook(path, force=force, bypass_circuit_breaker=bypass_circuit_breaker)
    if "采购清单" in sheets or "采购" in path.name:
        return import_purchase_list_workbook(path, force=force, bypass_circuit_breaker=bypass_circuit_breaker)
    return {"error": f"无法识别的 Excel 模版: {path.name} (工作表: {sheets})"}


def resolve_watch_dir(raw_dir: str, fallback: str) -> Path:
    val = (raw_dir or "").strip() or fallback
    d = Path(val)
    if not d.is_absolute():
        d = BASE_DIR / d
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return d


def scan_source_dir(source_type: str, force: bool = False) -> list[dict]:
    """扫描指定数据源目录：material_summary（物料数据汇总）或 purchase_list（采购清单）"""
    cfg = load_config()
    if source_type == "material_summary":
        watch_dir = resolve_watch_dir(cfg.get("material_summary_dir", ""), "data/inbox/material_summary")
    elif source_type == "purchase_list":
        watch_dir = resolve_watch_dir(cfg.get("purchase_list_dir", ""), "data/inbox/purchase_list")
    else:
        watch_dir = resolve_watch_dir(cfg.get("inbox_dir", ""), "data/inbox")

    if not watch_dir.exists() or not watch_dir.is_dir():
        msg = f"目录不存在或无法访问: {watch_dir}"
        logger.warning("[scan_source_dir:%s] %s", source_type, msg)
        return [{"source": source_type, "error": msg}]

    try:
        files = sorted(
            [f for f in watch_dir.iterdir() if f.is_file() and f.suffix.lower() in (".xlsx", ".xls") and not f.name.startswith("~$")],
            key=lambda f: f.stat().st_mtime,
            reverse=True,
        )
    except Exception as e:
        logger.error("[scan_source_dir:%s] 读取目录异常(%s): %s", source_type, watch_dir, e)
        return [{"source": source_type, "dir": str(watch_dir), "error": f"读取目录失败: {e}"}]
    if not files:
        return []

    # 若指定了单一数据源目录，仅抓取最新修改的 Excel 文件（避免历史备份重复覆盖）
    target_files = files[:1] if source_type in ("material_summary", "purchase_list") else files
    results = []
    for f in target_files:
        try:
            if source_type == "material_summary":
                res = import_material_summary_workbook(f, force=force)
            elif source_type == "purchase_list":
                res = import_purchase_list_workbook(f, force=force)
            else:
                res = detect_and_import_excel(f, force=force)
            res["source"] = source_type
            res["dir"] = str(watch_dir)
            results.append(res)
        except Exception as e:
            logger.error("[scan_source_dir:%s] 导入失败 file=%s: %s", source_type, f.name, e)
            results.append({"source": source_type, "dir": str(watch_dir), "file": f.name, "error": str(e)})
    return results


def scan_inbox_once(force: bool = False) -> list[dict]:
    cfg = load_config()
    results = []
    # 1. 优先扫描物料数据汇总目录，确保主数据映射表先就绪
    results.extend(scan_source_dir("material_summary", force=force))
    # 2. 扫描采购清单目录
    results.extend(scan_source_dir("purchase_list", force=force))
    # 3. 兼容旧版通用 inbox 目录
    legacy = resolve_watch_dir(cfg.get("inbox_dir", ""), "data/inbox")
    if legacy.exists():
        legacy_files = sorted(
            [f for f in legacy.iterdir() if f.is_file() and f.suffix.lower() in (".xlsx", ".xls") and not f.name.startswith("~$")],
            key=lambda f: (0 if "汇总" in f.name or "物料" in f.name else 1, f.name),
        )
        for f in legacy_files:
            try:
                res = detect_and_import_excel(f, force=force)
                res["source"] = "legacy_inbox"
                results.append(res)
            except Exception as e:
                results.append({"source": "legacy_inbox", "file": f.name, "error": str(e)})

    # 4. 每次 Excel 抓取完成后，用最新快照回写领料单审批状态。
    #    这样审批状态来源于每日 Excel，而不是逐个登录 SAP 用 OCR 识别；
    #    只有 Excel 确认为「批准」的单才进入等待拉取 PDF 的队列。
    try:
        from .approval_sync import sync_approval_from_picking_records
        sync_res = sync_approval_from_picking_records()
        results.append({"source": "approval_sync", "result": sync_res})
    except Exception as e:
        results.append({"source": "approval_sync", "error": str(e)})
    return results

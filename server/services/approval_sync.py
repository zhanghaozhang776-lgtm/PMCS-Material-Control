"""
基于 SAP Picking 全量快照（Excel）回写领料单审批状态。

数据来源链路：
  data/inbox 定期抓取《物料数据汇总.xlsx》
    → importer.import_material_summary_workbook 解析「SAP Picking」工作表
    → 写入 sap_picking_records（含 approval_status、取货单号、过账/删除/关闭标识）

本模块职责：
  每次 Excel 抓取完成后，把 sap_picking_records 中的审批状态按「领料单号」
  回写到 issue_permit.sap_approval_status，使审批状态来源于每日 Excel 快照，
  不再依赖逐个登录 SAP 用 OCR 识别状态。

  只有在 Excel 中确认为「批准」的领料单，才标记为「待打印PDF」，
  由独立助手进 SAP 只做「全选 → 打印 → 存 PDF」这一件事。
"""
import logging
import re
from collections import defaultdict

from ..database import db_read, db_write, now_str

logger = logging.getLogger("pmcs.approval_sync")
_PMCS_FLOW_RE = re.compile(r"\[PMCS:([A-Za-z0-9_-]+)\]")

# Excel「审批状态」→ PMCS 内部状态
# 批准：Excel 已确认审批通过，进入"等待助手拉取 PDF"
STATUS_APPROVED_NEED_PDF = "待打印PDF"
STATUS_REJECTED = "拒绝"
STATUS_DELETED = "已删除"
STATUS_CLOSED = "已关闭"
STATUS_PREPARING = "准备中"
# 该单还没出现在 Excel 快照里（刚建单，等下次同步）
STATUS_WAITING_EXCEL = "等待Excel确认"

# 这些状态已有终态或不再需要跟踪，回写时跳过
_SKIP_PERMIT_STATUS = ("CANCELLED", "EXPIRED", "SUCCESS")


def _aggregate_by_pick_no(
    conn,
    target_pick_nos: set[str] | None = None,
    include_pmcs_tagged: bool = True,
) -> dict[str, dict]:
    """
    把同一领料单号的多行明细聚合成审批、删除/关闭与过账摘要：
    - all_posted：所有未删除明细均已标 posted_flag='X' → True（SAP 已过账发料，可自动核销）。
    - all_deleted：该领料单全部明细均已标 deleted_flag='X' → True（SAP 已删除，可自动释放锁单）。
    - all_closed：未全量过账，且全部未删除明细均已标 closed_flag='X' → True（SAP 已关闭，可自动释放锁单）。
    - status：任一有效行包含「拒绝」→ 拒绝；全部批准 → 待打印PDF；否则准备中。
    - material_doc：提取 SAP 过账物料凭证号（若无则回退单号）。
    """
    pick_filter: set[str] = {p.strip() for p in (target_pick_nos or set()) if p and p.strip()}
    if target_pick_nos is not None:
        if include_pmcs_tagged:
            tag_rows = conn.execute(
                "SELECT DISTINCT pick_no FROM sap_picking_records WHERE pick_no != '' AND header_remark LIKE '%[PMCS:%'"
            ).fetchall()
            for tr in tag_rows:
                tp = (tr["pick_no"] or "").strip()
                if tp:
                    pick_filter.add(tp)
        if not pick_filter:
            return {}
        rows = []
        p_list = sorted(pick_filter)
        for i in range(0, len(p_list), 500):
            chunk = p_list[i : i + 500]
            ph = ",".join("?" for _ in chunk)
            rows.extend(
                conn.execute(
                    f"""
                    SELECT pick_no, approval_status, posted_flag, deleted_flag, closed_flag, material_doc,
                           sap_code, storage_loc, pick_qty, posted_qty, header_remark
                    FROM sap_picking_records
                    WHERE pick_no IN ({ph})
                    """,
                    chunk,
                ).fetchall()
            )
    else:
        rows = conn.execute(
            """
            SELECT pick_no, approval_status, posted_flag, deleted_flag, closed_flag, material_doc,
                   sap_code, storage_loc, pick_qty, posted_qty, header_remark
            FROM sap_picking_records
            WHERE pick_no != ''
            """
        ).fetchall()

    grouped: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        pno = (r["pick_no"] or "").strip()
        if pno:
            grouped[pno].append(dict(r))

    result: dict[str, dict] = {}
    for pick_no, rlist in grouped.items():
        non_deleted = [r for r in rlist if (r.get("deleted_flag") or "").strip().upper() != "X"]
        all_deleted = bool(rlist) and not non_deleted
        all_posted = bool(non_deleted) and all(
            (r.get("posted_flag") or "").strip().upper() == "X" for r in non_deleted
        )
        open_rows = [r for r in non_deleted if (r.get("closed_flag") or "").strip().upper() != "X"]
        all_closed = bool(non_deleted) and not all_posted and not open_rows

        check_rows = open_rows or non_deleted or rlist
        statuses = {
            (r.get("approval_status") or "").strip()
            for r in check_rows
            if (r.get("approval_status") or "").strip()
        }
        if any("拒绝" in s for s in statuses):
            agg_status = STATUS_REJECTED
        elif statuses and all(s == "批准" for s in statuses):
            agg_status = STATUS_APPROVED_NEED_PDF
        elif any(s in ("批准", STATUS_APPROVED_NEED_PDF) for s in statuses):
            agg_status = STATUS_PREPARING
        else:
            agg_status = STATUS_PREPARING

        mat_doc = next(
            ((r.get("material_doc") or "").strip() for r in non_deleted if (r.get("material_doc") or "").strip()),
            "",
        )
        # 按 (sap_code, storage_loc) 聚合实际过账数量 posted_qty，防止部分过账时多扣项目预留，并支持行级自动核销
        posted_qty_by_item: dict[tuple[str, str], float] = {}
        posted_items: set[tuple[str, str]] = set()
        posted_doc_by_item: dict[tuple[str, str], str] = {}
        flow_tags: set[str] = set()
        for r in non_deleted:
            if (r.get("posted_flag") or "").strip().upper() == "X":
                k_item = (str(r.get("sap_code") or "").strip(), str(r.get("storage_loc") or "").strip())
                posted_items.add(k_item)
                pq = float(r.get("posted_qty") or 0)
                if pq > 0:
                    posted_qty_by_item[k_item] = round(posted_qty_by_item.get(k_item, 0.0) + pq, 4)
                mdoc_r = (r.get("material_doc") or "").strip()
                if mdoc_r and k_item not in posted_doc_by_item:
                    posted_doc_by_item[k_item] = mdoc_r
            hr = str(r.get("header_remark") or "")
            for m_tag in _PMCS_FLOW_RE.findall(hr):
                if m_tag:
                    flow_tags.add(m_tag.strip())
        result[pick_no] = {
            "status": agg_status,
            "all_posted": all_posted,
            "all_deleted": all_deleted,
            "all_closed": all_closed,
            "material_doc": mat_doc or pick_no,
            "posted_qty_by_item": posted_qty_by_item,
            "posted_items": posted_items,
            "posted_doc_by_item": posted_doc_by_item,
            "flow_tags": flow_tags,
        }
    return result


def sync_approval_from_picking_records() -> dict:
    """
    用 sap_picking_records 的最新审批、删除/关闭与过账状态回写 issue_permit 与 sap_rpa_queue：
    1. SAP 已过账（posted_flag='X'）→ 自动核销 issue_permit / issue_audit_trail / sap_rpa_queue 并核减项目预留；
    2. SAP 已删除/已关闭（deleted_flag='X' / closed_flag='X'）→ 自动释放锁单并终结队列；
    3. OA 已拒绝（拒绝）→ 自动释放锁单（issue_permit 置 CANCELLED、留痕置 CANCELLED、队列置 CANCELLED）；
    4. 审批状态回写按 permit_no / sap_pick_no / batch_id 联动多行批次。
    """
    ts = now_str()
    stats = {
        "checked": 0,
        "updated": 0,
        "approved": 0,
        "rejected": 0,
        "deleted_closed_released": 0,
        "failed_healed": 0,
        "preparing": 0,
        "posted_reconciled": 0,
        "not_found": 0,
        "skipped": 0,
        "details": [],
    }

    with db_read() as conn:
        unclaimed_permits = [
            dict(r) for r in conn.execute(
                """
                SELECT permit_no, rpa_batch_id
                FROM issue_permit
                WHERE COALESCE(sap_pick_no, '') = ''
                  AND rpa_batch_id != ''
                  AND status IN ('QUEUED', 'RUNNING', 'FAILED', 'MANUAL_VERIFY')
                """
            ).fetchall()
        ]
        permits = [
            dict(r) for r in conn.execute(
                f"""
                SELECT permit_no, rpa_batch_id, project_code, sap_code, storage_loc, req_qty,
                       sap_pick_no, sap_approval_status, sap_pdf_path, sap_doc_no, status
                FROM issue_permit
                WHERE sap_pick_no != ''
                  AND status NOT IN ({",".join("?" for _ in _SKIP_PERMIT_STATUS)})
                ORDER BY created_at ASC
                """,
                _SKIP_PERMIT_STATUS,
            ).fetchall()
        ]
        if not permits and not unclaimed_permits:
            return stats
        target_pnos = {(p["sap_pick_no"] or "").strip() for p in permits if (p["sap_pick_no"] or "").strip()}
        by_pick = _aggregate_by_pick_no(conn, target_pick_nos=target_pnos, include_pmcs_tagged=bool(unclaimed_permits))
        flow_to_pick: dict[str, str] = {}
        for pno_k, pinfo in by_pick.items():
            for ft in pinfo.get("flow_tags") or ():
                flow_to_pick[ft] = pno_k
        if not flow_to_pick:
            unclaimed_permits = []

    if not by_pick:
        return stats

    with db_write() as conn:
        # [优先 0] 反向认领：对已点击创建但 OCR 漏认/回调超时导致无单号的悬疑单，通过抬头备注 [PMCS:FL...] 自动认领真实 SAP 单号！
        claimed_pnos: set[str] = set()
        for up in unclaimed_permits:
            bid_u = (up.get("rpa_batch_id") or "").strip()
            matched_pno = flow_to_pick.get(bid_u, "")
            if not matched_pno:
                continue
            conn.execute(
                "UPDATE issue_permit SET sap_pick_no=?, sap_doc_no=?, updated_at=? WHERE permit_no=? AND COALESCE(sap_pick_no,'')=''",
                (matched_pno, matched_pno, ts, up["permit_no"]),
            )
            conn.execute(
                "UPDATE sap_rpa_queue SET sap_pick_no=?, sap_doc_no=?, updated_at=? WHERE (permit_no=? OR batch_id=?) AND COALESCE(sap_pick_no,'')=''",
                (matched_pno, matched_pno, ts, up["permit_no"], bid_u),
            )
            claimed_pnos.add(up["permit_no"])
        if claimed_pnos:
            ph_c = ",".join("?" for _ in claimed_pnos)
            extra_claimed = [
                dict(r) for r in conn.execute(
                    f"""
                    SELECT permit_no, rpa_batch_id, project_code, sap_code, storage_loc, req_qty,
                           sap_pick_no, sap_approval_status, sap_pdf_path, sap_doc_no, status
                    FROM issue_permit
                    WHERE permit_no IN ({ph_c})
                      AND status NOT IN ({",".join("?" for _ in _SKIP_PERMIT_STATUS)})
                    """,
                    list(claimed_pnos) + list(_SKIP_PERMIT_STATUS),
                ).fetchall()
            ]
            permits.extend(extra_claimed)
            stats["reverse_claimed"] = len(claimed_pnos)
        for p in permits:
            stats["checked"] += 1
            pick_no = (p["sap_pick_no"] or "").strip()
            batch_id = (p.get("rpa_batch_id") or "").strip()
            if not pick_no:
                stats["skipped"] += 1
                continue

            info = by_pick.get(pick_no)
            if not info:
                # 已有 PDF 且 Excel 暂未含此单：保留现状
                if (p["sap_pdf_path"] or "").strip():
                    stats["skipped"] += 1
                    continue
                stats["not_found"] += 1
                cur = (p["sap_approval_status"] or "").strip()
                if cur in (STATUS_REJECTED, STATUS_APPROVED_NEED_PDF, "批准", "失败"):
                    stats["skipped"] += 1
                    stats["details"].append({
                        "permit_no": p["permit_no"],
                        "sap_pick_no": pick_no,
                        "from": cur,
                        "to": cur,
                        "note": "Excel 无此单，保留已有结论",
                    })
                    continue
                if cur != STATUS_WAITING_EXCEL:
                    conn.execute(
                        "UPDATE issue_permit SET sap_approval_status=?, sap_error_msg=?, updated_at=? WHERE permit_no=?",
                        (
                            STATUS_WAITING_EXCEL,
                            "该领料单尚未出现在最新 Excel 快照中，等下次数据同步获取审批状态",
                            ts,
                            p["permit_no"],
                        ),
                    )
                    conn.execute(
                        "UPDATE sap_rpa_queue SET approval_status=?, step_msg=?, updated_at=? WHERE permit_no=? OR sap_pick_no=? OR (? != '' AND batch_id=?)",
                        (STATUS_WAITING_EXCEL, "等待 Excel 快照确认审批状态", ts, p["permit_no"], pick_no, batch_id, batch_id),
                    )
                    stats["updated"] += 1
                    stats["details"].append({
                        "permit_no": p["permit_no"],
                        "sap_pick_no": pick_no,
                        "from": p["sap_approval_status"],
                        "to": STATUS_WAITING_EXCEL,
                    })
                else:
                    stats["skipped"] += 1
                continue

            # [优先 1] SAP 已过账发料（整单全过账，或该明细行已标 posted_flag='X'）→ 自动核销放行单并核减项目预留
            item_key = (str(p["sap_code"] or "").strip(), str(p["storage_loc"] or "").strip())
            item_posted = item_key in (info.get("posted_items") or set())
            if info["all_posted"] or item_posted:
                item_doc = (info.get("posted_doc_by_item") or {}).get(item_key, "")
                final_doc = (p.get("sap_doc_no") or "").strip() or item_doc or info["material_doc"] or pick_no
                conn.execute(
                    "UPDATE issue_permit SET status='SUCCESS', sap_approval_status='批准', sap_doc_no=?, sap_error_msg='', updated_at=? WHERE permit_no=?",
                    (final_doc, ts, p["permit_no"]),
                )
                conn.execute(
                    """
                    UPDATE issue_audit_trail
                    SET exec_status='SUCCESS', sap_doc_no=?
                    WHERE permit_no IN (?, ?) AND sap_code=? AND storage_loc=?
                      AND exec_status NOT IN ('SUCCESS', 'CANCELLED')
                    """,
                    (final_doc, p["permit_no"], batch_id or p["permit_no"], p["sap_code"], p["storage_loc"]),
                )
                if info["all_posted"]:
                    conn.execute(
                        """
                        UPDATE sap_rpa_queue
                        SET status='SUCCESS', approval_status='批准', sap_doc_no=?,
                            step_msg='SAP 已过账发料，系统自动核销', finished_at=COALESCE(NULLIF(finished_at,''), ?), updated_at=?
                        WHERE permit_no=? OR sap_pick_no=? OR (? != '' AND batch_id=?)
                        """,
                        (final_doc, ts, ts, p["permit_no"], pick_no, batch_id, batch_id),
                    )
                else:
                    rem_open = conn.execute(
                        "SELECT COUNT(*) FROM issue_permit WHERE ((? != '' AND rpa_batch_id=?) OR permit_no=?) AND status NOT IN ('SUCCESS', 'CANCELLED', 'EXPIRED')",
                        (batch_id, batch_id, p["permit_no"]),
                    ).fetchone()[0]
                    if int(rem_open or 0) == 0:
                        conn.execute(
                            """
                            UPDATE sap_rpa_queue
                            SET status='SUCCESS', approval_status='批准', sap_doc_no=?,
                                step_msg='SAP 已过账发料，系统自动核销', finished_at=COALESCE(NULLIF(finished_at,''), ?), updated_at=?
                            WHERE permit_no=? OR sap_pick_no=? OR (? != '' AND batch_id=?)
                            """,
                            (final_doc, ts, ts, p["permit_no"], pick_no, batch_id, batch_id),
                        )
                resv = conn.execute(
                    "SELECT * FROM project_reservation WHERE UPPER(project_code)=UPPER(?) AND sap_code=? AND storage_loc=?",
                    (p["project_code"], p["sap_code"], p["storage_loc"]),
                ).fetchone()
                if resv and float(resv["remaining_qty"]) > 0:
                    # 优先按 SAP 实际过账数量 posted_qty 核减预留，避免部分发料时按申请量多扣项目预留
                    posted_map = info.get("posted_qty_by_item") or {}
                    actual_posted = float(posted_map.get(item_key, 0.0) or 0.0)
                    req_q = float(p["req_qty"] or 0)
                    deduct_base = min(req_q, actual_posted) if actual_posted > 0 else req_q
                    deduct = min(float(resv["remaining_qty"]), deduct_base)
                    if deduct > 0:
                        new_cons = round(float(resv["consumed_qty"]) + deduct, 4)
                        new_rem = max(0.0, round(float(resv["target_qty"]) - new_cons, 4))
                        new_arr = max(0.0, round(float(resv["arrived_locked_qty"] or 0) - deduct, 4))
                        new_arr = min(new_arr, new_rem)
                        new_def = min(float(resv["borrow_deferred_qty"] or 0), new_rem)
                        conn.execute(
                            "UPDATE project_reservation SET consumed_qty=?, remaining_qty=?, arrived_locked_qty=?, borrow_deferred_qty=?, updated_by=?, updated_at=? WHERE id=?",
                            (new_cons, new_rem, new_arr, new_def, "系统自动核销", ts, resv["id"]),
                        )
                        conn.execute(
                            "INSERT INTO reservation_change_log (project_code, sap_code, storage_loc, action_type, before_qty, after_qty, reason, operator_name, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                            (
                                p["project_code"], p["sap_code"], p["storage_loc"],
                                "领料核减", float(resv["remaining_qty"]), new_rem,
                                f"SAP过账自动核销:{pick_no}/{p['permit_no']}(实发{deduct})", "系统自动核销", ts,
                            ),
                        )
                stats["updated"] += 1
                stats["posted_reconciled"] += 1
                stats["details"].append({
                    "permit_no": p["permit_no"],
                    "sap_pick_no": pick_no,
                    "from": f"{p['status']}/{p['sap_approval_status']}",
                    "to": "SUCCESS/已过账核销",
                })
                continue

            # [优先 2] SAP 领料单已删除（deleted_flag='X'）或已关闭（closed_flag='X'）→ 自动释放锁单并终结队列
            if info.get("all_deleted") or info.get("all_closed"):
                term_label = STATUS_DELETED if info.get("all_deleted") else STATUS_CLOSED
                term_msg = f"SAP 领料单{term_label}，已自动释放锁单"
                conn.execute(
                    "UPDATE issue_permit SET status='CANCELLED', sap_approval_status=?, sap_error_msg=?, updated_at=? WHERE permit_no=?",
                    (term_label, term_msg, ts, p["permit_no"]),
                )
                conn.execute(
                    """
                    UPDATE issue_audit_trail
                    SET exec_status='CANCELLED'
                    WHERE permit_no IN (?, ?) AND sap_code=? AND storage_loc=?
                      AND exec_status NOT IN ('SUCCESS', 'CANCELLED')
                    """,
                    (p["permit_no"], batch_id or p["permit_no"], p["sap_code"], p["storage_loc"]),
                )
                conn.execute(
                    """
                    UPDATE sap_rpa_queue
                    SET status='CANCELLED', approval_status=?, step_msg=?,
                        error_msg='', finished_at=COALESCE(NULLIF(finished_at,''), ?), updated_at=?
                    WHERE permit_no=? OR sap_pick_no=? OR (? != '' AND batch_id=?)
                    """,
                    (term_label, term_msg, ts, ts, p["permit_no"], pick_no, batch_id, batch_id),
                )
                stats["updated"] += 1
                stats["deleted_closed_released"] += 1
                stats["details"].append({
                    "permit_no": p["permit_no"],
                    "sap_pick_no": pick_no,
                    "from": f"{p['status']}/{p['sap_approval_status']}",
                    "to": f"CANCELLED/{term_label}",
                })
                continue

            new_status = info["status"]

            # [优先 3] OA 审批已拒绝 → 自动释放锁单并终结队列，避免长期占锁停留在 QUEUED/WAIT_APPROVAL
            if new_status == STATUS_REJECTED:
                conn.execute(
                    "UPDATE issue_permit SET status='CANCELLED', sap_approval_status=?, sap_error_msg=?, updated_at=? WHERE permit_no=?",
                    (STATUS_REJECTED, "OA 审批已拒绝，已自动释放锁单", ts, p["permit_no"]),
                )
                conn.execute(
                    """
                    UPDATE issue_audit_trail
                    SET exec_status='CANCELLED'
                    WHERE permit_no IN (?, ?) AND sap_code=? AND storage_loc=?
                      AND exec_status NOT IN ('SUCCESS', 'CANCELLED')
                    """,
                    (p["permit_no"], batch_id or p["permit_no"], p["sap_code"], p["storage_loc"]),
                )
                conn.execute(
                    """
                    UPDATE sap_rpa_queue
                    SET status='CANCELLED', approval_status=?, step_msg='OA 审批已拒绝，已自动释放锁单',
                        error_msg='SAP/OA 审批已拒绝', finished_at=COALESCE(NULLIF(finished_at,''), ?), updated_at=?
                    WHERE permit_no=? OR sap_pick_no=? OR (? != '' AND batch_id=?)
                    """,
                    (STATUS_REJECTED, ts, ts, p["permit_no"], pick_no, batch_id, batch_id),
                )
                stats["updated"] += 1
                stats["rejected"] += 1
                stats["details"].append({
                    "permit_no": p["permit_no"],
                    "sap_pick_no": pick_no,
                    "from": f"{p['status']}/{p['sap_approval_status']}",
                    "to": "CANCELLED/拒绝",
                })
                continue

            # [优先 4] 半成功自动纠偏：此前因超时/异常被标为 FAILED / MANUAL_VERIFY，但 SAP 快照已证实该领料单真实存在且处于有效审批中
            if (p.get("status") or "") in ("FAILED", "MANUAL_VERIFY"):
                healed_app = "批准" if (p["sap_pdf_path"] or "").strip() else new_status
                healed_msg = "SAP 快照已核实领料单存在，自动恢复审批跟踪"
                conn.execute(
                    "UPDATE issue_permit SET status='QUEUED', sap_approval_status=?, sap_error_msg='', updated_at=? WHERE permit_no=?",
                    (healed_app, ts, p["permit_no"]),
                )
                conn.execute(
                    """
                    UPDATE issue_audit_trail
                    SET exec_status='QUEUED'
                    WHERE permit_no IN (?, ?) AND sap_code=? AND storage_loc=?
                      AND exec_status IN ('FAILED', 'MANUAL_VERIFY')
                    """,
                    (p["permit_no"], batch_id or p["permit_no"], p["sap_code"], p["storage_loc"]),
                )
                conn.execute(
                    """
                    UPDATE sap_rpa_queue
                    SET status='WAIT_APPROVAL', approval_status=?, step_msg=?, error_msg='', updated_at=?
                    WHERE (permit_no=? OR sap_pick_no=? OR (? != '' AND batch_id=?))
                      AND status IN ('FAILED', 'MANUAL_VERIFY')
                    """,
                    (healed_app, healed_msg, ts, p["permit_no"], pick_no, batch_id, batch_id),
                )
                stats["updated"] += 1
                stats["failed_healed"] += 1
                if healed_app == STATUS_APPROVED_NEED_PDF:
                    stats["approved"] += 1
                elif healed_app == STATUS_PREPARING:
                    stats["preparing"] += 1
                stats["details"].append({
                    "permit_no": p["permit_no"],
                    "sap_pick_no": pick_no,
                    "from": f"FAILED/{p['sap_approval_status']}",
                    "to": f"QUEUED/{healed_app}",
                })
                continue

            # 已有 PDF 且尚未过账：审批状态保留「批准」，不覆盖回「待打印PDF」
            if (p["sap_pdf_path"] or "").strip():
                stats["skipped"] += 1
                continue

            if new_status == p["sap_approval_status"]:
                stats["skipped"] += 1
                continue

            conn.execute(
                "UPDATE issue_permit SET sap_approval_status=?, sap_error_msg='', updated_at=? WHERE permit_no=?",
                (new_status, ts, p["permit_no"]),
            )
            q_msg = {
                STATUS_APPROVED_NEED_PDF: "Excel 快照确认已批准，等待拉取 PDF",
                STATUS_PREPARING: "Excel 快照显示仍在审批中",
            }.get(new_status, f"Excel 快照状态：{new_status}")
            conn.execute(
                "UPDATE sap_rpa_queue SET approval_status=?, step_msg=?, updated_at=? WHERE permit_no=? OR sap_pick_no=? OR (? != '' AND batch_id=?)",
                (new_status, q_msg, ts, p["permit_no"], pick_no, batch_id, batch_id),
            )

            stats["updated"] += 1
            if new_status == STATUS_APPROVED_NEED_PDF:
                stats["approved"] += 1
            else:
                stats["preparing"] += 1
            stats["details"].append({
                "permit_no": p["permit_no"],
                "sap_pick_no": pick_no,
                "from": p["sap_approval_status"],
                "to": new_status,
            })

    if stats["updated"]:
        logger.info(
            "审批与过账状态回写完成：更新 %s 条（过账核销 %s / 删除关闭释锁 %s / 拒绝释锁 %s / 半成功纠偏 %s / 批准待打印 %s / 准备中 %s）",
            stats["updated"],
            stats["posted_reconciled"],
            stats["deleted_closed_released"],
            stats["rejected"],
            stats["failed_healed"],
            stats["approved"],
            stats["preparing"],
        )
    return stats

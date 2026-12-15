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
from collections import defaultdict

from ..database import db_read, db_write, now_str

logger = logging.getLogger("pmcs.approval_sync")

# Excel「审批状态」→ PMCS 内部状态
# 批准：Excel 已确认审批通过，进入"等待助手拉取 PDF"
STATUS_APPROVED_NEED_PDF = "待打印PDF"
STATUS_REJECTED = "拒绝"
STATUS_PREPARING = "准备中"
# 该单还没出现在 Excel 快照里（刚建单，等下次同步）
STATUS_WAITING_EXCEL = "等待Excel确认"

# 这些状态已有终态或不再需要跟踪，回写时跳过
_SKIP_PERMIT_STATUS = ("CANCELLED", "EXPIRED", "SUCCESS")


def _aggregate_by_pick_no(conn) -> dict[str, str]:
    """
    把同一领料单号的多行明细聚合成一个审批状态。
    取"最保守"的结果：任一行拒绝 → 拒绝；全部批准 → 批准；否则准备中。
    """
    rows = conn.execute(
        "SELECT pick_no, approval_status FROM sap_picking_records WHERE pick_no != ''"
    ).fetchall()

    grouped: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        st = (r["approval_status"] or "").strip()
        if st:
            grouped[r["pick_no"].strip()].add(st)

    result: dict[str, str] = {}
    for pick_no, statuses in grouped.items():
        if any(s == "拒绝" for s in statuses):
            result[pick_no] = STATUS_REJECTED
        elif all(s == "批准" for s in statuses):
            result[pick_no] = STATUS_APPROVED_NEED_PDF
        elif any(s in ("批准", STATUS_APPROVED_NEED_PDF) for s in statuses):
            # 部分行批准、部分行仍在审批：保守等待
            result[pick_no] = STATUS_PREPARING
        else:
            result[pick_no] = STATUS_PREPARING
    return result


def sync_approval_from_picking_records() -> dict:
    """
    用 sap_picking_records 的最新审批状态回写 issue_permit。
    返回统计：{checked, updated, approved, rejected, preparing, not_found, skipped}
    """
    ts = now_str()
    stats = {
        "checked": 0,
        "updated": 0,
        "approved": 0,
        "rejected": 0,
        "preparing": 0,
        "not_found": 0,
        "skipped": 0,
        "details": [],
    }

    with db_read() as conn:
        by_pick = _aggregate_by_pick_no(conn)
        permits = [
            dict(r) for r in conn.execute(
                f"""
                SELECT permit_no, sap_pick_no, sap_approval_status, sap_pdf_path, status
                FROM issue_permit
                WHERE sap_pick_no != ''
                  AND status NOT IN ({",".join("?" for _ in _SKIP_PERMIT_STATUS)})
                ORDER BY created_at ASC
                """,
                _SKIP_PERMIT_STATUS,
            ).fetchall()
        ]

    if not by_pick:
        return stats

    with db_write() as conn:
        for p in permits:
            stats["checked"] += 1
            pick_no = (p["sap_pick_no"] or "").strip()
            if not pick_no:
                stats["skipped"] += 1
                continue

            # 已有 PDF：说明流程已走完，不再被 Excel 覆盖
            if (p["sap_pdf_path"] or "").strip():
                stats["skipped"] += 1
                continue

            new_status = by_pick.get(pick_no)
            if not new_status:
                # Excel 快照里还没有这张单：说明当天的 Excel 尚未包含它（刚建单或 Excel 未更新）。
                # 注意：不能覆盖已有的确定结论——若之前已通过 SAP 查询确认「拒绝」等终态，
                # 或人工已处理，一律保留，避免把真实结果冲掉。
                stats["not_found"] += 1
                cur = (p["sap_approval_status"] or "").strip()
                if cur in (STATUS_REJECTED, STATUS_APPROVED_NEED_PDF, "批准", "失败"):
                    # 已有明确结论，保留不动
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
                        "UPDATE sap_rpa_queue SET approval_status=?, step_msg=?, updated_at=? WHERE permit_no=?",
                        (STATUS_WAITING_EXCEL, "等待 Excel 快照确认审批状态", ts, p["permit_no"]),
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

            if new_status == p["sap_approval_status"]:
                stats["skipped"] += 1
                continue

            conn.execute(
                "UPDATE issue_permit SET sap_approval_status=?, sap_error_msg='', updated_at=? WHERE permit_no=?",
                (new_status, ts, p["permit_no"]),
            )
            q_msg = {
                STATUS_APPROVED_NEED_PDF: "Excel 快照确认已批准，等待拉取 PDF",
                STATUS_REJECTED: "Excel 快照确认已拒绝",
                STATUS_PREPARING: "Excel 快照显示仍在审批中",
            }.get(new_status, f"Excel 快照状态：{new_status}")
            conn.execute(
                "UPDATE sap_rpa_queue SET approval_status=?, step_msg=?, updated_at=? WHERE permit_no=?",
                (new_status, q_msg, ts, p["permit_no"]),
            )

            stats["updated"] += 1
            if new_status == STATUS_APPROVED_NEED_PDF:
                stats["approved"] += 1
            elif new_status == STATUS_REJECTED:
                stats["rejected"] += 1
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
            "审批状态回写完成：更新 %s 条（批准待打印 %s / 拒绝 %s / 准备中 %s）",
            stats["updated"], stats["approved"], stats["rejected"], stats["preparing"],
        )
    return stats

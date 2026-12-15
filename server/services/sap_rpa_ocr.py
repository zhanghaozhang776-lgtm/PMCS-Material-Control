"""
超轻量本地离线视觉识别层（RapidOCR ONNX，~15MB，纯 CPU 毫秒级）。

用途聚焦在 4 个核心节点：
1. 按钮/字段精准定位：通过文字边界框定位「生产领料」「计划外领料」「上载文件」「数据检查」「全选」「创建领料单」「提交审批」「领料单查询」「打印」等控件，消除分辨率/缩放坐标漂移。
2. 回车校验：校验填写申请部门/申请人并回车后，右侧已带出中文部门名与姓名。
3. 单号与报错抓取：读取 `凭证行: 显示邮件` 弹窗提取 `L\d{9,}` 领料单号，及红灯报错原文。
4. 审批状态核实：识别 `领料单查询` 结果中 `审批状态`（批准 / 准备中 / 拒绝）。
"""
import re
from typing import Any

_OCR_ENGINE = None


def get_ocr():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as e:
            raise RuntimeError(
                "未安装 rapidocr-onnxruntime，请运行 安装依赖.bat 或 pip install rapidocr-onnxruntime pillow numpy"
            ) from e
        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def ocr_image(pil_img) -> list[dict[str, Any]]:
    """
    对 PIL.Image 执行本地 OCR，返回结构化列表：
    [{"text": str, "score": float, "box": [[x1,y1],[x2,y2],[x3,y3],[x4,y4]], "cx": int, "cy": int, "x1": int, "y1": int, "x2": int, "y2": int}]
    """
    import numpy as np
    engine = get_ocr()
    arr = np.array(pil_img)
    res, _ = engine(arr)
    items = []
    if not res:
        return items
    for box, text, score in res:
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        x1, x2 = int(min(xs)), int(max(xs))
        y1, y2 = int(min(ys)), int(max(ys))
        items.append({
            "text": str(text or "").strip(),
            "score": float(score or 0),
            "box": box,
            "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "cx": (x1 + x2) // 2,
            "cy": (y1 + y2) // 2,
        })
    return items


def find_text_item(
    items: list[dict],
    keyword: str,
    exact: bool = False,
    min_y: int = 0,
    max_y: int = 99999,
    min_x: int = 0,
    max_x: int = 99999,
    exclude: tuple[str, ...] = (),
    avoid_superstring: bool = False,
) -> dict | None:
    """
    在 OCR 结果中查找指定文本（支持精确/包含匹配 + 区域约束 + 排除词如“取消全选”）

    avoid_superstring: 为 True 时，拒绝匹配那些「包含目标词但实际是更长标签」的项。
        典型场景：查「工厂」时不能命中「目标工厂」「目标库存地」——
        这类字段各占一行，误命中会把值填进错误的输入框。
    """
    kw = keyword.strip()
    ex_clean = [e.replace(" ", "") for e in exclude if e]
    candidates = []
    for it in items:
        if not (min_x <= it["cx"] <= max_x and min_y <= it["cy"] <= max_y):
            continue
        t = it["text"].replace(" ", "")
        if ex_clean and any(ex in t for ex in ex_clean):
            continue
        k_clean = kw.replace(" ", "")
        if exact:
            if t == k_clean:
                candidates.append(it)
        else:
            if k_clean in t:
                if avoid_superstring and t != k_clean:
                    # 仅当该文本比目标词多出的部分只是标点/符号时才允许
                    extra = t.replace(k_clean, "")
                    if any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in extra):
                        continue
                # SAP 选择屏常见「目标工厂」「目标库存地」「目标库存地点」等成对字段，
                # 查「工厂」时若误命中这些，会把值填进错误的输入框（行距很近极难发现）。
                if avoid_superstring and t != k_clean and t.startswith("目标"):
                    continue
                candidates.append(it)
    if not candidates:
        return None
    # 优先选文本长度最接近且置信度最高的项（长度越接近越可能是该标签本身）
    candidates.sort(key=lambda x: (abs(len(x["text"]) - len(kw)), -x["score"]))
    return candidates[0]


def extract_pick_no_from_alv(items: list[dict]) -> str:
    """
    优先从计划外领料 ALV 明细表的「领料单号」列中精准提取新生成的 L 开头领料单号，
    严格避开左侧「消息」列中可能出现的历史未过账提示（如「存在未过账的领料 L26121100335」）。
    """
    hdr = find_text_item(items, "领料单号", exact=True) or find_text_item(items, "领料单号")
    if not hdr:
        return ""
    col_x1 = hdr["x1"] - 45
    col_x2 = hdr["x2"] + 120
    y_floor = hdr["y2"] + 2
    candidates: list[str] = []
    for it in sorted(items, key=lambda x: (x["cy"], x["cx"])):
        if it["cy"] <= y_floor:
            continue
        if not (col_x1 <= it["cx"] <= col_x2):
            continue
        txt = (it.get("text") or "").replace(" ", "")
        if "未过账" in txt:
            continue
        m = re.search(r"(?<![A-Za-z0-9])(L\d{9,15})(?!\d)", txt)
        if m:
            candidates.append(m.group(1))
    if not candidates:
        return ""
    from collections import Counter
    return Counter(candidates).most_common(1)[0][0]


def extract_pick_no(items: list[dict]) -> str:
    """
    从 `凭证行: 显示邮件` 弹窗、底部状态栏或 ALV 表格 OCR 结果中提取 SAP 领料单号（如 L26121100153）。
    1) 若存在 ALV「领料单号」列，优先从该列下方精准读取，彻底避开「消息」列里的「存在未过账的领料 L...」干扰；
    2) 回退到全文匹配时先剔除「存在未过账的领料 L...」干扰片段；
    3) Python 3 正则中中文属于 \\w，不可用 \\b 包裹单号，否则「领料单号L26121200190创建成功」会匹配失败。
    """
    alv_no = extract_pick_no_from_alv(items)
    if alv_no:
        return alv_no
    cleaned_parts = []
    for it in items:
        t = (it.get("text") or "").strip()
        if not t:
            continue
        t_clean = re.sub(r"(?:存在)?未过账[^L]*L\s*\d{9,15}", "", t)
        cleaned_parts.append(t_clean)
    full_text = " ".join(cleaned_parts)
    # 1) 优先匹配「领料单 / 领料单号 L26121100153」上下文（兼容 OCR 在 L 后偶发空格）
    m = re.search(r"领料单(?:号)?\s*[:：]?\s*([A-Z]\s*\d{9,15})(?!\d)", full_text)
    if m:
        return re.sub(r"\s+", "", m.group(1))
    # 2) 兜底匹配独立 L 开头 9~15 位单号（左右仅排除英数，允许紧贴中文如「号L26121200190创」）
    m2 = re.search(r"(?<![A-Za-z0-9])(L\s*\d{9,15})(?!\d)", full_text)
    if m2:
        return re.sub(r"\s+", "", m2.group(1))
    return ""


def check_oa_submit_message(items: list[dict]) -> tuple[str, str]:
    """
    专用于「提交审批」后核验 SAP ALV「消息」列（或弹窗/状态栏）结果：
    - 返回 ("SUCCESS", 原文)：明确检测到「创建流程成功」等 OA 流程创建成功提示；
    - 返回 ("ERROR", 原文)：检测到明确报错（严格排除正常的「存在未过账的领料 L...」提示）；
    - 返回 ("PENDING", 样例)：尚未出现成功提示，继续耐心等待 SAP 完成提交。
    """
    if not items:
        return ("PENDING", "")

    msg_hdr = find_text_item(items, "消息", exact=True) or find_text_item(items, "消息")
    oa_hdr = find_text_item(items, "是否发送OA") or find_text_item(items, "领料单号")
    scan_items = items
    if msg_hdr:
        y_floor = msg_hdr["y2"] + 2
        x_left = max(0, msg_hdr["x1"] - 30)
        x_right = (oa_hdr["x2"] + 80) if oa_hdr and oa_hdr["x2"] > msg_hdr["x2"] else (msg_hdr["x2"] + 380)
        col_items = [
            it for it in items
            if it["cy"] > y_floor and x_left <= it["cx"] <= x_right
        ]
        if col_items:
            scan_items = col_items

    success_phrases = ("创建流程成功", "流程创建成功", "创建OA流程成功", "OA流程创建成功", "流程提交成功", "发送OA成功")
    err_phrases = (
        "创建流程失败", "流程创建失败", "发送OA失败", "提交审批失败", "提交失败",
        "报错", "错误", "失败", "异常", "不能提交", "无法提交", "未选择", "请选择", "已提交审批", "重复提交",
    )

    for pool in (scan_items, items):
        for it in pool:
            t = (it.get("text") or "").replace(" ", "")
            if any(sp in t for sp in success_phrases) or ("创建" in t and "流程" in t and "成功" in t):
                return ("SUCCESS", (it.get("text") or "").strip())
        joined = "".join((it.get("text") or "").replace(" ", "") for it in pool)
        if any(sp in joined for sp in success_phrases):
            sample = " | ".join((it.get("text") or "").strip() for it in pool[:8] if (it.get("text") or "").strip())
            return ("SUCCESS", sample[:100])

    err_hits: list[str] = []
    for it in scan_items:
        raw = (it.get("text") or "").strip()
        if not raw or "未过账" in raw:
            continue
        t = raw.replace(" ", "")
        if any(ep in t for ep in err_phrases):
            if raw not in err_hits:
                err_hits.append(raw)
    if err_hits:
        return ("ERROR", "；".join(err_hits[:4]))

    sample = " | ".join((it.get("text") or "").strip() for it in scan_items[:8] if (it.get("text") or "").strip())
    return ("PENDING", sample[:100])


def verify_applicant_resolved(items: list[dict], expected_name: str = "", expected_dept: str = "") -> bool:
    """
    校验填写申请部门/申请人并回车后，右侧是否已带出公司代码(3300)/部门名称/申请人姓名。
    """
    full = "".join(it["text"].replace(" ", "") for it in items)
    en = (expected_name or "").replace(" ", "").strip()
    ed = (expected_dept or "").replace(" ", "").strip()
    if en and en in full:
        return True
    if ed and ed in full:
        return True
    if "3300" in full and ("烁科" in full or "产品" in full or "部" in full or "中心" in full or "公司" in full):
        return True
    # 兼容 OCR 漏识 1 个字的情况（如 3 字姓名命中 2 字且同时出现了 3300）
    if "3300" in full and len(en) >= 2:
        if sum(1 for ch in en if ch in full) >= max(2, len(en) - 1):
            return True
    return False


def ocr_sample(items: list[dict], limit: int = 24) -> str:
    """提取 OCR 文本样例用于异常诊断日志"""
    if not items:
        return "空"
    return " | ".join((x.get("text") or "").strip() for x in items[:limit] if (x.get("text") or "").strip()) or "空"


def is_zmmd001_menu(items: list[dict]) -> bool:
    """判断当前是否已进入 ZMMD001 领料功能平台主菜单"""
    full = "".join((it.get("text") or "").replace(" ", "") for it in items)
    return ("生产领料" in full) or ("领料单查询" in full) or ("领料功能平台" in full)


def is_prod_pick_radio_screen(items: list[dict]) -> bool:
    """判断当前是否已进入「生产领料」单选选择屏（可见计划外领料/超额计划外领料等单选项）"""
    full = "".join((it.get("text") or "").replace(" ", "") for it in items)
    return ("计划外领料" in full) and not is_unplanned_form_screen(items)


def is_unplanned_form_screen(items: list[dict]) -> bool:
    """判断当前是否真正进入了「计划外领料」填报主界面（必须同时可见至少 2 个表单特征标签）"""
    full = "".join((it.get("text") or "").replace(" ", "") for it in items)
    marks = sum(1 for k in ("申请部门", "申请人", "文件路径", "上载文件", "创建领料单", "抬头备注", "提交审批") if k in full)
    return marks >= 2


def is_query_result_screen(items: list[dict]) -> bool:
    """
    判断当前是否已经进入「领料单查询」结果 ALV 列表页：
    严格只检测顶部工具栏区（cy <= 220）专属按钮「取消全选 / 全选+打印 / 打印+提交审批」。
    绝不使用「过账发货/删除标识/关闭状态」等正文列名，因为查询条件页也存在同名筛选复选框！
    """
    top_full = "".join((it.get("text") or "").replace(" ", "") for it in items if int(it.get("cy", 9999)) <= 220)
    if "取消全选" in top_full:
        return True
    if "全选" in top_full and "打印" in top_full:
        return True
    if "打印" in top_full and "提交审批" in top_full:
        return True
    return False


def is_query_select_screen(items: list[dict]) -> bool:
    """判断当前是否真正停留在「领料单查询」条件选择屏（严格排除结果 ALV 页）"""
    if is_query_result_screen(items):
        return False
    full = "".join((it.get("text") or "").replace(" ", "") for it in items)
    marks = sum(1 for k in ("领料单号", "创建日期", "工厂", "申请人", "移动类型") if k in full)
    return marks >= 3


def _status_of(text: str) -> str:
    t = (text or "").replace(" ", "")
    if "批准" in t:
        return "批准"
    if "拒绝" in t or "退回" in t or "驳回" in t:
        return "拒绝"
    if "准备中" in t or "审批中" in t or "待审批" in t:
        return "准备中"
    return ""


def _result_rows(items: list[dict]) -> list[dict]:
    """
    找出「真实结果行」：同一水平线上同时存在 L 开头领料单号与审批状态值。
    查询条件界面里的下拉选项、提示文字都是孤立出现的，不会与 L 单号同行，
    以此彻底区分"界面上的字样"和"真正的查询结果"。
    """
    import re as _re

    pick_items = [
        it for it in items
        if _re.fullmatch(r"[L]\d{6,}", it["text"].replace(" ", ""))
    ]
    if pick_items:
        rows = []
        for p in pick_items:
            same_row = [
                it for it in items
                if it is not p and abs(it["cy"] - p["cy"]) <= 14
            ]
            for it in same_row:
                st = _status_of(it["text"])
                if st:
                    rows.append({"pick_no": p["text"].replace(" ", ""), "status": st, "cy": p["cy"]})
                    break
        if rows:
            return rows

    # 兜底：若 L 单号未被 OCR 识别出来（字体/缩放导致），退而要求
    # 「审批状态」表头下方、同列范围内确实存在状态值。
    # 为防止把查询条件区的下拉选项误当成结果，要求该表头必须与「领料单号」等
    # 其它结果列表头处于同一水平线（即确实是结果 ALV 的表头行，而非条件输入区）。
    hdr = find_text_item(items, "审批状态")
    if not hdr:
        return []
    sibling = [
        x for x in items
        if abs(x["cy"] - hdr["cy"]) <= 16
        and x is not hdr
        and any(k in x["text"] for k in ("领料单号", "创建日期", "移动类型", "工厂", "物料"))
    ]
    if not sibling:
        # 表头孤立，更像条件区的标签，不认为是结果表
        return []
    col_x1, col_x2 = hdr["x1"] - 40, hdr["x2"] + 120
    for it in sorted(
        [x for x in items if x["cy"] > hdr["y2"] + 4 and col_x1 <= x["cx"] <= col_x2],
        key=lambda x: x["cy"],
    ):
        st = _status_of(it["text"])
        if st:
            return [{"pick_no": "", "status": st, "cy": it["cy"]}]
    return []


def extract_approval_status(items: list[dict]) -> str:
    """
    识别 `领料单查询` 结果表的 `审批状态`。

    只有在**同一行同时出现 L 开头领料单号与审批状态值**时才认为查询真正出结果。
    查询条件界面上残留的「批准」下拉选项、表头文字等一律不算，返回「未知」。
    这样可避免结果还没出来就误判为批准、提前触发「全选/打印」流程。
    """
    rows = _result_rows(items)
    if not rows:
        return "未知"
    # 多行时取最靠上的一行（当前查询的目标单据）
    rows.sort(key=lambda r: r["cy"])
    return rows[0]["status"]


def has_query_result(items: list[dict]) -> bool:
    """判断 `领料单查询` 是否已经真正返回结果行（同行含 L 单号 + 状态值）"""
    return bool(_result_rows(items))


def extract_error_messages(items: list[dict]) -> str:
    """提取 SAP 数据检查红灯报错或异常提示原文（排除正常的「存在未过账的领料」提示）"""
    err_keywords = ("错误", "报错", "必填", "为空", "不存在", "不足", "超过", "无效", "失败", "不能", "未维护", "冻结")
    msgs = []
    for it in items:
        t = it["text"]
        if "未过账" in t:
            continue
        if any(k in t for k in err_keywords) and len(t) >= 4:
            if t not in msgs:
                msgs.append(t)
    return "；".join(msgs[:5])


def count_alv_rows(items: list[dict], expected_sap_codes: list[str] | None = None, min_y: int = 0) -> int:
    """
    统计计划外领料 ALV 明细表当前已加载的数据行数（用于防重复点击「上载文件」导致提交两份相同需求）：
    - 优先按物料编码（12 位 SAP 码）在表头下方出现的独立行 Y 坐标去重计数
    - 兜底按移动类型列（261/201/311/Zxx）在表头下方出现的独立行 Y 坐标去重计数
    """
    hdr = find_text_item(items, "移动类型") or find_text_item(items, "生产订单") or find_text_item(items, "物料描述")
    y_floor = max(min_y, (hdr["y2"] + 4) if hdr else 0)

    def _cluster_ys(ys: list[int], tol: int = 12) -> int:
        if not ys:
            return 0
        ys = sorted(ys)
        clusters = [ys[0]]
        for y in ys[1:]:
            if y - clusters[-1] > tol:
                clusters.append(y)
        return len(clusters)

    codes = [str(c).strip() for c in (expected_sap_codes or []) if str(c).strip()]
    code_ys = []
    for it in items:
        if it["cy"] <= y_floor:
            continue
        t = it["text"].replace(" ", "")
        if codes and any(c in t for c in codes):
            code_ys.append(it["cy"])
    if code_ys:
        return _cluster_ys(code_ys)

    mov_ys = []
    for it in items:
        if it["cy"] <= y_floor:
            continue
        t = it["text"].replace(" ", "")
        if re.fullmatch(r"(261|262|201|202|311|Z\d{2}|12\d{10,})", t):
            mov_ys.append(it["cy"])
    return _cluster_ys(mov_ys)

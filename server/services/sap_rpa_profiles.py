"""
PMCS 多平台 / 多电脑 SAP 点位与 OCR 文本标定方案管理（持久化于 data/rpa_profiles.json）
- 支持创建多套平台方案（如不同分辨率电脑、不同 SAP 系统/客户端、不同工厂）
- 每个步骤点位同时记录：OCR 识别文字 + 相对窗口像素坐标 (rx, ry) + 窗口比例坐标 (rx_pct, ry_pct)
- 自动化执行时：优先 OCR（含已记录文字）→ 其次已标定点位坐标 → 兜底悬浮窗 3 秒悬停引导标定并自动学习入库
"""
import json
import threading
from pathlib import Path

from ..database import BASE_DIR, now_str

PROFILES_PATH = BASE_DIR / "data" / "rpa_profiles.json"
_LOCK = threading.Lock()

STEP_LABELS = {
    "btn_prod_pick": "领料平台：生产领料",
    "rad_unplanned": "领料平台：计划外领料",
    "btn_exec_prod": "生产领料：执行(F8)按钮",
    "inp_dept": "计划外领料：申请部门输入框",
    "inp_applicant": "计划外领料：申请人输入框",
    "inp_remark": "计划外领料：抬头备注输入框",
    "inp_filepath": "计划外领料：文件路径输入框",
    "btn_upload": "计划外领料：上载文件按钮",
    "btn_select_all": "计划外领料：全选按钮",
    "btn_create_pick": "计划外领料：创建领料单按钮",
    "btn_submit_oa": "计划外领料：提交审批按钮",
    "btn_query_pick": "领料平台：领料单查询",
    "inp_q_pick_no": "领料单查询：领料单号输入框",
    "inp_q_date_from": "领料单查询：创建日期(起)输入框",
    "inp_q_plant": "领料单查询：工厂输入框",
    "btn_q_select_all": "领料单查询：全选按钮",
    "btn_q_print": "领料单查询：打印按钮",
}


def _default_store() -> dict:
    return {
        "active_profile": "默认3300生产环境",
        "profiles": {
            "默认3300生产环境": {
                "name": "默认3300生产环境",
                "sap_system": "S/4生产系统",
                "tcode": "ZMMD001",
                "desc": "适用于默认内网电脑 S/4 生产系统（3300 工厂）",
                "window_size": [0, 0],
                "points": {},
                "updated_at": now_str(),
            }
        },
    }


def load_profiles_store() -> dict:
    with _LOCK:
        if not PROFILES_PATH.exists():
            st = _default_store()
            _save_unlocked(st)
            return st
        try:
            data = json.loads(PROFILES_PATH.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or "profiles" not in data or not data["profiles"]:
                data = _default_store()
            if data.get("active_profile") not in data["profiles"]:
                data["active_profile"] = next(iter(data["profiles"].keys()))
            return data
        except Exception:
            st = _default_store()
            _save_unlocked(st)
            return st


def _save_unlocked(store: dict):
    import os
    PROFILES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROFILES_PATH.with_suffix(".json.tmp")
    data = json.dumps(store, ensure_ascii=False, indent=2)
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, PROFILES_PATH)


def get_active_profile() -> dict:
    st = load_profiles_store()
    name = st["active_profile"]
    return st["profiles"][name]


def set_active_profile(name: str) -> dict:
    with _LOCK:
        st = load_profiles_store() if not PROFILES_PATH.exists() else json.loads(PROFILES_PATH.read_text(encoding="utf-8"))
        if name not in st.get("profiles", {}):
            raise ValueError(f"方案「{name}」不存在")
        st["active_profile"] = name
        _save_unlocked(st)
        return st


def upsert_profile(name: str, sap_system: str = "", tcode: str = "ZMMD001", desc: str = "", activate: bool = True) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("方案名称不能为空")
    with _LOCK:
        st = json.loads(PROFILES_PATH.read_text(encoding="utf-8")) if PROFILES_PATH.exists() else _default_store()
        existing = st["profiles"].get(name, {})
        st["profiles"][name] = {
            "name": name,
            "sap_system": (sap_system or existing.get("sap_system") or "S/4生产系统").strip(),
            "tcode": (tcode or existing.get("tcode") or "ZMMD001").strip(),
            "desc": (desc if desc is not None else existing.get("desc", "")).strip(),
            "window_size": existing.get("window_size", [0, 0]),
            "points": existing.get("points", {}),
            "updated_at": now_str(),
        }
        if activate:
            st["active_profile"] = name
        _save_unlocked(st)
        return st


def delete_profile(name: str) -> dict:
    with _LOCK:
        st = json.loads(PROFILES_PATH.read_text(encoding="utf-8")) if PROFILES_PATH.exists() else _default_store()
        if len(st["profiles"]) <= 1:
            raise ValueError("至少保留一套平台配置方案")
        if name in st["profiles"]:
            del st["profiles"][name]
        if st.get("active_profile") not in st["profiles"]:
            st["active_profile"] = next(iter(st["profiles"].keys()))
        _save_unlocked(st)
        return st


def record_point(step_key: str, rx: int, ry: int, win_w: int, win_h: int, ocr_text: str = "", profile_name: str = "") -> dict:
    """记录单个步骤的点位（相对像素 + 比例坐标）与 OCR 文本"""
    with _LOCK:
        st = json.loads(PROFILES_PATH.read_text(encoding="utf-8")) if PROFILES_PATH.exists() else _default_store()
        pname = profile_name or st.get("active_profile") or next(iter(st["profiles"].keys()))
        prof = st["profiles"].get(pname)
        if not prof:
            prof = {
                "name": pname, "sap_system": "S/4生产系统", "tcode": "ZMMD001",
                "desc": "", "window_size": [win_w, win_h], "points": {}, "updated_at": now_str(),
            }
            st["profiles"][pname] = prof
        prof["window_size"] = [int(win_w), int(win_h)]
        prof.setdefault("points", {})[step_key] = {
            "label": STEP_LABELS.get(step_key, step_key),
            "rx": int(rx),
            "ry": int(ry),
            "rx_pct": round(rx / max(1, win_w), 5),
            "ry_pct": round(ry / max(1, win_h), 5),
            "ocr_text": (ocr_text or "").strip(),
            "updated_at": now_str(),
        }
        prof["updated_at"] = now_str()
        _save_unlocked(st)
        return prof["points"][step_key]


def delete_point(step_key: str, profile_name: str = "") -> dict:
    with _LOCK:
        st = json.loads(PROFILES_PATH.read_text(encoding="utf-8")) if PROFILES_PATH.exists() else _default_store()
        pname = profile_name or st.get("active_profile")
        if pname in st["profiles"]:
            st["profiles"][pname].get("points", {}).pop(step_key, None)
            st["profiles"][pname]["updated_at"] = now_str()
            _save_unlocked(st)
        return st


def get_point(step_key: str, profile_name: str = "") -> dict | None:
    st = load_profiles_store()
    pname = profile_name or st.get("active_profile")
    prof = st["profiles"].get(pname, {})
    return prof.get("points", {}).get(step_key)

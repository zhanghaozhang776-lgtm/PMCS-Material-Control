"""
PMCS 独立隔离测试环境启动器（端口 8001）
- 数据库完全隔离：data_test/pmcs_test.db（绝不触碰生产 data/pmcs.db）
- 配置文件完全隔离：data_test/app_config_test.json（强制关闭 SAP RPA 与生产目录同步）
- 加密密钥完全隔离：data_test/secret_test.key
- 端口完全隔离：127.0.0.1:8001（不与生产 8000 冲突）
"""
import json
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
TEST_DIR = BASE_DIR / "data_test"
TEST_DIR.mkdir(parents=True, exist_ok=True)

TEST_DB = TEST_DIR / "pmcs_test.db"
TEST_CFG = TEST_DIR / "app_config_test.json"
TEST_KEY = TEST_DIR / "secret_test.key"

if not TEST_CFG.exists():
    default_test_cfg = {
        "host": "127.0.0.1",
        "port": 8001,
        "system_name": "PMCS 隔离测试环境 (非生产)",
        "default_storage_loc": "1001",
        "default_plant": "3300",
        "plants": ["3300"],
        "picking_projects": ["HB", "FB"],
        "picking_orders": [
            {"order_no": "100097593", "desc": "FB-测试订单", "project_code": "FB"},
            {"order_no": "100110895", "desc": "HB-测试订单", "project_code": "HB"},
        ],
        "sync_enabled": False,
        "rpa_enabled": False,
        "auto_lock_po_arrival": True,
        "backup_dir": "data_test/backups",
        "secondary_backup_dir": "",
        "inbox_dir": "data_test/inbox",
        "material_summary_dir": "data_test/inbox/material_summary",
        "purchase_list_dir": "data_test/inbox/purchase_list",
    }
    TEST_CFG.write_text(json.dumps(default_test_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

# 在导入任何 server 模块前注入隔离环境变量
os.environ["PMCS_ENV"] = "test"
os.environ["PMCS_DB_PATH"] = str(TEST_DB)
os.environ["PMCS_CONFIG_PATH"] = str(TEST_CFG)
os.environ["PMCS_SECRET_KEY_PATH"] = str(TEST_KEY)

if __name__ == "__main__":
    print("=" * 64)
    print("  PMCS 独立隔离测试环境（严禁与生产环境混用）")
    print("=" * 64)
    print("  测试访问地址:   http://127.0.0.1:8001")
    print(f"  隔离测试库:     {TEST_DB}")
    print(f"  隔离测试配置:   {TEST_CFG}")
    print("  SAP 自动执行:   已强制关闭 (rpa_enabled=False)")
    print("  生产目录同步:   已强制关闭 (sync_enabled=False)")
    print("=" * 64)
    import uvicorn
    uvicorn.run(
        "server.main:app",
        host="127.0.0.1",
        port=8001,
        loop="server.win_loop:make_selector_loop",
        use_colors=False,
        access_log=False,
        timeout_keep_alive=10,
    )

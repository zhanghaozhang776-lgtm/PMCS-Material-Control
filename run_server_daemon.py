"""PMCS 24x7 后台静默看门狗守护启动器（崩溃 3 秒自拉起 + 每 30 秒 HTTP 存活探针防假死）"""
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "data" / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

logger = logging.getLogger("pmcs.daemon")
logger.setLevel(logging.INFO)
if not logger.handlers:
    _fh = RotatingFileHandler(LOG_DIR / "daemon.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(_fh)

HEALTH_URL = "http://127.0.0.1:8000/api/health"
HEALTH_INTERVAL_SEC = 30
HEALTH_TIMEOUT_SEC = 8
HEALTH_FAIL_THRESHOLD = 3
STARTUP_GRACE_SEC = 20


def _probe_health() -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=HEALTH_TIMEOUT_SEC) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return bool(data.get("ok"))
    except Exception:
        return False


def _kill_proc(proc: subprocess.Popen) -> None:
    try:
        proc.terminate()
        try:
            proc.wait(timeout=8)
            return
        except subprocess.TimeoutExpired:
            pass
        proc.kill()
        proc.wait(timeout=5)
    except Exception:
        pass


def main() -> None:
    os.chdir(str(BASE_DIR))
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    py_exe = str(BASE_DIR / "runtime" / "python.exe")
    if not Path(py_exe).exists():
        py_exe = sys.executable

    cmd = [
        py_exe,
        "-m", "uvicorn",
        "server.main:app",
        "--host", "0.0.0.0",
        "--port", "8000",
        "--loop", "server.win_loop:make_selector_loop",
        "--no-use-colors",
        "--no-access-log",
        "--timeout-keep-alive", "10",
        "--backlog", "2048",
        "--limit-concurrency", "250",
        "--timeout-graceful-shutdown", "10",
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    logger.info("PMCS 24x7 看门狗守护启动 base=%s python=%s", BASE_DIR, py_exe)
    while True:
        # 若已有外部健康实例占用 8000，则等待其下线后再接管，防止端口抢占刷错
        if _probe_health():
            time.sleep(HEALTH_INTERVAL_SEC)
            continue

        start_ts = time.time()
        try:
            logger.info("拉起 PMCS 主服务: %s", " ".join(cmd))
            proc = subprocess.Popen(
                cmd,
                cwd=str(BASE_DIR),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            fail_streak = 0
            while True:
                rc = proc.poll()
                if rc is not None:
                    elapsed = time.time() - start_ts
                    logger.warning("PMCS 主服务进程退出 rc=%s 运行时长=%.1fs，3 秒后自动重启...", rc, elapsed)
                    break

                elapsed = time.time() - start_ts
                if elapsed >= STARTUP_GRACE_SEC:
                    if _probe_health():
                        if fail_streak > 0:
                            logger.info("健康探针恢复正常（此前连续失败 %d 次）", fail_streak)
                        fail_streak = 0
                    else:
                        fail_streak += 1
                        logger.warning(
                            "健康探针无响应 (%d/%d) pid=%s uptime=%.0fs",
                            fail_streak, HEALTH_FAIL_THRESHOLD, proc.pid, elapsed,
                        )
                        if fail_streak >= HEALTH_FAIL_THRESHOLD:
                            logger.error("主服务连续 %d 次健康探测失败（疑似假死），正在强杀并自动重建进程 pid=%s ...", fail_streak, proc.pid)
                            _kill_proc(proc)
                            break

                time.sleep(HEALTH_INTERVAL_SEC if elapsed >= STARTUP_GRACE_SEC else 3)
        except Exception as exc:
            logger.exception("拉起 PMCS 主服务异常: %s，5 秒后重试...", exc)
            time.sleep(2)
        time.sleep(3)


if __name__ == "__main__":
    main()

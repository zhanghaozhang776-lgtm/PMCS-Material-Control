"""Windows 稳定事件循环工厂：强制使用 SelectorEventLoop 彻底规避 IOCP ProactorEventLoop 的 WinError 64 accept 异常"""
import asyncio
import errno
import logging

logger = logging.getLogger("pmcs.server")

# 客户端强制断开/端口扫描/浏览器中途取消导致的良性底层网络异常（无需刷屏报错）
_BENIGN_WINERRORS = frozenset({64, 995, 10038, 10053, 10054})
_BENIGN_ERRNOS = frozenset({
    getattr(errno, "ECONNRESET", 104),
    getattr(errno, "ECONNABORTED", 103),
    getattr(errno, "EPIPE", 32),
})


def _is_benign_socket_error(exc: BaseException | None) -> bool:
    if exc is None:
        return False
    if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "winerror", None) in _BENIGN_WINERRORS:
            return True
        if getattr(exc, "errno", None) in _BENIGN_ERRNOS:
            return True
    return False


def _loop_exception_handler(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    exc = context.get("exception")
    if _is_benign_socket_error(exc):
        return
    msg = context.get("message") or "Asyncio 未捕获异常"
    if exc is not None:
        logger.error("[asyncio] %s: %r", msg, exc)
    else:
        logger.error("[asyncio] %s", msg)
    loop.default_exception_handler(context)


def make_selector_loop() -> asyncio.AbstractEventLoop:
    """供 uvicorn --loop server.win_loop:make_selector_loop 调用，避开 Windows IocpProactor.accept WinError 64"""
    loop = asyncio.SelectorEventLoop()
    loop.set_exception_handler(_loop_exception_handler)
    return loop

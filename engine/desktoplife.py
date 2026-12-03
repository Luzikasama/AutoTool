"""桌面壳断开控制管道（包括崩溃）之后，引擎自行收尾。"""
import ctypes
import os
import threading
import time
from ctypes import wintypes


def watch_parent(loop, on_stop, on_exit):
    if os.name != 'nt' or not os.environ.get('AUTOTOOL_SHELL_SESSION'):
        return
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetFileType.argtypes = [wintypes.HANDLE]
    kernel.GetFileType.restype = wintypes.DWORD
    kernel.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                               ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    kernel.ReadFile.restype = wintypes.BOOL
    pipe = kernel.GetStdHandle(-10)  # STD_INPUT_HANDLE：无控制台打包时 sys.stdin 是 None
    if not pipe or kernel.GetFileType(pipe) != 3:  # FILE_TYPE_PIPE
        raise RuntimeError('桌面程序无法建立引擎控制管道')

    def watch():
        buf = ctypes.create_string_buffer(32)
        count = wintypes.DWORD()
        while kernel.ReadFile(pipe, buf, len(buf), ctypes.byref(count), None) and count.value:
            if b'S' in buf.raw[:count.value]:
                loop.call_soon_threadsafe(on_stop)
        try:
            loop.call_soon_threadsafe(on_exit)
        except RuntimeError:
            pass  # 正在退出，事件循环已经关闭。
        # 父进程异常退出时没有壳兜底。长时间阻塞的外部命令或原生库不能留住引擎。
        time.sleep(10)
        os._exit(1)

    threading.Thread(target=watch, name='desktop-control', daemon=True).start()

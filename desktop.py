"""Windows desktop shell for Para. Reuses the existing loopback API and database."""
import ctypes
import logging
import os
import socket
import threading
import time
import traceback
from pathlib import Path

BASE = Path(__file__).resolve().parent
URL = 'http://127.0.0.1:8765/'


def set_window_icon():
    # The window is a native WinForms window. Set its small/large icon via Win32.
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = wintypes.LPARAM
    for _ in range(100):
        hwnd = user32.FindWindowW(None, 'Пара — учебный планер')
        if hwnd:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == os.getpid():
                for kind, size in [(0, 16), (1, 32)]:
                    icon = user32.LoadImageW(None, str(BASE / 'Para.ico'), 1, size, size, 0x10)
                    if icon:
                        user32.SendMessageW(hwnd, 0x80, kind, icon)
                return
        time.sleep(0.1)


def run():
    import uvicorn
    import webview
    # Bind before importing server.py, so a second instance cannot touch the DB.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        sock.bind(('127.0.0.1', 8765))
    except OSError as exc:
        sock.close()
        raise RuntimeError('Порт 8765 занят. Закрой старое окно start.bat или другую запущенную копию «Пары».') from exc
    server = None
    thread = None
    try:
        from server import app
        config = uvicorn.Config(app, host='127.0.0.1', port=8765, access_log=False, log_level='warning', log_config=None, timeout_graceful_shutdown=5)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, name='para-local-api', daemon=True)
        thread.start()
        deadline = time.monotonic() + 30
        while not server.started:
            if not thread.is_alive() or time.monotonic() >= deadline:
                raise RuntimeError('Не удалось запустить локальное ядро. Проверь desktop.log.')
            time.sleep(0.05)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('Mirea.Para.StudentPlanner')
        # WebView2 has a separate persistent profile; account data stays in data/planner.sqlite3.
        profile = BASE / 'data' / 'desktop-profile'
        profile.mkdir(parents=True, exist_ok=True)
        webview.settings['ALLOW_DOWNLOADS'] = True
        webview.settings['OPEN_EXTERNAL_LINKS_IN_BROWSER'] = True
        window = webview.create_window('Пара — учебный планер', URL, width=1380, height=880, min_size=(820, 560), background_color='#151821', text_select=True)
        window.events.shown += lambda: threading.Thread(target=set_window_icon, daemon=True).start()
        webview.start(gui='edgechromium', private_mode=False, storage_path=str(profile), debug=False)
    finally:
        if server:
            server.should_exit = True
        if thread and thread.is_alive():
            thread.join(timeout=8)
        sock.close()


if __name__ == '__main__':
    os.chdir(BASE)
    try:
        run()
    except Exception as exc:
        traceback.print_exc()
        ctypes.windll.user32.MessageBoxW(None, f'{exc}\n\nПодробности: desktop.log\nДля запуска нужен Microsoft Edge WebView2 Runtime.', 'Пара — ошибка запуска', 0x10)
        raise SystemExit(1)

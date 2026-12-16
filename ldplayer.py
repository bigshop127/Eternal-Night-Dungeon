"""雷電模擬器（LDPlayer 9／14…）：找安裝位置、列出有哪些模擬器（多開）、各自的 ADB 位址、ADB 有沒有打開，以及「一鍵打開 ADB」。

（五個遊戲輔助器共用這份，正本在 Stephen-Curry-Assistant，改了要同步。）

2026-12-16 在 LDPlayer 14.0.36 實測：
- 雷電的「設定 → 其他設定 → ADB 調試 → 開啟本地連接」＝ `vms\\config\\leidian<編號>.config`（JSON）裡的
  `"basicSettings.adbDebug": 1`（關閉＝0）。雷電開著時改了不算數、關掉時還會被寫回，所以要「先關 → 改 → 再開」。
- 打開後第 n 台（編號從 0 起）的 ADB 埠是 5555＋2n，由 VBoxNetNAT 綁在 0.0.0.0。
- BlueStacks「1」也用 5555，但它綁的是 127.0.0.1。兩個同時開著時 127.0.0.1:5555 連到的是 BlueStacks，
  雷電要用 127.0.0.2:5555（Windows 的 127.x.x.x 全是本機，綁 0.0.0.0 的雷電收得到、BlueStacks 收不到）。
  所以雷電一律用 127.0.0.2 當位址，不會跟 BlueStacks 搶。
- 觸控裝置是 /dev/input/event4「input」，multi-touch protocol B（有 ABS_MT_SLOT／TRACKING_ID），跟 BlueStacks 的 protocol A 不同。
- `ldconsole list2` 每行：編號,標題,頂層視窗,綁定視窗,Android 開好了沒(1/0),行程 PID,VBox PID,寬,高,DPI。
"""
from __future__ import annotations

import json
import locale
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
HOST = "127.0.0.2"                 # 見上面：避開 BlueStacks 綁的 127.0.0.1
BASE_PORT = 5555
ADB_KEY = "basicSettings.adbDebug"
CONSOLE_NAMES = ("ldconsole.exe", "dnconsole.exe")
# 註冊表沒寫的話試這些
_FALLBACK_DIRS = [rf"{d}:\LDPlayer\LDPlayer{v}" for d in "CDE" for v in ("14", "9", "4.0")] + \
                 [rf"{d}:\leidian\LDPlayer{v}" for d in "CD" for v in ("9", "4")] + [r"C:\ChangZhi\dnplayer2"]


@dataclass
class Instance:
    index: int          # 雷電多開管理員裡的編號（0 起）
    name: str           # 標題，例如「LDPlayer」「雷電模擬器-1」
    running: bool       # 模擬器視窗開著
    install_dir: str    # 這台屬於哪一個雷電安裝（裝了 9 跟 14 兩版時用得到）

    @property
    def port(self) -> int:
        return BASE_PORT + 2 * self.index

    @property
    def serial(self) -> str:
        return f"{HOST}:{self.port}"

    @property
    def config_path(self) -> str:
        return config_path(self.install_dir, self.index)


def tr(zh: str, en: str) -> str:
    """中英二選一（看 i18n.LANG）。各專案 i18n.tr 的寫法不一樣（有的查表），這裡不靠它。"""
    try:
        import i18n
    except ImportError:
        return zh
    return en if getattr(i18n, "LANG", "zh") == "en" else zh


# ---------------------------------------------------------------- 安裝位置
def _registry_dirs() -> List[str]:
    if os.name != "nt":
        return []
    import winreg
    out: List[str] = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for base in (r"Software\XuanZhi", r"Software\WOW6432Node\XuanZhi", r"Software\leidian",
                     r"Software\WOW6432Node\leidian"):
            try:
                key = winreg.OpenKey(hive, base)
            except OSError:
                continue
            with key:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(key, i)
                    except OSError:
                        break
                    i += 1
                    try:
                        with winreg.OpenKey(key, sub) as sk:
                            d, _ = winreg.QueryValueEx(sk, "InstallDir")
                    except OSError:
                        continue
                    if isinstance(d, str) and d:
                        out.append(d.rstrip("\\/"))
    return out


def install_dirs() -> List[str]:
    """有 ldconsole.exe 的雷電安裝資料夾（新版在前）。沒裝雷電＝空清單。"""
    seen, out = set(), []
    for d in _registry_dirs() + _FALLBACK_DIRS:
        k = os.path.normcase(os.path.abspath(d))
        if k in seen:
            continue
        seen.add(k)
        if any(os.path.exists(os.path.join(d, n)) for n in CONSOLE_NAMES):
            out.append(d)
    return out


def installed() -> bool:
    return bool(install_dirs())


def console_exe(install_dir: str) -> Optional[str]:
    for n in CONSOLE_NAMES:
        p = os.path.join(install_dir, n)
        if os.path.exists(p):
            return p
    return None


def adb_paths() -> List[str]:
    """雷電自己附的 adb.exe（只裝雷電、沒裝 Platform-Tools 的人也能用）。"""
    return [p for p in (os.path.join(d, "adb.exe") for d in install_dirs()) if os.path.exists(p)]


def config_path(install_dir: str, index: int) -> str:
    return os.path.join(install_dir, "vms", "config", f"leidian{index}.config")


# ---------------------------------------------------------------- 模擬器清單
def _console(install_dir: str, *args: str, timeout: float = 15.0) -> str:
    exe = console_exe(install_dir)
    if not exe:
        return ""
    try:
        p = subprocess.run([exe, *args], capture_output=True, timeout=timeout, creationflags=_CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    raw = p.stdout
    for enc in ("utf-8", locale.getpreferredencoding(False) or "mbcs"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def parse_list2(text: str, install_dir: str = "") -> List[Instance]:
    out: List[Instance] = []
    for line in text.splitlines():
        parts = line.strip().split(",")
        if len(parts) < 5 or not parts[0].strip().lstrip("-").isdigit():
            continue
        idx = int(parts[0])
        if idx < 0:
            continue
        # 標題裡可能有逗號：從後面數回來
        name = ",".join(parts[1:-8]) if len(parts) > 10 else parts[1]
        tail = parts[-8:] if len(parts) >= 10 else parts[2:]
        try:
            pid = int(tail[3])
        except (IndexError, ValueError):
            pid = -1
        started = len(tail) > 2 and tail[2].strip() == "1"
        out.append(Instance(idx, name.strip() or f"LDPlayer-{idx}", started or pid > 0, install_dir))
    return out


def instances(lister: Optional[Callable[[str], str]] = None) -> List[Instance]:
    """所有雷電安裝裡的所有模擬器。"""
    res: List[Instance] = []
    for d in install_dirs():
        text = lister(d) if lister else _console(d, "list2", timeout=5.0)    # 面板開啟時會叫：別卡太久
        res += parse_list2(text, d)
    return res


def find(serial: str, insts: Optional[List[Instance]] = None) -> Optional[Instance]:
    """這個位址是不是雷電的某一台（雷電的位址一律是 127.0.0.2:埠）。"""
    insts = instances() if insts is None else insts
    for i in insts:
        if i.serial == serial:
            return i
    return None


# ---------------------------------------------------------------- ADB 開關
def read_adb_flag(path: str) -> Optional[bool]:
    """True／False；設定檔不存在＝None。檔案裡沒這個欄位＝沒打開。"""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    m = re.search(rb'"' + re.escape(ADB_KEY.encode()) + rb'"\s*:\s*(\d+)', data)
    return bool(m and int(m.group(1)) != 0)


def adb_enabled(inst: Instance) -> Optional[bool]:
    return read_adb_flag(inst.config_path)


def write_adb_flag(path: str, now: Optional[float] = None) -> str:
    """把設定檔的 ADB 調試改成 1（開啟本地連接），先備份。回傳備份檔路徑。雷電必須是關著的。"""
    with open(path, "rb") as f:
        data = f.read()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    backup = f"{path}.bak-{stamp}"
    shutil.copy2(path, backup)
    key = ADB_KEY.encode()
    pat = re.compile(rb'("' + re.escape(key) + rb'"\s*:\s*)\d+')
    if pat.search(data):
        data = pat.sub(rb"\g<1>1", data, count=1)
    else:
        # 沒這個欄位：加在第一個 { 後面（其他內容原封不動）
        newline = b"\r\n" if b"\r\n" in data else b"\n"
        pos = data.find(b"{")
        if pos < 0:
            raise ValueError("not a JSON object")
        rest = data[pos + 1:].lstrip()
        sep = b"," if rest and not rest.startswith(b"}") else b""
        data = data[:pos + 1] + newline + b'    "' + key + b'": 1' + sep + data[pos + 1:]
    json.loads(data.decode("utf-8-sig"))           # 改完還要是合法 JSON，不然不寫
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
    return backup


# ---------------------------------------------------------------- 開關模擬器
def is_running(inst: Instance) -> bool:
    return _console(inst.install_dir, "isrunning", "--index", str(inst.index)).strip().lower() == "running"


def quit_instance(inst: Instance, timeout: float = 30.0) -> bool:
    _console(inst.install_dir, "quit", "--index", str(inst.index))
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not is_running(inst):
            time.sleep(2.0)            # 讓它把設定檔寫完
            return True
        time.sleep(0.5)
    return False


def launch(inst: Instance) -> bool:
    exe = console_exe(inst.install_dir)
    if not exe:
        return False
    subprocess.Popen([exe, "launch", "--index", str(inst.index)], creationflags=_CREATE_NO_WINDOW)
    return True


def enable_adb(inst: Instance, log: Callable[[str], None] = print) -> bool:
    """一鍵打開這台雷電的 ADB：關掉這台 → 改設定（有備份）→ 重開。回傳是否成功。"""
    on = adb_enabled(inst)
    if on is None:
        log(tr(f"找不到雷電的設定檔 {inst.config_path}。", f"LDPlayer settings not found: {inst.config_path}."))
        return False
    if on:
        log(tr("雷電的 ADB 本來就是開的。", "LDPlayer ADB is already on."))
        return True
    if is_running(inst):
        log(tr(f"正在關閉雷電「{inst.name}」…", f"Closing LDPlayer “{inst.name}”…"))
        if not quit_instance(inst):
            log(tr("雷電關不掉，請手動關閉後再按一次。", "LDPlayer didn't close. Close it yourself and try again."))
            return False
    backup = write_adb_flag(inst.config_path)
    log(tr(f"已打開雷電的 ADB（原設定備份在 {backup}）。", f"LDPlayer ADB turned on (old settings backed up to {backup})."))
    if not adb_enabled(inst):
        log(tr("寫入後讀回來還是關的，請改用手動方式（見說明）。", "Still off after writing. Please turn it on by hand (see the guide)."))
        return False
    log(tr("正在重新開啟雷電，開好後請進到遊戲畫面。", "Starting LDPlayer again. When it's up, open the game."))
    launch(inst)
    return True


__all__ = ["Instance", "HOST", "install_dirs", "installed", "adb_paths", "instances", "find", "parse_list2",
           "read_adb_flag", "adb_enabled", "write_adb_flag", "is_running", "quit_instance", "launch", "enable_adb"]

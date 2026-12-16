"""（五個遊戲輔助器共用這份，正本在 Stephen-Curry-Assistant，改了要同步。）

BlueStacks 5 的設定檔：列出有哪些模擬器（多開）、各自的 ADB 埠、ADB 有沒有打開，以及「一鍵打開 ADB」。

BlueStacks 的「設定 → 進階 → Android 偵錯橋（ADB）」其實就是設定檔
C:\\ProgramData\\BlueStacks_nxt\\bluestacks.conf 裡的一行 `bst.enable_adb_access="1"`（所有多開共用一個開關）。
BlueStacks 開著的時候會把設定留在記憶體、關掉時寫回去，所以要改這一行必須「先關 BlueStacks → 改 → 再開」，
不然會被蓋回去。改之前會先備份一份 bluestacks.conf.bak-時間。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

PROGRAM_DATA = os.environ.get("ProgramData", r"C:\ProgramData")
CONF_PATH = os.path.join(PROGRAM_DATA, "BlueStacks_nxt", "bluestacks.conf")
ADB_KEY = "bst.enable_adb_access"
PLAYER_EXE_NAMES = ("HD-Player.exe",)
# 關 BlueStacks 時一起關的（多開管理員也會在關閉時寫設定檔）
CLOSE_EXE_NAMES = ("HD-Player.exe", "HD-MultiInstanceManager.exe")

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_LINE = re.compile(r'^(?P<key>[^=\s]+)="(?P<val>.*)"\s*$')


@dataclass
class Instance:
    key: str            # 設定檔裡的名字，例如 Pie64、Pie64_1
    name: str           # 視窗標題／多開管理員裡看到的名字，例如「1」
    port: int           # ADB 埠，例如 5555

    @property
    def serial(self) -> str:
        return f"127.0.0.1:{self.port}"


def read_conf(path: str = CONF_PATH) -> dict:
    out = {}
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            m = _LINE.match(line.strip())
            if m:
                out[m.group("key")] = m.group("val")
    return out


def instances(path: str = CONF_PATH) -> List[Instance]:
    conf = read_conf(path)
    keys = []
    for k in conf:
        m = re.match(r"^bst\.instance\.([^.]+)\.adb_port$", k)
        if m and m.group(1) not in keys:
            keys.append(m.group(1))
    res = []
    for k in keys:
        port = conf.get(f"bst.instance.{k}.status.adb_port") or conf.get(f"bst.instance.{k}.adb_port")
        try:
            p = int(port or 0)
        except ValueError:
            continue
        if p <= 0:
            continue
        res.append(Instance(k, conf.get(f"bst.instance.{k}.display_name") or k, p))
    return res


def adb_enabled(path: str = CONF_PATH) -> Optional[bool]:
    """True／False；找不到設定檔（沒裝 BlueStacks 5）＝None。"""
    try:
        return read_conf(path).get(ADB_KEY) == "1"
    except OSError:
        return None


def write_adb_enabled(path: str = CONF_PATH, now: Optional[float] = None) -> str:
    """把設定檔的 ADB 開關改成 "1"（先備份）。回傳備份檔路徑。BlueStacks 必須是關著的。"""
    # 用位元組改，其他每一行（包含編碼、換行）都原封不動
    with open(path, "rb") as f:
        data = f.read()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    backup = f"{path}.bak-{stamp}"
    shutil.copy2(path, backup)
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    key = ADB_KEY.encode("ascii")
    pat = re.compile(rb'^' + re.escape(key) + rb'="[^"\r\n]*"', re.M)
    if pat.search(data):
        data = pat.sub(key + b'="1"', data, count=1)
    else:
        if data and not data.endswith((b"\n", b"\r")):
            data += newline
        data += key + b'="1"' + newline
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
    return backup


def tr(zh: str, en: str) -> str:
    """中英二選一（看 i18n.LANG）。各專案 i18n.tr 的寫法不一樣（有的查表），這裡不靠它。"""
    try:
        import i18n
    except ImportError:
        return zh
    return en if getattr(i18n, "LANG", "zh") == "en" else zh


# ---------------------------------------------------------------- 行程
def _tasklist() -> str:
    try:
        return subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, timeout=10,
                              creationflags=_CREATE_NO_WINDOW).stdout.decode("mbcs" if os.name == "nt" else "utf-8",
                                                                            "replace")
    except (OSError, subprocess.TimeoutExpired):
        return ""


def running(names=PLAYER_EXE_NAMES, lister: Callable[[], str] = _tasklist) -> bool:
    text = lister().lower()
    return any(f'"{n.lower()}"' in text for n in names)


def close_bluestacks(timeout: float = 30.0, lister: Callable[[], str] = _tasklist,
                     killer: Optional[Callable[[str, bool], None]] = None) -> bool:
    """關掉 BlueStacks（所有多開視窗）。先正常關（像按 X），10 秒還在就強制。回傳是否關乾淨了。"""
    def _kill(name: str, force: bool) -> None:
        args = ["taskkill", "/IM", name] + (["/F"] if force else [])
        subprocess.run(args, capture_output=True, timeout=15, creationflags=_CREATE_NO_WINDOW)

    kill = killer or _kill
    for n in CLOSE_EXE_NAMES:
        kill(n, False)
    t0 = time.time()
    forced = False
    while time.time() - t0 < timeout:
        if not running(CLOSE_EXE_NAMES, lister):
            time.sleep(1.0)            # 讓它把設定檔寫完
            return True
        if not forced and time.time() - t0 > 10:
            for n in CLOSE_EXE_NAMES:
                kill(n, True)
            forced = True
        time.sleep(0.5)
    return False


def player_exe() -> Optional[str]:
    for root in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        p = os.path.join(root, "BlueStacks_nxt", "HD-Player.exe")
        if os.path.exists(p):
            return p
    return None


def launch(instance_key: str) -> bool:
    exe = player_exe()
    if not exe:
        return False
    subprocess.Popen([exe, "--instance", instance_key], creationflags=_CREATE_NO_WINDOW)
    return True


def enable_adb(instance_key: Optional[str], log: Callable[[str], None] = print,
               path: str = CONF_PATH) -> bool:
    """一鍵打開 ADB：關 BlueStacks → 改設定（有備份）→ 重開原本那個模擬器。回傳是否成功。"""
    if adb_enabled(path):
        log(tr("ADB 本來就是開的。", "ADB is already on."))
        return True
    was_running = running()
    if was_running:
        log(tr("正在關閉 BlueStacks…", "Closing BlueStacks…"))
        if not close_bluestacks():
            log(tr("BlueStacks 關不掉，請手動關閉後再按一次。", "BlueStacks didn't close. Close it yourself and try again."))
            return False
    backup = write_adb_enabled(path)
    log(tr(f"已打開 ADB（原設定備份在 {backup}）。", f"ADB turned on (old settings backed up to {backup})."))
    if not adb_enabled(path):
        log(tr("寫入後讀回來還是關的，請改用手動方式（見說明）。", "Still off after writing. Please turn it on by hand (see the guide)."))
        return False
    if instance_key:
        log(tr("正在重新開啟模擬器，開好後請進到遊戲的活動畫面。", "Starting the emulator again. When it's up, open the event screen in the game."))
        launch(instance_key)
    return True

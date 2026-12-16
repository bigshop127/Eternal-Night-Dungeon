"""BlueStacks＋雷電放在一起看：面板的模擬器清單、「開啟 ADB」按鈕都走這裡。

（五個遊戲輔助器共用這份，正本在 Stephen-Curry-Assistant，改了要同步。）
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, List, Optional

import bluestacks
import ldplayer


def tr(zh: str, en: str) -> str:
    """中英二選一（看 i18n.LANG）。各專案 i18n.tr 的寫法不一樣（有的查表），這裡不靠它。"""
    try:
        import i18n
    except ImportError:
        return zh
    return en if getattr(i18n, "LANG", "zh") == "en" else zh


@dataclass
class Emu:
    kind: str           # "bluestacks"／"ldplayer"
    name: str
    serial: str
    ref: object         # bluestacks.Instance／ldplayer.Instance

    @property
    def label(self) -> str:
        brand = "BlueStacks" if self.kind == "bluestacks" else tr("雷電", "LDPlayer")
        return tr(f"{brand}「{self.name}」 ({self.serial})", f'{brand} "{self.name}" ({self.serial})')


def instances() -> List[Emu]:
    out: List[Emu] = []
    try:
        out += [Emu("bluestacks", i.name, i.serial, i) for i in bluestacks.instances()]
    except (OSError, ValueError):
        pass
    try:
        out += [Emu("ldplayer", i.name, i.serial, i) for i in ldplayer.instances()]
    except (OSError, ValueError):
        pass
    return out


def find(serial: str, emus: Optional[List[Emu]] = None) -> Optional[Emu]:
    emus = instances() if emus is None else emus
    return next((e for e in emus if e.serial == serial), None)


def _running(e: Emu) -> bool:
    if e.kind == "ldplayer":
        return bool(e.ref.running)
    try:
        return bluestacks.running()
    except Exception:  # noqa: BLE001
        return False


def pick(serial: str, emus: Optional[List[Emu]] = None) -> Optional[Emu]:
    """「開啟 ADB」要動哪一台：
    1. 位址對得上就是那台（除非那台沒開、另一種模擬器開著——預設位址 127.0.0.1:5555 是 BlueStacks「1」，
       只開雷電的人按下去不該去動 BlueStacks）；
    2. 只裝了一種模擬器 → 那種的第一台（雷電優先挑開著的那台）；
    3. 兩種都裝了 → 只有一種開著就用開著的那種；兩種都開著／都沒開就不猜（回 None，請使用者選或填位址）。"""
    emus = instances() if emus is None else emus
    hit = find(serial, emus)
    if hit and (_running(hit) or not any(_running(e) for e in emus if e.kind != hit.kind)):
        return hit
    kinds = {e.kind for e in emus}
    if len(kinds) > 1:
        live_kinds = {e.kind for e in emus if _running(e)}
        if len(live_kinds) != 1:
            return None
        emus = [e for e in emus if e.kind in live_kinds]
    if not emus:
        return None
    live = [e for e in emus if e.kind == "ldplayer" and e.ref.running]
    return (live or emus)[0]


def selected(serial: str, emus: Optional[List[Emu]] = None) -> Optional[Emu]:
    """有模擬器清單的面板用：清單選的（位址對得上的）那台就是它，不另外猜；對不上才照 pick 猜。"""
    emus = instances() if emus is None else emus
    return find(serial, emus) or pick(serial, emus)


def adb_enabled(emu: Optional[Emu]) -> Optional[bool]:
    """這台的 ADB 開了沒；沒有對應的模擬器＝None。"""
    if emu is None:
        return None
    if emu.kind == "bluestacks":
        return bluestacks.adb_enabled()
    return ldplayer.adb_enabled(emu.ref)


def adb_status_text(emu: Optional[Emu]) -> str:
    on = adb_enabled(emu)
    if emu is None:
        if not ldplayer.installed() and bluestacks.adb_enabled() is None:
            return tr("找不到 BlueStacks 5 或雷電模擬器；其他模擬器請自己打開 ADB 再填位址。",
                      "Neither BlueStacks 5 nor LDPlayer found. For other emulators, turn on ADB yourself and enter the address.")
        return tr("先在上面選模擬器（BlueStacks 或雷電）。", "Pick an emulator above (BlueStacks or LDPlayer).")
    brand = "BlueStacks " if emu.kind == "bluestacks" else tr("雷電", "LDPlayer ")
    if on is None:
        return tr(f"讀不到 {brand.strip()} 的設定檔；請在模擬器設定裡手動打開 ADB。",
                  f"Can't read {brand}settings. Turn on ADB in the emulator's settings yourself.")
    if on:
        return tr(f"{brand}的 ADB：已開啟", f"{brand}ADB: on")
    return tr(f"{brand}的 ADB：關閉中 → 按「開啟 ADB」", f"{brand}ADB: off → press “Turn on ADB”")


def manual_hint(kind: Optional[str]) -> str:
    if kind == "ldplayer":
        return tr("請在雷電右邊工具列「設定 → 其他設定 → ADB 調試」選「開啟本地連接」，儲存後重開雷電。",
                  "In LDPlayer: Settings (right toolbar) → Other settings → ADB debugging → “Open local connection”, save, then restart LDPlayer.")
    return tr("請在 BlueStacks 的「設定 → 進階」打開「Android 偵錯橋（ADB）」。",
              "In BlueStacks: Settings → Advanced → turn on “Android Debug Bridge (ADB)”.")


def needs_close(emu: Emu) -> bool:
    """開 ADB 前要不要先關模擬器（要的話面板先問使用者）。"""
    if emu.kind == "bluestacks":
        return bluestacks.running()
    return ldplayer.is_running(emu.ref)


def close_warning(emu: Emu) -> str:
    if emu.kind == "bluestacks":
        return tr("要打開 ADB，必須先把 BlueStacks（所有多開視窗）關掉，改好設定再重新開啟。\n\n"
                  "模擬器裡正在玩的東西會被關掉。要繼續嗎？",
                  "To turn on ADB, BlueStacks (every instance) has to close, then start again with the new setting.\n\n"
                  "Anything running in the emulator will be closed. Continue?")
    return tr(f"要打開 ADB，必須先把雷電「{emu.name}」關掉，改好設定再重新開啟（其他雷電多開不受影響）。\n\n"
              "模擬器裡正在玩的東西會被關掉。要繼續嗎？",
              f"To turn on ADB, LDPlayer “{emu.name}” has to close, then start again with the new setting "
              "(other LDPlayer instances are not touched).\n\nAnything running in it will be closed. Continue?")


def enable_adb(emu: Emu, log: Callable[[str], None] = print) -> bool:
    if emu.kind == "bluestacks":
        return bluestacks.enable_adb(emu.ref.key, log=log)
    return ldplayer.enable_adb(emu.ref, log=log)


__all__ = ["Emu", "instances", "find", "pick", "selected", "adb_enabled", "adb_status_text", "manual_hint", "needs_close",
           "close_warning", "enable_adb"]

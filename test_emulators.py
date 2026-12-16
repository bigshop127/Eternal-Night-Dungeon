"""BlueStacks／雷電清單與「開啟 ADB」的離線測試（五個遊戲輔助器共用，正本在 Stephen-Curry-Assistant）。

不開模擬器、不執行任何外部程式：subprocess 全部換成會報錯的假物件。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (HERE, os.path.dirname(HERE)):
    if os.path.exists(os.path.join(_p, "ldplayer.py")) and _p not in sys.path:
        sys.path.insert(0, _p)

import bluestacks  # noqa: E402
import emulators  # noqa: E402
import ldplayer  # noqa: E402


class _NoSubprocess:
    TimeoutExpired = Exception

    def run(self, *a, **k):
        raise AssertionError(f"test tried to run {a}")

    Popen = run


bluestacks.subprocess = _NoSubprocess()
ldplayer.subprocess = _NoSubprocess()

# 2026-12-16 LDPlayer 14 實際的 leidian0.config 開頭（節錄）
REAL_CONFIG = (
    '{\n    "propertySettings.phoneModel": "PJJ110",\n    "advancedSettings.resolution": {\n'
    '        "width": 1600,\n        "height": 900\n    },\n    "basicSettings.rootMode": false,\n'
    '    "basicSettings.adbDebug": 0,\n    "advancedSettings.cpuCount": 6\n}'
)


def _tmp(text: str, name: str = "leidian0.config") -> str:
    d = tempfile.mkdtemp()
    p = os.path.join(d, name)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return p


class LdPlayerTest(unittest.TestCase):
    def test_parse_list2_real_output(self):
        # 實機輸出：開著的一台、關著的一台、標題有逗號的一台
        text = ("0,LDPlayer,132282,197824,1,6852,18584,1600,900,240\r\n"
                "1,雷電模擬器-1,0,0,0,-1,-1,1280,720,240\r\n"
                "2,a,b,0,0,0,-1,-1,960,540,160\r\n")
        got = ldplayer.parse_list2(text, r"D:\LD")
        self.assertEqual([(i.index, i.name, i.running) for i in got],
                         [(0, "LDPlayer", True), (1, "雷電模擬器-1", False), (2, "a,b", False)])
        self.assertEqual([i.serial for i in got], ["127.0.0.2:5555", "127.0.0.2:5557", "127.0.0.2:5559"])
        self.assertTrue(got[1].config_path.endswith(os.path.join("vms", "config", "leidian1.config")))

    def test_parse_list2_ignores_noise(self):
        self.assertEqual(ldplayer.parse_list2("ldplayer v14 Command Line\n\nUsage:\n"), [])

    def test_flag_read_and_write(self):
        p = _tmp(REAL_CONFIG)
        self.assertFalse(ldplayer.read_adb_flag(p))
        backup = ldplayer.write_adb_flag(p, now=0)
        self.assertTrue(ldplayer.read_adb_flag(p))
        with open(backup, encoding="utf-8") as f:
            self.assertEqual(f.read(), REAL_CONFIG)          # 備份＝原檔
        with open(p, encoding="utf-8") as f:
            new = f.read()
        self.assertEqual(new, REAL_CONFIG.replace('"basicSettings.adbDebug": 0', '"basicSettings.adbDebug": 1'))
        self.assertEqual(json.loads(new)["advancedSettings.cpuCount"], 6)

    def test_flag_missing_key_is_added(self):
        p = _tmp('{\n    "basicSettings.fps": 120\n}')
        self.assertFalse(ldplayer.read_adb_flag(p))
        ldplayer.write_adb_flag(p, now=0)
        self.assertTrue(ldplayer.read_adb_flag(p))
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data, {"basicSettings.adbDebug": 1, "basicSettings.fps": 120})

    def test_flag_empty_object(self):
        p = _tmp("{}")
        ldplayer.write_adb_flag(p, now=0)
        with open(p, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"basicSettings.adbDebug": 1})

    def test_flag_no_file(self):
        self.assertIsNone(ldplayer.read_adb_flag(os.path.join(tempfile.mkdtemp(), "nope.config")))

    def _inst(self, running: bool) -> "ldplayer.Instance":
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "vms", "config"))
        with open(ldplayer.config_path(d, 0), "w", encoding="utf-8", newline="") as f:
            f.write(REAL_CONFIG)
        return ldplayer.Instance(0, "LDPlayer", running, d)

    def test_enable_adb_closes_writes_relaunches(self):
        inst = self._inst(True)
        calls = []
        orig = (ldplayer.is_running, ldplayer.quit_instance, ldplayer.launch)
        try:
            ldplayer.is_running = lambda i: True
            ldplayer.quit_instance = lambda i, timeout=30.0: calls.append("quit") or True
            ldplayer.launch = lambda i: calls.append("launch") or True
            self.assertTrue(ldplayer.enable_adb(inst, log=lambda m: None))
        finally:
            ldplayer.is_running, ldplayer.quit_instance, ldplayer.launch = orig
        self.assertEqual(calls, ["quit", "launch"])
        self.assertTrue(ldplayer.adb_enabled(inst))

    def test_enable_adb_stops_when_it_cannot_close(self):
        inst = self._inst(True)
        orig = (ldplayer.is_running, ldplayer.quit_instance)
        try:
            ldplayer.is_running = lambda i: True
            ldplayer.quit_instance = lambda i, timeout=30.0: False
            self.assertFalse(ldplayer.enable_adb(inst, log=lambda m: None))
        finally:
            ldplayer.is_running, ldplayer.quit_instance = orig
        self.assertFalse(ldplayer.adb_enabled(inst))          # 沒關掉就不改（不然會被寫回）

    def test_enable_adb_already_on(self):
        inst = self._inst(False)
        ldplayer.write_adb_flag(inst.config_path, now=0)
        self.assertTrue(ldplayer.enable_adb(inst, log=lambda m: None))   # 不會去執行任何程式


class EmulatorsTest(unittest.TestCase):
    def setUp(self):
        self._orig = (bluestacks.instances, ldplayer.instances, bluestacks.running)
        bluestacks.running = lambda *a, **k: True

    def tearDown(self):
        bluestacks.instances, ldplayer.instances, bluestacks.running = self._orig

    def _set(self, bs, ld):
        bluestacks.instances = lambda *a, **k: bs
        ldplayer.instances = lambda *a, **k: ld

    def test_both_listed_and_found_by_serial(self):
        bs1 = bluestacks.Instance("Pie64", "1", 5555)
        ld0 = ldplayer.Instance(0, "LDPlayer", True, "D:\\LD")
        self._set([bs1], [ld0])
        emus = emulators.instances()
        self.assertEqual([(e.kind, e.serial) for e in emus],
                         [("bluestacks", "127.0.0.1:5555"), ("ldplayer", "127.0.0.2:5555")])
        self.assertIs(emulators.find("127.0.0.2:5555").ref, ld0)
        self.assertIs(emulators.pick("127.0.0.1:5555").ref, bs1)
        self.assertIn("127.0.0.2:5555", emus[1].label)

    def test_pick_does_not_guess_between_brands(self):
        orig = bluestacks.running
        try:
            bluestacks.running = lambda *a, **k: True                    # 兩種都開著：不猜
            self._set([bluestacks.Instance("Pie64", "1", 5555)], [ldplayer.Instance(0, "LDPlayer", True, "D:\\LD")])
            self.assertIsNone(emulators.pick("127.0.0.1:7555"))
            bluestacks.running = lambda *a, **k: False                   # 只有雷電開著：用雷電
            self.assertEqual(emulators.pick("127.0.0.1:7555").kind, "ldplayer")
            self._set([bluestacks.Instance("Pie64", "1", 5555)], [ldplayer.Instance(0, "LDPlayer", False, "D:\\LD")])
            self.assertIsNone(emulators.pick("127.0.0.1:7555"))           # 都沒開：不猜
        finally:
            bluestacks.running = orig

    def test_pick_default_serial_when_only_ldplayer_runs(self):
        orig = bluestacks.running
        try:
            bluestacks.running = lambda *a, **k: False
            self._set([bluestacks.Instance("Pie64", "1", 5555)], [ldplayer.Instance(0, "LDPlayer", True, "D:\\LD")])
            self.assertEqual(emulators.pick("127.0.0.1:5555").kind, "ldplayer")
            bluestacks.running = lambda *a, **k: True
            self.assertEqual(emulators.pick("127.0.0.1:5555").kind, "bluestacks")
        finally:
            bluestacks.running = orig

    def test_selected_follows_the_list(self):
        bluestacks.running = lambda *a, **k: False
        self._set([bluestacks.Instance("Pie64", "1", 5555)], [ldplayer.Instance(0, "LDPlayer", True, "D:\\LD")])
        self.assertEqual(emulators.selected("127.0.0.1:5555").kind, "bluestacks")     # 清單上選的是 BlueStacks
        self.assertEqual(emulators.selected("127.0.0.1:7555").kind, "ldplayer")       # 對不上才猜

    def test_pick_only_ldplayer_prefers_running(self):
        self._set([], [ldplayer.Instance(0, "A", False, "D:\\LD"), ldplayer.Instance(1, "B", True, "D:\\LD")])
        self.assertEqual(emulators.pick("127.0.0.1:5555").name, "B")

    def test_adb_scan_includes_ldplayer(self):
        try:
            import adb_io as mod
        except ImportError:
            import adb as mod                     # 水果 2048 的 adb 模組叫 adb.py
        self._set([], [ldplayer.Instance(1, "B", True, "D:\\LD")])
        serials = mod.emulator_serials()
        self.assertIn("127.0.0.2:5557", serials)
        self.assertEqual(serials[0].split(":")[0], "127.0.0.1")      # BlueStacks／常見埠先試


if __name__ == "__main__":
    unittest.main()

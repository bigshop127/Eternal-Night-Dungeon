"""updater.py 的離線測試（五個輔助器共用同一份）。不連網、不跑 git、不開新程式。

執行：python -m unittest test_updater -v（或放在 tests\\ 底下用 discover）
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
for p in (HERE, os.path.dirname(HERE)):
    if os.path.exists(os.path.join(p, "updater.py")):
        sys.path.insert(0, p)
        break

import updater  # noqa: E402


def make_zip(files: dict, top: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(top + name, data)
    return buf.getvalue()


class FakeWeb:
    def __init__(self, pages: dict):
        self.pages = pages
        self.asked = []

    def __call__(self, url):
        self.asked.append(url)
        for key, val in self.pages.items():
            if key in url:
                if isinstance(val, Exception):
                    raise val
                return val if isinstance(val, bytes) else json.dumps(val).encode() if not isinstance(val, str) else val.encode()
        raise OSError("404 " + url)


class FakeGit:
    def __init__(self, branch="main", behind=0, remote_app='VERSION = "1.0.0"\n', log="", fail=None):
        self.branch, self.behind, self.remote_app, self.logtxt, self.fail = branch, behind, remote_app, log, fail
        self.calls = []

    def __call__(self, *args, **kw):
        self.calls.append(args)
        if self.fail and args[0] == self.fail:
            raise updater.UpdateError("fatal: Not possible to fast-forward")
        return {"rev-parse": self.branch + "\n", "fetch": "", "rev-list": f"{self.behind}\n",
                "show": self.remote_app, "log": self.logtxt, "merge": ""}[args[0]]


def cfg(d, **kw):
    base = dict(repo="me/Helper", version="1.0.0", program_dir=d, frozen=False)
    base.update(kw)
    return updater.Config(**base)


class VersionTest(unittest.TestCase):
    def test_compare(self):
        self.assertTrue(updater.is_newer("v1.2.0", "1.1.9"))
        self.assertTrue(updater.is_newer("1.10.0", "1.9.0"))       # 不是字串比較
        self.assertTrue(updater.is_newer("1.2.1", "1.2"))
        self.assertFalse(updater.is_newer("v1.2.0", "1.2.0"))
        self.assertFalse(updater.is_newer("1.2", "1.2.0"))
        self.assertFalse(updater.is_newer("v1.1.0", "1.2.0"))
        self.assertFalse(updater.is_newer("", "1.0.0"))


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_zip_mode_newer(self):
        web = FakeWeb({"raw.githubusercontent.com/me/Helper/main/app.py": 'x = 1\nVERSION = "1.1.0"\n',
                       "/commits?": [{"commit": {"message": "加檢查更新\n\n細節"}}]})
        up = updater.check(cfg(self.d), get=web, mode="zip")
        self.assertEqual((up.mode, up.latest), ("zip", "1.1.0"))
        self.assertEqual(up.notes, ["加檢查更新"])
        self.assertIn("codeload.github.com/me/Helper/zip/refs/heads/main", up.url)

    def test_zip_mode_up_to_date(self):
        web = FakeWeb({"app.py": 'VERSION = "1.0.0"\n'})
        self.assertIsNone(updater.check(cfg(self.d), get=web, mode="zip"))

    def test_exe_mode_picks_language_zip(self):
        rel = {"tag_name": "v1.3.0", "body": "- 新功能\n\n- 修 bug",
               "assets": [{"name": "Fruit_Chinese.zip", "browser_download_url": "https://x/zh.zip"},
                          {"name": "Fruit_English.zip", "browser_download_url": "https://x/en.zip"}]}
        web = FakeWeb({"releases/latest": rel})
        up = updater.check(cfg(self.d, frozen=True, exe_lang="en"), get=web)
        self.assertEqual((up.mode, up.latest, up.url), ("exe", "v1.3.0", "https://x/en.zip"))
        self.assertEqual(up.notes, ["新功能", "修 bug"])
        up = updater.check(cfg(self.d, frozen=True, exe_lang="zh"), get=web)
        self.assertEqual(up.url, "https://x/zh.zip")

    def test_release_notes_by_language(self):
        body = ("## 水果 v1.3.0\n| | |\n|---|---|\n### 這版更新\n- **檢查更新**按鈕\n- 修 `bug`\n\n"
                "### What's new\n- **Check for updates** button\n- Fix `bug`\n")
        self.assertEqual(updater.release_notes(body, "zh"), ["檢查更新按鈕", "修 bug"])
        self.assertEqual(updater.release_notes(body, "en"), ["Check for updates button", "Fix bug"])
        self.assertEqual(updater.release_notes("just text", "zh"), [])
        # 永夜迷城 v1.1.0 的格式：最上面還有一份下載清單（也是條列），不能被當成更新內容
        body2 = "**下載**\n- `A_Chinese.zip`：中文\n- `A_English.zip`：English\n### 這版更新\n- 新按鈕\n### What's new\n- New button\n"
        self.assertEqual(updater.release_notes(body2, "zh"), ["新按鈕"])
        self.assertEqual(updater.release_notes(body2, "en"), ["New button"])

    def test_exe_mode_same_version(self):
        web = FakeWeb({"releases/latest": {"tag_name": "v1.0.0", "assets": []}})
        self.assertIsNone(updater.check(cfg(self.d, frozen=True), get=web))

    def test_network_error_becomes_update_error(self):
        web = FakeWeb({"releases/latest": OSError("getaddrinfo failed")})
        with self.assertRaises(updater.UpdateError):
            updater.check(cfg(self.d, frozen=True), get=web)

    def test_git_mode(self):
        g = FakeGit(behind=3, remote_app='VERSION = "1.4.0"\n', log="c3\nc2\nc1\n")
        up = updater.check(cfg(self.d), git=g, mode="git")
        self.assertEqual((up.mode, up.latest, up.commits, up.notes), ("git", "1.4.0", 3, ["c3", "c2", "c1"]))
        self.assertIsNone(updater.check(cfg(self.d), git=FakeGit(behind=0), mode="git"))

    def test_git_wrong_branch_refuses(self):
        with self.assertRaises(updater.UpdateError):
            updater.check(cfg(self.d), git=FakeGit(branch="dev"), mode="git")

    def test_detect_mode(self):
        self.assertEqual(updater.detect_mode(cfg(self.d, frozen=True)), "exe")
        self.assertEqual(updater.detect_mode(cfg(self.d)), "zip")


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def write(self, rel, data):
        p = os.path.join(self.d, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(data)

    def read(self, rel):
        with open(os.path.join(self.d, rel), encoding="utf-8") as f:
            return f.read()

    def test_zip_install_keeps_user_data_and_backs_up(self):
        self.write("app.py", "old app")
        self.write("config.json", '{"mine": 1}')
        self.write("templates.json", "my calibration")
        self.write("rules.json", "my rules")
        self.write("requirements.txt", "numpy\n")
        z = make_zip({"app.py": "new app", "config.json": "{}", "templates.json": "default",
                      "rules.json": "new rules", "templates/a.png": "img", "requirements.txt": "numpy\n"},
                     top="Helper-main/")
        pips = []
        c = cfg(self.d, keep=("config.json", "templates.json"))
        target = updater.install(c, updater.Update("zip", "1.0.0", "1.1.0", [], url="u"),
                                 get=lambda u: z, pip=pips.append)
        self.assertEqual(target, os.path.join(self.d, "app.py"))
        self.assertEqual(self.read("app.py"), "new app")
        self.assertEqual(self.read("config.json"), '{"mine": 1}')           # keep：不覆蓋
        self.assertEqual(self.read("templates.json"), "my calibration")
        self.assertEqual(self.read("rules.json"), "new rules")
        self.assertEqual(self.read("templates/a.png"), "img")
        backups = [n for n in os.listdir(os.path.join(self.d, "backup")) if n.startswith("update_")]
        self.assertEqual(len(backups), 1)
        self.assertTrue(backups[0].startswith("update_1.0.0_"))
        bak = os.path.join(self.d, "backup", backups[0])
        with open(os.path.join(bak, "rules.json"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "my rules")                          # 被換掉的資料檔有備份
        self.assertEqual(pips, [])                                          # requirements 沒變就不裝

    def test_requirements_changed_runs_pip(self):
        self.write("requirements.txt", "numpy\n")
        z = make_zip({"requirements.txt": "numpy\npillow\n"})
        pips = []
        updater.install(cfg(self.d), updater.Update("zip", "1", "2", [], url="u"), get=lambda u: z, pip=pips.append)
        self.assertEqual(pips, [self.d])

    def test_missing_keep_file_is_created(self):
        z = make_zip({"templates.json": "default"})
        updater.install(cfg(self.d, keep=("templates.json",)), updater.Update("zip", "1", "2", [], url="u"),
                        get=lambda u: z, pip=lambda d: None)
        self.assertEqual(self.read("templates.json"), "default")           # 沒有才放預設的

    def test_exe_install_renames_running_exe(self):
        self.write("Helper.exe", "old exe")
        z = make_zip({"Helper.exe": "new exe", "README.md": "r"}, top="Helper/")
        orig = sys.executable
        sys.executable = os.path.join(self.d, "Helper.exe")
        try:
            target = updater.install(cfg(self.d, frozen=True), updater.Update("exe", "1", "v2", [], url="u"),
                                     get=lambda u: z)
        finally:
            sys.executable = orig
        self.assertEqual(target, os.path.join(self.d, "Helper.exe"))
        self.assertEqual(self.read("Helper.exe"), "new exe")
        self.assertEqual(self.read("Helper.exe.old"), "old exe")
        self.assertEqual([n for n in os.listdir(os.path.join(self.d, "backup")) if n.startswith("update_")
                          and os.listdir(os.path.join(self.d, "backup", n))], [])   # exe 不進備份；沒有資料檔被換
        updater.cleanup_old(self.d)
        self.assertFalse(os.path.exists(os.path.join(self.d, "Helper.exe.old")))
        self.assertEqual(os.listdir(os.path.join(self.d, "backup")), ["installed_files.txt"])

    # ---- 新版開起來就把舊版刪掉（12/16）
    def _zip_update(self, files, version="1.0.0", keep=("config.json",)):
        z = make_zip(files, top="Helper-main/")
        updater.install(cfg(self.d, version=version, keep=keep), updater.Update("zip", version, "9", [], url="u"),
                        get=lambda u: z, pip=lambda d: None)

    def updates(self):
        b = os.path.join(self.d, "backup")
        return sorted(n for n in os.listdir(b) if n.startswith("update_")) if os.path.isdir(b) else []

    def test_old_version_deleted_after_new_one_starts(self):
        self.write("app.py", "old app")
        self.write("config.json", "mine")
        self.write("backup/20261122_before_english/x.txt", "my own backup")   # 永夜自己的備份：不碰
        self._zip_update({"app.py": "new app", "config.json": "{}"})
        ups = self.updates()
        self.assertEqual(len(ups), 1)
        self.assertFalse(os.path.exists(os.path.join(self.d, "backup", ups[0], "INCOMPLETE")))
        self.assertEqual(updater.cleanup_old(self.d), 1)                       # 新版啟動
        self.assertEqual(self.updates(), [])
        self.assertEqual(self.read("app.py"), "new app")
        self.assertEqual(self.read("config.json"), "mine")
        self.assertEqual(self.read("backup/20261122_before_english/x.txt"), "my own backup")

    def test_unfinished_update_backup_is_kept(self):
        self.write("app.py", "old app")
        z = make_zip({"app.py": "new app"})
        orig = updater.apply_files

        def boom(*a, **k):
            raise OSError("disk full")
        updater.apply_files = boom
        try:
            with self.assertRaises(updater.UpdateError):
                updater.install(cfg(self.d), updater.Update("zip", "1.0.0", "2", [], url="u"), get=lambda u: z,
                                pip=lambda d: None)
        finally:
            updater.apply_files = orig
        ups = self.updates()
        self.assertEqual(len(ups), 1)
        updater.cleanup_old(self.d)
        self.assertEqual(self.updates(), ups)                                  # 沒做完：留著不刪

    def test_legacy_backup_without_marker_is_deleted(self):
        self.write("backup/update_1.2.0_20261215-120000/rules.json", "old")    # 舊版 updater 留下的
        self.write("Helper.exe.old", "x")
        self.assertEqual(updater.cleanup_old(self.d), 2)
        self.assertFalse(os.path.exists(os.path.join(self.d, "backup")))      # 空了就收掉

    def test_files_dropped_by_new_version_are_removed(self):
        self.write("app.py", "v1")
        self._zip_update({"app.py": "v1", "old_mod.py": "x", "data/old.png": "p", "config.json": "{}",
                          "README.md": "r"})
        updater.cleanup_old(self.d)
        self.write("my_notes.txt", "mine")                                     # 使用者自己的檔：不在清單上
        self.write("config.json", "mine")
        self._zip_update({"app.py": "v2", "README.md": "r"}, version="1.1.0")   # 新版拿掉 old_mod.py、data/
        self.assertFalse(os.path.exists(os.path.join(self.d, "old_mod.py")))
        self.assertFalse(os.path.exists(os.path.join(self.d, "data")))          # 搬空的資料夾也收掉
        self.assertEqual(self.read("config.json"), "mine")                     # keep：清單上有也不動
        self.assertEqual(self.read("my_notes.txt"), "mine")
        bak = os.path.join(self.d, "backup", self.updates()[0])
        self.assertTrue(os.path.exists(os.path.join(bak, "old_mod.py")))       # 先搬進備份
        updater.cleanup_old(self.d)
        self.assertEqual(self.updates(), [])
        self.assertEqual(updater.read_manifest(self.d)[-2:], ["README.md", "app.py"])

    def test_manifest_with_bad_paths_is_ignored(self):
        self.write("../outside.txt", "x")
        self.addCleanup(lambda: os.path.exists(os.path.join(self.d, "..", "outside.txt"))
                        and os.remove(os.path.join(self.d, "..", "outside.txt")))
        self.write("backup/keepme.txt", "x")
        updater.write_manifest(self.d, ["../outside.txt", "backup/keepme.txt"])
        self._zip_update({"app.py": "v2"})
        self.assertTrue(os.path.exists(os.path.join(self.d, "..", "outside.txt")))
        self.assertTrue(os.path.exists(os.path.join(self.d, "backup", "keepme.txt")))

    def test_identical_files_untouched(self):
        self.write("app.py", "same")
        z = make_zip({"app.py": "same"})
        changed = updater.apply_files(*self._extract(z), keep=(), backup_dir=os.path.join(self.d, "bk"))
        self.assertEqual(changed, [])
        self.assertFalse(os.path.exists(os.path.join(self.d, "bk")))

    def _extract(self, z):
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        return updater.extract_root(z, t), self.d

    def test_zip_slip_rejected(self):
        z = make_zip({"../evil.txt": "x"})
        with self.assertRaises(updater.UpdateError):
            self._extract(z)

    def test_git_install_merges_ff_only(self):
        g = FakeGit()
        target = updater.install(cfg(self.d), updater.Update("git", "1", "2", [], commits=1), git=g, pip=lambda d: None)
        self.assertIn(("merge", "--ff-only", "origin/main"), g.calls)
        self.assertEqual(target, os.path.join(self.d, "app.py"))

    def test_git_install_failure_reported(self):
        with self.assertRaises(updater.UpdateError):
            updater.install(cfg(self.d), updater.Update("git", "1", "2", []), git=FakeGit(fail="merge"))


if __name__ == "__main__":
    unittest.main()

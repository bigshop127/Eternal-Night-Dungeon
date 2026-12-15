"""檢查更新／自動更新 —— 五個遊戲輔助器共用同一份檔案（改了要同步到每個 repo，測試在 test_updater.py）。

Stephen-Curry-Assistant／Fruit-Assist-bot／Gem-Sort／Eternal-Night-Dungeon／wall-attacking-assistant-bot

三種安裝方式，自動判斷：
  git  ── 程式資料夾裡有 .git（git clone 下來的）：git fetch 看 main 有沒有新 commit，
          更新＝git merge --ff-only（本機有改過、或不在 main 就拒絕，不會亂合併）。
  zip  ── 從 GitHub「Download ZIP」下載的原始碼：比 main 上 app.py 的 VERSION，
          更新＝下載 main 的 zip 蓋過程式檔。
  exe  ── PyInstaller 打包的免安裝版：比最新 Release 的 tag，
          更新＝下載同語言的 Release zip；正在跑的 exe 先改名成 .old（Windows 允許改名、不允許覆寫），
          再放上新的，下次啟動把 .old 刪掉。

使用者資料：Config.keep 列的檔案（config.json…）已經存在就絕不覆蓋；其他會被換掉的資料檔先備份到
backup\\update_<舊版本>_<時間>\\。requirements.txt 有變就自動 pip install（原始碼版）。

舊版自動刪除（12/16）：新版開起來（app 啟動時呼叫 cleanup_old）就把舊版刪掉——*.exe.old、
backup\\update_*\\ 整個資料夾（裡面是被換掉的舊檔＋新版已經沒有的舊檔）。更新做到一半失敗的那份備份
裡面會留著 INCOMPLETE 標記，不會被刪。新版已經沒有的舊檔怎麼知道：每次更新把裝上去的檔案清單記在
backup\\installed_files.txt，下次更新時「清單上有、新版沒有」的檔案就搬進備份（keep 的使用者資料不動）。
只用標準函式庫。
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

USER_AGENT = "game-helper-updater"
HTTP_TIMEOUT = 30
NO_WINDOW = 0x08000000 if os.name == "nt" else 0               # CREATE_NO_WINDOW：git／pip 不閃黑視窗
DETACHED = 0x00000008 | 0x00000200 if os.name == "nt" else 0   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
VERSION_RE = re.compile(r"""^VERSION\s*=\s*["']([^"']+)["']""", re.M)
BACKUP_DIR = "backup"
BACKUP_PREFIX = "update_"
INCOMPLETE = "INCOMPLETE"                       # 備份資料夾裡有這個檔＝那次更新沒做完，保留不刪
MANIFEST = os.path.join(BACKUP_DIR, "installed_files.txt")   # 上次更新裝了哪些檔（找出新版已經沒有的舊檔）


class UpdateError(Exception):
    pass


# ---------------------------------------------------------------- 版本號
def parse_version(s: str) -> Tuple[int, ...]:
    m = re.search(r"\d+(?:\.\d+)*", s or "")
    return tuple(int(x) for x in m.group(0).split(".")) if m else ()


def is_newer(remote: str, local: str) -> bool:
    a, b = parse_version(remote), parse_version(local)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


# ---------------------------------------------------------------- 設定
def _built_lang() -> Optional[str]:
    try:
        from _build_lang import LANG  # type: ignore   # exe 打包時寫進去的語言
        return LANG
    except ImportError:
        return None


@dataclass
class Config:
    repo: str                                   # "bigshop127/Gem-Sort"
    version: str                                # 這一版的 VERSION
    program_dir: str                            # 程式檔所在的資料夾（exe 旁邊／app.py 旁邊）
    lang: Callable[[], str] = lambda: "zh"      # 介面語言（訊息用）
    keep: Sequence[str] = ("config.json",)      # 使用者資料：已經存在就絕不覆蓋（相對路徑）
    version_file: str = "app.py"
    branch: str = "main"
    frozen: bool = field(default_factory=lambda: bool(getattr(sys, "frozen", False)))
    exe_lang: Optional[str] = None              # exe 要下載哪種語言的 zip；None＝打包時的語言，再不然用介面語言

    def t(self, zh: str, en: str) -> str:
        return en if self.lang() == "en" else zh

    def asset_lang(self) -> str:
        return self.exe_lang or _built_lang() or self.lang()


@dataclass
class Update:
    mode: str                  # git / zip / exe
    current: str
    latest: str
    notes: List[str]
    url: str = ""              # zip／exe：要下載的檔案
    commits: int = 0           # git：落後幾個 commit


# ---------------------------------------------------------------- 網路／git
def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        return r.read()


def _json(get: Callable[[str], bytes], url: str):
    import json
    return json.loads(get(url).decode("utf-8"))


def run_git(program_dir: str, *args: str, timeout: float = 60.0) -> str:
    try:
        p = subprocess.run(["git", "-C", program_dir, *args], capture_output=True, timeout=timeout,
                           creationflags=NO_WINDOW)
    except FileNotFoundError:
        raise UpdateError("git not found")
    except subprocess.TimeoutExpired:
        raise UpdateError("git " + args[0] + " timed out")
    if p.returncode != 0:
        raise UpdateError(p.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return p.stdout.decode("utf-8", "replace")


def detect_mode(cfg: Config) -> str:
    if cfg.frozen:
        return "exe"
    if os.path.exists(os.path.join(cfg.program_dir, ".git")) and shutil.which("git"):
        return "git"
    return "zip"


# ---------------------------------------------------------------- 檢查
def check(cfg: Config, get: Callable[[str], bytes] = http_get, git: Optional[Callable[..., str]] = None,
          mode: Optional[str] = None) -> Optional[Update]:
    """有新版回傳 Update，已經是最新回傳 None；連不上等問題丟 UpdateError。"""
    mode = mode or detect_mode(cfg)
    b = cfg.branch
    try:
        if mode == "git":
            g = git or (lambda *a, **k: run_git(cfg.program_dir, *a, **k))
            here = g("rev-parse", "--abbrev-ref", "HEAD").strip()
            if here != b:
                raise UpdateError(cfg.t(f"目前在「{here}」分支，不是 {b}，不自動更新。",
                                        f"On branch '{here}', not {b}; not updating automatically."))
            g("fetch", "--quiet", "origin", b, timeout=90)
            behind = int(g("rev-list", "--count", f"HEAD..origin/{b}").strip() or 0)
            if behind == 0:
                return None
            m = VERSION_RE.search(g("show", f"origin/{b}:{cfg.version_file}"))
            notes = [s for s in g("log", "--format=%s", f"HEAD..origin/{b}").splitlines() if s.strip()]
            return Update("git", cfg.version, m.group(1) if m else cfg.version, notes[:10], commits=behind)

        if mode == "zip":
            src = get(f"https://raw.githubusercontent.com/{cfg.repo}/{b}/{cfg.version_file}").decode("utf-8", "replace")
            m = VERSION_RE.search(src)
            if not m:
                raise UpdateError("VERSION not found on GitHub")
            if not is_newer(m.group(1), cfg.version):
                return None
            notes: List[str] = []
            try:
                for c in _json(get, f"https://api.github.com/repos/{cfg.repo}/commits?sha={b}&per_page=8"):
                    notes.append(c["commit"]["message"].splitlines()[0])
            except Exception:
                pass
            return Update("zip", cfg.version, m.group(1), notes,
                          url=f"https://codeload.github.com/{cfg.repo}/zip/refs/heads/{b}")

        rel = _json(get, f"https://api.github.com/repos/{cfg.repo}/releases/latest")
        tag = rel.get("tag_name", "")
        if not is_newer(tag, cfg.version):
            return None
        zips = [a for a in rel.get("assets", []) if a.get("name", "").lower().endswith(".zip")]
        want = "_english.zip" if cfg.asset_lang() == "en" else "_chinese.zip"
        pick = [a for a in zips if a["name"].lower().endswith(want)] or (zips if len(zips) == 1 else [])
        if not pick:
            raise UpdateError(cfg.t(f"新版 {tag} 找不到可以下載的 zip。", f"No downloadable zip in release {tag}."))
        notes = release_notes(rel.get("body") or "", cfg.lang())
        return Update("exe", cfg.version, tag, notes, url=pick[0]["browser_download_url"])
    except UpdateError:
        raise
    except Exception as e:                       # 沒網路、GitHub 擋流量、格式不對…
        raise UpdateError(f"{type(e).__name__}: {e}")


def release_notes(body: str, lang: str = "zh") -> List[str]:
    """Release 說明 → 要顯示的條列項目。說明是「中文條列…### What's new…英文條列」的格式：
    英文介面取 What's new 後面的，中文取「這版更新」到 What's new 之間的；去掉 markdown 粗體、反引號。
    （發 Release 時說明要有「### 這版更新」和「### What's new」兩段條列。）"""
    lines = body.splitlines()
    cut = next((i for i, ln in enumerate(lines) if re.search(r"what.?s new", ln, re.I)), None)
    start = next((i for i, ln in enumerate(lines) if re.search(r"這版更新|更新內容", ln)), 0)   # 跳過前面的下載清單
    if cut is None:
        part = lines[start:]
    else:
        part = lines[cut:] if lang == "en" else lines[start if start < cut else 0:cut]
    items = [re.sub(r"\*\*|`", "", ln.strip()[2:]).strip() for ln in part if ln.strip()[:2] in ("- ", "* ")]
    if not items:
        items = [re.sub(r"\*\*|`", "", ln.strip()[2:]).strip() for ln in lines if ln.strip()[:2] in ("- ", "* ")]
    return items[:12]


# ---------------------------------------------------------------- 安裝
def _read(path: str) -> Optional[bytes]:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _norm(b: Optional[bytes]) -> Optional[bytes]:
    return b.replace(b"\r\n", b"\n").strip() if b is not None else None


def extract_root(zip_bytes: bytes, dest: str) -> str:
    """解壓縮；zip 裡如果全部包在同一個資料夾（GitHub 原始碼 zip、水果的 exe zip）就回傳那個資料夾。"""
    with zipfile.ZipFile(_BytesIO(zip_bytes)) as z:
        for n in z.namelist():                    # 擋掉 ../ 之類跳出資料夾的路徑
            p = os.path.normpath(n)
            if p.startswith("..") or os.path.isabs(p):
                raise UpdateError("bad path in zip: " + n)
        z.extractall(dest)
    entries = os.listdir(dest)
    if len(entries) == 1 and os.path.isdir(os.path.join(dest, entries[0])):
        return os.path.join(dest, entries[0])
    return dest


def _BytesIO(b: bytes):
    import io
    return io.BytesIO(b)


def apply_files(src_root: str, dst_root: str, keep: Sequence[str], backup_dir: str,
                running_exe: Optional[str] = None) -> List[str]:
    """把 src_root 的檔案蓋到 dst_root。回傳改了哪些檔（相對路徑）。
    keep 裡的檔案已經存在就跳過；被換掉的舊檔先複製到 backup_dir；正在跑的 exe 改名成 .old。"""
    keep_norm = {os.path.normcase(os.path.normpath(k)) for k in keep}
    run_norm = os.path.normcase(os.path.abspath(running_exe)) if running_exe else None
    changed: List[str] = []
    for folder, _dirs, files in os.walk(src_root):
        for name in files:
            src = os.path.join(folder, name)
            rel = os.path.relpath(src, src_root)
            dst = os.path.join(dst_root, rel)
            exists = os.path.exists(dst)
            if exists and os.path.normcase(os.path.normpath(rel)) in keep_norm:
                continue                                          # 使用者資料，不碰
            new = _read(src)
            if exists and _read(dst) == new:
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if exists and run_norm and os.path.normcase(os.path.abspath(dst)) == run_norm:
                old = dst + ".old"
                if os.path.exists(old):
                    os.remove(old)
                os.replace(dst, old)                              # 正在跑的 exe：只能改名
            elif exists and not rel.lower().endswith(".exe"):
                bak = os.path.join(backup_dir, rel)
                os.makedirs(os.path.dirname(bak), exist_ok=True)
                shutil.copy2(dst, bak)
            tmp = dst + ".updtmp"
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
            changed.append(rel)
    return changed


def package_files(src_root: str) -> List[str]:
    """新版套件裡的所有檔案（相對路徑，用 / 分隔）。"""
    out = []
    for folder, _dirs, files in os.walk(src_root):
        for name in files:
            out.append(os.path.relpath(os.path.join(folder, name), src_root).replace(os.sep, "/"))
    return sorted(out)


def read_manifest(program_dir: str) -> List[str]:
    data = _read(os.path.join(program_dir, MANIFEST))
    if not data:
        return []
    return [ln.strip() for ln in data.decode("utf-8", "replace").splitlines() if ln.strip()]


def write_manifest(program_dir: str, files: Sequence[str]) -> None:
    path = os.path.join(program_dir, MANIFEST)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("# 自動更新裝上去的檔案（下次更新用來找出新版已經沒有的舊檔）。不用動它。\n")
        f.write("\n".join(files) + "\n")


def remove_stale(dst_root: str, old: Sequence[str], new: Sequence[str], keep: Sequence[str],
                 backup_dir: str) -> List[str]:
    """上次更新裝的檔（old）新版已經沒有（不在 new）→ 搬進 backup_dir（新版開起來後跟著備份一起刪）。
    只動清單上的檔；keep 的使用者資料、清單裡跳出資料夾的怪路徑一律不碰。回傳搬走了哪些。"""
    norm = lambda r: os.path.normcase(os.path.normpath(r))   # noqa: E731
    skip = {norm(r) for r in new} | {norm(k) for k in keep} | {norm(MANIFEST)}
    root = os.path.abspath(dst_root)
    moved: List[str] = []
    for rel in old:
        if rel.startswith("#") or norm(rel) in skip:
            continue
        p = os.path.normpath(rel)
        if p.startswith("..") or os.path.isabs(p) or norm(p).startswith(norm(BACKUP_DIR) + os.sep):
            continue
        src = os.path.join(root, p)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(backup_dir, p)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst):
            os.remove(dst)
        os.replace(src, dst)                     # 同一顆磁碟：搬移＝改名（正在跑的 exe 也可以）
        moved.append(rel)
        d = os.path.dirname(src)                 # 搬空的子資料夾順便收掉
        while os.path.normcase(d) != os.path.normcase(root) and os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
            d = os.path.dirname(d)
    return moved


def _python_exe() -> str:
    exe = sys.executable
    d, n = os.path.split(exe)
    if n.lower() == "pythonw.exe" and os.path.exists(os.path.join(d, "python.exe")):
        return os.path.join(d, "python.exe")
    return exe


def pip_install(program_dir: str) -> None:
    p = subprocess.run([_python_exe(), "-m", "pip", "install", "-q", "-r", "requirements.txt"], cwd=program_dir,
                       capture_output=True, timeout=600, creationflags=NO_WINDOW)
    if p.returncode != 0:
        raise UpdateError("pip install failed: " + p.stderr.decode("utf-8", "replace")[-400:])


def install(cfg: Config, up: Update, get: Callable[[str], bytes] = http_get,
            git: Optional[Callable[..., str]] = None, pip: Callable[[str], None] = pip_install) -> str:
    """裝好新版，回傳重開時要執行的檔案（exe 路徑，或 app.py 路徑）。"""
    req = os.path.join(cfg.program_dir, "requirements.txt")
    req_before = _read(req)
    try:
        if up.mode == "git":
            g = git or (lambda *a, **k: run_git(cfg.program_dir, *a, **k))
            g("merge", "--ff-only", f"origin/{cfg.branch}")
            target = os.path.join(cfg.program_dir, "app.py")
        else:
            data = get(up.url)
            tmp = tempfile.mkdtemp(prefix="helper-update-")
            try:
                root = extract_root(data, tmp)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                backup = os.path.join(cfg.program_dir, BACKUP_DIR, f"{BACKUP_PREFIX}{cfg.version}_{stamp}")
                os.makedirs(backup, exist_ok=True)
                marker = os.path.join(backup, INCOMPLETE)
                with open(marker, "w", encoding="utf-8") as f:       # 做完才拿掉；沒做完的備份不會被自動刪
                    f.write("update not finished / 更新沒做完：這裡是舊版備份，不會自動刪除\n")
                running = sys.executable if up.mode == "exe" else None
                apply_files(root, cfg.program_dir, cfg.keep, backup, running)
                files = package_files(root)
                remove_stale(cfg.program_dir, read_manifest(cfg.program_dir), files, cfg.keep, backup)
                write_manifest(cfg.program_dir, files)
                os.remove(marker)
                if up.mode == "exe":
                    exes = [n for n in os.listdir(root) if n.lower().endswith(".exe")]
                    same = os.path.basename(sys.executable)
                    name = same if same in exes else (exes[0] if exes else same)
                    target = os.path.join(cfg.program_dir, name)
                else:
                    target = os.path.join(cfg.program_dir, "app.py")
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
    except UpdateError:
        raise
    except Exception as e:
        raise UpdateError(f"{type(e).__name__}: {e}")
    if up.mode != "exe" and _norm(_read(req)) != _norm(req_before) and os.path.exists(req):
        pip(cfg.program_dir)
    return target


def restart(target: str, program_dir: str) -> None:
    """開新版（不等它）。呼叫的人接著自己關掉目前這個視窗。"""
    env = {k: v for k, v in os.environ.items() if not (k.startswith("_PYI") or k.startswith("_MEI"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"                   # 讓新的 exe 自己重新解壓，不沿用舊的暫存
    if target.lower().endswith(".exe"):
        cmd = [target]
    else:
        cmd = [sys.executable, target]
    subprocess.Popen(cmd, cwd=program_dir, env=env, close_fds=True, creationflags=DETACHED)


def program_dir(module_file: str) -> str:
    """程式檔所在的資料夾：exe 旁邊，或 app.py 旁邊（不管資料目錄有沒有被環境變數改到別處）。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(module_file))


def cleanup_old(program_dir: str) -> int:
    """啟動時呼叫（新版已經開起來了）：刪掉舊版——上次更新留下的 *.exe.old，以及 backup\\update_*\\
    舊版備份資料夾（有 INCOMPLETE 標記的＝更新沒做完，保留）。backup\\ 裡別的東西不碰。回傳刪了幾項。"""
    removed = 0
    try:
        for n in os.listdir(program_dir):
            if n.lower().endswith(".exe.old"):
                try:
                    os.remove(os.path.join(program_dir, n))
                    removed += 1
                except OSError:
                    pass
    except OSError:
        pass
    bdir = os.path.join(program_dir, BACKUP_DIR)
    try:
        names = os.listdir(bdir)
    except OSError:
        return removed
    for n in names:
        p = os.path.join(bdir, n)
        if not n.startswith(BACKUP_PREFIX) or not os.path.isdir(p) or os.path.exists(os.path.join(p, INCOMPLETE)):
            continue
        shutil.rmtree(p, ignore_errors=True)
        if not os.path.exists(p):
            removed += 1
    try:
        if not os.listdir(bdir):
            os.rmdir(bdir)
    except OSError:
        pass
    return removed


# ---------------------------------------------------------------- Tk 按鈕
class UpdateUI:
    """面板上「檢查更新」按鈕的流程：背景檢查 → 問要不要更新 → 背景安裝 → 重開。

    is_busy()：輔助器正在跑就回 True（不讓更新）；quit_app()：更新完要關掉目前視窗時呼叫。"""

    def __init__(self, root, cfg: Config, is_busy: Callable[[], bool], quit_app: Callable[[], None],
                 log: Callable[[str], None] = lambda s: None, button=None,
                 label: Optional[Callable[[], str]] = None) -> None:
        self.root, self.cfg, self.is_busy, self.quit_app, self.log = root, cfg, is_busy, quit_app, log
        self.button = button
        self.label = label or (lambda: self.cfg.t("檢查更新", "Check for updates"))
        self._q: "queue.Queue" = queue.Queue()
        self._running = False

    def _set_button(self, text: Optional[str]) -> None:
        """text=None：恢復原本的字並可以按；否則顯示 text 並停用。"""
        if self.button is None:
            return
        try:
            if text is None:
                self.button.config(state="normal", text=self.label())
            else:
                self.button.config(state="disabled", text=text)
        except Exception:
            pass

    def start(self) -> None:
        from tkinter import messagebox
        t = self.cfg.t
        if self._running:
            return
        if self.is_busy():
            messagebox.showinfo(t("檢查更新", "Check for updates"),
                                t("輔助器正在執行，請先停止再檢查更新。", "The assistant is running. Stop it first, then check for updates."),
                                parent=self.root)
            return
        self._set_button(t("檢查中…", "Checking…"))
        self._running = True
        self.log(t("正在檢查更新…", "Checking for updates…"))
        threading.Thread(target=self._bg, args=(lambda: check(self.cfg),), daemon=True).start()
        self.root.after(200, self._poll, self._checked)

    def _bg(self, fn) -> None:
        try:
            self._q.put(("ok", fn()))
        except Exception as e:
            self._q.put(("err", e))

    def _poll(self, then) -> None:
        try:
            kind, val = self._q.get_nowait()
        except queue.Empty:
            self.root.after(200, self._poll, then)
            return
        then(kind, val)

    def _done(self) -> None:
        self._running = False
        self._set_button(None)

    def _checked(self, kind, val) -> None:
        from tkinter import messagebox
        t = self.cfg.t
        title = t("檢查更新", "Check for updates")
        if kind == "err":
            self._done()
            self.log(t(f"檢查更新失敗：{val}", f"Update check failed: {val}"))
            messagebox.showerror(title, t(f"檢查更新失敗（網路或 GitHub 有問題）：\n\n{val}",
                                          f"Couldn't check for updates (network or GitHub problem):\n\n{val}"), parent=self.root)
            return
        if val is None:
            self._done()
            self.log(t(f"已經是最新版（v{self.cfg.version}）。", f"Already up to date (v{self.cfg.version})."))
            messagebox.showinfo(title, t(f"已經是最新版（v{self.cfg.version}）。", f"You're up to date (v{self.cfg.version})."),
                                parent=self.root)
            return
        up: Update = val
        latest = up.latest if up.latest.lower().startswith("v") else "v" + up.latest
        head = t(f"有新版本：{latest}（目前 v{self.cfg.version}）", f"New version available: {latest} (you have v{self.cfg.version})")
        if up.mode == "git" and up.latest == self.cfg.version:
            head = t(f"GitHub 上有 {up.commits} 個新的修改（目前 v{self.cfg.version}）",
                     f"{up.commits} new change(s) on GitHub (you have v{self.cfg.version})")
        notes = "\n".join("• " + n[:90] for n in up.notes[:8])
        msg = head + ("\n\n" + t("更新內容：", "What's new:") + "\n" + notes if notes else "") + "\n\n" + t(
            "要現在更新嗎？更新完會自動重新開啟，你的設定和紀錄都會保留。",
            "Update now? The app restarts by itself afterwards; your settings and logs are kept.")
        if not messagebox.askyesno(title, msg, parent=self.root):
            self._done()
            return
        if self.is_busy():
            self._done()
            messagebox.showinfo(title, t("輔助器正在執行，請先停止再更新。", "The assistant is running. Stop it first."), parent=self.root)
            return
        self._set_button(t("更新中…", "Updating…"))
        self.log(t(f"下載並安裝 {latest}…", f"Downloading and installing {latest}…"))
        threading.Thread(target=self._bg, args=(lambda: install(self.cfg, up),), daemon=True).start()
        self.root.after(200, self._poll, self._installed)

    def _installed(self, kind, val) -> None:
        from tkinter import messagebox
        t = self.cfg.t
        title = t("檢查更新", "Check for updates")
        if kind == "err":
            self._done()
            self.log(t(f"更新失敗：{val}", f"Update failed: {val}"))
            messagebox.showerror(title, t(f"更新失敗：\n\n{val}\n\n被換掉的舊檔都備份在程式資料夾的 backup 裡。",
                                          f"Update failed:\n\n{val}"), parent=self.root)
            return
        self.log(t("更新完成，重新開啟中…", "Updated; restarting…"))
        messagebox.showinfo(title, t("更新完成！按確定後會自動重新開啟；新版開好後舊版會自動刪除。",
                                       "Update installed! Press OK to restart; the old version is removed once the new one is running."), parent=self.root)
        try:
            restart(val, self.cfg.program_dir)
        except Exception as e:
            self._done()
            messagebox.showerror(title, t(f"更新好了，但自動重開失敗，請自己再開一次：\n{e}",
                                          f"Updated, but couldn't restart automatically. Please start it again:\n{e}"), parent=self.root)
            return
        self.quit_app()

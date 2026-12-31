#!/usr/bin/env python3
"""Read-only diagnostics for t3-code-container (invoked via `check-tools --doctor`)."""

from __future__ import annotations

import argparse
import json
import os
import re
import resource
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

OK, WARN, FAIL, SKIP = "ok", "WARN", "FAIL", "-"
Result = Tuple[str, str]

DEV_SERVER = re.compile(
    r"\b(vite(?!-plus\b)|next dev|next-server|webpack|astro dev|wrangler dev|"
    r"(pnpm|npm|bun|yarn) (run )?dev|http\.server|serve -)(?!\S*\.log\b)"
)


def read_text(path: str, default: str = "") -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default


def run(cmd: List[str], timeout: float = 10) -> Tuple[Optional[int], str, str]:
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as error:
        return None, "", str(error)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        return None, "", f"timed out after {timeout:g}s"


def fmt_bytes(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TiB"


def fs_type(path: str) -> str:
    rc, out, _ = run(["findmnt", "-no", "FSTYPE", "--target", path], timeout=3)
    return out.strip() if rc == 0 and out.strip() else "?"


def browser_cdp_click(executable: str) -> str:
    """Exercise animation frames and a trusted click over Chrome's DevTools pipe."""
    with tempfile.TemporaryDirectory(prefix="t3-doctor-browser-") as profile:
        cmd = [
            executable,
            "--no-sandbox",
            "--disable-gpu",
            "--no-first-run",
            "--disable-background-networking",
            "--use-mock-keychain",
            "--password-store=basic",
            "--remote-debugging-pipe",
            f"--user-data-dir={profile}",
        ]
        launch = ["sh", "-c", 'exec "$@" 3<&0 4>&1 </dev/null >/dev/null', "sh", *cmd]
        with tempfile.TemporaryFile() as log, subprocess.Popen(
            launch,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            start_new_session=True,
        ) as browser:
            deadline = time.monotonic() + 20
            session: Dict[str, str] = {}
            pending = b""
            seq = 0

            def call(method: str, **params) -> dict:
                nonlocal pending, seq
                seq += 1
                msg = {"id": seq, "method": method, "params": params, **session}
                assert browser.stdin and browser.stdout
                browser.stdin.write(json.dumps(msg).encode() + b"\0")
                browser.stdin.flush()
                while True:
                    while b"\0" not in pending:
                        left = deadline - time.monotonic()
                        if left <= 0 or not select.select([browser.stdout], [], [], left)[0]:
                            raise TimeoutError(f"timed out at {method}")
                        chunk = os.read(browser.stdout.fileno(), 65536)
                        if not chunk:
                            raise BrokenPipeError("browser exited")
                        pending += chunk
                    line, _, pending = pending.partition(b"\0")
                    reply = json.loads(line)
                    if reply.get("id") == seq:
                        if "error" in reply:
                            raise RuntimeError(reply["error"]["message"])
                        return reply["result"]

            try:
                target = call("Target.createTarget", url="about:blank")
                session.update(call("Target.attachToTarget", targetId=target["targetId"], flatten=True))
                ready = call(
                    "Runtime.evaluate",
                    awaitPromise=True,
                    expression=(
                        "new Promise(resolve => {"
                        "document.body.innerHTML = '<button style=\"width:120px;height:60px\">Click</button>';"
                        "document.querySelector('button').onclick = e => { if (e.isTrusted) document.title = 'ok'; };"
                        "requestAnimationFrame(() => requestAnimationFrame(() => resolve(true)));"
                        "setTimeout(() => resolve(false), 3000);"
                        "})"
                    ),
                )
                if not ready["result"].get("value"):
                    return "fewer than two animation frames in 3s"
                for event in ("mousePressed", "mouseReleased"):
                    call("Input.dispatchMouseEvent", type=event, x=50, y=30, button="left", clickCount=1)
                title = call("Runtime.evaluate", expression="document.title")["result"].get("value")
                if title != "ok":
                    return f"button click did not register (title={title!r})"
                session.clear()
                call("Browser.close")
                browser.wait(timeout=3)
                return ""
            except BrokenPipeError:
                log.seek(0)
                lines = [l.strip() for l in log.read().decode(errors="replace").splitlines() if l.strip()]
                return lines[-1][:160] if lines else "browser exited"
            except (OSError, RuntimeError, TimeoutError, subprocess.TimeoutExpired) as error:
                return str(error)
            finally:
                if browser.poll() is None:
                    try:
                        os.killpg(browser.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass


def check_browser_cdp() -> Result:
    exe = os.environ.get("CHROMIUM") or "/opt/t3-browser/chrome-headless-shell"
    if not (os.path.isfile(exe) and os.access(exe, os.X_OK)):
        return FAIL, f"headless browser not executable at {exe}"
    error = browser_cdp_click(exe)
    if error:
        return FAIL, f"{exe}: {error}"
    return OK, f"{exe} CDP animation-frame + trusted click passed"


def check_disk() -> Result:
    paths = [Path("/workspace"), Path.home(), Path("/opt/tools"), Path(os.environ.get("T3_SCRATCH_DIR", "/tmp"))]
    seen = set()
    details = []
    highest = 0.0
    for path in paths:
        if not path.is_dir():
            continue
        dev = path.stat().st_dev
        if dev in seen:
            continue
        seen.add(dev)
        usage = shutil.disk_usage(path)
        used = 100.0 - (usage.free / usage.total * 100.0) if usage.total else 0.0
        highest = max(highest, used)
        details.append(f"{path} ({fs_type(str(path))}) {used:.0f}% used, {fmt_bytes(usage.free)} free")
    status = FAIL if highest >= 90 else WARN if highest >= 80 else OK
    return status, "; ".join(details)


def check_scratch() -> Result:
    scratch = Path(os.environ.get("T3_SCRATCH_DIR", "/tmp"))
    if not scratch.is_dir():
        return FAIL, f"missing scratch directory {scratch}"
    fstype = fs_type(str(scratch))
    count = 0
    with os.scandir(scratch) as it:
        for _ in it:
            count += 1
    issues = []
    if fstype == "tmpfs":
        issues.append(f"{scratch} is tmpfs (RAM-backed)")
    if count > 5000:
        issues.append(f"{count} top-level entries in {scratch}")
    if issues:
        return WARN, "; ".join(issues)
    return OK, f"{scratch} ({fstype}), {count} top-level entries"


def check_storage_links() -> Result:
    workspace = Path("/workspace")
    if not workspace.is_dir():
        return SKIP, "/workspace missing"
    ws_dev = workspace.stat().st_dev
    ws_fs = fs_type(str(workspace))
    home = Path.home()
    caches = {
        "uv": Path(os.environ.get("UV_CACHE_DIR", str(home / ".cache/uv"))),
        "pub": Path(os.environ.get("PUB_CACHE", str(home / ".cache/pub"))),
        "pnpm": Path(os.environ.get("PNPM_STORE_DIR", str(home / ".local/share/pnpm/store"))),
    }
    split = []
    for name, path in caches.items():
        probe = path if path.exists() else path.parent
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        if probe.exists() and probe.stat().st_dev != ws_dev:
            split.append(name)
    reflink_note = "reflink-capable" if ws_fs in ("xfs", "btrfs", "zfs") else f"{ws_fs} (hardlinks only)"
    if split:
        return WARN, (
            f"/workspace is {reflink_note}; caches on a separate mount ({', '.join(split)}) "
            "cannot hardlink into /workspace (optional: point caches under /workspace/.cache)"
        )
    return OK, f"/workspace is {reflink_note}; caches share its mount"


def check_memory() -> Result:
    current = read_text("/sys/fs/cgroup/memory.current").strip()
    limit = read_text("/sys/fs/cgroup/memory.max").strip()
    swap_max = read_text("/sys/fs/cgroup/memory.swap.max").strip()
    if not current.isdigit():
        return SKIP, "cgroup v2 memory stats unavailable"
    used = fmt_bytes(int(current))
    cap = "unlimited" if limit == "max" or not limit.isdigit() else fmt_bytes(int(limit))
    if swap_max == "0":
        return OK, f"{used} / {cap} (swap disabled; set T3_MEMSWAP in .env for bounded spike headroom)"
    swap = "unlimited" if swap_max == "max" or not swap_max.isdigit() else fmt_bytes(int(swap_max))
    return OK, f"{used} / {cap} (swap limit {swap})"


def check_watchers() -> Result:
    watches = int(read_text("/proc/sys/fs/inotify/max_user_watches", "0").strip() or 0)
    instances = int(read_text("/proc/sys/fs/inotify/max_user_instances", "0").strip() or 0)
    issues = []
    if watches and watches < 524288:
        issues.append(f"max_user_watches={watches} (< 524288)")
    if instances and instances < 1024:
        issues.append(f"max_user_instances={instances} (< 1024)")
    if issues:
        return WARN, "; ".join(issues) + " (host sysctl)"
    return OK, f"watches={watches}, instances={instances}"


def check_open_files() -> Result:
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft != resource.RLIM_INFINITY and soft < 65536:
        return WARN, f"soft={soft}, hard={hard}"
    return OK, f"soft={soft}, hard={hard}"


def check_ipv4_precedence() -> Result:
    gai = read_text("/etc/gai.conf")
    if re.search(r"^\s*precedence\s+::ffff:0:0/96\s+100\b", gai, re.M):
        return OK, "IPv4 preferred in /etc/gai.conf"
    return WARN, "IPv4 precedence not set in /etc/gai.conf"


def check_terminfo() -> Result:
    missing = [name for name in ("xterm-ghostty", "xterm-kitty") if run(["infocmp", name], timeout=3)[0] != 0]
    if missing:
        return WARN, "missing terminfo: " + ", ".join(missing)
    return OK, "xterm-ghostty and xterm-kitty available"


def check_git_tmp_packs() -> Result:
    root = Path("/workspace")
    if not root.is_dir():
        return SKIP, "/workspace missing"
    count = size = 0
    deadline = time.monotonic() + 5
    for dirpath, dirs, _ in os.walk(root):
        if time.monotonic() > deadline:
            break
        rel_depth = len(Path(dirpath).relative_to(root).parts)
        if ".git" in dirs:
            pack_dir = Path(dirpath, ".git/objects/pack")
            if pack_dir.is_dir():
                for pack in pack_dir.glob("tmp_pack_*"):
                    try:
                        size += pack.stat().st_size
                        count += 1
                    except OSError:
                        continue
        if rel_depth >= 4:
            dirs[:] = []
        else:
            dirs[:] = [d for d in dirs if d != "node_modules" and not d.startswith(".")]
    if size >= 50 * 1024**3:
        return FAIL, f"{count} leftover git tmp_pack files ({fmt_bytes(size)})"
    if size >= 1024**3:
        return WARN, f"{count} leftover git tmp_pack files ({fmt_bytes(size)})"
    return OK, f"{count} leftover git tmp_pack files" if count else "none"


def parse_etime(text: str) -> int:
    days, _, rest = text.strip().rpartition("-")
    parts = [int(p) for p in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return (int(days) if days else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def check_orphans() -> Result:
    rc, out, _ = run(["ps", "-eo", "pid=,ppid=,etime=,args="], timeout=5)
    if rc != 0:
        return WARN, "cannot read process list"
    orphans = []
    for row in out.splitlines():
        parts = row.split(None, 3)
        if len(parts) != 4 or not parts[0].isdigit():
            continue
        _, ppid, etime, args = parts
        if ppid == "1" and DEV_SERVER.search(args) and parse_etime(etime) > 86400:
            if not re.match(r"(\S*/)?(tmux|SCREEN)\b", args):
                orphans.append((parse_etime(etime), args))
    if not orphans:
        return OK, "no orphan dev servers older than 24h"
    oldest = max(age for age, _ in orphans) // 86400
    return WARN, f"{len(orphans)} orphan dev server(s), oldest {oldest}d"


def check_connect_log() -> Result:
    t3_home = Path(os.environ.get("T3CODE_HOME", str(Path.home() / ".t3")))
    log = t3_home / "userdata/logs/boot-service.log"
    if not log.is_file():
        return SKIP, "no boot-service.log yet"
    try:
        with log.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 1048576))
            recent = fh.read().decode("utf-8", errors="replace")
    except OSError as error:
        return WARN, f"cannot read boot-service.log: {error}"
    matches = list(re.finditer(r"T3 Connect is (NOT )?reachable from other devices", recent, re.I))
    if not matches:
        return SKIP, "no T3 Connect reachability entries in recent log"
    last = matches[-1]
    if not last.group(1):
        return OK, "last logged T3 Connect state was reachable"
    dns = " (DNS failure)" if "dns_failed" in recent[last.end() : last.end() + 1024] else ""
    return WARN, f"last logged T3 Connect state was unreachable{dns}"


CHECKS: List[Tuple[str, Callable[[], Result]]] = [
    ("browser.cdp-click", check_browser_cdp),
    ("limits.disk", check_disk),
    ("limits.scratch", check_scratch),
    ("limits.storage-links", check_storage_links),
    ("limits.memory", check_memory),
    ("limits.watchers", check_watchers),
    ("limits.open-files", check_open_files),
    ("network.ipv4-precedence", check_ipv4_precedence),
    ("terminal.terminfo", check_terminfo),
    ("git.tmp-packs", check_git_tmp_packs),
    ("jobs.orphans", check_orphans),
    ("t3.connect-log", check_connect_log),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Container readiness diagnostics.")
    parser.add_argument("--json", action="store_true", help="output JSON")
    args = parser.parse_args()

    results = {}
    failed = False
    for name, fn in CHECKS:
        try:
            status, detail = fn()
        except Exception as error:
            status, detail = FAIL, f"check crashed: {error!r}"
        if status == FAIL:
            failed = True
        results[name] = {"status": status, "detail": detail}

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for name, item in results.items():
            print(f"{name:<24} {item['status']:<4}  {item['detail']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

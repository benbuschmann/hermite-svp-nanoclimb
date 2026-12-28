#!/usr/bin/env python3
from __future__ import annotations
"""Fast 2-second RSS memory guard + high-water logger for Hermite-SVP & Tern.

macOS arm64 rejects RLIMIT_AS/RLIMIT_DATA lowering with EINVAL and ignores RLIMIT_RSS.
This lightweight daemon polls `ps` every 2 seconds (<0.1% CPU) and protects the Mac:

  Tier 1A (ANY agent-spawned child binary under Hermite / nanoclimb / omp-python-runner):
    - Per-process hard cap:    4,096 MB (4 GB) RSS -> SIGKILL
    - Per-dim aggregate cap:   8,192 MB (8 GB) RSS -> SIGKILL largest children
    (Covers Python, C/C++/Rust binaries, Node, Ruby, etc., including PPID=1 orphans.)
  Tier 1B (Non-interactive `omp -p --mode json` nanoclimb leg workers):
    - Per-process hard cap:   12,288 MB (12 GB) RSS -> SIGKILL
  Tier 2 (Any non-whitelisted Python in Tern/omp process tree):
    - Per-process hard cap:   16,384 MB (16 GB) RSS -> SIGKILL
  Tier 3 (Passive forensic high-water monitor — LOG ONLY, NEVER KILLS):
    - Logs ANY process on the Mac crossing 12,288 MB (12 GB) RSS (throttled per PID).

All kills are logged with full forensic detail (pid, ppid, cwd, ancestry, cmdline)
to /private/tmp/colab-keeper/mem_guard.log and mem_guard_kills.jsonl.
"""

import argparse
import datetime
import json
import os
import pathlib
import re
import signal
import subprocess
import time

KEEPER_DIR = pathlib.Path("/private/tmp/colab-keeper")
LOG_FILE = KEEPER_DIR / "mem_guard.log"
KILLS_FILE = KEEPER_DIR / "mem_guard_kills.jsonl"
HIGHWATER_FILE = KEEPER_DIR / "mem_guard_highwater.jsonl"

POLL_INTERVAL_SEC = 2.0
LSOF_INSPECT_MIN_MB = 512.0     # Only call lsof when a candidate process exceeds 512 MB RSS
PER_PROC_LIMIT_MB = 4096.0      # 4 GB per Hermite / nanoclimb child process (any executable)
PER_DIM_LIMIT_MB = 8192.0       # 8 GB combined across all child procs in one dim-N workspace
OMP_WORKER_LIMIT_MB = 12288.0   # 12 GB runaway cap on `omp -p --mode json` leg workers
TERN_GLOBAL_LIMIT_MB = 16384.0  # 16 GB circuit breaker for any non-whitelisted Python in Tern
HIGH_WATER_LOG_MB = 12288.0     # 12 GB passive log-only tracker for ANY process on the Mac
HIGH_WATER_THROTTLE_SEC = 300.0

WHITELIST_SUBSTRINGS = (
    "mem_guard.py",
    "colab_keeper.py",
    "queue_runner.py",
    "yukon_lab_server.py",
    "watch_new_challenges.py",
    "hermes-agent",
    "hermes_cli",
    "coppice_bench",
)

ORCHESTRATOR_EXEMPT_SUBSTRINGS = (
    "target/release/nanoclimb",
    "sandbox-exec",
    "nanocode-omp-shim.py",
    "__omp_worker_shell_process",
    "/applications/tern.app/",
)

HERMITE_MARKERS = (
    "/hermite-nc/",
    "/hermite-ar/",
    "nanoclimb",
    "nanocode-omp-shim",
    "omp-python-runner",
    "nc-dim-",
)

TERN_MARKERS = (
    "application support/tern",
    "/tern.app/",
    "/omp/bin/omp",
    "__omp_worker_shell_process",
    "omp-python-runner",
    "sandbox-nanoclimb",
)

DIM_RE = re.compile(r"/hermite-(?:nc|ar)/(dim-\d+)\b")
PYTHON_CMD_RE = re.compile(r"(^|[\s/])python(\d+(\.\d+)*)?(\s|$)", re.I)

# pid -> (last_log_ts, last_2gb_bucket)
_HIGH_WATER_SEEN: dict[int, tuple[float, int]] = {}


def log(msg: str) -> None:
    KEEPER_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    line = f"{ts} [mem-guard] {msg}"
    print(line, flush=True)
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def notify_macos(title: str, message: str) -> None:
    safe_t = title.replace("\\", "\\\\").replace('"', '\\"')
    safe_m = message.replace("\\", "\\\\").replace('"', '\\"')
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{safe_m}" with title "{safe_t}" sound name "Basso"'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except Exception:
        pass


def read_process_table() -> dict[int, dict]:
    """Return pid -> {pid, ppid, rss_mb, pcpu, cmd} from a single ps call."""
    r = subprocess.run(
        ["ps", "-eo", "pid=,ppid=,rss=,pcpu=,command="],
        capture_output=True,
        text=True,
        timeout=8,
    )
    table: dict[int, dict] = {}
    for line in (r.stdout or "").splitlines():
        parts = line.strip().split(None, 4)
        if len(parts) < 5:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            rss_kb = int(parts[2])
            pcpu = float(parts[3])
            cmd = parts[4]
        except ValueError:
            continue
        table[pid] = {
            "pid": pid,
            "ppid": ppid,
            "rss_mb": rss_kb / 1024.0,
            "pcpu": pcpu,
            "cmd": cmd,
        }
    return table


def get_cwd(pid: int) -> str:
    try:
        r = subprocess.run(
            ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
            capture_output=True,
            text=True,
            timeout=4,
        )
        for line in (r.stdout or "").splitlines():
            if line.startswith("n"):
                return line[1:]
    except Exception:
        pass
    return ""


def get_ancestry(pid: int, table: dict[int, dict], max_depth: int = 20) -> list[dict]:
    chain: list[dict] = []
    cur = pid
    seen: set[int] = set()
    for _ in range(max_depth):
        info = table.get(cur)
        if not info or cur in seen:
            break
        seen.add(cur)
        chain.append(info)
        nxt = info["ppid"]
        if nxt <= 1 or nxt == cur:
            break
        cur = nxt
    return chain


def is_whitelisted(cmd: str) -> bool:
    low = cmd.lower()
    return any(w in low for w in WHITELIST_SUBSTRINGS)


def is_orchestrator_exempt(cmd: str) -> bool:
    low = cmd.lower()
    return any(e in low for e in ORCHESTRATOR_EXEMPT_SUBSTRINGS)


def is_omp_json_worker(cmd: str) -> bool:
    low = cmd.lower()
    return ("/omp/bin/omp" in low or "/omp/versions/" in low) and " -p " in low and "--mode json" in low


def is_interactive_omp(cmd: str) -> bool:
    low = cmd.lower()
    if is_omp_json_worker(cmd):
        return False
    head = low.strip().split(None, 1)[0] if low.strip() else ""
    return os.path.basename(head) == "omp" or "/omp/bin/omp" in low


def is_python_proc(cmd: str) -> bool:
    head = cmd.strip().split(None, 1)[0] if cmd.strip() else ""
    base = os.path.basename(head).lower()
    if base.startswith("python"):
        return True
    return bool(PYTHON_CMD_RE.search(cmd[:160]))


def is_mac_system_app(cmd: str) -> bool:
    low = cmd.lower()
    return low.startswith(("/system/", "/usr/libexec/", "/usr/sbin/", "/sbin/", "/library/apple/", "/library/backblaze"))


def classify_process(
    info: dict,
    table: dict[int, dict],
    extra_match: str | None = None,
) -> tuple[str | None, str | None, str, list[str]]:
    """Return (tier, dim_group, cwd, ancestry_summary).
    tier is 'hermite_child' | 'omp_worker' | 'tern_python' | None.
    """
    cmd = info["cmd"]
    if extra_match and extra_match in cmd:
        return "hermite_child", "test-match", get_cwd(info["pid"]), [f"{info['pid']}:{cmd[:80]}"]

    if is_omp_json_worker(cmd):
        chain = get_ancestry(info["pid"], table)
        anc_cmds = [c["cmd"] for c in chain]
        anc_summary = [f"{c['pid']}:{c['cmd'][:90]}" for c in chain[:6]]
        dim_group = None
        for text in anc_cmds:
            m = DIM_RE.search(text)
            if m:
                dim_group = m.group(1)
                break
        return "omp_worker", dim_group, "", anc_summary

    if is_orchestrator_exempt(cmd) or is_interactive_omp(cmd) or is_mac_system_app(cmd):
        return None, None, "", []

    chain = get_ancestry(info["pid"], table)
    anc_cmds = [c["cmd"] for c in chain]
    anc_summary = [f"{c['pid']}:{c['cmd'][:90]}" for c in chain[:6]]
    combined_low = "\n".join(anc_cmds).lower()

    # Fast check before calling lsof: only call lsof if it's Python, or already looks Hermite/Tern-related
    looks_related = any(m in combined_low for m in HERMITE_MARKERS) or any(m in combined_low for m in TERN_MARKERS)
    is_py = is_python_proc(cmd)
    if not looks_related and not is_py:
        return None, None, "", anc_summary

    cwd = get_cwd(info["pid"])
    cwd_low = cwd.lower()

    # Tier 1A: ANY child executable spawned inside Hermite / nanoclimb / omp-python-runner
    is_hermite = any(m in combined_low or m in cwd_low for m in HERMITE_MARKERS)
    dim_group = None
    for text in (cwd, cmd, "\n".join(anc_cmds)):
        m = DIM_RE.search(text)
        if m:
            dim_group = m.group(1)
            is_hermite = True
            break
    if is_hermite:
        return "hermite_child", dim_group, cwd, anc_summary

    # Tier 2: Any other non-whitelisted Python inside Tern/omp
    if is_py and any(m in combined_low for m in TERN_MARKERS):
        return "tern_python", None, cwd, anc_summary

    return None, None, cwd, anc_summary


def record_and_kill(
    info: dict,
    reason: str,
    tier: str,
    dim_group: str | None,
    cwd: str,
    ancestry: list[str],
    dry_run: bool = False,
) -> None:
    pid = info["pid"]
    rss_mb = info["rss_mb"]
    rec = {
        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "dry_run": dry_run,
        "reason": reason,
        "tier": tier,
        "dim_group": dim_group,
        "pid": pid,
        "ppid": info["ppid"],
        "rss_mb": round(rss_mb, 1),
        "pcpu": info["pcpu"],
        "cwd": cwd,
        "cmd": info["cmd"][:1000],
        "ancestry": ancestry,
    }
    action = "DRY-RUN WOULD KILL" if dry_run else "SIGKILL"
    log(
        f"{action} pid={pid} rss={rss_mb:.1f}MB cpu={info['pcpu']:.1f}% "
        f"tier={tier} dim={dim_group or '-'} reason={reason} cwd={cwd or '-'} cmd={info['cmd'][:180]}"
    )
    try:
        KEEPER_DIR.mkdir(parents=True, exist_ok=True)
        with KILLS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass

    if not dry_run:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError as e:
            log(f"permission error killing pid={pid}: {e}")
        notify_macos(
            "Mac Memory Guard Triggered",
            f"Killed pid {pid} at {rss_mb/1024:.1f} GB ({dim_group or tier}: {reason})",
        )


def log_high_water(info: dict, table: dict[int, dict]) -> None:
    """Log-only forensic tracker for ANY Mac process exceeding HIGH_WATER_LOG_MB."""
    pid = info["pid"]
    rss_mb = info["rss_mb"]
    now = time.time()
    bucket = int(rss_mb // 2048)  # log immediately on each +2 GB climb, or every 5 min
    prev = _HIGH_WATER_SEEN.get(pid)
    if prev is not None:
        last_ts, last_bucket = prev
        if bucket <= last_bucket and (now - last_ts) < HIGH_WATER_THROTTLE_SEC:
            return
    _HIGH_WATER_SEEN[pid] = (now, bucket)
    chain = get_ancestry(pid, table)
    anc = [f"{c['pid']}:{c['cmd'][:80]}" for c in chain[:4]]
    log(f"HIGH_WATER (log-only) pid={pid} rss={rss_mb:.1f}MB cpu={info['pcpu']:.1f}% cmd={info['cmd'][:180]}")
    try:
        KEEPER_DIR.mkdir(parents=True, exist_ok=True)
        with HIGHWATER_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "pid": pid,
                "ppid": info["ppid"],
                "rss_mb": round(rss_mb, 1),
                "pcpu": info["pcpu"],
                "cmd": info["cmd"][:600],
                "ancestry": anc,
            }) + "\n")
    except Exception:
        pass


def scan_once(
    per_proc_mb: float = PER_PROC_LIMIT_MB,
    per_dim_mb: float = PER_DIM_LIMIT_MB,
    omp_worker_mb: float = OMP_WORKER_LIMIT_MB,
    tern_global_mb: float = TERN_GLOBAL_LIMIT_MB,
    high_water_mb: float = HIGH_WATER_LOG_MB,
    dry_run: bool = False,
    extra_match: str | None = None,
) -> int:
    table = read_process_table()
    my_pid = os.getpid()
    kills = 0
    inspect_floor = min(LSOF_INSPECT_MIN_MB, per_proc_mb * 0.5)

    # Clean stale entries from high-water cache
    for old_pid in list(_HIGH_WATER_SEEN):
        if old_pid not in table:
            _HIGH_WATER_SEEN.pop(old_pid, None)

    dim_buckets: dict[str, list[tuple[dict, str, list[str]]]] = {}

    for pid, info in table.items():
        if pid == my_pid:
            continue
        rss_mb = info["rss_mb"]

        # Tier 3: passive log-only high-water check for ANY process on the Mac
        if rss_mb >= high_water_mb:
            log_high_water(info, table)

        if rss_mb < inspect_floor:
            continue
        cmd = info["cmd"]
        if is_whitelisted(cmd):
            continue

        tier, dim_group, cwd, ancestry = classify_process(info, table, extra_match=extra_match)
        if tier is None:
            continue

        if tier == "hermite_child" and rss_mb >= per_proc_mb:
            record_and_kill(
                info,
                reason=f"hermite_child_rss>={per_proc_mb:.0f}MB",
                tier=tier,
                dim_group=dim_group,
                cwd=cwd,
                ancestry=ancestry,
                dry_run=dry_run,
            )
            kills += 1
            continue

        if tier == "omp_worker" and rss_mb >= omp_worker_mb:
            record_and_kill(
                info,
                reason=f"omp_worker_rss>={omp_worker_mb:.0f}MB",
                tier=tier,
                dim_group=dim_group,
                cwd=cwd,
                ancestry=ancestry,
                dry_run=dry_run,
            )
            kills += 1
            continue

        if tier == "tern_python" and rss_mb >= tern_global_mb:
            record_and_kill(
                info,
                reason=f"tern_python_rss>={tern_global_mb:.0f}MB",
                tier=tier,
                dim_group=None,
                cwd=cwd,
                ancestry=ancestry,
                dry_run=dry_run,
            )
            kills += 1
            continue

        if tier == "hermite_child" and dim_group:
            dim_buckets.setdefault(dim_group, []).append((info, cwd, ancestry))

    # Per-dim aggregate cap (catches multiprocessing / multi-child fan-outs)
    for dim_group, members in dim_buckets.items():
        total_mb = sum(m[0]["rss_mb"] for m in members)
        if total_mb < per_dim_mb:
            continue
        members.sort(key=lambda m: m[0]["rss_mb"], reverse=True)
        running_mb = total_mb
        for info, cwd, ancestry in members:
            if running_mb < per_dim_mb:
                break
            record_and_kill(
                info,
                reason=f"dim_aggregate_rss={total_mb:.0f}MB>={per_dim_mb:.0f}MB",
                tier="hermite_child",
                dim_group=dim_group,
                cwd=cwd,
                ancestry=ancestry,
                dry_run=dry_run,
            )
            running_mb -= info["rss_mb"]
            kills += 1

    return kills


def main() -> int:
    ap = argparse.ArgumentParser(description="2-second RSS memory guard + high-water logger.")
    ap.add_argument("--interval", type=float, default=POLL_INTERVAL_SEC)
    ap.add_argument("--per-proc-mb", type=float, default=PER_PROC_LIMIT_MB)
    ap.add_argument("--per-dim-mb", type=float, default=PER_DIM_LIMIT_MB)
    ap.add_argument("--omp-worker-mb", type=float, default=OMP_WORKER_LIMIT_MB)
    ap.add_argument("--tern-global-mb", type=float, default=TERN_GLOBAL_LIMIT_MB)
    ap.add_argument("--high-water-mb", type=float, default=HIGH_WATER_LOG_MB)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--extra-match", default=None, help="Testing hook: match cmd substring as tier=hermite_child")
    args = ap.parse_args()

    if args.once:
        scan_once(
            per_proc_mb=args.per_proc_mb,
            per_dim_mb=args.per_dim_mb,
            omp_worker_mb=args.omp_worker_mb,
            tern_global_mb=args.tern_global_mb,
            high_water_mb=args.high_water_mb,
            dry_run=args.dry_run,
            extra_match=args.extra_match,
        )
        return 0

    log(
        f"mem-guard starting (interval={args.interval:.1f}s, "
        f"hermite_child={args.per_proc_mb:.0f}MB, hermite_dim={args.per_dim_mb:.0f}MB, "
        f"omp_worker={args.omp_worker_mb:.0f}MB, tern_python={args.tern_global_mb:.0f}MB, "
        f"high_water_log={args.high_water_mb:.0f}MB)"
    )
    while True:
        try:
            scan_once(
                per_proc_mb=args.per_proc_mb,
                per_dim_mb=args.per_dim_mb,
                omp_worker_mb=args.omp_worker_mb,
                tern_global_mb=args.tern_global_mb,
                high_water_mb=args.high_water_mb,
                dry_run=args.dry_run,
                extra_match=args.extra_match,
            )
        except Exception as e:
            log(f"scan error: {e}")
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())

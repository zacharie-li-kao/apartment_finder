#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One watch cycle: scan every source, rebuild docs/index.html, report what changed."""
import json, os, subprocess, sys, time
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
JST = timezone(timedelta(hours=9))
PY = sys.executable
ENV = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def snapshot():
    p = os.path.join(HERE, "rent_db.json")
    if not os.path.exists(p):
        return {}
    return {k: v.get("gone", False)
            for k, v in json.load(open(p, encoding="utf-8")).items()}


LOCK = os.path.join(HERE, ".cycle.lock")
MAX_CYCLE_MIN = 120     # a first cycle fetches every listing page


def _holder_alive():
    """A cycle killed mid-run (Ctrl-C, reboot, laptop lid) leaves its lock
    behind.  Waiting an hour to clear it would skip a scan for no reason."""
    try:
        pid = int(open(LOCK, encoding="utf-8").read().strip())
    except (ValueError, OSError):
        return False
    if os.name != "nt":  # no tasklist on Linux (the cloud routine)
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                         capture_output=True, text=True).stdout
    return str(pid) in out


def acquire():
    """Two schedulers now drive this (the Windows task and an in-session loop).
    Without a lock they can interleave writes to db.json and lose listings."""
    try:
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        age = (time.time() - os.path.getmtime(LOCK)) / 60
        # Stale if the holder is gone, or simply too old to be real: a cycle
        # runs ~19 min, and pid checks cannot be trusted (pids get reused, and
        # tasklist has reported dead pids as live).  The age ceiling is the
        # backstop that guarantees the loop always recovers on its own.
        if age > MAX_CYCLE_MIN or not _holder_alive():
            print(f"clearing stale lock ({age:.0f} min old)")
            os.unlink(LOCK)
            return acquire()
        print(f"another cycle has been running for {age:.0f} min — skipping")
        return False
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    return True


def main():
    if not acquire():
        return
    try:
        run()
    finally:
        try:
            os.unlink(LOCK)
        except OSError:
            pass


def run():
    before = snapshot()
    failed, incomplete = [], []
    for script in ("scan_rent.py", "build_rent.py"):
        r = subprocess.run([PY, "-u", os.path.join(HERE, script)], cwd=HERE, env=ENV,
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        out = (r.stdout or "") + (r.stderr or "")
        print(out, end="")
        with open(os.path.join(HERE, "watch_run.log"), "a", encoding="utf-8") as f:
            f.write(out)
        incomplete += [ln.split()[0] for ln in out.splitlines() if "INCOMPLETE" in ln]
        if r.returncode:
            failed.append(script)
            break

    db = json.load(open(os.path.join(HERE, "rent_db.json"), encoding="utf-8"))
    new = [v for k, v in db.items()
           if k not in before and not v.get("gone") and v.get("verdict") != "reject"]
    gone = [v for k, v in db.items() if v.get("gone") and k in before and not before[k]]

    now = datetime.now(JST).strftime("%Y-%m-%d %H:%M")
    lines = [("!! FAILED: " + ", ".join(failed) + " " if failed else "") +
             f"[{now} JST] {len(db)} tracked, {sum(not v.get('gone') for v in db.values())} live, "
             f"+{len(new)} new, {len(gone)} delisted, {len(incomplete)} incomplete fetches"]
    for v in sorted(new, key=lambda x: -x.get("score", 0))[:15]:
        lines.append(f"  NEW {v['score']} {v['ward']} {v['name'][:26]} \u00a5{v['total']} "
                     f"{v['area']}m2 {v['layout']} {v['url']}")

    report = "\n".join(lines)
    print(report)
    with open(os.path.join(HERE, "watch.log"), "a", encoding="utf-8") as f:
        f.write(report + "\n")


if __name__ == "__main__":
    main()

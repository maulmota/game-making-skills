#!/usr/bin/env python3
"""Start background Blender cautiously. Standard library only.

    python run_blender.py [--blender PATH] [--threads 1] [--min-free-gib 6.5]
                          [--wait SECONDS] [--blend FILE.blend] SCRIPT.py [-- script args]

Refuses to start (exit 3) unless more than --min-free-gib of physical memory
is available. Always uses --background --factory-startup --disable-autoexec
and --python-exit-code 17, with 1 or 2 threads. Nothing is rendered, so no
GPU context is requested.
"""
from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def available_gib():
    if sys.platform == "win32":
        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return None
        return m.ullAvailPhys / 2 ** 30
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 2 ** 20
    except OSError:
        pass
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, check=True).stdout
            page = 4096
            free = 0
            for line in out.splitlines():
                if "page size of" in line:
                    page = int(line.split("page size of")[1].split()[0])
                for key in ("Pages free", "Pages inactive", "Pages speculative"):
                    if line.startswith(key):
                        free += int(line.split(":")[1].strip().rstrip("."))
            return free * page / 2 ** 30
        except (OSError, ValueError, subprocess.CalledProcessError):
            return None
    return None


def find_blender(explicit=None):
    for c in (explicit, os.environ.get("BLENDER")):
        if c and Path(c).is_file():
            return c
    w = shutil.which("blender")
    if w:
        return w
    roots = [Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Blender Foundation",
             Path("/Applications/Blender.app/Contents/MacOS")]
    for r in roots:
        if r.is_dir():
            hits = sorted(r.glob("**/blender.exe")) + sorted(r.glob("Blender"))
            if hits:
                return str(hits[-1])
    return None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    rest = []
    if "--" in argv:
        i = argv.index("--")
        argv, rest = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("script")
    ap.add_argument("--blender")
    ap.add_argument("--blend", help="open this .blend first (autoexec stays disabled)")
    ap.add_argument("--threads", type=int, default=1, choices=(1, 2))
    ap.add_argument("--min-free-gib", type=float, default=6.5)
    ap.add_argument("--timeout", type=float, default=1800)
    ap.add_argument("--wait", type=float, default=0.0,
                    help="seconds to keep re-checking memory before giving up (default 0)")
    a = ap.parse_args(argv)
    free = available_gib()
    deadline = time.monotonic() + a.wait
    while free is not None and free <= a.min_free_gib and time.monotonic() < deadline:
        time.sleep(10)
        free = available_gib()
    if free is None:
        print("run_blender: cannot measure available memory; refusing to start", file=sys.stderr)
        return 3
    if free <= a.min_free_gib:
        print(f"run_blender: {free:.2f} GiB available <= {a.min_free_gib} GiB; not starting Blender",
              file=sys.stderr)
        return 3
    exe = find_blender(a.blender)
    if not exe:
        print("run_blender: Blender not found; pass --blender or set BLENDER", file=sys.stderr)
        return 4
    cmd = [exe, "--background", "--factory-startup", "--disable-autoexec",
           "--threads", str(a.threads), "--python-exit-code", "17"]
    if a.blend:
        cmd.append(a.blend)
    cmd += ["--python", a.script, "--"] + rest
    print(f"run_blender: {free:.2f} GiB available; {' '.join(cmd)}", flush=True)
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    try:
        return subprocess.run(cmd, env=env, timeout=a.timeout).returncode
    except subprocess.TimeoutExpired:
        print("run_blender: timed out", file=sys.stderr)
        return 5


if __name__ == "__main__":
    sys.exit(main())

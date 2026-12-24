#!/usr/bin/env python3
"""Start Blender in the background only when enough physical memory is free.

    python run_blender.py [--blender PATH] [--min-free-gib 6.5] [--threads 2]
                          [--timeout S] -- BLENDER_ARGS...

Adds --background --factory-startup --disable-autoexec --python-exit-code 17
and -t THREADS in front of BLENDER_ARGS. The Blender executable comes from
--blender, the BLENDER environment variable, or PATH. Exit code is Blender's,
or 75 when the memory gate refuses to start it. Standard library only.
"""
import argparse
import ctypes
import os
import shutil
import subprocess
import sys
import time


def free_physical_gib():
    """Available physical memory in GiB, or None when it cannot be read."""
    if sys.platform == "win32":
        class MemStat(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MemStat()
        m.dwLength = ctypes.sizeof(MemStat)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return m.ullAvailPhys / 2 ** 30
        return None
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 2 ** 20
    except OSError:
        pass
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
            page = 4096
            for line in out.splitlines():
                if "page size of" in line:
                    page = int(line.split("page size of")[1].split()[0])
            pages = 0
            for key in ("Pages free", "Pages inactive", "Pages speculative"):
                for line in out.splitlines():
                    if line.startswith(key):
                        pages += int(line.split(":")[1].strip().rstrip("."))
            return pages * page / 2 ** 30
        except (OSError, ValueError):
            pass
    return None


def find_blender(explicit=None):
    for cand in (explicit, os.environ.get("BLENDER"), shutil.which("blender")):
        if cand and os.path.exists(cand):
            return cand
    raise SystemExit("Blender not found: pass --blender or set BLENDER")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--" in argv:
        i = argv.index("--")
        own, rest = argv[:i], argv[i + 1:]
    else:
        own, rest = argv, []
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--blender")
    ap.add_argument("--min-free-gib", type=float, default=6.5)
    ap.add_argument("--threads", type=int, default=2)
    ap.add_argument("--timeout", type=float, default=1800)
    ap.add_argument("--wait", type=float, default=0, help="seconds to wait for memory before giving up")
    a = ap.parse_args(own)
    deadline = time.time() + a.wait
    while True:
        free = free_physical_gib()
        if free is None or free >= a.min_free_gib:
            break
        if time.time() >= deadline:
            print(f"memory gate: {free:.2f} GiB free < {a.min_free_gib} GiB; Blender not started", file=sys.stderr)
            return 75
        time.sleep(5)
    if free is None:
        print("memory gate: free memory unknown on this platform; starting anyway", file=sys.stderr)
    env = dict(os.environ)
    for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        env[k] = str(a.threads)
    cmd = [find_blender(a.blender), "--background", "--factory-startup", "--disable-autoexec",
           "--python-exit-code", "17", "-t", str(a.threads)] + rest
    print(f"memory gate: {free if free is None else round(free, 2)} GiB free; starting Blender", file=sys.stderr)
    try:
        return subprocess.run(cmd, env=env, timeout=a.timeout).returncode
    except subprocess.TimeoutExpired:
        print("Blender timed out", file=sys.stderr)
        return 124


if __name__ == "__main__":
    sys.exit(main())

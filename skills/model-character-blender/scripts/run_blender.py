#!/usr/bin/env python3
"""Start one cautious background Blender process. Standard library only.

    python run_blender.py [--blender PATH] [--min-free-gib 1.5] [--blend FILE.blend] SCRIPT.py [-- args]

Refuses (exit 3) unless more than --min-free-gib of physical memory is free.
Always passes --background --factory-startup --disable-autoexec -t 2
--python-exit-code 17 and returns Blender's exit code.
"""
import argparse
import ctypes
import os
import shutil
import subprocess
import sys

DEFAULT_BLENDER = "/Applications/Blender.app/Contents/MacOS/Blender" if sys.platform == "darwin" else None


def free_gib():
    if sys.platform == "win32":
        class MS(ctypes.Structure):
            _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong)] + \
                       [(n, ctypes.c_ulonglong) for n in ("tp", "ap", "tf", "af", "tv", "av", "ax")]
        m = MS()
        m.len = ctypes.sizeof(MS)
        return m.ap / 2 ** 30 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)) else None
    if sys.platform == "darwin":
        try:
            import re
            pages = subprocess.check_output(["/usr/bin/vm_stat"], text=True)
            size = int(re.search(r"page size of (\d+) bytes", pages).group(1))
            free = sum(int(re.search("Pages " + label + r":\s*(\d+)", pages).group(1))
                       for label in ("free", "inactive"))
            return size * free / 2 ** 30
        except (OSError, subprocess.CalledProcessError, AttributeError, ValueError):
            return None
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 2 ** 20
    except OSError:
        return None
    return None


def find_blender(explicit=None):
    for c in (explicit, os.environ.get("BLENDER"), shutil.which("blender"), DEFAULT_BLENDER):
        if c and os.path.isfile(c):
            return c
    return None


def run(script, args=(), blend=None, blender=None, min_free_gib=1.5, timeout=1800, log=None):
    free = free_gib()
    if free is None or free <= min_free_gib:
        print(f"run_blender: {free} GiB free <= {min_free_gib}; not starting", file=sys.stderr)
        return 3
    exe = find_blender(blender)
    if not exe:
        print("run_blender: Blender not found; pass --blender or set BLENDER", file=sys.stderr)
        return 4
    cmd = [exe, "--background", "--factory-startup", "--disable-autoexec", "-t", "2",
           "--python-exit-code", "17"] + ([blend] if blend else []) + ["--python", script, "--", *args]
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    try:
        p = subprocess.run(cmd, env=env, timeout=timeout, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        print("run_blender: timed out", file=sys.stderr)
        return 5
    text = "$ " + " ".join(cmd) + "\n" + p.stdout + p.stderr
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(text + f"\n[exit {p.returncode}]\n\n")
    else:
        print(text)
    return p.returncode


def main():
    argv = sys.argv[1:]
    rest = argv[argv.index("--") + 1:] if "--" in argv else []
    argv = argv[:argv.index("--")] if "--" in argv else argv
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("script")
    ap.add_argument("--blender")
    ap.add_argument("--blend")
    ap.add_argument("--min-free-gib", type=float, default=1.5)
    ap.add_argument("--timeout", type=float, default=1800)
    a = ap.parse_args(argv)
    return run(a.script, rest, a.blend, a.blender, a.min_free_gib, a.timeout)


if __name__ == "__main__":
    sys.exit(main())

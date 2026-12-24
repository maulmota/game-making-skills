#!/usr/bin/env python3
"""Start one background Blender process for head-start, after a free-memory check.

    python run_blender.py --blender PATH [--min-free-gib 5.5] [--threads 2] [--blend FILE] \
        [--timeout SECONDS] -- build SPEC.json --out NEW_DIR
    python run_blender.py --blender PATH --blend NEW_DIR/head.blend -- verify NEW_DIR

PATH may also come from the BLENDER environment variable. Always uses
--background --factory-startup --disable-autoexec --python-exit-code 17.
Returns Blender's own exit code (17 = uncaught Python error, 1 = refusal).
"""
import argparse
import ctypes
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "blender_head_start.py"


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


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    rest = argv[argv.index("--") + 1:] if "--" in argv else []
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--blender", default=os.environ.get("BLENDER"))
    ap.add_argument("--min-free-gib", type=float, default=5.5)
    ap.add_argument("--threads", type=int, default=2, choices=(1, 2))
    ap.add_argument("--blend")
    ap.add_argument("--timeout", type=float)
    a = ap.parse_args(argv[:argv.index("--")] if "--" in argv else argv)
    if not a.blender or not Path(a.blender).is_file():
        print("REFUSED: give --blender PATH or set BLENDER", file=sys.stderr)
        return 2
    if not rest:
        print("REFUSED: nothing after --", file=sys.stderr)
        return 2
    gib = free_gib()
    if a.min_free_gib > 0 and (gib is None or gib < a.min_free_gib):
        print(f"REFUSED: free physical memory {gib if gib is None else round(gib, 2)} GiB < {a.min_free_gib}",
              file=sys.stderr)
        return 3
    cmd = [a.blender, "--background", "--factory-startup", "--disable-autoexec", "-t", str(a.threads),
           "--python-exit-code", "17"]
    if a.blend:
        cmd.append(a.blend)
    cmd += ["--python", str(SCRIPT), "--"] + rest
    available = f"{gib:.2f} GiB" if gib is not None else "unknown"
    print(f"available {available}. Running", " ".join(cmd), flush=True)
    try:
        return subprocess.run(cmd, timeout=a.timeout).returncode
    except subprocess.TimeoutExpired:
        print("FAILED: Blender timed out", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())

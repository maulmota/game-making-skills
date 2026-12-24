"""Launch the synthetic self-test in one background Blender process, after a free-memory check.

  python tests/run_tests.py --blender PATH/TO/blender --work NEW_DIR [--min-free-gib 6.5]

The Blender path may also come from the BLENDER environment variable. Exit code is Blender's.
"""
import argparse
import ctypes
import os
from pathlib import Path
import subprocess
import sys

FLAGS = ["-b", "--factory-startup", "--disable-autoexec", "-t", "2", "--python-exit-code", "17"]


def free_gib():
    """Available physical memory, or None where this check is not implemented."""
    if sys.platform == "win32":
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (n, ctypes.c_ulonglong) for n in ("total", "avail", "tpage", "apage", "tvirt", "avirt", "ext")]
        s = Status()
        s.length = ctypes.sizeof(Status)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s))
        return s.avail / 2**30
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 2**20
    except OSError:
        return None
    return None


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--blender", default=os.environ.get("BLENDER"))
    p.add_argument("--work", required=True, type=Path)
    p.add_argument("--min-free-gib", type=float, default=6.5)
    a = p.parse_args()
    if not a.blender or not Path(a.blender).is_file():
        sys.exit("Give --blender or set BLENDER to the Blender executable")
    if a.work.exists():
        sys.exit("--work must be a new folder")
    free = free_gib()
    if free is None:
        print("Free memory unknown on this platform; continuing", flush=True)
    elif free < a.min_free_gib:
        sys.exit(f"Only {free:.1f} GiB free, need {a.min_free_gib} GiB. Close other work and retry")
    else:
        print(f"{free:.1f} GiB free", flush=True)
    test = Path(__file__).resolve().parent / "selftest_blender.py"
    cmd = [a.blender, *FLAGS, "--python", str(test), "--", "--work", str(a.work.resolve())]
    sys.exit(subprocess.run(cmd).returncode)


if __name__ == "__main__":
    main()

"""Launch Blender in background with fixed flags, gated on available RAM."""
import os, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ramgate import available_bytes

MIN_FREE = 4 * 1024**3
EXIT_CODE = 17
FLAGS = ["-b", "-t", "1", "--factory-startup", "--disable-autoexec", "--python-exit-code", str(EXIT_CODE)]

def blender_exe():
    exe = os.environ.get("BLENDER")
    if not exe or not Path(exe).is_file():
        raise SystemExit("Set BLENDER to the Blender 5.3 executable")
    return exe

def run(blend, script, args=(), log=None):
    free = available_bytes()
    deadline = time.monotonic() + float(os.environ.get("RAM_WAIT_S", "120"))
    while free < MIN_FREE:  # wait briefly for memory, never launch below the gate
        if time.monotonic() > deadline:
            raise SystemExit(f"RAM gate: {free/1024**3:.2f} GiB available, need 4 GiB")
        time.sleep(5)
        free = available_bytes()
    cmd = [blender_exe(), *FLAGS]
    if blend:
        cmd.append(str(blend))
    cmd += ["--python", str(script), "--", *map(str, args)]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    out = p.stdout + p.stderr
    if log:
        Path(log).write_text(out, encoding="utf-8")
    return p.returncode, out, free

if __name__ == "__main__":
    code, out, free = run(sys.argv[1] or None, sys.argv[2], sys.argv[3:])
    print(f"[gate {free/1024**3:.2f} GiB] exit {code}")
    print(out[-6000:])

"""Gate a launch on available physical memory (Windows, Linux, macOS)."""
import ctypes, os, sys

def available_bytes():
    if sys.platform == "win32":
        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS(); m.dwLength = ctypes.sizeof(MS)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            raise OSError("GlobalMemoryStatusEx failed")
        return m.ullAvailPhys
    if os.path.exists("/proc/meminfo"):
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    if sys.platform == "darwin":
        import re
        import subprocess
        report = subprocess.run(["vm_stat"], capture_output=True, text=True, check=True).stdout
        size = re.search(r"page size of (\d+) bytes", report)
        pages = re.findall(r"^Pages (?:free|inactive|speculative):\s*(\d+)", report, flags=re.M)
        if size and pages:
            return int(size[1]) * sum(map(int, pages))
    raise OSError("Cannot measure available physical memory on this platform")

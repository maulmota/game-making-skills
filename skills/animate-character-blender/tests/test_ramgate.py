"""Check the macOS memory parser on two page sizes. No OS queries during the tests."""
from unittest.mock import patch
from types import SimpleNamespace
from ramgate import available_bytes

for size in (4096,16384):
    example = f"""Mach Virtual Memory Statistics: (page size of {size} bytes)
Pages free:      37.
Pages active:  1513.
Pages inactive:    271.
Pages speculative:  4.
"""
    with patch('sys.platform','darwin'),patch('os.path.exists',return_value=False),patch('subprocess.run',return_value=SimpleNamespace(stdout=example)):
        assert available_bytes()==312*size
print('PASS 2 simulated vm_stat page sizes')

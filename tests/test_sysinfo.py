from memsweep import sysinfo


def test_to_mb_units():
    assert sysinfo._to_mb("3360M") == 3360.0
    assert sysinfo._to_mb("7.00G") == 7168.0
    assert sysinfo._to_mb("512K") == 0.5
    assert sysinfo._to_mb("garbage") == 0.0


def test_parse_physmem():
    line = "PhysMem: 7544M used (1981M wired, 3360M compressor), 90M unused."
    r = sysinfo.parse_physmem(line)
    assert r["used_mb"] == 7544.0
    assert r["wired_mb"] == 1981.0
    assert r["compressor_mb"] == 3360.0
    assert r["unused_mb"] == 90.0
    assert r["total_mb"] == 7634.0
    assert 98.0 < r["percent"] < 99.5


def test_parse_swap():
    line = "total = 7168.00M  used = 6458.06M  free = 709.94M  (encrypted)"
    r = sysinfo.parse_swap(line)
    assert r["total_mb"] == 7168.0
    assert round(r["used_mb"], 1) == 6458.1
    assert 89.0 < r["percent"] < 91.0


def test_parse_cpu():
    line = "CPU usage: 12.61% user, 7.95% sys, 79.43% idle"
    r = sysinfo.parse_cpu(line)
    assert r["user"] == 12.61
    assert r["idle"] == 79.43
    assert r["busy"] == 20.57


def test_classify_level():
    # low usage -> ok
    assert sysinfo._classify_level(40, 0, 0, 8000) == "ok"
    # heavy swap forces at least 'high' even if mem% modest
    assert sysinfo._classify_level(70, 85, 0, 8000) == "critical"
    # big compressor share -> high
    assert sysinfo._classify_level(70, 10, 2700, 8000) == "high"
    # very high mem -> critical
    assert sysinfo._classify_level(95, 0, 0, 8000) == "critical"

"""System-wide memory / swap / CPU sampling.

The parse_* functions are pure (string -> dict) so they can be unit-tested
without a live system. ``sample_system`` uses psutil as a portable base and
enriches with macOS-specific detail (wired / compressor) from ``top`` because
psutil does not expose those, yet they are the numbers that actually explain
pressure on macOS.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, asdict

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is a hard dependency
    psutil = None


_UNIT = {"K": 1 / 1024, "M": 1.0, "G": 1024.0, "T": 1024.0 * 1024}


def _to_mb(token: str) -> float:
    """'3360M' / '7.00G' / '512K' -> megabytes (float)."""
    m = re.match(r"([\d.]+)\s*([KMGT])", token.strip(), re.IGNORECASE)
    if not m:
        return 0.0
    return float(m.group(1)) * _UNIT[m.group(2).upper()]


def parse_physmem(line: str) -> dict:
    """Parse a macOS ``top`` PhysMem line.

    e.g. 'PhysMem: 7544M used (1981M wired, 3360M compressor), 90M unused.'
    """
    used = re.search(r"([\d.]+[KMGT])\s+used", line)
    wired = re.search(r"([\d.]+[KMGT])\s+wired", line)
    comp = re.search(r"([\d.]+[KMGT])\s+compressor", line)
    unused = re.search(r"([\d.]+[KMGT])\s+unused", line)
    used_mb = _to_mb(used.group(1)) if used else 0.0
    unused_mb = _to_mb(unused.group(1)) if unused else 0.0
    total_mb = used_mb + unused_mb
    return {
        "used_mb": used_mb,
        "wired_mb": _to_mb(wired.group(1)) if wired else 0.0,
        "compressor_mb": _to_mb(comp.group(1)) if comp else 0.0,
        "unused_mb": unused_mb,
        "total_mb": total_mb,
        "percent": (100.0 * used_mb / total_mb) if total_mb else 0.0,
    }


def parse_swap(line: str) -> dict:
    """Parse ``sysctl -n vm.swapusage``.

    e.g. 'total = 7168.00M  used = 6458.06M  free = 709.94M  (encrypted)'
    """
    total = re.search(r"total\s*=\s*([\d.]+[KMGT])", line)
    used = re.search(r"used\s*=\s*([\d.]+[KMGT])", line)
    free = re.search(r"free\s*=\s*([\d.]+[KMGT])", line)
    total_mb = _to_mb(total.group(1)) if total else 0.0
    used_mb = _to_mb(used.group(1)) if used else 0.0
    return {
        "total_mb": total_mb,
        "used_mb": used_mb,
        "free_mb": _to_mb(free.group(1)) if free else 0.0,
        "percent": (100.0 * used_mb / total_mb) if total_mb else 0.0,
    }


def parse_cpu(line: str) -> dict:
    """Parse a macOS ``top`` CPU line.

    e.g. 'CPU usage: 12.61% user, 7.95% sys, 79.43% idle'
    """
    user = re.search(r"([\d.]+)%\s*user", line)
    sysp = re.search(r"([\d.]+)%\s*sys", line)
    idle = re.search(r"([\d.]+)%\s*idle", line)
    u = float(user.group(1)) if user else 0.0
    s = float(sysp.group(1)) if sysp else 0.0
    i = float(idle.group(1)) if idle else 0.0
    return {"user": u, "sys": s, "idle": i, "busy": round(100.0 - i, 2)}


# Pressure thresholds (memory percent). swap/compressor nudge these up a level.
_LEVELS = ["ok", "warn", "high", "critical"]


@dataclass
class SystemMemory:
    total_mb: float
    used_mb: float
    unused_mb: float
    percent: float
    wired_mb: float
    compressor_mb: float
    swap_total_mb: float
    swap_used_mb: float
    swap_percent: float
    cpu_busy: float
    level: str  # ok | warn | high | critical

    def as_dict(self) -> dict:
        return asdict(self)


def _macos_top_enrichment() -> dict:
    """Best-effort wired/compressor/cpu via a single fast ``top`` sample."""
    out = {}
    if sys.platform != "darwin" or not shutil.which("top"):
        return out
    try:
        res = subprocess.run(
            ["top", "-l", "1", "-s", "0", "-n", "0"],
            capture_output=True, text=True, timeout=8,
        )
        for ln in res.stdout.splitlines():
            if ln.startswith("PhysMem"):
                out.update(parse_physmem(ln))
            elif ln.startswith("CPU usage"):
                out["cpu_busy"] = parse_cpu(ln)["busy"]
    except Exception:
        pass
    return out


def _swap_via_sysctl() -> dict:
    if sys.platform != "darwin" or not shutil.which("sysctl"):
        return {}
    try:
        res = subprocess.run(
            ["sysctl", "-n", "vm.swapusage"],
            capture_output=True, text=True, timeout=5,
        )
        return parse_swap(res.stdout.strip())
    except Exception:
        return {}


def _classify_level(percent: float, swap_pct: float, compressor_mb: float,
                    total_mb: float) -> str:
    level = 0
    if percent >= 75:
        level = 1
    if percent >= 85:
        level = 2
    if percent >= 93:
        level = 3
    # Heavy swap or a large compressor means real pressure even if % looks ok.
    if swap_pct >= 50 or (total_mb and compressor_mb / total_mb >= 0.30):
        level = max(level, 2)
    if swap_pct >= 80:
        level = max(level, 3)
    return _LEVELS[level]


def sample_system() -> SystemMemory:
    """Snapshot system memory. psutil base + macOS enrichment."""
    if psutil is None:
        raise RuntimeError("psutil is required (pip install psutil)")

    vm = psutil.virtual_memory()
    sw = psutil.swap_memory()
    total_mb = vm.total / 1048576
    used_mb = (vm.total - vm.available) / 1048576
    percent = vm.percent

    enrich = _macos_top_enrichment()
    swap = _swap_via_sysctl()

    wired_mb = enrich.get("wired_mb", getattr(vm, "wired", 0) / 1048576 if hasattr(vm, "wired") else 0.0)
    compressor_mb = enrich.get("compressor_mb", 0.0)
    # Prefer top's PhysMem numbers on macOS (matches Activity Monitor).
    if enrich.get("total_mb"):
        total_mb = enrich["total_mb"]
        used_mb = enrich["used_mb"]
        percent = enrich["percent"]
    unused_mb = max(total_mb - used_mb, 0.0)

    swap_total_mb = swap.get("total_mb", sw.total / 1048576)
    swap_used_mb = swap.get("used_mb", sw.used / 1048576)
    swap_percent = swap.get("percent", sw.percent)

    cpu_busy = enrich.get("cpu_busy")
    if cpu_busy is None:
        cpu_busy = round(psutil.cpu_percent(interval=0.2), 2)

    level = _classify_level(percent, swap_percent, compressor_mb, total_mb)
    return SystemMemory(
        total_mb=round(total_mb, 1),
        used_mb=round(used_mb, 1),
        unused_mb=round(unused_mb, 1),
        percent=round(percent, 1),
        wired_mb=round(wired_mb, 1),
        compressor_mb=round(compressor_mb, 1),
        swap_total_mb=round(swap_total_mb, 1),
        swap_used_mb=round(swap_used_mb, 1),
        swap_percent=round(swap_percent, 1),
        cpu_busy=round(cpu_busy, 1),
        level=level,
    )

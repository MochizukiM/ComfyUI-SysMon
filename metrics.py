"""
ComfyUI-SysMon 指标采集核心

设计要点：
- 后台守护线程定时采样，数据缓存于内存，HTTP 接口只读缓存，不阻塞请求。
- CPU 使用率通过两次 cpu_percent(None) 之间的差值获得（非阻塞）。
- CPU 实时频率：Windows 下 psutil.cpu_freq().current 返回恒定基频，
  改用 PDH 计数器 \\Processor Information(_Total)\\% Processor Performance × 基频
  得到真实实时频率（win32pdh 常驻查询，避免反复启动 PowerShell）。
- 磁盘 IO 速度通过两次 disk_io_counters 的字节差 / 时间差得到。
- 磁盘盘符映射：初始化时通过 WMI 关联查一次，物理磁盘 → 盘符列表（静态缓存）。
- 显卡数据来自 pynvml，自动过滤虚拟显卡（只保留带 NVML 句柄的实体卡）。
- 内存频率走 WMI（Win32_PhysicalMemory），仅启动/低频刷新一次。
- 任何依赖缺失或采集失败，对应字段降级为 None（前端显示 N/A），绝不抛异常中断。
"""

from __future__ import annotations

import platform
import re
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

# ---------- 可选依赖降级 ----------
try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore

try:
    import pynvml
except ImportError:  # pragma: no cover
    try:
        import nvidia_ml_py3 as pynvml  # 某些发行版用这个名字
    except ImportError:
        pynvml = None  # type: ignore

try:
    import win32pdh
except ImportError:  # pragma: no cover
    win32pdh = None  # type: ignore

IS_WINDOWS = platform.system() == "Windows"

# ---------- 常量 ----------
_SAMPLE_INTERVAL = 0.5  # 采样周期（秒）
_GB = 1024 ** 3
_MB = 1024 ** 2

# 告警阈值（与 Q15 共识一致）
THRESHOLD_TEMP_C = 80.0
THRESHOLD_USAGE_PCT = 90.0


def _safe_num(value: Any, digits: int = 1) -> Optional[float]:
    """把数值规整为保留 n 位小数的 float；None/异常返回 None。"""
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


class SysMonSampler:
    """系统指标采样器：后台线程采集 + 缓存快照。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._nvml_ready = False
        self._gpu_names: List[str] = []

        # PDH 实时 CPU 频率相关
        self._pdh_query = None
        self._pdh_counter = None
        self._cpu_base_mhz: Optional[float] = None
        self._pdh_warm = False

        # 缓存快照，初始全 None
        self._cache: Dict[str, Any] = {
            "cpu": {"usage": None, "freq_ghz": None, "cores": None},
            "memory": {"used_gb": None, "total_gb": None, "percent": None, "freq_mhz": None},
            "gpu": {"available": False, "devices": []},
            "disk": {"mounts": [], "io": [], "available": False},
            "meta": {"ts": None, "interval": _SAMPLE_INTERVAL},
        }

        # 差分采样所需的上一帧状态
        self._prev_cpu_percent: Optional[List[float]] = None
        self._prev_disk_io: Optional[Dict[str, Any]] = None
        self._prev_tick: Optional[float] = None

        self._mem_freq_mhz: Optional[int] = self._probe_memory_freq() if IS_WINDOWS else None
        # 物理磁盘信息（容量/型号/盘符），静态映射（初始化时查一次）。
        # 容量/型号来自 Win32_DiskDrive 基础查询（可靠），盘符来自关联查询（部分机器会失败）。
        self._disk_info: Dict[str, Dict[str, Any]] = self._probe_disk_info() if IS_WINDOWS else {}
        self._disk_letters: Dict[str, List[str]] = {
            k: v.get("letters", []) for k, v in self._disk_info.items()
        }

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if self._running:
            return
        self._init_nvml()
        self._init_pdh()
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="SysMonSampler", daemon=True)
        self._thread.start()
        # 立即采一帧，避免前端首次轮询拿到空数据
        self._sample_once()
        # 启动高峰期 WMI 可能尚未就绪，延迟补探盘符/容量标注（不阻塞采样）
        if IS_WINDOWS:
            threading.Thread(target=self._delayed_disk_reprobe, name="SysMonDiskReprobe", daemon=True).start()

    def _delayed_disk_reprobe(self) -> None:
        """启动后持续补探磁盘标注，直至容量与盘符都拿到或达到次数上限。

        ComfyUI 启动高峰期 WMI/存储模块可能尚未就绪，首次探测可能部分或全部失败。
        后台低频补探（间隔递增、最多 12 次 ≈ 5 分钟），一旦成功即停止，
        无需重启 ComfyUI 即可恢复盘符与容量显示。
        """
        waits = (5, 10, 20, 30, 30, 30, 30, 30, 30, 30, 30, 30)
        for wait in waits:
            time.sleep(wait)
            if not self._running:
                return
            with self._lock:
                has_letters = any(v.get("letters") for v in self._disk_info.values())
                has_size = any(v.get("size_gb") for v in self._disk_info.values())
            if has_letters and has_size:
                return  # 标注已完整，无需继续补探
            info = self._probe_disk_info()
            if not info:
                continue
            new_letters = {k: v.get("letters", []) for k, v in info.items()}
            with self._lock:
                self._disk_info = info
                self._disk_letters = new_letters

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        if self._nvml_ready and pynvml is not None:
            try:
                pynvml.nvmlShutdown()
            except Exception:
                pass
        if self._pdh_query is not None and win32pdh is not None:
            try:
                win32pdh.CloseQuery(self._pdh_query)
            except Exception:
                pass
        self._nvml_ready = False
        self._pdh_query = None

    # ---------- 初始化辅助 ----------
    def _init_nvml(self) -> None:
        if pynvml is None:
            return
        try:
            pynvml.nvmlInit()
            count = pynvml.nvmlDeviceGetCount()
            names = []
            for i in range(count):
                handle = pynvml.nvmlDeviceGetHandleByIndex(i)
                name = pynvml.nvmlDeviceGetName(handle)
                if isinstance(name, bytes):
                    name = name.decode("utf-8", "replace")
                low = name.lower()
                if "virtual" in low or "remote display" in low:
                    continue
                names.append(name)
            self._gpu_names = names
            self._nvml_ready = True
        except Exception:
            self._nvml_ready = False
            self._gpu_names = []

    def _init_pdh(self) -> None:
        """初始化 PDH 实时频率查询，并确定基频。"""
        if not IS_WINDOWS or win32pdh is None or psutil is None:
            return
        try:
            freq = psutil.cpu_freq(percpu=False)
            # max 是基频（如 3696MHz），current 在部分平台恒等于基频不可靠
            base = freq.max if freq and freq.max and freq.max > 0 else (freq.current if freq else None)
            self._cpu_base_mhz = base
        except Exception:
            self._cpu_base_mhz = None

        if self._cpu_base_mhz is None:
            return
        try:
            path = r"\Processor Information(_Total)\% Processor Performance"
            query = win32pdh.OpenQuery()
            counter = win32pdh.AddCounter(query, path)
            win32pdh.CollectQueryData(query)  # 第一次采集返回 0，需预热
            self._pdh_query = query
            self._pdh_counter = counter
            self._pdh_warm = False
        except Exception:
            self._pdh_query = None
            self._pdh_counter = None

    def _probe_memory_freq(self) -> Optional[int]:
        """通过 PowerShell 的 WMI 读取物理内存条标称频率（MHz），取最大值。"""
        try:
            ps = (
                "Get-CimInstance Win32_PhysicalMemory | "
                "ForEach-Object { $_.ConfiguredClockSpeed; $_.Speed } | "
                "Where-Object { $_ -gt 0 } | Sort-Object -Descending | Select-Object -First 1"
            )
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=4,
            )
            if out.returncode == 0 and out.stdout.strip():
                return int(float(out.stdout.strip().splitlines()[0]))
        except Exception:
            pass
        return None

    @staticmethod
    def _norm_dev(dev: str) -> Optional[str]:
        """归一化 \\\\.\\PHYSICALDRIVE0 → PhysicalDrive0。"""
        try:
            m = re.search(r"PHYSICALDRIVE(\d+)", dev, re.IGNORECASE)
            return f"PhysicalDrive{m.group(1)}" if m else None
        except Exception:
            return None

    @staticmethod
    def _probe_disk_ctypes() -> Dict[str, Dict[str, Any]]:
        """纯 Win32 API（ctypes）+ psutil 探测物理盘盘符与容量，不依赖 PowerShell/WMI。

        这是主探测路径：打开卷设备 "\\\\.\\X:" 并用 IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS
        拿到卷所在的 PhysicalDriveN；容量用 psutil.disk_usage 对该盘所有分区求和。
        普通权限即可、毫秒级完成，避免了另一台机器上 PowerShell/WMI 查询失败导致
        盘符与容量全丢的问题。任何异常都安全降级为空 dict。
        """
        result: Dict[str, Dict[str, Any]] = {}
        if not IS_WINDOWS or psutil is None:
            return result
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            share = 1 | 2  # FILE_SHARE_READ | FILE_SHARE_WRITE
            open_existing = 3
            invalid = ctypes.c_void_p(-1).value
            k32.CreateFileW.restype = wintypes.HANDLE
            k32.CreateFileW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            k32.DeviceIoControl.restype = wintypes.BOOL
            k32.DeviceIoControl.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
            ]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]

            class _Extent(ctypes.Structure):
                _fields_ = [
                    ("DiskNumber", wintypes.DWORD),
                    ("StartingOffset", ctypes.c_longlong),
                    ("ExtentLength", ctypes.c_longlong),
                ]

            class _Extents(ctypes.Structure):
                _fields_ = [("NumberOfDiskExtents", wintypes.DWORD), ("Extents", _Extent * 16)]

            ioctl = 0x00560000  # IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS

            def letter_to_disk(letter: str) -> Optional[int]:
                h = k32.CreateFileW("\\\\.\\" + letter, 0, share, None, open_existing, 0, None)
                if h in (None, invalid):
                    return None
                try:
                    buf = _Extents()
                    ret = wintypes.DWORD()
                    ok = k32.DeviceIoControl(
                        h, ioctl, None, 0, ctypes.byref(buf), ctypes.sizeof(buf), ctypes.byref(ret), None
                    )
                    if ok and buf.NumberOfDiskExtents > 0:
                        return int(buf.Extents[0].DiskNumber)
                except Exception:
                    return None
                finally:
                    k32.CloseHandle(h)
                return None

            for part in psutil.disk_partitions(all=False):
                letter = part.mountpoint.rstrip("\\").upper()
                if len(letter) != 2 or letter[1] != ":":
                    continue
                dn = letter_to_disk(letter)
                if dn is None:
                    continue
                try:
                    total_gb = psutil.disk_usage(part.mountpoint).total / _GB
                except Exception:
                    continue
                entry = result.setdefault(f"PhysicalDrive{dn}", {"size_gb": 0.0, "model": "", "letters": []})
                if letter not in entry["letters"]:
                    entry["letters"].append(letter)
                entry["size_gb"] = round(entry["size_gb"] + total_gb, 1)
        except Exception:
            return {}
        return result

    def _probe_disk_info(self) -> Dict[str, Dict[str, Any]]:
        """探测每块物理磁盘的容量、型号与盘符列表（静态缓存）。

        主路径是纯 Win32 API（ctypes）+ psutil，完全不依赖 PowerShell/WMI 子进程：
        - 盘符映射：IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS（普通权限即可，毫秒级）
        - 容量：psutil.disk_usage 对该物理盘所有分区求和
        这保证了在另一台机器（PowerShell 缺失/受限/执行策略/WMI 异常）上也能稳定
        显示盘符与容量，不再出现 N/A。

        PowerShell 查询仅作可选增强，用于补型号和「整盘精确容量」（分区求和会略小
        于整盘，因为含未分配空间）；其失败不影响主路径结果。
        """
        result: Dict[str, Dict[str, Any]] = self._probe_disk_ctypes()

        def ensure(key: str) -> Dict[str, Any]:
            return result.setdefault(key, {"size_gb": None, "model": "", "letters": []})

        # ---- 可选增强：PowerShell 补型号 + 精确整盘容量（失败静默忽略）----
        try:
            ps = (
                "Get-CimInstance Win32_DiskDrive | ForEach-Object { "
                "$size = if ($_.Size) { [math]::Round($_.Size/1GB,1) } else { 0 }; "
                "$model = ($_.Model -replace '\\s+',' ').Trim(); "
                "Write-Output ($_.DeviceID + '|' + $size + '|' + $model) "
                "}"
            )
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if out.returncode == 0:
                for line in out.stdout.strip().splitlines():
                    if "|" not in line:
                        continue
                    parts = line.split("|", 2)
                    key = self._norm_dev(parts[0])
                    if not key:
                        continue
                    entry = ensure(key)
                    try:
                        size = float(parts[1])
                        if size > 0:
                            entry["size_gb"] = _safe_num(size, 1)  # 精确整盘容量优先
                    except (ValueError, IndexError):
                        pass
                    if len(parts) > 2 and parts[2].strip():
                        entry["model"] = parts[2].strip()
        except Exception:
            pass

        return result

    # ---------- 采样循环 ----------
    def _loop(self) -> None:
        while self._running:
            self._sample_once()
            time.sleep(_SAMPLE_INTERVAL)

    def _sample_once(self) -> None:
        tick = time.monotonic()
        dt = tick - self._prev_tick if self._prev_tick is not None else None

        cpu = self._collect_cpu()
        memory = self._collect_memory()
        gpu = self._collect_gpu()
        disk, self._prev_disk_io = self._collect_disk(dt)

        snapshot = {
            "cpu": cpu,
            "memory": memory,
            "gpu": gpu,
            "disk": disk,
            "meta": {"ts": round(time.time(), 1), "interval": _SAMPLE_INTERVAL},
        }
        with self._lock:
            self._cache = snapshot
        self._prev_tick = tick

    # ---------- 各类采集 ----------
    def _collect_cpu(self) -> Dict[str, Any]:
        if psutil is None:
            return {"usage": None, "freq_ghz": None, "cores": None}
        try:
            per_core = psutil.cpu_percent(interval=None, percpu=True)
            usage = round(sum(per_core) / len(per_core), 1) if per_core else None
            self._prev_cpu_percent = per_core
        except Exception:
            usage = None

        freq_ghz = None
        # 优先用 PDH 实时频率
        if self._pdh_query is not None and win32pdh is not None and self._cpu_base_mhz:
            try:
                win32pdh.CollectQueryData(self._pdh_query)
                if not self._pdh_warm:
                    self._pdh_warm = True  # 首次值为 0，跳过这一帧
                else:
                    ok, perf = win32pdh.GetFormattedCounterValue(self._pdh_counter, win32pdh.PDH_FMT_DOUBLE)
                    if ok and perf is not None and perf > 0:
                        freq_ghz = _safe_num(self._cpu_base_mhz * perf / 100.0 / 1000.0, 2)
            except Exception:
                freq_ghz = None
        # PDH 不可用时降级到 psutil.current
        if freq_ghz is None:
            try:
                freq = psutil.cpu_freq(percpu=False)
                freq_ghz = _safe_num(freq.current / 1000.0, 2) if freq and freq.current else None
            except Exception:
                freq_ghz = None

        try:
            cores = psutil.cpu_count(logical=True)
        except Exception:
            cores = None
        return {"usage": usage, "freq_ghz": freq_ghz, "cores": cores}

    def _collect_memory(self) -> Dict[str, Any]:
        if psutil is None:
            return {"used_gb": None, "total_gb": None, "percent": None, "freq_mhz": self._mem_freq_mhz}
        try:
            vm = psutil.virtual_memory()
            return {
                "used_gb": _safe_num(vm.used / _GB, 1),
                "total_gb": _safe_num(vm.total / _GB, 1),
                "percent": _safe_num(vm.percent, 1),
                "freq_mhz": self._mem_freq_mhz,
            }
        except Exception:
            return {"used_gb": None, "total_gb": None, "percent": None, "freq_mhz": self._mem_freq_mhz}

    def _collect_gpu(self) -> Dict[str, Any]:
        if not self._nvml_ready or pynvml is None:
            return {"available": False, "devices": []}
        devices: List[Dict[str, Any]] = []
        index = 0
        while index < len(self._gpu_names) or index < 8:
            try:
                handle = pynvml.nvmlDeviceGetHandleByIndex(index)
            except Exception:
                break
            name = self._gpu_names[index] if index < len(self._gpu_names) else f"GPU {index}"
            low = name.lower()
            if "virtual" in low or "remote display" in low:
                index += 1
                continue
            dev: Dict[str, Any] = {"index": index, "name": name}
            try:
                dev["utilization"] = _safe_num(pynvml.nvmlDeviceGetUtilizationRates(handle).gpu, 0)
            except Exception:
                dev["utilization"] = None
            try:
                dev["clock_mhz"] = _safe_num(pynvml.nvmlDeviceGetClockInfo(handle, pynvml.NVML_CLOCK_SM), 0)
            except Exception:
                dev["clock_mhz"] = None
            try:
                dev["temp_c"] = _safe_num(pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU), 0)
            except Exception:
                dev["temp_c"] = None
            try:
                dev["power_w"] = _safe_num(pynvml.nvmlDeviceGetPowerUsage(handle) / 1000.0, 1)
            except Exception:
                dev["power_w"] = None
            try:
                mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
                dev["vram_used_mb"] = _safe_num(mem.used / _MB, 0)
                dev["vram_total_mb"] = _safe_num(mem.total / _MB, 0)
                dev["vram_percent"] = _safe_num(mem.used / mem.total * 100.0, 1) if mem.total else None
            except Exception:
                dev["vram_used_mb"] = dev["vram_total_mb"] = dev["vram_percent"] = None
            try:
                # NVML PCIe 吞吐返回 KB/s，这里转成 MB/s
                dev["pcie_tx_mbs"] = _safe_num(
                    pynvml.nvmlDeviceGetPcieThroughput(handle, pynvml.NVML_PCIE_UTIL_TX_BYTES) / 1024.0, 1
                )
                dev["pcie_rx_mbs"] = _safe_num(
                    pynvml.nvmlDeviceGetPcieThroughput(handle, pynvml.NVML_PCIE_UTIL_RX_BYTES) / 1024.0, 1
                )
            except Exception:
                dev["pcie_tx_mbs"] = dev["pcie_rx_mbs"] = None
            try:
                dev["pcie_gen"] = pynvml.nvmlDeviceGetCurrPcieLinkGeneration(handle)
                dev["pcie_width"] = pynvml.nvmlDeviceGetCurrPcieLinkWidth(handle)
            except Exception:
                dev["pcie_gen"] = dev["pcie_width"] = None
            devices.append(dev)
            index += 1
        return {"available": bool(devices), "devices": devices}

    def _collect_disk(self, dt: Optional[float]) -> tuple:
        mounts: List[Dict[str, Any]] = []
        io: List[Dict[str, Any]] = []
        if psutil is None:
            return {"mounts": mounts, "io": io, "available": False}, None

        try:
            parts = psutil.disk_partitions(all=False)
            seen = set()
            for p in parts:
                mp = p.mountpoint
                if mp in seen:
                    continue
                seen.add(mp)
                try:
                    usage = psutil.disk_usage(mp)
                    mounts.append({
                        "mount": mp,
                        "used_gb": _safe_num(usage.used / _GB, 1),
                        "total_gb": _safe_num(usage.total / _GB, 1),
                        "percent": _safe_num(usage.percent, 1),
                    })
                except Exception:
                    continue
        except Exception:
            pass

        try:
            counters = psutil.disk_io_counters(perdisk=True) or {}
            current = {
                name: {"read": c.read_bytes, "write": c.write_bytes}
                for name, c in counters.items()
            }
            if self._prev_disk_io is not None and dt and dt > 0:
                for name, cur in current.items():
                    prev = self._prev_disk_io.get(name)
                    if prev is None:
                        continue
                    read_mbs = max(0.0, (cur["read"] - prev["read"]) / dt / _MB)
                    write_mbs = max(0.0, (cur["write"] - prev["write"]) / dt / _MB)
                    # 归一化查找：psutil 的磁盘名在不同机器上可能是
                    # PhysicalDrive2 / \\.\PhysicalDrive2 / 大小写不同，统一成 PhysicalDriveN 再查
                    key = self._norm_dev(name) or name
                    info = self._disk_info.get(key, {})
                    io.append({
                        # 统一用归一化名，保证前端 parseDiskName 一定能解析
                        "name": key,
                        "letters": self._disk_letters.get(key, []),
                        # 容量/型号直接来自 WMI 物理盘查询，不依赖盘符映射链
                        "size_gb": info.get("size_gb"),
                        "model": info.get("model", ""),
                        "read_mbs": _safe_num(read_mbs, 2),
                        "write_mbs": _safe_num(write_mbs, 2),
                    })
            io.sort(key=lambda x: x["name"])
        except Exception:
            current = None

        return {
            "mounts": mounts,
            "io": io,
            "available": bool(mounts),
            # 诊断信息：ctypes 主路径是否拿到盘符/容量，便于远程定位
            "probe": {
                "disks": len(self._disk_info),
                "with_letters": sum(1 for v in self._disk_info.values() if v.get("letters")),
                "with_size": sum(1 for v in self._disk_info.values() if v.get("size_gb")),
            },
        }, current

    # ---------- 对外只读接口 ----------
    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            data = self._cache
        return dict(data)

    def device_options(self) -> List[str]:
        """供 GPU 节点下拉框使用，形如 ['0 · RTX 3070', ...]。"""
        if not self._nvml_ready:
            return []
        return [f"{i} · {name}" for i, name in enumerate(self._gpu_names)]

    def disk_name_options(self) -> List[str]:
        """供硬盘节点 I/O 下拉框使用，带盘符标注，形如 ['PhysicalDrive0 (E:, F:)', ...]。

        优先用初始化时探测的静态盘符映射生成，不依赖 IO 采样时序，
        避免节点注册早于第二帧采样时下拉为空。
        """
        names = set(self._disk_info.keys())
        with self._lock:
            io = self._cache.get("disk", {}).get("io", []) or []
        names.update(self._norm_dev(item["name"]) or item["name"] for item in io)

        options = []
        for name in sorted(names, key=lambda s: int(re.search(r"\d+", s).group()) if re.search(r"\d+", s) else 0):
            letters = self._disk_letters.get(name, [])
            size = self._disk_info.get(name, {}).get("size_gb")
            if letters:
                label = f"{name} ({', '.join(letters)})"
            elif size:
                # 盘符映射失败时（如部分机器），用容量标注以区分各物理盘
                label = f"{name} ({size:g}GB)"
            else:
                label = name
            options.append(label)
        return options or ["(无)"]

    def mount_options(self) -> List[str]:
        """保留兼容；前端已不再使用挂载点下拉。"""
        with self._lock:
            mounts = self._cache.get("disk", {}).get("mounts", []) or []
        return [item["mount"] for item in mounts] or ["(无)"]


# 全局单例
sampler = SysMonSampler()


def start_sampler() -> None:
    sampler.start()


def stop_sampler() -> None:
    sampler.stop()

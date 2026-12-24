"""
ComfyUI-SysMon 节点定义

4 个纯显示节点：CPU / 内存 / 显卡 / 硬盘。
- 无输入端口、无输出端口，不参与工作流数据流。
- 数值由前端 DOM widget 轮询 /system_monitor/metrics 独立渲染。
- 刷新间隔已移至 ComfyUI 全局设置（Settings → SysMon），节点内不再有该下拉。
- 显卡节点带显卡选择下拉；硬盘节点带物理磁盘选择下拉（带盘符标注）。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Tuple

from .metrics import sampler


class _DiskOptionList(list):
    """硬盘下拉选项列表：让 ComfyUI 的 combo 校验容忍标注波动。

    ComfyUI 后端 execution.py 用 `val not in combo_options` 严格比对字符串。
    而硬盘下拉的标注（盘符/容量）来自 WMI 查询，在启动高峰期偶发超时会退化成
    纯设备名，或跨机器盘符/容量不同，导致已保存工作流里的 'PhysicalDrive4 (D:)'
    某次启动时不在当前选项列表里 → 报 "Value not in list"、输出节点被忽略。

    这里重写 __contains__：只要值指向一个合法的 PhysicalDriveN（无论标注是
    盘符、容量还是无标注），就视为合法值放行；具体盘符标注的呈现交给前端。
    /object_info 序列化时该子类仍是普通字符串数组，下拉显示不受影响。
    """

    _VALID = re.compile(r"^\s*PhysicalDrive\d+\s*(?:\([^)]*\))?\s*$", re.IGNORECASE)

    def __contains__(self, item: object) -> bool:
        if super().__contains__(item):
            return True
        return isinstance(item, str) and self._VALID.match(item) is not None


class _SysMonBase:
    """所有 SysMon 节点的公共基类。"""

    OUTPUT_NODE = True
    CATEGORY = "SysMon"

    def _noop(self, **kwargs: Any) -> Tuple[()]:
        # 纯显示节点：执行时不产生任何输出。
        return ()


class SysMonCPU(_SysMonBase):
    @classmethod
    def INPUT_TYPES(cls) -> Dict[str, Any]:
        return {"required": {}}

    RETURN_TYPES = ()
    RETURN_NAMES = ()
    FUNCTION = "noop"

    def noop(self, **kwargs: Any) -> Tuple[()]:
        return self._noop(**kwargs)


class SysMonMemory(_SysMonBase):
    @classmethod
    def INPUT_TYPES(cls) -> Dict[str, Any]:
        return {"required": {}}

    RETURN_TYPES = ()
    RETURN_NAMES = ()
    FUNCTION = "noop"

    def noop(self, **kwargs: Any) -> Tuple[()]:
        return self._noop(**kwargs)


class SysMonGPU(_SysMonBase):
    @classmethod
    def INPUT_TYPES(cls) -> Dict[str, Any]:
        devices = sampler.device_options() or ["(无可用显卡)"]
        return {"required": {"显卡": (devices, {"default": devices[0]})}}

    RETURN_TYPES = ()
    RETURN_NAMES = ()
    FUNCTION = "noop"

    def noop(self, **kwargs: Any) -> Tuple[()]:
        return self._noop(**kwargs)


class SysMonDisk(_SysMonBase):
    @classmethod
    def INPUT_TYPES(cls) -> Dict[str, Any]:
        disks = _DiskOptionList(sampler.disk_name_options())
        return {"required": {"物理磁盘": (disks, {"default": disks[0] if disks else "(无)"})}}

    RETURN_TYPES = ()
    RETURN_NAMES = ()
    FUNCTION = "noop"

    def noop(self, **kwargs: Any) -> Tuple[()]:
        return self._noop(**kwargs)


NODE_CLASS_MAPPINGS = {
    "SysMonCPU": SysMonCPU,
    "SysMonMemory": SysMonMemory,
    "SysMonGPU": SysMonGPU,
    "SysMonDisk": SysMonDisk,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "SysMonCPU": "SysMon · CPU",
    "SysMonMemory": "SysMon · 内存",
    "SysMonGPU": "SysMon · 显卡",
    "SysMonDisk": "SysMon · 硬盘",
}

WEB_DIRECTORY = "./web"

__all__ = [
    "NODE_CLASS_MAPPINGS",
    "NODE_DISPLAY_NAME_MAPPINGS",
    "WEB_DIRECTORY",
]

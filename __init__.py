"""
ComfyUI-SysMon
==============
纯显示节点：实时展示 CPU / 内存 / 显卡 / 硬盘的系统资源使用情况。
节点之间不连接，数值由前端轮询本机只读接口 /system_monitor/metrics 刷新。
"""

from __future__ import annotations

import logging

from .metrics import start_sampler, stop_sampler
from .nodes import (
    NODE_CLASS_MAPPINGS,
    NODE_DISPLAY_NAME_MAPPINGS,
    WEB_DIRECTORY,
)

logger = logging.getLogger("ComfyUI-SysMon")

# 启动后台采样线程（幂等）
start_sampler()

# 注册只读 HTTP 接口
try:
    from aiohttp import web
    from server import PromptServer

    from .metrics import sampler

    @PromptServer.instance.routes.get("/system_monitor/metrics")
    async def _sysmon_metrics(request):  # noqa: ANN001
        """只读：返回当前系统指标快照。不接受任何写入参数。"""
        return web.json_response(sampler.snapshot())

except Exception as exc:  # pragma: no cover - 在非 ComfyUI 环境导入时降级
    logger.warning("注册 SysMon 指标接口失败（不影响节点加载）: %s", exc)

__all__ = [
    "NODE_CLASS_MAPPINGS",
    "NODE_DISPLAY_NAME_MAPPINGS",
    "WEB_DIRECTORY",
]

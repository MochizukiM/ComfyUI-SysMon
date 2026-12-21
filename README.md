# ComfyUI-SysMon

一组**纯显示**的 ComfyUI 节点，实时展示系统资源使用情况。节点不与其他节点连接、不参与工作流计算，可自由拖拽到画布任意位置组合。

> 与 `ComfyUI-Crystools` 区分：本插件节点统一以 `SysMon · ` 为前缀，在搜索框输入 `SysMon` 即可精确定位。

## 节点一览

| 节点 | 显示内容 |
|---|---|
| **SysMon · CPU** | 使用率（带进度条）、**实时频率**（GHz，随负载变化）、逻辑核心数 |
| **SysMon · 内存** | 已用/总量（GB）、占用率（带进度条）、频率（MHz） |
| **SysMon · 显卡** | 占用率、核心频率、温度、功耗、显存（已用/总量+占用率）、PCIe 实际吞吐与链路速率 |
| **SysMon · 硬盘** | 选中物理磁盘的容量/占用率、读/写速度（MB/s） |

- **显卡节点**：下拉选择具体 GPU（自动过滤虚拟显卡，仅列 NVIDIA 实体卡）。
- **硬盘节点**：下拉选择物理磁盘，**选项自带盘符标注**（如 `PhysicalDrive0 (E:, F:)`）；选中后只显示该磁盘对应分区的容量/占用率与读写速度，不再列出全部挂载点。
  - 容量优先按盘符显示分区明细；若某台机器上盘符映射不可用（如动态磁盘、未分配盘符、WMI 关联查询失败），会自动改为显示**物理磁盘总容量 + 型号**（数据直接读自 WMI，不依赖盘符映射），不会出现 `N/A`。此时下拉会用容量标注来区分各磁盘，如 `PhysicalDrive2 (1907.7GB)`。
- **CPU 频率**：采用 Windows PDH 性能计数器按基频换算，显示**实时频率**（不再是恒定的标称基频）。
- **刷新间隔**：在 ComfyUI 设置菜单 `Settings → SysMon → 刷新间隔` 统一调节（0.5 / 1 / 2 / 5 秒），所有节点同步生效；节点内不再有独立下拉。
- **告警着色**：占用率 ≥ 90% 或温度 ≥ 80 °C 时数值与进度条变红；进度条为加粗圆角样式。
- **高度自适应**：节点高度随显示内容自动伸缩（如硬盘节点按盘符数量、是否显示型号变化），不会留下无法消除的空白；也可像普通节点一样手动拖拽调整。
- **网格吸附**：开启 ComfyUI 的 `Settings → LiteGraph → Always snap to grid` 后，SysMon 节点的宽高会自动吸附到网格（`Snap to grid size` 指定的大小，默认 20px）；关闭该开关则保持自由尺寸。高度用向上取整吸附，确保内容不被裁切。

## 工作原理

- 后端后台线程以 0.5 秒周期采集指标并缓存，通过只读接口 `GET /api/system_monitor/metrics` 对外提供数据（仅本机访问、无写入操作）。
- 前端单一轮询器拉取数据，各节点按全局设置间隔重绘，避免多节点重复请求。
- 工作流**不需要运行**也能持续刷新——显示完全独立于工作流执行。

## 安装

### 方式一：手动安装（推荐）

1. 将本文件夹复制到 ComfyUI 的 `custom_nodes` 目录：
   ```
   D:\ComfyUI\ComfyUI\custom_nodes\ComfyUI-SysMon\
   ```
2. （可选）双击 `install.bat` 安装依赖。ComfyUI 便携版通常已自带 `psutil`，此步一般可跳过。
3. 重启 ComfyUI，在节点搜索框输入 `SysMon` 即可看到 4 个节点。

### 方式二：依赖说明

依赖见 `requirements.txt`：
- `psutil` —— CPU / 内存 / 硬盘
- `nvidia-ml-py` —— NVIDIA 显卡指标
- `pywin32` —— Windows 实时 CPU 频率（PDH 性能计数器）；ComfyUI 便携版通常自带

**缺少依赖不会导致报错**：对应指标显示 `N/A`，其余节点正常工作。若缺 `pywin32`，CPU 频率会降级为标称基频（仍是有效数值）。内存频率通过 Windows WMI 读取，非 Windows 平台该项显示 `N/A`。

## 卸载

双击 `uninstall.bat`，或直接删除 `custom_nodes\ComfyUI-SysMon` 目录后重启 ComfyUI。

## 兼容性

- 已在 ComfyUI v0.49.3 + 前端 1.61.21（Windows）+ Python 3.12 环境验证。
- 显卡指标依赖 NVIDIA 驱动自带的 NVML；无 NVIDIA 显卡时显卡节点显示 `N/A`。

## 文件结构

```
ComfyUI-SysMon/
├── __init__.py          # 节点注册 + HTTP 路由
├── nodes.py             # 4 个节点定义
├── metrics.py           # 指标采集核心
├── requirements.txt     # 依赖声明
├── install.bat          # 一键安装依赖
├── uninstall.bat        # 卸载
├── README.md
└── web/
    └── sysmon.js        # 前端显示扩展（DOM widget）
```

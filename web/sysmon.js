/**
 * ComfyUI-SysMon 前端显示扩展
 *
 * 每个节点用一个 DOM widget 渲染紧凑文本行 + 进度条。
 * 全局一个轮询器定时拉取 /system_monitor/metrics 并缓存；各节点按全局设置
 * "SysMon → 刷新间隔" 的设定从缓存重绘，避免多节点重复请求。
 * 阈值：占用率 >= 90% 或温度 >= 80°C 时数值变红。
 */

import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const NODE_IDS = ["SysMonCPU", "SysMonMemory", "SysMonGPU", "SysMonDisk"];
const ENDPOINT = "/system_monitor/metrics";
const TH_USAGE = 90;
const TH_TEMP = 80;

const INTERVAL_LABELS = ["0.5 秒", "1 秒", "2 秒", "5 秒"];
const INTERVAL_MS = { "0.5 秒": 500, "1 秒": 1000, "2 秒": 2000, "5 秒": 5000 };
const SETTING_ID = "SysMon.refreshInterval";

// ---------- 全局刷新间隔设置 ----------
let intervalRef = null;
let cachedInterval = "1 秒";
function getIntervalMs() {
  let v = cachedInterval;
  // 优先读 addSetting 返回的引用（大多数版本同步可读）
  if (intervalRef && typeof intervalRef.value !== "undefined" && intervalRef.value !== null) {
    v = intervalRef.value;
    cachedInterval = v;
  }
  return INTERVAL_MS[v] || 1000;
}

// 部分前端版本 setting 引用 value 不同步，用 extensionManager 异步兜底
async function syncIntervalFromSettings() {
  try {
    const em = app?.extensionManager?.setting;
    if (em && typeof em.get === "function") {
      const v = await em.get(SETTING_ID);
      if (v && INTERVAL_MS[v]) cachedInterval = v;
    }
  } catch (e) {
    // 忽略，沿用引用值/默认值
  }
}

function registerSettings() {
  if (intervalRef) return;
  const settings = app?.ui?.settings;
  if (!settings) return;
  try {
    intervalRef = settings.addSetting({
      id: SETTING_ID,
      name: "SysMon 刷新间隔",
      category: ["SysMon", "刷新间隔"],
      type: "combo",
      defaultValue: "1 秒",
      options: INTERVAL_LABELS,
      tooltip: "所有 SysMon 节点的统一刷新间隔。0.5 秒最灵敏但占用略高，5 秒最省资源。",
    });
  } catch (e) {
    console.warn("[SysMon] 注册全局设置失败，使用默认 1 秒", e);
  }
}

// ---------- 全局数据缓存 + 单一轮询器 ----------
let cache = null;
let lastFetch = 0;
let polling = false;

async function ensureData(force = false) {
  const now = Date.now();
  if (!force && cache && now - lastFetch < 1500) return cache;
  try {
    const resp = await api.fetchApi(ENDPOINT);
    if (resp.ok) {
      cache = await resp.json();
      lastFetch = Date.now();
    }
  } catch (e) {
    // 网络/服务未就绪时静默，保留上一帧缓存
  }
  return cache;
}

function startPolling() {
  if (polling) return;
  polling = true;
  registerSettings();
  syncIntervalFromSettings();
  ensureData(true);
  setInterval(() => ensureData(true), 500);
  // 定期兜底同步，确保用户在设置菜单改动后生效
  setInterval(() => syncIntervalFromSettings(), 3000);
}

// ---------- 工具函数 ----------
// node.widgets 在无输入节点上可能为 undefined，统一走此安全查找
function widgetsFind(node, name) {
  return (node.widgets || []).find((w) => w && w.name === name);
}

const num = (v, suffix = "", digits = null) => {
  if (v === null || v === undefined || v === "N/A") return "N/A";
  const n = digits === null ? v : Number(v).toFixed(digits);
  return `${n}${suffix}`;
};

const hot = (v, threshold) => (v !== null && v !== undefined && v >= threshold);
const cls = (v, threshold) => (hot(v, threshold) ? "sysmon-val hot" : "sysmon-val");

function row(label, valueHtml, pct) {
  // 文字行与进度条分成两个独立的块，避免进度条与文字重叠
  const hasBar = pct !== null && pct !== undefined;
  const bar = hasBar
    ? `<div class="sysmon-bar"><div class="sysmon-bar-fill ${
        hot(pct, TH_USAGE) ? "hot" : ""
      }" style="width:${Math.max(0, Math.min(100, pct))}%"></div></div>`
    : "";
  return `<div class="sysmon-row${hasBar ? " has-bar" : ""}"><div class="sysmon-line"><span class="sysmon-label">${label}</span><span class="sysmon-value">${valueHtml}</span></div>${bar}</div>`;
}

const section = (title) => `<div class="sysmon-sec">${title}</div>`;

// ---------- 各节点渲染 ----------
function renderCPU(data) {
  if (!data) return `<div class="sysmon-na">等待数据…</div>`;
  const c = data.cpu || {};
  let h = section("CPU");
  h += row("使用率", `<span class="${cls(c.usage, TH_USAGE)}">${num(c.usage, "%", 1)}</span>`, c.usage);
  h += row("实时频率", `<span class="sysmon-val">${num(c.freq_ghz, " GHz", 2)}</span>`, null);
  h += row("逻辑核心", `<span class="sysmon-val">${c.cores ?? "N/A"}</span>`, null);
  return h;
}

function renderMemory(data) {
  if (!data) return `<div class="sysmon-na">等待数据…</div>`;
  const m = data.memory || {};
  let h = section("内存");
  h += row(
    "已用 / 总量",
    `<span class="sysmon-val">${num(m.used_gb, " GB", 1)} / ${num(m.total_gb, " GB", 1)}</span>`,
    null
  );
  h += row("占用率", `<span class="${cls(m.percent, TH_USAGE)}">${num(m.percent, "%", 1)}</span>`, m.percent);
  h += row("频率", `<span class="sysmon-val">${num(m.freq_mhz, " MHz", 0)}</span>`, null);
  return h;
}

function parseGpuIndex(widgetValue, data) {
  if (!widgetValue) return 0;
  const m = String(widgetValue).match(/^(\d+)/);
  if (m) return parseInt(m[1], 10);
  const devices = data?.gpu?.devices || [];
  const idx = devices.findIndex((d) => d.name === widgetValue);
  return idx >= 0 ? idx : 0;
}

function renderGPU(data, gpuWidget) {
  if (!data) return `<div class="sysmon-na">等待数据…</div>`;
  const g = data.gpu || {};
  if (!g.available || !g.devices || !g.devices.length) {
    return `<div class="sysmon-na">NVIDIA 显卡不可用</div>`;
  }
  const idx = parseGpuIndex(gpuWidget?.value, data);
  const d = g.devices[idx] || g.devices[0];
  let h = section(`显卡 ${idx} · ${d.name}`);
  h += row("占用率", `<span class="${cls(d.utilization, TH_USAGE)}">${num(d.utilization, "%", 0)}</span>`, d.utilization);
  h += row("核心频率", `<span class="sysmon-val">${num(d.clock_mhz, " MHz", 0)}</span>`, null);
  h += row("温度", `<span class="${cls(d.temp_c, TH_TEMP)}">${num(d.temp_c, " °C", 0)}</span>`, null);
  h += row("功耗", `<span class="sysmon-val">${num(d.power_w, " W", 1)}</span>`, null);
  h += row(
    "显存",
    `<span class="${cls(d.vram_percent, TH_USAGE)}">${num(d.vram_used_mb, " MB", 0)} / ${num(
      d.vram_total_mb,
      " MB",
      0
    )} (${num(d.vram_percent, "%", 1)})</span>`,
    d.vram_percent
  );
  h += row(
    "PCIe 吞吐",
    `<span class="sysmon-val">↑${num(d.pcie_tx_mbs, " MB/s", 1)} ↓${num(d.pcie_rx_mbs, " MB/s", 1)}</span>`,
    null
  );
  const link = d.pcie_gen && d.pcie_width ? `PCIe ${d.pcie_gen}.0 ×${d.pcie_width}` : "N/A";
  h += row("链路", `<span class="sysmon-val">${link}</span>`, null);
  return h;
}

function parseDiskName(widgetValue) {
  if (!widgetValue) return null;
  // 下拉值形如 "PhysicalDrive1 (C:)"，取括号内之前的磁盘名
  const m = String(widgetValue).match(/^(PhysicalDrive\d+)/i);
  return m ? m[1] : null;
}

function renderDisk(data, diskWidget) {
  if (!data) return `<div class="sysmon-na">等待数据…</div>`;
  const dk = data.disk || {};
  const ios = dk.io || [];
  const mounts = dk.mounts || [];

  const wanted = parseDiskName(diskWidget?.value);
  const io = ios.find((x) => x.name.toLowerCase() === (wanted || "").toLowerCase()) || ios[0];
  if (!io) return `<div class="sysmon-na">磁盘数据采样中…</div>`;

  const letters = io.letters || [];
  const label = letters.length ? `${io.name} (${letters.join(", ")})` : io.name;
  let h = section(`物理磁盘 · ${label}`);

  // 容量来源优先级：
  // 1) 盘符匹配成功 → 显示各分区的已用/总量/占用率（信息最丰富）
  // 2) 盘符映射失败但后端给出了物理盘容量 → 直接显示物理盘总量 + 型号
  // 3) 都没有 → N/A
  // 注意挂载点是 "D:\"，盘符是 "D:"，比较前统一去掉反斜杠
  const norm = (s) => String(s).replace(/\\/g, "").toUpperCase();
  const matched = mounts.filter((m) => letters.some((l) => norm(m.mount) === norm(l)));
  if (matched.length) {
    for (const m of matched) {
      h += row(
        `${m.mount}`,
        `<span class="${cls(m.percent, TH_USAGE)}">${num(m.used_gb, "", 1)}/${num(
          m.total_gb,
          " GB",
          1
        )} (${num(m.percent, "%", 1)})</span>`,
        m.percent
      );
    }
  } else if (io.size_gb) {
    // 盘符映射在部分机器上会失败（如动态磁盘/未分配盘符），
    // 此时用后端从 WMI 直接读到的物理盘容量兜底，避免显示 N/A
    h += row("磁盘容量", `<span class="sysmon-val">${num(io.size_gb, " GB", 1)}</span>`, null);
    if (io.model) {
      h += row("型号", `<span class="sysmon-model">${io.model}</span>`, null);
    }
  } else {
    h += row("容量", `<span class="sysmon-val">N/A</span>`, null);
  }

  h += row("读速度", `<span class="sysmon-val">${num(io.read_mbs, " MB/s", 2)}</span>`, null);
  h += row("写速度", `<span class="sysmon-val">${num(io.write_mbs, " MB/s", 2)}</span>`, null);
  return h;
}

// ---------- 附加到节点 ----------
function attach(node, renderFn, height) {
  const el = document.createElement("div");
  el.className = "sysmon-widget";
  el.style.height = `${height}px`;
  // 先放一个占位内容，确保即使首帧数据未到也不会是纯空白块
  el.innerHTML = `<div class="sysmon-sec">SysMon 加载中…</div>`;

  // 关键防御：无输入的节点（CPU/内存）其 node.widgets 可能为 undefined，
  // 直接 .filter 会抛异常导致整个 attach 中断 → 节点空白。
  const widgets = node.widgets || [];
  const comboCount = widgets.filter((w) => w && w.type !== "sysmon").length;
  const extra = 30 /* 标题栏 */ + comboCount * 30 + 12;

  // 先把 DOM widget 加上，确保节点一定有内容容器
  // hideOnZoom 设为 false：缩放时不用占位背景覆盖 DOM，避免显示为纯空白块
  node.addDOMWidget("sysmon_display", "sysmon", el, {
    hideOnZoom: false,
    serialize: false,
    getHeight: () => height,
  });
  node.size = [Math.max(node.size?.[0] || 320, 340), extra + height];

  const paint = () => {
    if (!cache) return;
    try {
      el.innerHTML = renderFn(cache);
    } catch (e) {
      el.innerHTML = `<div class="sysmon-na">渲染异常: ${String(e)}</div>`;
    }
  };

  // 用 setInterval 作为主渲染驱动（不依赖 rAF，避免某些节点状态下被暂停）
  // 200ms 检查一次，按全局间隔节流实际重绘。
  let lastRender = 0;
  setInterval(() => {
    if (!cache) return;
    const now = Date.now();
    if (now - lastRender >= getIntervalMs()) {
      lastRender = now;
      paint();
    }
  }, 200);
}

app.registerExtension({
  name: "ComfyUI-SysMon",
  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (!NODE_IDS.includes(nodeData.name)) return;

    const onNodeCreated = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function (...args) {
      const r = onNodeCreated?.apply(this, args);
      startPolling();

      const node = this;
      setTimeout(() => {
        if (nodeData.name === "SysMonCPU") {
          attach(node, (d) => renderCPU(d), 130);
        } else if (nodeData.name === "SysMonMemory") {
          attach(node, (d) => renderMemory(d), 130);
        } else if (nodeData.name === "SysMonGPU") {
          const gw = widgetsFind(node, "显卡");
          attach(node, (d) => renderGPU(d, gw), 250);
        } else if (nodeData.name === "SysMonDisk") {
          const dw = widgetsFind(node, "物理磁盘");
          // 盘符映射失败的机器上会多显示一行"型号"，留足高度
          attach(node, (d) => renderDisk(d, dw), 190);
        }
        if (node.onResize) node.onResize();
      }, 0);

      return r;
    };
  },
});

// ---------- 样式 ----------
const style = document.createElement("style");
style.textContent = `
.sysmon-widget {
  font-family: "Segoe UI", "Microsoft YaHei", sans-serif;
  color: #d8dce6;
  font-size: 12px;
  line-height: 1.35;
  padding: 2px 6px;
  width: 100%;
  box-sizing: border-box;
}
.sysmon-sec {
  color: #7fb3ff;
  font-weight: 600;
  font-size: 11px;
  letter-spacing: .3px;
  margin: 2px 0 5px;
  padding-bottom: 3px;
  border-bottom: 1px solid rgba(127,179,255,.3);
}
.sysmon-row {
  margin: 4px 0 8px;
}
.sysmon-row.has-bar { margin-bottom: 11px; }
.sysmon-line {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  min-height: 18px;
  line-height: 18px;
}
.sysmon-label { color: #9aa4b8; white-space: nowrap; }
.sysmon-value { text-align: right; white-space: nowrap; }
.sysmon-val { color: #e6eaf2; font-variant-numeric: tabular-nums; font-weight: 500; }
.sysmon-val.hot { color: #ff5b5b; font-weight: 700; text-shadow: 0 0 6px rgba(255,91,91,.4); }
.sysmon-model {
  color: #9aa4b8;
  font-size: 10px;
  max-width: 190px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  display: inline-block;
  vertical-align: bottom;
}
.sysmon-bar {
  height: 9px;
  margin-top: 3px;
  background: rgba(255,255,255,.07);
  border: 1px solid rgba(255,255,255,.06);
  border-radius: 5px;
  overflow: hidden;
  box-shadow: inset 0 1px 2px rgba(0,0,0,.35);
}
.sysmon-bar-fill {
  height: 100%;
  background: linear-gradient(90deg, #3b82f6 0%, #22d3ee 100%);
  border-radius: 5px;
  box-shadow: 0 0 8px rgba(34,211,238,.45), inset 0 1px 0 rgba(255,255,255,.25);
  transition: width .3s cubic-bezier(.4,0,.2,1);
}
.sysmon-bar-fill.hot {
  background: linear-gradient(90deg, #ef4444 0%, #fb923c 100%);
  box-shadow: 0 0 10px rgba(239,68,68,.55), inset 0 1px 0 rgba(255,255,255,.3);
}
.sysmon-na { color: #6b7488; font-style: italic; padding: 4px 0; }
`;
document.head.appendChild(style);

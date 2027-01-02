# GFX100S v2.13 无线 Wi-Fi STA + 5 秒 A/B RAM 热更新 + 远程 HIL 自动测试框架

> 贡献者：**Qin**
> 适用机型与基线：**FUJIFILM GFX100S · 机身固件 v2.13**（纯 RAM 混合启动架构，**0 NOR Flash 写入、0 BKUP NVRAM 写入**，关机普通开机 100% 退回原厂系统）

---

## 1. 为什么要做这套框架？

在 GFX100S 固件研究过程中，传统开发流的最大瓶颈不是写代码，而是**真机验证周期太长**：

- 传统方式：改一行代码 → 编译 → 拔 SD 卡 → 读卡器拷入 `FFINIT.BIN` / `FFBOOT.BIN` → 插回相机 → 组合键冷启 → 手工操作测试 → 关机拔卡拷日志 → 分析，单次闭环往往耗时 **5~10 分钟**，且完全无法无人值守批量回归。
- 本框架将单次真机迭代压到 **4~5 秒**（改纯 C 逻辑无需重启、无需拔卡），并打通了 **加密远程 HIL（Hardware-in-the-Loop）自动测试闭环**，可以让本机脚本或 AI Agent 自动完成：

```text
修改代码 → 宿主机 ASan/UBSan + ARMv7 Unicorn 离线仿真 → 5 秒无线 A/B RAM 热更
    → 远程下发回放/对焦/静音电子快门/菜单/遥测用例 → 自动回传结构化耗时与栈高水位
    → 自动分析异常并进入下一轮迭代
```

---

## 2. 整体架构与三大核心机制

```mermaid
flowchart LR
    subgraph Dev["本地开发机 / 局域网测试主机 (127.0.0.1 / LAN)"]
        A["构建脚本 + 离线 Unicorn 仿真"] --> B["GXO1 v3 加密 Hub (Python)"]
        B -->|"下发 HOTSWAP / SD_OTA / HIL"| C["相机端薄客户端"]
        C -->|"加密回传 HELLO / SDLOG / HILR"| B
    end

    subgraph Cam["FUJIFILM GFX100S v2.13 (纯 RAM 运行)"]
        W["pro_bg_wifi (TID 203, Prio 14)\nBCM43438 后台无感 STA + DHCP"]
        O["pro_ota_client (TID 202, Prio 13)\nGXO1 v3 敲门认证 + E2E 加密传输"]
        I[".pro_immutable (0x0089F67C)\n不可变任务循环 + 原子 A/B 提交"]
        S["Slot A (0x00EA0000, 512 KiB)\nSlot B (0x00FA0000, 512 KiB)"]
        H["pro_stills_hil (UI Tick)\nPLAY / AFC / CAPTURE / SLEEP / MENU / DESK"]
        W --> O
        O <--> I
        I <--> S
        O <--> H
    end
```

### 2.1 支柱一：后台无感 Wi-Fi STA 自动连接（`firmware/pro_bg_wifi.{h,c}`）

在不进入富士“PC 联机拍摄”菜单、不打扰正常拍照/回放的前提下，开机约 4 秒后自动拉起板载 BCM43438 芯片并获取 DHCP 地址：

1. **完全复用原厂无线栈**：直接调用 GFX100S v2.13 原厂 `wifi_init (0x025750A8)`、`wifi_open (0x025750E4)`、`wifi_join_l2 (0x02576690)` 与 KASAGO `tfStartIp (0x043BC0D0)` / `tfGetIpConfig (0x043BC134)`，**零修改 BCM43438 驱动**。
2. **多源凭证发现（严禁明文入日志）**：按优先级读取 `A:\GFX_WIFI.TXT` → 原厂 `$BACKUP (0x01C66BB5)` → 原厂已存 AP 历史表 (`0x0119EE58`)；使用完毕立即清零栈上密码缓冲区，诊断日志绝不记录 SSID/密码。
3. **严格礼让原厂功能**：钩住 `0x025750A8` 与 `0x0438E5D4`，只要用户手动打开原厂 Wi-Fi/蓝牙/PC 联机/PTP 或插上 USB 数据线，后台任务立即优雅断开并设置 15 秒冷却窗口，绝不抢占射频资源。
4. **低电与休眠保护**：无 USB-C VBUS 供电且电量 ≤ 15% 时自动暂停连接（回升到 ≥ 18% 恢复）；断连采用指数退避（15s / 30s / 60s，USB 供电 20s）。

### 2.2 支柱二：5 秒 A/B 双槽 RAM 热更新 + 无线 SD 卡冷启升级（`firmware/pro_ota_client.{h,c}` + `pro_ota_imm.S`）

将自定义代码与固定 ROM 钩子彻底解耦（详见 [`firmware/ab_slot_architecture.md`](firmware/ab_slot_architecture.md)）：

- **固定不变区（热更期间永不改写）**：
  - `0x00898000`：固定 AAPCS 蹦床表（每项 8 字节，ROM 钩子只跳到这里的固定地址，绝不直接跳进 Slot A/B 内部）。
  - `0x0089B000..0x0089B7FF`：跨热更持久化的共享状态区（`ProOtaSharedState`、`ProBgWifiSharedState`、`Hil` 等，全部使用 `_Static_assert` 锁定 ABI 字节大小）。
  - `0x0089F67C..0x0089F6FF`（`.pro_immutable`）：永驻内存的极简汇编外层循环 `pro_ota_imm.S`。
  - `0x04B10000` / `0x04B24000`：独立 16 KiB 任务栈（刻意避开 `0x0089E000` 原厂视频扩展区）。
- **A/B 双业务槽位**：
  - **Slot A**：`0x00EA0000`（上限 512 KiB，建议软上限 ≤ 384 KiB）。
  - **Slot B**：`0x00FA0000`（上限 512 KiB，同源双编译、大小完全一致）。
- **两级无线升级路径**：
  1. **`HOTSWAP`（约 4~5 秒，无需重启、无需拔卡）**：适用于 **ROM 补丁词位级不变** 的所有 C 代码改动。相机拉取对侧非活跃槽位镜像（如当前在 Slot A 则写 Slot B）+ 新 `dispatch` 表 → 全量 SHA-256 校验 → 冻结后台 Wi-Fi 回调 → `gfx_pro_ota_tick()` 返回魔数 `'ABCM'` 彻底退出 Slot 栈帧 → 由 `.pro_immutable` 中的 `gfx_pro_ab_commit_cb()` 原子切换蹦床并刷 I/D-Cache → 立即生效！
  2. **`SD_OTA`（约 7~10 秒，免拔卡写卡，冷启生效）**：适用于新增/修改 ROM 钩子词的场景。先自动唤醒屏幕（避开休眠态 SD 控制器掉电），无线下载新 `FFBOOT.BIN` + `FFINIT.BIN` → 校验 `HYB2` 魔数/CRC32/SHA-256 → 通过原厂 FileX 同步写入 SD 卡根目录，下次开关机直接进入新冷启基线。

### 2.3 支柱三：加密远程 HIL 自动化测试引擎（`firmware/pro_stills_hil.{h,c}` + `GXO1 v3`）

为了让相机在桌面无人值守状态下连续接受自动化回归测试，设计了轻量级二进制加密协议 **`GXO1 v3`** 与 6 大安全 HIL 原子指令：

1. **安全通信（零明文、抗扫描）**：
   - 相机端为纯薄客户端（零 HTTP/JSON 解析、零 `malloc`、零 NEON/VFP）。
   - **隐身敲门**：连接后必须先发送 32 字节 `client_nonce[16] || HMAC-SHA256(secret, ...)[16]`，服务端在校验通过前**不返回任何字节**，对公网/局域网端口扫描完全静默。
   - **前向会话加密**：服务端回复 32 字节签名挑战，双方基于 `(client_nonce, server_nonce)` 独立派生 `k_enc` 与 `k_mac`，全链路采用 `SHA-256-CTR + Encrypt-then-MAC`。
   - 代码中默认地址仅保留 RFC 5737 测试占位 `192.0.2.10`，默认密钥全 0，真实配置全部通过未入库的 `pro_ota_secret.h` 在本地构建时注入。
2. **6 类 HIL 原子指令**：
   - `PLAY (op=1)`：自动切回放，按 `80~1000 ms` 节拍正反向翻图并采集单张 `min / p50 / p95 / max` 耗时与缓存命中率，可测完自动退回取景。
   - `AFC (op=2)`：自动半按快门 S1 采样对焦链路耗时与合焦状态。
   - `CAPTURE (op=3)`：强制校验 `arm_magic == 0x53485554` 防误触，结合 `DESK_ES` 实现**纯静音电子快门**自动拍摄。
   - `SLEEP (op=4)`：自动测试软休眠息屏与 `< 60 ms` 瞬醒时序。
   - `MENU (op=5)`：远程切换自定义菜单状态并回读确认。
   - `DESK (op=6)`：
     - `arg0=0/1`：退出/进入桌面全黑软休眠待机（插 USB-C PD 供电时保持 Wi-Fi 在线，屏幕/EVF 全黑防烧屏、降功耗）。
     - `arg0=2/3/7`：**完全被动同步查询**，即使在息屏待机态也能 0 ms 读取遥测计数器，不亮屏、不惊动 UI。
     - `arg0=4/5`：进入/恢复**桌面静音电子快门模式（`DESK_ES`）**，自动保存并还原用户原有快门类型/提示音/对焦辅助灯。
     - `arg0=6`：只读对齐窗口查看 `$CFG` 内存字段。
3. **USB-C PD 极速心跳**：检测到 USB-C VBUS 供电时，HIL 活跃期自动切到 ~1 秒快速往返（电池模式下保持 10~15 秒省电）。
4. **实机踩坑总结 —— 静音电子快门硬互锁（强烈建议保留！）**：
   - 仅改 `$BACKUP[0x5E1]=1` + `$INPUT[0x8A]=1` + `input_resync(0) (0x01195BA0)` **不会**让拍摄控制器（SCTRL）切到电子快门，会导致误触发机械快门！
   - 必须紧跟原厂 55 处 UI 调用的配对函数 **`0x020BD550()`**（发 IPC `0x20B` 更新 SCTRL 影子副本 `0x02A1BF34`），并在 `CAPTURE` 真正发快门前强校验 **`*(volatile uint8_t *)0x02A1BFBE == 1`**，否则直接熔断拒绝发快门。

---

## 3. 安全红线（所有移植必须遵守）

| 红线项 | 要求 |
|---|---|
| 存储持久化 | **0 NOR Flash 写入、0 BKUP NVRAM 写入**，全功能纯 RAM 运行，普通重启恢复原厂 |
| 机械与硬件安全 | **禁止外部操控 GPIO 44（快门电源轨）**；**禁止修改镜头马达电流/限速（如 `0x02554B88`）** |
| 热与电量熔断 | HIL 执行期间实时读取 TSENS 芯片温度（默认上限 68~70°C）、电池温度（< 50°C）与电量（< 15% 且无 USB-C 供电拒拍） |
| 编译器约束 | 全部 ARMv7 注入代码禁用 NEON / D16-D31 / 64 位软件除法 / libc 外部符号；所有跨热更共享结构体用 `_Static_assert` 锁死大小 |
| 信息安全 | 仓库内绝不硬编码任何个人服务器 IP、域名、Wi-Fi SSID/密码、API Token 或设备密钥；默认 IP 一律使用 RFC 5737 `192.0.2.10` |

---

## 4. 目录内容

```text
research/wifi-ota-hil/
├── README.md                          # 本文档：核心思路、架构与安全红线
├── AI_REIMPLEMENTATION_PROMPT.md      # 给 AI 一键复现/移植的完整建议提示词
├── firmware/                          # 彻底脱敏的 GFX100S v2.13 参考固件源码
│   ├── pro_bg_wifi.h / .c             # 后台无感 Wi-Fi STA 自动连接
│   ├── pro_ota_client.h / .c          # GXO1 v3 加密 OTA 客户端与诊断日志
│   ├── pro_ota_imm.S                  # .pro_immutable 零栈帧 A/B 原子提交循环
│   ├── pro_stills_hil.h / .c          # 远程 HIL 自动测试引擎与静音快门硬互锁
│   ├── pro_ota_secret.h.example       # 本地私密配置注入模板（严禁提交真实文件）
│   └── ab_slot_architecture.md        # A/B 双槽打包器与蹦床表机制说明
└── server/
    ├── minimal_gxo1_hub.py            # 纯 Python 标准库最小 GXO1 v3 服务端模板
    └── config.example.json            # 服务端配置示例（全脱敏占位值）
```

> **提示**：`firmware/` 下的参考源码提取自纯静态摄影分支，包含部分面向静态扩展的辅助头文件引用（如软休眠、遥测结构等）。若要集成进 `xlxsui/gfx100s-firmware`（视频/AF5/裁切基线），**最快的落地方式**是将 [`AI_REIMPLEMENTATION_PROMPT.md`](AI_REIMPLEMENTATION_PROMPT.md) 连同本目录一并交给 AI，让它按 `xlxsui/gfx100s-firmware` 当前的链接脚本与打包流程做最小化裁剪移植。

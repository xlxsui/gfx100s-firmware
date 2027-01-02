# A/B 双槽 5 秒 RAM 热更新架构说明

本文说明如何将普通单槽 RAM 固件补丁升级为支持 **5 秒无重启无线热更（HOTSWAP）** 的 A/B 双槽结构。

## 1. 内存分区图（GFX100S v2.13 RAM）

| 虚拟地址区间 | 大小 | 属性 | 职责说明 |
|---|---:|---|---|
| `0x00898000..0x00898FFF` | 4 KiB | 不可变蹦床区 | 固定 AAPCS 蹦床表（每项 8 字节：`ldr pc, [pc, #-4]; .word dst_va`）。ROM 补丁只指向这里，热更时只原子替换 `.word dst_va` |
| `0x0089B000..0x0089B3FF` | 1 KiB | 跨热更持久化 | `ProOtaSharedState`（心跳、会话、A/B 代际计数） |
| `0x0089B400..0x0089B7FF` | 1 KiB | 跨热更持久化 | `ProBgWifiSharedState`（Wi-Fi 状态、礼让标记） |
| `0x0089B800..0x0089BFFF` | 2 KiB | 跨热更持久化 | `ABM1` 控制块、HIL 共享状态（`Hil` 272 B）与扩展持久化状态 |
| `0x0089C000..0x0089CFFF` | 4 KiB | 跨热更持久化 | OTA 网络 / SD 分片静态 I/O 缓冲 |
| `0x0089F67C..0x0089F6FF` | ~132 B | `.pro_immutable` | 永驻内存的 `pro_ota_imm.S` 任务外层循环与 `gfx_pro_ab_commit_cb` |
| `0x00EA0000..0x00F1FFFF` | 512 KiB | **Slot A** | 业务代码槽位 A（冷启默认活跃槽位，软上限建议 ≤ 384 KiB） |
| `0x00FA0000..0x0101FFFF` | 512 KiB | **Slot B** | 业务代码槽位 B（同源双链接，与 Slot A 大小严格相等） |
| `0x04B10000..0x04B13FFF` | 16 KiB | 独立任务栈 | `gfx-ota` 任务栈（避开 `0x0089E000` 原厂/视频状态区） |
| `0x04B18000..0x04B19FFF` | 8 KiB | 独立发送缓冲 | OTA TCP 合并发送缓冲 |
| `0x04B20000..0x04B23FFF` | 16 KiB | 独立临时区 | `gfx-wifi` 临时工作区（4 KiB 有效） |
| `0x04B24000..0x04B27FFF` | 16 KiB | 独立任务栈 | `gfx-wifi` 任务栈 |

## 2. 为什么热更不会崩栈？

常规 C 函数若在自身代码段里覆写自己或切槽，返回时 `LR` 仍指向旧槽位地址，极易踩空崩溃。本方案用三道硬保证彻底消灭热更竞态：

1. **只写非活跃槽位**：如果当前 `active_slot == A`，OTA 客户端只把新固件流式写入 `0x00FA0000 (Slot B)`，并在下载完后做整包 **SHA-256** 校验；校验失败直接丢弃，活跃的 Slot A 毫发无损。
2. **后台任务全部停靠在 `.pro_immutable`**：
   - `pro_ota_imm.S` 中的 `gfx_pro_ota_task_entry` 常驻不可变地址 `0x0089F67C`。
   - 当 `gfx_pro_ota_tick()` 校验完新槽位后，仅标记待提交并返回魔数 `0x4142434D ('ABCM')`，**彻底弹光 Slot A/B 栈帧**回到 `.pro_immutable`。
   - 同样，`gfx-wifi` 的主循环也驻留在 `.pro_immutable`，切换前通过 `ab_freeze` 等待其退出 `worker_in_tick`。
3. **临界区原子切蹦床 + 完整 Cache 维护**：
   - `gfx_pro_ab_commit_cb()` 在短临界区内将新的 `dispatch` 表目标地址逐项写入 `0x00898000` 蹦床字。
   - 执行 D-Cache clean to PoU/PoC + `DSB SY` + I-Cache invalidate (`ICIALLU`) + Branch Predictor invalidate (`BPIALL`) + `DSB SY` + `ISB`。
   - 递增 `generation` 并切换 `active_slot`（`A ↔ B`），整个切换过程耗时 **< 1 ms**；连同 Wi-Fi 传输 380 KiB 镜像在内，端到端热更耗时仅 **4~5 秒**。

## 3. 什么时候用 `HOTSWAP`，什么时候用 `SD_OTA`？

| 改动类型 | 升级方式 | 耗时 | 是否需重启 |
|---|---|---:|---|
| 修改任意 C 模块逻辑、参数、菜单、HIL 用例（ROM 补丁词 0 变化） | **`HOTSWAP`** | **~4~5 s** | 否（当场生效） |
| 新增/修改 ROM 静态钩子词、变更固定蹦床索引、调整共享状态 ABI | **`SD_OTA`** | **~7~10 s** | 是（无线写卡后重启即可，免拔卡） |

> **关键约束**：发起 `HOTSWAP` 前，构建工具必须自动比对新版本与当前冷启基线的 ROM 补丁词列表，确认 **100% 位级一致** 后才允许走 `HOTSWAP`；若有任何 1 个 ROM 词差异，必须强制走 `SD_OTA` 写卡冷启。

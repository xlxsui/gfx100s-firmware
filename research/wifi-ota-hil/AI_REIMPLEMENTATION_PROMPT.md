# 给 AI 重新实现 / 移植「Wi-Fi + 5 秒 A/B OTA 热更 + 远程 HIL 自动测试框架」的建议提示词

> 适用模型：Claude Code / Codex (GPT) / Gemini 等具备代码读写与逆向分析能力的 AI Agent。
> 使用方法：将下方代码块中的提示词完整复制，并根据你当前仓库的目录名微调尖括号内的路径，直接发给 AI 即可。

---

```markdown
你是一名精通 ARMv7-A 裸机固件、Fujifilm GFX100S v2.13 混合启动（FFINIT.BIN / FFBOOT.BIN）与嵌入式网络/RTOS 工程的资深系统架构师。

请参考本仓库 `research/wifi-ota-hil/` 目录下的设计文档与脱敏参考源码，在当前仓库中**从零裁剪并干净移植一套最小闭环的「后台无感 Wi-Fi STA + 5 秒 A/B 双槽 RAM 热更新 + 加密远程 HIL 自动化测试」研发基础设施**。

## 一、核心目标（按优先级分阶段交付）

1. **阶段 1：A/B 双槽内存布局与 `.pro_immutable` 原子热更底座**
   - 保持 **0 NOR Flash 写入、0 BKUP NVRAM 写入**，关机普通开机 100% 退回原厂。
   - 建立固定不可变区与双业务槽：
     - 固定 AAPCS 蹦床表：`0x00898000`（每项 8 字节：`ldr pc, [pc, #-4]; .word target_va`），ROM 补丁钩子只跳固定蹦床，绝不直接指向 Slot A/B 内部地址。
     - 跨热更持久化共享状态区：`0x0089B000..0x0089B7FF`（用 `_Static_assert` 锁定结构体 ABI）。
     - 不可变任务外层循环（`.pro_immutable`，如 `0x0089F67C`）：参考 `pro_ota_imm.S`，确保后台任务在提交 A/B 切换时，**Slot A/B 内没有任何活跃调用栈帧**；切换时原子写入新 `dispatch` 表并执行完整 D-Cache clean + I-Cache invalidate + `DSB`/`ISB`。
     - Slot A (`0x00EA0000`, 512 KiB) 与 Slot B (`0x00FA0000`, 512 KiB)：同源双链接，产物大小必须严格一致。
     - 独立后台任务栈放在已验证空闲区 `0x04B10000`（OTA 16 KiB）与 `0x04B24000`（Wi-Fi 16 KiB），**严禁占用 `0x0089E000` 区域**（会与视频扩展状态冲突）。

2. **阶段 2：后台无感 Wi-Fi STA 自动连接（`pro_bg_wifi`）**
   - 复用 GFX100S v2.13 原厂 BCM43438 + KASAGO DHCP API（零驱动修改）：
     - `0x025750A8` (`wifi_init`, Hook 1, 原指令 `0xE92D4830`)
     - `0x025750E4` (`wifi_open`, 0x88B 配置结构体)
     - `0x025751F0` (`wifi_close`)
     - `0x02576690` (`wifi_join_l2`, 0x70B 配置结构体)
     - `0x0438E5D4` (`dhd_pool_clr`, Hook 2, 原指令 `0xE3072680`)
     - `0x043BC0D0` (`tfStartIp`), `0x043BC134` (`tfGetIpConfig`), `0x03BC52D8` (`wlan_hdl`)
     - 凭证源：`A:\GFX_WIFI.TXT` → `$BACKUP 0x01C66BB5` → 原厂 AP 历史 `0x0119EE58`（用后立即擦除栈上密码，绝不打日志）。
   - 必须礼让原厂 Wi-Fi/蓝牙/PC 联机/PTP 与 USB-C 数据连接；无 USB-C VBUS 时电量 ≤ 15% 暂停。
   - **避坑要点**：创建 RTOS 后台任务（`cre_flg 0x0004B154` + `cre_tsk 0x0004C270`）时必须先校验 `cre_flg` 成功所有权再建任务，防止 `E_OBJ` 误占其他任务的事件标志位。

3. **阶段 3：GXO1 v3 加密 OTA 客户端与最小 Python Hub**
   - 复用 v2.13 原厂 KASAGO BSD Socket API（`0x043BBE70` socket / `0x043BC050` connect / `0x043BC030` select / `0x043BBFA0` recv / `0x043BBF90` send / `0x043BC060` close / `0x043BC070` set_blocking）。
   - 实现 `GXO1 v3` 协议（零 HTTP/JSON 解析，零 `malloc`）：
     - 隐身敲门：相机先发 32B `client_nonce[16] || HMAC-SHA256[16]`；服务端验证不通过必须静默断连。
     - 双向挑战 + 会话密钥派生：`SHA-256-CTR + Encrypt-then-MAC`。
     - 支持 `HOTSWAP`（拉取对侧槽位镜像 + dispatch 表 → SHA-256 校验 → `.pro_immutable` 原子切换，~5 秒无感生效）与 `SD_OTA`（拉取 `FFBOOT.BIN` + `FFINIT.BIN` → 校验 `HYB2` 魔数/CRC32/SHA-256 → 通过 FileX `0x012B38B8..0x012B3BF0` 写回 SD 根目录）。
   - **信息安全要求**：代码仓库中默认服务器 IP 必须为 RFC 5737 `192.0.2.10`，默认密钥为全 0；真实 IP/端口/32B 密钥只能通过 `.gitignore` 忽略的本地 `pro_ota_secret.h` 与 `config.json` 在用户本机注入。

4. **阶段 4：远程 HIL 自动化测试引擎（`pro_stills_hil`）**
   - 在 UI 主循环安全点消费服务端下发的加密 `Gxo1HilTestReq`，完成后回传 `Gxo1HilTestRes`（含 `min/p50/p95/max` 微秒耗时、芯片温度 `0xFFF47834`、故障计数、任务栈余量）。
   - 至少支持以下原子测试原语（按本仓库关注的功能可增删）：
     - `DESK`（被动只读遥测/寄存器读取，不阻塞 UI）
     - `AFC`（通过 `0x0115A664(0x0007, 0)` / `(0x0807, 0)` 自动半按对焦采样）
     - `PLAY`（自动切回放并按指定节拍翻图测速）
     - `CAPTURE`（必须校验 `arm_magic=0x53485554`；若启用远程静音电子快门 `DESK_ES`，**必须在 `input_resync(0) (0x01195BA0)` 之后调用 `0x020BD550()` 发送 IPC `0x20B` 同步 SCTRL，并在发快门前强校验 `*(u8*)0x02A1BFBE == 1`**，否则直接报错拒拍，物理杜绝误响机械快门！）
   - 安全保护：TSENS 芯片温度 ≥ `max_temp_c`（默认 68°C）、电池温度 ≥ 50°C、SD 写卡中、菜单打开中或关机键按下时立即中止并返回错误码。

## 二、严苛的编译与代码质量约束

- 所有 ARMv7 注入 C/汇编代码必须满足：**0 NEON 指令（`0xF2/0xF3/0xF4`）、0 D16..D31 寄存器、0 未定义外部符号（`*UND*`）、0 64 位软除法（`__aeabi_uldivmod`）、0 `malloc`/堆分配**。
- **绝不**修改 GPIO 44（机械快门电源轨）或镜头马达电流/限速（如 `0x02554B88`）。
- 若未提供真实 `GXUP0004.DAT`，所有离线测试仍应能独立运行。

## 三、交付与验收清单（必须逐条实测通过后才算完成）

1. **宿主机 ASan + UBSan 单元测试**：覆盖 GXO1 v3 加密/认证/防重放、Wi-Fi 状态机礼让与退避、HIL 状态机熔断与静音互锁。
2. **ARMv7 Unicorn 离线闭环仿真**：
   - 验证双槽 `slot_a.bin` 与 `slot_b.bin` 字节数一致且 < 512 KiB；
   - 验证 `pro_ota_imm.S` 触发 `'ABCM'` 后真实完成 Slot A ↔ Slot B 原子切换且零崩栈；
   - 验证本地 Python Hub ↔ Unicorn 相机端完成加密握手、下发 HIL、回传加密 `HILR` 与一次完整 `HOTSWAP`。
3. **静态契约审计**：扫描最终 ELF 确认 0 NEON、0 `*UND*`、0 NOR/BKUP 写调用、0 硬编码私密信息。
4. 输出一份简明的中文接入文档，说明用户如何在本机生成随机 32B 密钥、填写 `GFX_WIFI.TXT` 并在 1 分钟内跑通首次 5 秒无线热更。
```

# GFX100S 2.13 的 YC 读返回与缩放器启动追踪

**原厂 H.264 的组 67 和受控全高的组 90 都能定位到具体 YC 源地址。这版固件已核实的诊断路径中，还没有找到记录正常读请求及其数据返回的同钟追踪点。** 本次在 DAT 中定位了一条能给 RASC 时钟采样加上 ARM 时间范围的原厂往返路径，也复演了一个带 VDMA 地址的故障记录器。两者都不提供末行或全帧源读的真机完成时间。

## 两个端点分别缺什么

| 输入与代次 | A 末组 / 调度编号 | A 末组物理起点 | A 末行所在行对的有效物理范围（含两端） | 末行所需的 2×2 块 |
|---|---|---|---|---:|
| 原厂 0x5E，3840×2160，23.98p，菜单 100 Mb/s | 67 / 67 | `0x1A1682000` | 第 2158/2159 行，`0x1A16A7A00–0x1A16AB5FF` | 1,920 |
| 受控 0xA1，3882×2912，同一帧率 | 90 / 90 | `0x1A15CC000` | 第 2910/2911 行，`0x1A1606200–0x1A1609EA7` | 1,941 |

A 的源地址、组号、剩余高度来自原厂描述符、调度代码和源寄存器写入。行对范围按 Y0L2 布局和设备双行步长计算。原厂组 67 剩 16 行，全高组 90 剩 32 行。两个实验的双行步长分别为 22,016 和 15,872 字节。每个小端 8 字节块容纳四个亮度样点与共享色度。对于本工具支持的按 8 字节或更大粒度成功返回的总线拍，看到一个完整块就能确认其中两个末行像素所需的数据已抵达观测点。右下块可能先于同一行左侧的块返回。[Linux 的 Y0L2 布局](https://github.com/torvalds/linux/blob/v6.10/include/uapi/drm/drm_fourcc.h#L237-L247)

A′ 的终点是缩放器接收对 `0xFFF7E004` 的启动位写入。原厂写指令在 `0x0005AF98`，调用点在 `0x011FCD20`。目的寄存器 `0xFFF7E0D4/D8` 在该次启动前组成 `0x1A0000000`。源端 A、A′ 在受控实验中分别使用录像作业序号 42、76，A′ 稍后读取组 90 时的编号为 274。A′ 的读编号不能给它先前的写启动定时。组号、地址、包内容或低位票号也不能单独识别同一槽上的两代。[前次条带及跨代回放](AVC源读中断与同槽时序.md)

## 原厂能留下哪些记录

| 路径 | 在原厂指令中核实的行为 | 对这项测量的作用 |
|---|---|---|
| RASC 的 VDMA 故障记录 | `+0x1167` 枚举 8 个主设备，原厂名表第 6 项是 VDMA，第 7 项是 REF。对 VDMA，`+0x116C` 检查 `0xFF0240D0`，故障非零时 `+0x118E` 才读取 `0xFF0240D4` 的故障地址。 | 用原厂组 67 和全高组 90 的右下块虚拟地址分别作对照。故障为 0 时路径完全跳过地址读取，注入故障时两者都得到相应地址。枚举号 6 也没有被确认为读通道事务 ID。 |
| RASC 的 SOC_VDMA 状态转储 | 读出 IRQ_STATUS、两对 EQ/DQ 和 SRC_CTRL，共六个字。保留每一代原厂源控制配置，固定其余五个设备状态输入，A、B、A′ 的转储可以相同。 | 可观察状态，无法据此恢复读地址、返回顺序或数据接收时刻。 |
| MVE 追踪缓冲目录 | 公开 ABI 的 `0x7E0/5` 列出各核调试缓冲区地址和大小。按该结构给原厂 ARM FIFO 送入一份目录，`0x0120725C` 走到 `unknown:`；原厂 AVC 中已找到的两个直接装入 `0x7E0` 的发送点使用子类型 3、4。 | 此次测试的 ARM 接收器不从该命令解析追踪缓冲。即便能读到目录，目录本身也没有逐笔事务。 |
| ARM 的 DMAIN_S / DMAIN_E | 与 RESZ_S 同用 ARM 记录函数 `0x00057618`。执行原厂启动及中断路径后，地址和长度写入 `0xFFF79008/0C`，启动写入 `0xFFF79004`，中断处理读写 `0xFFF79028`。 | 这里计数的是另一 DMA 块的分段传输。用这两个标记与 A′ 做差会量到另一个设备。 |
| ARM 内嵌的 AXI 错误和 Core Debug 线索 | 执行 `0x043CE938` 的三条选择路径后，相关代码、错误串和调试寄存器字面量分别落在用于制造、STA、AP 模式的 BCM43430 SDIO 镜像。 | 可以将这些具体命中定位到无线子系统。 |

以上对照限于解析和回放过的路径，不足以判断 SoC 是否另有未公开的硬件追踪端口。[MVE v2 的调试缓冲目录](https://github.com/kendryte/k230_sdk/blob/b42b19e63e1cc6ae642ed496e0ef37bfbdf4a602/src/little/linux/drivers/media/platform/canaan-vpu/mve_protocol_def_v2.h#L1068-L1102)

对 2.13 的 10 个配置区域及启动段另做了被动扫描，共 37,792,689 个解包字节。在检查的组件标识常数、相邻 A32 装载指令和英文诊断名中，未找到可解码为片上事务记录器的入口。按同一基址成组访问组件标识偏移得到一个候选，回溯得普通软件结构基址 `0x032BD278`。间接设址、外部调试器才可枚举的组件和不使用这些签名的专用监控器不在这一结论内。[Arm CoreSight 组件识别工具](https://github.com/ARM-software/CSAL/blob/master/coresight-tools/csscan.py)

## 一条可缩小时钟误差的路径

ARM 在 `0x01208DEC` 读取编码器主寄存器 `TIMER`，地址为 `0xFFE00028`。RASC 原厂记录常用的计数器为 `0xFF02B004`。寄存器名称和受控输入不能证明两者频率、相位或复位时刻相同。

原厂另有一个可用于因果校准的往返。在非保护诊断路径，ARM 发 DUMP（`0x3F0`），请求门铃位于 `0x0120661C`。RASC 在 `+0xB93F` 采样自己的计数器，用原厂格式化代码把数值写入共享 RPC。ARM 在 `0x012078AC` 接收该行。本次用两个不同的受控采样值重跑，两者分别抵达 ARM 的诊断文本环。

如果在设备上用同一 ARM 时钟记录发布请求环索引前的时刻（在 `0x0120531C` 之前）和收到**该请求对应的**诊断行的时刻，中间的 RASC 采样必在这两者之间。需排除重叠请求、处理计数器回绕，并保留区间宽度。最终的 `0x7DC` 空应答之前还有初值为 25,000,001 的等待循环，因此诊断行提供更紧的上界。后续查明其他核在特定中断分支可能进入自循环，DUMP 会干扰录像时序。详见[诊断时钟与输入回单](AVC诊断时钟与输入回单.md)。当前有 0 对真机采样。这条路径提供时钟约束，仍需另外取得正常 YC 读响应。[MVE v2 诊断请求及应答](https://github.com/kendryte/k230_sdk/blob/b42b19e63e1cc6ae642ed496e0ef37bfbdf4a602/src/little/linux/drivers/media/platform/canaan-vpu/mve_protocol_def_v2.h#L320-L350)

## 如何配对并计算两个余量

最直接的观测组合是**编码器源读端口上已接收的数据拍**，加上**缩放器接口已接收的启动写入**，两端由同一个追踪时基打戳。若片上有缓存，单看 DDR 侧事务可能漏掉缓存命中，或把提前填入缓存的时刻当成编码器接收时刻。若采集器只看见 ARM 指令执行，也不能把其时间直接当作外设收到写入的时间。

分析器按以下规则处理归一化后的记录。AXI 风格的握手只是输入约定。本次尚未从相机提取这种记录，也没有据此认定板上具备特定型号的追踪器。[Arm AXI 的通道与握手信号](https://support.arm.com/documentation/102202/0300/Channel-signals)

1. 读地址握手只建立待返回请求。按观测端口和 ID 排队，读数据握手才推进地址，校验返回状态、拍数和最后一拍。可以处理不同 ID 的乱序、同一 ID 的多个排队请求，以及多端口重复使用同一数值 ID。
2. 对属于 A 的所有 YC 读，逐块登记末行覆盖。全部可见块**首次**收齐给出 `t_row`。单独跟踪 A 的**最后一次**源读数据返回 `t_frame`，包括较早组的迟到响应或重读。分析器要求能够独立确定请求属于哪一代。
3. 用 A 和 A′ 两次启动及两次启动之间的目的地址编程识别同槽首次复用，取 A′ 的已接受写作为 `t_start`。输出 **`t_start − t_row`** 和 **`t_start − t_frame`**。必有行余量 ≥ 全帧余量；两者可以异号。负值表示相对启动命令发生了重叠，判断像素是否被覆盖还需定位 A′ 对同一地址的实际写入。
4. 两种几何的合成对照均覆盖整个末组，并另保留一个较早源组的读请求。测试使右下角先到，让最后一个缺块位于行对左端，使较早组的读返回还可晚于末行。三种调度分别得到“均早于启动”“仅末行早于启动”“均晚于启动”。这些数据验证配对算法，无法说明相机在其中哪种情况下工作。

### 输入约定与复现

`match_avc_yc_transactions.py` 读取 JSON Lines。首条为 `capture`，指定 `origin`（`device` 或 `synthetic_control`）、统一且已解回绕的时钟标识 `clock`、频率 `hz`、`width/height/pair_pitch`、物理槽范围 `physical_yc/allocation_bytes`，以及 `known_frames/source_frame/next_frame`。布尔项 `complete_source_port` 与 `attributed_generations` 是采集者对数据来源和覆盖范围作的声明，需有独立依据。不能仅凭两代地址相同或组 91 已发回单就填写这些字段。

后续每条记录需含 `kind/clock/tick`，地址及寄存器值为 JSON 整数。

| kind | 其余字段 | 采集语义 |
|---|---|---|
| `ar` | `port/id/input_frame/addr/beat_bytes/beats/burst`，可附完整 `ticket` | 已握手的递增读请求。地址位于同一物理地址空间。输入代次需独立确认，明确无关的流量可标 `null`。 |
| `r` | `port/id/resp/last` | 接收方已握手的数据拍，按端口与 ID 回配到原请求。当前支持对齐且每拍 8–128 字节的完整块。 |
| `mmio` | `addr/data/strobe`，启动时另需 `job_frame` | 地址、数据和有效字节已在目标设备接口组成一次写入。若从分离的写地址和写数据通道导出，应先完成配对。 |
| `end` | `lost=0/source_generation_closed=true` | 该次 A 以后不会再发源读，有独立的完整观测覆盖或硬件保证。不能以文件末尾或队列一度为空代替。 |

协议裁剪、端口过滤和跨钟校准若有不确定度，须在采集阶段解决，或另行给出端点误差区间。脚本仅报告同钟采样精度下的差值。`--write-controls` 可生成完整可读样例。测试还包括同槽另一代到达、无主的读响应、RLAST 错位、读错误、丢记录、未知代次和时钟混用。

复现使用 GFX100S 原厂 2.13 DAT（SHA-256 `ea997915ac5accc79699392b47909bb29506f66ec8d571e5804dd1fb0408fd12`）、Python、Unicorn 2.1.4、C 编译器和固定版本的 RASC 解码器。复现包包含解码所需源码与生成的结果。在仓库中也可通过 `--rasc-src` 指定解码器路径。[固定版 RASC 解码器](https://github.com/ARM-software/rasc-devkit/tree/7358ff715b454158b78c033eceb95054136e1c29)

```sh
python scripts/replay_avc_trace_observability.py --dat GXUP0004.DAT
python scripts/replay_avc_arm_trace_candidates.py --dat GXUP0004.DAT
python scripts/inspect_arm_trace_ids.py --dat GXUP0004.DAT
python scripts/replay_avc_clock_probe.py --dat GXUP0004.DAT
python scripts/replay_avc_yc_trace_controls.py --dat GXUP0004.DAT --write-controls controls
python scripts/match_avc_yc_transactions.py controls/stock_0x5E_between.jsonl
python scripts/match_avc_yc_transactions.py controls/controlled_0xA1_between.jsonl
```

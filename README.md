# FUJIFILM GFX100S · SD 卡扩展 v34

适用于 **GFX100S 原厂固件 2.13**。从 SD 卡启动，使用人脸与人眼检测优化、REALA ACE 和 FORTE CHROME 胶片模拟，以及 4K 59.94P／50P 录像。普通开机回到机内原厂系统。

**[七牛 CDN 下载 v34（HTTP）](http://cdn.xlxs.top/gfx100s/firmware/gfx100s-2.13-full-v34.zip)** · **[GitHub 下载（HTTPS）](https://github.com/xlxsui/gfx100s-firmware/raw/refs/heads/main/firmware/gfx100s-2.13-full-v34.zip)** · [v34 测试结果](docs/v34.md)

## 快速使用

1. 备份卡内文件，准备一张 **exFAT** 格式的 SD 卡。下载并解压 v34 完整包（约 11.16 MiB），把 `FFINIT.BIN` 和 `FFBOOT.BIN` 放在卡根目录。
2. 关机插卡。将**后拨轮向内按下，同时按住 AF-ON**，再拨动电源开关。看到画面后松开两个按键。
3. 打开「图像画质设置 → 胶片模拟」，看到 **REALA ACE** 和 **FORTE CHROME** 即可确认扩展已启动。每次使用扩展时重复第 2 步的组合键操作。

[SD 卡准备与启动排查](docs/SD卡准备.md) · [下载校验值与历史版本](firmware/README.md) · [更新记录](CHANGELOG.md)

## 对焦效果

在原厂菜单开启人脸／人眼检测，仍可选择自动、左眼或右眼优先。v34 在全图检测后增加 AF 点附近的局部搜索，镜头控制沿用原厂逻辑。

| 相同素材离线对照 | 原厂策略 | v34 |
|---|---:|---:|
| 检出目标人脸的照片（340 张，每张最多 80 次请求） | 203 张 | **321 张** |
| 快速换图后找到新目标（24 次） | 3 次 | **21 次** |
| 检出目标的有脸视频（38 段） | 17 段 | **34 段** |
| 无脸视频中出现误框的帧数（6 段，共 240 帧） | 86 帧 | 119 帧 |
| 给定脸框后找到的眼点（347 只可见睁眼） | 288 个 | **313 个** |

以上统计检测框与眼点。v34 找回了更多目标，背景误框也有所增加。固定脸框后，双眼搜索在电脑 QEMU Cortex-A7 上的中位耗时从 0.306 ms 降至 0.053 ms，计时范围仅含眼搜索。详见[照片与视频对照](docs/v34.md)和[眼搜索测试](docs/眼搜索优化.md)。

## 胶片模拟与录像

- **RA／FC** 可从胶片模拟菜单和 Q 菜单选择。FC 使用项目拟合的曲线、矩阵和 LUT。查看[成像与显示对照](docs/功能与测试状态.md)。
- **4K 59.94P／50P** 可在视频菜单选择。建议先短录并回放，检查画面和写卡情况。[视频测试记录](docs/v25交接.md)

## 常见问题

**开机后找不到 RA 和 FC？** 先检查卡的格式和两个 BIN 的位置，再确认后拨轮已向内按下。只转动拨轮无法触发扩展。

**如何反馈对焦问题？** v34 会将 AF 诊断日志写入 SD 卡。请在 [Issues](https://github.com/xlxsui/gfx100s-firmware/issues) 中附上版本、检测设置、复现步骤和相关日志。

## 开发与致谢

[v34 构建说明](docs/v34.md#构建与验证) · [XP4 人脸检测](https://github.com/xlxsui/fuji-xp4-face) · [Open Gate 视频研究](research/video/README.md) · [上游与许可](UPSTREAM.md)

感谢 [@DearShokaku](https://github.com/DearShokaku) 在 [PR #1](https://github.com/xlxsui/gfx100s-firmware/pull/1) 中提供视频读出、RAW 缓冲和 ISP 到录像器的离线核验工具与测试，为 4:3 Open Gate 研究提供了可复现的依据。感谢 [FujiMod](https://github.com/justjake/fujimod) 的 SD 快速启动工作和 [moeKiwiSAMA](https://github.com/moeKiwiSAMA/gfx100s-emulator) 的 GFX100S 模拟器。

[AF5 RC1 可选模块、构建与对照结果](docs/AF5-RC1.md) · [PR #5 数码裁切和 R2 Lite 研究](docs/数码裁切与V1.8人眼优化.md)

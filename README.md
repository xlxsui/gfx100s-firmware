# FUJIFILM GFX100S · R35 SD 扩展

**简体中文** · [English](README.en.md) · [下载构建工具 ZIP](https://github.com/xlxsui/gfx100s-firmware/archive/refs/heads/main.zip) · [版本记录](CHANGELOG.md)

适用于 **GFX100S 机身固件 2.13**。用原厂 DAT 在电脑生成两个启动文件，复制到 exFAT SD 卡。组合键开机运行扩展，普通开机回到原厂系统。

R35 集成测试版新增双引擎对焦、猫狗识别、四档实时裁切、触控 LUT 和 RGB 曲线。录像加入单次对焦修复，无线联机传图采用 P10。开发者工具单独收录在 [GXO1](research/wifi-ota-hil/)。

## 拍摄功能

| 功能 | 操作与效果 |
|---|---|
| 人脸与人眼 | 打开原厂脸部与眼睛识别，在 AF/MF 设置第 2 页的 AF ENGINE 选择 XP4 ENHANCED 或 AI NEURAL NET。开机默认 XP4，切换保存在本次会话。保留左眼、右眼及自动选择 |
| AI 主体 | AI SUBJECT 选择 HUMAN 或 CAT / DOG。人物模式由 AI 找脸，再结合精细眼搜索复核眼位。连续稳定后减少 AI 复核次数 |
| LiveCrop | 将 Fn 设为「景深预览」。照片 P/S/A/M、L 4:3、关闭 35mm 格式，短按循环切换全幅与 80M、60M、40M、24M 四档。取景实时放大，JPEG 与拍后回显跟随裁切，RAF 保留全幅 |
| 胶片模拟 | 在图像质量设置或 Q 菜单选择 REALA ACE、FORTE CHROME。FC 使用项目拟合参数，本版放大了 Q 菜单图标 |
| 自定义 3D LUT | 照片取景下滑选表，点击目录名切换分类。图像质量设置 → CUSTOM 3D LUT 可选仅预览或同时应用于 JPEG，并可调节强度 |
| RGB 曲线 | 照片取景左滑，分通道编辑曲线。重新开机后需重新设置 |
| Open Gate 4:3 | 视频设置 → 摄像模式 → OG。3840×2880 可选 29.97P、23.98P，3200×2400 可选 59.94P、50P |
| 4K 高帧率 | 3840×2160 可选 59.94P、50P。S6 改善录像半按响应、合焦提示和松手后补焦，C4 改善部分 OG 待机焦位漂移 |
| 无线传图 | 沿用机身无线联机和 CameraSync（相机同步）工作流。P10 根据发送进度调整传输窗口 |
| HYB2 快启 | 从机身读取基础程序，SD 卡提供扩展差分。开发调试服务在拍摄版中关闭 |

## 三步启动

1. [下载项目 ZIP](https://github.com/xlxsui/gfx100s-firmware/archive/refs/heads/main.zip) 并解压，安装 [Python 3.11 或更高版本](https://www.python.org/downloads/)。从[富士固件页](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx100s/)取得 **2.13**，放在项目的 `inputs/GXUP0004.DAT`。
2. 在解压后的项目根目录打开终端。Windows 运行 `python scripts/build_r35.py`，macOS / Linux 运行 `python3 scripts/build_r35.py`。只用 Python 标准库，可离线构建。
3. 备份卡内资料，把 **`sd/r35/FFINIT.BIN` 和 `sd/r35/FFBOOT.BIN`** 成对复制到 **exFAT 卡根目录**，原厂 DAT 留在电脑。关机插入卡槽 1，**向内按住后拨轮和 AF-ON，再开机**。进入取景后松手，在 AF/MF 第 2 页查看 AF ENGINE。等写卡结束后关机，普通开机即可退出。

### 试用 LUT

在项目根目录运行 `python scripts/example_luts.py`（macOS / Linux 用 `python3`），将生成的 `sd/r35/LT6` 文件夹复制到卡根目录。取景下滑选择 LT6 中的 MONO 或 WARM。先用 DISPLAY ONLY 预览，选 STILLS + DISPLAY 后再拍摄即可写入 JPEG。

也可自备 33 阶文本 LUT，使用简短英文文件名和 `.CUB` 后缀。LT1 至 LT5 显示品牌分类，LT6 起可放个人预设。公开包提供生成示例的脚本，内测卡上的 64 款第三方及拟合预设另行管理。

## 测试与已知问题

- S6 视频 AF-S 五档远近双向切换实测 10/10 合焦。**OG 50P、59.94P 的 AF-C 仍可能失焦或半按无响应**。重要场景先试录并放大回看。
- 裁切档复用构图辅助线设置。2× 标识为 24M，L 4:3 实际输出 5824×4368。AI 识别请开启脸眼检测并关闭影棚省电。
- 请使用 exFAT。遇到启动或菜单问题请看 [SD 卡准备与恢复](docs/SD卡准备.md)。[提交反馈](https://github.com/xlxsui/gfx100s-firmware/issues)时写明版本、镜头、卡、拍摄模式、帧率、对焦设置及复现步骤。

[R35 操作与实测](docs/R35.md) · [开发源码](research/r35/) · [无线调试 PR #6](https://github.com/xlxsui/gfx100s-firmware/pull/6) · [上游与许可](UPSTREAM.md) · [R34 归档](docs/R34.md)

## 社区致谢

| 贡献者 | 贡献 |
|---|---|
| [joker08267](https://github.com/joker08267/gfx100s-autonomous-ai-af) · @紫药 | 人像与猫狗 AI、R2 Lite、早期裁切及状态标识 |
| [irves3h](https://github.com/xlxsui/fuji-xp4-face/pull/2) · @l00. | XP4 网格搜索与 AF5 推理优化 |
| [YuYue1208](https://github.com/YuYue1208/gfx-cinema-firmware) · @FormulaX | Open Gate 初始实现 |
| [kevin-hoomes](https://github.com/kevin-hoomes/GFX100S-3000LUT) · @明哥的自装日记 | 3000LUT、触摸选表、RGB 曲线 |
| [Cieo233](https://github.com/xlxsui/gfx100s-firmware/pull/6) · @Qin | GXO1 无线调试、遥测和真机自动化 |
| [Zane0227](https://github.com/Zane0227/GFX100S-LiveCrop) | LiveCrop 实时取景与原生 JPEG 裁切 |
| [YutingXu](https://github.com/YutingXu/GFX100SFirmwarePatch) | 自定义 LUT 基础实现与混合启动研究 |
| [DearShokaku](https://github.com/xlxsui/gfx100s-firmware/pull/1) | 视频读出与 4K 缓冲研究 |
| [FujiMod](https://github.com/justjake/fujimod) · [moeKiwiSAMA](https://github.com/moeKiwiSAMA/gfx100s-emulator) | SD 装载器与模拟器 |

感谢参与实测、提供样片和复现问题的每一位使用者。

## 免责声明与许可

**本地生成的 SD 启动文件仅限研究使用。请在生成后 24 小时内删除电脑和 SD 卡中的 `FFINIT.BIN` 与 `FFBOOT.BIN`。**

本项目为独立社区实验。测试前请备份照片和机身设置，并使用备用卡试录。使用者自行承担设备异常、设置变化或数据丢失的风险。项目代码的许可、保修与责任条款见 [GPL 第 11、12 条](LICENSE)。

![GFX100S R35 · SD Extension](docs/images/r35/cover.png)

<p align="center">
  <a href="https://github.com/xlxsui/gfx100s-firmware/archive/refs/heads/main.zip"><b>下载构建包 ↓ ZIP</b></a>　·　
  <a href="#三步启动">三步启动</a>　·　
  <a href="docs/R35.md">实测数据</a>　·　
  <a href="CHANGELOG.md">更新记录</a>　·　
  <a href="README.en.md">English</a>
</p>

## GFX100S 拍摄扩展　·　R35 集成测试版

在 **GFX100S 2.13** 上用 SD 卡启动。拍人像可以切换 XP4 和 AI 对焦，拍照片可以直接裁出 JPEG、保留全幅 RAW，拍视频可以录制最高 59.94p 的 4:3 Open Gate。普通开机回到原厂系统。

| 对焦引擎 | AI 识别主体 | LUT 预览与强度 |
|:---:|:---:|:---:|
| ![XP4 增强与 AI 切换](docs/images/r35/engine.png) | ![人物与猫狗切换](docs/images/r35/subject.png) | ![照片 LUT 设置](docs/images/r35/lut.png) |

<sub>模拟器菜单截图，点击可查看大图。</sub>

## 三步启动

**01　准备原厂文件**

解压上方构建包，安装 [Python 3.11 或更高版本](https://www.python.org/downloads/)。从[富士 GFX100S 固件页](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx100s/)取得 **2.13**，将文件放到 `inputs/GXUP0004.DAT`。

**02　在电脑上生成启动文件**

在解压后的项目根目录打开终端，按系统运行一条命令。只用 Python 标准库，支持离线构建。

| Windows | macOS / Linux |
|---|---|
| `python scripts/build_r35.py` | `python3 scripts/build_r35.py` |

**03　复制到卡，组合键开机**

备份卡内资料和机身设置。从 `sd/r35/` 将 **FFINIT.BIN** 和 **FFBOOT.BIN** 一起复制到 **exFAT 卡根目录**，DAT 留在电脑。关机插卡槽 1。

> **向内按住 <kbd>后拨轮</kbd> ＋ <kbd>AF-ON</kbd>，再开机**。进入取景后松手。<br>
> 打开 **AF/MF 设置 → 第 2 页**，看到 **AF ENGINE** 即已启动。<br>
> 退出时等写卡结束后关机，再正常开机。

[SD 卡准备与菜单恢复](docs/SD卡准备.md)　·　[旧版 R34 构建](docs/R34.md)

## 拍照

### 对焦　/　人物与宠物

打开机身的脸部与眼睛识别，关闭影棚省电。在 **AF/MF 设置 → 第 2 页 → AF ENGINE** 切换引擎。

| 拍摄对象 | 菜单选择 | 工作方式 |
|---|---|---|
| 日常人像 | **XP4 ENHANCED** | 每次开机默认。XP4 硬件检测配合 AF5 补搜 |
| AI 人像 | **AI NEURAL NET** → **AI SUBJECT** → HUMAN | AI 找脸，再精细搜索眼位。跟踪稳定后减少复核次数 |
| 猫狗 | **AI NEURAL NET** → **AI SUBJECT** → CAT / DOG | 切换到动物模型 |

拍人像时，自动选眼、左眼和右眼优先仍由机身菜单控制。切换引擎或主体后会重新跟踪。

### LiveCrop　/　取景时决定构图

将 Fn 设为「景深预览」，选择照片 P/S/A/M、L 4:3，关闭 35mm 格式模式。每短按一次 <kbd>Fn</kbd> 切换一档。

**全幅　→　80M　→　60M　→　40M　→　24M　→　全幅**

用 **RAW + FINE** 拍一张，取景、回显和 JPEG 都按所选范围裁切，RAF 保留完整画面。裁切档位复用构图辅助线设置。2× 档显示 24M，实际输出 5824 × 4368。[查看各档尺寸](docs/R35.md#照片)

### 色彩　/　胶片模拟、3D LUT 与曲线

- **按 <kbd>Q</kbd>** 或进入图像质量设置，选择 REALA ACE 或 FORTE CHROME。FC 使用项目拟合参数，R35 放大了快捷菜单图标。
- **照片取景下滑** 选择 LUT，点目录名切换分类。在「图像质量设置 → CUSTOM 3D LUT」调整强度。选 `DISPLAY ONLY` 仅预览，选 `STILLS + DISPLAY` 同时应用到 JPEG。
- **照片取景左滑** 编辑 RGB 各通道曲线，重启后需重新设置。

<details>
<summary><b>试用 MONO 和 WARM，或导入自己的 LUT</b></summary>

在项目根目录执行 `python scripts/example_luts.py`（macOS / Linux 用 `python3`）。将生成的 `sd/r35/LT6` 整个文件夹复制到卡根目录，下滑选择 LT6 中的 MONO 或 WARM。

自备 LUT 使用 33 阶文本格式、简短英文文件名和 `.CUB` 后缀。LT1 至 LT5 显示品牌分类，LT6 起可放个人预设。构建包提供示例生成脚本，内测用的 64 款预设另行管理。

</details>

## 录像

| 模式 | 分辨率 | 帧率 |
|---|---:|---:|
| Open Gate · 4:3 | 3840 × 2880 | 29.97p / 23.98p |
| Open Gate · 4:3 | 3200 × 2400 | 59.94p / 50p |
| UHD 4K · 16:9 | 3840 × 2160 | 59.94p / 50p |

在 **视频设置 → 摄像模式 → OG** 选择 Open Gate。需要上下构图空间时选 4:3，需要直接交付横屏时选 16:9。

**视频 AF-S**　S6 调整了半按响应、合焦提示和松手后补焦。五档远近双向实测 **10 次全部合焦，中位耗时 1.61 秒**。C4 改善了部分 OG 待机焦位漂移。[逐档测试记录](docs/R35.md#视频对焦)

> **已知问题**　OG 50p / 59.94p 录像时，AF-C 仍可能失焦或半按无响应。重要场景请先试录并放大回看。

## 无线传图与开发

**传照片**　按机身无线联机方式连接 CameraSync（相机同步），先拍一张 JPEG 检查接收。P10 根据发送进度调整传输窗口。

**开发调试**　HYB2 快启从机身读取基础程序，从 SD 卡加载差分。拍摄版默认关闭调试服务，开发者可单独使用 [GXO1 无线调试与遥测](research/wifi-ota-hil/)。

[模块源码](research/r35/)　·　[无线调试 PR #6](https://github.com/xlxsui/gfx100s-firmware/pull/6)　·　[上游与许可](UPSTREAM.md)　·　[提交问题](https://github.com/xlxsui/gfx100s-firmware/issues)

反馈时请附上版本、镜头、卡、拍摄模式、帧率、对焦设置和复现步骤。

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

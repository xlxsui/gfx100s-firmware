# 上游与版本

| 内容 | 来源 | 固定版本／许可 |
| --- | --- | --- |
| XP4 FFINIT模板与Fast读取程序 | https://github.com/justjake/fujimod | `ceeedba2bed2489fcaef7bc3927ed3ede88869a0`，GPL-2.0-only |
| 本项目首版RA／FC | GFX100S研究工作区 | `9a2aa75a`，RA＋FC v3 |
| 独立眼搜索优化 | GFX100S研究工作区 | `3229488e`，眼搜索优化v1 |
| 人眼对焦与4K高帧率v25 | GFX100S研究工作区 | `ba2b7f6a`，主项目v25源码与发行配方 |
| 模拟器阶段验收 | https://github.com/moeKiwiSAMA/gfx100s-emulator | v0.3.1及研究适配，MIT；首版构建使用Python工具 |

`third_party/fujimod/`保存实际使用的固定版生成载荷、布局JSON、相关Rust实现与GPL许可。Python版DDR重定位和Fast安装参照该版本的`crates/recovery/src/xp4.rs`及`xp4/sd_card_fast_read.rs`移植。

原厂DAT来自富士官方固件下载，由使用者提供。RA标题底板来源为GFX100S II 1.22资源；FC标识参考富士官方样式；FC现有表来自研究阶段对公开样张及Capture One配置的参数拟合。资源细项见 [assets/README.md](assets/README.md)。

## R34 来源

- 集成测试基准来自研究主工程提交 `8e8e4281` 对应的 R34 SD 包，应用页差分以 2.13 DAT 为输入基准，详见 [R34](docs/R34.md)。
- 视频读出研究来自 [DearShokaku 的 PR #1](https://github.com/xlxsui/gfx100s-firmware/pull/1)。OG 初版移植自 [YuYue1208 的 GFX Cinema 模块](https://github.com/YuYue1208/gfx-cinema-firmware/tree/53a7eefb6d7a97031571bdba938b8e19c1b234f4)，沿用 GPL-2.0。后续增加高速 4:3 读出、录像缓冲与 AF 调度。
- 数码裁切及 R2 Lite 来自 [joker08267 的 PR #5](https://github.com/xlxsui/gfx100s-firmware/pull/5)。AF5 参考 [irves3h 的二维搜索](https://github.com/xlxsui/fuji-xp4-face/pull/2)，详见 [RC4](docs/AF5-RC1.md)。

## R35 新增来源

| 模块 | 上游与版本 | 仓库内适配 |
|---|---|---|
| 人像、宠物、标牌 | [joker08267](https://github.com/joker08267/gfx100s-autonomous-ai-af/tree/95ce719) 95ce719 | 双引擎、眼位复核、稳定降频，保留权重与上游署名 |
| LiveCrop | [Zane0227](https://github.com/Zane0227/GFX100S-LiveCrop/tree/0f626e8) T7.1 | 增加 80M、四档 JPEG 与回显 |
| 色彩与 HYB2 | [YutingXu](https://github.com/YutingXu/GFX100SFirmwarePatch) 0.2、[kevin-hoomes](https://github.com/kevin-hoomes/GFX100S-3000LUT) 5c5c5c8 和 22ef56e | 读卡、曲线、触控、品牌显示与装载布局适配 |
| GXO1 | [Qin / Cieo233，PR #6](https://github.com/xlxsui/gfx100s-firmware/pull/6) 79fcad8、20c0f5e | 保留原提交，另附 R35 开发主机工具 |

相关集成代码沿用 [GPL v2](LICENSE)。各源文件原有版权及第三方许可继续适用。LUT 示例由本项目的数学变换生成。

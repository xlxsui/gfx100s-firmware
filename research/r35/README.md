# R35 开发资料

普通使用者请按[首页](../../README.md)构建。拍摄包以 Crop80-Q1 为参考。仓库同时包含可复现该包的差分和独立模块源码。下表列出每部分的构建边界。

| 目录 | 内容 |
|---|---|
| ai | 双核模型、人物及动物权重、双引擎分派和稳定眼位复核 |
| color | 读卡任务、LUT 强度、手势、品牌文件名映射及 RGB 曲线 |
| crop | 四档取景、JPEG 尺寸、回显、Fn 和状态标识 |
| transfer | P10 无线传图核心和各代共享逻辑 |
| video | S6/C4 录像对焦分派、选窗、等待、合焦提示及漂移修正 |
| boot | HYB2 的应用布局适配 |
| gxo | 本地面板、无线日志解读、截图及自动化主机工具 |

## 本地生成与开发

- `python scripts/build_r35.py` 从用户的 DAT 提取 DDR 和装载器，用原厂应用同址指令恢复 HYB2 记录，组装快读入口和扩展段。只写输出目录。支持 `--dat` 和 `--output`。历史 R34 构建命令继续保留。
- 维护者使用 `python scripts/export_r35.py 原厂DAT 已验证的HYB2目录` 更新差分。该操作替换仓库的 R35 发布资源并在 .build 下复建。输入目录应含本布局的完整参考文件对。
- 将 Clang、LLD、llvm-objcopy 加入 PATH 后运行 `python research/r35/check_arm.py`。本版使用 Android NDK 27.3.13750724。并行编译 29 个单元，链接 dual、touch、badge。测试只使用 GXO1 示例配置。ELF 写入 .build/arm35。
- 视频开发对照需 keystone-engine 和开发者的 P10、S6C4 两份未打包 RAM 映像。运行 `python research/r35/video/s6c4.py P10输入 S6C4参考` 对比完整应用。
- 模块编译与发版差分分开维护。修改 C 或汇编后，需重新集成、测试并导出差分才能改变用户构建结果。仓库提供上述模块级编译与发布复建，完整实验室镜像集成环境仍在开发工作区。

## 无线开发

[PR #6 原始框架](../wifi-ota-hil/README.md)提供相机侧代码、主机服务、构建示例与遥测。先阅读其目录和依赖说明。R35 额外工具的入口为 `python research/r35/gxo/gxo_hub.py --help` 和 `python research/r35/gxo/camera_cli.py --help`。截图转换用 NumPy 和 Pillow。

开发者需自行准备兼容的相机端调试映像、对应的本地配对配置及发布目录。主机适配读取用户主目录 .gfx-r35 下的 pair.key、releases，服务令牌和日志留在本机。普通拍摄版仅含 P10 传图。开发服务和拍摄版分别测试，仓库没有预配的相机或共享密钥。

[上游、版本及署名](../../UPSTREAM.md)

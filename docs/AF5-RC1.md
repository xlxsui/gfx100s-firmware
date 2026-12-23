# GFX100S AF5 RC3 与可选三档裁切 · 可选 SD 模块

基于 R15 Open Gate Movie 完整功能版，保留 RA、FC、原有视频规格、第四窗、tracking19 和原厂镜头控制。RC2 可选接入 PR #5 的裁切模块，独立 HDR 补丁仍保留为研究路径。其原始 R2 脚本使用的 0x008A0000 属于字体加载区，AF5 另行分配代码和常量。


## AF5 RC3 中心网络

采用 irves3h 的 [XP4 PR #5](https://github.com/xlxsui/fuji-xp4-face/pull/5) 快速点积。对具备 DSP 扩展的 ARM 目标启用四路点积，显式对齐权重与激活缓冲。单通道首层使用标量计算，定义 AF5_SCALAR 可在编译时切回完整标量内核。沿用原有补搜调度、阈值及眼点处理。

Cortex-A7、Clang -Os 的 ARM 指令回放中，128 窗单次中心预测从 1,340,166 条降至 1,262,249 条，160 窗从 1,315,590 条降至 1,237,673 条。代码增加 88 字节，工作区大小保持不变。

## RC2 起可用的机内裁切

拍照模式将 Fn 设为「景深预览」。短按循环切换关闭 → 60MP → 40MP → 24MP → 关闭。取景器与背屏显示居中框线，主 JPG 和拍后预览使用裁切视野，RAF 保留完整视野。三个档位表示取景区域的约计像素，JPG 输出尺寸由相机画质设置决定。

裁切复用构图辅助线显示开关和类型。拍摄前先查看框线，原有九宫格、24 格或高清构图设置可能直接选中对应档位。需要全幅时关闭构图辅助线。切回 RC1 前可记下原有设置并恢复。

## 构建

输入为本地 v35-r15-og-movie-native 构建目录下的 selected，包含未压缩的 FFBOOT.BIN 和安装 Fast 前的 FFINIT.BIN。公开 v34 入口仍然生成 v34。R15 底包由本地完整工程提供。

~~~powershell
python -m pip install -r requirements-dev.txt
python scripts/build_af5.py <R15原生目录>/selected sd/af5 --clang clang
python scripts/build_af5.py <R15原生目录>/selected sd/af5-rc3-crop --digital-crop --clang clang
$env:AF5_CLANG = 'clang'
python -m unittest discover -s tests
~~~

启用裁切后，构建器对合成镜像运行 Unicorn ARM32 回归，覆盖 JPEG 取景区域、缩放参数、四个框线入口、Fn、拍后回放及 35mm、普通 4K 的缩放路径。实机回归优先对照四档 RAW＋JPG、边缘对焦和拍后回放，再切换视频拍摄。

程序读取派生 RAM 镜像，编译 ARM C，确认三个原指令后接入调度、姿态掩码和候选池尾调用，再用 Fast 打包器生成两个 BIN。代码使用 0x0085C000 至 0x00860000 前的空白区，常量与状态使用 AF3 预留尾部 0x04AC0000 起的 RAM。测试用合成镜像执行接点。原始检测结果优先，只有新增的定向复核帧才筛掉与热图无关的候选。

## 回放记录

原始观测采用 V34，统一经过 V1.9 AF-C。B 组执行编译后的 AF5 状态机和眼搜索函数，定向窗复用预计算 XP4 结果。照片每张 80 轮，连续至少 5 轮命中为稳定，AF 点相对目标中心向右 16、向上 12 像素。视频固定中心点，1760 帧中 1520 帧标注目标。未匹配帧统计至少有一个框与所有已标注脸重叠不足的轮次。

|测试|基线稳定命中|AF5 稳定命中|有效眼帧变化|未匹配帧变化|
|---|---:|---:|---:|---:|
|侧脸 84 张|24|42|635 → 670|1408 → 1406|
|人像 340 张|319|324|20386 → 20440|1984 → 1982|
|视频按脸帧统计|1055|1055|1049 → 1049|214 → 214|

模拟器完成虚拟 SD 冷启动和 AF-C、AF-S、AF-C 半按切换。真机回归重点为换人、关闭后重开检测、半按持续跟踪、录像与回放。

[通用算法和测试](https://github.com/xlxsui/fuji-xp4-face/tree/main/firmware/af5) 与本目录核心源码同步。热图内核及权重来自 joker08267 的 [PR #5](https://github.com/xlxsui/gfx100s-firmware/pull/5)，独立中心回归网络使用 WIDER FACE 训练。

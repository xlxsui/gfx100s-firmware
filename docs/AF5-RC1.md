# GFX100S AF5 RC1 · 可选 SD 模块

基于 R15 Open Gate Movie 完整功能版，保留 RA、FC、原有视频规格、第四窗、tracking19 和原厂镜头控制。PR #5 的数码裁切和独立 HDR 补丁保留为单独研究路径。其原始 R2 脚本使用的 0x008A0000 属于字体加载区，AF5 另行分配代码和常量。

## 构建

输入为本地 v35-r15-og-movie-native 构建目录下的 selected，包含未压缩的 FFBOOT.BIN 和安装 Fast 前的 FFINIT.BIN。公开 v34 入口仍然生成 v34。R15 底包由本地完整工程提供。

~~~powershell
python scripts/build_af5.py <R15原生目录>/selected sd/af5 --clang clang
$env:AF5_CLANG = 'clang'
python -m unittest discover -s tests
~~~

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

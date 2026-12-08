# SD 构建输出

默认完整版输出在 `ra-fc-eye/`，包含 RA、FC、眼搜索优化、AF 日志和快速加载。把其中 `FFINIT.BIN` 与 `FFBOOT.BIN` 复制到 **exFAT** 卡根目录，启动步骤见项目 README。

`manifest.json` 记录版本与实际模块。开发时指定其他配置会输出到对应子目录；对外下载统一提供完整版。

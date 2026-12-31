## SkycMedia v3.50.1 - Pre-release

### 本次更新中做出了下列优化：

- 安装包内置 ffmpeg，YouTube 下载合并 H.264 + AAC 的 MP4 不再依赖系统是否单独安装 ffmpeg
- yt-dlp 命令行下载忽略用户目录里的配置文件，避免个人配置干扰下载
- 无 ffmpeg 时显示缺少 ffmpeg 的中文提示，不再显示晦涩的英文格式错误

### 本次更新中修复了下列问题：

- 修复 YouTube 下载提示「Requested format is not available」导致无法下载的问题
- 修复打包版缺少 ffmpeg 导致只能拿到分轨视频时下载失败的问题

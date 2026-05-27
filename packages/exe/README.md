# subtitle-pipeline-exe

这是本地 EXE 项目的打包目录。

EXE 面向 Windows 桌面软件落地，负责把字幕流水线做成可双击运行的工具。

## 包含内容

- GUI 启动入口
- 共享核心库
- 运行时需要的提示词模板
- Windows 打包脚本

## 构建

从仓库根目录运行：

```powershell
.\packages\exe\build.ps1
```

输出目录：

```text
packages\exe\dist\SubtitlePipeline\
```

如需修改 EXE 默认工作区，可设置：

```powershell
$env:SUBTITLE_PIPELINE_WORKSPACE="D:\SubtitleProjects"
```

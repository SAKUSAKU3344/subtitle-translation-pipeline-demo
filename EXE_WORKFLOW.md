# 本地 EXE 项目

这是给 Windows 桌面软件使用的项目，不是 Codex 工作流。

EXE 的目标是做成可以交付、双击运行的本地工具。它有自己的界面、导入素材、项目管理、术语表编辑、翻译结果查看和打包流程。

## 运行 GUI

在仓库根目录运行：

```powershell
.\run_gui_here.bat
```

或者：

```powershell
py -3.13 .\subtitle_pipeline_gui.py
```

## 打包 EXE

```powershell
.\packages\exe\build.ps1
```

输出目录：

```text
packages\exe\dist\SubtitlePipeline\
```

## EXE 的定位

EXE 是脱离 Codex 的落地软件，所以它不能依赖 Codex 对话环境里的判断能力。它应把可复用的机械步骤产品化：

- 导入字幕和视频
- 初始化项目目录
- 提取字幕文本
- 合并文本
- 术语表编辑
- 本地化术语表管理
- 金额换算
- 生成翻译包
- 拆分翻译结果
- QA 检查
- 打包分发

## 与 Codex 工作流的边界

不要把 Codex 工作流的说明写进 EXE 项目，也不要把 EXE 的落地软件说明写进 Codex 工作流。

两者只共享 `packages/core` 的底层处理能力。

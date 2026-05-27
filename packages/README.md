# Packages

这个目录只说明代码结构，不说明业务流程。

```text
packages\core\   共享字幕处理核心
packages\agent\  Codex 工作流命令入口
packages\exe\    Windows EXE 打包入口
```

## core

`core` 放两套项目都需要的确定性处理能力：

- 初始化项目目录
- 提取字幕正文
- 合并文本
- 生成实体本地化输入
- 应用本地化术语表
- 术语替换
- 金额换算
- 生成翻译包
- 拆分翻译结果
- QA 检查
- 素材索引

## agent

`agent` 是 Codex 项目的命令入口。它负责把项目整理到 Codex 可以继续处理的状态，并生成：

```text
07_QA检查\codex_state.json
07_QA检查\codex_handoff.md
07_QA检查\video_review_plan.md
04_术语替换后\translation_payload_codex_compact.txt
```

常用命令：

```powershell
.\run_codex_here.bat auto
.\run_codex_here.bat new 项目名
.\run_codex_here.bat run .\projects\项目名
```

## exe

`exe` 是本地桌面软件项目的入口。它负责 GUI 和 Windows 可执行文件打包。

# Subtitle Translation Pipeline Demo

短剧字幕 AI 本地化流水线 demo。这个仓库是作品集展示版，所有示例字幕、角色和项目内容均为虚构数据，不包含任何公司素材、客户素材或真实业务文件。

## Why This Project Exists

我不是传统软件工程师出身，而是一线日语本地化和短剧内容从业者。

在实际工作中，我发现通用翻译软件很难顺手解决短剧本地化里的几个重复痛点：

- 多集字幕需要反复提取、合并、拆分和检查
- 角色名、称呼、公司名、地名容易在长文本里漂移
- 中国短剧如果直接机翻成日语，会保留大量日本观众不自然的语境
- 金额、身份关系、职场压迫感和剧情爽点需要按日本本地语境重建
- AI 翻译后仍需要人工 QA 和可追踪的交付文件

所以我在不占用公司开发资源的情况下，借助 OpenAI Codex 把自己的工作路径和本地化经验沉淀成了这个可运行工具。它更像是“业务经验蒸馏成软件”，而不是传统意义上的炫技项目。

## What It Demonstrates

这个 demo 重点展示三种能力：

1. 业务流程拆解  
   把短剧字幕翻译拆成素材导入、文本提取、术语管理、本地化、翻译包、结果拆分和 QA 检查。

2. AI 工作流设计  
   让 Codex / 大模型处理判断型任务，如角色关系、称呼规则、术语一致性、日本语境重构和翻译提示词组织。

3. 可运行工具落地  
   提供命令行流水线、Windows GUI、EXE 打包入口和示例项目，便于从个人流程迁移到团队使用。

## Core Features

- SRT / ASS / TXT 字幕文本提取
- 多文件合并为 AI 翻译包
- 术语表和角色表管理
- 人名、称呼、组织、金额等日本本地化规则沉淀
- 翻译返回文本拆分
- 文件边界和数量 QA 检查
- Windows GUI 原型
- PyInstaller EXE 打包入口
- Codex 接手说明文档

## Repository Structure

```text
packages/core/        Shared subtitle processing core
packages/agent/       Codex-facing workflow helper
packages/exe/         Windows EXE packaging entry
prompts/              Translation, glossary, and video-reference prompts
projects/             Demo project and project template
subtitle_pipeline.py  CLI compatibility entry
subtitle_pipeline_gui.py
```

## Demo Project

The included demo project is:

```text
projects/demo_short_drama/
```

Useful files to inspect:

```text
00_原始字幕_srt_ass/demo_episode_01.srt
03_术语表/glossary.csv
03_角色与视频参考/characters.csv
04_术语替换后/translation_payload_quality.txt
05_AI翻译返回/translated.txt
06_拆分结果/demo_episode_01.txt
07_QA检查/qa_report.txt
```

The sample story is fictional. It is only used to demonstrate how the workflow preserves short-drama tension while converting names, relationships, organizations, and money into a Japanese-localized setting.

## Quick Start

Requires Python 3.13 on Windows.

```powershell
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama status
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama extract
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama merge
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama replace
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama payload
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama split
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama check
```

Run the GUI:

```powershell
.\run_gui_here.bat
```

Build the Windows EXE:

```powershell
.\packages\exe\build.ps1
```

## How I Would Explain This In An Interview

This is not a project where I claim to be a full-stack engineer.

The value is that I can identify a real production bottleneck, define the workflow clearly, use Codex to build a working prototype, test whether it solves the actual translation problem, and then iterate it into a reusable tool.

In an AI localization role, that means I can bridge language, content operations, and AI tooling instead of only doing manual translation.

## Privacy Notes

- No real client files are included.
- No company data is included.
- No API keys are included.
- Demo names, subtitles, and scenarios are fictional.

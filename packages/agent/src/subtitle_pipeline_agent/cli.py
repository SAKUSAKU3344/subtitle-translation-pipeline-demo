"""Codex-facing workflow entrypoint for the subtitle pipeline.

This entrypoint intentionally avoids external AI APIs. It prepares the local
project for a Codex session: deterministic pipeline steps run here, while video
understanding, glossary judgment, and final translation are handled by Codex in
the conversation.
"""

from __future__ import annotations

import contextlib
import argparse
import io
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[4]
_CORE_SRC = _REPO_ROOT / "packages" / "core" / "src"
if _CORE_SRC.exists():
    core_src = str(_CORE_SRC)
    if core_src not in sys.path:
        sys.path.insert(0, core_src)

from subtitle_pipeline_core import pipeline


VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}
SUBTITLE_SUFFIXES = {".srt", ".ass", ".ssa", ".txt"}


def _repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "prompts").exists():
            return parent
    return Path(__file__).resolve().parents[4]


def _projects_root() -> Path:
    return _repo_root() / "projects"


def print_status(project: Path) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        pipeline.status(project)
    return buffer.getvalue()


def _project_file(project: Path, *parts: str) -> Path:
    return project.joinpath(*parts)


def _files(folder: Path, suffixes: set[str] | None = None) -> list[Path]:
    if not folder.exists():
        return []
    items = [path for path in folder.iterdir() if path.is_file()]
    if suffixes is not None:
        items = [path for path in items if path.suffix.lower() in suffixes]
    return sorted(items, key=lambda path: pipeline.natural_sort_key(path.name))


def _count_csv_rows(path: Path) -> int:
    return len(pipeline.load_csv_dicts(path))


def _is_nonempty_file(path: Path) -> bool:
    return path.exists() and path.is_file() and path.stat().st_size > 0


def _detect_stage(project: Path) -> str:
    translated = _project_file(project, "05_AI翻译返回", "translated.txt")
    split_files = _files(_project_file(project, "06_拆分结果"), {".txt", ".ass", ".srt", ".ssa"})
    payload = _project_file(project, "04_术语替换后", "translation_payload_quality.txt")
    merged = _project_file(project, "02_合并给AI", "merged_for_ai.txt")
    source_subtitles = _files(_project_file(project, "00_原始字幕_srt_ass"), SUBTITLE_SUFFIXES)
    glossary = _project_file(project, "03_术语表", "glossary.csv")
    localized_glossary = _project_file(project, "03_术语表", "glossary_localized.csv")

    if split_files:
        return "complete_or_review"
    if _is_nonempty_file(translated):
        return "ready_to_split_check"
    if _count_csv_rows(localized_glossary) > 0 and _is_nonempty_file(payload):
        return "ready_to_translate"
    if _count_csv_rows(localized_glossary) > 0:
        return "ready_to_build_payload"
    if _count_csv_rows(glossary) > 0:
        return "needs_localization"
    if _is_nonempty_file(merged):
        return "needs_video_glossary_review"
    if source_subtitles:
        return "ready_to_extract"
    return "waiting_for_files"


def _next_action(stage: str) -> str:
    return {
        "waiting_for_files": "Ask the user to add subtitles and videos to the initialized project folders.",
        "ready_to_extract": "Run the Codex workflow to extract and merge source subtitles.",
        "needs_video_glossary_review": "Use Codex to inspect video/subtitles and create or refine glossary.csv before translation.",
        "needs_localization": "Localize glossary entities to Japanese setting, then re-run the workflow.",
        "ready_to_build_payload": "Run replacement and build the translation payload.",
        "ready_to_translate": "Translate translation_payload_codex_compact.txt in Codex, then save translated.txt.",
        "ready_to_split_check": "Re-run the workflow to split translated.txt and generate QA.",
        "complete_or_review": "Review 06_拆分结果 and 07_QA检查/qa_report.txt.",
    }.get(stage, "Inspect codex_handoff.md and continue from the listed next action.")


def _project_activity_time(project: Path) -> float:
    interesting_dirs = [
        _project_file(project, "00_原始字幕_srt_ass"),
        _project_file(project, "00_视频参考"),
        _project_file(project, "03_术语表"),
        _project_file(project, "05_AI翻译返回"),
    ]
    times = [project.stat().st_mtime] if project.exists() else []
    for folder in interesting_dirs:
        if not folder.exists():
            continue
        for path in folder.rglob("*"):
            if path.is_file():
                times.append(path.stat().st_mtime)
    return max(times) if times else 0.0


def _is_project_dir(path: Path) -> bool:
    return path.is_dir() and (path / pipeline.CONFIG_NAME).exists()


def find_auto_project(root: Path | None = None) -> Path | None:
    projects_root = root or _projects_root()
    if not projects_root.exists():
        return None
    candidates = [_project for _project in projects_root.iterdir() if _is_project_dir(_project)]
    if not candidates:
        return None
    actionable = [
        project for project in candidates
        if _detect_stage(project) not in {"complete_or_review", "waiting_for_files"}
    ]
    pool = actionable or candidates
    return max(pool, key=_project_activity_time)


def create_project(project_name: str, root: Path | None = None) -> str:
    projects_root = root or _projects_root()
    project = projects_root / project_name
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        pipeline.init_project(project, False)
        pipeline.copy_prompts(project, _repo_root())
        for path in write_codex_support_files(project):
            print(f"Codex 支持文件: {path}")
        print("")
        print("请把素材放到：")
        print(f"字幕 -> {project / '00_原始字幕_srt_ass'}")
        print(f"视频 -> {project / '00_视频参考'}")
        print("")
        print(f"放好后运行: .\\run_codex_here.bat run .\\projects\\{project.name}")
    return buffer.getvalue()


def write_codex_state(project: Path) -> Path:
    """Write a tiny machine-readable project state for future Codex turns."""
    qa_dir = _project_file(project, "07_QA检查")
    state_path = qa_dir / "codex_state.json"
    stage = _detect_stage(project)
    glossary = _project_file(project, "03_术语表", "glossary.csv")
    localized_glossary = _project_file(project, "03_术语表", "glossary_localized.csv")
    translated = _project_file(project, "05_AI翻译返回", "translated.txt")

    state = {
        "project": str(project),
        "stage": stage,
        "next_action": _next_action(stage),
        "commands": {
            "run_this_project": f".\\run_codex_here.bat run .\\projects\\{project.name}",
            "auto": ".\\run_codex_here.bat auto",
            "new_project": ".\\run_codex_here.bat new 项目名",
        },
        "source_subtitle_files": len(_files(_project_file(project, "00_原始字幕_srt_ass"))),
        "video_files": len(_files(_project_file(project, "00_视频参考"), VIDEO_SUFFIXES)),
        "extracted_text_files": len(_files(_project_file(project, "01_提取txt"), {".txt"})),
        "split_result_files": len(_files(_project_file(project, "06_拆分结果"))),
        "has_merged_text": _is_nonempty_file(_project_file(project, "02_合并给AI", "merged_for_ai.txt")),
        "has_glossary": _count_csv_rows(glossary) > 0,
        "glossary_rows": _count_csv_rows(glossary),
        "has_localized_glossary": _count_csv_rows(localized_glossary) > 0,
        "localized_glossary_rows": _count_csv_rows(localized_glossary),
        "has_quality_payload": _is_nonempty_file(_project_file(project, "04_术语替换后", "translation_payload_quality.txt")),
        "has_codex_compact_payload": _is_nonempty_file(_project_file(project, "04_术语替换后", "translation_payload_codex_compact.txt")),
        "has_translated_return": _is_nonempty_file(translated),
        "read_first": [
            str(state_path),
            str(_project_file(project, "07_QA检查", "codex_handoff.md")),
            str(_project_file(project, "07_QA检查", "video_review_plan.md")),
        ],
        "avoid_by_default": [
            str(_project_file(project, "prompts")),
            str(_project_file(project, "04_术语替换后", "translation_payload_quality.txt")),
        ],
    }
    pipeline.write_text(state_path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    return state_path


def write_video_review_plan(project: Path) -> Path:
    """Write a lightweight plan so Codex samples video instead of rereading everything."""
    output = _project_file(project, "07_QA检查", "video_review_plan.md")
    videos = _files(_project_file(project, "00_视频参考"), VIDEO_SUFFIXES)
    subtitles = _files(_project_file(project, "00_原始字幕_srt_ass"))
    lines = [
        "# Video Review Plan",
        "",
        "Use this file to keep video inspection focused. Do not inspect every frame unless the story is ambiguous.",
        "",
        "## Sampling Rule",
        "",
        "- First pass: opening, first major character interaction, middle conflict, late reversal, ending.",
        "- Look for age/gender, relationship, status difference, clothing, setting, props, screen text, and tone.",
        "- Record only information that changes localization or Japanese wording.",
        "",
        "## Source Pairs",
        "",
    ]
    if not videos and not subtitles:
        lines.append("- No video or subtitle files found yet.")
    else:
        count = max(len(videos), len(subtitles))
        for index in range(count):
            video = videos[index] if index < len(videos) else None
            subtitle = subtitles[index] if index < len(subtitles) else None
            lines.append(f"### Pair {index + 1}")
            lines.append(f"- Video: `{video}`" if video else "- Video: missing")
            lines.append(f"- Subtitle: `{subtitle}`" if subtitle else "- Subtitle: missing")
            lines.append("- Suggested review points: opening / 25% / 50% / 75% / ending")
            lines.append("")
    pipeline.write_text(output, "\n".join(lines).rstrip() + "\n")
    return output


def write_codex_compact_payload(project: Path) -> Path | None:
    """Write a shorter translation payload aimed at Codex context economy."""
    source = _project_file(project, "04_术语替换后", "replaced_for_translation.txt")
    if not source.exists():
        return None

    output = _project_file(project, "04_术语替换后", "translation_payload_codex_compact.txt")
    replacement_report = _project_file(project, "07_QA检查", "replacement_report.csv")
    currency_report = _project_file(project, "07_QA检查", "currency_conversion_report.csv")
    glossary_path = _project_file(project, "03_术语表", "glossary_localized.csv")
    if not glossary_path.exists():
        glossary_path = _project_file(project, "03_术语表", "glossary.csv")

    glossary_rows = {row.get("原文", "").strip(): row for row in pipeline.load_csv_dicts(glossary_path)}
    used_terms = []
    for report_row in pipeline.load_csv_dicts(replacement_report):
        original = report_row.get("原文", "").strip()
        try:
            count = int(report_row.get("替换次数", "0") or 0)
        except ValueError:
            count = 0
        if count <= 0:
            continue
        glossary_row = glossary_rows.get(original, {})
        used_terms.append({
            "original": original,
            "translated": report_row.get("译文", "").strip(),
            "type": glossary_row.get("类型", "").strip(),
            "note": glossary_row.get("备注", "").strip(),
            "count": count,
        })

    lines = [
        "# Codex Compact Translation Payload",
        "",
        "Translate the subtitle text to Japanese. Output only the final translated text with all file markers and ASS/SRT structure preserved.",
        "",
        "## Non-Negotiable Rules",
        "",
        "- Keep every `--- START OF FILE ... ---` and `--- END OF FILE ... ---` marker unchanged.",
        "- Preserve ASS/SSA timecodes, style fields, tags, and line order.",
        "- Translate only dialogue/text content, not file markers or timing metadata.",
        "- The story must read as happening in Japan; do not keep or restore Chinese names or Chinese setting unless explicitly required.",
        "- Keep Japanese subtitles concise: max 14 full-width characters per visual line, max 2 lines, use `\\N` inside ASS lines when needed.",
        "- Do not add explanations, Markdown, headings, or commentary in the answer.",
        "",
        "## Localization Reminder",
        "",
        "- Treat the story as happening locally in Japan.",
        "- Preserve plot function, power dynamics, class/status differences, conflict, payoff, and emotional intensity.",
        "- Currency conversion has already been applied.",
    ]

    if used_terms:
        lines.append("- Glossary replacement has already been applied for the terms listed below.")
    else:
        lines.append("- No glossary terms were applied yet. If names, relationships, or setting terms appear, inspect video/subtitles and finalize glossary before final translation.")
    lines.append("")

    if used_terms:
        lines.extend(["## Terms Hit In This Batch", ""])
        for item in used_terms:
            detail = f"- {item['original']} -> {item['translated']} ({item['count']}x)"
            extra = " / ".join(part for part in (item["type"], item["note"]) if part)
            lines.append(f"{detail}: {extra}" if extra else detail)
        lines.append("")

    currency_rows = pipeline.load_csv_dicts(currency_report)
    if currency_rows:
        lines.extend(["## Currency Already Converted", ""])
        for row in currency_rows:
            original = row.get("原文金额", "").strip()
            converted = row.get("日元金额", "").strip()
            count = row.get("替换次数", row.get("出现次数", "")).strip()
            if original and converted:
                suffix = f" ({count}x)" if count else ""
                lines.append(f"- {original} -> {converted}{suffix}")
        lines.append("")

    lines.extend(["## Text To Translate", "", pipeline.read_text(source).strip(), ""])
    pipeline.write_text(output, "\n".join(lines))
    return output


def write_codex_support_files(project: Path) -> list[Path]:
    """Refresh all small Codex guide files."""
    paths: list[Path] = []
    compact_payload = write_codex_compact_payload(project)
    if compact_payload:
        paths.append(compact_payload)
    paths.append(write_codex_state(project))
    paths.append(write_video_review_plan(project))
    paths.append(write_codex_handoff(project))
    return paths


def write_codex_handoff(project: Path) -> Path:
    """Write a small handoff file that tells Codex what to inspect next."""
    handoff = _project_file(project, "07_QA检查", "codex_handoff.md")
    merged = _project_file(project, "02_合并给AI", "merged_for_ai.txt")
    payload = _project_file(project, "04_术语替换后", "translation_payload_quality.txt")
    compact_payload = _project_file(project, "04_术语替换后", "translation_payload_codex_compact.txt")
    video_dir = _project_file(project, "00_视频参考")
    subtitle_dir = _project_file(project, "00_原始字幕_srt_ass")
    translated = _project_file(project, "05_AI翻译返回", "translated.txt")
    state = _project_file(project, "07_QA检查", "codex_state.json")
    video_plan = _project_file(project, "07_QA检查", "video_review_plan.md")

    videos = sorted([p for p in video_dir.iterdir() if p.is_file()], key=lambda p: pipeline.natural_sort_key(p.name)) if video_dir.exists() else []
    subtitles = sorted([p for p in subtitle_dir.iterdir() if p.is_file()], key=lambda p: pipeline.natural_sort_key(p.name)) if subtitle_dir.exists() else []

    lines = [
        "# Codex Workflow Handoff",
        "",
        f"- Project: `{project}`",
        f"- Stage: `{_detect_stage(project)}`",
        f"- Next action: {_next_action(_detect_stage(project))}",
        f"- Source subtitles: `{subtitle_dir}` ({len(subtitles)} files)",
        f"- Video references: `{video_dir}` ({len(videos)} files)",
        f"- State file: `{state}`",
        f"- Video review plan: `{video_plan}`",
        f"- Merged subtitle text: `{merged}`",
        f"- Codex compact payload: `{compact_payload}`",
        f"- Full quality payload: `{payload}`",
        f"- AI return target: `{translated}`",
        "",
        "## Read Order",
        "",
        "1. `07_QA检查/codex_state.json`",
        "2. `07_QA检查/codex_handoff.md`",
        "3. `07_QA检查/video_review_plan.md`",
        "4. Only then inspect merged text, glossary, video, or payload files as needed.",
        "",
        "## Codex Route",
        "",
        "Use Codex in the current workspace for the creative/intelligent steps:",
        "",
        "1. Inspect the video reference files directly when needed.",
        "2. Read `merged_for_ai.txt` and create or refine `03_术语表/glossary.csv`.",
        "3. Re-run this Codex workflow after glossary edits to rebuild the payload.",
        "4. Translate from `translation_payload_codex_compact.txt` inside Codex by default.",
        "   Use `translation_payload_quality.txt` only when the compact payload is insufficient.",
        "5. Save the returned text to `05_AI翻译返回/translated.txt`, then re-run this workflow for split/check.",
        "",
        "This route avoids rereading long prompts and full payloads unless the current stage requires them.",
    ]
    if videos:
        lines.extend(["", "## Videos", ""])
        lines.extend(f"- `{path}`" for path in videos)
    pipeline.write_text(handoff, "\n".join(lines) + "\n")
    return handoff


def run_pipeline(project: Path) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        pipeline.ensure_project(project)
        pipeline.init_project(project, False)
        pipeline.copy_prompts(project, _repo_root())
        pipeline.extract(project)
        pipeline.merge(project)
        pipeline.media_index(project)
        pipeline.glossary_for_localization(project)
        localized_json = project / "03_术语表" / "entity_localization.json"
        if localized_json.exists():
            pipeline.apply_localization(project, input_file=localized_json)
        pipeline.replace_terms(project)
        pipeline.build_compact_translation_payload(project)
        translated = project / "05_AI翻译返回" / "translated.txt"
        if translated.exists():
            pipeline.split(project, translated)
            pipeline.check(project, translated)
        for path in write_codex_support_files(project):
            print(f"Codex 支持文件: {path}")
        pipeline.status(project)
    return buffer.getvalue()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="subtitle-pipeline-codex")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", help="Print project status")
    p_status.add_argument("project", type=Path)

    p_run = sub.add_parser("run", help="Run the Codex local workflow steps")
    p_run.add_argument("project", type=Path)

    sub.add_parser("auto", help="Automatically choose the most recently active project and run it")

    p_new = sub.add_parser("new", help="Create a new Codex subtitle project")
    p_new.add_argument("name", help="Project name")

    p_handoff = sub.add_parser("handoff", help="Write the Codex handoff file")
    p_handoff.add_argument("project", type=Path)

    args = parser.parse_args(argv)

    if args.cmd == "status":
        print(print_status(args.project))
    elif args.cmd == "run":
        print(run_pipeline(args.project))
    elif args.cmd == "auto":
        project = find_auto_project()
        if project is None:
            print("没有找到已初始化项目。请先运行: .\\run_codex_here.bat new 项目名")
        else:
            print(f"自动选择项目: {project}")
            print(run_pipeline(project))
    elif args.cmd == "new":
        print(create_project(args.name))
    elif args.cmd == "handoff":
        for path in write_codex_support_files(args.project):
            print(path)

#!/usr/bin/env python3
"""
Subtitle translation pipeline helper.

This tool keeps the old workflow intact, but makes each step repeatable:
extract subtitle text, merge for AI, prepare entity localization, apply glossary
replacement, split AI output, and run simple QA checks.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Iterable


VERSION = "2.0.0"

BOUNDARY_START = "--- START OF FILE {name} ---"
BOUNDARY_END = "--- END OF FILE {name} ---"

PROJECT_DIRS = [
    "00_视频参考",
    "00_原始字幕_srt_ass",
    "01_提取txt",
    "02_合并给AI",
    "03_术语表",
    "03_角色与视频参考",
    "04_术语替换后",
    "05_AI翻译返回",
    "06_拆分结果",
    "07_QA检查",
]

CONFIG_NAME = "project_config.json"

DEFAULT_AI_CONFIG = {
    "enabled": False,
    "provider": "openai",
    "base_url": "https://api.openai.com/v1",
    "chat_path": "/chat/completions",
    "models_path": "/models",
    "api_key_env_var": "OPENAI_API_KEY",
    "auth_header_name": "Authorization",
    "auth_prefix": "Bearer ",
    "localization_model": "gpt-5.4-mini",
    "translation_model": "gpt-5.5",
    "temperature": 0.2,
    "max_completion_tokens": 12000,
}


@dataclass
class BoundaryBlock:
    name: str
    content: str


def natural_sort_key(value: str) -> list[object]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", value)]


def read_text(path: Path) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError("unknown", b"", 0, 1, f"Cannot decode {path}")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def ensure_project(project: Path) -> None:
    if not project.exists():
        raise SystemExit(f"找不到项目目录: {project}")
    for folder in PROJECT_DIRS:
        (project / folder).mkdir(parents=True, exist_ok=True)


def load_config(project: Path) -> dict:
    config_path = project / CONFIG_NAME
    if not config_path.exists():
        return {}
    return json.loads(read_text(config_path))


def save_config(project: Path, config: dict) -> None:
    write_text(project / CONFIG_NAME, json.dumps(config, ensure_ascii=False, indent=2))


def default_ai_config() -> dict:
    return dict(DEFAULT_AI_CONFIG)


def init_project(project: Path, force: bool = False) -> None:
    project.mkdir(parents=True, exist_ok=True)
    for folder in PROJECT_DIRS:
        (project / folder).mkdir(parents=True, exist_ok=True)

    config_path = project / CONFIG_NAME
    if force or not config_path.exists():
        config = {
            "project_name": project.name,
            "source_language": "auto",
            "target_language": "ja-JP",
            "style": "短剧字幕，口语自然，本地化但不改剧情信息",
            "currency_localization": {
                "enabled": True,
                "source_currency": "CNY",
                "target_currency": "JPY",
                "rate": 20,
            },
            "ai": default_ai_config(),
            "notes": "把参考视频放入 00_视频参考，SRT/ASS 放入 00_原始字幕_srt_ass，然后依次运行 extract / merge / localize-input / apply-localization / replace / split / check。",
        }
        write_text(config_path, json.dumps(config, ensure_ascii=False, indent=2))

    glossary_path = project / "03_术语表" / "glossary.csv"
    if force or not glossary_path.exists():
        glossary_path.write_text("原文,译文,类型,备注,是否锁定\n", encoding="utf-8-sig", newline="")

    characters_path = project / "03_角色与视频参考" / "characters.csv"
    if force or not characters_path.exists():
        characters_path.write_text(
            "角色原名,日语译名,性别/声线,身份关系,称呼规则,语气风格,备注\n",
            encoding="utf-8-sig",
            newline="",
        )

    video_notes_path = project / "03_角色与视频参考" / "video_notes.csv"
    if force or not video_notes_path.exists():
        video_notes_path.write_text(
            "文件名,时间点,人物/画面,字幕原文,翻译注意点\n",
            encoding="utf-8-sig",
            newline="",
        )

    print(f"项目已初始化: {project}")


def clean_ass_text(text: str) -> str:
    text = re.sub(r"\{[^}]*\}", "", text)
    text = text.replace(r"\N", "\n").replace(r"\n", "\n").replace(r"\h", " ")
    text = text.replace("\\N", "\n")
    return text.strip()


def extract_ass(path: Path) -> str:
    lines = read_text(path).splitlines()
    in_events = False
    fields: list[str] = []
    texts: list[str] = []

    for raw in lines:
        line = raw.strip("\ufeff")
        if line.strip().lower() == "[events]":
            in_events = True
            continue
        if in_events and line.startswith("[") and line.endswith("]"):
            break
        if not in_events:
            continue
        if line.startswith("Format:"):
            fields = [part.strip() for part in line.split(":", 1)[1].split(",")]
            continue
        if line.startswith("Dialogue:") and fields:
            payload = line.split(":", 1)[1].lstrip()
            parts = payload.split(",", len(fields) - 1)
            if len(parts) != len(fields):
                continue
            row = dict(zip(fields, parts))
            text = clean_ass_text(row.get("Text", ""))
            if text:
                texts.append(text)

    return "\n\n".join(texts).strip() + "\n"


def extract_srt(path: Path) -> str:
    content = read_text(path).replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", content.strip())
    texts: list[str] = []

    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if re.fullmatch(r"\d+", lines[0]):
            lines = lines[1:]
        if lines and "-->" in lines[0]:
            lines = lines[1:]
        if lines:
            texts.append("\n".join(lines))

    return "\n\n".join(texts).strip() + "\n"


def extract_plain_text(path: Path) -> str:
    return read_text(path).strip() + "\n"


def extract(project: Path) -> None:
    ensure_project(project)
    src = project / "00_原始字幕_srt_ass"
    out = project / "01_提取txt"
    supported = {".srt", ".ass", ".ssa", ".txt"}
    files = [p for p in src.iterdir() if p.is_file() and p.suffix.lower() in supported]
    files.sort(key=lambda p: natural_sort_key(p.name))

    if not files:
        print(f"没有找到字幕/文本文件: {src}")
        return

    for path in files:
        suffix = path.suffix.lower()
        if suffix == ".srt":
            text = extract_srt(path)
        elif suffix in {".ass", ".ssa"}:
            text = extract_ass(path)
        else:
            text = extract_plain_text(path)
        output = out / f"{path.stem}.txt"
        write_text(output, text)
        print(f"提取: {path.name} -> {output.name}")

    print(f"提取完成，共 {len(files)} 个文件。")


def iter_txt_files(folder: Path) -> list[Path]:
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".txt"]
    files.sort(key=lambda p: natural_sort_key(p.name))
    return files


def merge(project: Path) -> None:
    ensure_project(project)
    src = project / "01_提取txt"
    out = project / "02_合并给AI" / "merged_for_ai.txt"
    files = iter_txt_files(src)
    if not files:
        print(f"没有找到待合并 TXT: {src}")
        return

    chunks: list[str] = []
    for path in files:
        chunks.append(BOUNDARY_START.format(name=path.name))
        chunks.append(read_text(path).strip())
        chunks.append(BOUNDARY_END.format(name=path.name))
        chunks.append("")
    write_text(out, "\n".join(chunks).strip() + "\n")
    print(f"合并完成: {out}")
    print(f"文件数: {len(files)}")


def load_glossary(path: Path) -> list[tuple[str, str]]:
    if not path.exists():
        raise SystemExit(f"找不到术语表: {path}")

    rows: list[dict[str, str]] = []
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    elif path.suffix.lower() in {".xlsx", ".xlsm"}:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise SystemExit("缺少 openpyxl。请运行: py -3.13 -m pip install openpyxl") from exc
        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        values = list(ws.iter_rows(values_only=True))
        if not values:
            return []
        headers = [str(cell).strip() if cell is not None else "" for cell in values[0]]
        for row in values[1:]:
            rows.append({headers[i]: "" if cell is None else str(cell) for i, cell in enumerate(row) if i < len(headers)})
    else:
        raise SystemExit("术语表只支持 .csv / .xlsx / .xlsm")

    terms: list[tuple[str, str]] = []
    for row in rows:
        original = str(row.get("原文", "")).strip()
        translated = str(row.get("译文", "")).strip()
        locked = str(row.get("是否锁定", "")).strip().lower()
        if locked in {"否", "no", "n", "0", "false", "skip"}:
            continue
        if original and translated:
            terms.append((original, translated))

    terms.sort(key=lambda item: len(item[0]), reverse=True)
    return terms


def read_glossary_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        raise SystemExit(f"找不到术语表: {path}")
    if path.suffix.lower() != ".csv":
        raise SystemExit("实体本地化输入目前只支持 CSV 术语表")
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def get_currency_config(project: Path) -> dict:
    config = load_config(project)
    currency = config.get("currency_localization", {})
    if not isinstance(currency, dict):
        currency = {}
    return {
        "enabled": bool(currency.get("enabled", True)),
        "rate": Decimal(str(currency.get("rate", 20))),
    }


def get_ai_config(project: Path) -> dict:
    config = load_config(project)
    ai = config.get("ai", {})
    if not isinstance(ai, dict):
        ai = {}
    provider = str(ai.get("provider", DEFAULT_AI_CONFIG["provider"])).strip().lower() or DEFAULT_AI_CONFIG["provider"]
    try:
        from . import ai as openai_ai

        merged = openai_ai.default_provider_config(provider)
    except Exception:
        merged = default_ai_config()
        merged["provider"] = provider
    merged.update(
        {
            "enabled": bool(ai.get("enabled", merged["enabled"])),
            "provider": provider,
            "base_url": str(ai.get("base_url", merged["base_url"])).strip() or merged["base_url"],
            "chat_path": str(ai.get("chat_path", merged["chat_path"])).strip() or merged["chat_path"],
            "models_path": str(ai.get("models_path", merged.get("models_path", "/models"))).strip()
            or merged.get("models_path", "/models"),
            "api_key_env_var": str(ai.get("api_key_env_var", merged["api_key_env_var"])).strip()
            or merged["api_key_env_var"],
            "auth_header_name": str(ai.get("auth_header_name", merged["auth_header_name"])).strip()
            or merged["auth_header_name"],
            "auth_prefix": str(ai.get("auth_prefix", merged["auth_prefix"])),
            "localization_model": str(ai.get("localization_model", merged["localization_model"])),
            "translation_model": str(ai.get("translation_model", merged["translation_model"])),
            "temperature": float(ai.get("temperature", merged["temperature"])),
            "max_completion_tokens": int(ai.get("max_completion_tokens", merged["max_completion_tokens"])),
        }
    )
    return merged


def decimal_to_int(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_jpy(yen: int) -> str:
    if yen >= 100_000_000:
        oku, remainder = divmod(yen, 100_000_000)
        man = remainder // 10_000
        if man:
            return f"{oku}億{man}万円"
        return f"{oku}億円"
    if yen >= 10_000:
        man, remainder = divmod(yen, 10_000)
        if remainder:
            return f"{man}万{remainder}円"
        return f"{man}万円"
    return f"{yen}円"


def convert_cny_amount(number_text: str, unit_multiplier: Decimal, rate: Decimal) -> str:
    amount = Decimal(number_text)
    amount *= unit_multiplier
    yen = decimal_to_int(amount * rate)
    return format_jpy(yen)


def localize_currency_amounts(content: str, rate: Decimal) -> tuple[str, list[tuple[str, str, int]]]:
    counts: dict[tuple[str, str], int] = {}
    order: list[tuple[str, str]] = []

    def replace_wan(match: re.Match[str]) -> str:
        original = match.group(0)
        converted = convert_cny_amount(match.group("number"), Decimal("10000"), rate)
        if (original, converted) not in counts:
            order.append((original, converted))
        counts[(original, converted)] = counts.get((original, converted), 0) + 1
        return converted

    def replace_qian(match: re.Match[str]) -> str:
        original = match.group(0)
        converted = convert_cny_amount(match.group("number"), Decimal("1000"), rate)
        if (original, converted) not in counts:
            order.append((original, converted))
        counts[(original, converted)] = counts.get((original, converted), 0) + 1
        return converted

    def replace_yuan(match: re.Match[str]) -> str:
        original = match.group(0)
        converted = convert_cny_amount(match.group("number"), Decimal("1"), rate)
        if (original, converted) not in counts:
            order.append((original, converted))
        counts[(original, converted)] = counts.get((original, converted), 0) + 1
        return converted

    # Treat bare "10万" as RMB only when it does not look like people, time,
    # episode counts, card counts, percentages, or an already-localized yen unit.
    wan_re = re.compile(
        r"(?<![\d.])(?P<number>\d+(?:\.\d+)?)[ \t]*万(?:元|人民币|块钱|块)?"
        r"(?![円人次年个月天条张張集岁歳%％])"
    )
    qian_re = re.compile(
        r"(?<![\d.])(?P<number>\d+(?:\.\d+)?)[ \t]*千(?:元|人民币|块钱|块)?"
        r"(?![円人次年个月天条张張集岁歳%％])"
    )
    yuan_re = re.compile(
        r"(?<![\d.])(?P<number>\d+(?:\.\d+)?)[ \t]*(?:元|人民币|块钱|块)"
        r"(?![ぁ-んァ-ン一-龥A-Za-z0-9])"
    )

    content = wan_re.sub(replace_wan, content)
    content = qian_re.sub(replace_qian, content)
    content = yuan_re.sub(replace_yuan, content)
    rows = [(original, converted, counts[(original, converted)]) for original, converted in order]
    return content, rows


def write_currency_candidates(project: Path, rate: Decimal) -> None:
    merged = project / "02_合并给AI" / "merged_for_ai.txt"
    if not merged.exists():
        return
    _, rows = localize_currency_amounts(read_text(merged), rate)
    output = project / "03_术语表" / "currency_localization_candidates.csv"
    with output.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["原文金额", "日元金额", "出现次数", "汇率"])
        for original, converted, count in rows:
            writer.writerow([original, converted, count, str(rate)])
    print(f"金额本地化候选已生成: {output}")
    print(f"金额候选数: {len(rows)}")


def write_translation_ready_summary(
    project: Path,
    glossary: Path,
    output: Path,
    report: Path,
    currency_report: Path,
    term_count: int,
    term_total: int,
    currency_rows: list[tuple[str, str, int]],
    currency_rate: Decimal | None,
) -> None:
    summary = project / "07_QA检查" / "translation_ready_summary.md"
    lines = [
        "# 翻译前交接摘要",
        "",
        f"- 项目: {project.name}",
        f"- 待翻译文本: `{output}`",
        f"- 使用术语表: `{glossary}`",
        f"- 术语替换报告: `{report}`",
        f"- 术语数: {term_count}",
        f"- 术语替换次数: {term_total}",
    ]

    if currency_rate is not None:
        currency_total = sum(row[2] for row in currency_rows)
        lines.extend([
            f"- 金额规则: 1 人民币 = {currency_rate} 日元",
            f"- 金额换算报告: `{currency_report}`",
            f"- 金额类型数: {len(currency_rows)}",
            f"- 金额换算次数: {currency_total}",
        ])
        if currency_rows:
            lines.extend(["", "## 金额换算", ""])
            lines.append("| 原文金额 | 日元金额 | 次数 |")
            lines.append("| --- | --- | ---: |")
            for original, converted, count in currency_rows:
                lines.append(f"| {original} | {converted} | {count} |")

    lines.extend([
        "",
        "## 下一步",
        "",
        "把 `04_术语替换后/replaced_for_translation.txt`、`03_术语表/glossary_localized.csv`、`03_角色与视频参考` 和 `prompts/prompt_translation.md` 发给翻译 AI。",
    ])
    write_text(summary, "\n".join(lines) + "\n")
    print(f"翻译交接摘要: {summary}")


def load_csv_dicts(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def find_tool_root() -> Path:
    current = Path(__file__).resolve()
    for parent in current.parents:
        if (parent / "prompts" / "prompt_translation.md").exists():
            return parent
    return current.parent


def build_compact_translation_payload(project: Path) -> Path:
    ensure_project(project)
    source = project / "04_术语替换后" / "replaced_for_translation.txt"
    if not source.exists():
        raise SystemExit(f"找不到待翻译文本，请先运行 replace: {source}")

    tool_dir = find_tool_root()
    prompt_path = project / "prompts" / "prompt_translation.md"
    if not prompt_path.exists():
        prompt_path = tool_dir / "prompts" / "prompt_translation.md"
    if not prompt_path.exists():
        raise SystemExit("找不到完整翻译提示词 prompt_translation.md")

    glossary_path = project / "03_术语表" / "glossary_localized.csv"
    if not glossary_path.exists():
        glossary_path = project / "03_术语表" / "glossary.csv"
    replacement_report = project / "07_QA检查" / "replacement_report.csv"
    currency_report = project / "07_QA检查" / "currency_conversion_report.csv"
    output = project / "04_术语替换后" / "translation_payload_quality.txt"

    glossary_rows = {row.get("原文", "").strip(): row for row in load_csv_dicts(glossary_path)}
    used_terms: list[dict[str, str]] = []
    for report_row in load_csv_dicts(replacement_report):
        original = report_row.get("原文", "").strip()
        try:
            count = int(report_row.get("替换次数", "0") or 0)
        except ValueError:
            count = 0
        if count <= 0:
            continue
        row = glossary_rows.get(original, {})
        used_terms.append({
            "原文": original,
            "译文": report_row.get("译文", "").strip(),
            "类型": row.get("类型", "").strip(),
            "备注": row.get("备注", "").strip(),
            "次数": str(count),
        })

    currency_rows = load_csv_dicts(currency_report)
    characters_path = project / "03_角色与视频参考" / "characters.csv"
    video_notes_path = project / "03_角色与视频参考" / "video_notes.csv"
    character_rows = load_csv_dicts(characters_path)
    video_note_rows = load_csv_dicts(video_notes_path)
    content = read_text(source).strip()
    full_prompt = read_text(prompt_path).rstrip()
    prompt_intro, _, _prompt_tail = full_prompt.partition("下面是待翻译文本：")
    prompt_intro = prompt_intro.rstrip()

    lines = [
        prompt_intro,
        "",
        "<project_preprocessed_context>",
        "本项目已经在翻译前完成实体日本本地化和金额日元换算。请不要把日本化人名改回中文名，也不要再次换算金额。",
        "</project_preprocessed_context>",
        "",
    ]

    if used_terms:
        lines.extend(["## 本项目命中术语", ""])
        lines.append("| 原文 | 固定译法 | 类型 | 备注 | 次数 |")
        lines.append("| --- | --- | --- | --- | ---: |")
        for row in used_terms:
            lines.append(f"| {row['原文']} | {row['译文']} | {row['类型']} | {row['备注']} | {row['次数']} |")
        lines.append("")

    if currency_rows:
        lines.extend(["## 已完成金额换算", ""])
        lines.append("| 原文金额 | 日元金额 | 次数 |")
        lines.append("| --- | --- | ---: |")
        for row in currency_rows:
            original = row.get("原文金额", "").strip()
            converted = row.get("日元金额", "").strip()
            count = row.get("替换次数", row.get("出现次数", "")).strip()
            if original and converted:
                lines.append(f"| {original} | {converted} | {count} |")
        lines.append("")

    if character_rows or video_note_rows:
        lines.extend(["## 视频理解参考", ""])
        if character_rows:
            lines.append("### characters.csv")
            lines.append("| " + " | ".join(["角色原名", "日语译名", "性别/声线", "身份关系", "称呼规则", "语气风格", "备注"]) + " |")
            lines.append("| " + " | ".join(["---"] * 7) + " |")
            for row in character_rows:
                lines.append(
                    "| "
                    + " | ".join(
                        row.get(key, "").strip()
                        for key in ("角色原名", "日语译名", "性别/声线", "身份关系", "称呼规则", "语气风格", "备注")
                    )
                    + " |"
                )
            lines.append("")
        if video_note_rows:
            lines.append("### video_notes.csv")
            lines.append("| " + " | ".join(["文件名", "时间点", "人物/画面", "字幕原文", "翻译注意点"]) + " |")
            lines.append("| " + " | ".join(["---"] * 5) + " |")
            for row in video_note_rows:
                lines.append(
                    "| "
                    + " | ".join(
                        row.get(key, "").strip()
                        for key in ("文件名", "时间点", "人物/画面", "字幕原文", "翻译注意点")
                    )
                    + " |"
                )
            lines.append("")

    lines.extend(["下面是待翻译文本：", "", content, ""])
    write_text(output, "\n".join(lines))
    print(f"质量优先翻译包已生成: {output}")
    print(f"命中术语数: {len(used_terms)}")
    print(f"金额换算项: {len(currency_rows)}")
    return output


def glossary_for_localization(project: Path, glossary: Path | None = None) -> None:
    ensure_project(project)
    glossary = glossary or project / "03_术语表" / "glossary.csv"
    output = project / "03_术语表" / "entities_for_localization.json"
    rows = read_glossary_rows(glossary)
    currency_config = get_currency_config(project)

    entities: list[dict[str, str]] = []
    for row in rows:
        original = str(row.get("原文", "")).strip()
        if not original:
            continue
        parts = []
        for key in ("类型", "备注"):
            value = str(row.get(key, "")).strip()
            if value:
                parts.append(f"{key}: {value}")
        item = {
            "Entity": original,
            "Description": "；".join(parts),
        }
        existing = str(row.get("译文", "")).strip()
        if existing:
            item["ExistingTranslation"] = existing
        entities.append(item)

    write_text(output, json.dumps(entities, ensure_ascii=False, indent=2))
    print(f"本地化输入已生成: {output}")
    print(f"实体数: {len(entities)}")
    if currency_config["enabled"]:
        write_currency_candidates(project, currency_config["rate"])


def apply_localization(project: Path, input_file: Path | None = None, glossary: Path | None = None) -> None:
    ensure_project(project)
    input_file = input_file or project / "03_术语表" / "entity_localization.json"
    glossary = glossary or project / "03_术语表" / "glossary.csv"
    output = project / "03_术语表" / "glossary_localized.csv"

    rows = read_glossary_rows(glossary)
    row_by_original = {str(row.get("原文", "")).strip(): row for row in rows}
    try:
        localized = json.loads(read_text(input_file))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"本地化 JSON 解析失败: {exc}") from exc
    if not isinstance(localized, list):
        raise SystemExit("本地化 JSON 必须是数组")

    updates: dict[str, dict[str, str]] = {}
    for item in localized:
        if not isinstance(item, dict):
            continue
        original = str(item.get("OriginalEntity", item.get("Entity", ""))).strip()
        transformed = str(item.get("TransformedEntity", item.get("Translation", ""))).strip()
        transformed_desc = str(
            item.get("TransformedDescription", item.get("Description", item.get("OriginalDescription", "")))
        ).strip()
        if original and transformed:
            updates[original] = {
                "译文": transformed,
                "本地化说明": transformed_desc,
            }

    fieldnames = ["原文", "译文", "类型", "备注", "是否锁定", "本地化说明"]
    with output.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            original = str(row.get("原文", "")).strip()
            merged = {name: str(row.get(name, "")).strip() for name in fieldnames}
            if original in updates:
                merged.update(updates[original])
            writer.writerow(merged)

    missing = [name for name in row_by_original if name and name not in updates]
    print(f"本地化术语表已生成: {output}")
    print(f"更新实体数: {len(updates)}")
    if missing:
        print(f"未在本地化 JSON 中返回的术语数: {len(missing)}")


def replace_terms(project: Path, glossary: Path | None = None, input_file: Path | None = None) -> None:
    ensure_project(project)
    if glossary is None:
        localized_glossary = project / "03_术语表" / "glossary_localized.csv"
        glossary = localized_glossary if localized_glossary.exists() else project / "03_术语表" / "glossary.csv"
    input_file = input_file or project / "02_合并给AI" / "merged_for_ai.txt"
    output = project / "04_术语替换后" / "replaced_for_translation.txt"
    report = project / "07_QA检查" / "replacement_report.csv"
    currency_report = project / "07_QA检查" / "currency_conversion_report.csv"
    currency_config = get_currency_config(project)

    terms = load_glossary(glossary)
    content = read_text(input_file)
    report_rows: list[tuple[str, str, int]] = []

    if not terms:
        print("术语表为空，没有执行替换，已直接保留原文待翻译文本。")
    else:
        for original, translated in terms:
            content, count = re.subn(re.escape(original), translated, content)
            report_rows.append((original, translated, count))

    currency_rows: list[tuple[str, str, int]] = []
    if currency_config["enabled"]:
        content, currency_rows = localize_currency_amounts(content, currency_config["rate"])

    write_text(output, content)
    report.parent.mkdir(parents=True, exist_ok=True)
    with report.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["原文", "译文", "替换次数"])
        writer.writerows(report_rows)
    if currency_config["enabled"]:
        with currency_report.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["原文金额", "日元金额", "替换次数", "汇率"])
            for original, converted, count in currency_rows:
                writer.writerow([original, converted, count, str(currency_config["rate"])])

    total = sum(row[2] for row in report_rows)
    currency_total = sum(row[2] for row in currency_rows)
    write_translation_ready_summary(
        project,
        glossary,
        output,
        report,
        currency_report,
        len(terms),
        total,
        currency_rows,
        currency_config["rate"] if currency_config["enabled"] else None,
    )
    payload = build_compact_translation_payload(project)
    print(f"术语替换完成: {output}")
    print(f"质量优先翻译包: {payload}")
    print(f"使用术语表: {glossary}")
    print(f"替换报告: {report}")
    if currency_config["enabled"]:
        print(f"金额换算报告: {currency_report}")
    print(f"术语数: {len(terms)}，总替换次数: {total}")
    if currency_config["enabled"]:
        print(f"金额换算数: {len(currency_rows)}，总换算次数: {currency_total}，汇率: 1 CNY = {currency_config['rate']} JPY")


def parse_boundary_file(path: Path, strict: bool = True) -> list[BoundaryBlock]:
    lines = read_text(path).splitlines(keepends=True)
    blocks: list[BoundaryBlock] = []
    current_name: str | None = None
    current: list[str] = []

    start_re = re.compile(r"^--- START OF FILE (.+) ---\s*$")
    end_re = re.compile(r"^--- END OF FILE (.+) ---\s*$")

    for line_no, line in enumerate(lines, 1):
        start = start_re.match(line)
        end = end_re.match(line)
        if start:
            if current_name is not None and strict:
                raise ValueError(f"第 {line_no} 行出现新的 START，但 {current_name} 还没有 END")
            current_name = start.group(1).strip()
            current = []
            continue
        if end:
            end_name = end.group(1).strip()
            if current_name is None and strict:
                raise ValueError(f"第 {line_no} 行出现 END，但前面没有 START")
            if current_name != end_name and strict:
                raise ValueError(f"第 {line_no} 行文件名不匹配: START={current_name}, END={end_name}")
            blocks.append(BoundaryBlock(end_name, "".join(current).strip() + "\n"))
            current_name = None
            current = []
            continue
        if current_name is not None:
            current.append(line)

    if current_name is not None and strict:
        raise ValueError(f"文件结束时 {current_name} 缺少 END 标记")
    return blocks


def split(project: Path, input_file: Path | None = None, clean: bool = True) -> None:
    ensure_project(project)
    input_file = input_file or project / "05_AI翻译返回" / "translated.txt"
    out = project / "06_拆分结果"
    if clean and out.exists():
        for item in out.iterdir():
            if item.is_file():
                item.unlink()
    out.mkdir(parents=True, exist_ok=True)

    blocks = parse_boundary_file(input_file, strict=True)
    for block in blocks:
        safe_name = Path(block.name).name
        write_text(out / safe_name, block.content)
        print(f"拆分: {safe_name}")
    print(f"拆分完成，共 {len(blocks)} 个文件。")


def check(project: Path, translated: Path | None = None) -> None:
    ensure_project(project)
    extracted = iter_txt_files(project / "01_提取txt")
    split_files = iter_txt_files(project / "06_拆分结果")
    merged = project / "02_合并给AI" / "merged_for_ai.txt"
    translated = translated or project / "05_AI翻译返回" / "translated.txt"
    report = project / "07_QA检查" / "qa_report.txt"

    lines: list[str] = []
    lines.append(f"QA Report - subtitle_pipeline v{VERSION}")
    lines.append("")
    lines.append(f"提取 TXT 数: {len(extracted)}")
    lines.append(f"拆分结果数: {len(split_files)}")
    lines.append(f"数量一致: {'是' if len(extracted) == len(split_files) else '否'}")

    extracted_names = [p.name for p in extracted]
    split_names = [p.name for p in split_files]
    missing = [name for name in extracted_names if name not in split_names]
    extra = [name for name in split_names if name not in extracted_names]
    if missing:
        lines.append(f"缺少文件: {', '.join(missing)}")
    if extra:
        lines.append(f"多出文件: {', '.join(extra)}")

    for label, path in (("合并文件", merged), ("AI返回文件", translated)):
        if path.exists():
            try:
                blocks = parse_boundary_file(path, strict=True)
                lines.append(f"{label}边界检查: 通过，块数 {len(blocks)}")
            except Exception as exc:
                lines.append(f"{label}边界检查: 失败，{exc}")
        else:
            lines.append(f"{label}不存在: {path}")

    write_text(report, "\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\n报告已保存: {report}")


def status(project: Path) -> None:
    ensure_project(project)
    print(f"项目: {project}")
    for folder in PROJECT_DIRS:
        path = project / folder
        files = [p for p in path.iterdir() if p.is_file()] if path.exists() else []
        dirs = [p for p in path.iterdir() if p.is_dir()] if path.exists() else []
        print(f"{folder}: {len(files)} 个文件, {len(dirs)} 个子目录")


def media_index(project: Path) -> None:
    ensure_project(project)
    video_dir = project / "00_视频参考"
    sub_dir = project / "00_原始字幕_srt_ass"
    report = project / "07_QA检查" / "media_index.csv"
    video_exts = {".mp4", ".mov", ".mkv", ".avi", ".wmv", ".m4v"}
    sub_exts = {".srt", ".ass", ".ssa", ".txt"}

    videos = [p for p in video_dir.iterdir() if p.is_file() and p.suffix.lower() in video_exts]
    subtitles = [p for p in sub_dir.iterdir() if p.is_file() and p.suffix.lower() in sub_exts]
    videos.sort(key=lambda p: natural_sort_key(p.name))
    subtitles.sort(key=lambda p: natural_sort_key(p.name))

    rows: list[list[str]] = []
    max_len = max(len(videos), len(subtitles), 1)
    for idx in range(max_len):
        video = videos[idx] if idx < len(videos) else None
        sub = subtitles[idx] if idx < len(subtitles) else None
        rows.append([
            str(idx + 1),
            video.name if video else "",
            str(video.stat().st_size) if video else "",
            sub.name if sub else "",
            str(sub.stat().st_size) if sub else "",
            "待确认" if video and sub else "缺视频或字幕",
        ])

    report.parent.mkdir(parents=True, exist_ok=True)
    with report.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["序号", "视频文件", "视频大小bytes", "字幕文件", "字幕大小bytes", "匹配状态"])
        writer.writerows(rows)

    print(f"视频数: {len(videos)}")
    print(f"字幕数: {len(subtitles)}")
    print(f"素材索引已生成: {report}")


def copy_prompts(project: Path, tool_dir: Path) -> None:
    ensure_project(project)
    prompt_dir = project / "prompts"
    prompt_dir.mkdir(exist_ok=True)
    for name in ("prompt_translation.md", "prompt_glossary.md", "prompt_entity_localization.md", "prompt_video_reference.md"):
        src = tool_dir / "prompts" / name
        if src.exists():
            dst = prompt_dir / name
            if not dst.exists():
                shutil.copy2(src, dst)
                print(f"已复制提示词模板: {dst}")


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="短剧字幕翻译流水线工具")
    parser.add_argument("--project", "-p", default=".", help="项目目录，默认当前目录")
    sub = parser.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="初始化项目目录")
    init_p.add_argument("name", nargs="?", help="项目名；不填则初始化 --project 指向的目录")
    init_p.add_argument("--force", action="store_true", help="覆盖配置和空术语表模板")

    sub.add_parser("extract", help="从 SRT/ASS/TXT 提取正文到 01_提取txt")
    sub.add_parser("merge", help="合并 01_提取txt 到 02_合并给AI")
    localize_input_p = sub.add_parser("localize-input", help="把术语表整理成实体本地化 JSON 输入")
    localize_input_p.add_argument("--glossary", help="术语表路径，默认 03_术语表/glossary.csv")
    apply_localization_p = sub.add_parser("apply-localization", help="把实体本地化 JSON 应用成 glossary_localized.csv")
    apply_localization_p.add_argument("--input", help="AI 本地化返回 JSON，默认 03_术语表/entity_localization.json")
    apply_localization_p.add_argument("--glossary", help="原始术语表路径，默认 03_术语表/glossary.csv")

    replace_p = sub.add_parser("replace", help="按术语表替换合并文本")
    replace_p.add_argument("--glossary", help="术语表路径，默认 03_术语表/glossary.csv")
    replace_p.add_argument("--input", help="输入文件，默认 02_合并给AI/merged_for_ai.txt")
    sub.add_parser("payload", help="生成可直接给 AI 的质量优先翻译包")

    split_p = sub.add_parser("split", help="拆分 AI 返回的大文本")
    split_p.add_argument("--input", help="AI 返回文件，默认 05_AI翻译返回/translated.txt")
    split_p.add_argument("--keep-old", action="store_true", help="不清空旧拆分结果")

    sub.add_parser("check", help="检查数量和边界标记")
    sub.add_parser("status", help="显示项目状态")
    sub.add_parser("media-index", help="生成视频/字幕素材索引")
    sub.add_parser("copy-prompts", help="把提示词模板复制到项目目录")

    args = parser.parse_args(argv)
    project = Path(args.project).resolve()
    tool_dir = find_tool_root()

    if args.command == "init":
        target = (project / args.name).resolve() if args.name else project
        init_project(target, force=args.force)
        copy_prompts(target, tool_dir)
    elif args.command == "extract":
        extract(project)
    elif args.command == "merge":
        merge(project)
    elif args.command == "localize-input":
        glossary_for_localization(
            project,
            glossary=Path(args.glossary).resolve() if args.glossary else None,
        )
    elif args.command == "apply-localization":
        apply_localization(
            project,
            input_file=Path(args.input).resolve() if args.input else None,
            glossary=Path(args.glossary).resolve() if args.glossary else None,
        )
    elif args.command == "replace":
        replace_terms(
            project,
            glossary=Path(args.glossary).resolve() if args.glossary else None,
            input_file=Path(args.input).resolve() if args.input else None,
        )
    elif args.command == "payload":
        build_compact_translation_payload(project)
    elif args.command == "split":
        split(project, input_file=Path(args.input).resolve() if args.input else None, clean=not args.keep_old)
    elif args.command == "check":
        check(project)
    elif args.command == "status":
        status(project)
    elif args.command == "media-index":
        media_index(project)
    elif args.command == "copy-prompts":
        copy_prompts(project, tool_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

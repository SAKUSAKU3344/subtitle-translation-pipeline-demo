#!/usr/bin/env python3
"""
AI API helpers for the subtitle translation pipeline.

This module intentionally uses only the standard library so the project can
start using the API without introducing a new Python dependency.
"""

from __future__ import annotations

import base64
import json
import csv
import io
import mimetypes
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import pipeline


DEFAULT_PROVIDER = "openai"
ENTITY_PROMPT_NAME = "prompt_entity_localization.md"
TRANSLATION_PROMPT_NAME = "prompt_translation.md"
GLOSSARY_PROMPT_NAME = "prompt_glossary.md"
VIDEO_PROMPT_NAME = "prompt_video_reference.md"
VISION_FRAME_COUNT = 4


class OpenAIAPIError(RuntimeError):
    pass


@dataclass
class OpenAIResult:
    content: str
    raw: dict


def api_key(env_var: str = "OPENAI_API_KEY") -> str:
    key = normalize_api_key_value(os.environ.get(env_var, ""))
    if not key:
        raise OpenAIAPIError(f"未检测到 {env_var}，请在 AI 设置里填写")
    return key


def normalize_api_key_value(value: str) -> str:
    cleaned = str(value or "").strip().strip('"').strip("'")
    if cleaned.lower().startswith("bearer "):
        cleaned = cleaned[7:].strip()
    return cleaned


def default_provider_config(provider: str = DEFAULT_PROVIDER) -> dict:
    provider = (provider or DEFAULT_PROVIDER).strip().lower()
    base = pipeline.default_ai_config()
    if provider == "openai":
        base.update(
            {
                "provider": "openai",
                "base_url": "https://api.openai.com/v1",
                "chat_path": "/chat/completions",
                "api_key_env_var": "OPENAI_API_KEY",
                "auth_header_name": "Authorization",
                "auth_prefix": "Bearer ",
                "default_model": "gpt-5.5",
            }
        )
    elif provider == "deepseek":
        base.update(
            {
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com",
                "chat_path": "/chat/completions",
                "api_key_env_var": "DEEPSEEK_API_KEY",
                "auth_header_name": "Authorization",
                "auth_prefix": "Bearer ",
                "default_model": "deepseek-v4-flash",
            }
        )
    elif provider == "gemini":
        base.update(
            {
                "provider": "gemini",
                "base_url": "https://generativelanguage.googleapis.com/v1beta",
                "chat_path": "/models/{model}:generateContent",
                "api_key_env_var": "GEMINI_API_KEY",
                "auth_header_name": "x-goog-api-key",
                "auth_prefix": "",
                "default_model": "gemini-2.5-flash",
            }
        )
    else:
        raise OpenAIAPIError(f"未知 AI provider: {provider}")
    return base


def normalize_provider_config(raw: dict | None = None) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    provider = str(raw.get("provider", DEFAULT_PROVIDER)).strip().lower() or DEFAULT_PROVIDER
    merged = default_provider_config(provider)
    merged.update(
        {
            "provider": provider,
            "base_url": str(raw.get("base_url", merged["base_url"])).strip() or merged["base_url"],
            "chat_path": str(raw.get("chat_path", merged["chat_path"])).strip() or merged["chat_path"],
            "api_key_env_var": str(raw.get("api_key_env_var", merged["api_key_env_var"])).strip()
            or merged["api_key_env_var"],
            "auth_header_name": str(raw.get("auth_header_name", merged["auth_header_name"])).strip()
            or merged["auth_header_name"],
            "auth_prefix": str(raw.get("auth_prefix", merged["auth_prefix"])),
        }
    )
    return merged


def api_ready(provider_config: dict | None = None) -> bool:
    config = normalize_provider_config(provider_config)
    return bool(os.environ.get(config["api_key_env_var"], "").strip())


def set_api_key(key: str, *, provider_config: dict | None = None, persist_user: bool = False) -> str:
    config = normalize_provider_config(provider_config)
    cleaned = normalize_api_key_value(key)
    if not cleaned:
        raise OpenAIAPIError("API Key 不能为空")
    env_var = config["api_key_env_var"]
    os.environ[env_var] = cleaned
    if persist_user:
        try:
            completed = subprocess.run(
                ["setx", env_var, cleaned],
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError as exc:
            raise OpenAIAPIError("当前系统找不到 setx，无法保存到用户环境变量") from exc
        if completed.returncode != 0:
            details = (completed.stderr or completed.stdout or "").strip()
            raise OpenAIAPIError(f"保存到用户环境变量失败: {details or '未知错误'}")
    return env_var


def _join_url(base_url: str, path: str) -> str:
    base = base_url.rstrip("/")
    piece = path.strip()
    if not piece:
        return base
    if piece.startswith("http://") or piece.startswith("https://"):
        return piece
    return f"{base}/{piece.lstrip('/')}"


def _auth_headers(api_key_value: str, provider_config: dict) -> dict[str, str]:
    header_name = provider_config.get("auth_header_name", "Authorization") or "Authorization"
    prefix = provider_config.get("auth_prefix", "")
    value = f"{prefix}{api_key_value}" if prefix else api_key_value
    return {header_name: value}


def _resolve_api_key(provider_config: dict, api_key_value: str | None = None) -> str:
    config = normalize_provider_config(provider_config)
    if api_key_value is not None and normalize_api_key_value(api_key_value):
        return normalize_api_key_value(api_key_value)
    key = normalize_api_key_value(os.environ.get(config["api_key_env_var"], ""))
    if not key:
        raise OpenAIAPIError(f"未检测到 {config['api_key_env_var']}，请先在 AI 设置里填写")
    return key


def default_model_for_provider(provider: str) -> str:
    return str(default_provider_config(provider).get("default_model", "gpt-5.5"))


def test_connection(
    provider_config: dict | None = None,
    *,
    api_key_value: str | None = None,
    model: str | None = None,
) -> str:
    config = normalize_provider_config(provider_config)
    key = (api_key_value or os.environ.get(config["api_key_env_var"], "")).strip()
    if not key:
        raise OpenAIAPIError(f"未检测到 {config['api_key_env_var']}")

    request = urllib.request.Request(
        _join_url(config["base_url"], "/models"),
        method="GET",
        headers=_auth_headers(key, config),
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        details = exc.read().decode("utf-8", errors="replace")
        raise OpenAIAPIError(f"API 连接测试失败: HTTP {exc.code}\n{details}") from exc
    except urllib.error.URLError as exc:
        raise OpenAIAPIError(f"API 网络错误: {exc}") from exc

    count = 0
    if isinstance(raw, dict):
        for field in ("data", "models", "candidates"):
            value = raw.get(field)
            if isinstance(value, list):
                count = len(value)
                break
    if count:
        return f"连接成功，模型列表共 {count} 项。"
    return "连接成功，AI 接口可用。"


def list_models(provider_config: dict | None = None, *, api_key_value: str | None = None) -> list[str]:
    config = normalize_provider_config(provider_config)
    key = (api_key_value or os.environ.get(config["api_key_env_var"], "")).strip()
    if not key:
        raise OpenAIAPIError(f"未检测到 {config['api_key_env_var']}")

    request = urllib.request.Request(
        _join_url(config["base_url"], "/models"),
        method="GET",
        headers=_auth_headers(key, config),
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        details = exc.read().decode("utf-8", errors="replace")
        raise OpenAIAPIError(f"模型列表获取失败: HTTP {exc.code}\n{details}") from exc
    except urllib.error.URLError as exc:
        raise OpenAIAPIError(f"模型列表网络错误: {exc}") from exc

    models: list[str] = []
    if isinstance(raw, dict):
        data = raw.get("data")
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    model_id = str(item.get("id", "")).strip()
                    if model_id:
                        models.append(model_id)
    return models


def _is_model_not_found_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "model_not_found" in text or "does not exist or you do not have access" in text


def _model_candidates(provider_config: dict, preferred: str, api_key_value: str | None = None) -> list[str]:
    config = normalize_provider_config(provider_config)
    provider = config["provider"]
    preferred = (preferred or "").strip()
    candidates: list[str] = []

    def add(value: str) -> None:
        value = value.strip()
        if value and value not in candidates:
            candidates.append(value)

    add(preferred)

    if provider == "deepseek":
        try:
            for model_id in list_models(config, api_key_value=api_key_value):
                add(model_id)
        except Exception:
            pass
        add("deepseek-v4-flash")
        add("deepseek-v4-pro")
        add("deepseek-chat")
        add("deepseek-reasoner")

    return candidates


def _chat_completion_with_fallback(
    client: "AIChatClient",
    provider_config: dict,
    *,
    preferred_model: str,
    messages: list[dict[str, str]],
    temperature: float | None = None,
    max_completion_tokens: int | None = None,
    api_key_value: str | None = None,
) -> tuple[OpenAIResult, str]:
    last_exc: Exception | None = None
    for candidate in _model_candidates(provider_config, preferred_model, api_key_value=api_key_value):
        try:
            return (
                client.chat_completion(
                    model=candidate,
                    messages=messages,
                    temperature=temperature,
                    max_completion_tokens=max_completion_tokens,
                ),
                candidate,
            )
        except OpenAIAPIError as exc:
            last_exc = exc
            if not _is_model_not_found_error(exc):
                raise
            continue
    if last_exc is not None:
        raise last_exc
    raise OpenAIAPIError("未找到可用模型")


def _tool_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "prompts").exists():
            return parent
    return here.parent


def _load_prompt(project: Path, name: str) -> str:
    project_prompt = project / "prompts" / name
    if project_prompt.exists():
        return pipeline.read_text(project_prompt)
    fallback = _tool_dir() / "prompts" / name
    if fallback.exists():
        return pipeline.read_text(fallback)
    raise OpenAIAPIError(f"找不到提示词文件: {name}")


def _video_files(project: Path) -> list[Path]:
    video_dir = project / "00_视频参考"
    if not video_dir.exists():
        return []
    exts = {".mp4", ".mov", ".mkv", ".avi", ".wmv", ".m4v", ".webm", ".mpg", ".mpeg", ".3gp"}
    files = [p for p in video_dir.iterdir() if p.is_file() and p.suffix.lower() in exts]
    files.sort(key=lambda p: pipeline.natural_sort_key(p.name))
    return files


def _ensure_csv_with_headers(path: Path, headers: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > 0:
        return
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)


def _ffmpeg_executable() -> str:
    try:
        import imageio_ffmpeg
    except Exception as exc:
        raise OpenAIAPIError("缺少 imageio-ffmpeg，无法抽取视频帧") from exc
    return imageio_ffmpeg.get_ffmpeg_exe()


def _probe_video_duration(video_path: Path) -> float:
    ffmpeg = _ffmpeg_executable()
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(video_path), "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    text = result.stderr or result.stdout or ""
    match = re.search(
        r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)",
        text,
    )
    if not match:
        raise OpenAIAPIError(f"无法读取视频时长: {video_path.name}")
    hours = int(match.group(1))
    minutes = int(match.group(2))
    seconds = float(match.group(3))
    return hours * 3600 + minutes * 60 + seconds


def _sample_video_timestamps(duration: float) -> list[float]:
    if duration <= 0:
        return []
    if duration < 90:
        points = [0.12, 0.5, 0.88]
    else:
        points = [0.1, 0.32, 0.54, 0.76, 0.9]
    timestamps = []
    for point in points:
        ts = duration * point
        ts = min(max(ts, 1.0), max(duration - 0.5, 1.0))
        timestamps.append(round(ts, 3))
    unique = []
    for ts in timestamps:
        if ts not in unique:
            unique.append(ts)
    return unique


def _extract_video_frames(video_path: Path, output_dir: Path) -> list[Path]:
    duration = _probe_video_duration(video_path)
    timestamps = _sample_video_timestamps(duration)
    if not timestamps:
        raise OpenAIAPIError(f"无法为视频生成采样时间点: {video_path.name}")
    ffmpeg = _ffmpeg_executable()
    output_dir.mkdir(parents=True, exist_ok=True)
    frame_paths: list[Path] = []
    for index, timestamp in enumerate(timestamps, 1):
        frame_path = output_dir / f"{video_path.stem}_frame_{index:02d}.jpg"
        command = [
            ffmpeg,
            "-hide_banner",
            "-y",
            "-ss",
            f"{timestamp:.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            "scale='min(960,iw)':-1",
            "-q:v",
            "2",
            str(frame_path),
        ]
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        if completed.returncode != 0 or not frame_path.exists():
            details = (completed.stderr or completed.stdout or "").strip()
            raise OpenAIAPIError(f"视频抽帧失败: {video_path.name}\n{details}")
        frame_paths.append(frame_path)
    return frame_paths


def _image_mime(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    return mime


def _encode_image_data(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def _split_marked_sections(text: str, first_marker: str, second_marker: str) -> tuple[str, str]:
    first_pos = text.find(first_marker)
    second_pos = text.find(second_marker)
    if first_pos == -1 or second_pos == -1 or second_pos <= first_pos:
        raise OpenAIAPIError("视频理解返回缺少预期分段标记")
    first_start = first_pos + len(first_marker)
    first_part = text[first_start:second_pos].strip()
    second_start = second_pos + len(second_marker)
    second_part = text[second_start:].strip()
    return first_part, second_part


def _vision_completion(
    client: "AIChatClient",
    *,
    model: str,
    prompt: str,
    image_paths: list[Path],
    user_text: str,
    temperature: float | None = None,
    max_completion_tokens: int | None = None,
) -> OpenAIResult:
    return client.vision_completion(
        model=model,
        prompt=prompt,
        image_paths=image_paths,
        user_text=user_text,
        temperature=temperature,
        max_completion_tokens=max_completion_tokens,
    )


class AIChatClient:
    def __init__(self, api_key_value: str, provider_config: dict, timeout: int = 300) -> None:
        self.api_key = api_key_value
        self.provider_config = normalize_provider_config(provider_config)
        self.base_url = self.provider_config["base_url"].rstrip("/")
        self.timeout = timeout

    def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float | None = None,
        max_completion_tokens: int | None = None,
    ) -> OpenAIResult:
        provider = self.provider_config["provider"]
        if provider == "gemini":
            return self._gemini_completion(
                model=model,
                messages=messages,
                temperature=temperature,
                max_completion_tokens=max_completion_tokens,
            )
        return self._openai_compatible_completion(
            model=model,
            messages=messages,
            temperature=temperature,
            max_completion_tokens=max_completion_tokens,
        )

    def _openai_compatible_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float | None = None,
        max_completion_tokens: int | None = None,
    ) -> OpenAIResult:
        provider = self.provider_config["provider"]
        payload: dict[str, object] = {
            "model": model,
            "messages": messages,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if max_completion_tokens is not None:
            if provider == "openai":
                payload["max_completion_tokens"] = max_completion_tokens
            else:
                payload["max_tokens"] = max_completion_tokens

        request = urllib.request.Request(
            _join_url(self.base_url, self.provider_config["chat_path"]),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                **_auth_headers(self.api_key, self.provider_config),
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            details = exc.read().decode("utf-8", errors="replace")
            raise OpenAIAPIError(f"AI 请求失败: HTTP {exc.code}\n{details}") from exc
        except urllib.error.URLError as exc:
            raise OpenAIAPIError(f"AI 网络错误: {exc}") from exc

        try:
            content = raw["choices"][0]["message"]["content"]
        except Exception as exc:
            raise OpenAIAPIError(f"AI 返回格式异常: {raw}") from exc
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        return OpenAIResult(content=content, raw=raw)

    def _gemini_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float | None = None,
        max_completion_tokens: int | None = None,
    ) -> OpenAIResult:
        system_parts: list[dict[str, str]] = []
        contents: list[dict[str, object]] = []
        for message in messages:
            role = str(message.get("role", "")).strip().lower()
            content = str(message.get("content", ""))
            if not content:
                continue
            if role == "system":
                system_parts.append({"text": content})
            elif role in {"user", "assistant"}:
                contents.append(
                    {
                        "role": role,
                        "parts": [{"text": content}],
                    }
                )

        payload: dict[str, object] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}
        generation_config: dict[str, object] = {}
        if temperature is not None:
            generation_config["temperature"] = temperature
        if max_completion_tokens is not None:
            generation_config["maxOutputTokens"] = max_completion_tokens
        if generation_config:
            payload["generationConfig"] = generation_config

        request = urllib.request.Request(
            _join_url(self.base_url, self.provider_config["chat_path"].format(model=model)),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                **_auth_headers(self.api_key, self.provider_config),
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            details = exc.read().decode("utf-8", errors="replace")
            raise OpenAIAPIError(f"AI 请求失败: HTTP {exc.code}\n{details}") from exc
        except urllib.error.URLError as exc:
            raise OpenAIAPIError(f"AI 网络错误: {exc}") from exc

        try:
            parts = raw["candidates"][0]["content"]["parts"]
            texts = [str(part.get("text", "")) for part in parts if isinstance(part, dict) and part.get("text")]
            content = "".join(texts)
        except Exception as exc:
            raise OpenAIAPIError(f"AI 返回格式异常: {raw}") from exc
        return OpenAIResult(content=content, raw=raw)


def _extract_json_text(text: str) -> str:
    candidate = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", candidate, re.DOTALL | re.IGNORECASE)
    if fence:
        candidate = fence.group(1).strip()
    if candidate.startswith("[") and candidate.endswith("]"):
        return candidate
    if candidate.startswith("{") and candidate.endswith("}"):
        return candidate
    start_array = candidate.find("[")
    end_array = candidate.rfind("]")
    if start_array != -1 and end_array != -1 and end_array > start_array:
        return candidate[start_array : end_array + 1].strip()
    start_object = candidate.find("{")
    end_object = candidate.rfind("}")
    if start_object != -1 and end_object != -1 and end_object > start_object:
        return candidate[start_object : end_object + 1].strip()
    raise OpenAIAPIError("模型返回内容里没有找到可解析的 JSON")


def _extract_marked_text(text: str) -> str:
    candidate = text.strip()
    fence = re.search(r"```(?:text)?\s*(.*?)\s*```", candidate, re.DOTALL | re.IGNORECASE)
    if fence:
        candidate = fence.group(1).strip()
    start = candidate.find("--- START OF FILE")
    end = candidate.rfind("--- END OF FILE")
    if start != -1 and end != -1 and end > start:
        end_line = candidate.find("\n", end)
        if end_line == -1:
            end_line = len(candidate)
        return candidate[start:end_line].strip() + "\n"
    return candidate


def _extract_csv_text(text: str) -> str:
    candidate = text.strip()
    fence = re.search(r"```(?:csv|text)?\s*(.*?)\s*```", candidate, re.DOTALL | re.IGNORECASE)
    if fence:
        candidate = fence.group(1).strip()
    return candidate


def _read_csv_rows(text: str) -> list[dict[str, str]]:
    candidate = _extract_csv_text(text)
    reader = csv.DictReader(io.StringIO(candidate))
    rows: list[dict[str, str]] = []
    for row in reader:
        if not isinstance(row, dict):
            continue
        normalized = {str(key).strip(): str(value).strip() for key, value in row.items() if key is not None}
        rows.append(normalized)
    return rows


def _merge_glossary_rows(existing_rows: list[dict[str, str]], new_rows: list[dict[str, str]]) -> list[dict[str, str]]:
    fieldnames = ["原文", "译文", "类型", "备注", "是否锁定"]
    merged: dict[str, dict[str, str]] = {}

    for row in existing_rows:
        original = str(row.get("原文", "")).strip()
        if not original:
            continue
        merged[original] = {field: str(row.get(field, "")).strip() for field in fieldnames}

    for row in new_rows:
        original = str(row.get("原文", "")).strip()
        if not original:
            continue
        candidate = {field: str(row.get(field, "")).strip() for field in fieldnames}
        if original in merged:
            current = merged[original]
            if not current.get("译文") and candidate.get("译文"):
                current["译文"] = candidate["译文"]
            if not current.get("类型") and candidate.get("类型"):
                current["类型"] = candidate["类型"]
            if not current.get("备注") and candidate.get("备注"):
                current["备注"] = candidate["备注"]
            if not current.get("是否锁定") and candidate.get("是否锁定"):
                current["是否锁定"] = candidate["是否锁定"]
        else:
            merged[original] = candidate

    rows = [merged[key] for key in sorted(merged.keys(), key=lambda value: (len(value), value), reverse=True)]
    return rows


def _strip_localization_annotations(text: str) -> str:
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    cleaned = re.split(r"\s*[（(【\[]", cleaned, 1)[0]
    cleaned = re.split(r"\s*[／/]", cleaned, 1)[0]
    cleaned = re.sub(r"\s+", "", cleaned)
    return cleaned.strip(" ,，。．、:：;；-–—·")


def _normalize_localized_term(text: str, original: str = "", original_type: str = "") -> str:
    cleaned = _strip_localization_annotations(text)
    original = str(original or "").strip()
    original_type = str(original_type or "").strip()
    if not cleaned:
        return cleaned
    if any(keyword in original_type for keyword in ("人名", "昵称", "称谓", "称呼", "角色", "地名", "组织", "学校", "公司")):
        cleaned = re.sub(r"\s+", "", cleaned)
    if cleaned == original:
        cleaned = re.sub(r"\s+", "", cleaned)
    return cleaned


def _looks_like_personal_entity(original: str, original_type: str) -> bool:
    original = str(original or "").strip()
    original_type = str(original_type or "").strip()
    if any(keyword in original_type for keyword in ("人名", "昵称", "称谓", "称呼", "角色")):
        return True
    return bool(re.fullmatch(r"[\u4e00-\u9fff]{2,4}", original))


def _run_entity_localization(
    project: Path,
    entities: list[dict[str, str]],
    *,
    model: str,
    temperature: float,
    max_completion_tokens: int,
    provider_config: dict | None = None,
    api_key_value: str | None = None,
    raw_output_path: Path,
    extra_system_instruction: str = "",
) -> tuple[list[dict[str, str]], str]:
    config = normalize_provider_config(provider_config)
    prompt = _load_prompt(project, ENTITY_PROMPT_NAME)
    if extra_system_instruction.strip():
        prompt = prompt.rstrip() + "\n\n" + extra_system_instruction.strip()
    client = AIChatClient(_resolve_api_key(config, api_key_value), config)
    result, used_model = _chat_completion_with_fallback(
        client,
        config,
        preferred_model=model,
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(entities, ensure_ascii=False, indent=2)},
        ],
        temperature=temperature,
        max_completion_tokens=max_completion_tokens,
        api_key_value=api_key_value,
    )

    try:
        localized = json.loads(_extract_json_text(result.content))
    except Exception as exc:
        pipeline.write_text(raw_output_path, result.content)
        raise OpenAIAPIError(f"实体本地化返回无法解析为 JSON，原始结果已保存到 {raw_output_path}") from exc

    if not isinstance(localized, list):
        pipeline.write_text(raw_output_path, result.content)
        raise OpenAIAPIError(f"实体本地化返回必须是 JSON 数组，原始结果已保存到 {raw_output_path}")

    normalized: list[dict[str, str]] = []
    for item in localized:
        if not isinstance(item, dict):
            continue
        normalized.append(
            {
                "OriginalEntity": str(item.get("OriginalEntity", item.get("Entity", ""))).strip(),
                "TransformedEntity": str(item.get("TransformedEntity", item.get("Translation", ""))).strip(),
                "OriginalDescription": str(
                    item.get("OriginalDescription", item.get("Description", ""))
                ).strip(),
                "TransformedDescription": str(
                    item.get("TransformedDescription", item.get("Description", ""))
                ).strip(),
            }
        )
    return normalized, used_model


def generate_entity_localization(
    project: Path,
    *,
    model: str,
    temperature: float = 0.2,
    max_completion_tokens: int = 4096,
    provider_config: dict | None = None,
    api_key_value: str | None = None,
) -> Path:
    entities_path = project / "03_术语表" / "entities_for_localization.json"
    output_path = project / "03_术语表" / "entity_localization.json"
    raw_output_path = project / "07_QA检查" / "openai_entity_localization_raw.txt"

    if not entities_path.exists():
        raise OpenAIAPIError(f"找不到待本地化实体文件: {entities_path}")

    entities = json.loads(pipeline.read_text(entities_path))
    if not isinstance(entities, list):
        raise OpenAIAPIError("entities_for_localization.json 必须是数组")
    if not entities:
        pipeline.write_text(output_path, "[]\n")
        return output_path

    normalized, used_model = _run_entity_localization(
        project,
        entities,
        model=model,
        temperature=temperature,
        max_completion_tokens=max_completion_tokens,
        provider_config=provider_config,
        api_key_value=api_key_value,
        raw_output_path=raw_output_path,
        extra_system_instruction=(
            "补充要求：最终输出只能包含可直接用于字幕术语替换的实体文本。"
            "不要输出中文原名、拼音、假名读法、括号注音、转写说明或任何辅助备注。"
            "如果你想到要附注音，请把它放到描述里，但不要放进 TransformedEntity。"
        ),
    )

    pipeline.write_text(output_path, json.dumps(normalized, ensure_ascii=False, indent=2) + "\n")
    pipeline.write_text(project / "07_QA检查" / "openai_used_model.txt", used_model + "\n")
    return output_path


def generate_glossary_candidates(
    project: Path,
    *,
    model: str,
    temperature: float = 0.2,
    max_completion_tokens: int = 4096,
    provider_config: dict | None = None,
    api_key_value: str | None = None,
) -> Path:
    merged_path = project / "02_合并给AI" / "merged_for_ai.txt"
    glossary_path = project / "03_术语表" / "glossary.csv"
    ai_glossary_path = project / "03_术语表" / "glossary_ai.csv"
    raw_output_path = project / "07_QA检查" / "openai_glossary_raw.txt"

    if not merged_path.exists():
        raise OpenAIAPIError(f"找不到待抽取术语的合并文本: {merged_path}")

    prompt = _load_prompt(project, GLOSSARY_PROMPT_NAME)
    payload = pipeline.read_text(merged_path)
    config = normalize_provider_config(provider_config)
    client = AIChatClient(_resolve_api_key(config, api_key_value), config)
    result, used_model = _chat_completion_with_fallback(
        client,
        config,
        preferred_model=model,
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": payload},
        ],
        temperature=temperature,
        max_completion_tokens=max_completion_tokens,
        api_key_value=api_key_value,
    )

    raw_rows = _read_csv_rows(result.content)
    if not raw_rows:
        pipeline.write_text(raw_output_path, result.content)
        raise OpenAIAPIError(f"术语抽取返回没有可解析的 CSV 行，原始结果已保存到 {raw_output_path}")

    fieldnames = ["原文", "译文", "类型", "备注", "是否锁定"]
    normalized: list[dict[str, str]] = []
    for row in raw_rows:
        original = str(row.get("原文", row.get("Original", row.get("Entity", "")))).strip()
        translation = str(row.get("译文", row.get("Translation", row.get("TransformedEntity", "")))).strip()
        kind = str(row.get("类型", row.get("Type", ""))).strip()
        note = str(row.get("备注", row.get("Description", ""))).strip()
        locked = str(row.get("是否锁定", row.get("Locked", "是"))).strip() or "是"
        if not original:
            continue
        normalized.append(
            {
                "原文": original,
                "译文": translation,
                "类型": kind,
                "备注": note,
                "是否锁定": locked,
            }
        )

    ai_glossary_path.parent.mkdir(parents=True, exist_ok=True)
    with ai_glossary_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(normalized)

    existing_rows: list[dict[str, str]] = []
    if glossary_path.exists():
        try:
            with glossary_path.open("r", encoding="utf-8-sig", newline="") as f:
                existing_rows = list(csv.DictReader(f))
        except Exception:
            existing_rows = []

    entity_inputs = [
        {
            "Entity": row["原文"],
            "Description": "；".join(
                part
                for part in (
                    f"类型: {row['类型']}" if row["类型"] else "",
                    f"备注: {row['备注']}" if row["备注"] else "",
                )
                if part
            ),
            "ExistingTranslation": row["译文"],
            "SourceType": row["类型"],
        }
        for row in normalized
    ]
    localized_rows, entity_used_model = _run_entity_localization(
        project,
        entity_inputs,
        model=model,
        temperature=temperature,
        max_completion_tokens=max_completion_tokens,
        provider_config=provider_config,
        api_key_value=api_key_value,
        raw_output_path=project / "07_QA检查" / "openai_glossary_entity_localization_raw.txt",
        extra_system_instruction=(
            "补充要求：这批输入来自术语抽取结果，输出必须是最终可替换的日本化术语。"
            "尤其是人名、称呼、地名、组织名，必须直接给出日本观众自然接受的正式写法。"
            "不要输出中文名加日文注音、不要输出括号里的读音、不要输出拼音、不要输出解释性旁注。"
            "如果需要说明，请写入 TransformedDescription，但 TransformedEntity 里只能保留最终替换文本。"
        ),
    )
    localized_map = {row["OriginalEntity"]: row for row in localized_rows if row.get("OriginalEntity")}

    retry_inputs: list[dict[str, str]] = []
    retry_rows: list[dict[str, str]] = []
    for row in normalized:
        localized = localized_map.get(row["原文"], {})
        translated = _normalize_localized_term(
            localized.get("TransformedEntity", "") or row["译文"],
            original=row["原文"],
            original_type=row["类型"],
        )
        if _looks_like_personal_entity(row["原文"], row["类型"]) and (not translated or translated == row["原文"]):
            retry_rows.append(row)
            retry_inputs.append(
                {
                    "Entity": row["原文"],
                    "Description": "；".join(
                        part
                        for part in (
                            f"类型: {row['类型']}" if row["类型"] else "",
                            f"备注: {row['备注']}" if row["备注"] else "",
                        )
                        if part
                    ),
                    "ExistingTranslation": row["译文"],
                    "SourceType": row["类型"],
                }
            )

    if retry_inputs:
        retry_rows_result, retry_used_model = _run_entity_localization(
            project,
            retry_inputs,
            model=model,
            temperature=temperature,
            max_completion_tokens=max_completion_tokens,
            provider_config=provider_config,
            api_key_value=api_key_value,
            raw_output_path=project / "07_QA检查" / "openai_glossary_entity_localization_retry_raw.txt",
            extra_system_instruction=(
                "重试要求：上一轮结果里仍然保留了中文原名或注音，必须彻底重做。"
                "你要为每个实体给出一个真正日本化、可直接用于字幕术语替换的最终译名。"
                "对人名请输出日本姓名，对称呼请输出日本语境下自然的称谓，对组织和地名请输出日本观众自然接受的正式写法。"
                "绝对不要保留中文原名、拼音、假名读音、括号注音或任何解释性文字。"
            ),
        )
        for item in retry_rows_result:
            original = str(item.get("OriginalEntity", "")).strip()
            if original:
                localized_map[original] = item
        pipeline.write_text(
            project / "07_QA检查" / "openai_glossary_entity_used_model_retry.txt",
            retry_used_model + "\n",
        )

    final_rows: list[dict[str, str]] = []
    unresolved_personal_terms: list[str] = []
    for row in normalized:
        localized = localized_map.get(row["原文"], {})
        translated = _normalize_localized_term(
            localized.get("TransformedEntity", "") or row["译文"],
            original=row["原文"],
            original_type=row["类型"],
        )
        if not translated:
            translated = _normalize_localized_term(row["译文"], original=row["原文"], original_type=row["类型"])
        if _looks_like_personal_entity(row["原文"], row["类型"]) and (not translated or translated == row["原文"]):
            unresolved_personal_terms.append(row["原文"])
        note = localized.get("TransformedDescription", "") or row["备注"]
        final_rows.append(
            {
                "原文": row["原文"],
                "译文": translated,
                "类型": row["类型"],
                "备注": note,
                "是否锁定": row["是否锁定"],
            }
        )

    merged_rows = _merge_glossary_rows(existing_rows, final_rows)
    with glossary_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(merged_rows)

    pipeline.write_text(raw_output_path, result.content)
    pipeline.write_text(project / "07_QA检查" / "openai_used_model.txt", used_model + "\n")
    pipeline.write_text(
        project / "07_QA检查" / "openai_glossary_entity_used_model.txt",
        entity_used_model + "\n",
    )
    print(f"术语候选已生成: {ai_glossary_path}")
    print(f"术语表已更新: {glossary_path}")
    print(f"候选数: {len(normalized)}")
    if retry_inputs:
        print(f"已对 {len(retry_inputs)} 个疑似人名/称呼项执行二次日本化重试。")
    if not normalized:
        print("未抽到新的术语候选，已保留现有术语表继续后续流程。")
    elif unresolved_personal_terms:
        print(
            "警告：仍有疑似未日本化的人名/称呼项，请重点检查："
            + ", ".join(unresolved_personal_terms[:10])
        )
    return glossary_path


def generate_video_reference(
    project: Path,
    *,
    model: str,
    temperature: float = 0.2,
    max_completion_tokens: int = 4096,
    provider_config: dict | None = None,
    api_key_value: str | None = None,
) -> Path:
    pipeline.ensure_project(project)
    config = normalize_provider_config(provider_config)
    videos = _video_files(project)
    characters_path = project / "03_角色与视频参考" / "characters.csv"
    notes_path = project / "03_角色与视频参考" / "video_notes.csv"
    summary_path = project / "07_QA检查" / "video_reference_summary.md"
    raw_output_path = project / "07_QA检查" / "video_reference_raw.txt"
    merged_path = project / "02_合并给AI" / "merged_for_ai.txt"
    provider = config["provider"]

    _ensure_csv_with_headers(
        characters_path,
        ["角色原名", "日语译名", "性别/声线", "身份关系", "称呼规则", "语气风格", "备注"],
    )
    _ensure_csv_with_headers(
        notes_path,
        ["文件名", "时间点", "人物/画面", "字幕原文", "翻译注意点"],
    )

    if not videos:
        summary = (
            "# 视频理解结果\n\n"
            f"- 项目: {project.name}\n"
            "- 状态: 跳过\n"
            "- 原因: 00_视频参考 中没有找到视频文件。\n"
        )
        write_text = pipeline.write_text
        write_text(summary_path, summary)
        print("视频理解: 跳过，没有找到视频文件。")
        return summary_path

    try:
        resolved_key = _resolve_api_key(config, api_key_value)
    except OpenAIAPIError:
        resolved_key = ""

    if provider != "gemini" or not resolved_key:
        summary = (
            "# 视频理解结果\n\n"
            f"- 项目: {project.name}\n"
            "- 状态: 跳过\n"
            f"- 原因: 当前 provider={provider} 不支持视频理解，或未配置可用的 Gemini API Key。\n"
            "- 说明: 已保留视频理解入口，后续切换到支持视频的 API 后可继续启用。\n"
        )
        pipeline.write_text(summary_path, summary)
        print("视频理解: 跳过，当前 provider 不支持视频理解。")
        return summary_path

    prompt = _load_prompt(project, VIDEO_PROMPT_NAME).rstrip()
    merged_text = pipeline.read_text(merged_path) if merged_path.exists() else ""
    batch_size = 10
    all_character_rows: list[dict[str, str]] = []
    all_note_rows: list[dict[str, str]] = []
    raw_blocks: list[str] = []
    uploaded_video_names: list[str] = []

    for batch_index in range(0, len(videos), batch_size):
        batch = videos[batch_index : batch_index + batch_size]
        content, raw_json, uploaded_names = _gemini_generate_video_reference(
            project,
            model=model,
            temperature=temperature,
            max_completion_tokens=max_completion_tokens,
            api_key_value=resolved_key,
            prompt=prompt,
            videos=batch,
            merged_text=merged_text,
        )
        uploaded_video_names.extend([name for name in uploaded_names.split(", ") if name])
        raw_blocks.append(f"===== 视频批次 {batch_index // batch_size + 1} =====\n{raw_json}\n")
        chars_text, notes_text = _split_marked_sections(
            content,
            "=== characters.csv ===",
            "=== video_notes.csv ===",
        )
        all_character_rows.extend(_read_csv_rows(chars_text))
        all_note_rows.extend(_read_csv_rows(notes_text))

    def dedupe_rows(rows: list[dict[str, str]], key_fields: list[str]) -> list[dict[str, str]]:
        merged: dict[tuple[str, ...], dict[str, str]] = {}
        for row in rows:
            key = tuple(str(row.get(field, "")).strip() for field in key_fields)
            if all(not part for part in key):
                continue
            if key not in merged:
                merged[key] = row
                continue
            current = merged[key]
            for field, value in row.items():
                if not str(current.get(field, "")).strip() and str(value).strip():
                    current[field] = value
        return list(merged.values())

    all_character_rows = dedupe_rows(all_character_rows, ["角色原名"])
    all_note_rows = dedupe_rows(all_note_rows, ["文件名", "时间点", "人物/画面", "字幕原文"])

    with characters_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["角色原名", "日语译名", "性别/声线", "身份关系", "称呼规则", "语气风格", "备注"],
        )
        writer.writeheader()
        writer.writerows(all_character_rows)

    with notes_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["文件名", "时间点", "人物/画面", "字幕原文", "翻译注意点"],
        )
        writer.writeheader()
        writer.writerows(all_note_rows)

    summary = [
        "# 视频理解结果",
        "",
        f"- 项目: {project.name}",
        "- 状态: 成功",
        f"- 视频数: {len(videos)}",
        f"- 批次数: {(len(videos) + batch_size - 1) // batch_size}",
        f"- 角色表: `{characters_path}`",
        f"- 画面笔记: `{notes_path}`",
        f"- 原始响应: `{raw_output_path}`",
    ]
    if uploaded_video_names:
        summary.extend(["", "## 已上传视频", "", ", ".join(uploaded_video_names)])
    pipeline.write_text(summary_path, "\n".join(summary) + "\n")
    pipeline.write_text(raw_output_path, "\n".join(raw_blocks))
    print(f"视频理解已生成: {summary_path}")
    print(f"角色表: {characters_path}")
    print(f"画面笔记: {notes_path}")
    print(f"视频数: {len(videos)}")
    return summary_path


def translate_payload(
    project: Path,
    *,
    model: str,
    temperature: float = 0.2,
    max_completion_tokens: int = 12000,
    provider_config: dict | None = None,
    api_key_value: str | None = None,
    payload_path: Path | None = None,
) -> Path:
    payload_path = payload_path or project / "04_术语替换后" / "translation_payload_quality.txt"
    output_path = project / "05_AI翻译返回" / "translated.txt"
    raw_output_path = project / "07_QA检查" / "openai_translation_raw.txt"

    if not payload_path.exists():
        raise OpenAIAPIError(f"找不到翻译包: {payload_path}")

    payload = pipeline.read_text(payload_path)
    config = normalize_provider_config(provider_config)
    client = AIChatClient(_resolve_api_key(config, api_key_value), config)
    result, used_model = _chat_completion_with_fallback(
        client,
        config,
        preferred_model=model,
        messages=[
            {
                "role": "system",
                "content": "你是纯文本字幕翻译接口。请只输出最终翻译文本，不要解释，不要加标题，不要加 Markdown。",
            },
            {"role": "user", "content": payload},
        ],
        temperature=temperature,
        max_completion_tokens=max_completion_tokens,
        api_key_value=api_key_value,
    )

    translated = _extract_marked_text(result.content)
    if "--- START OF FILE" not in translated or "--- END OF FILE" not in translated:
        pipeline.write_text(raw_output_path, result.content)
        raise OpenAIAPIError(
            f"翻译返回没有保留文件边界标记，原始结果已保存到 {raw_output_path}"
        )

    pipeline.write_text(output_path, translated.rstrip() + "\n")
    pipeline.write_text(project / "07_QA检查" / "openai_used_model.txt", used_model + "\n")
    return output_path

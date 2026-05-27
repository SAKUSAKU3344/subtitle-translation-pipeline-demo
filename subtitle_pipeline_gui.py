#!/usr/bin/env python3
"""
Local GUI wrapper for subtitle_pipeline.py.

This is a first usable desktop shell over the existing pipeline. It keeps the
current file-based workflow but makes the common steps clickable.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import shutil
import queue
import sys
import threading
import traceback
import time
from pathlib import Path
from tkinter import (
    END,
    BooleanVar,
    Listbox,
    Text,
    VERTICAL,
    Tk,
    Toplevel,
    StringVar,
    filedialog,
    messagebox,
    simpledialog,
)
from tkinter import ttk

import subtitle_pipeline as pipeline
import openai_ai


def _resource_root() -> Path:
    if getattr(sys, "frozen", False):
        bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        return bundle_root
    return Path(__file__).resolve().parent


def _default_workspace_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(os.environ.get("SUBTITLE_PIPELINE_WORKSPACE", Path.home() / "Documents" / "subtitle-translation-pipeline"))
    return Path(__file__).resolve().parent


RESOURCE_ROOT = _resource_root()
DEFAULT_WORKSPACE_ROOT = _default_workspace_root()


class SubtitlePipelineApp:
    def __init__(self, root: Tk) -> None:
        self.root = root
        self.root.title("字幕翻译流水线")
        self.root.geometry("1360x860")
        self.root.minsize(1180, 760)
        self._setup_style()

        self.log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self.current_project = StringVar(value="")
        self.root_path = StringVar(value=str(DEFAULT_WORKSPACE_ROOT))
        self.new_project_name = StringVar(value="")
        self.status_text = StringVar(value="请选择项目或新建项目")
        self.busy_text = StringVar(value="空闲")
        self.ai_status_text = StringVar(value="AI: 未配置")
        self.import_hint = StringVar(value="先导入视频和原字幕，再点一键开始。")

        self._build_ui()
        self.refresh_projects()
        self.root.after(120, self._drain_log_queue)

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass

        bg = "#f5f7fa"
        accent = "#2563eb"
        accent_dark = "#1d4ed8"
        muted = "#5b6677"

        self.root.configure(bg=bg)
        style.configure("TFrame", background=bg)
        style.configure("TLabel", background=bg, foreground="#111827")
        style.configure("Muted.TLabel", background=bg, foreground=muted)
        style.configure("Header.TLabel", background=bg, foreground="#111827", font=("Segoe UI", 14, "bold"))
        style.configure("Status.TLabel", background=bg, foreground=muted)
        style.configure("TButton", padding=(12, 6))
        style.configure("Accent.TButton", padding=(12, 8), background=accent, foreground="white")
        style.map("Accent.TButton", background=[("active", accent_dark)])
        style.configure("TEntry", padding=5)
        style.configure("TLabelframe", background=bg, borderwidth=1, relief="solid")
        style.configure("TLabelframe.Label", background=bg, foreground="#111827", font=("Segoe UI", 10, "bold"))
        style.configure("Treeview", background="#ffffff", fieldbackground="#ffffff", foreground="#111827", rowheight=26)
        style.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"))

    def _build_ui(self) -> None:
        self.root.columnconfigure(1, weight=1)
        self.root.rowconfigure(1, weight=1)

        top = ttk.Frame(self.root, padding=10)
        top.grid(row=0, column=0, columnspan=2, sticky="ew")
        top.columnconfigure(1, weight=1)

        ttk.Label(top, text="工程根目录", style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        root_entry = ttk.Entry(top, textvariable=self.root_path)
        root_entry.grid(row=0, column=1, sticky="ew", padx=(8, 8))
        ttk.Button(top, text="选择", command=self.choose_root).grid(row=0, column=2, sticky="e")
        ttk.Button(top, text="刷新项目", command=self.refresh_projects).grid(row=0, column=3, sticky="e", padx=(8, 0))

        ttk.Label(top, textvariable=self.busy_text, style="Status.TLabel").grid(row=1, column=1, sticky="w", pady=(8, 0))
        ttk.Label(top, textvariable=self.ai_status_text, style="Status.TLabel").grid(row=1, column=2, sticky="w", pady=(8, 0))
        ttk.Label(top, textvariable=self.import_hint, style="Status.TLabel").grid(row=1, column=3, sticky="e", pady=(8, 0))

        left = ttk.Frame(self.root, padding=(10, 0, 10, 10))
        left.grid(row=1, column=0, sticky="nsw")
        left.rowconfigure(2, weight=1)

        ttk.Label(left, text="项目列表", style="Header.TLabel").grid(row=0, column=0, sticky="w")
        self.project_list = ttk.Treeview(left, columns=("path",), show="tree")
        self.project_list.grid(row=2, column=0, sticky="nsew")
        self.project_list.bind("<<TreeviewSelect>>", self._on_project_select)

        list_scroll = ttk.Scrollbar(left, orient=VERTICAL, command=self.project_list.yview)
        self.project_list.configure(yscrollcommand=list_scroll.set)
        list_scroll.grid(row=2, column=1, sticky="ns")

        new_box = ttk.Frame(left)
        new_box.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        new_box.columnconfigure(0, weight=1)
        ttk.Entry(new_box, textvariable=self.new_project_name).grid(row=0, column=0, sticky="ew")
        ttk.Button(new_box, text="新建项目", command=self.create_project).grid(row=0, column=1, padx=(8, 0))

        ttk.Button(left, text="打开项目文件夹", command=self.open_project_folder).grid(row=4, column=0, columnspan=2, sticky="ew", pady=(10, 0))

        main = ttk.Frame(self.root, padding=(0, 0, 10, 10))
        main.grid(row=1, column=1, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(4, weight=1)

        header = ttk.Frame(main)
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="当前项目", style="Header.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(header, textvariable=self.current_project).grid(row=1, column=0, sticky="w")
        ttk.Label(header, textvariable=self.status_text).grid(row=2, column=0, sticky="w", pady=(2, 0))

        actions = ttk.LabelFrame(main, text="开始使用", padding=10)
        actions.grid(row=1, column=0, sticky="ew", pady=(12, 12))
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        actions.columnconfigure(2, weight=1)
        ttk.Button(actions, text="导入素材", command=self.open_import_dialog).grid(row=0, column=0, sticky="ew", padx=4, pady=4)
        ttk.Button(actions, text="一键开始", style="Accent.TButton", command=self.run_full_pipeline_selected).grid(row=0, column=1, sticky="ew", padx=4, pady=4)
        ttk.Button(actions, text="术语表编辑", command=self.open_glossary_editor).grid(row=0, column=2, sticky="ew", padx=4, pady=4)
        ttk.Button(actions, text="AI 设置", command=self.open_ai_settings).grid(row=1, column=0, sticky="ew", padx=4, pady=4)

        review = ttk.LabelFrame(main, text="验收", padding=8)
        review.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        for i in range(3):
            review.columnconfigure(i, weight=1)
        ttk.Button(review, text="打开翻译结果", command=self.open_translated_result).grid(row=0, column=0, sticky="ew", padx=4, pady=4)
        ttk.Button(review, text="打开输出目录", command=self.open_translation_folder).grid(row=0, column=1, sticky="ew", padx=4, pady=4)
        ttk.Button(review, text="打开 QA 目录", command=self.open_qa_folder).grid(row=0, column=2, sticky="ew", padx=4, pady=4)

        advanced = ttk.LabelFrame(main, text="高级步骤", padding=8)
        advanced.grid(row=3, column=0, sticky="ew", pady=(0, 12))
        for i in range(5):
            advanced.columnconfigure(i, weight=1)
        buttons = [
            ("初始化", self.init_current_project),
            ("提取字幕", self.run_extract),
            ("合并给 AI", self.run_merge),
            ("视频理解", self.run_video_reference),
            ("AI 术语抽取", self.run_ai_glossary_extract),
            ("术语替换", self.run_replace),
            ("生成翻译包", self.run_payload),
            ("拆分返回", self.run_split),
            ("检查", self.run_check),
            ("术语输入", self.run_localize_input),
            ("应用本地化", self.run_apply_localization),
            ("素材索引", self.run_media_index),
        ]
        for idx, (label, cmd) in enumerate(buttons):
            ttk.Button(advanced, text=label, command=cmd).grid(row=idx // 5, column=idx % 5, sticky="ew", padx=4, pady=4)

        preview = ttk.Frame(main)
        preview.grid(row=4, column=0, sticky="ew")
        preview.columnconfigure(0, weight=1)
        preview.columnconfigure(1, weight=1)
        preview.columnconfigure(2, weight=1)

        self.detail_text = self._make_text_panel(preview, "项目详情", 0)
        self.output_text = self._make_text_panel(preview, "运行输出", 1)
        self.review_text = self._make_text_panel(preview, "验收预览", 2)

        log_frame = ttk.LabelFrame(main, text="日志", padding=8)
        log_frame.grid(row=5, column=0, sticky="nsew")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        self.log = Text(log_frame, height=18, wrap="word")
        self.log.grid(row=0, column=0, sticky="nsew")
        log_scroll = ttk.Scrollbar(log_frame, orient=VERTICAL, command=self.log.yview)
        self.log.configure(yscrollcommand=log_scroll.set)
        log_scroll.grid(row=0, column=1, sticky="ns")

        self._append_log("界面已启动。选择一个项目或新建项目后开始。")
        self.refresh_ai_status()

    def _make_text_panel(self, parent: ttk.Frame, title: str, column: int) -> ttk.Frame:
        frame = ttk.LabelFrame(parent, text=title, padding=8)
        frame.grid(row=0, column=column, sticky="nsew", padx=(0, 8) if column == 0 else (8, 0))
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        text = Text(frame, height=12, wrap="word")
        text.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(frame, orient=VERTICAL, command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.grid(row=0, column=1, sticky="ns")
        if title == "项目详情":
            self.detail = text
        elif title == "验收预览":
            self.review = text
        else:
            self.output = text
        return frame

    def choose_root(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.root_path.get() or str(DEFAULT_WORKSPACE_ROOT))
        if chosen:
            self.root_path.set(chosen)
            self.refresh_projects()

    def projects_dir(self) -> Path:
        return Path(self.root_path.get()).resolve() / "projects"

    def selected_project_path(self) -> Path | None:
        selection = self.project_list.selection()
        if not selection:
            return None
        values = self.project_list.item(selection[0], "values")
        if not values:
            return None
        return Path(values[0])

    def refresh_projects(self) -> None:
        root = self.projects_dir()
        root.mkdir(parents=True, exist_ok=True)
        for item in self.project_list.get_children():
            self.project_list.delete(item)
        for project in sorted([p for p in root.iterdir() if p.is_dir()], key=lambda p: pipeline.natural_sort_key(p.name)):
            self.project_list.insert("", "end", text=project.name, values=(str(project),))
        self._set_detail("请选择一个项目。\n\n当前扫描目录:\n" + str(root))
        self._set_review("请选择一个项目后查看翻译预览。")

    def _on_project_select(self, _event: object) -> None:
        project = self.selected_project_path()
        if project is None:
            return
        self.current_project.set(str(project))
        self.refresh_ai_status()
        self.refresh_project_detail(project)

    def refresh_project_detail(self, project: Path) -> None:
        detail = self.capture_output(pipeline.status, project)
        self.status_text.set(f"当前项目状态: {project.name}")
        self.refresh_ai_status()
        self._set_detail(detail)
        self._update_import_hint(project)
        self.refresh_translation_preview(project)

    def _update_import_hint(self, project: Path | None) -> None:
        if project is None:
            self.import_hint.set("先导入视频和原字幕，再点一键开始。")
            return
        translated = project / "05_AI翻译返回" / "translated.txt"
        if translated.exists():
            self.import_hint.set("翻译已完成，可直接打开结果验收。")
        else:
            self.import_hint.set("先导入视频和原字幕，再点一键开始。")

    def refresh_translation_preview(self, project: Path | None) -> None:
        if project is None:
            self._set_review("请选择一个项目后查看翻译预览。")
            return
        translated = project / "05_AI翻译返回" / "translated.txt"
        if not translated.exists():
            self._set_review(
                "翻译结果还没有生成。\n\n"
                "完成一键流程后，这里会直接显示 translated.txt 的前几段内容，方便你先做验收。"
            )
            return
        try:
            text = pipeline.read_text(translated)
        except Exception as exc:
            self._set_review(f"无法读取翻译结果：\n{exc}")
            return
        preview_text = text.strip()
        if len(preview_text) > 8000:
            preview_text = preview_text[:8000] + "\n\n……（已截断）"
        self._set_review(preview_text)

    def create_project(self) -> None:
        name = self.new_project_name.get().strip()
        if not name:
            messagebox.showinfo("提示", "先输入项目名。")
            return
        project = self.projects_dir() / name
        self._run_background(
            f"初始化项目 {name}",
            lambda: self._run_with_output(pipeline.init_project, project, False),
            post=lambda: self._refresh_after_project_change(project),
        )

    def init_current_project(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先在左侧选择一个项目，或在下方输入新项目名。")
            return
        self._run_background(
            f"重新初始化 {project.name}",
            lambda: self._run_with_output(pipeline.init_project, project, True),
            post=lambda: self._refresh_after_project_change(project),
        )

    def open_project_folder(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目。")
            return
        import os

        os.startfile(project)

    def open_translated_result(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目。")
            return
        translated = project / "05_AI翻译返回" / "translated.txt"
        if not translated.exists():
            messagebox.showinfo("提示", f"还没有找到翻译结果：\n{translated}")
            return
        import os

        os.startfile(translated)

    def open_translation_folder(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目。")
            return
        folder = project / "05_AI翻译返回"
        folder.mkdir(parents=True, exist_ok=True)
        import os

        os.startfile(folder)

    def open_qa_folder(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目。")
            return
        folder = project / "07_QA检查"
        folder.mkdir(parents=True, exist_ok=True)
        import os

        os.startfile(folder)

    def run_extract(self) -> None:
        self._run_on_selected("extract", lambda project: pipeline.extract(project))

    def run_merge(self) -> None:
        self._run_on_selected("merge", lambda project: pipeline.merge(project))

    def run_localize_input(self) -> None:
        self._run_on_selected("localize-input", lambda project: pipeline.glossary_for_localization(project))

    def run_ai_glossary_extract(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目。")
            return
        ai_config = pipeline.get_ai_config(project)
        if not bool(ai_config.get("enabled", False)) or not openai_ai.api_ready(ai_config):
            messagebox.showinfo("提示", "请先在 AI 设置里启用自动流程并配置可用的 API Key。")
            return
        self._run_background(
            f"AI 术语抽取: {project.name}",
            lambda: self._run_with_output(
                openai_ai.generate_glossary_candidates,
                project,
                model=ai_config["localization_model"],
                temperature=float(ai_config["temperature"]),
                max_completion_tokens=min(int(ai_config["max_completion_tokens"]), 4096),
                provider_config=ai_config,
            ),
            post=lambda: self.refresh_project_detail(project),
        )

    def run_video_reference(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目。")
            return
        ai_config = pipeline.get_ai_config(project)
        self._run_background(
            f"视频理解: {project.name}",
            lambda: self._run_with_output(
                openai_ai.generate_video_reference,
                project,
                model=ai_config["localization_model"],
                temperature=float(ai_config["temperature"]),
                max_completion_tokens=min(int(ai_config["max_completion_tokens"]), 4096),
                provider_config=ai_config,
            ),
            post=lambda: self.refresh_project_detail(project),
        )

    def run_apply_localization(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目。")
            return
        localization_json = project / "03_术语表" / "entity_localization.json"
        if not localization_json.exists():
            messagebox.showinfo(
                "提示",
                f"还没有找到本地化回传文件：\n{localization_json}\n\n请先把 AI 返回内容保存到这个文件，再继续。",
            )
            return
        self._run_background(
            f"apply-localization: {project.name}",
            lambda: self._run_with_output(pipeline.apply_localization, project, localization_json),
            post=lambda: self.refresh_project_detail(project),
        )

    def run_replace(self) -> None:
        self._run_on_selected("replace", lambda project: pipeline.replace_terms(project))

    def run_payload(self) -> None:
        self._run_on_selected("payload", lambda project: pipeline.build_compact_translation_payload(project))

    def run_split(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目。")
            return
        translated = project / "05_AI翻译返回" / "translated.txt"
        if not translated.exists():
            messagebox.showinfo(
                "提示",
                f"还没有找到 AI 翻译返回文件：\n{translated}\n\n请先把翻译结果保存到这个文件，再继续。",
            )
            return
        self._run_background(
            f"split: {project.name}",
            lambda: self._run_with_output(pipeline.split, project, translated),
            post=lambda: self.refresh_project_detail(project),
        )

    def run_check(self) -> None:
        self._run_on_selected("check", lambda project: pipeline.check(project))

    def run_media_index(self) -> None:
        self._run_on_selected("media-index", lambda project: pipeline.media_index(project))

    def run_full_pipeline_selected(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目，或者先导入素材。")
            return
        self._run_background(
            f"一键开始: {project.name}",
            lambda: self._run_full_pipeline(project),
            post=lambda: self.refresh_project_detail(project),
            show_final_output=False,
        )

    def _run_full_pipeline(self, project: Path) -> str:
        outputs: list[str] = []
        report_lines: list[str] = []
        ai_config = pipeline.get_ai_config(project)
        ai_enabled = bool(ai_config.get("enabled", False))
        api_ready = openai_ai.api_ready(ai_config)
        use_ai = ai_enabled and api_ready
        started_at = time.perf_counter()
        run_stamp = time.strftime("%Y%m%d_%H%M%S")
        report_path = project / "07_QA检查" / f"pipeline_run_{run_stamp}.log"

        def run_step(label: str, fn) -> None:
            step_started = time.perf_counter()
            self.log_queue.put(("log", f"[步骤开始] {label}"))
            self.log_queue.put(("status", f"当前步骤: {label}"))
            text = self._run_with_output(fn)
            elapsed = time.perf_counter() - step_started
            cleaned = text.strip()
            if cleaned:
                block = f"===== {label} ({elapsed:.2f}s) =====\n{cleaned}\n"
                outputs.append(block)
                self.log_queue.put(("output_append", block))
                report_lines.append(f"{label}: 成功，耗时 {elapsed:.2f}s，输出 {len(cleaned.splitlines())} 行")
            else:
                block = f"===== {label} ({elapsed:.2f}s) =====\n<无额外输出>\n"
                outputs.append(block)
                self.log_queue.put(("output_append", block))
                report_lines.append(f"{label}: 成功，耗时 {elapsed:.2f}s，无额外输出")
            self.log_queue.put(("log", f"[步骤完成] {label}，耗时 {elapsed:.2f}s"))

        run_step("初始化工程", lambda: pipeline.init_project(project, False))
        run_step("复制提示词", lambda: pipeline.copy_prompts(project, RESOURCE_ROOT))
        run_step("提取字幕", lambda: pipeline.extract(project))
        run_step("合并给 AI", lambda: pipeline.merge(project))
        run_step(
            "视频理解",
            lambda: openai_ai.generate_video_reference(
                project,
                model=ai_config["localization_model"],
                temperature=float(ai_config["temperature"]),
                max_completion_tokens=min(int(ai_config["max_completion_tokens"]), 4096),
                provider_config=ai_config,
            ),
        )
        if use_ai:
            try:
                run_step(
                    "AI 抽取术语/人名候选",
                    lambda: openai_ai.generate_glossary_candidates(
                        project,
                        model=ai_config["localization_model"],
                        temperature=float(ai_config["temperature"]),
                        max_completion_tokens=min(int(ai_config["max_completion_tokens"]), 4096),
                        provider_config=ai_config,
                    ),
                )
            except openai_ai.OpenAIAPIError as exc:
                error_path = project / "07_QA检查" / "ai_last_error.txt"
                detail = (
                    "===== AI 术语抽取失败 =====\n"
                    f"{exc}\n\n"
                    "这一步用于从合并字幕里抽出人名、地名、组织名和固定术语。\n"
                    "请确认 API 可用后再重新开始。\n"
                )
                outputs.append(detail)
                report_lines.append("AI 术语抽取: 失败，已写入错误摘要")
                self.log_queue.put(("output_append", detail))
                self.log_queue.put(("log", "[提示] AI 术语抽取失败，已停止后续步骤"))
                pipeline.write_text(error_path, str(exc) + "\n")
                pipeline.write_text(report_path, "\n".join(outputs))
                return "\n".join(outputs)
        run_step("生成术语输入", lambda: pipeline.glossary_for_localization(project))
        entities_file = project / "03_术语表" / "entities_for_localization.json"
        entity_count = self._count_json_items(entities_file)
        localization_json = project / "03_术语表" / "entity_localization.json"
        if entity_count > 0:
            if use_ai:
                run_step(
                "AI 实体本地化",
                lambda: openai_ai.generate_entity_localization(
                        project,
                        model=ai_config["localization_model"],
                        temperature=float(ai_config["temperature"]),
                        max_completion_tokens=min(int(ai_config["max_completion_tokens"]), 4096),
                        provider_config=ai_config,
                    ),
                )
            if localization_json.exists():
                run_step("应用本地化", lambda: pipeline.apply_localization(project, input_file=localization_json))
            else:
                outputs.append(
                    "===== 停止 =====\n"
                    f"需要处理的实体数: {entity_count}\n"
                    f"本地化结果缺失: {localization_json}\n"
                    + (
                        "OpenAI 已启用但本地化没有成功写回，请查看日志。\n"
                        if use_ai
                        else "请在 AI 设置里启用 AI 自动流程，或把本地化结果保存到这个文件后再继续。\n"
                    )
                )
                self.log_queue.put(("output_append", outputs[-1]))
                pipeline.write_text(report_path, "\n".join(outputs))
                return "\n".join(outputs)
        else:
            skip_block = (
                "===== 跳过 =====\n"
                "本地化输入里没有可处理的实体，已自动跳过实体本地化这一步。\n"
            )
            outputs.append(skip_block)
            self.log_queue.put(("output_append", skip_block))
            report_lines.append("实体本地化: 跳过，没有可处理的实体")

        run_step("术语替换", lambda: pipeline.replace_terms(project))
        run_step("生成翻译包", lambda: pipeline.build_compact_translation_payload(project))

        translated = project / "05_AI翻译返回" / "translated.txt"
        if use_ai:
            try:
                run_step(
                    "AI 翻译",
                    lambda: openai_ai.translate_payload(
                        project,
                        model=ai_config["translation_model"],
                        temperature=float(ai_config["temperature"]),
                        max_completion_tokens=int(ai_config["max_completion_tokens"]),
                        provider_config=ai_config,
                    ),
                )
            except openai_ai.OpenAIAPIError as exc:
                error_path = project / "07_QA检查" / "ai_last_error.txt"
                detail = (
                    "===== AI 翻译失败 =====\n"
                    f"{exc}\n\n"
                    "这通常表示 API 额度不足、计费未开通，或者该账号当前没有可用调用权限。\n"
                    "请先去对应平台确认额度和计费状态，再重新开始。\n"
                )
                outputs.append(detail)
                report_lines.append("AI 翻译: 失败，已写入错误摘要")
                self.log_queue.put(("output_append", detail))
                self.log_queue.put(("log", "[提示] AI 翻译失败，已停止后续步骤"))
                pipeline.write_text(error_path, str(exc) + "\n")
                pipeline.write_text(report_path, "\n".join(outputs))
                return "\n".join(outputs)
        if translated.exists():
            run_step("拆分 AI 返回", lambda: pipeline.split(project))
            run_step("检查结果", lambda: pipeline.check(project))
        else:
            outputs.append(
                "===== 提示 =====\n"
                "未发现 05_AI翻译返回/translated.txt，已完成到翻译前准备。\n"
                + (
                    "OpenAI 已启用并已执行翻译，若仍未生成文件，请查看日志。\n"
                    if use_ai
                    else "请把 AI 翻译结果保存到该文件后，再点一次一键开始继续拆分和检查。\n"
                )
            )
            self.log_queue.put(("output_append", outputs[-1]))

        total_elapsed = time.perf_counter() - started_at
        summary_block = (
            "===== 运行摘要 =====\n"
            f"总耗时: {total_elapsed:.2f}s\n"
            f"报告文件: {report_path}\n"
            + "\n".join(report_lines)
            + ("\n" if report_lines else "")
        )
        outputs.append(summary_block)
        self.log_queue.put(("output_append", summary_block))
        pipeline.write_text(report_path, "\n".join(outputs))

        return "\n".join(outputs)

    def _count_json_items(self, path: Path) -> int:
        if not path.exists():
            return 0
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            return 0
        return len(data) if isinstance(data, list) else 0

    def open_import_dialog(self) -> None:
        target = self.selected_project_path()
        if target is None:
            name = simpledialog.askstring("新建项目", "输入项目名：", parent=self.root)
            if not name:
                return
            target = self.projects_dir() / name.strip()
        ImportDialog(self.root, target, on_done=self._after_import_finished)

    def _after_import_finished(self, project: Path, auto_run: bool) -> None:
        self._refresh_after_project_change(project)
        self._select_project(project)
        self.current_project.set(str(project))
        if auto_run:
            self.run_full_pipeline_selected_for(project)

    def run_full_pipeline_selected_for(self, project: Path) -> None:
        self._run_background(
            f"一键开始: {project.name}",
            lambda: self._run_full_pipeline(project),
            post=lambda: self.refresh_project_detail(project),
            show_final_output=False,
        )

    def _select_project(self, project: Path) -> None:
        for item in self.project_list.get_children():
            values = self.project_list.item(item, "values")
            if values and Path(values[0]) == project:
                self.project_list.selection_set(item)
                self.project_list.see(item)
                break

    def open_glossary_editor(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目。")
            return
        GlossaryEditor(self.root, project, on_saved=lambda: self.refresh_project_detail(project))

    def refresh_ai_status(self) -> None:
        project = self.selected_project_path()
        if project is None:
            self.ai_status_text.set("AI: 未选择项目")
            return
        config = pipeline.load_config(project)
        ai_config = config.get("ai", {})
        if not isinstance(ai_config, dict):
            ai_config = {}
        enabled = bool(ai_config.get("enabled", False))
        provider = str(ai_config.get("provider", "openai"))
        provider_label = AISettingsDialog.PROVIDER_CHOICES.get(provider, provider)
        loc_model = str(ai_config.get("localization_model", "gpt-5.4-mini"))
        trans_model = str(ai_config.get("translation_model", "gpt-5.5"))
        env_var = str(ai_config.get("api_key_env_var", "OPENAI_API_KEY"))
        key_status = f"已检测到 {env_var}" if openai_ai.api_ready(ai_config) else f"未检测到 {env_var}"
        if enabled:
            self.ai_status_text.set(f"AI: {provider_label} 已启用 {loc_model} / {trans_model} | {key_status}")
        else:
            self.ai_status_text.set(f"AI: {provider_label} 未启用 | {key_status}")

    def open_ai_settings(self) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目。")
            return
        AISettingsDialog(
            self.root,
            project,
            on_saved=lambda: self.refresh_ai_status(),
        )

    def _run_on_selected(self, action_name: str, fn) -> None:
        project = self.selected_project_path()
        if project is None:
            messagebox.showinfo("提示", "先选择一个项目。")
            return
        self._run_background(
            f"{action_name}: {project.name}",
            lambda: self._run_with_output(fn, project),
            post=lambda: self.refresh_project_detail(project),
        )

    def _run_with_output(self, fn, *args, **kwargs) -> str:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            result = fn(*args, **kwargs)
            if result is not None:
                print(result)
        return buffer.getvalue()

    def capture_output(self, fn, *args, **kwargs) -> str:
        try:
            return self._run_with_output(fn, *args, **kwargs)
        except SystemExit as exc:
            return str(exc)
        except Exception:
            return traceback.format_exc()

    def _run_background(self, label: str, task, post=None, show_final_output: bool = True) -> None:
        if self.busy_text.get() != "空闲":
            messagebox.showinfo("提示", "有任务正在运行，请先等它结束。")
            return

        self.busy_text.set(f"运行中: {label}")
        self.log_queue.put(("output_clear", ""))
        self._append_log(f"[开始] {label}")
        self.output.delete("1.0", END)
        self.output.insert(END, f"运行中: {label}\n")

        def worker() -> None:
            try:
                output = task()
                if show_final_output and output:
                    self.log_queue.put(("output_append", output))
                self.log_queue.put(("log", f"[完成] {label}"))
                self.log_queue.put(("busy", "空闲"))
                if post:
                    self.log_queue.put(("post", ""))
            except BaseException:
                self.log_queue.put(("output_append", traceback.format_exc()))
                self.log_queue.put(("log", f"[失败] {label}"))
                self.log_queue.put(("error", f"{label} 运行失败，请查看日志。"))
                self.log_queue.put(("busy", "空闲"))

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_after_project_change(self, project: Path) -> None:
        self.current_project.set(str(project))
        self.refresh_projects()
        self.refresh_ai_status()
        self.refresh_project_detail(project)

    def _set_detail(self, text: str) -> None:
        self.detail.delete("1.0", END)
        self.detail.insert(END, text)

    def _set_review(self, text: str) -> None:
        self.review.delete("1.0", END)
        self.review.insert(END, text)

    def _append_log(self, text: str) -> None:
        self.log.insert(END, text + "\n")
        self.log.see(END)

    def _drain_log_queue(self) -> None:
        try:
            while True:
                kind, payload = self.log_queue.get_nowait()
                if kind == "output":
                    self.output.insert(END, payload or "")
                    self.output.see(END)
                elif kind == "output_append":
                    if self.output.get("1.0", END).strip():
                        self.output.insert(END, "\n")
                    self.output.insert(END, payload or "")
                    self.output.see(END)
                elif kind == "output_clear":
                    self.output.delete("1.0", END)
                elif kind == "log":
                    self._append_log(payload)
                elif kind == "busy":
                    self.busy_text.set(payload)
                elif kind == "status":
                    self.status_text.set(payload)
                elif kind == "error":
                    messagebox.showerror("运行失败", payload)
                elif kind == "post":
                    project = self.selected_project_path()
                    if project is not None:
                        self.refresh_project_detail(project)
        except queue.Empty:
            pass
        self.root.after(120, self._drain_log_queue)


class ImportDialog:
    def __init__(self, master: Tk, project: Path, on_done) -> None:
        self.master = master
        self.project = project
        self.on_done = on_done
        self.video_files: list[Path] = []
        self.subtitle_files: list[Path] = []
        self.auto_run = BooleanVar(value=True)

        self.window = Toplevel(master)
        self.window.title("导入素材")
        self.window.geometry("760x520")
        self.window.transient(master)
        self.window.grab_set()

        self._build_ui()

    def _build_ui(self) -> None:
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(1, weight=1)

        top = ttk.Frame(self.window, padding=12)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text="项目").grid(row=0, column=0, sticky="w")
        ttk.Label(top, text=str(self.project), font=("Segoe UI", 10, "bold")).grid(row=1, column=0, sticky="w", pady=(2, 0))
        ttk.Label(top, text="请选择视频和原字幕文件，导入后可以自动开始整套流程。").grid(row=2, column=0, sticky="w", pady=(6, 0))

        body = ttk.Frame(self.window, padding=(12, 0, 12, 12))
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(1, weight=1)

        video_box = ttk.LabelFrame(body, text="视频文件", padding=8)
        video_box.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        video_box.rowconfigure(0, weight=1)
        video_box.columnconfigure(0, weight=1)
        self.video_list = Listbox(video_box, height=12, selectmode="extended")
        self.video_list.grid(row=0, column=0, sticky="nsew")
        video_scroll = ttk.Scrollbar(video_box, orient=VERTICAL, command=self.video_list.yview)
        self.video_list.configure(yscrollcommand=video_scroll.set)
        video_scroll.grid(row=0, column=1, sticky="ns")
        ttk.Button(video_box, text="添加视频", command=self.add_videos).grid(row=1, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(video_box, text="删除选中", command=lambda: self.remove_selected(self.video_files, self.video_list)).grid(row=2, column=0, sticky="ew", pady=(6, 0))

        sub_box = ttk.LabelFrame(body, text="原字幕文件", padding=8)
        sub_box.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        sub_box.rowconfigure(0, weight=1)
        sub_box.columnconfigure(0, weight=1)
        self.subtitle_list = Listbox(sub_box, height=12, selectmode="extended")
        self.subtitle_list.grid(row=0, column=0, sticky="nsew")
        sub_scroll = ttk.Scrollbar(sub_box, orient=VERTICAL, command=self.subtitle_list.yview)
        self.subtitle_list.configure(yscrollcommand=sub_scroll.set)
        sub_scroll.grid(row=0, column=1, sticky="ns")
        ttk.Button(sub_box, text="添加字幕", command=self.add_subtitles).grid(row=1, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(sub_box, text="删除选中", command=lambda: self.remove_selected(self.subtitle_files, self.subtitle_list)).grid(row=2, column=0, sticky="ew", pady=(6, 0))

        bottom = ttk.Frame(self.window, padding=12)
        bottom.grid(row=2, column=0, sticky="ew")
        bottom.columnconfigure(0, weight=1)
        ttk.Checkbutton(bottom, text="导入后自动开始", variable=self.auto_run).grid(row=0, column=0, sticky="w")
        ttk.Button(bottom, text="取消", command=self.window.destroy).grid(row=0, column=1, sticky="e", padx=(0, 8))
        ttk.Button(bottom, text="导入并继续", command=self.confirm).grid(row=0, column=2, sticky="e")

    def add_videos(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self.window,
            title="选择视频文件",
            filetypes=[("视频文件", "*.mp4 *.mov *.mkv *.avi *.m4v"), ("所有文件", "*.*")],
        )
        self._add_paths(self.video_files, self.video_list, paths)

    def add_subtitles(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self.window,
            title="选择原字幕文件",
            filetypes=[("字幕和文本", "*.srt *.ass *.ssa *.txt"), ("所有文件", "*.*")],
        )
        self._add_paths(self.subtitle_files, self.subtitle_list, paths)

    def _add_paths(self, target: list[Path], listbox: Listbox, paths) -> None:
        for raw in paths:
            path = Path(raw).resolve()
            if path not in target:
                target.append(path)
                listbox.insert(END, path.name)

    def remove_selected(self, target: list[Path], listbox: Listbox) -> None:
        selected = list(listbox.curselection())
        if not selected:
            return
        for index in reversed(selected):
            del target[index]
            listbox.delete(index)

    def confirm(self) -> None:
        if not self.subtitle_files:
            messagebox.showinfo("提示", "至少要选一个原字幕文件。", parent=self.window)
            return

        pipeline.init_project(self.project, force=False)
        pipeline.copy_prompts(self.project, RESOURCE_ROOT)

        video_dir = self.project / "00_视频参考"
        sub_dir = self.project / "00_原始字幕_srt_ass"
        video_dir.mkdir(parents=True, exist_ok=True)
        sub_dir.mkdir(parents=True, exist_ok=True)

        for src in self.video_files:
            shutil.copy2(src, video_dir / src.name)
        for src in self.subtitle_files:
            shutil.copy2(src, sub_dir / src.name)

        self.window.destroy()
        self.on_done(self.project, self.auto_run.get())


class GlossaryEditor:
    HEADERS = ["原文", "译文", "类型", "备注", "是否锁定"]

    def __init__(self, master: Tk, project: Path, on_saved=None) -> None:
        self.master = master
        self.project = project
        self.on_saved = on_saved
        self.path = self._resolve_path()
        self.rows: list[dict[str, str]] = []
        self.current_index: int | None = None

        self.window = Toplevel(master)
        self.window.title("术语表编辑")
        self.window.geometry("1100x640")
        self.window.transient(master)
        self.window.grab_set()

        self.vars = {key: StringVar(value="") for key in self.HEADERS}
        self._build_ui()
        self.reload()

    def _resolve_path(self) -> Path:
        localized = self.project / "03_术语表" / "glossary_localized.csv"
        source = self.project / "03_术语表" / "glossary.csv"
        return localized if localized.exists() else source

    def _build_ui(self) -> None:
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(1, weight=1)

        top = ttk.Frame(self.window, padding=12)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text=f"项目: {self.project.name}", font=("Segoe UI", 11, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(top, text=str(self.path)).grid(row=1, column=0, sticky="w", pady=(4, 0))

        body = ttk.Frame(self.window, padding=(12, 0, 12, 12))
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=2)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        list_frame = ttk.LabelFrame(body, text="术语列表", padding=8)
        list_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        list_frame.rowconfigure(0, weight=1)
        list_frame.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(list_frame, columns=self.HEADERS, show="headings", selectmode="browse")
        for header in self.HEADERS:
            self.tree.heading(header, text=header)
            self.tree.column(header, width=140, anchor="w")
        self.tree.column("原文", width=180)
        self.tree.column("译文", width=180)
        self.tree.grid(row=0, column=0, sticky="nsew")
        tree_scroll = ttk.Scrollbar(list_frame, orient=VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        tree_scroll.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        buttons = ttk.Frame(list_frame)
        buttons.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        for idx in range(4):
            buttons.columnconfigure(idx, weight=1)
        ttk.Button(buttons, text="新增行", command=self.add_row).grid(row=0, column=0, sticky="ew", padx=2)
        ttk.Button(buttons, text="删除行", command=self.delete_row).grid(row=0, column=1, sticky="ew", padx=2)
        ttk.Button(buttons, text="重新载入", command=self.reload).grid(row=0, column=2, sticky="ew", padx=2)
        ttk.Button(buttons, text="打开文件夹", command=self.open_folder).grid(row=0, column=3, sticky="ew", padx=2)

        edit = ttk.LabelFrame(body, text="编辑当前行", padding=8)
        edit.grid(row=0, column=1, sticky="nsew")
        edit.columnconfigure(1, weight=1)
        for row, key in enumerate(self.HEADERS):
            ttk.Label(edit, text=key).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(edit, textvariable=self.vars[key]).grid(row=row, column=1, sticky="ew", pady=4)

        ttk.Button(edit, text="应用到当前行", command=self.apply_current).grid(row=len(self.HEADERS), column=0, columnspan=2, sticky="ew", pady=(8, 4))
        ttk.Button(edit, text="保存术语表", command=self.save).grid(row=len(self.HEADERS) + 1, column=0, columnspan=2, sticky="ew")

    def reload(self) -> None:
        self.rows = []
        if self.path.exists():
            with self.path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    normalized = {key: (row.get(key, "") or "") for key in self.HEADERS}
                    self.rows.append(normalized)
        self.refresh_tree()
        self.clear_form()

    def refresh_tree(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        for idx, row in enumerate(self.rows):
            self.tree.insert("", "end", iid=str(idx), values=[row[key] for key in self.HEADERS])

    def clear_form(self) -> None:
        self.current_index = None
        for var in self.vars.values():
            var.set("")

    def _on_select(self, _event: object) -> None:
        selected = self.tree.selection()
        if not selected:
            return
        index = int(selected[0])
        self.current_index = index
        row = self.rows[index]
        for key in self.HEADERS:
            self.vars[key].set(row.get(key, ""))

    def add_row(self) -> None:
        new_row = {key: "" for key in self.HEADERS}
        self.rows.append(new_row)
        self.refresh_tree()
        self.current_index = len(self.rows) - 1
        self.tree.selection_set(str(self.current_index))
        self.tree.see(str(self.current_index))

    def delete_row(self) -> None:
        if self.current_index is None:
            return
        del self.rows[self.current_index]
        self.refresh_tree()
        self.clear_form()

    def apply_current(self) -> None:
        if self.current_index is None:
            self.add_row()
        if self.current_index is None:
            return
        row = {key: self.vars[key].get().strip() for key in self.HEADERS}
        self.rows[self.current_index] = row
        self.refresh_tree()
        self.tree.selection_set(str(self.current_index))

    def save(self) -> None:
        self.apply_current()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=self.HEADERS)
            writer.writeheader()
            writer.writerows(self.rows)
        messagebox.showinfo("保存完成", f"已保存到:\n{self.path}", parent=self.window)
        if self.on_saved:
            self.on_saved()

    def open_folder(self) -> None:
        os.startfile(self.path.parent)


class AISettingsDialog:
    PROVIDER_CHOICES = {
        "openai": "OpenAI",
        "deepseek": "DeepSeek",
        "gemini": "Gemini",
    }

    def __init__(self, master: Tk, project: Path, on_saved=None) -> None:
        self.master = master
        self.project = project
        self.on_saved = on_saved
        self.config = pipeline.load_config(project)
        self.ai_config = self.config.get("ai", {})
        if not isinstance(self.ai_config, dict):
            self.ai_config = {}

        self.window = Toplevel(master)
        self.window.title("AI 设置")
        self.window.geometry("640x360")
        self.window.transient(master)
        self.window.grab_set()

        self.enabled = BooleanVar(value=bool(self.ai_config.get("enabled", False)))
        provider_value = str(self.ai_config.get("provider", "openai")).strip().lower() or "openai"
        if provider_value not in self.PROVIDER_CHOICES:
            provider_value = "openai"
        self.provider = StringVar(value=provider_value)
        self.provider_display = StringVar(value=self.PROVIDER_CHOICES.get(provider_value, "OpenAI"))
        default_model = openai_ai.default_model_for_provider(provider_value)
        current_model = str(
            self.ai_config.get("translation_model")
            or self.ai_config.get("localization_model")
            or default_model
        ).strip()
        self.model = StringVar(value=current_model or default_model)
        self.model_choices: list[str] = [self.model.get()]
        env_var = openai_ai.default_provider_config(provider_value)["api_key_env_var"]
        self.api_key = StringVar(value=os.environ.get(env_var, "").strip())
        self.persist_user = BooleanVar(value=False)
        self.key_status_text = StringVar(value="未检测到 API Key")

        self._build_ui()
        self._apply_provider_defaults()
        self._sync_key_status()

    def _build_ui(self) -> None:
        self.window.columnconfigure(0, weight=1)

        top = ttk.Frame(self.window, padding=12)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text=f"项目: {self.project.name}", font=("Segoe UI", 11, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(
            top,
            text="只保留常见选项：平台、API Key、模型。保存后会立刻应用到当前会话，勾选后也可写入当前 Windows 用户环境变量。",
        ).grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Label(top, textvariable=self.key_status_text).grid(row=2, column=0, sticky="w", pady=(4, 0))

        body = ttk.Frame(self.window, padding=(12, 0, 12, 12))
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(1, weight=1)

        ttk.Label(body, text="平台").grid(row=0, column=0, sticky="w", pady=4)
        provider_box = ttk.Combobox(
            body,
            textvariable=self.provider_display,
            values=list(self.PROVIDER_CHOICES.values()),
            state="readonly",
        )
        provider_box.grid(row=0, column=1, sticky="ew", pady=4)
        provider_box.bind("<<ComboboxSelected>>", lambda _event: self._on_provider_selected())

        ttk.Label(body, text="API Key").grid(row=1, column=0, sticky="w", pady=4)
        key_row = ttk.Frame(body)
        key_row.grid(row=1, column=1, sticky="ew", pady=4)
        key_row.columnconfigure(0, weight=1)
        self.key_entry = ttk.Entry(key_row, textvariable=self.api_key, show="*")
        self.key_entry.grid(row=0, column=0, sticky="ew")
        ttk.Button(key_row, text="测试连接", command=self.test_connection).grid(row=0, column=1, padx=(8, 0))
        ttk.Label(
            body,
            text="直接粘贴平台给你的 key 本体，不要带 Bearer 前缀。",
            foreground="#666666",
        ).grid(row=2, column=1, sticky="w", pady=(0, 8))

        ttk.Checkbutton(
            body,
            text="保存到当前 Windows 用户环境变量",
            variable=self.persist_user,
        ).grid(row=3, column=1, sticky="w", pady=(0, 8))

        ttk.Label(body, text="模型").grid(row=4, column=0, sticky="w", pady=4)
        model_row = ttk.Frame(body)
        model_row.grid(row=4, column=1, sticky="ew", pady=4)
        model_row.columnconfigure(0, weight=1)
        self.model_box = ttk.Combobox(model_row, textvariable=self.model, values=self.model_choices)
        self.model_box.grid(row=0, column=0, sticky="ew")
        ttk.Button(model_row, text="刷新模型", command=self.refresh_models).grid(row=0, column=1, padx=(8, 0))

        ttk.Checkbutton(body, text="启用 AI 自动流程", variable=self.enabled).grid(row=5, column=0, columnspan=2, sticky="w", pady=(4, 8))

        footer = ttk.Frame(self.window, padding=12)
        footer.grid(row=2, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        ttk.Button(footer, text="取消", command=self.window.destroy).grid(row=0, column=1, sticky="e", padx=(0, 8))
        ttk.Button(footer, text="保存", command=self.save).grid(row=0, column=2, sticky="e")

    def _current_provider_config(self) -> dict:
        provider = self.provider.get().strip().lower() or "openai"
        return openai_ai.default_provider_config(provider)

    def _on_provider_selected(self) -> None:
        label = self.provider_display.get().strip()
        provider_key = {v: k for k, v in self.PROVIDER_CHOICES.items()}.get(label, "openai")
        self.provider.set(provider_key)
        self._apply_provider_defaults()
        self._sync_key_status()

    def _apply_provider_defaults(self) -> None:
        provider = self.provider.get().strip().lower() or "openai"
        self.provider_display.set(self.PROVIDER_CHOICES.get(provider, "OpenAI"))
        defaults = openai_ai.default_provider_config(provider)
        current = self.model.get().strip()
        default_model = str(defaults.get("default_model", "")).strip() or openai_ai.default_model_for_provider(provider)
        if not current or current == str(self.ai_config.get("translation_model", "")).strip():
            self.model.set(default_model)
        env_value = os.environ.get(defaults["api_key_env_var"], "").strip()
        if env_value:
            self.api_key.set(env_value)
        self.model_choices = [self.model.get()]
        if hasattr(self, "model_box"):
            self.model_box.configure(values=self.model_choices)

    def _sync_key_status(self) -> None:
        config = self._current_provider_config()
        provider_label = self.PROVIDER_CHOICES.get(config["provider"], config["provider"])
        if openai_ai.api_ready(config):
            self.key_status_text.set(f"{provider_label}: 已检测到 API Key")
        else:
            self.key_status_text.set(f"{provider_label}: 未检测到 API Key")

    def test_connection(self) -> None:
        api_key_value = self.api_key.get().strip()
        if not api_key_value:
            messagebox.showinfo("提示", "请先填写 API Key。", parent=self.window)
            return
        try:
            openai_ai.test_connection(
                self._current_provider_config(),
                api_key_value=api_key_value,
                model=self.model.get().strip() or None,
            )
        except Exception as exc:
            self.key_status_text.set("连接测试失败")
            messagebox.showerror("连接失败", str(exc), parent=self.window)
            return
        self.key_status_text.set("连接测试成功")
        messagebox.showinfo("连接成功", "AI 接口连接测试通过。", parent=self.window)

    def refresh_models(self) -> None:
        try:
            models = openai_ai.list_models(self._current_provider_config(), api_key_value=self.api_key.get().strip())
        except Exception as exc:
            messagebox.showerror("刷新失败", str(exc), parent=self.window)
            return
        if not models:
            models = [openai_ai.default_model_for_provider(self.provider.get().strip().lower() or "openai")]
        self.model_choices = models
        self.model_box.configure(values=self.model_choices)
        if self.model.get().strip() not in self.model_choices:
            self.model.set(self.model_choices[0])
        self.key_status_text.set(f"已刷新模型列表，共 {len(self.model_choices)} 项")

    def save(self) -> None:
        provider_config = self._current_provider_config()
        api_key_value = self.api_key.get().strip()
        if api_key_value:
            try:
                openai_ai.set_api_key(
                    api_key_value,
                    provider_config=provider_config,
                    persist_user=self.persist_user.get(),
                )
            except Exception as exc:
                messagebox.showerror("保存失败", str(exc), parent=self.window)
                return
        elif self.enabled.get() and not openai_ai.api_ready(provider_config):
                messagebox.showinfo("提示", "已启用自动流程时，建议先填写 API Key。", parent=self.window)
                return

        model_value = self.model.get().strip() or openai_ai.default_model_for_provider(provider_config["provider"])
        defaults = openai_ai.default_provider_config(provider_config["provider"])
        self.config["ai"] = {
            "enabled": self.enabled.get(),
            "provider": provider_config["provider"],
            "base_url": defaults["base_url"],
            "chat_path": defaults["chat_path"],
            "models_path": defaults.get("models_path", "/models"),
            "api_key_env_var": defaults["api_key_env_var"],
            "auth_header_name": defaults["auth_header_name"],
            "auth_prefix": defaults["auth_prefix"],
            "localization_model": model_value,
            "translation_model": model_value,
            "temperature": 0.2,
            "max_completion_tokens": 12000,
        }
        pipeline.save_config(self.project, self.config)
        self._sync_key_status()
        messagebox.showinfo("保存完成", "AI 设置已保存。", parent=self.window)
        if self.on_saved:
            self.on_saved()
        self.window.destroy()


def main() -> None:
    root = Tk()
    app = SubtitlePipelineApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()

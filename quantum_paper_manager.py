#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Quantum Paper Manager (revised)
================================

This script provides an end‑to‑end workflow for reading, organising and
managing a personal knowledge base (KB) of scientific papers in the
field of quantum optics.  It is designed for researchers who store
their PDFs in Zotero and wish to use the DeepSeek API to generate
Chinese reading notes and to extract specialised terminology for
subsequent study.

Key improvements over earlier versions:

* **Fixed data directory** – all configuration, notes and KB files live
  alongside the script.  Relative paths are resolved relative to
  ``BASE_DIR = Path(__file__).resolve().parent``, avoiding problems
  caused by the current working directory changing when run from
  different environments (e.g. VSCode).

* **Schema versioning** – the configuration now includes a
  ``schema_version`` field and uses ``kb_file`` instead of ``terms_file``.
  Legacy configurations are recognised and upgraded automatically.  The
  list of processed terms has been renamed to ``mastered_terms`` to
  reflect its meaning more clearly.

* **Graph‑based knowledge base** – the KB file stores a graph of
  relationships: ``term`` → ``occurrences`` → ``note`` → ``paper``.
  Each term can appear in multiple notes and each note belongs to a
  specific paper.  This richer structure allows you to see where
  concepts appear across your reading and avoids duplicating
  explanations.

* **UI statistics** – the main window shows the current data directory
  and counts of note files, organised notes and terms in the KB.  These
  statistics update automatically after each phase.

* **Dry‑run organising** – you can run the organising phase in
  “preview” mode to see what terms would be extracted without
  modifying the KB or configuration.  This is useful to verify that
  your prompt is working as expected or to explore new papers without
  committing the results.

* **Independent reading/organising states** – reading a PDF and
  generating a note marks the PDF as processed, but notes are not
  considered organised until after the organising phase has run.  This
  separation allows you to revisit older notes and re‑organise them
  without re‑reading the underlying PDFs.

The code relies on the ``PyPDF2`` library for extracting text from
PDFs【711156776771886†L78-L86】 and the ``openai`` SDK to call the
DeepSeek API【65305668151133†L63-L77】.  If these packages are not
installed, informative error messages are shown.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

# Optional dependencies
try:
    from PyPDF2 import PdfReader  # type: ignore
except Exception:
    PdfReader = None  # type: ignore

try:
    import openai  # type: ignore
except Exception:
    openai = None  # type: ignore


# ---------------------------------------------------------------------------
# Configuration and data management
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent  # data lives alongside script
CONFIG_FILE = BASE_DIR / "config.json"      # persistent settings


@dataclass
class Config:
    """Holds persistent settings and state.

    ``schema_version`` is used to detect older configurations and apply
    upgrades.  The default version is ``2``.

    ``zotero_folder`` points to the Zotero data directory.  The
    application supports selecting either the root of the Zotero
    directory or the ``storage`` subfolder.  When the root is selected
    the code automatically looks under ``storage`` for attachments.

    ``notes_dir`` points to the directory where reading notes (Markdown
    files) are saved and loaded.  If not set, it defaults to a
    ``notes`` subdirectory in the script's base directory, but you can
    configure it to an absolute path (e.g. an Obsidian vault folder).

    ``glossary_dir`` points to the directory where the exported
    Markdown glossary files are written.  Similarly, it can be
    configured to any path and will be created if it does not exist.

    ``kb_file`` is the filename of the graph‑based KB (JSON) stored in
    ``BASE_DIR`` by default.

    ``deepseek_api_key`` is your API key for the DeepSeek service.

    ``model`` selects the DeepSeek model to use; default is
    ``deepseek-chat``.

    ``processed_pdfs`` tracks the absolute paths of PDFs that have been
    read and summarised.  ``processed_notes`` tracks the relative paths
    of note files that have been organised into the KB.  ``mastered_terms``
    stores English terms for which definitions have already been
    generated; new occurrences will still be linked but the definition
    will not be regenerated.
    """

    schema_version: int = 2
    zotero_folder: str = ""
    notes_dir: str = "notes"
    glossary_dir: str = "glossary"
    kb_file: str = "kb_graph.json"
    deepseek_api_key: str = ""
    model: str = "deepseek-chat"
    processed_pdfs: List[str] = field(default_factory=list)
    processed_notes: List[str] = field(default_factory=list)
    mastered_terms: List[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "Config":
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                # Upgrade old schemas
                # v1 -> v2: rename terms_file -> kb_file, processed_terms -> mastered_terms
                if "terms_file" in data and "kb_file" not in data:
                    data["kb_file"] = data.pop("terms_file")
                if "processed_terms" in data and "mastered_terms" not in data:
                    data["mastered_terms"] = data.pop("processed_terms")
                if "schema_version" not in data:
                    data["schema_version"] = 2
                # In case of legacy 'notes_folder', convert to 'notes_dir'
                if "notes_dir" not in data and "notes_folder" in data:
                    nf = data.pop("notes_folder")
                    # assume relative to BASE_DIR if not absolute
                    if not os.path.isabs(nf):
                        data["notes_dir"] = str((BASE_DIR / nf).resolve())
                    else:
                        data["notes_dir"] = nf
                # Provide default glossary_dir if missing
                if "glossary_dir" not in data:
                    data["glossary_dir"] = str((BASE_DIR / "glossary").resolve())
                return cls(**data)
            except Exception:
                print("Config is corrupted; using defaults.")
        # Default values when no config exists
        home = Path.home()
        default_zotero = str(home / "Zotero" / "storage") if os.name == "nt" else str(home / "Zotero")
        return cls(
            zotero_folder=default_zotero,
            notes_dir=str((BASE_DIR / "notes").resolve()),
            glossary_dir=str((BASE_DIR / "glossary").resolve()),
            kb_file="kb_graph.json",
        )

    def save(self, path: Path) -> None:
        data = {
            "schema_version": self.schema_version,
            "zotero_folder": self.zotero_folder,
            "notes_dir": self.notes_dir,
            "glossary_dir": self.glossary_dir,
            "kb_file": self.kb_file,
            "deepseek_api_key": self.deepseek_api_key,
            "model": self.model,
            "processed_pdfs": self.processed_pdfs,
            "processed_notes": self.processed_notes,
            "mastered_terms": self.mastered_terms,
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def kb_default() -> Dict[str, Any]:
    """Return a fresh, empty KB structure."""
    return {
        "schema_version": 1,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "papers": {},   # paper_id -> {title, pdf_path, note_path}
        "notes": {},    # note_id  -> {paper_id, note_path, organised_at}
        "terms": {},    # english -> {chinese, explanation, mastered, occurrences:[{paper_id,note_id,context,source_excerpt}]}
    }


# ---------------------------------------------------------------------------
# GUI application
# ---------------------------------------------------------------------------

class QuantumPaperManagerApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("量子光学文献研读助手（修订版）")
        # Load configuration
        self.config: Config = Config.load(CONFIG_FILE)
        # Resolve absolute paths for notes, glossary and KB
        # notes_dir and glossary_dir may be absolute; create if missing
        self.notes_dir: Path = Path(self.config.notes_dir).resolve()
        self.glossary_dir: Path = Path(self.config.glossary_dir).resolve()
        self.kb_path: Path = (BASE_DIR / self.config.kb_file).resolve()
        # Ensure storage directories exist
        self._ensure_storage()
        # Directory for storing raw AI responses when parsing fails
        self.failed_dir: Path = (BASE_DIR / "failed_responses").resolve()
        self.failed_dir.mkdir(exist_ok=True)
        # Build UI
        self._build_ui()
        # Refresh stats on start
        self._refresh_stats()

    # Storage helpers
    def _ensure_storage(self) -> None:
        """Ensure that the notes, glossary and KB directories/files exist."""
        # Create notes directory
        try:
            self.notes_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            # fallback to base dir if invalid
            self.notes_dir = (BASE_DIR / "notes").resolve()
            self.notes_dir.mkdir(parents=True, exist_ok=True)
        # Create glossary directory
        try:
            self.glossary_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            self.glossary_dir = (BASE_DIR / "glossary").resolve()
            self.glossary_dir.mkdir(parents=True, exist_ok=True)
        # Create KB file if missing
        if not self.kb_path.exists():
            self.kb_path.write_text(json.dumps(kb_default(), ensure_ascii=False, indent=2), encoding="utf-8")

    def _load_kb(self) -> Dict[str, Any]:
        try:
            return json.loads(self.kb_path.read_text(encoding="utf-8"))
        except Exception:
            return kb_default()

    def _save_kb(self, kb: Dict[str, Any]) -> None:
        self.kb_path.write_text(json.dumps(kb, ensure_ascii=False, indent=2), encoding="utf-8")

    # UI
    def _build_ui(self) -> None:
        # Settings frame
        frame_top = ttk.Frame(self.root)
        frame_top.pack(fill=tk.X, padx=10, pady=4)
        # Zotero folder
        ttk.Label(frame_top, text="Zotero文件夹:").pack(side=tk.LEFT)
        self.zotero_var = tk.StringVar(value=self.config.zotero_folder)
        ttk.Entry(frame_top, textvariable=self.zotero_var, width=50).pack(side=tk.LEFT, padx=4)
        ttk.Button(frame_top, text="选择...", command=self.choose_zotero).pack(side=tk.LEFT, padx=(0, 8))
        # API key
        ttk.Label(frame_top, text="DeepSeek API密钥:").pack(side=tk.LEFT)
        self.api_var = tk.StringVar(value=self.config.deepseek_api_key)
        ttk.Entry(frame_top, textvariable=self.api_var, width=40, show="*").pack(side=tk.LEFT, padx=4)
        ttk.Button(frame_top, text="保存设置", command=self.save_settings).pack(side=tk.LEFT)
        # Buttons to change notes and glossary directories
        ttk.Button(frame_top, text="设置论文目录", command=self.choose_notes_dir).pack(side=tk.LEFT, padx=(8, 4))
        ttk.Button(frame_top, text="设置Glossary目录", command=self.choose_glossary_dir).pack(side=tk.LEFT, padx=(0, 4))
        # Statistics
        frame_stats = ttk.Frame(self.root)
        frame_stats.pack(fill=tk.X, padx=10, pady=2)
        self.stats_var = tk.StringVar(value="")
        ttk.Label(frame_stats, textvariable=self.stats_var).pack(side=tk.LEFT)
        # Progress bars
        frame_prog = ttk.Frame(self.root)
        frame_prog.pack(fill=tk.X, padx=10, pady=4)
        self.read_prog = ttk.Progressbar(frame_prog, orient="horizontal", length=220, mode="determinate")
        self.read_prog.pack(side=tk.LEFT, padx=4)
        ttk.Label(frame_prog, text="阅读进度").pack(side=tk.LEFT)
        self.org_prog = ttk.Progressbar(frame_prog, orient="horizontal", length=220, mode="determinate")
        self.org_prog.pack(side=tk.LEFT, padx=4)
        ttk.Label(frame_prog, text="整理进度").pack(side=tk.LEFT)
        # Buttons
        frame_btn = ttk.Frame(self.root)
        frame_btn.pack(fill=tk.X, padx=10, pady=4)
        ttk.Button(frame_btn, text="开始阅读", command=self.run_reading).pack(side=tk.LEFT, padx=4)
        ttk.Button(frame_btn, text="开始整理", command=lambda: self.run_organising(False)).pack(side=tk.LEFT, padx=4)
        ttk.Button(frame_btn, text="整理预览 (Dry‑run)", command=lambda: self.run_organising(True)).pack(side=tk.LEFT, padx=4)
        ttk.Button(frame_btn, text="查看知识库", command=self.open_kb_window).pack(side=tk.LEFT, padx=4)
        # Add button to handle failed responses
        ttk.Button(frame_btn, text="处理失败内容", command=self.run_failed_repair).pack(side=tk.LEFT, padx=4)
        # Add button to export KB to Markdown for Obsidian/anythingLLM
        ttk.Button(frame_btn, text="导出Markdown", command=self.export_kb_to_markdown).pack(side=tk.LEFT, padx=4)
        # Log area
        self.log_box = scrolledtext.ScrolledText(self.root, wrap=tk.WORD, height=16)
        self.log_box.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)

    def _refresh_stats(self) -> None:
        kb = self._load_kb()
        note_count = len([f for f in self.notes_dir.glob("*.md")]) + len([f for f in self.notes_dir.glob("*.txt")])
        organised_count = len(self.config.processed_notes)
        term_count = len(kb.get("terms", {}))
        # Display the current notes directory instead of the base directory
        self.stats_var.set(
            f"笔记目录: {self.notes_dir}    笔记数: {note_count}    已整理: {organised_count}    词条: {term_count}"
        )

    # Logging helper
    def log(self, message: str) -> None:
        self.log_box.insert(tk.END, message + "\n")
        self.log_box.see(tk.END)

    # Settings persistence
    def save_settings(self) -> None:
        """Persist user settings and update internal paths.

        This method collects the current values from the UI (Zotero folder
        and API key) and writes them back to the configuration object.
        Unlike earlier versions, it preserves the custom ``notes_dir``
        and ``glossary_dir`` settings rather than resetting them to a
        hardcoded ``notes`` subdirectory.  After saving, it refreshes
        the internal paths and ensures the necessary directories exist.
        """
        # update simple fields
        self.config.zotero_folder = self.zotero_var.get().strip()
        self.config.deepseek_api_key = self.api_var.get().strip()
        # persist current notes and glossary directory selections
        self.config.notes_dir = str(self.notes_dir)
        self.config.glossary_dir = str(self.glossary_dir)
        # save to disk
        self.config.save(CONFIG_FILE)
        # refresh internal paths and ensure storage
        self.notes_dir = Path(self.config.notes_dir).resolve()
        self.glossary_dir = Path(self.config.glossary_dir).resolve()
        self.kb_path = (BASE_DIR / self.config.kb_file).resolve()
        self._ensure_storage()
        self._refresh_stats()
        messagebox.showinfo("设置已保存", "配置保存成功。")

    def choose_zotero(self) -> None:
        folder = filedialog.askdirectory(initialdir=self.zotero_var.get() or str(Path.home()))
        if folder:
            self.zotero_var.set(folder)

    def choose_notes_dir(self) -> None:
        """Prompt the user to select a directory for reading/writing notes.

        When the user selects a new directory, the application will create
        it if necessary, update the internal ``notes_dir``, persist the
        change to the configuration and refresh the UI statistics.  This
        allows migrating your notes to an Obsidian vault or any other
        folder.
        """
        initial = str(self.notes_dir)
        folder = filedialog.askdirectory(initialdir=initial)
        if folder:
            try:
                p = Path(folder).resolve()
                p.mkdir(parents=True, exist_ok=True)
                self.notes_dir = p
                self.config.notes_dir = str(p)
                self.config.save(CONFIG_FILE)
                self._refresh_stats()
                self.log(f"已更新论文笔记目录：{p}")
            except Exception as exc:
                messagebox.showerror("目录更新失败", f"无法设置笔记目录: {exc}")

    def choose_glossary_dir(self) -> None:
        """Prompt the user to select a directory for glossary markdown output.

        The selected directory will be created if it does not exist and
        stored in the configuration.  Glossary Markdown files generated
        by the export function will be written here, allowing easy
        integration with Obsidian or anythingLLM.
        """
        initial = str(self.glossary_dir)
        folder = filedialog.askdirectory(initialdir=initial)
        if folder:
            try:
                p = Path(folder).resolve()
                p.mkdir(parents=True, exist_ok=True)
                self.glossary_dir = p
                self.config.glossary_dir = str(p)
                self.config.save(CONFIG_FILE)
                self.log(f"已更新名词解释目录：{p}")
            except Exception as exc:
                messagebox.showerror("目录更新失败", f"无法设置名词解释目录: {exc}")

    # ---------------------------------------------------------------------
    # Failed responses repair
    # ---------------------------------------------------------------------
    def run_failed_repair(self) -> None:
        """Process failed AI response files to extract terms via regex.

        This function scans the ``failed_responses`` directory for any ``.txt``
        files containing raw AI outputs from prior failed parsing attempts.  It
        extracts term pairs in the form ``English（中文）`` using a regular
        expression and adds them to the knowledge base.  Each occurrence is
        associated with the originating note and paper ID, derived from the
        filename stem.  The user can invoke this function via a dedicated
        button in the UI.  No external API calls are made.
        """
        try:
            files = list(self.failed_dir.glob("*.txt"))
        except Exception as exc:
            self.log(f"读取失败目录时出错: {exc}")
            return
        if not files:
            self.log("没有失败内容待处理。")
            return
        kb = self._load_kb()
        added_terms = 0
        processed_failed = 0
        for fpath in files:
            note_name = fpath.stem
            note_id = self._safe_id(note_name)
            paper_id = note_id
            try:
                text = fpath.read_text(encoding="utf-8")
            except Exception as exc:
                self.log(f"读取 {fpath.name} 时出错: {exc}")
                continue
            lines = text.splitlines()
            for line in lines:
                # find all occurrences of English（中文） pattern
                # The English term may contain spaces, hyphens, and letters; Chinese may contain any non-parenthesis chars
                for match in re.finditer(r"([A-Za-z][A-Za-z0-9\-\s]*?)（([^（）]+)）", line):
                    eng = match.group(1).strip()
                    chi = match.group(2).strip()
                    # explanation: try to use text after the parentheses in the same line
                    explanation = line[match.end():].strip()
                    # if no explanation found, fall back to chinese meaning
                    if not explanation:
                        explanation = chi
                    context = line.strip()
                    if not eng:
                        continue
                    if eng not in kb["terms"]:
                        kb["terms"][eng] = {
                            "chinese": chi,
                            "explanation": explanation,
                            "mastered": eng in self.config.mastered_terms,
                            "occurrences": [],
                        }
                    else:
                        if not kb["terms"][eng].get("explanation"):
                            kb["terms"][eng]["explanation"] = explanation
                        if not kb["terms"][eng].get("chinese"):
                            kb["terms"][eng]["chinese"] = chi
                    kb["terms"][eng]["occurrences"].append({
                        "paper_id": paper_id,
                        "note_id": note_id,
                        "context": context,
                        "source_excerpt": context,
                    })
                    if eng not in self.config.mastered_terms:
                        self.config.mastered_terms.append(eng)
                    added_terms += 1
            # mark this note as processed to avoid re-processing in the future
            if note_id not in kb["notes"]:
                kb["notes"][note_id] = {
                    "paper_id": paper_id,
                    "note_path": None,
                    "organised_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
            else:
                kb["notes"][note_id]["organised_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            # add this note to processed_notes if not present
            # Attempt to guess the note file path (md or txt)
            note_guess = (self.notes_dir / (note_name + ".md")).resolve()
            if not note_guess.exists():
                alt_guess = (self.notes_dir / (note_name + ".txt")).resolve()
                if alt_guess.exists():
                    note_guess = alt_guess
            note_str = str(note_guess) if note_guess.exists() else fpath.stem
            if note_str not in self.config.processed_notes:
                self.config.processed_notes.append(note_str)
            processed_failed += 1
        # save
        self._save_kb(kb)
        self.config.save(CONFIG_FILE)
        self.log(f"处理失败内容完成：更新 {processed_failed} 个文件，新增术语 {added_terms} 条。")

    # ---------------------------------------------------------------------
    # Export KB to Markdown
    # ---------------------------------------------------------------------
    def export_kb_to_markdown(self) -> None:
        """Export each term in the knowledge base to a separate Markdown file.

        The generated files will be placed in a ``kb_markdown`` directory under
        the script's base directory.  Each file is named by the English term
        (invalid characters are removed) and includes the Chinese translation,
        explanation, and reverse links to the notes where the term appears.
        The reverse links use Obsidian style wiki links (``[[NoteName]]``) so
        that they can be recognised by tools such as Obsidian and anythingLLM.
        """
        kb = self._load_kb()
        terms = kb.get("terms", {})
        if not terms:
            self.log("知识库为空，无法导出。")
            return
        # Use configured glossary directory for export
        out_dir = self.glossary_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        export_count = 0
        for eng, info in terms.items():
            # Sanitize filename: remove characters not allowed in filenames
            safe_name = re.sub(r"[\\/:*?\"<>|]", "", eng).strip()
            if not safe_name:
                continue
            filename = f"{safe_name}.md"
            path = out_dir / filename
            chinese = info.get("chinese", "") or ""
            explanation = info.get("explanation", "") or ""
            occurrences = info.get("occurrences", []) or []
            lines: List[str] = []
            lines.append(f"# {eng}")
            lines.append("")
            if chinese:
                lines.append(f"**中文名：** {chinese}")
                lines.append("")
            if explanation:
                lines.append("**定义/说明：**")
                lines.append(explanation)
                lines.append("")
            # Add reverse links
            if occurrences:
                lines.append("## 反向链接")
                for occ in occurrences:
                    note_id = occ.get("note_id")
                    if not note_id:
                        continue
                    note_info = kb.get("notes", {}).get(note_id, {})
                    note_path = note_info.get("note_path")
                    if note_path:
                        note_name = Path(note_path).stem
                        lines.append(f"- [[{note_name}]]")
            try:
                path.write_text("\n".join(lines), encoding="utf-8")
                export_count += 1
            except Exception as exc:
                self.log(f"写入 {path.name} 时出错: {exc}")
        self.log(f"已导出 {export_count} 个知识库词条到 {out_dir}。")

    # ---------------------------------------------------------------------
    # Reading phase
    # ---------------------------------------------------------------------
    def _find_pdfs(self) -> List[Path]:
        """Return a list of all PDF files in the configured Zotero folder.

        The user may select either the Zotero root or the ``storage``
        directory.  If the root is selected and a ``storage`` subfolder exists
        it will be used; otherwise all PDFs are scanned recursively.
        """
        zot = Path(self.config.zotero_folder).expanduser()
        pdfs: List[Path] = []
        if not zot.exists():
            return pdfs
        # If user selected root containing "storage", prefer it
        storage = zot / "storage"
        search_dirs: List[Path] = []
        if storage.exists():
            search_dirs.append(storage)
        else:
            search_dirs.append(zot)
        for root_dir in search_dirs:
            for root, _, files in os.walk(root_dir):
                for fn in files:
                    if fn.lower().endswith(".pdf"):
                        pdfs.append(Path(root) / fn)
        return pdfs

    def run_reading(self) -> None:
        if not openai or not PdfReader:
            messagebox.showerror("缺少依赖", "请安装 openai 和 PyPDF2 库。")
            return
        # Save current settings
        self.save_settings()
        # Reset progress bar
        self.read_prog["value"] = 0
        threading.Thread(target=self._reading_worker, daemon=True).start()

    def _reading_worker(self) -> None:
        pdfs = self._find_pdfs()
        if not pdfs:
            self.log("未找到任何PDF文件。")
            return
        unprocessed = [p for p in pdfs if str(p) not in self.config.processed_pdfs]
        total = len(unprocessed)
        if total == 0:
            self.log("没有新的PDF需要阅读。")
            return
        self.log(f"开始阅读 {total} 篇论文……")
        self.read_prog["maximum"] = total
        # Initialise DeepSeek client
        cls = getattr(openai, "OpenAI", None)
        if cls is None:
            self.log("openai SDK 未正确安装。")
            return
        client: Any = cls(api_key=self.config.deepseek_api_key, base_url="https://api.deepseek.com")
        for idx, pdf_path in enumerate(unprocessed, start=1):
            pdf_name = pdf_path.stem
            self.log(f"读取 {pdf_name} ...")
            try:
                text = self._extract_pdf_text(pdf_path)
                if not text.strip():
                    self.log(f"{pdf_name} 没有可提取的文本，跳过。")
                    continue
                prompt = self._build_reading_prompt()
                messages = [
                    {"role": "system", "content": "你是一名专业的量子光学研究者兼教师，擅长阅读学术论文并撰写中文读书笔记。"},
                    {"role": "user", "content": prompt + "\n\n" + text},
                ]
                resp = client.chat.completions.create(
                    model=self.config.model,
                    messages=messages,  # type: ignore[arg-type]
                    stream=False,
                )
                note_content = resp.choices[0].message.content.strip()
                # Save note
                note_path = self.notes_dir / f"{pdf_name}.md"
                note_path.write_text(note_content, encoding="utf-8")
                # Update processed_pdfs
                self.config.processed_pdfs.append(str(pdf_path))
                # Update KB: register paper and note entries
                kb = self._load_kb()
                paper_id = self._safe_id(pdf_name)
                note_id = self._safe_id(pdf_name)
                kb["papers"].setdefault(paper_id, {
                    "title": pdf_name,
                    "pdf_path": str(pdf_path),
                    # Store absolute path for notes to support external directories
                    "note_path": str(note_path),
                })
                kb["notes"].setdefault(note_id, {
                    "paper_id": paper_id,
                    # Store absolute path to note for external directories
                    "note_path": str(note_path),
                    "organised_at": None,
                })
                self._save_kb(kb)
                # Persist config after each PDF
                self.config.save(CONFIG_FILE)
                self.log(f"完成 {pdf_name} 的笔记生成。")
            except Exception as exc:
                self.log(f"处理 {pdf_name} 时出错: {exc}")
            finally:
                self.read_prog["value"] = idx
        self.log("阅读阶段完成。")
        self._refresh_stats()

    def _extract_pdf_text(self, path: Path) -> str:
        if PdfReader is None:
            return ""
        try:
            reader_class: Any = PdfReader
            reader = reader_class(str(path))
            parts: List[str] = []
            for page in reader.pages:
                parts.append(page.extract_text() or "")
            return "\n".join(parts)
        except Exception as exc:
            self.log(f"解析PDF失败: {path.name}: {exc}")
            return ""

    def _build_reading_prompt(self) -> str:
        return (
            "请扮演一名量子光学研究者兼教师，阅读以下论文内容并撰写详细的读书笔记。"
            "笔记应包括：\n"
            "1. 概述论文引用或对比的相关模型、理论或方法的背景及其主要问题。\n"
            "2. 概括论文提出的新模型或方法的核心思想与创新点，以及所解决的问题。\n"
            "3. 总结论文中的讨论、理论分析、实验设计及实验结果，并指出作者的结论。\n"
            "4. 对论文进行评述，指出值得借鉴的可取之处，特别是对量子光学领域的意义。\n"
            "5. 批判性地指出论文的不足或局限性，并提出可改进和延伸的研究方向。\n"
            "请使用中文撰写，保持科学性和条理性。专业术语请用“英文（中文翻译）”的形式标注。"
        )

    def _safe_id(self, name: str) -> str:
        """Return a safe identifier derived from a filename stem."""
        return re.sub(r"\s+", " ", name.strip())

    # ---------------------------------------------------------------------
    # Organising phase
    # ---------------------------------------------------------------------
    def run_organising(self, dry_run: bool) -> None:
        if not openai:
            messagebox.showerror("缺少依赖", "请安装 openai 库。")
            return
        self.save_settings()
        self.org_prog["value"] = 0
        threading.Thread(target=self._organising_worker, args=(dry_run,), daemon=True).start()

    def _organising_worker(self, dry_run: bool) -> None:
        note_files = list(self.notes_dir.glob("*.md")) + list(self.notes_dir.glob("*.txt"))
        # Use only unorganised notes unless dry_run to preview all
        targets: Iterable[Path]
        if dry_run:
            targets = note_files
        else:
            targets = [f for f in note_files if str(f) not in self.config.processed_notes]
        targets = list(targets)
        total = len(targets)
        if total == 0:
            self.log("没有需要整理的笔记。")
            return
        mode = "预览" if dry_run else "整理"
        self.log(f"开始{mode} {total} 篇笔记……")
        self.org_prog["maximum"] = total
        # Init DeepSeek client
        cls = getattr(openai, "OpenAI", None)
        if cls is None:
            self.log("openai SDK 未正确安装。")
            return
        client: Any = cls(api_key=self.config.deepseek_api_key, base_url="https://api.deepseek.com")
        kb = self._load_kb()
        added_terms = 0
        for idx, note_path in enumerate(targets, start=1):
            note_name = note_path.stem
            self.log(f"{mode} {note_name} ...")
            parse_success = False
            terms: List[Dict[str, str]] = []
            try:
                # 读取笔记内容
                note_text = note_path.read_text(encoding="utf-8")
                # 组织整理阶段提示词
                org_prompt = (
                    "请阅读以下笔记内容，并提取其中出现的术语。"
                    "输出格式必须为一个 JSON 数组，每个元素包含四个字段："
                    "english（英文术语）, chinese（中文翻译）, context（术语所在的原句）, explanation（简明易懂的解释，突出现象在量子光学中的作用）。"
                    "你的回复必须只包含有效 JSON，不要添加任何注释、标记或自然语言。"
                )
                messages_base = [
                    {"role": "system", "content": "你是一名量子光学研究者，擅长总结笔记中的专业术语并生成清晰解释。"},
                    {"role": "user", "content": org_prompt + "\n\n" + note_text},
                ]
                # 尝试最多三次解析出正确的 JSON
                raw_outputs: List[str] = []
                for _attempt in range(3):
                    resp = client.chat.completions.create(
                        model=self.config.model,
                        messages=messages_base,  # type: ignore[arg-type]
                        stream=False,
                    )
                    result = resp.choices[0].message.content.strip()
                    try:
                        terms = json.loads(result)
                        parse_success = True
                        break
                    except Exception:
                        raw_outputs.append(result)
                        parse_success = False
                # 预览模式：只记录术语数量
                if dry_run:
                    self.log(f"预览：{note_name} 共提取 {len(terms)} 个术语。")
                else:
                    if parse_success:
                        # 保存到知识库
                        paper_id = self._safe_id(note_name)
                        note_id = self._safe_id(note_name)
                        kb["notes"].setdefault(note_id, {
                            "paper_id": paper_id,
                            # Store absolute path for note to support external directories
                            "note_path": str(note_path),
                            "organised_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        })
                        # 更新 organised_at
                        kb["notes"][note_id]["organised_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        for term in terms:
                            eng = term.get("english", "").strip()
                            chi = term.get("chinese", "").strip()
                            context = term.get("context", "").strip()
                            explanation = term.get("explanation", "").strip()
                            if not eng:
                                continue
                            if eng not in kb["terms"]:
                                kb["terms"][eng] = {
                                    "chinese": chi,
                                    "explanation": explanation,
                                    "mastered": eng in self.config.mastered_terms,
                                    "occurrences": [],
                                }
                            else:
                                if not kb["terms"][eng].get("explanation"):
                                    kb["terms"][eng]["explanation"] = explanation
                                if not kb["terms"][eng].get("chinese"):
                                    kb["terms"][eng]["chinese"] = chi
                            kb["terms"][eng]["occurrences"].append({
                                "paper_id": paper_id,
                                "note_id": note_id,
                                "context": context,
                                "source_excerpt": context,
                            })
                            # 将新术语加入 mastered_terms
                            if eng not in self.config.mastered_terms:
                                self.config.mastered_terms.append(eng)
                            added_terms += 1
                        # 标记笔记已整理
                        if str(note_path) not in self.config.processed_notes:
                            self.config.processed_notes.append(str(note_path))
                        # 保存知识库和配置
                        self._save_kb(kb)
                        self.config.save(CONFIG_FILE)
                        self.log(f"完成 {note_name}：提取 {len(terms)} 个术语。")
                    else:
                        # 保存无法解析的输出
                        if raw_outputs:
                            failed_file = self.failed_dir / f"{note_name}.txt"
                            try:
                                with failed_file.open("w", encoding="utf-8") as fw:
                                    fw.write("\n\n---\n\n".join(raw_outputs))
                                self.log(f"无法解析 {note_name} 的 AI 返回结果，已保存至 {failed_file}。")
                            except Exception as exc:
                                self.log(f"保存失败的 AI 输出时出错: {exc}")
                        self.log(f"跳过 {note_name} 的整理结果，未保存至知识库。")
            except Exception as exc:
                # 捕获整理过程中可能的异常
                self.log(f"整理 {note_name} 时出错: {exc}")
            finally:
                # 更新整理进度
                try:
                    self.org_prog["value"] = idx
                except Exception:
                    pass
        # Summary
        if dry_run:
            self.log("预览完成，无更改已保存。")
        else:
            self.log(f"整理阶段完成，共新增术语 {added_terms} 条。")
        self._refresh_stats()

    # ---------------------------------------------------------------------
    # Knowledge base viewer
    # ---------------------------------------------------------------------
    def open_kb_window(self) -> None:
        kb = self._load_kb()
        top = tk.Toplevel(self.root)
        top.title("知识库浏览")
        # Table with columns: English, Chinese, Occurrences
        cols = ("english", "chinese", "count")
        tree = ttk.Treeview(top, columns=cols, show="headings", height=15)
        tree.heading("english", text="英文术语")
        tree.heading("chinese", text="中文翻译")
        tree.heading("count", text="出现次数")
        tree.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)
        # Populate
        for eng, entry in kb.get("terms", {}).items():
            chi = entry.get("chinese", "")
            count = len(entry.get("occurrences", []))
            tree.insert("", tk.END, values=(eng, chi, count))
        # On double click, show details
        def on_double(event: Any) -> None:
            item = tree.selection()
            if not item:
                return
            eng = tree.item(item[0], "values")[0]
            details = kb["terms"][eng]
            detail_win = tk.Toplevel(top)
            detail_win.title(f"术语详情：{eng}")
            text = scrolledtext.ScrolledText(detail_win, wrap=tk.WORD, width=80, height=25)
            text.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)
            text.insert(tk.END, f"英文: {eng}\n中文: {details.get('chinese','')}\n解释: {details.get('explanation','')}\n\n出现位置:\n")
            for occ in details.get("occurrences", []):
                note_id = occ.get("note_id", "")
                paper_id = occ.get("paper_id", "")
                context = occ.get("context", "")
                text.insert(tk.END, f"- 论文: {paper_id}  笔记: {note_id}\n  上下文: {context}\n\n")
            text.config(state=tk.DISABLED)
        tree.bind("<Double-1>", on_double)


def main() -> None:
    root = tk.Tk()
    app = QuantumPaperManagerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
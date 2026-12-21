import json
import os
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

APP_TITLE = "xfr_utilB"
MAX_TERMS = 5
MAX_GREP_BYTES = 50 * 1024 * 1024  # skip content search on files larger than this


def app_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def bundled_file(name):
    bases = []
    if getattr(sys, "frozen", False):
        bases.append(Path(getattr(sys, "_MEIPASS", "")))
        bases.append(Path(sys.executable).resolve().parent)
    bases.append(Path(__file__).resolve().parent)
    for base in bases:
        path = base / name
        if path.is_file():
            return path
    return None


def app_icon():
    icon_path = bundled_file("gxfr_utilB.ico")
    if icon_path:
        return QIcon(str(icon_path))
    return QIcon()


def config_path():
    if getattr(sys, "frozen", False):
        folder = Path(os.environ.get("APPDATA", str(Path.home()))) / "gxfr_utilB"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            return folder / "xfr_utilB_config.json"
        except OSError:
            return app_dir() / "xfr_utilB_config.json"
    return Path(__file__).resolve().parent / "xfr_utilB_config.json"


DEFAULT_SOURCE = r"D:\USB321FD"
DEFAULT_DEST = r"C:\Users\oscar\OneDrive\Desktop"


def load_config():
    path = config_path()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_config(data):
    try:
        config_path().write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


def folder_date(path):
    return datetime.fromtimestamp(os.path.getmtime(path)).date()


def format_size(num_bytes):
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{num_bytes} B"


def file_matches_terms(path, terms, mode):
    """Grep file contents for terms. mode: 'any'|'all'|'exclude_any'|'exclude_all'."""
    if not terms:
        return True
    try:
        if path.stat().st_size > MAX_GREP_BYTES:
            return False if mode.startswith("exclude") else True
        with open(path, "rb") as fh:
            data = fh.read(MAX_GREP_BYTES + 1).lower()
    except OSError:
        return False
    hits = [term.lower().encode("utf-8", "ignore") in data for term in terms]
    if mode == "all":
        matched = all(hits)
    else:
        matched = any(hits)
    if mode.startswith("exclude"):
        return not matched
    return matched


class CopyWorker(QThread):
    log_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(int, int, int)

    def __init__(self, jobs, skip_newer_dest):
        super().__init__()
        self.jobs = jobs
        self.skip_newer_dest = skip_newer_dest

    def run(self):
        copied = 0
        skipped = 0
        errors = 0
        for job in self.jobs:
            src = Path(job["src"])
            dest = Path(job["dest"])
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists() and self.skip_newer_dest:
                    dest_mtime = dest.stat().st_mtime
                    src_mtime = src.stat().st_mtime
                    if dest_mtime >= src_mtime:
                        self.log_signal.emit(f"  skipped (destination not older): {job['label']}")
                        skipped += 1
                        continue
                shutil.copy2(src, dest)
                self.log_signal.emit(f"  copied: {job['label']}")
                copied += 1
            except OSError as exc:
                self.log_signal.emit(f"  error: {job['label']} ({exc})")
                errors += 1
        self.finished_signal.emit(copied, skipped, errors)


class TransferApp(QWidget):
    def __init__(self):
        super().__init__()
        self.worker = None
        self.init_ui()
        self.restore_config()
        self.update_direction_label()

    def init_ui(self):
        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(app_icon())
        self.resize(760, 700)

        layout = QVBoxLayout()

        self.direction_label = QLabel()
        layout.addWidget(self.direction_label)

        self.source_input = QLineEdit()
        self.source_input.setPlaceholderText("Source folder, any drive")
        layout.addLayout(self.path_row("Source:", self.source_input, self.browse_source))

        swap_row = QHBoxLayout()
        self.swap_btn = QPushButton("Swap source and destination")
        self.swap_btn.clicked.connect(self.swap_paths)
        swap_row.addWidget(self.swap_btn)
        swap_row.addStretch()
        layout.addLayout(swap_row)

        self.dest_input = QLineEdit()
        self.dest_input.setPlaceholderText("Destination folder, any drive")
        layout.addLayout(self.path_row("Destination:", self.dest_input, self.browse_dest))

        folder_layout = QHBoxLayout()
        folder_layout.addWidget(QLabel("Subfolders:"))
        self.folder_input = QLineEdit()
        self.folder_input.setPlaceholderText("optional, space-separated: U chj S SGK LDESK ibkr")
        folder_layout.addWidget(self.folder_input)
        self.scan_btn = QPushButton("Scan common")
        self.scan_btn.setToolTip("Fill with subfolder names that exist in both source and destination")
        self.scan_btn.clicked.connect(self.scan_common_subfolders)
        folder_layout.addWidget(self.scan_btn)
        layout.addLayout(folder_layout)
        layout.addWidget(QLabel("Leave subfolders empty to copy files from the source folder itself."))

        date_layout = QHBoxLayout()
        date_layout.addWidget(QLabel("File date range (days ago):"))
        date_layout.addWidget(QLabel("from"))
        self.days_from_spin = QSpinBox()
        self.days_from_spin.setRange(0, 36500)
        self.days_from_spin.setValue(1)
        self.days_from_spin.setSuffix(" d")
        date_layout.addWidget(self.days_from_spin)
        date_layout.addWidget(QLabel("to"))
        self.days_to_spin = QSpinBox()
        self.days_to_spin.setRange(0, 36500)
        self.days_to_spin.setValue(0)
        self.days_to_spin.setSuffix(" d")
        self.days_to_spin.setToolTip("0 = today")
        date_layout.addWidget(self.days_to_spin)
        date_layout.addStretch()
        layout.addLayout(date_layout)
        layout.addWidget(QLabel(
            "Includes files modified between 'from' and 'to' days ago "
            "(e.g. from 7 to 0 = last 7 days through today)."
        ))

        terms_layout = QHBoxLayout()
        self.terms_check = QCheckBox("Filter by content (grep):")
        self.terms_check.setToolTip("Search file contents for the terms below")
        terms_layout.addWidget(self.terms_check)
        self.terms_mode = QComboBox()
        self.terms_mode.addItem("include ANY term", "any")
        self.terms_mode.addItem("include ALL terms", "all")
        self.terms_mode.addItem("exclude ANY term", "exclude_any")
        self.terms_mode.addItem("exclude ALL terms", "exclude_all")
        terms_layout.addWidget(self.terms_mode)
        layout.addLayout(terms_layout)

        terms_row = QHBoxLayout()
        self.term_inputs = []
        for i in range(MAX_TERMS):
            term_edit = QLineEdit()
            term_edit.setPlaceholderText(f"term {i + 1}")
            term_edit.setClearButtonEnabled(True)
            self.term_inputs.append(term_edit)
            terms_row.addWidget(term_edit)
        layout.addLayout(terms_row)
        layout.addWidget(QLabel("Leave term boxes empty to disable filtering. Matching is case-insensitive."))

        self.skip_newer_check = QCheckBox("Do not overwrite a newer file already at the destination")
        self.skip_newer_check.setChecked(True)
        layout.addWidget(self.skip_newer_check)

        button_row = QHBoxLayout()
        self.preview_btn = QPushButton("Preview matching files")
        self.preview_btn.clicked.connect(self.preview_files)
        self.run_btn = QPushButton("Copy selected files")
        self.run_btn.clicked.connect(self.run_transfer)
        button_row.addWidget(self.preview_btn)
        button_row.addWidget(self.run_btn)
        layout.addLayout(button_row)

        layout.addWidget(QLabel("Matching files:"))
        self.file_list = QListWidget()
        layout.addWidget(self.file_list)

        select_row = QHBoxLayout()
        select_all_btn = QPushButton("Select all")
        select_all_btn.clicked.connect(lambda: self.set_all_checked(True))
        select_none_btn = QPushButton("Select none")
        select_none_btn.clicked.connect(lambda: self.set_all_checked(False))
        select_row.addWidget(select_all_btn)
        select_row.addWidget(select_none_btn)
        select_row.addStretch()
        layout.addLayout(select_row)

        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        layout.addWidget(self.log_output)

        self.setLayout(layout)
        self.source_input.textChanged.connect(self.update_direction_label)
        self.dest_input.textChanged.connect(self.update_direction_label)

    def path_row(self, label, line_edit, browse_fn):
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        row.addWidget(line_edit)
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(browse_fn)
        row.addWidget(browse_btn)
        return row

    def restore_config(self):
        cfg = load_config()
        self.source_input.setText(cfg.get("source", DEFAULT_SOURCE))
        self.dest_input.setText(cfg.get("dest", DEFAULT_DEST))
        self.folder_input.setText(cfg.get("folders", ""))
        self.days_from_spin.setValue(int(cfg.get("days_from", 1)))
        self.days_to_spin.setValue(int(cfg.get("days_to", 0)))
        self.terms_check.setChecked(bool(cfg.get("terms_enabled", False)))
        self.terms_mode.setCurrentIndex(max(0, self.terms_mode.findData(cfg.get("terms_mode", "any"))))
        terms = cfg.get("terms", [])
        for i, edit in enumerate(self.term_inputs):
            edit.setText(terms[i] if i < len(terms) else "")
        self.skip_newer_check.setChecked(bool(cfg.get("skip_newer_dest", True)))

    def persist_config(self):
        save_config({
            "source": self.source_input.text().strip(),
            "dest": self.dest_input.text().strip(),
            "folders": self.folder_input.text().strip(),
            "days_from": self.days_from_spin.value(),
            "days_to": self.days_to_spin.value(),
            "terms_enabled": self.terms_check.isChecked(),
            "terms_mode": self.terms_mode.currentData(),
            "terms": [e.text().strip() for e in self.term_inputs if e.text().strip()],
            "skip_newer_dest": self.skip_newer_check.isChecked(),
        })

    def browse_source(self):
        self.browse_into(self.source_input, "Select source folder")

    def browse_dest(self):
        self.browse_into(self.dest_input, "Select destination folder")

    def browse_into(self, line_edit, title):
        start = line_edit.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, title, start)
        if chosen:
            line_edit.setText(os.path.normpath(chosen))

    def swap_paths(self):
        source = self.source_input.text()
        dest = self.dest_input.text()
        self.source_input.setText(dest)
        self.dest_input.setText(source)
        self.log("Swapped source and destination.")
        self.update_direction_label()

    def update_direction_label(self):
        source = self.source_input.text().strip()
        dest = self.dest_input.text().strip()
        src_drive = Path(source).drive or "?"
        dest_drive = Path(dest).drive or "?"
        self.direction_label.setText(f"Direction: {src_drive}  ->  {dest_drive}")

    def log(self, message):
        self.log_output.append(message)
        self.log_output.ensureCursorVisible()

    def set_busy(self, busy):
        for widget in (
            self.preview_btn,
            self.run_btn,
            self.swap_btn,
            self.scan_btn,
            self.source_input,
            self.dest_input,
            self.folder_input,
            self.days_from_spin,
            self.days_to_spin,
            self.terms_check,
            self.terms_mode,
            *self.term_inputs,
        ):
            widget.setEnabled(not busy)

    def set_all_checked(self, checked):
        state = Qt.Checked if checked else Qt.Unchecked
        for i in range(self.file_list.count()):
            self.file_list.item(i).setCheckState(state)

    def parsed_roots(self):
        source = self.source_input.text().strip()
        dest = self.dest_input.text().strip()
        if not source or not dest:
            QMessageBox.warning(self, APP_TITLE, "Choose both a source folder and a destination folder.")
            return None
        source_path = Path(source)
        dest_path = Path(dest)
        if not source_path.is_dir():
            QMessageBox.warning(self, APP_TITLE, f"Source folder not found:\n{source}")
            return None
        if not dest_path.is_dir():
            QMessageBox.warning(self, APP_TITLE, f"Destination folder not found:\n{dest}")
            return None
        if source_path.resolve() == dest_path.resolve():
            QMessageBox.warning(self, APP_TITLE, "Source and destination must be different folders.")
            return None
        return source_path, dest_path

    def folder_pairs(self, source_path, dest_path):
        names = self.folder_input.text().split()
        if not names:
            return [(source_path, dest_path, source_path.name or str(source_path))]
        pairs = []
        for name in names:
            pairs.append((source_path / name, dest_path / name, name))
        return pairs

    def date_range(self):
        today = datetime.now().date()
        days_from = self.days_from_spin.value()
        days_to = self.days_to_spin.value()
        oldest = today - timedelta(days=days_from)
        newest = today - timedelta(days=days_to)
        if oldest > newest:
            oldest, newest = newest, oldest
        return oldest, newest

    def term_filter(self):
        terms = [e.text().strip() for e in self.term_inputs if e.text().strip()]
        if not self.terms_check.isChecked() or not terms:
            return None, "any"
        return terms, self.terms_mode.currentData()

    def collect_jobs(self, source_path, dest_path):
        oldest, newest = self.date_range()
        terms, mode = self.term_filter()
        jobs = []
        for src_dir, dest_dir, label in self.folder_pairs(source_path, dest_path):
            if not src_dir.is_dir():
                self.log(f"Skipping '{label}': source folder not found.")
                continue
            try:
                entries = sorted(src_dir.iterdir(), key=lambda p: p.name.lower())
            except OSError as exc:
                self.log(f"Skipping '{label}': {exc}")
                continue
            for item in entries:
                if not item.is_file():
                    continue
                try:
                    file_date = folder_date(item)
                except OSError:
                    continue
                if not (oldest <= file_date <= newest):
                    continue
                if terms and not file_matches_terms(item, terms, mode):
                    continue
                jobs.append({
                    "src": str(item),
                    "dest": str(dest_dir / item.name),
                    "label": f"{label}\\{item.name}",
                    "date": str(file_date),
                    "size": item.stat().st_size,
                })
        return jobs, (oldest, newest)

    def scan_common_subfolders(self):
        roots = self.parsed_roots()
        if not roots:
            return
        source_path, dest_path = roots
        try:
            src_names = {p.name for p in source_path.iterdir() if p.is_dir()}
            dest_names = {p.name for p in dest_path.iterdir() if p.is_dir()}
        except OSError as exc:
            QMessageBox.warning(self, APP_TITLE, f"Could not scan folders:\n{exc}")
            return
        common = sorted(src_names & dest_names, key=str.lower)
        if not common:
            self.log("No common subfolder names found.")
            return
        self.folder_input.setText(" ".join(common))
        self.log(f"Found {len(common)} common subfolder(s).")

    def preview_files(self):
        roots = self.parsed_roots()
        if not roots:
            return
        self.persist_config()
        self.log_output.clear()
        self.file_list.clear()
        jobs, (oldest, newest) = self.collect_jobs(*roots)
        terms, mode = self.term_filter()
        filter_note = f" | content filter: {mode} {terms}" if terms else ""
        self.log(f"Preview for {oldest} .. {newest}{filter_note}. {len(jobs)} file(s) matched.\n")
        for job in jobs:
            text = f"{job['label']}  ({job['date']}, {format_size(job['size'])})"
            item = QListWidgetItem(text)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked)
            item.setData(Qt.UserRole, job)
            self.file_list.addItem(item)
        if not jobs:
            self.log("No matching files. Check the folders, date range and terms.")

    def selected_jobs(self):
        jobs = []
        for i in range(self.file_list.count()):
            item = self.file_list.item(i)
            if item.checkState() == Qt.Checked:
                jobs.append(item.data(Qt.UserRole))
        return jobs

    def run_transfer(self):
        if self.worker and self.worker.isRunning():
            return
        jobs = self.selected_jobs()
        if not jobs:
            self.preview_files()
            jobs = self.selected_jobs()
        if not jobs:
            return
        self.persist_config()
        self.log(f"Copying {len(jobs)} file(s)...\n")
        self.set_busy(True)
        self.worker = CopyWorker(jobs, self.skip_newer_check.isChecked())
        self.worker.log_signal.connect(self.log)
        self.worker.finished_signal.connect(self.transfer_done)
        self.worker.start()

    def transfer_done(self, copied, skipped, errors):
        self.log(
            f"\nTask complete. {copied} copied, {skipped} skipped, {errors} error(s)."
        )
        self.set_busy(False)
        self.worker = None

    def closeEvent(self, event):
        self.persist_config()
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setWindowIcon(app_icon())
    window = TransferApp()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()

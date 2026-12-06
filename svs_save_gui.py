#!/usr/bin/env python3
"""Qt interface for the Summer Vacation Scramble save editor.

The layout lives in ``svs_save_editor.ui`` and is loaded at runtime with ``QUiLoader``.

Run:
    python3 svs_save_gui.py [save.dat]
"""

from __future__ import annotations

import argparse
import calendar
import copy
import datetime
import glob
import hashlib
import json
import zipfile
import zlib
import os
import sys
from pathlib import Path
from typing import Sequence

from PySide6.QtCore import QEvent, QObject, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QIcon,
    QKeySequence,
    QPalette,
    QPixmap,
)
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from svs_data import (
    ABILITY_LEVELS,
    BELONGINGS,
    FIGHT_STYLES,
    JOBS,
    MOD_INFO,
    MOD_KEYS,
    PERSONALITIES,
    PREFERENCE_H,
    SEXUAL_TARGETS,
    TRAITS,
)
from svs_clothing import ClothingCatalog
from svs_save import (
    ActorRecord,
    CharacterCard,
    FAVOR_CATEGORIES,
    FAVOR_MAX_TOTAL,
    PAIR_SAVE_INFO_FIELDS,
    MsgNode,
    SaveError,
    WorldSave,
    dump_save,
    parse_value,
    rebuild_zip_archive,
    validate_sardine_head,
    validate_sardine_tail,
)

APP_TITLE = "SVS Save Editor — Summer Vacation Scramble"
APP_VERSION = "0.8.1"
UNDO_LIMIT = 10
_MISSING = object()

PREFER_SYSTEM_THEME_KEY = "prefer_system_theme"
_WINDOWS_DEFAULT_STYLE: str | None = None


def _prefer_system_theme(settings: QSettings) -> bool:
    value = str(settings.value(PREFER_SYSTEM_THEME_KEY, "true")).lower()
    return value in ("1", "true", "yes", "on")


def _is_dark_palette(widget) -> bool:
    return widget.palette().color(QPalette.Window).lightness() < 128


def apply_color_theme(app: QApplication, prefer_system: bool) -> None:
    """Follow the Windows light/dark setting, or force the light theme.

    The native windowsvista style ignores Qt's color scheme, so the windows11
    style is used while following the system.  It ships with Qt and needs no
    palette or stylesheet overrides.
    """
    if sys.platform != "win32":
        return
    global _WINDOWS_DEFAULT_STYLE
    if _WINDOWS_DEFAULT_STYLE is None:
        _WINDOWS_DEFAULT_STYLE = app.style().name()
    target = "windows11" if prefer_system else _WINDOWS_DEFAULT_STYLE
    if app.style().name() != target:
        app.setStyle(target)
    app.styleHints().setColorScheme(
        Qt.ColorScheme.Unknown if prefer_system else Qt.ColorScheme.Light
    )


PAIR_FIELD_LABELS = {
    "continueDayH": "Continued H days",
    "oneDayH": "H today",
    "yesterdayH": "H yesterday",
    "totalH": "Total Sex",
    "caress": "Caress Count",
    "service": "Service Count",
    "insertion": "Vaginal Sex",
    "anal": "Anal Sex",
    "special": "Special",
    "finish": "Climax",
    "hold": "Hold",
    "hide": "Private Sex",
    "togetherDays": "Days Together",
    "confession": "Confession",
    "contact": "Contact Count",
    "quarrel": "Fights Had",
    "sneakingVisit": "Sneaking Visit",
    "WithCommand": "With Command",
    "SkinshipCommand": "Skinship Command",
}

RECORD_FIELDS = (
    ("quarrelWinCount", "Fights Won"),
    ("contestWinCount", "Wins Over Someone"),
    ("loverCount", "Partners"),
    ("rejectedCount", "Rejections"),
    ("kissCount", "Kisses"),
    ("hCounter", "Total Sex"),
    ("hCharaNum", "Sex Partners"),
    ("HCaress", "Caress Count"),
    ("HService", "Service Count"),
    ("HInsertion", "Vaginal Sex"),
    ("HAnal", "Anal Sex"),
    ("HFinish", "Climax"),
    ("HHide", "Private Sex"),
)
UI_FILE = Path(__file__).with_name("svs_save_editor.ui")
ICON_FILE = Path(__file__).with_name("svs_save_editor.png")
if not ICON_FILE.is_file():
    ICON_FILE = Path(__file__).with_name("packaging") / "assets" / "svs_save_editor.png"

DEFAULT_DIRS = []
if sys.platform != "win32":
    DEFAULT_DIRS = [
        os.path.expanduser("~/.wine/drive_c/illusion/Summer Vacation Scramble/UserData/save/game"),
        "/mnt/5ec8cdaf-5630-4914-b165-100a7f09b041/Games/Summer Vacation Scramble/UserData/save/game",
    ]
if sys.platform == "win32":
    _game_names = (
        "Summer Vacation Scramble",
        "SamabakeScramble",
        "Samabake Scramble",
    )
    _windows_roots = [
        Path.home(),
        Path.cwd(),
        Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent,
    ]
    for _env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        _value = os.environ.get(_env)
        if _value:
            _windows_roots.append(Path(_value))
    for _drive in "CDEFG":
        _windows_roots.append(Path(f"{_drive}:/"))
    _seen_dirs: set[str] = set()
    for _root in _windows_roots:
        for _name in _game_names:
            for _relative in (
                _name,
                f"illusion/{_name}",
                f"Illusion/{_name}",
                f"Games/{_name}",
                f"Game/{_name}",
            ):
                _candidate = str(_root / _relative / "UserData" / "save" / "game")
                if _candidate not in _seen_dirs:
                    _seen_dirs.add(_candidate)
                    DEFAULT_DIRS.append(_candidate)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _pretty(value, limit: int = 60) -> str:
    if isinstance(value, str):
        text = value.replace("\n", "\\n")
        return text if len(text) <= limit else text[:limit - 1] + "…"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, (dict, list)):
        return f"{len(value)} item{'s' if len(value) != 1 else ''}"
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    return str(value)


def _kind(node: MsgNode) -> str:
    return {
        "map": "object",
        "array": "array",
        "str": "text",
        "int": "number",
        "float": "number",
        "bool": "bool",
        "nil": "null",
        "bin": "binary",
        "ext": "extension",
    }.get(node.kind, node.kind)


def _path_text(path) -> str:
    parts = []
    for seg in path:
        if isinstance(seg, int):
            parts.append(f"[{seg}]")
        elif parts:
            parts.append("/" + str(seg))
        else:
            parts.append(str(seg))
    return "".join(parts)


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            _clear_layout(child)
            child.deleteLater()


def _separator() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setFrameShadow(QFrame.Sunken)
    return line


# ---------------------------------------------------------------------------
# Scalar editor
# ---------------------------------------------------------------------------

class ValueDialog(QDialog):
    def __init__(self, parent, node: MsgNode, path, on_apply):
        super().__init__(parent)
        self.setWindowTitle("Edit value")
        self.setModal(True)
        self.node = node
        self.on_apply = on_apply
        self.result_value = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)

        path_label = QLabel(_path_text(path))
        path_label.setWordWrap(True)
        layout.addWidget(QLabel("Path"))
        layout.addWidget(path_label)

        self.type_label = QLabel(f"Type: {_kind(node)}")
        layout.addWidget(self.type_label)

        self.var = node.to_python()
        if node.kind == "bool":
            self.editor = QComboBox()
            self.editor.addItems(["true", "false"])
            self.editor.setCurrentText("true" if self.var else "false")
        else:
            self.editor = QLineEdit()
            self.editor.setText(_pretty(self.var, 10000))
            self.editor.selectAll()
        layout.addWidget(self.editor)

        hint = {
            "int": "Integer value.",
            "float": "Number value.",
            "str": "Text. Quotes are optional.",
            "bool": "true or false.",
        }.get(node.kind, "")
        if hint:
            hint_label = QLabel(hint)
            layout.addWidget(hint_label)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.editor.setFocus()

    def accept(self):
        try:
            if self.node.kind == "str":
                value = self.editor.text()
            elif self.node.kind == "bool":
                value = self.editor.currentText() == "true"
            else:
                raw = self.editor.text()
                value = parse_value(raw)
            self.on_apply(value)
        except (SaveError, ValueError) as exc:
            QMessageBox.warning(self, "Invalid value", str(exc))
            return
        super().accept()


# ---------------------------------------------------------------------------
# Favour points editor
# ---------------------------------------------------------------------------

class FavorabilityEditor(QWidget):
    """Table editor for the displayed Love/Friend/Distant/Hate points."""

    COLUMNS = ("#", "Character", *FAVOR_CATEGORIES, "Total")

    def __init__(self, parent, controller: "SaveEditorApp",
                 source_index: int | None = None, show_source_selector: bool = False):
        super().__init__(parent)
        self.controller = controller
        self.save = controller.save
        self.show_source_selector = show_source_selector
        self.source_index = source_index if source_index is not None else 0
        self.rows: list[dict] = []
        self._source_selector: QComboBox | None = None

        self.setMinimumSize(640, 360)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        help_label = QLabel(
            "These are the game's Love / Friend / Distant / Hate points "
            f"(max {FAVOR_MAX_TOTAL} total per pair). "
            "Values are stored per direction; use the direction selector to edit "
            "the selected character's feelings or everyone's feelings toward them."
        )
        help_label.setWordWrap(True)
        outer.addWidget(help_label)

        options = QHBoxLayout()
        if self.show_source_selector:
            options.addWidget(QLabel("Character:"))
            self._source_selector = QComboBox()
            self._source_selector.currentIndexChanged.connect(self._source_changed)
            options.addWidget(self._source_selector)
            options.addSpacing(12)
        options.addWidget(QLabel("Direction:"))
        self.direction = QComboBox()
        self.direction.addItem("Selected → others", "source")
        self.direction.addItem("Others → selected", "target")
        self.direction.currentIndexChanged.connect(self.reload)
        options.addWidget(self.direction)
        options.addSpacing(16)
        options.addWidget(QLabel("Preset for all rows:"))
        self.preset = QComboBox()
        for label, counts in (
            ("Love 30", (30, 0, 0, 0)),
            ("Friend 30", (0, 30, 0, 0)),
            ("Distant 30", (0, 0, 30, 0)),
            ("Hate 30", (0, 0, 0, 30)),
            ("Even split (8/8/7/7)", (8, 8, 7, 7)),
            ("Clear", (0, 0, 0, 0)),
        ):
            self.preset.addItem(label, counts)
        options.addWidget(self.preset)
        preset_button = QPushButton("Apply to all")
        preset_button.clicked.connect(self.apply_preset)
        options.addWidget(preset_button)
        options.addStretch(1)
        outer.addLayout(options)

        self.table = QTableWidget()
        self.table.setColumnCount(len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        for column in range(2, len(self.COLUMNS)):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        outer.addWidget(self.table, 1)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        outer.addWidget(self.status_label)

        buttons = QDialogButtonBox()
        self.apply_button = buttons.addButton("Apply", QDialogButtonBox.ActionRole)
        self.apply_save_button = buttons.addButton("Apply && Save", QDialogButtonBox.ActionRole)
        self.relationship_button = buttons.addButton(
            "Relationship details…", QDialogButtonBox.ActionRole
        )
        self.relationship_button.clicked.connect(self.open_relationship)
        self.apply_button.clicked.connect(self.apply)
        self.apply_save_button.clicked.connect(self.apply_and_save)
        outer.addWidget(buttons)
        self.table.cellDoubleClicked.connect(
            lambda _row, _column: self.open_relationship()
        )

        # Match the in-game "Show Favorability Points" view by default:
        # how each other character feels about the selected one.
        self.direction.blockSignals(True)
        self.direction.setCurrentIndex(1)
        self.direction.blockSignals(False)
        if self._source_selector is not None:
            self._populate_sources()
        self.reload()

    def refresh(self):
        """Pick up a newly opened save or newly edited character list."""
        self.save = self.controller.save
        if self.save is None:
            return
        if self.source_index < 0 or self.source_index >= len(self.save.actors):
            self.source_index = self.save.pc_indices[0] if self.save.pc_indices else 0
        if self._source_selector is not None:
            self._populate_sources()
        self.reload()

    def _populate_sources(self):
        if self._source_selector is None or self.save is None:
            return
        self._source_selector.blockSignals(True)
        self._source_selector.clear()
        for actor in self.save.actors:
            label = actor.name
            if actor.is_pc:
                label = "★ PC  " + label
            self._source_selector.addItem(label, actor.index)
        index = self._source_selector.findData(self.source_index)
        if index >= 0:
            self._source_selector.setCurrentIndex(index)
        self._source_selector.blockSignals(False)

    def _source_changed(self, _index: int):
        if self._source_selector is None:
            return
        value = self._source_selector.currentData()
        if isinstance(value, int):
            self.source_index = value
            self.reload()

    # -- table --------------------------------------------------------------

    def _targets(self) -> list[ActorRecord]:
        if self.save is None:
            return []
        return [actor for actor in self.save.actors if actor.index != self.source_index]

    def reload(self):
        if self.save is None or not self.save.actors:
            self.table.setRowCount(0)
            self.rows = []
            return
        while self.table.rowCount():
            self.table.removeRow(0)
        self.rows = []
        direction = self.direction.currentData()
        targets = self._targets()
        self.table.setRowCount(len(targets))
        for row, target in enumerate(targets):
            index_item = QTableWidgetItem(str(target.index))
            index_item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 0, index_item)
            name = target.name
            if target.is_pc:
                name = "★ PC  " + name
            if target.sex == 1:
                name += " ♀"
            elif target.sex == 0:
                name += " ♂"
            self.table.setItem(row, 1, QTableWidgetItem(name))

            counts = self.save.get_favorability_counts(
                self.source_index, target.index, direction
            )
            enabled = counts is not None
            spins: list[QSpinBox] = []
            for category in range(4):
                spin = QSpinBox()
                spin.setRange(0, FAVOR_MAX_TOTAL)
                spin.setMinimumWidth(58)
                spin.setValue(counts[category] if counts else 0)
                spin.setEnabled(enabled)
                spin.setKeyboardTracking(False)
                spin.valueChanged.connect(lambda _value, r=row: self._value_changed(r))
                self.table.setCellWidget(row, 2 + category, spin)
                spins.append(spin)
            total_item = QTableWidgetItem("")
            total_item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, len(self.COLUMNS) - 1, total_item)
            self.rows.append({
                "target": target.index,
                "spins": spins,
                "total": total_item,
                "enabled": enabled,
            })
            self._update_total(row)
        self.table.resizeRowsToContents()
        self.status_label.setText(
            f"{len([row for row in self.rows if row['enabled']])} pair(s) have a "
            "favour record for this direction."
        )

    def _value_changed(self, row: int):
        entry = self.rows[row]
        spins: list[QSpinBox] = entry["spins"]
        sender = self.sender()
        if isinstance(sender, QSpinBox):
            total = sum(spin.value() for spin in spins)
            if total > FAVOR_MAX_TOTAL:
                others = total - sender.value()
                allowed = max(0, FAVOR_MAX_TOTAL - others)
                if sender.value() != allowed:
                    sender.blockSignals(True)
                    sender.setValue(allowed)
                    sender.blockSignals(False)
        self._update_total(row)

    def _update_total(self, row: int):
        entry = self.rows[row]
        spins: list[QSpinBox] = entry["spins"]
        total = sum(spin.value() for spin in spins)
        item: QTableWidgetItem = entry["total"]
        item.setText(str(total) if entry["enabled"] else "-")
        if entry["enabled"]:
            if total > FAVOR_MAX_TOTAL:
                item.setForeground(
                    QBrush(
                        QColor(
                            "#ff7b72" if _is_dark_palette(self) else "#b00020"
                        )
                    )
                )
            else:
                item.setForeground(QBrush())
        else:
            item.setForeground(
                QBrush(
                    self.palette().color(
                        QPalette.Disabled, QPalette.WindowText
                    )
                )
            )

    def apply_preset(self):
        counts = self.preset.currentData()
        if not counts:
            return
        for entry in self.rows:
            if not entry["enabled"]:
                continue
            for spin, value in zip(entry["spins"], counts):
                spin.blockSignals(True)
                spin.setValue(value)
                spin.blockSignals(False)
        for row in range(len(self.rows)):
            self._update_total(row)
        self.status_label.setText("Preset applied to all rows. Press Apply to commit.")

    # -- actions ------------------------------------------------------------

    def _collect(self) -> list[tuple[int, list[int]]]:
        pairs = []
        for entry in self.rows:
            if not entry["enabled"]:
                continue
            counts = [spin.value() for spin in entry["spins"]]
            pairs.append((entry["target"], counts))
        return pairs

    def open_relationship(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.rows):
            QMessageBox.information(
                self, "No pair selected", "Select a character row first."
            )
            return
        target = int(self.rows[row]["target"])
        self.controller.edit_relationship(self.source_index, target)
        self.reload()

    def apply(self) -> bool:
        if self.save is None:
            return False
        direction = self.direction.currentData()
        pairs = self._collect()
        if not pairs:
            return False
        self.controller._push_save_undo()
        try:
            for target_index, counts in pairs:
                self.save.set_favorability(
                    self.source_index, target_index, counts, direction
                )
        except SaveError as exc:
            QMessageBox.warning(self, "Could not update favour points", str(exc))
            return False
        self.controller._mark_save_modified()
        self.controller._set_status(
            f"Updated favour points ({len(pairs)} pair(s), direction={direction})."
        )
        self.status_label.setText(f"Applied to {len(pairs)} pair(s).")
        return True

    def apply_and_save(self):
        if not self.apply():
            return
        self.controller.save_file()
        if not self.controller.modified:
            self.status_label.setText("Applied and saved.")


class FavorabilityDialog(QDialog):
    """Standalone window wrapper around FavorabilityEditor."""

    def __init__(self, parent, controller: "SaveEditorApp", source_index: int):
        super().__init__(parent)
        self.setWindowTitle("Favour points")
        self.resize(940, 660)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.editor = FavorabilityEditor(
            self, controller, source_index, show_source_selector=False
        )
        layout.addWidget(self.editor, 1)
        close_row = QHBoxLayout()
        close_row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        close_row.addWidget(close)
        close_row.setContentsMargins(12, 0, 12, 12)
        layout.addLayout(close_row)


class AllTraitsDialog(QDialog):
    """Edits every slot in an answer array (traits, H prefs, belongings)."""

    def __init__(self, parent, actor_name: str, values: Sequence[int],
                 choices: Sequence[tuple[int, str]] = TRAITS,
                 title: str = "All traits",
                 note_text: str | None = None,
                 column_title: str = "Trait",
                 clear_value: int = -1):
        super().__init__(parent)
        self.clear_value = int(clear_value)
        self.setWindowTitle(f"{title} — {actor_name}")
        self.resize(560, 600)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        note = QLabel(note_text or (
            "Every slot in the character's answer array. Use None for an empty "
            "slot. Extra slots are shown when a plugin expands the array."
        ))
        note.setWordWrap(True)
        layout.addWidget(note)

        self.table = QTableWidget()
        self.table.setColumnCount(2)
        self.table.setHorizontalHeaderLabels(["Slot", column_title])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        self.combos: list[QComboBox] = []

        self.table.setRowCount(len(values))
        for row, value in enumerate(values):
            slot_item = QTableWidgetItem(str(row))
            slot_item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 0, slot_item)
            combo = QComboBox()
            found = False
            for item_id, name in choices:
                combo.addItem(f"{name} ({item_id})", item_id)
                if item_id == value:
                    found = True
            if not found:
                combo.addItem(f"Unknown ({value})", int(value))
            index = combo.findData(int(value))
            if index >= 0:
                combo.setCurrentIndex(index)
            self.table.setCellWidget(row, 1, combo)
            self.combos.append(combo)
        layout.addWidget(self.table, 1)

        buttons = QDialogButtonBox()
        clear_button = buttons.addButton("Reset all", QDialogButtonBox.ActionRole)
        clear_button.clicked.connect(self.clear_all)
        buttons.addButton(QDialogButtonBox.Ok)
        buttons.addButton(QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def clear_all(self):
        for combo in self.combos:
            index = combo.findData(self.clear_value)
            if index >= 0:
                combo.setCurrentIndex(index)

    def result_values(self) -> list[int]:
        return [int(combo.currentData()) for combo in self.combos]


class BlackmailDialog(QDialog):
    """Edits a character's active/passive blackmail lists."""

    def __init__(self, parent, actor: ActorRecord, actors: Sequence[ActorRecord],
                 active: Sequence[int], passive: Sequence[int]):
        super().__init__(parent)
        self.setWindowTitle(f"Blackmail — {actor.name}")
        self.resize(720, 480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        note = QLabel(
            "Blackmails lists the characters this character blackmails. "
            "Blackmailed by lists the characters that blackmail this character. "
            "Use Ctrl/Shift to select more than one."
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        content = QHBoxLayout()
        self.lists: list[QListWidget] = []
        for title, selected in (
            ("Blackmails", active),
            ("Blackmailed by", passive),
        ):
            group = QGroupBox(title)
            group_layout = QVBoxLayout(group)
            widget = QListWidget()
            widget.setSelectionMode(
                QAbstractItemView.SelectionMode.MultiSelection
            )
            widget.setAlternatingRowColors(True)
            selected_set = {int(value) for value in selected}
            for other in actors:
                if other is actor:
                    continue
                item = QListWidgetItem(f"{other.name} ({other.ref_index})")
                item.setData(Qt.UserRole, other.ref_index)
                widget.addItem(item)
                item.setSelected(other.ref_index in selected_set)
            group_layout.addWidget(widget)
            content.addWidget(group, 1)
            self.lists.append(widget)
        layout.addLayout(content, 1)

        self.sync_check = QCheckBox(
            "Update the other character's matching list automatically"
        )
        self.sync_check.setChecked(True)
        layout.addWidget(self.sync_check)

        buttons = QDialogButtonBox()
        buttons.addButton(QDialogButtonBox.Ok)
        buttons.addButton(QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def result_lists(self) -> tuple[list[int], list[int]]:
        active: list[int] = []
        passive: list[int] = []
        for widget, target in zip(self.lists, (active, passive)):
            for item in widget.selectedItems():
                target.append(int(item.data(Qt.UserRole)))
        return sorted(set(active)), sorted(set(passive))

    def sync_other_side(self) -> bool:
        return self.sync_check.isChecked()


class RecordDialog(QDialog):
    """Edits a character's record counters, optionally for every character."""

    def __init__(self, parent, actor_name: str, counts: dict,
                 actor_count: int):
        super().__init__(parent)
        self.setWindowTitle(f"Records — {actor_name}")
        self.resize(460, 560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        note = QLabel(
            "Edit the counters shown on the game's Relationships screen."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        self.spins: dict[str, QSpinBox] = {}
        for key, label in RECORD_FIELDS:
            spin = QSpinBox()
            spin.setRange(0, 999999)
            spin.setValue(int(counts.get(key, 0)))
            form.addRow(label, spin)
            self.spins[key] = spin
        layout.addLayout(form)
        self.all_check = QCheckBox(
            f"Apply these values to all {actor_count} characters"
        )
        layout.addWidget(self.all_check)
        buttons = QDialogButtonBox()
        buttons.addButton(QDialogButtonBox.Ok)
        buttons.addButton(QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def result_counts(self) -> dict[str, int]:
        return {key: spin.value() for key, spin in self.spins.items()}

    def apply_to_all(self) -> bool:
        return self.all_check.isChecked()


class RelationshipDialog(QDialog):
    """Edits directed pair stats and partner/lover metadata."""

    def __init__(self, parent, source: ActorRecord, target: ActorRecord,
                 source_stats: dict, target_stats: dict,
                 partner: bool, days: int, contact: int):
        super().__init__(parent)
        self.setWindowTitle(f"Relationship — {source.name} / {target.name}")
        self.resize(760, 680)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        note = QLabel(
            "Pair counters are directional. Partner status and dating days are "
            "updated on both characters. Relationship labels themselves are "
            "calculated by the game and are not edited here."
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        self.table = QTableWidget()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels([
            "Stat", f"{source.name} → {target.name}",
            f"{target.name} → {source.name}",
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.spins: dict[str, tuple[QSpinBox, QSpinBox]] = {}
        self.table.setRowCount(len(PAIR_SAVE_INFO_FIELDS))
        for row, key in enumerate(PAIR_SAVE_INFO_FIELDS):
            label = PAIR_FIELD_LABELS.get(key, key)
            self.table.setItem(row, 0, QTableWidgetItem(label))
            spins = []
            for column, stats in ((1, source_stats), (2, target_stats)):
                spin = QSpinBox()
                if key == "confession":
                    spin.setRange(-1, 2)
                else:
                    spin.setRange(0, 999999)
                spin.setValue(int(stats.get(key, 0)))
                self.table.setCellWidget(row, column, spin)
                spins.append(spin)
            self.spins[key] = (spins[0], spins[1])
        layout.addWidget(self.table, 1)

        partner_group = QGroupBox("Partner")
        partner_form = QFormLayout(partner_group)
        self.partner_check = QCheckBox("This pair is currently partners")
        self.partner_check.setChecked(bool(partner))
        partner_form.addRow("", self.partner_check)
        self.days_spin = QSpinBox()
        self.days_spin.setRange(0, 999999)
        self.days_spin.setValue(max(0, int(days)))
        partner_form.addRow("Days dating", self.days_spin)
        self.contact_spin = QSpinBox()
        self.contact_spin.setRange(0, 999999)
        self.contact_spin.setValue(max(0, int(contact)))
        partner_form.addRow("Partner contact count", self.contact_spin)

        def sync_partner_fields():
            enabled = self.partner_check.isChecked()
            self.days_spin.setEnabled(enabled)
            self.contact_spin.setEnabled(enabled)

        self.partner_check.toggled.connect(lambda _checked: sync_partner_fields())
        sync_partner_fields()
        layout.addWidget(partner_group)

        buttons = QDialogButtonBox()
        buttons.addButton(QDialogButtonBox.Ok)
        buttons.addButton(QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def result_stats(self) -> tuple[dict[str, int], dict[str, int]]:
        left = {key: spins[0].value() for key, spins in self.spins.items()}
        right = {key: spins[1].value() for key, spins in self.spins.items()}
        if self.partner_check.isChecked():
            days = self.days_spin.value()
            left["togetherDays"] = days
            right["togetherDays"] = days
        return left, right

    def result_partner(self) -> tuple[bool, int, int]:
        return (
            self.partner_check.isChecked(),
            self.days_spin.value(),
            self.contact_spin.value(),
        )


class CardBackupDialog(QDialog):
    """Lists timestamped backups for one card and previews the selected one."""

    def __init__(self, parent, card_path: str, backups: Sequence[str]):
        super().__init__(parent)
        self.setWindowTitle(f"Card backups — {os.path.basename(card_path)}")
        self.resize(720, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        note = QLabel(
            "Restoring loads the backup into the editor. The current card file "
            "is not overwritten until you press Save card. Restores are undoable."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        content = QHBoxLayout()
        self.list = QListWidget()
        for path in backups:
            try:
                stat = os.stat(path)
                stamp = datetime.datetime.fromtimestamp(stat.st_mtime).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                size = f"{stat.st_size / 1024:.1f} KB"
                label = f"{os.path.basename(path)} — {stamp} — {size}"
            except OSError:
                label = path
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, path)
            item.setToolTip(path)
            self.list.addItem(item)
        self.list.currentItemChanged.connect(self._selection_changed)
        content.addWidget(self.list, 1)
        self.preview = QLabel("No preview")
        self.preview.setFixedSize(110, 154)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setFrameShape(QFrame.StyledPanel)
        content.addWidget(self.preview, 0, Qt.AlignTop)
        layout.addLayout(content, 1)
        buttons = QDialogButtonBox()
        buttons.addButton("Restore", QDialogButtonBox.AcceptRole)
        buttons.addButton(QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        if self.list.count():
            self.list.setCurrentRow(0)

    def _selection_changed(self, current, _previous):
        if current is None:
            return
        path = current.data(Qt.UserRole)
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            self.preview.clear()
            self.preview.setText("No preview")
            return
        self.preview.setText("")
        self.preview.setPixmap(pixmap.scaled(
            self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
        ))

    def selected_path(self) -> str | None:
        item = self.list.currentItem()
        return str(item.data(Qt.UserRole)) if item is not None else None


class SaveDiffDialog(QDialog):
    """Shows field-level differences between two save files."""

    def __init__(self, parent, diffs, left_name: str, right_name: str,
                 left_save=None, right_save=None):
        super().__init__(parent)
        self.setWindowTitle("Compare saves")
        self.resize(1000, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        note = QLabel(
            f"Left: {left_name}\nRight: {right_name}\n"
            f"{len(diffs)} differing field(s)."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["Field", "Left", "Right"])
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        groups: dict[str, QTreeWidgetItem] = {}
        for path, left, right in diffs:
            if path and path[0] == "world":
                group_key = "World"
                group_label = "World"
                relative = path[1:]
            elif len(path) >= 2 and path[0] == "actors":
                index = path[1]
                actor_name = ""
                for save in (left_save, right_save):
                    try:
                        actor_name = save.actor(index).name
                        break
                    except Exception:
                        continue
                group_key = f"actor:{index}"
                group_label = f"Actor {index} — {actor_name or '(unknown)'}"
                relative = path[2:]
            else:
                group_key = "other"
                group_label = "Other"
                relative = path
            group = groups.get(group_key)
            if group is None:
                group = QTreeWidgetItem([group_label, "", ""])
                self.tree.addTopLevelItem(group)
                groups[group_key] = group
            item = QTreeWidgetItem([
                "/".join(str(part) for part in relative),
                _pretty(left, 120) if left is not _MISSING else "—",
                _pretty(right, 120) if right is not _MISSING else "—",
            ])
            group.addChild(item)
        layout.addWidget(self.tree, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        if len(diffs) <= 200:
            self.tree.expandAll()


class ImageViewDialog(QDialog):
    """Displays a larger, non-editing view of a card image."""

    def __init__(self, parent, title: str, pixmap: QPixmap):
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        label = QLabel()
        label.setAlignment(Qt.AlignCenter)
        display = pixmap
        if display.width() > 900 or display.height() > 900:
            display = display.scaled(
                900, 900, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
        label.setPixmap(display)
        layout.addWidget(label)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(display.width() + 24, display.height() + 70)


# ---------------------------------------------------------------------------
# Sardine data (read-only)
# ---------------------------------------------------------------------------

class SardineDataDialog(QDialog):
    """Read/edit SardineHead/SardineTail data embedded in a card."""

    def __init__(self, parent, card: CharacterCard):
        super().__init__(parent)
        self.card = card
        self.archives = card.sardine_archives()
        self.modified = False
        self._loading = False
        self._dirty = False
        self.current_index = 0
        self.textures: list[tuple[str, str, bytes]] = []
        self.texture_replacements: dict[str, tuple[str, bytes]] = {}
        self.setWindowTitle(f"Sardine data — {card.name}")
        self.resize(940, 720)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        sources = sorted({archive.source for archive in self.archives})
        if self.archives:
            head = any(a.head_modifications is not None for a in self.archives)
            tail = any(a.tail_modifications is not None for a in self.archives)
            texture_count = sum(len(a.textures) for a in self.archives)
            summary_text = (
                f"Archives: {len(self.archives)}"
                f"   SardineHead data: {'yes' if head else 'no'}"
                f"   SardineTail data: {'yes' if tail else 'no'}"
                f"   Embedded textures: {texture_count}\n"
                f"Source: {', '.join(sources)}"
            )
        else:
            summary_text = (
                "No SardineHead or SardineTail archive was found in this card."
            )
        summary = QLabel(summary_text)
        summary.setWordWrap(True)
        layout.addWidget(summary)

        archive_row = QHBoxLayout()
        archive_row.addWidget(QLabel("Archive:"))
        self.archive_combo = QComboBox()
        for archive in self.archives:
            self.archive_combo.addItem(
                f"{archive.source} ({len(archive.entries)} entries)"
            )
        self.archive_combo.setEnabled(bool(self.archives))
        self.archive_combo.currentIndexChanged.connect(self._archive_changed)
        archive_row.addWidget(self.archive_combo, 1)
        layout.addLayout(archive_row)

        note = QLabel(
            "Editing writes this archive back into the card. Keep a card "
            "backup; invalid material JSON can break the Sardine mod."
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        tabs = QTabWidget()
        layout.addWidget(tabs, 1)

        self.entries_table = QTableWidget(0, 4)
        self.entries_table.setHorizontalHeaderLabels(
            ["Source", "Entry", "Size", "Packed"]
        )
        self.entries_table.verticalHeader().setVisible(False)
        self.entries_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.entries_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        header = self.entries_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        tabs.addTab(self.entries_table, "Entries")

        self.head_view = QPlainTextEdit()
        self.head_view.setPlaceholderText(
            "No SardineHead data. Enter a JSON object to add it."
        )
        self.head_view.textChanged.connect(self._mark_dirty)
        tabs.addTab(self.head_view, "SardineHead")

        self.tail_view = QPlainTextEdit()
        self.tail_view.setPlaceholderText(
            "No SardineTail data. Enter a JSON object to add it."
        )
        self.tail_view.textChanged.connect(self._mark_dirty)
        tabs.addTab(self.tail_view, "SardineTail")

        texture_tab = QWidget()
        texture_layout = QHBoxLayout(texture_tab)
        texture_layout.setContentsMargins(0, 0, 0, 0)
        self.texture_list = QListWidget()
        self.texture_list.setMinimumWidth(340)
        self.texture_list.currentItemChanged.connect(self._select_texture)
        texture_layout.addWidget(self.texture_list, 1)

        preview_box = QVBoxLayout()
        self.texture_preview = QLabel("No texture selected")
        self.texture_preview.setAlignment(Qt.AlignCenter)
        self.texture_preview.setMinimumSize(300, 300)
        self.texture_preview.setFrameShape(QFrame.StyledPanel)
        preview_box.addWidget(self.texture_preview, 1)
        texture_buttons = QHBoxLayout()
        self.texture_view_button = QPushButton("View image")
        self.texture_view_button.setEnabled(False)
        self.texture_view_button.clicked.connect(self._view_texture)
        texture_buttons.addWidget(self.texture_view_button)
        self.texture_replace_button = QPushButton("Replace texture…")
        self.texture_replace_button.setEnabled(False)
        self.texture_replace_button.clicked.connect(self.replace_texture)
        texture_buttons.addWidget(self.texture_replace_button)
        preview_box.addLayout(texture_buttons)
        texture_layout.addLayout(preview_box)
        tabs.addTab(texture_tab, "Textures")

        actions = QHBoxLayout()
        self.export_archive_button = QPushButton("Export archive…")
        self.export_archive_button.setEnabled(bool(self.archives))
        self.export_archive_button.clicked.connect(self.export_archive)
        actions.addWidget(self.export_archive_button)
        actions.addStretch(1)
        self.apply_button = QPushButton("Apply changes")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.apply_changes)
        actions.addWidget(self.apply_button)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)

        if self.archives:
            self._load_archive(0)

    # -- archive selection -------------------------------------------------

    def _archive_changed(self, index: int):
        if self._loading or index == self.current_index:
            return
        if self._dirty:
            answer = QMessageBox.question(
                self,
                "Discard changes",
                "Discard unsaved Sardine changes in this archive?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._loading = True
                self.archive_combo.setCurrentIndex(self.current_index)
                self._loading = False
                return
        self._load_archive(index)

    def _load_archive(self, index: int):
        self._loading = True
        try:
            self.current_index = index
            archive = self.archives[index]
            self._populate_entries(archive)
            self.head_view.setPlainText(
                json.dumps(
                    archive.head_modifications, indent=2, ensure_ascii=False
                ) if archive.head_modifications is not None else ""
            )
            self.tail_view.setPlainText(
                json.dumps(
                    archive.tail_modifications, indent=2, ensure_ascii=False
                ) if archive.tail_modifications is not None else ""
            )
            self._populate_textures(archive)
            editable = archive.chunk_start >= 0
            self.head_view.setReadOnly(not editable)
            self.tail_view.setReadOnly(not editable)
            self._dirty = False
            self.apply_button.setEnabled(False)
        finally:
            self._loading = False

    def _populate_entries(self, archive):
        self.entries_table.setRowCount(0)
        for entry in archive.entries:
            row = self.entries_table.rowCount()
            self.entries_table.insertRow(row)
            self.entries_table.setItem(row, 0, QTableWidgetItem(archive.source))
            self.entries_table.setItem(row, 1, QTableWidgetItem(entry.name))
            self.entries_table.setItem(row, 2, QTableWidgetItem(f"{entry.size:,}"))
            self.entries_table.setItem(
                row, 3, QTableWidgetItem(f"{entry.packed_size:,}")
            )

    def _populate_textures(self, archive):
        self._loading = True
        try:
            self.texture_list.clear()
            self.textures = []
            self.texture_replacements.clear()
            self.texture_replace_button.setEnabled(False)
            for name, data in sorted(archive.textures.items()):
                self.textures.append((archive.source, name, data))
                item = QListWidgetItem(name.rsplit("/", 1)[-1] or name)
                item.setToolTip(f"{archive.source}\n{name}\n{len(data):,} bytes")
                item.setData(Qt.UserRole, len(self.textures) - 1)
                pixmap = QPixmap()
                if pixmap.loadFromData(data):
                    item.setIcon(QIcon(pixmap.scaled(
                        QSize(64, 64), Qt.KeepAspectRatio,
                        Qt.SmoothTransformation,
                    )))
                self.texture_list.addItem(item)
            if self.textures:
                self.texture_list.setCurrentRow(0)
            else:
                self.texture_preview.setPixmap(QPixmap())
                self.texture_preview.setText("No embedded textures")
        finally:
            self._loading = False

    def _mark_dirty(self):
        if self._loading:
            return
        self._dirty = True
        self.apply_button.setEnabled(
            bool(self.archives)
            and self.archives[self.current_index].chunk_start >= 0
        )

    # -- texture preview / replacement -------------------------------------

    def _select_texture(self, current: QListWidgetItem | None,
                        _previous: QListWidgetItem | None):
        self.texture_view_button.setEnabled(False)
        self.texture_replace_button.setEnabled(False)
        if current is None:
            self.texture_preview.setText("No texture selected")
            self.texture_preview.setPixmap(QPixmap())
            return
        index = current.data(Qt.UserRole)
        if not isinstance(index, int) or not 0 <= index < len(self.textures):
            return
        _source, _name, data = self.textures[index]
        pixmap = QPixmap()
        if not pixmap.loadFromData(data):
            self.texture_preview.setPixmap(QPixmap())
            self.texture_preview.setText("Cannot preview this texture")
            return
        self.texture_preview.setPixmap(pixmap.scaled(
            self.texture_preview.size(), Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        ))
        self.texture_view_button.setEnabled(True)
        self.texture_replace_button.setEnabled(
            self.archives[self.current_index].chunk_start >= 0
        )

    def _view_texture(self):
        current = self.texture_list.currentItem()
        if current is None:
            return
        index = current.data(Qt.UserRole)
        if not isinstance(index, int) or not 0 <= index < len(self.textures):
            return
        _source, name, data = self.textures[index]
        pixmap = QPixmap()
        if pixmap.loadFromData(data):
            ImageViewDialog(
                self, name.rsplit("/", 1)[-1] or "Sardine texture", pixmap
            ).exec()

    @staticmethod
    def _replace_texture_hash(value, old_hash: str, new_hash: str) -> bool:
        changed = False
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "TextureHashes" and isinstance(item, dict):
                    for name, texture_hash in list(item.items()):
                        if texture_hash == old_hash:
                            item[name] = new_hash
                            changed = True
                else:
                    changed = SardineDataDialog._replace_texture_hash(
                        item, old_hash, new_hash
                    ) or changed
        elif isinstance(value, list):
            for item in value:
                changed = SardineDataDialog._replace_texture_hash(
                    item, old_hash, new_hash
                ) or changed
        return changed

    def replace_texture(self):
        if self.archives[self.current_index].chunk_start < 0:
            return
        current = self.texture_list.currentItem()
        if current is None:
            return
        index = current.data(Qt.UserRole)
        if not isinstance(index, int) or not 0 <= index < len(self.textures):
            return
        _source, old_name, _old_data = self.textures[index]
        path, _ = QFileDialog.getOpenFileName(
            self, "Replace Sardine texture", "", "PNG image (*.png);;All files (*)"
        )
        if not path:
            return
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            QMessageBox.critical(self, "Could not read texture", str(exc))
            return
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            QMessageBox.warning(self, "Invalid texture", "Choose a PNG image.")
            return
        head_text = self.head_view.toPlainText().strip()
        if not head_text:
            QMessageBox.warning(
                self,
                "No SardineHead data",
                "This archive has no SardineHead JSON, so the texture cannot "
                "be referenced safely.",
            )
            return
        try:
            head = json.loads(head_text)
        except ValueError as exc:
            QMessageBox.warning(
                self, "Invalid SardineHead JSON",
                f"Fix the SardineHead JSON first:\n{exc}",
            )
            return
        if not isinstance(head, dict):
            QMessageBox.warning(
                self, "Invalid SardineHead JSON",
                "The SardineHead JSON must be an object.",
            )
            return
        problems = validate_sardine_head(head)
        if problems:
            shown = "\n".join(f"• {item}" for item in problems[:20])
            QMessageBox.warning(
                self, "Invalid SardineHead data",
                f"SardineHead data has invalid fields:\n\n{shown}",
            )
            return
        new_hash = hashlib.sha256(data).hexdigest().upper()
        old_hash = old_name.rsplit("/", 1)[-1]
        changed = self._replace_texture_hash(head, old_hash, new_hash)
        if not changed:
            QMessageBox.warning(
                self,
                "Unreferenced texture",
                "No TextureHashes entry references this texture. "
                "The texture was not replaced.",
            )
            return
        new_name = old_name.rsplit("/", 1)[0] + "/" + new_hash
        self.texture_replacements[old_name] = (new_name, data)
        self._loading = True
        try:
            self.head_view.setPlainText(
                json.dumps(head, indent=2, ensure_ascii=False)
            )
        finally:
            self._loading = False
        self._dirty = True
        self.apply_button.setEnabled(
            self.archives[self.current_index].chunk_start >= 0
        )
        self.textures[index] = (_source, new_name, data)
        current.setText(new_hash)
        current.setToolTip(f"{_source}\n{new_name}\n{len(data):,} bytes")
        pixmap = QPixmap()
        if pixmap.loadFromData(data):
            current.setIcon(QIcon(pixmap.scaled(
                QSize(64, 64), Qt.KeepAspectRatio, Qt.SmoothTransformation
            )))
        self.texture_preview.setPixmap(pixmap.scaled(
            self.texture_preview.size(), Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        ))

    # -- apply / export ----------------------------------------------------

    def apply_changes(self):
        if not self.archives:
            return
        archive = self.archives[self.current_index]
        if archive.chunk_start < 0:
            return
        replacements: dict[str, bytes] = {}
        additions: dict[str, bytes] = {}
        removals: set[str] = set()
        head_name = next(
            (entry.name for entry in archive.entries
             if entry.name.endswith("SardineHead/modifications.json")),
            None,
        )
        tail_name = next(
            (entry.name for entry in archive.entries
             if entry.name.endswith("SardineTail/mods.json")
             or entry.name.endswith("SardineTail/modifications.json")),
            None,
        )
        for name, view, existing, default in (
            ("SardineHead", self.head_view, head_name,
             "SardineHead\\modifications.json"),
            ("SardineTail", self.tail_view, tail_name,
             "SardineTail\\mods.json"),
        ):
            text = view.toPlainText().strip()
            if not text:
                continue
            try:
                value = json.loads(text)
            except ValueError as exc:
                QMessageBox.warning(
                    self, f"Invalid {name} JSON",
                    f"Fix the {name} JSON first:\n{exc}",
                )
                return
            if not isinstance(value, dict):
                QMessageBox.warning(
                    self, f"Invalid {name} JSON",
                    f"The {name} JSON must be an object.",
                )
                return
            problems = (
                validate_sardine_head(value)
                if name == "SardineHead"
                else validate_sardine_tail(value)
            )
            if problems:
                shown = "\n".join(f"• {item}" for item in problems[:20])
                QMessageBox.warning(
                    self, f"Invalid {name} data",
                    f"{name} data has invalid fields:\n\n{shown}",
                )
                return
            payload = json.dumps(
                value, indent=2, ensure_ascii=False
            ).encode("utf-8")
            if existing:
                replacements[existing] = payload
            else:
                additions[default] = payload
        existing_names = {entry.name for entry in archive.entries}
        for old_name, (new_name, data) in self.texture_replacements.items():
            removals.add(old_name)
            if new_name not in existing_names or new_name == old_name:
                additions[new_name.replace("/", "\\")] = data
        try:
            new_zip = rebuild_zip_archive(
                archive.data, replacements, additions, removals
            )
            self.card.replace_sardine_archive(archive, new_zip)
        except (SaveError, OSError, zipfile.BadZipFile) as exc:
            QMessageBox.critical(self, "Could not update Sardine data", str(exc))
            return
        self.modified = True
        self.accept()

    def export_archive(self):
        index = self.archive_combo.currentIndex()
        if not 0 <= index < len(self.archives):
            return
        archive = self.archives[index]
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Sardine archive",
            f"{self.card.name}-sardine.zip",
            "ZIP archive (*.zip);;All files (*)",
        )
        if not path:
            return
        try:
            with open(path, "wb") as handle:
                handle.write(archive.data)
        except OSError as exc:
            QMessageBox.critical(self, "Could not export archive", str(exc))
            return
        QMessageBox.information(
            self, "Archive exported", f"Wrote {len(archive.data):,} bytes."
        )


class ClothingPickerDialog(QDialog):
    """Pick one clothing item from the game or SardineTail catalog."""

    def __init__(self, parent, title: str, items, current=None, sex=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(760, 640)
        self.all_items = list(items)
        self.sex = sex
        self.items = [None]
        self.selected = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter…")
        self.filter_edit.setClearButtonEnabled(True)
        layout.addWidget(self.filter_edit)
        self.list = QListWidget()
        self.list.setViewMode(QListView.ViewMode.IconMode)
        self.list.setIconSize(QSize(64, 64))
        self.list.setGridSize(QSize(110, 112))
        self.list.setResizeMode(QListView.ResizeMode.Adjust)
        self.list.setMovement(QListView.Movement.Static)
        self.list.setWrapping(True)
        self.list.setWordWrap(True)
        layout.addWidget(self.list, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._rebuild(current)
        self.filter_edit.textChanged.connect(self._filter)
        self.list.itemDoubleClicked.connect(lambda _item: self.accept())

    def _allowed(self, item) -> bool:
        if item is None or self.sex is None:
            return True
        if item.sex is None or item.sex == 1:
            return True
        if self.sex == 1:
            return item.sex == 3
        if self.sex == 0:
            return item.sex in (0, 2)
        return False

    def _rebuild(self, current=None):
        selected = current
        if self.list.currentItem() is not None:
            index = self.list.currentItem().data(Qt.UserRole)
            if isinstance(index, int) and 0 <= index < len(self.items):
                selected = self.items[index]
        self.items = [None] + [
            item for item in self.all_items if self._allowed(item)
        ]
        self.list.clear()
        for index, item in enumerate(self.items):
            if item is None:
                label = "(None)"
                tooltip = "No clothing item"
                pixmap = None
            else:
                label = item.name
                if item.source == "vanilla":
                    label += f" ({item.id})"
                tooltip = f"{item.source}\n{label}"
                pixmap = QPixmap()
                if item.thumbnail and not pixmap.loadFromData(item.thumbnail):
                    pixmap = QPixmap()
            entry = QListWidgetItem(label)
            entry.setToolTip(tooltip)
            entry.setData(Qt.UserRole, index)
            if pixmap is not None and not pixmap.isNull():
                entry.setIcon(QIcon(pixmap))
            self.list.addItem(entry)
        target = 0
        for index, item in enumerate(self.items):
            if item is None and selected is None:
                target = index
                break
            if item is not None and selected is not None \
                    and item.id == selected.id \
                    and item.source == selected.source \
                    and item.mod_info == selected.mod_info:
                target = index
                break
        if self.list.count():
            self.list.setCurrentRow(target)
        self._filter(self.filter_edit.text())

    def _filter(self, text: str):
        needle = text.strip().casefold()
        for index in range(self.list.count()):
            item = self.list.item(index)
            item.setHidden(bool(needle) and needle not in item.text().casefold())

    def accept(self):
        current = self.list.currentItem()
        if current is None or current.isHidden():
            return
        index = current.data(Qt.UserRole)
        if isinstance(index, int) and 0 <= index < len(self.items):
            self.selected = self.items[index]
            super().accept()


class ClothingEditorDialog(QDialog):
    """Edit the eight Coordinate clothing slots on a save actor or card."""

    SLOTS = (
        ("top", "Top", 105),
        ("bot", "Bottom", 106),
        ("bra", "Bra", 107),
        ("shorts", "Panties", 108),
        ("gloves", "Gloves", 109),
        ("panst", "Pantyhose", 110),
        ("socks", "Socks", 111),
        ("shoes", "Shoes", 112),
    )

    def __init__(self, parent, target, catalog, include_mods=True,
                 include_extra_outfits=True):
        super().__init__(parent)
        self.target = target
        self.catalog = catalog
        self.include_mods = include_mods
        self.include_extra_outfits = include_extra_outfits
        self.modified = False
        self._loading = False
        self.pending: dict[int, object] = {}
        self.setWindowTitle(f"Clothes — {target.name}")
        self.resize(860, 680)
        self.coordinates = target.human_coordinates()
        if not include_extra_outfits:
            self.coordinates = self.coordinates[:3]
        if not self.coordinates:
            QMessageBox.warning(
                self, "No Coordinate data",
                "This character has no editable Coordinate block.",
            )
            self.reject()
            return
        status = target.human_block("Status") or {}
        self.outfit_index = int(status.get("coordinateType", 0))
        if not 0 <= self.outfit_index < len(self.coordinates):
            self.outfit_index = 0
        self.parts = copy.deepcopy(
            self.coordinates[self.outfit_index].get("parts") or []
        )
        if len(self.parts) < 8:
            QMessageBox.warning(
                self, "No Coordinate data",
                "This outfit has no editable parts.",
            )
            self.reject()
            return
        self.tail_archive = next(
            (archive for archive in target.sardine_archives()
             if archive.tail_modifications is not None),
            None,
        )
        self.tail_mods = copy.deepcopy(
            (self.tail_archive.tail_modifications
             if self.tail_archive else {}) or {}
        )
        self.coordinate_key = self._guess_coordinate_key(self.outfit_index)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        note = QLabel(
            "Choose clothing parts by name and thumbnail. SardineTail items "
            "are written to the wardrobe mod data. Vanilla items remove the "
            "modded override for that slot."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        outfit_row = QHBoxLayout()
        outfit_row.addWidget(QLabel("Outfit:"))
        self.outfit_combo = QComboBox()
        for index in range(len(self.coordinates)):
            self.outfit_combo.addItem(self._outfit_name(index), index)
        self.outfit_combo.setCurrentIndex(self.outfit_index)
        self.outfit_combo.currentIndexChanged.connect(self._outfit_changed)
        outfit_row.addWidget(self.outfit_combo, 1)
        layout.addLayout(outfit_row)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(
            ["Slot", "Current", "Source", "Change"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection
        )
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.setIconSize(QSize(48, 48))
        self.table.setRowCount(len(self.SLOTS))
        self.row_widgets = {}
        for row, (slot, label, category) in enumerate(self.SLOTS):
            self.table.setRowHeight(row, 58)
            self.table.setItem(row, 0, QTableWidgetItem(label))
            current = QTableWidgetItem()
            self.table.setItem(row, 1, current)
            source = QTableWidgetItem()
            self.table.setItem(row, 2, source)
            button = QPushButton("Change…")
            button.clicked.connect(
                lambda _checked=False, index=row: self.choose(index)
            )
            self.table.setCellWidget(row, 3, button)
            self.row_widgets[row] = (current, source)
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        actions.addStretch(1)
        apply_button = QPushButton("Apply changes")
        apply_button.clicked.connect(self.apply_changes)
        actions.addWidget(apply_button)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        self._refresh_rows()

    @staticmethod
    def _outfit_name(index: int) -> str:
        names = ["Casual", "Job", "Swimsuit"]
        if index < len(names):
            return names[index]
        extra = [
            "Weekend", "Night", "Lewd", "Costume", "Sports", "Bath",
            "Camping", "Home", "Swimsuit 2", "Outfit 13", "Outfit 14",
            "Outfit 15", "Outfit 16", "Outfit 17",
        ]
        offset = index - 3
        return extra[offset] if 0 <= offset < len(extra) else f"Outfit {index}"

    def _outfit_changed(self, index: int):
        if self._loading or index == self.outfit_index or index < 0:
            return
        if self.pending:
            answer = QMessageBox.question(
                self, "Discard outfit changes",
                "Discard unsaved changes for this outfit?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._loading = True
                try:
                    self.outfit_combo.setCurrentIndex(self.outfit_index)
                finally:
                    self._loading = False
                return
        self.outfit_index = index
        self.parts = copy.deepcopy(
            self.coordinates[index].get("parts") or []
        )
        self.pending.clear()
        self.coordinate_key = self._guess_coordinate_key(index)
        self._refresh_rows()

    def _guess_coordinate_key(self, fallback) -> str:
        coordinates = self.tail_mods.get("Coordinates") or {}
        for key, entry in coordinates.items():
            clothes = (entry or {}).get("Clothes") or {}
            for index, (slot, _label, _category) in enumerate(self.SLOTS):
                part = (clothes.get(slot) or {}).get("Part")
                if not isinstance(part, dict) or index >= len(self.parts):
                    continue
                current = self.parts[index].get("id")
                if isinstance(current, int) and current >= 1000000000:
                    return str(key)
        numeric = [str(key) for key in coordinates if str(key).isdigit()]
        if numeric:
            return str(fallback if str(fallback) in numeric else numeric[0])
        names = {0: "Plain", 1: "Job", 2: "Swimsuit"}
        wanted = names.get(int(fallback or 0))
        if wanted in coordinates:
            return wanted
        return str(next(iter(coordinates), fallback or 0))

    @staticmethod
    def _as_int(value, default: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def _tail_clothes(self, create: bool = False):
        coordinates = self.tail_mods.setdefault(
            "Coordinates", {}
        ) if create else (self.tail_mods.get("Coordinates") or {})
        entry = coordinates.setdefault(
            self.coordinate_key, {}
        ) if create else (coordinates.get(self.coordinate_key) or {})
        clothes = entry.setdefault("Clothes", {}) if create else (
            entry.get("Clothes") or {}
        )
        return clothes

    def _mod_info(self, index: int):
        slot = self.SLOTS[index][0]
        clothes = self._tail_clothes()
        part = (clothes.get(slot) or {}).get("Part")
        return part if isinstance(part, dict) else None

    def _current_item(self, index: int):
        category = self.SLOTS[index][2]
        item_id = self._as_int(self.parts[index].get("id"), 0)
        if item_id >= 1000000000:
            return self.catalog.find_mod(category, self._mod_info(index))
        return self.catalog.find(category, item_id)

    def _refresh_rows(self):
        for row, (_slot, _label, category) in enumerate(self.SLOTS):
            item = self.pending.get(row, self._current_item(row))
            if item is None:
                name = "None"
                source = ""
            else:
                name = item.name
                if item.source == "vanilla":
                    name += f" ({item.id})"
                source = item.source
            current, source_item = self.row_widgets[row]
            current.setText(name)
            source_item.setText(source)
            if item is not None and item.thumbnail:
                pixmap = QPixmap()
                current.setIcon(
                    QIcon(pixmap) if pixmap.loadFromData(item.thumbnail)
                    else QIcon()
                )
            else:
                current.setIcon(QIcon())

    def choose(self, index: int):
        category = self.SLOTS[index][2]
        items = self.catalog.by_category.get(category, [])
        if not self.include_mods or self.tail_archive is None:
            items = [item for item in items if item.source == "vanilla"]
        picker = ClothingPickerDialog(
            self, f"Choose {self.SLOTS[index][1]}",
            items, self.pending.get(index, self._current_item(index)),
            self.target.sex,
        )
        if picker.exec() == QDialog.DialogCode.Accepted:
            self.pending[index] = picker.selected
            self._refresh_rows()

    def apply_changes(self):
        if not self.pending:
            self.reject()
            return
        updates = []
        tail_changed = False
        for index, item in self.pending.items():
            category = self.SLOTS[index][2]
            slot = self.SLOTS[index][0]
            current_id = self._as_int(self.parts[index].get("id"), 0)
            if item is None or item.source == "vanilla":
                new_id = item.id if item is not None else 0
                clothes = self._tail_clothes()
                slot_data = clothes.get(slot)
                if isinstance(slot_data, dict) and "Part" in slot_data:
                    slot_data.pop("Part", None)
                    slot_data.pop("Paints", None)
                    slot_data.pop("Patterns", None)
                    tail_changed = True
            else:
                if self.tail_archive is None:
                    QMessageBox.warning(
                        self, "SardineTail data missing",
                        "This character has no SardineTail archive. "
                        "Choose vanilla clothes or add a mod in game first.",
                    )
                    return
                new_id = 0
                clothes = self._tail_clothes(create=True)
                slot_data = clothes.setdefault(slot, {})
                slot_data["Part"] = dict(item.mod_info)
                slot_data.pop("Paints", None)
                slot_data.pop("Patterns", None)
                tail_changed = True
            updates.append((["parts", index, "id"], new_id))
        try:
            self.target.set_coordinate_values(self.outfit_index, updates)
            if tail_changed and self.tail_archive is not None:
                entry = next(
                    (entry.name for entry in self.tail_archive.entries
                     if entry.name.endswith("SardineTail/mods.json")
                     or entry.name.endswith("SardineTail/modifications.json")),
                    None,
                )
                if entry is not None:
                    payload = json.dumps(
                        self.tail_mods, indent=2, ensure_ascii=False
                    ).encode("utf-8")
                    new_zip = rebuild_zip_archive(
                        self.tail_archive.data, {entry: payload}
                    )
                    self.target.replace_sardine_archive(
                        self.tail_archive, new_zip
                    )
        except (SaveError, OSError, zipfile.BadZipFile) as exc:
            QMessageBox.critical(self, "Could not update clothes", str(exc))
            return
        self.modified = True
        self.accept()


# ---------------------------------------------------------------------------
# Close guard
# ---------------------------------------------------------------------------

class CloseGuard(QObject):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Close:
            if not self.controller._confirm_discard():
                event.ignore()
                return True
            if not self.controller._confirm_card_discard():
                event.ignore()
                return True
            self.controller._save_ui_state()
        return super().eventFilter(obj, event)


class DropGuard(QObject):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller

    def eventFilter(self, obj, event):
        try:
            event_type = event.type()
            if event_type in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
                if self.controller._drop_paths(event.mimeData()):
                    event.acceptProposedAction()
                    return True
            elif event_type == QEvent.Type.Drop:
                paths = self.controller._drop_paths(event.mimeData())
                if paths:
                    event.acceptProposedAction()
                    self.controller.handle_dropped_files(paths)
                    return True
        except RuntimeError:
            # Qt can still deliver events while the window is being destroyed.
            return False
        return False


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------

class SaveEditorApp:
    """Connects the widgets in svs_save_editor.ui to WorldSave."""

    def __init__(self, ui_path: Path | str, save_path: str | None = None):
        self.window = QUiLoader().load(str(ui_path))
        if self.window is None:
            raise RuntimeError(f"could not load Qt UI: {ui_path}")
        self.window.setWindowTitle(APP_TITLE)
        self.window.resize(1180, 760)

        self.save: WorldSave | None = None
        self.save_path: str | None = None
        self.modified = False
        self.row_nodes: dict[int, tuple[MsgNode, tuple, QTreeWidgetItem]] = {}
        self.subject_items: dict[int, tuple[str, int | None]] = {}
        self._quick_fields: dict[str, object] = {}
        self._quick_actor: ActorRecord | None = None
        self._current_subject: tuple[str, tuple, int | None] | None = None
        self._search_index = 0
        self._save_undo: list[bytes] = []
        self._save_redo: list[bytes] = []
        self._card_undo: list[bytes] = []
        self._card_redo: list[bytes] = []
        self._save_clean: bytes | None = None
        self._card_clean: bytes | None = None
        self.card_folder: str | None = None
        self._thumbnail_queue: list[QListWidgetItem] = []
        self._loading_card_list = False

        self.editor_settings = QSettings("SVS_SaveEditor", "SVS_SaveEditor")
        self.prefer_system_theme = _prefer_system_theme(self.editor_settings)
        self.mod_support = str(self.editor_settings.value("mod_support", "false")).lower() in (
            "1", "true", "yes", "on"
        )
        self.custom_kinds = (
            ("trait", "Trait"),
            ("preference", "H preference"),
            ("belonging", "Belonging"),
            ("job", "Job"),
            ("personality", "Personality"),
        )
        self.custom_entries: dict[str, list[dict]] = self._load_custom_entries()
        self._game_root_explicit = self._saved_game_root() is not None
        self.game_root = self._detect_game_root(None)
        self._clothing_catalog = None
        self.mod_presence = self._scan_mods()
        self.auto_entries = self._load_mod_entry_manifests()
        self.enabled_mods = self._load_mod_toggles()
        self.mod_toggles_explicit = bool(self.editor_settings.value("mod_toggles", ""))
        self.recent_files = self._load_recent_files()

        self._find_widgets()
        self._configure_trees()
        self._build_tabs()
        self._connect_signals()
        self._setup_edit_actions()
        self._setup_dirty_indicators()
        self._setup_recent_menu()
        self._restore_window_state()
        self.window.installEventFilter(CloseGuard(self))
        self.drop_guard = DropGuard(self)
        self.window.setAcceptDrops(True)
        self.window.installEventFilter(self.drop_guard)

        if save_path:
            self.open_file(save_path)
        else:
            self._set_status("Open or drag a .dat save or .png character card into the window.")
            self._restore_last_tab()

    # -- widget lookup ------------------------------------------------------

    def _find_widgets(self):
        self.open_button = self.window.findChild(QPushButton, "openButton")
        self.save_button = self.window.findChild(QPushButton, "saveButton")
        self.save_as_button = self.window.findChild(QPushButton, "saveAsButton")
        self.export_button = self.window.findChild(QPushButton, "exportButton")
        self.path_label = self.window.findChild(QLabel, "pathLabel")
        self.subjects = self.window.findChild(QTreeWidget, "subjectsTree")
        self.tree = self.window.findChild(QTreeWidget, "dataTree")
        self.search_edit = self.window.findChild(QLineEdit, "searchEdit")
        self.search_next_button = self.window.findChild(QPushButton, "searchNextButton")
        self.quick_title = self.window.findChild(QLabel, "quickTitle")
        self.quick_hint = self.window.findChild(QLabel, "quickHint")
        self.quick_scroll = self.window.findChild(QScrollArea, "quickScroll")
        self.quick_widget = self.window.findChild(QWidget, "quickWidget")
        self.detail_text = self.window.findChild(QPlainTextEdit, "detailText")
        self.edit_button = self.window.findChild(QPushButton, "editSelectedButton")
        self.main_splitter = self.window.findChild(QSplitter, "mainSplitter")
        self.status = self.window.statusBar()

        self.action_open = self.window.findChild(QObject, "actionOpen")
        self.action_save = self.window.findChild(QObject, "actionSave")
        self.action_save_as = self.window.findChild(QObject, "actionSaveAs")
        self.action_export = self.window.findChild(QObject, "actionExport")
        self.action_exit = self.window.findChild(QObject, "actionExit")
        self.action_edit = self.window.findChild(QObject, "actionEditValue")
        self.action_copy_path = self.window.findChild(QObject, "actionCopyPath")
        self.action_copy_value = self.window.findChild(QObject, "actionCopyValue")
        self.action_about = self.window.findChild(QObject, "actionAbout")

        missing = [
            name for name, obj in {
                "openButton": self.open_button,
                "saveButton": self.save_button,
                "subjectsTree": self.subjects,
                "dataTree": self.tree,
                "quickWidget": self.quick_widget,
                "detailText": self.detail_text,
            }.items() if obj is None
        ]
        if missing:
            raise RuntimeError(f"svs_save_editor.ui is missing widgets: {', '.join(missing)}")

    def _configure_trees(self):
        self.subjects.setHeaderLabels(["World / character", "Type"])
        self.subjects.setColumnWidth(0, 160)
        self.subjects.setColumnWidth(1, 75)
        self.subjects.setIndentation(14)
        self.subjects.setRootIsDecorated(True)

        self.tree.setHeaderLabels(["Key", "Value", "Type"])
        self.tree.setColumnWidth(0, 250)
        self.tree.setColumnWidth(1, 200)
        self.tree.setColumnWidth(2, 70)
        self.tree.setIndentation(14)

        self.detail_text.setMaximumHeight(170)

        # Let the data trees and the quick-edit scroll area take the spare height.
        for name, index in (("centralLayout", 1), ("leftLayout", 1),
                            ("centerLayout", 1), ("rightLayout", 2)):
            layout = self.window.findChild(QVBoxLayout, name)
            if layout is not None:
                layout.setStretch(index, 1)

        if self.main_splitter is not None:
            self.main_splitter.setStretchFactor(0, 1)
            self.main_splitter.setStretchFactor(1, 3)
            self.main_splitter.setStretchFactor(2, 1)
            self.main_splitter.setSizes([270, 600, 310])

    def _build_tabs(self):
        central_layout = self.window.centralWidget().layout()
        self.tabs = QTabWidget()
        self.tabs.tabBar().setExpanding(False)

        # World tab ---------------------------------------------------------
        self.world_tab = QWidget()
        world_layout = QVBoxLayout(self.world_tab)
        world_layout.setContentsMargins(12, 12, 12, 12)
        world_layout.setSpacing(8)
        world_form = QFormLayout()
        world_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.world_name_edit = QLineEdit()
        self.world_memo_edit = QLineEdit()
        self.world_week_spin = QSpinBox()
        self.world_week_spin.setRange(0, 999)
        self.world_day_spin = QSpinBox()
        self.world_day_spin.setRange(0, 999)
        self.world_male_label = QLabel("")
        self.world_female_label = QLabel("")
        self.world_uuid_label = QLabel("")
        self.world_uuid_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        world_form.addRow("Save Data Name", self.world_name_edit)
        world_form.addRow("Note", self.world_memo_edit)
        world_form.addRow("Week", self.world_week_spin)
        world_form.addRow("Day", self.world_day_spin)
        world_form.addRow("Males", self.world_male_label)
        world_form.addRow("Females", self.world_female_label)
        world_form.addRow("UUID", self.world_uuid_label)
        world_layout.addLayout(world_form)
        world_note = QLabel("Counts and UUID are read-only. Week/day and names are saved into the world header.")
        world_note.setWordWrap(True)
        world_layout.addWidget(world_note)
        world_buttons = QHBoxLayout()
        self.world_apply_button = QPushButton("Apply")
        self.world_save_button = QPushButton("Apply && Save")
        world_buttons.addWidget(self.world_apply_button)
        world_buttons.addWidget(self.world_save_button)
        world_buttons.addStretch(1)
        world_layout.addLayout(world_buttons)
        world_layout.addStretch(1)

        # Characters tab ----------------------------------------------------
        self.characters_tab = QWidget()
        characters_layout = QVBoxLayout(self.characters_tab)
        characters_layout.setContentsMargins(12, 12, 12, 12)
        characters_layout.setSpacing(8)
        char_top = QHBoxLayout()
        char_top.addWidget(QLabel("Character:"))
        self.char_selector = QComboBox()
        self.char_selector.setMinimumWidth(260)
        char_top.addWidget(self.char_selector)
        self.char_pc_check = QCheckBox("Player Character")
        self.char_pc_check.setToolTip(
            "Only one character can be the Player Character."
        )
        self.char_pc_check.setEnabled(False)
        char_top.addWidget(self.char_pc_check)
        self.char_favor_button = QPushButton("Favour points…")
        char_top.addWidget(self.char_favor_button)
        self.char_clothes_button = QPushButton("Clothes…")
        char_top.addWidget(self.char_clothes_button)
        self.char_refresh_button = QPushButton("Refresh")
        char_top.addWidget(self.char_refresh_button)
        char_top.addStretch(1)
        characters_layout.addLayout(char_top)
        char_tools = QHBoxLayout()
        self.delete_char_button = QPushButton("Delete")
        self.move_up_button = QPushButton("Move up")
        self.move_down_button = QPushButton("Move down")
        for button in (self.delete_char_button, self.move_up_button,
                       self.move_down_button):
            button.setEnabled(False)
            char_tools.addWidget(button)
        char_tools.addStretch(1)
        characters_layout.addLayout(char_tools)
        self.char_filter = QLineEdit()
        self.char_filter.setPlaceholderText("Filter character fields…")
        self.char_filter.setClearButtonEnabled(True)
        characters_layout.addWidget(self.char_filter)

        self.char_scroll = QScrollArea()
        self.char_scroll.setWidgetResizable(True)
        self.char_form = QWidget()
        self.char_form_layout = QVBoxLayout(self.char_form)
        self.char_form_layout.setAlignment(Qt.AlignTop)
        self.char_form_layout.setContentsMargins(0, 0, 0, 0)
        self.char_form_layout.setSpacing(8)
        self.char_scroll.setWidget(self.char_form)
        self.char_preview = QLabel("No preview")
        self.char_preview.setFixedSize(110, 154)
        self.char_preview.setAlignment(Qt.AlignCenter)
        self.char_preview.setFrameShape(QFrame.StyledPanel)
        char_content = QHBoxLayout()
        char_content.addWidget(self.char_scroll, 1)
        char_preview_box = QVBoxLayout()
        self.char_view_button = QPushButton("View image")
        self.char_view_button.clicked.connect(
            lambda: self.show_preview_image(self.char_preview, "Character image")
        )
        char_preview_box.addWidget(self.char_preview)
        char_preview_box.addWidget(self.char_view_button)
        char_preview_box.addStretch(1)
        char_content.addLayout(char_preview_box, 0)
        characters_layout.addLayout(char_content, 1)
        self.char_fields: dict[str, QWidget] = {}
        self._char_actor_index: int | None = None

        # Character cards tab -----------------------------------------------
        self.cards_tab = QWidget()
        cards_layout = QVBoxLayout(self.cards_tab)
        cards_layout.setContentsMargins(12, 12, 12, 12)
        cards_layout.setSpacing(8)
        card_top = QHBoxLayout()
        self.open_card_button = QPushButton("Open card…")
        card_top.addWidget(self.open_card_button)
        self.browse_cards_button = QPushButton("Browse folder…")
        card_top.addWidget(self.browse_cards_button)
        self.save_card_button = QPushButton("Save card")
        self.save_card_button.setEnabled(False)
        card_top.addWidget(self.save_card_button)
        self.save_card_as_button = QPushButton("Save card as…")
        self.save_card_as_button.setEnabled(False)
        card_top.addWidget(self.save_card_as_button)
        card_top.addStretch(1)
        cards_layout.addLayout(card_top)
        self.card_path_label = QLabel("No card loaded")
        self.card_path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.card_path_label.setWordWrap(True)
        cards_layout.addWidget(self.card_path_label)
        card_tools = QHBoxLayout()
        self.export_card_button = QPushButton("Export parameters…")
        self.export_card_button.setEnabled(False)
        card_tools.addWidget(self.export_card_button)
        self.import_card_button = QPushButton("Import parameters…")
        self.import_card_button.setEnabled(False)
        card_tools.addWidget(self.import_card_button)
        self.copy_card_button = QPushButton("Copy from card…")
        self.copy_card_button.setEnabled(False)
        card_tools.addWidget(self.copy_card_button)
        self.restore_card_button = QPushButton("Restore backup…")
        self.restore_card_button.setEnabled(False)
        card_tools.addWidget(self.restore_card_button)
        self.sardine_card_button = QPushButton("Sardine data…")
        self.sardine_card_button.setEnabled(False)
        card_tools.addWidget(self.sardine_card_button)
        self.clothes_card_button = QPushButton("Clothes…")
        self.clothes_card_button.setEnabled(False)
        card_tools.addWidget(self.clothes_card_button)
        card_tools.addStretch(1)
        cards_layout.addLayout(card_tools)
        self.card_filter = QLineEdit()
        self.card_filter.setPlaceholderText("Filter card fields…")
        self.card_filter.setClearButtonEnabled(True)
        cards_layout.addWidget(self.card_filter)
        card_note = QLabel(
            "Standalone character card editor."
        )
        card_note.setWordWrap(True)
        cards_layout.addWidget(card_note)

        self.card: CharacterCard | None = None
        self.card_fields: dict[str, QWidget] = {}
        self._card_sex_value = 0
        self.card_scroll = QScrollArea()
        self.card_scroll.setWidgetResizable(True)
        self.card_form = QWidget()
        self.card_form_layout = QVBoxLayout(self.card_form)
        self.card_form_layout.setAlignment(Qt.AlignTop)
        self.card_form_layout.setContentsMargins(0, 0, 0, 0)
        self.card_form_layout.setSpacing(8)
        self.card_scroll.setWidget(self.card_form)
        self.card_preview = QLabel("No preview")
        self.card_preview.setFixedSize(110, 154)
        self.card_preview.setAlignment(Qt.AlignCenter)
        self.card_preview.setFrameShape(QFrame.StyledPanel)
        card_content = QHBoxLayout()
        browser_widget = QWidget()
        browser_widget.setMinimumWidth(260)
        browser_widget.setMaximumWidth(360)
        browser_layout = QVBoxLayout(browser_widget)
        browser_layout.setContentsMargins(0, 0, 0, 0)
        browser_layout.setSpacing(4)
        browser_layout.addWidget(QLabel("Cards"))
        self.card_list_tabs = QTabWidget()
        self.card_list_tabs.tabBar().setExpanding(False)
        self.card_lists: dict[int, QListWidget] = {}
        for sex, label in ((1, "Females"), (0, "Males")):
            card_list = QListWidget()
            card_list.setViewMode(QListView.ViewMode.IconMode)
            card_list.setIconSize(QSize(64, 89))
            card_list.setGridSize(QSize(100, 118))
            card_list.setResizeMode(QListView.ResizeMode.Adjust)
            card_list.setMovement(QListView.Movement.Static)
            card_list.setWrapping(True)
            card_list.setWordWrap(True)
            card_list.setAlternatingRowColors(False)
            card_list.currentItemChanged.connect(self._card_list_selected)
            self.card_lists[sex] = card_list
            self.card_list_tabs.addTab(card_list, label)
        self.card_female_list = self.card_lists[1]
        self.card_male_list = self.card_lists[0]
        browser_layout.addWidget(self.card_list_tabs, 1)
        card_content.addWidget(browser_widget, 0)
        card_content.addWidget(self.card_scroll, 1)
        card_preview_box = QVBoxLayout()
        self.card_view_button = QPushButton("View image")
        self.card_view_button.clicked.connect(
            lambda: self.show_preview_image(self.card_preview, "Card image")
        )
        card_preview_box.addWidget(self.card_preview)
        card_preview_box.addWidget(self.card_view_button)
        card_preview_box.addStretch(1)
        card_content.addLayout(card_preview_box, 0)
        cards_layout.addLayout(card_content, 1)
        self._clear_card_form()

        # Favour tab --------------------------------------------------------
        self.favour_tab = QWidget()
        favour_layout = QVBoxLayout(self.favour_tab)
        favour_layout.setContentsMargins(0, 0, 0, 0)
        self.favor_editor = FavorabilityEditor(
            self.favour_tab, self, show_source_selector=True
        )
        favour_layout.addWidget(self.favor_editor)

        # Advanced tab ------------------------------------------------------
        self.advanced_tab = QWidget()
        advanced_layout = QVBoxLayout(self.advanced_tab)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.removeWidget(self.main_splitter)
        self.main_splitter.setParent(self.advanced_tab)
        advanced_layout.addWidget(self.main_splitter)

        # Editor settings tab -------------------------------------------------
        self.settings_tab = QWidget()
        settings_layout = QVBoxLayout(self.settings_tab)
        settings_layout.setContentsMargins(12, 12, 12, 12)
        settings_layout.setSpacing(8)
        if sys.platform == "win32":
            appearance_group = QGroupBox("Appearance")
            appearance_layout = QVBoxLayout(appearance_group)
            self.prefer_system_theme_check = QCheckBox(
                "Prefer system color theme"
            )
            self.prefer_system_theme_check.setChecked(self.prefer_system_theme)
            self.prefer_system_theme_check.setToolTip(
                "Follow the Windows light or dark setting.  Turn off to always "
                "use the light theme."
            )
            appearance_layout.addWidget(self.prefer_system_theme_check)
            settings_layout.addWidget(appearance_group)
        game_group = QGroupBox("Game folder")
        game_layout = QVBoxLayout(game_group)
        game_row = QHBoxLayout()
        self.game_path_edit = QLineEdit()
        self.game_path_edit.setReadOnly(True)
        self.game_path_edit.setPlaceholderText("Not detected")
        game_row.addWidget(self.game_path_edit, 1)
        self.game_path_browse_button = QPushButton("Choose game folder…")
        game_row.addWidget(self.game_path_browse_button)
        self.game_path_auto_button = QPushButton("Auto-detect")
        game_row.addWidget(self.game_path_auto_button)
        game_layout.addLayout(game_row)
        game_hint = QLabel(
            "Used for save and card folders, mod detection and default file "
            "dialogs.  The chosen path is remembered for future sessions."
        )
        game_hint.setWordWrap(True)
        game_layout.addWidget(game_hint)
        settings_layout.addWidget(game_group)
        self._update_game_path_display()
        warning = QLabel(
            "Warning: don't enable mod support for entries you don't have "
            "installed! IDs from absent mods can be misleading or invalid."
        )
        warning.setWordWrap(True)
        warn_font = warning.font()
        warn_font.setBold(True)
        warning.setFont(warn_font)
        settings_layout.addWidget(warning)
        self.mod_support_check = QCheckBox(
            "Enable modded entries (jobs, personalities, traits, H preferences, belongings)"
        )
        self.mod_support_check.setChecked(self.mod_support)
        settings_layout.addWidget(self.mod_support_check)
        mod_group = QGroupBox("Modded entry packs")
        mod_layout = QVBoxLayout(mod_group)
        self.mod_checks: dict[str, QCheckBox] = {}
        for key in MOD_KEYS:
            check = QCheckBox()
            self.mod_checks[key] = check
            check.toggled.connect(
                lambda checked, mod_key=key: self._toggle_mod_entry(mod_key, checked)
            )
            mod_layout.addWidget(check)
        mod_note = QLabel("Detected mods are marked automatically.")
        mod_note.setWordWrap(True)
        mod_layout.addWidget(mod_note)
        settings_layout.addWidget(mod_group)

        custom_group = QGroupBox("Custom modded entries")
        custom_layout = QVBoxLayout(custom_group)
        custom_note = QLabel(
            "Add entries here for mods that add jobs, personalities, traits, "
            "H preferences or belongings. Only add entries for mods you "
            "actually have installed. These entries are saved locally and "
            "are shown only while mod support is enabled."
        )
        custom_note.setWordWrap(True)
        custom_layout.addWidget(custom_note)

        add_row = QHBoxLayout()
        self.custom_type = QComboBox()
        for kind, label in self.custom_kinds:
            self.custom_type.addItem(label, kind)
        add_row.addWidget(self.custom_type)
        self.custom_id = QSpinBox()
        self.custom_id.setRange(0, 999999)
        self.custom_id.setPrefix("ID ")
        add_row.addWidget(self.custom_id)
        self.custom_name = QLineEdit()
        self.custom_name.setPlaceholderText("Name")
        add_row.addWidget(self.custom_name, 1)
        self.custom_source = QLineEdit()
        self.custom_source.setPlaceholderText("Mod / source")
        add_row.addWidget(self.custom_source)
        self.add_custom_button = QPushButton("Add / update")
        add_row.addWidget(self.add_custom_button)
        self.remove_custom_button = QPushButton("Remove selected")
        add_row.addWidget(self.remove_custom_button)
        custom_layout.addLayout(add_row)
        io_row = QHBoxLayout()
        self.export_entries_button = QPushButton("Export entries…")
        self.import_entries_button = QPushButton("Import entries…")
        io_row.addWidget(self.export_entries_button)
        io_row.addWidget(self.import_entries_button)
        io_row.addStretch(1)
        custom_layout.addLayout(io_row)

        self.custom_table = QTableWidget()
        self.custom_table.setColumnCount(4)
        self.custom_table.setHorizontalHeaderLabels(["Type", "ID", "Name", "Source"])
        self.custom_table.verticalHeader().setVisible(False)
        self.custom_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.custom_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.custom_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.custom_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        custom_layout.addWidget(self.custom_table, 1)
        settings_layout.addWidget(custom_group, 1)
        self._refresh_custom_table()
        self._refresh_mod_labels()
        self._refresh_mod_check_states()

        self.tabs.addTab(self.world_tab, "World")
        self.tabs.addTab(self.characters_tab, "Characters")
        self.tabs.addTab(self.cards_tab, "Character Cards")
        self.tabs.addTab(self.favour_tab, "Favour")
        self.tabs.addTab(self.advanced_tab, "Advanced")
        self.tabs.addTab(self.settings_tab, "Editor Settings")
        central_layout.addWidget(self.tabs)
        central_layout.setStretch(1, 1)
        self.tabs.setCurrentWidget(self.world_tab)

    # -- tab forms ----------------------------------------------------------

    def _clear_character_form(self):
        _clear_layout(self.char_form_layout)
        self.char_form.setMinimumHeight(0)
        self.char_fields.clear()
        self._char_actor_index = None
        self.char_pc_check.setEnabled(False)
        self.char_view_button.setEnabled(False)
        for button in (self.delete_char_button, self.move_up_button,
                       self.move_down_button):
            button.setEnabled(False)

    def _clear_card_form(self):
        _clear_layout(self.card_form_layout)
        self.card_form.setMinimumHeight(0)
        self.card_fields.clear()
        if self.card is None:
            self.card_preview.clear()
            self.card_preview.setText("No preview")
            self.save_card_button.setEnabled(False)
            self.save_card_as_button.setEnabled(False)
            self.export_card_button.setEnabled(False)
            self.import_card_button.setEnabled(False)
            self.copy_card_button.setEnabled(False)
            self.restore_card_button.setEnabled(False)
            self.sardine_card_button.setEnabled(False)
            self.clothes_card_button.setEnabled(False)
            self.card_view_button.setEnabled(False)
            placeholder = QLabel(
                "Open or drag a character card to edit its parameters. "
                "The card image, body, clothes and other visual data "
                "are unchanged."
            )
            placeholder.setWordWrap(True)
            self.card_form_layout.addWidget(placeholder)
            self.card_form_layout.addStretch(1)

    @staticmethod
    def _group_in(layout: QVBoxLayout, title: str) -> QFormLayout:
        box = QGroupBox(title)
        form = QFormLayout(box)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.addWidget(box)
        return form

    def _group(self, title: str) -> QFormLayout:
        return self._group_in(self.char_form_layout, title)

    def _card_group(self, title: str) -> QFormLayout:
        return self._group_in(self.card_form_layout, title)

    def _spin(self, minimum: int, maximum: int, value: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setValue(int(value))
        return spin

    def _combo(self, pairs: Sequence[tuple[int, str]], value: int) -> QComboBox:
        combo = QComboBox()
        found = False
        for item_value, label in pairs:
            combo.addItem(f"{label} ({item_value})", item_value)
            if item_value == value:
                found = True
        if not found:
            combo.addItem(f"Unknown ({value})", value)
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)
        return combo

    @staticmethod
    def _names_for(choices: Sequence[tuple[int, str]], values: Sequence[int]) -> str:
        mapping = dict(choices)
        names = [
            f"{mapping.get(int(value), 'Unknown')} ({int(value)})"
            for value in values if int(value) >= 0
        ]
        return ", ".join(names) if names else "None"

    def refresh_world_tab(self):
        if not self.save:
            return
        world = self.save.world
        data_count = world.get("dataCount") or {}
        self.world_name_edit.setText(str(world.get("WorldName", "")))
        self.world_memo_edit.setText(str(world.get("Memo", "")))
        self.world_week_spin.setValue(int(data_count.get("Week", 0)))
        self.world_day_spin.setValue(int(data_count.get("Day", 0)))
        self.world_male_label.setText(str(world.get("MaleCount", "")))
        self.world_female_label.setText(str(world.get("FemaleCount", "")))
        self.world_uuid_label.setText(str(world.get("UUID", "")))

    def _apply_world_tab(self, save_after: bool):
        if not self.save:
            return
        self._push_save_undo()
        try:
            self.save.set(("world", "WorldName"), self.world_name_edit.text())
            self.save.set(("world", "Memo"), self.world_memo_edit.text())
            self.save.set(("world", "dataCount", "Week"), self.world_week_spin.value())
            self.save.set(("world", "dataCount", "Day"), self.world_day_spin.value())
        except SaveError as exc:
            QMessageBox.warning(self.window, "Invalid world data", str(exc))
            return
        self._mark_save_modified()
        self._refresh_subjects()
        self._show_subject("world", ("world",))
        self.refresh_world_tab()
        self._set_status("World information updated.")
        if save_after:
            self.save_file()

    def refresh_character_selector(self, select_index: int | None = None,
                                  rebuild: bool = True):
        if not self.save:
            return
        if select_index is None:
            if self._char_actor_index is not None:
                select_index = self._char_actor_index
            elif self.save.pc_indices:
                select_index = self.save.pc_indices[0]
            elif self.save.actors:
                select_index = 0
        self._populate_character_selector(self.char_selector, select_index)
        if select_index is not None and rebuild:
            self._rebuild_character_tab(select_index)

    def _populate_character_selector(self, selector: QComboBox,
                                     select_index: int | None):
        selector.blockSignals(True)
        selector.clear()
        for actor in self.save.actors:
            label = ("★ PC  " if actor.is_pc else "") + actor.name
            selector.addItem(label, actor.index)
        index = selector.findData(select_index)
        if index >= 0:
            selector.setCurrentIndex(index)
        selector.blockSignals(False)

    def _character_selected(self, _index: int):
        value = self.char_selector.currentData()
        if isinstance(value, int):
            self.refresh_character_selector(value)

    def _rebuild_card_tab(self, card: CharacterCard):
        self.card = card
        self._clear_card_form()
        self._set_preview(self.card_preview, card, card.path)
        card_pixmap = self.card_preview.pixmap()
        self.card_view_button.setEnabled(
            card_pixmap is not None and not card_pixmap.isNull()
        )
        self.card_path_label.setText(card.path)
        self.save_card_button.setEnabled(True)
        self.save_card_as_button.setEnabled(True)
        self.export_card_button.setEnabled(True)
        self.import_card_button.setEnabled(True)
        self.copy_card_button.setEnabled(True)
        self.sardine_card_button.setEnabled(True)
        self.clothes_card_button.setEnabled(True)
        human = card.human_parameter
        game = card.human_game_parameter
        custom = card.human_block("Custom") or {}
        traits = (game.get("individuality") or {}).get("answer") or []
        trait0 = int(traits[0]) if len(traits) > 0 and isinstance(traits[0], int) else -1
        trait1 = int(traits[1]) if len(traits) > 1 and isinstance(traits[1], int) else -1
        h_prefs = card.h_preferences
        belongings = card.belongings
        trait_choices = self._choices_for("trait", TRAITS)
        pref_choices = self._choices_for("preference", PREFERENCE_H)
        belong_choices = self._choices_for("belonging", BELONGINGS)

        profile = self._card_group("Profile")
        self.card_fields["first"] = QLineEdit(str(human.get("firstname", "")))
        self.card_fields["last"] = QLineEdit(str(human.get("lastname", "")))
        profile.addRow("First", self.card_fields["first"])
        profile.addRow("Last", self.card_fields["last"])
        sex_value = int(human.get("sex", 0))
        self._card_sex_value = sex_value
        sex_label = QLabel(
            "Male (0)" if sex_value == 0
            else "Female (1)" if sex_value == 1
            else f"Unknown ({sex_value})"
        )
        self.card_fields["sex"] = sex_label
        profile.addRow("Gender", sex_label)
        self.card_fields["personality"] = self._combo(
            self._choices_for("personality", PERSONALITIES),
            int(human.get("personality", 0)),
        )
        profile.addRow("Personality", self.card_fields["personality"])
        self._attach_entry_sources(self.card_fields["personality"], "personality")
        self.card_fields["Job"] = self._combo(
            self._choices_for("job", JOBS), int(game.get("job", 0))
        )
        self.card_fields["Job"].setEnabled(bool(game))
        profile.addRow("Job", self.card_fields["Job"])
        self._attach_entry_sources(self.card_fields["Job"], "job")
        self.card_fields["blood"] = self._spin(0, 3, int(human.get("bloodType", 0)))
        profile.addRow("Blood Type", self.card_fields["blood"])
        birth_month = self._spin(1, 12, int(human.get("birthMonth", 1)))
        birth_day = self._spin(1, 31, int(human.get("birthDay", 1)))
        self.card_fields["birth_month"] = birth_month
        self.card_fields["birth_day"] = birth_day

        def sync_day_limit():
            # No year is stored, so allow leap days in February.
            max_day = calendar.monthrange(2000, birth_month.value())[1]
            birth_day.setMaximum(max_day)
            if birth_day.value() > max_day:
                birth_day.setValue(max_day)

        birth_month.valueChanged.connect(lambda _value: sync_day_limit())
        sync_day_limit()
        profile.addRow("Birthday month", birth_month)
        profile.addRow("Birthday day", birth_day)
        voice = QDoubleSpinBox()
        voice.setRange(0.0, 2.0)
        voice.setSingleStep(0.05)
        voice.setDecimals(2)
        voice.setValue(float(human.get("voiceRate", 1.0)))
        self.card_fields["voice"] = voice
        profile.addRow("Voice Pitch", voice)
        self.card_fields["sexual_target"] = self._combo(
            SEXUAL_TARGETS, int(game.get("sexualTarget", 0))
        )
        self.card_fields["sexual_target"].setEnabled(bool(game))
        profile.addRow("Orientation", self.card_fields["sexual_target"])

        trait_form = self._card_group("Traits")
        self.card_fields["trait0"] = self._combo(trait_choices, trait0)
        self.card_fields["trait1"] = self._combo(trait_choices, trait1)
        self.card_fields["trait0"].setEnabled(bool(game))
        self.card_fields["trait1"].setEnabled(bool(game))
        self._attach_entry_sources(self.card_fields["trait0"], "trait")
        self._attach_entry_sources(self.card_fields["trait1"], "trait")
        trait_form.addRow("Trait 1", self.card_fields["trait0"])
        trait_form.addRow("Trait 2", self.card_fields["trait1"])
        all_traits = QPushButton("Edit all traits…")
        all_traits.clicked.connect(lambda: self.edit_all_traits(card))
        trait_form.addRow("", all_traits)

        pref_form = self._card_group("H Preferences")
        for index in range(min(2, len(h_prefs))):
            combo = self._combo(pref_choices, h_prefs[index])
            combo.setEnabled(bool(h_prefs))
            self._attach_entry_sources(combo, "preference")
            self.card_fields[f"hpref{index}"] = combo
            pref_form.addRow(f"H Preference {index + 1}", combo)
        if len(h_prefs) > 2:
            extras = QLabel(self._names_for(pref_choices, h_prefs[2:]))
            extras.setWordWrap(True)
            pref_form.addRow("Other preferences", extras)
        pref_button = QPushButton("Edit all H preferences…")
        pref_button.clicked.connect(lambda: self.edit_all_h_preferences(card))
        pref_button.setEnabled(bool(h_prefs))
        pref_form.addRow("", pref_button)

        item_form = self._card_group("Items")
        for index in range(min(2, len(belongings))):
            combo = self._combo(belong_choices, belongings[index])
            combo.setEnabled(bool(belongings))
            self._attach_entry_sources(combo, "belonging")
            self.card_fields[f"item{index}"] = combo
            item_form.addRow(f"Item {index + 1}", combo)
        if len(belongings) > 2:
            extras = QLabel(self._names_for(belong_choices, belongings[2:]))
            extras.setWordWrap(True)
            item_form.addRow("Other slots", extras)
        item_button = QPushButton("Edit belongings…")
        item_button.clicked.connect(lambda: self.edit_all_belongings(card))
        item_button.setEnabled(bool(belongings))
        item_form.addRow("", item_button)

        abilities = self._card_group("Abilities")
        for key, label, choices in (
            ("lvChastity", "Virtue", ABILITY_LEVELS),
            ("lvSociability", "Sociability", ABILITY_LEVELS),
            ("lvDefeat", "Fight Style", FIGHT_STYLES),
            ("lvTalk", "Speech", ABILITY_LEVELS),
            ("lvLiving", "Lifestyle", ABILITY_LEVELS),
            ("lvStudy", "Academics", ABILITY_LEVELS),
            ("lvPhysical", "Strength", ABILITY_LEVELS),
        ):
            field = self._combo(choices, int(game.get(key, 0)))
            field.setEnabled(bool(game))
            self.card_fields[f"card.{key}"] = field
            abilities.addRow(label, field)

        other = self._card_group("Other Settings")
        virgin_box = QCheckBox("Virgin")
        virgin_box.setChecked(bool(game.get("isVirgin", False)))
        virgin_box.setEnabled(bool(game))
        self.card_fields["isVirgin"] = virgin_box
        other.addRow("", virgin_box)
        futanari_box = QCheckBox("Futanari")
        futanari_box.setChecked(bool(human.get("isFutanari", False)))
        self.card_fields["futanari"] = futanari_box
        other.addRow("", futanari_box)
        if sex_value == 0:
            futanari_box.hide()
        male_virgin_box = QCheckBox("Male Virgin")
        male_virgin_box.setChecked(bool(game.get("isMaleVirgin", False)))
        male_virgin_box.setToolTip(
            "Available for male and futanari characters."
        )
        self.card_fields["isMaleVirgin"] = male_virgin_box
        other.addRow("", male_virgin_box)
        fangs_box = QCheckBox("Fangs")
        fangs_box.setChecked(bool(custom.get("doubleTooth", False)))
        fangs_box.setEnabled(bool(custom))
        self.card_fields["fangs"] = fangs_box
        other.addRow("", fangs_box)

        def sync_male_virgin():
            is_male = self._card_sex_value == 0
            is_futa = futanari_box.isChecked()
            male_virgin_box.setEnabled(bool(game) and (is_male or is_futa))

        futanari_box.toggled.connect(lambda _checked: sync_male_virgin())
        sync_male_virgin()

        card_buttons = QHBoxLayout()
        card_apply_button = QPushButton("Apply")
        card_apply_button.clicked.connect(lambda: self._apply_card_tab(False))
        card_apply_save = QPushButton("Apply && Save")
        card_apply_save.clicked.connect(lambda: self._apply_card_tab(True))
        card_buttons.addWidget(card_apply_button)
        card_buttons.addWidget(card_apply_save)
        card_buttons.addStretch(1)
        self.card_form_layout.addLayout(card_buttons)
        self.card_form_layout.addStretch(1)
        self._filter_form(self.card_form_layout, self.card_filter.text())
        if self._card_sex_value == 0 and "futanari" in self.card_fields:
            self.card_fields["futanari"].setVisible(False)
        self._fit_card_form()
        self._update_dirty_indicators()


    def _rebuild_character_tab(self, actor_index: int):
        if not self.save:
            return
        self._clear_character_form()
        actor = self.save.actor(actor_index)
        self._char_actor_index = actor_index
        self._set_preview(self.char_preview, actor)
        self.char_pc_check.blockSignals(True)
        self.char_pc_check.setChecked(actor.is_pc)
        self.char_pc_check.blockSignals(False)
        self.char_pc_check.setEnabled(True)
        self.delete_char_button.setEnabled(len(self.save.actors) > 1)
        self.move_up_button.setEnabled(actor_index > 0)
        self.move_down_button.setEnabled(
            actor_index < len(self.save.actors) - 1
        )
        char_pixmap = self.char_preview.pixmap()
        self.char_view_button.setEnabled(
            char_pixmap is not None and not char_pixmap.isNull()
        )
        cgp = actor.charas_game_param
        params = (cgp.get("baseParameter") or {}).get("SaveParam") or {}
        counts = (cgp.get("memory") or {}).get("countParam") or {}

        stats = self._group("Base Parameters")
        for key, label in (
            ("Stamina", "Strength"), ("Conversation", "Speech"),
            ("Study", "Academics"), ("Living", "Lifestyle"), ("JobPoint", "Job Points"),
        ):
            field = self._spin(0, 99999, int(params.get(key, 0)))
            self.char_fields[f"base.{key}"] = field
            stats.addRow(label, field)
        for key, label in (
            ("StaminaLV", "Strength LV"), ("ConversationLV", "Speech LV"),
            ("StudyLV", "Academics LV"), ("LivingLV", "Lifestyle LV"),
            ("JobPointLV", "Job Points LV"),
        ):
            field = self._spin(0, 99, int(params.get(key, 0)))
            self.char_fields[f"base.{key}"] = field
            stats.addRow(label, field)

        info = self._group("Character")
        game = actor.human_game_parameter
        job = self._combo(
            self._choices_for("job", JOBS), int(game.get("job", 0))
        )
        job.setEnabled(bool(actor.human_block("GameParameter_SV")))
        self.char_fields["job"] = job
        info.addRow("Job", job)
        fangs = QCheckBox("Fangs")
        custom = actor.human_block("Custom") or {}
        fangs.setChecked(bool(custom.get("doubleTooth", False)))
        self.char_fields["fangs"] = fangs
        info.addRow("", fangs)

        memory = self._group("Record")
        for key, label in RECORD_FIELDS:
            field = self._spin(0, 999999, int(counts.get(key, 0)))
            self.char_fields[f"mem.{key}"] = field
            memory.addRow(label, field)
        record_button = QPushButton("Edit records…")
        record_button.clicked.connect(lambda: self.edit_records(actor_index))
        memory.addRow("", record_button)

        blackmail = self._group("Blackmail")
        active_weaks = self._blackmail_list(actor, "activeWeaks")
        passive_weaks = self._blackmail_list(actor, "passiveWeaks")
        active_label = QLabel(self._actor_list_text(active_weaks))
        active_label.setWordWrap(True)
        passive_label = QLabel(self._actor_list_text(passive_weaks))
        passive_label.setWordWrap(True)
        self.char_fields["blackmail.active"] = active_label
        self.char_fields["blackmail.passive"] = passive_label
        blackmail.addRow("Blackmails", active_label)
        blackmail.addRow("Blackmailed by", passive_label)
        blackmail_button = QPushButton("Edit blackmail…")
        blackmail_button.clicked.connect(
            lambda: self.edit_blackmail(actor_index)
        )
        blackmail.addRow("", blackmail_button)

        runtime = self._group("Internal Values")
        hplay = self._spin(-1, 999999, int(cgp.get("HPlayJudge", -1)))
        self.char_fields["HPlayJudge"] = hplay
        runtime.addRow("H Play Judge (internal)", hplay)
        mast = self._spin(-1, 999999, int(cgp.get("MasturbatingMap", -1)))
        self.char_fields["MasturbatingMap"] = mast
        runtime.addRow("Masturbation Map (internal)", mast)

        flags = self._group("Virginity")
        for key, label in (
            ("isVirgin", "Virgin"), ("isMaleVirgin", "Male Virgin"),
            ("isAnalVirgin", "Anal Virgin"), ("isMaleAnalVirgin", "Male Anal Virgin"),
        ):
            box = QCheckBox(label)
            box.setChecked(bool(cgp.get(key, False)))
            self.char_fields[key] = box
            flags.addRow("", box)

        buttons = QHBoxLayout()
        apply_button = QPushButton("Apply")
        apply_button.clicked.connect(lambda: self._apply_character_tab(False))
        apply_save = QPushButton("Apply && Save")
        apply_save.clicked.connect(lambda: self._apply_character_tab(True))
        max_button = QPushButton("Max stats")
        max_button.clicked.connect(self._max_character_tab_stats)
        max_all_button = QPushButton("Max all stats")
        max_all_button.clicked.connect(self._max_all_character_stats)
        favor_button = QPushButton("Favour points…")
        favor_button.clicked.connect(lambda: self.open_favor_tab(actor_index))
        buttons.addWidget(apply_button)
        buttons.addWidget(apply_save)
        buttons.addWidget(max_button)
        buttons.addWidget(max_all_button)
        buttons.addWidget(favor_button)
        buttons.addStretch(1)
        self.char_form_layout.addLayout(buttons)
        self.char_form_layout.addStretch(1)
        self._filter_form(self.char_form_layout, self.char_filter.text())
        self._fit_character_form()

    def show_preview_image(self, label: QLabel, title: str):
        card = None
        if label is self.char_preview and self.save is not None:
            if self._char_actor_index is not None:
                card = self.save.actor(self._char_actor_index)
        elif label is self.card_preview:
            card = self.card
        if card is None:
            return
        pixmap = QPixmap()
        data = (card.human_game_parameter or {}).get("imageData")
        if isinstance(data, (bytes, bytearray)):
            pixmap.loadFromData(bytes(data))
        if pixmap.isNull() and isinstance(card, CharacterCard):
            pixmap = QPixmap(card.path)
        if pixmap.isNull():
            return
        dialog = ImageViewDialog(self.window, title, pixmap)
        dialog.exec()

    @staticmethod
    def _filter_form(layout: QVBoxLayout, text: str):
        needle = text.strip().casefold()
        for index in range(layout.count()):
            item = layout.itemAt(index)
            box = item.widget() if item is not None else None
            if not isinstance(box, QGroupBox):
                continue
            form = box.layout()
            if not isinstance(form, QFormLayout):
                continue
            group_match = bool(needle) and needle in box.title().casefold()
            visible = False
            for row in range(form.rowCount()):
                label_item = form.itemAt(row, QFormLayout.LabelRole)
                field_item = form.itemAt(row, QFormLayout.FieldRole)
                label_widget = label_item.widget() if label_item else None
                field_widget = field_item.widget() if field_item else None
                label_text = (
                    label_widget.text()
                    if isinstance(label_widget, QLabel) else ""
                )
                match = not needle or group_match or needle in label_text.casefold()
                if label_widget is not None:
                    label_widget.setVisible(match)
                if field_widget is not None:
                    field_widget.setVisible(match)
                visible = visible or match
            box.setVisible(visible)

    def _apply_character_filter(self, text: str):
        self._filter_form(self.char_form_layout, text)
        self._fit_form(self.char_form, self.char_form_layout)

    def _apply_card_filter(self, text: str):
        self._filter_form(self.card_form_layout, text)
        if self._card_sex_value == 0 and "futanari" in self.card_fields:
            self.card_fields["futanari"].setVisible(False)
        self._fit_form(self.card_form, self.card_form_layout)

    @staticmethod
    def _set_preview(label: QLabel, card, path: str | None = None):
        pixmap = QPixmap()
        data = (card.human_game_parameter or {}).get("imageData")
        if isinstance(data, (bytes, bytearray)):
            pixmap.loadFromData(bytes(data))
        if pixmap.isNull() and path:
            pixmap = QPixmap(path)
        if pixmap.isNull():
            label.clear()
            label.setText("No preview")
            return
        label.setText("")
        label.setPixmap(
            pixmap.scaled(label.size(), Qt.KeepAspectRatio,
                          Qt.SmoothTransformation)
        )

    def _fit_character_form(self):
        self._fit_form(self.char_form, self.char_form_layout)
        self._fit_form(self.card_form, self.card_form_layout)
        QTimer.singleShot(0, self._fit_character_form_later)

    def _fit_character_form_later(self):
        self._fit_form(self.char_form, self.char_form_layout)
        self._fit_form(self.card_form, self.card_form_layout)

    def _fit_card_form(self):
        self._fit_form(self.card_form, self.card_form_layout)
        QTimer.singleShot(0, lambda: self._fit_form(self.card_form,
                                                     self.card_form_layout))

    @staticmethod
    def _fit_form(widget: QWidget, layout: QVBoxLayout):
        if layout is None:
            return
        layout.activate()
        widget.setMinimumHeight(layout.sizeHint().height())

    def edit_all_traits(self, card: CharacterCard):
        values = card.traits
        if not values:
            QMessageBox.information(
                self.window,
                "No trait data",
                "This character card has no individuality answer array.",
            )
            return
        # Include the two combos' current values even if Apply was not pressed.
        if "trait0" in self.card_fields and values:
            values[0] = int(self.card_fields["trait0"].currentData())
        if "trait1" in self.card_fields and len(values) > 1:
            values[1] = int(self.card_fields["trait1"].currentData())
        dialog = AllTraitsDialog(
            self.window,
            card.name,
            values,
            choices=self._choices_for("trait", TRAITS),
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._push_card_undo()
        try:
            card.set_traits(dialog.result_values())
        except SaveError as exc:
            QMessageBox.warning(self.window, "Could not update traits", str(exc))
            return
        self._rebuild_card_tab(card)
        self._set_status(f"Updated all trait slots for {card.name}.")

    def edit_all_h_preferences(self, card: CharacterCard):
        values = card.h_preferences
        if not values:
            QMessageBox.information(
                self.window,
                "No preference data",
                "This character card has no preferenceH answer array.",
            )
            return
        dialog = AllTraitsDialog(
            self.window,
            card.name,
            values,
            choices=self._choices_for("preference", PREFERENCE_H),
            title="H preferences",
            note_text=(
                "Every slot in the character card's preferenceH answer array. "
                "None means no preference. Values and names are recovered "
                "from preference_hinfo/000_01.unity3d."
            ),
            column_title="Preference",
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._push_card_undo()
        try:
            card.set_h_preferences(dialog.result_values())
        except SaveError as exc:
            QMessageBox.warning(self.window, "Could not update H preferences", str(exc))
            return
        self._rebuild_card_tab(card)
        self._set_status(f"Updated H preferences for {card.name}.")

    def edit_all_belongings(self, card: CharacterCard):
        values = card.belongings
        if not values:
            QMessageBox.information(
                self.window,
                "No belongings data",
                "This character card has no belongings array.",
            )
            return
        dialog = AllTraitsDialog(
            self.window,
            card.name,
            values,
            choices=self._choices_for("belonging", BELONGINGS),
            title="Belongings",
            note_text=(
                "Every slot in the character card's belongings array. "
                "Values and names are recovered from "
                "belongingsinfo/000_00.unity3d."
            ),
            column_title="Item",
            clear_value=0,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._push_card_undo()
        try:
            card.set_belongings(dialog.result_values())
        except SaveError as exc:
            QMessageBox.warning(self.window, "Could not update belongings", str(exc))
            return
        self._rebuild_card_tab(card)
        self._set_status(f"Updated belongings for {card.name}.")

    def _actor_list_text(self, indices: Sequence[int]) -> str:
        if not self.save:
            return "None"
        choices = [(actor.ref_index, actor.name) for actor in self.save.actors]
        return self._names_for(choices, indices)

    def _blackmail_list(self, actor: ActorRecord, key: str) -> list[int]:
        memory = actor.charas_game_param.get("memory") or {}
        return [int(value) for value in (memory.get(key) or [])
                if isinstance(value, int) and not isinstance(value, bool)]

    def _set_blackmail(self, actor: ActorRecord, active: Sequence[int],
                       passive: Sequence[int], sync: bool) -> None:
        if not self.save:
            return
        actor_ref = actor.ref_index
        valid = {item.ref_index for item in self.save.actors}
        active = sorted({ref for ref in active
                         if ref in valid and ref != actor_ref})
        passive = sorted({ref for ref in passive
                          if ref in valid and ref != actor_ref})
        if sync:
            old_active = set(self._blackmail_list(actor, "activeWeaks"))
            old_passive = set(self._blackmail_list(actor, "passiveWeaks"))
            for target_ref in set(active) - old_active:
                target = self.save.actor_by_ref(target_ref)
                values = set(self._blackmail_list(target, "passiveWeaks"))
                values.add(actor_ref)
                target.msg_node.set_int_array(
                    ["charasGameParam", "memory", "passiveWeaks"],
                    sorted(values),
                )
            for target_ref in old_active - set(active):
                target = self.save.actor_by_ref(target_ref)
                values = set(self._blackmail_list(target, "passiveWeaks"))
                values.discard(actor_ref)
                target.msg_node.set_int_array(
                    ["charasGameParam", "memory", "passiveWeaks"],
                    sorted(values),
                )
            for source_ref in set(passive) - old_passive:
                source = self.save.actor_by_ref(source_ref)
                values = set(self._blackmail_list(source, "activeWeaks"))
                values.add(actor_ref)
                source.msg_node.set_int_array(
                    ["charasGameParam", "memory", "activeWeaks"],
                    sorted(values),
                )
            for source_ref in old_passive - set(passive):
                source = self.save.actor_by_ref(source_ref)
                values = set(self._blackmail_list(source, "activeWeaks"))
                values.discard(actor_ref)
                source.msg_node.set_int_array(
                    ["charasGameParam", "memory", "activeWeaks"],
                    sorted(values),
                )
        actor.msg_node.set_int_array(
            ["charasGameParam", "memory", "activeWeaks"], active
        )
        actor.msg_node.set_int_array(
            ["charasGameParam", "memory", "passiveWeaks"], passive
        )

    def edit_blackmail(self, actor_index: int):
        if not self.save:
            return
        actor = self.save.actor(actor_index)
        active = self._blackmail_list(actor, "activeWeaks")
        passive = self._blackmail_list(actor, "passiveWeaks")
        dialog = BlackmailDialog(
            self.window, actor, self.save.actors, active, passive
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new_active, new_passive = dialog.result_lists()
        self._push_save_undo()
        try:
            self._set_blackmail(
                actor, new_active, new_passive, dialog.sync_other_side()
            )
        except (SaveError, KeyError, IndexError) as exc:
            QMessageBox.warning(self.window, "Could not update blackmail", str(exc))
            return
        self._mark_save_modified()
        self._refresh_subjects()
        if "blackmail.active" in self.char_fields:
            self.char_fields["blackmail.active"].setText(
                self._actor_list_text(new_active)
            )
        if "blackmail.passive" in self.char_fields:
            self.char_fields["blackmail.passive"].setText(
                self._actor_list_text(new_passive)
            )
        self._set_status(f"Updated blackmail for {actor.name}.")

    def edit_relationship(self, source_index: int, target_index: int):
        if not self.save:
            return
        source = self.save.actor(source_index)
        target = self.save.actor(target_index)
        source_stats = self.save.pair_stats(source_index, target_index)
        target_stats = self.save.pair_stats(target_index, source_index)
        lover = self.save.partner_info(source_index, target_index)
        partner = lover is not None
        days = int(lover.get("Days", 0)) if lover else int(
            source_stats.get("togetherDays", 0)
        )
        contact = int(lover.get("ContactCount", 0)) if lover else 0
        dialog = RelationshipDialog(
            self.window, source, target, source_stats, target_stats,
            partner, days, contact,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        left, right = dialog.result_stats()
        is_partner, days, contact = dialog.result_partner()
        self._push_save_undo()
        try:
            self.save.set_pair_stats(source_index, target_index, left)
            self.save.set_pair_stats(target_index, source_index, right)
            self.save.set_partner(
                source_index, target_index, is_partner, days, contact
            )
        except (SaveError, KeyError) as exc:
            self._undo_save()
            QMessageBox.warning(
                self.window, "Could not update relationship", str(exc)
            )
            return
        self._mark_save_modified()
        self._refresh_subjects()
        self.favor_editor.refresh()
        self._set_status(
            f"Updated relationship between {source.name} and {target.name}."
        )

    def _apply_card_tab(self, save_after: bool):
        card = self.card
        if card is None:
            return
        self._push_card_undo()
        try:
            parameter_updates = [
                (["firstname"], self.card_fields["first"].text()),
                (["lastname"], self.card_fields["last"].text()),
                (["personality"], int(self.card_fields["personality"].currentData())),
                (["bloodType"], self.card_fields["blood"].value()),
                (["birthMonth"], self.card_fields["birth_month"].value()),
                (["birthDay"], self.card_fields["birth_day"].value()),
                (["voiceRate"], float(self.card_fields["voice"].value())),
            ]
            if self._card_sex_value != 0:
                parameter_updates.append(
                    (["isFutanari"], self.card_fields["futanari"].isChecked())
                )
            card.set_human_block_values("Parameter", parameter_updates)
            if card.human_block("GameParameter_SV"):
                game_updates = [
                    (["job"], int(self.card_fields["Job"].currentData())),
                    (["sexualTarget"],
                     int(self.card_fields["sexual_target"].currentData())),
                    (["individuality", "answer", 0],
                     int(self.card_fields["trait0"].currentData())),
                    (["individuality", "answer", 1],
                     int(self.card_fields["trait1"].currentData())),
                ]
                for key, field in self.card_fields.items():
                    if key.startswith("card."):
                        game_updates.append(([key[5:]], int(field.currentData())))
                    elif key.startswith("hpref"):
                        game_updates.append(
                            (["preferenceH", "answer", int(key[5:])],
                             int(field.currentData()))
                        )
                    elif key.startswith("item"):
                        item_value = int(field.currentData())
                        if item_value < 0:
                            raise SaveError("belongings IDs must be non-negative")
                        game_updates.append(
                            (["belongings", int(key[4:])], item_value)
                        )
                for flag in ("isVirgin", "isMaleVirgin"):
                    game_updates.append(([flag], self.card_fields[flag].isChecked()))
                card.set_human_block_values("GameParameter_SV", game_updates)
            if card.human_block("Custom") and "fangs" in self.card_fields:
                card.set_human_block_values(
                    "Custom",
                    [(["doubleTooth"],
                      self.card_fields["fangs"].isChecked())],
                )
        except (SaveError, ValueError) as exc:
            QMessageBox.warning(self.window, "Invalid character card data", str(exc))
            return
        self._rebuild_card_tab(card)
        self._set_status(f"Updated character card for {card.name}.")
        if save_after:
            self.save_card()

    def _apply_character_tab(self, save_after: bool):
        if not self.save or self._char_actor_index is None:
            return
        actor = self.save.actor(self._char_actor_index)
        self._push_save_undo()
        try:
            for key, field in self.char_fields.items():
                if key in ("HPlayJudge", "MasturbatingMap"):
                    actor.msg_node.set_value(["charasGameParam", key], field.value())
                elif key.startswith("base."):
                    actor.msg_node.set_value(
                        ["charasGameParam", "baseParameter", "SaveParam", key[5:]],
                        int(field.value()),
                    )
                elif key.startswith("mem."):
                    actor.msg_node.set_value(
                        ["charasGameParam", "memory", "countParam", key[4:]],
                        int(field.value()),
                    )
                elif key in ("isVirgin", "isMaleVirgin", "isAnalVirgin", "isMaleAnalVirgin"):
                    actor.msg_node.set_value(["charasGameParam", key], field.isChecked())
            if "job" in self.char_fields and actor.human_block("GameParameter_SV"):
                actor.set_human_block_values(
                    "GameParameter_SV",
                    [(["job"], int(self.char_fields["job"].currentData()))],
                )
            if "fangs" in self.char_fields and actor.human_block("Custom"):
                actor.set_human_block_values(
                    "Custom",
                    [(["doubleTooth"],
                      self.char_fields["fangs"].isChecked())],
                )
        except (SaveError, ValueError) as exc:
            QMessageBox.warning(self.window, "Invalid character data", str(exc))
            return
        self._mark_save_modified()
        self._refresh_subjects()
        self.refresh_character_selector(actor.index, rebuild=False)
        self.favor_editor.refresh()
        self._set_status(f"Updated {actor.name}.")
        if save_after:
            self.save_file()

    def _max_character_tab_stats(self):
        if not self.save or self._char_actor_index is None:
            return
        actor = self.save.actor(self._char_actor_index)
        self._push_save_undo()
        for key in ("Stamina", "Conversation", "Study", "Living", "JobPoint"):
            actor.msg_node.set_value(
                ["charasGameParam", "baseParameter", "SaveParam", key], 999
            )
        for key in ("StaminaLV", "ConversationLV", "StudyLV", "LivingLV", "JobPointLV"):
            actor.msg_node.set_value(
                ["charasGameParam", "baseParameter", "SaveParam", key], 9
            )
        self._mark_save_modified()
        self._rebuild_character_tab(actor.index)
        self._set_status(f"Maxed base stats for {actor.name}.")

    def _max_all_character_stats(self):
        if not self.save:
            return
        self._push_save_undo()
        for actor in self.save.actors:
            for key in ("Stamina", "Conversation", "Study", "Living", "JobPoint"):
                actor.msg_node.set_value(
                    ["charasGameParam", "baseParameter", "SaveParam", key], 999
                )
            for key in ("StaminaLV", "ConversationLV", "StudyLV",
                        "LivingLV", "JobPointLV"):
                actor.msg_node.set_value(
                    ["charasGameParam", "baseParameter", "SaveParam", key], 9
                )
        self._mark_save_modified()
        self._refresh_subjects()
        self.refresh_character_selector(self._char_actor_index)
        self.favor_editor.refresh()
        self._set_status("Maxed base stats for all characters.")

    def edit_records(self, actor_index: int):
        if not self.save:
            return
        actor = self.save.actor(actor_index)
        counts = (actor.charas_game_param.get("memory") or {}).get(
            "countParam"
        ) or {}
        dialog = RecordDialog(
            self.window, actor.name, counts, len(self.save.actors)
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.result_counts()
        self._push_save_undo()
        try:
            targets = self.save.actors if dialog.apply_to_all() else [actor]
            for target in targets:
                for key, value in values.items():
                    target.msg_node.set_value(
                        ["charasGameParam", "memory", "countParam", key],
                        int(value),
                    )
        except (SaveError, KeyError) as exc:
            QMessageBox.warning(self.window, "Could not update records", str(exc))
            return
        self._mark_save_modified()
        self._refresh_subjects()
        self.refresh_character_selector(actor.index)
        self._set_status(
            f"Updated records for {'all characters' if dialog.apply_to_all() else actor.name}."
        )

    def _character_operation_done(self, index: int, message: str):
        self._mark_save_modified()
        self._refresh_subjects()
        self.refresh_character_selector(index)
        self.favor_editor.refresh()
        self._set_status(message)

    def delete_character(self):
        if not self.save or self._char_actor_index is None:
            return
        if len(self.save.actors) <= 1:
            QMessageBox.information(
                self.window, "Cannot delete", "A save must keep at least one character."
            )
            return
        actor = self.save.actor(self._char_actor_index)
        answer = QMessageBox.question(
            self.window,
            "Delete character",
            f"Delete {actor.name}?\n\n"
            "Relationships, favour data, Blackmail links and other references "
            "to this character will be removed where possible.",
            QMessageBox.Yes | QMessageBox.Cancel,
            QMessageBox.Cancel,
        )
        if answer != QMessageBox.Yes:
            return
        index = self._char_actor_index
        self._push_save_undo()
        try:
            self.save.delete_actor(index)
        except (SaveError, KeyError) as exc:
            self._undo_save()
            QMessageBox.warning(self.window, "Could not delete character", str(exc))
            return
        self._character_operation_done(
            min(index, len(self.save.actors) - 1),
            f"Deleted character {actor.name}.",
        )

    def move_character(self, delta: int):
        if not self.save or self._char_actor_index is None:
            return
        new_index = self._char_actor_index + delta
        if not 0 <= new_index < len(self.save.actors):
            return
        self._push_save_undo()
        try:
            self.save.move_actor(self._char_actor_index, new_index)
        except (SaveError, KeyError) as exc:
            self._undo_save()
            QMessageBox.warning(self.window, "Could not move character", str(exc))
            return
        self._character_operation_done(
            new_index, f"Moved character to position {new_index}."
        )

    def _toggle_pc(self, checked: bool):
        if not self.save or self._char_actor_index is None:
            return
        actor = self.save.actor(self._char_actor_index)
        if not checked and actor.is_pc and len(self.save.pc_indices) <= 1:
            self.char_pc_check.blockSignals(True)
            self.char_pc_check.setChecked(True)
            self.char_pc_check.blockSignals(False)
            self._set_status("A save must keep one Player Character.")
            return
        self._push_save_undo()
        if checked:
            for other in self.save.actors:
                other.msg_node.set_value(
                    ["charasGameParam", "isPC"],
                    other.index == actor.index,
                )
        else:
            actor.msg_node.set_value(["charasGameParam", "isPC"], False)
        self.save.sync_pc_flags()
        self._mark_save_modified()
        self._refresh_subjects()
        self.refresh_character_selector(actor.index)
        self.favor_editor.refresh()
        self._set_status(
            f"{actor.name} is now the Player Character."
            if checked else f"{actor.name} is no longer the Player Character."
        )

    def open_favor_tab(self, source_index: int | None = None):
        if not self.save:
            return
        if source_index is None:
            source_index = self._char_actor_index
        if source_index is None:
            source_index = self.save.pc_indices[0] if self.save.pc_indices else 0
        self.favor_editor.source_index = source_index
        self.favor_editor.refresh()
        self.tabs.setCurrentWidget(self.favour_tab)

    def _on_tab_changed(self, _index: int):
        current = self.tabs.currentWidget()
        if self.save:
            if current is self.world_tab:
                self.refresh_world_tab()
            elif current is self.characters_tab:
                if self._char_actor_index is None:
                    self.refresh_character_selector()
            elif current is self.favour_tab:
                self.favor_editor.refresh()
            elif current is self.advanced_tab:
                self.refresh_current_subject()
        if current is self.cards_tab:
            if (self.card_female_list.count() == 0
                    and self.card_male_list.count() == 0
                    and self.card_folder is None):
                folder = self._guess_card_dir()
                if folder != os.path.expanduser("~"):
                    self._populate_card_folder(folder)
        self._update_undo_actions()

    @staticmethod
    def _ui_state_enabled() -> bool:
        app = QApplication.instance()
        return app is None or app.platformName() != "offscreen"

    def _load_recent_files(self) -> list[str]:
        raw = self.editor_settings.value("recent_files", "")
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [str(path) for path in data if isinstance(path, str)][:10]

    def _remember_recent_file(self, path: str):
        if not path:
            return
        absolute = os.path.abspath(path)
        normal = os.path.normcase(absolute)
        files = [
            item for item in self.recent_files
            if os.path.normcase(os.path.abspath(item)) != normal
        ]
        files.insert(0, absolute)
        self.recent_files = files[:10]
        if self._ui_state_enabled():
            self.editor_settings.setValue(
                "recent_files", json.dumps(self.recent_files)
            )
            self.editor_settings.sync()
        self._refresh_recent_menu()

    def _setup_recent_menu(self):
        menu = self.window.findChild(QMenu, "menuFile")
        self.action_compare = QAction("Compare with save…", self.window)
        self.action_compare.triggered.connect(self.compare_saves)
        self.recent_menu = QMenu("Recent files", self.window)
        if menu is not None:
            if self.action_exit in menu.actions():
                menu.insertAction(self.action_exit, self.action_compare)
                menu.insertMenu(self.action_exit, self.recent_menu)
            else:
                menu.addAction(self.action_compare)
                menu.addMenu(self.recent_menu)
        self._refresh_recent_menu()

    def _refresh_recent_menu(self):
        if not hasattr(self, "recent_menu"):
            return
        self.recent_menu.clear()
        existing = [path for path in self.recent_files if os.path.isfile(path)]
        if not existing:
            empty = self.recent_menu.addAction("No recent files")
            empty.setEnabled(False)
            return
        for path in existing:
            label = f"{os.path.basename(path)} — {os.path.dirname(path)}"
            action = self.recent_menu.addAction(label)
            action.setToolTip(path)
            action.triggered.connect(
                lambda _checked=False, item=path: self._open_recent(item)
            )

    def _open_recent(self, path: str):
        if not os.path.isfile(path):
            QMessageBox.critical(
                self.window, "File not found", f"Could not find:\n{path}"
            )
            self.recent_files = [
                item for item in self.recent_files
                if os.path.normcase(item) != os.path.normcase(path)
            ]
            if self._ui_state_enabled():
                self.editor_settings.setValue(
                    "recent_files", json.dumps(self.recent_files)
                )
                self.editor_settings.sync()
            self._refresh_recent_menu()
            return
        if path.lower().endswith(".png"):
            if self._confirm_card_discard():
                self.load_card(path)
        else:
            if self._confirm_discard():
                self.open_file(path)

    def _restore_window_state(self):
        if not self._ui_state_enabled():
            return
        geometry = self.editor_settings.value("window_geometry")
        if geometry is not None:
            self.window.restoreGeometry(geometry)

    def _restore_last_tab(self):
        if not self._ui_state_enabled():
            return
        name = self.editor_settings.value("last_tab", "")
        for index in range(self.tabs.count()):
            if self.tabs.tabText(index) == name:
                self.tabs.setCurrentIndex(index)
                break

    def _save_ui_state(self):
        if not self._ui_state_enabled():
            return
        self.editor_settings.setValue("window_geometry", self.window.saveGeometry())
        self.editor_settings.setValue(
            "last_tab", self.tabs.tabText(self.tabs.currentIndex())
        )
        if self.save_path:
            self.editor_settings.setValue(
                "last_save_dir", os.path.dirname(self.save_path)
            )
        if self.card is not None:
            self.editor_settings.setValue(
                "last_card_dir", os.path.dirname(self.card.path)
            )
        self.editor_settings.sync()

    def _setup_edit_actions(self):
        menu = self.window.findChild(QMenu, "menuEdit")
        self.action_undo = QAction("Undo", self.window)
        self.action_undo.setShortcut(QKeySequence.StandardKey.Undo)
        self.action_undo.triggered.connect(self.undo_active)
        self.action_redo = QAction("Redo", self.window)
        self.action_redo.setShortcut(QKeySequence.StandardKey.Redo)
        self.action_redo.triggered.connect(self.redo_active)
        self.action_apply = QAction("Apply changes", self.window)
        self.action_apply.setShortcut(QKeySequence("Ctrl+Return"))
        self.action_apply.triggered.connect(lambda: self._apply_active(False))
        self.action_apply_save = QAction("Apply changes and save", self.window)
        self.action_apply_save.setShortcut(QKeySequence("Ctrl+Shift+Return"))
        self.action_apply_save.triggered.connect(lambda: self._apply_active(True))
        if menu is not None:
            first = menu.actions()[0] if menu.actions() else None
            separator = QAction(self.window)
            separator.setSeparator(True)
            menu.insertAction(first, separator)
            menu.insertAction(first, self.action_redo)
            menu.insertAction(first, self.action_undo)
            menu.addSeparator()
            menu.addAction(self.action_apply)
            menu.addAction(self.action_apply_save)
        self._update_undo_actions()

    def _setup_dirty_indicators(self):
        self.save_dirty_label = QLabel()
        self.card_dirty_label = QLabel()
        self.status.addPermanentWidget(self.save_dirty_label)
        self.status.addPermanentWidget(self.card_dirty_label)
        self._update_dirty_indicators()

    @staticmethod
    def _compress(raw: bytes) -> bytes:
        return zlib.compress(raw, 1)

    @staticmethod
    def _decompress(raw: bytes) -> bytes:
        return zlib.decompress(raw)

    def _push_save_undo(self):
        if not self.save:
            return
        self._save_undo.append(self._compress(self.save.to_bytes()))
        if len(self._save_undo) > UNDO_LIMIT:
            del self._save_undo[0]
        self._save_redo.clear()
        self._update_undo_actions()

    def _push_card_undo(self):
        if not self.card:
            return
        self._card_undo.append(self._compress(self.card.to_bytes()))
        if len(self._card_undo) > UNDO_LIMIT:
            del self._card_undo[0]
        self._card_redo.clear()
        self._update_undo_actions()

    def _update_undo_actions(self):
        if not hasattr(self, "action_undo"):
            return
        if self.tabs.currentWidget() is self.cards_tab and self.card is not None:
            self.action_undo.setEnabled(bool(self._card_undo))
            self.action_redo.setEnabled(bool(self._card_redo))
        else:
            self.action_undo.setEnabled(bool(self._save_undo))
            self.action_redo.setEnabled(bool(self._save_redo))

    def _update_dirty_indicators(self):
        save_text = "Save: —"
        card_text = "Card: —"
        if self.save is not None:
            save_text = "Save: modified" if self.modified else "Save: saved"
        if self.card is not None:
            card_text = (
                "Card: modified" if self.card.binary_dirty else "Card: saved"
            )
        if hasattr(self, "save_dirty_label"):
            self.save_dirty_label.setText(f" {save_text} ")
            self.card_dirty_label.setText(f" {card_text} ")
        dirty = bool((self.save is not None and self.modified)
                     or (self.card is not None and self.card.binary_dirty))
        self.window.setWindowTitle(
            f"{APP_TITLE} v{APP_VERSION}" + (" *" if dirty else "")
        )
        if self.save_path:
            self.path_label.setText(
                self.save_path + (" *" if self.save is not None and self.modified else "")
            )
            self.path_label.setToolTip(self.save_path)
        if self.card is not None:
            self.card_path_label.setText(
                self.card.path + (" *" if self.card.binary_dirty else "")
            )
        else:
            self.card_path_label.setText("No card loaded")

    def _mark_save_modified(self):
        self.modified = True
        self._update_dirty_indicators()

    def _apply_active(self, save_after: bool):
        current = self.tabs.currentWidget()
        if current is self.world_tab:
            self._apply_world_tab(save_after)
        elif current is self.characters_tab:
            self._apply_character_tab(save_after)
        elif current is self.cards_tab:
            self._apply_card_tab(save_after)
        else:
            self._set_status(
                "Apply is available on the World, Characters and Character Cards tabs."
            )

    def undo_active(self):
        if self.tabs.currentWidget() is self.cards_tab and self.card is not None:
            self._undo_card()
        else:
            self._undo_save()

    def redo_active(self):
        if self.tabs.currentWidget() is self.cards_tab and self.card is not None:
            self._redo_card()
        else:
            self._redo_save()

    def _undo_save(self):
        if not self._save_undo:
            return
        if self.save:
            self._save_redo.append(self._compress(self.save.to_bytes()))
        raw = self._decompress(self._save_undo.pop())
        self.save = WorldSave(raw, source=self.save_path)
        self.modified = (
            self._save_clean is None
            or self._compress(raw) != self._save_clean
        )
        self.refresh_world_tab()
        self.refresh_character_selector()
        self.favor_editor.refresh()
        self.refresh_current_subject()
        self._update_dirty_indicators()
        self._update_undo_actions()
        self._set_status("Undid the last save change.")

    def _redo_save(self):
        if not self._save_redo:
            return
        if self.save:
            self._save_undo.append(self._compress(self.save.to_bytes()))
        raw = self._decompress(self._save_redo.pop())
        self.save = WorldSave(raw, source=self.save_path)
        self.modified = (
            self._save_clean is None
            or self._compress(raw) != self._save_clean
        )
        self.refresh_world_tab()
        self.refresh_character_selector()
        self.favor_editor.refresh()
        self.refresh_current_subject()
        self._update_dirty_indicators()
        self._update_undo_actions()
        self._set_status("Redid the save change.")

    def _undo_card(self):
        if not self._card_undo or self.card is None:
            return
        path = self.card.path
        self._card_redo.append(self._compress(self.card.to_bytes()))
        raw = self._decompress(self._card_undo.pop())
        self.card = CharacterCard(path=path, binary=raw)
        self.card.binary_dirty = (
            self._card_clean is None
            or self._compress(raw) != self._card_clean
        )
        self._rebuild_card_tab(self.card)
        self._update_dirty_indicators()
        self._update_undo_actions()
        self._set_status("Undid the last card change.")

    def _redo_card(self):
        if not self._card_redo or self.card is None:
            return
        path = self.card.path
        self._card_undo.append(self._compress(self.card.to_bytes()))
        raw = self._decompress(self._card_redo.pop())
        self.card = CharacterCard(path=path, binary=raw)
        self.card.binary_dirty = (
            self._card_clean is None
            or self._compress(raw) != self._card_clean
        )
        self._rebuild_card_tab(self.card)
        self._update_dirty_indicators()
        self._update_undo_actions()
        self._set_status("Redid the card change.")

    def _connect_signals(self):
        self.open_button.clicked.connect(self.choose_file)
        self.save_button.clicked.connect(self.save_file)
        self.save_as_button.clicked.connect(self.save_file_as)
        self.open_card_button.clicked.connect(self.choose_card)
        self.browse_cards_button.clicked.connect(self.choose_card_folder)
        self.game_path_browse_button.clicked.connect(self.choose_game_folder)
        self.game_path_auto_button.clicked.connect(self.auto_detect_game_folder)
        self.save_card_button.clicked.connect(self.save_card)
        self.save_card_as_button.clicked.connect(self.save_card_as)
        self.export_card_button.clicked.connect(self.export_card_parameters)
        self.import_card_button.clicked.connect(self.import_card_parameters)
        self.copy_card_button.clicked.connect(self.copy_card_parameters)
        self.restore_card_button.clicked.connect(self.restore_card_backup)
        self.sardine_card_button.clicked.connect(self.show_sardine_data)
        self.export_button.clicked.connect(self.export_json)
        self.edit_button.clicked.connect(self.edit_selected)
        self.search_next_button.clicked.connect(self.find_next)
        self.search_edit.returnPressed.connect(self.find_next)
        self.search_edit.textChanged.connect(self._mark_matches)

        self.subjects.itemSelectionChanged.connect(self.on_subject_select)
        self.tree.itemSelectionChanged.connect(self.on_tree_select)
        self.tree.itemDoubleClicked.connect(self.on_tree_double_click)
        self.tree.itemExpanded.connect(self.on_tree_expanded)

        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.world_apply_button.clicked.connect(lambda: self._apply_world_tab(False))
        self.world_save_button.clicked.connect(lambda: self._apply_world_tab(True))
        self.char_selector.currentIndexChanged.connect(self._character_selected)
        self.char_filter.textChanged.connect(self._apply_character_filter)
        self.card_filter.textChanged.connect(self._apply_card_filter)
        self.char_pc_check.toggled.connect(self._toggle_pc)
        self.delete_char_button.clicked.connect(self.delete_character)
        self.move_up_button.clicked.connect(lambda: self.move_character(-1))
        self.move_down_button.clicked.connect(lambda: self.move_character(1))
        self.char_refresh_button.clicked.connect(lambda: self.refresh_character_selector())
        self.char_favor_button.clicked.connect(
            lambda: self.open_favor_tab(self._char_actor_index)
        )
        self.char_clothes_button.clicked.connect(self.show_character_clothes)
        self.clothes_card_button.clicked.connect(self.show_card_clothes)
        self.mod_support_check.toggled.connect(self._toggle_mod_support)
        if sys.platform == "win32":
            self.prefer_system_theme_check.toggled.connect(
                self._toggle_system_theme
            )
        self.add_custom_button.clicked.connect(self._add_custom_entry)
        self.remove_custom_button.clicked.connect(self._remove_custom_entry)
        self.export_entries_button.clicked.connect(self.export_custom_entries)
        self.import_entries_button.clicked.connect(self.import_custom_entries)

        self.action_open.triggered.connect(self.choose_file)
        self.action_save.triggered.connect(self.save_file)
        self.action_save_as.triggered.connect(self.save_file_as)
        self.action_export.triggered.connect(self.export_json)
        self.action_exit.triggered.connect(self.window.close)
        self.action_edit.triggered.connect(self.edit_selected)
        self.action_copy_path.triggered.connect(self.copy_path)
        self.action_copy_value.triggered.connect(self.copy_value)
        self.action_about.triggered.connect(self.about)

        self.favor_action = QAction("Favour points…", self.window)
        self.favor_action.triggered.connect(self.open_favor_dialog)
        edit_menu = self.window.findChild(QMenu, "menuEdit")
        if edit_menu is not None:
            edit_menu.addSeparator()
            edit_menu.addAction(self.favor_action)

    # -- window -------------------------------------------------------------

    def show(self):
        self.window.show()

    def _set_status(self, text: str):
        self.status.showMessage(text)

    def _guess_dir(self) -> str:
        if self.game_root is not None:
            candidate = self.game_root / "UserData" / "save" / "game"
            if candidate.is_dir():
                return str(candidate)
        env = os.environ.get("SVS_SAVE_DIR")
        if env and os.path.isdir(env):
            return env
        saved = self.editor_settings.value("last_save_dir", "")
        if saved and os.path.isdir(saved):
            return str(saved)
        for path in DEFAULT_DIRS:
            if os.path.isdir(path):
                return path
        return os.path.expanduser("~")

    # -- editor settings ----------------------------------------------------

    def _saved_game_root(self) -> Path | None:
        raw = self.editor_settings.value("game_dir", "")
        if not raw:
            return None
        path = Path(str(raw)).expanduser()
        return path if path.is_dir() else None

    @staticmethod
    def _safe_resolve(path: str | os.PathLike) -> Path:
        try:
            return Path(path).resolve()
        except OSError:
            return Path(path)

    @staticmethod
    def _is_game_root(path: Path) -> bool:
        return any(
            (path / name).is_dir()
            for name in ("UserData", "BepInEx", "abdata")
        )

    @classmethod
    def _normalize_game_root(cls, path: str | os.PathLike) -> Path | None:
        candidate = Path(path).expanduser()
        try:
            candidate = candidate.resolve()
        except OSError:
            pass
        for parent in (candidate, *candidate.parents):
            if cls._is_game_root(parent):
                return parent
        return None

    def _update_game_path_display(self):
        if hasattr(self, "game_path_edit"):
            self.game_path_edit.setText(
                str(self.game_root) if self.game_root is not None else ""
            )

    def _set_game_root(self, root: Path):
        self.game_root = Path(root)
        self._clothing_catalog = None
        self._game_root_explicit = True
        if self._ui_state_enabled():
            self.editor_settings.setValue("game_dir", str(self.game_root))
            self.editor_settings.sync()
        self._update_game_path_display()
        self.mod_presence = self._scan_mods()
        if not self.mod_toggles_explicit:
            self.enabled_mods = dict(self.mod_presence)
        if hasattr(self, "mod_checks"):
            self._refresh_mod_labels()
            self._refresh_mod_check_states()
        self._set_status(f"Game folder set to {self.game_root}.")

    def choose_game_folder(self):
        initial = str(self.game_root) if self.game_root is not None else ""
        if not initial:
            initial = os.path.expanduser("~")
        folder = QFileDialog.getExistingDirectory(
            self.window, "Choose SVS game folder", initial
        )
        if not folder:
            return
        root = self._normalize_game_root(folder)
        if root is None:
            QMessageBox.warning(
                self.window,
                "Not a game folder",
                "Choose the Summer Vacation Scramble folder that contains "
                "UserData or BepInEx.",
            )
            return
        self._set_game_root(root)

    def auto_detect_game_folder(self):
        previous_root = self.game_root
        previous_explicit = self._game_root_explicit
        detected = self._detect_game_root(
            self.save_path, use_saved=False
        )
        if detected is None:
            self.game_root = previous_root
            self._game_root_explicit = previous_explicit
            self._update_game_path_display()
            if previous_root is None:
                self._set_status(
                    "Could not auto-detect the game folder. Choose it manually."
                )
            else:
                self._set_status(
                    f"Could not auto-detect a game folder; keeping {previous_root}."
                )
            return
        self.game_root = detected
        self._game_root_explicit = False
        if self._ui_state_enabled():
            self.editor_settings.remove("game_dir")
            self.editor_settings.sync()
        self._update_game_path_display()
        self.mod_presence = self._scan_mods()
        if not self.mod_toggles_explicit:
            self.enabled_mods = dict(self.mod_presence)
        if hasattr(self, "mod_checks"):
            self._refresh_mod_labels()
            self._refresh_mod_check_states()
        self._set_status(f"Detected game folder {self.game_root}.")

    def _detect_game_root(self, save_path: str | None,
                          use_saved: bool = True) -> Path | None:
        candidates: list[Path] = []
        if use_saved:
            saved = self._saved_game_root()
            if saved is not None:
                candidates.append(saved)
        if save_path:
            path = self._safe_resolve(save_path)
            for parent in path.parents:
                if self._is_game_root(parent):
                    candidates.append(parent)
                    break
        for raw in (
            self.editor_settings.value("last_save_dir", ""),
            self.editor_settings.value("last_card_dir", ""),
            os.environ.get("SVS_SAVE_DIR"),
            os.environ.get("SVS_CARD_DIR"),
        ):
            if raw:
                root = self._normalize_game_root(str(raw))
                if root is not None:
                    candidates.append(root)
        for save_dir in DEFAULT_DIRS:
            path = self._safe_resolve(save_dir)
            for parent in path.parents:
                if self._is_game_root(parent):
                    candidates.append(parent)
                    break
        env = os.environ.get("SVS_GAME_DIR")
        if env:
            candidates.append(Path(env))
        for base in (
            Path.cwd(),
            Path(sys.executable).resolve().parent
            if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parent,
        ):
            root = self._normalize_game_root(base)
            if root is not None:
                candidates.append(root)
        for candidate in candidates:
            if candidate.is_dir():
                return candidate
        return None

    def _scan_mods(self) -> dict[str, bool]:
        root = self.game_root
        if root is None:
            return {key: False for key in MOD_KEYS}
        plugins = root / "BepInEx" / "plugins"
        abdata = root / "abdata"
        aa2_dir = abdata / "mods" / "ADVLoader" / "Scenario" / "Chara"
        aa2_present = (abdata / "adv" / "scenario" / "c200").is_dir()
        if not aa2_present and aa2_dir.is_dir():
            try:
                aa2_present = any("AA2" in child.name for child in aa2_dir.iterdir())
            except OSError:
                aa2_present = False
        return {
            "custom_maps": (plugins / "SVS_MapLoader.dll").is_file()
            or (abdata / "mods" / "CustomMaps" / "SVS_MapExpansion").is_dir(),
            "custom_logic": (plugins / "SVS_CustomLogic.dll").is_file(),
            "personality_trait_loader": (plugins / "SVS_CustomPersonalityTraitLoader.dll").is_file(),
            "eternal_virgin": (plugins / "SVS_EternalVirgin.dll").is_file(),
            "pregnancy": (plugins / "SVS_Pregnancy.dll").is_file(),
            "more_outfits": (plugins / "SVS_MoreOutfits.dll").is_file(),
            "sardine_tail": (plugins / "SVS_SardineTail.dll").is_file(),
            "sardine_head": (plugins / "SVS_SardineHead.dll").is_file(),
            "aa2_personality": aa2_present,
        }

    def _load_mod_toggles(self) -> dict[str, bool]:
        raw = self.editor_settings.value("mod_toggles", "")
        saved = {}
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    saved = data
            except (TypeError, ValueError):
                pass
        result = {}
        for key in MOD_KEYS:
            if key in saved:
                result[key] = bool(saved[key])
            else:
                result[key] = bool(self.mod_presence.get(key, False))
        return result

    def _save_custom_entries(self):
        self.editor_settings.setValue("mod_support", "true" if self.mod_support else "false")
        self.editor_settings.setValue(
            "mod_toggles", json.dumps(self.enabled_mods, ensure_ascii=False)
        )
        self.editor_settings.setValue(
            "custom_entries", json.dumps(self.custom_entries, ensure_ascii=False)
        )
        self.editor_settings.sync()
        self.mod_toggles_explicit = True

    def _choices_for(self, kind: str, vanilla: Sequence[tuple[int, str]]) -> list[tuple[int, str]]:
        merged = {int(item_id): name for item_id, name in vanilla}
        if self.mod_support:
            for mod_key in MOD_KEYS:
                if not self.enabled_mods.get(mod_key, False):
                    continue
                entries = MOD_INFO[mod_key]["entries"].get(kind, [])
                for item_id, name in entries:
                    merged[int(item_id)] = name
            for item_id, name, _source in self.auto_entries.get(kind, []):
                merged[int(item_id)] = name
            for entry in self.custom_entries.get(kind, []):
                merged[int(entry["id"])] = str(entry["name"])
        return sorted(merged.items(), key=lambda item: item[0])

    def _entry_sources(self, kind: str) -> dict[int, str]:
        sources: dict[int, str] = {}
        if not self.mod_support:
            return sources
        for mod_key in MOD_KEYS:
            if not self.enabled_mods.get(mod_key, False):
                continue
            label = MOD_INFO[mod_key]["label"]
            for item_id, _name in MOD_INFO[mod_key]["entries"].get(kind, []):
                sources[int(item_id)] = label
        for item_id, _name, source in self.auto_entries.get(kind, []):
            sources[int(item_id)] = source
        for entry in self.custom_entries.get(kind, []):
            sources[int(entry["id"])] = str(entry.get("source") or "Custom")
        return sources

    def _attach_entry_sources(self, combo: QComboBox, kind: str):
        sources = self._entry_sources(kind)
        for index in range(combo.count()):
            item_id = combo.itemData(index)
            source = sources.get(int(item_id))
            if source:
                combo.setItemData(index, f"Source: {source}", Qt.ToolTipRole)

    def _load_mod_entry_manifests(self) -> dict[str, list[tuple[int, str, str]]]:
        result: dict[str, list[tuple[int, str, str]]] = {
            kind: [] for kind, _label in self.custom_kinds
        }
        root = self.game_root
        if root is None:
            return result
        patterns = [
            root / "BepInEx" / "plugins" / "**" / "svs_save_editor.json",
            root / "abdata" / "mods" / "**" / "svs_save_editor.json",
        ]
        seen: set[str] = set()
        for pattern in patterns:
            for path in glob.glob(str(pattern), recursive=True):
                path = os.path.abspath(path)
                if path in seen:
                    continue
                seen.add(path)
                try:
                    with open(path, encoding="utf-8") as handle:
                        data = json.load(handle)
                except (OSError, ValueError):
                    continue
                self._merge_entry_manifest(result, data, path)
        return result

    def _merge_entry_manifest(self, result: dict, data, path: str):
        if not isinstance(data, dict):
            return
        source = str(data.get("source") or os.path.basename(os.path.dirname(path)))
        entries = data.get("entries")
        if not isinstance(entries, dict):
            return
        for kind in result:
            items = entries.get(kind)
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    entry_id = item.get("id")
                    name = item.get("name")
                elif isinstance(item, (list, tuple)) and len(item) >= 2:
                    entry_id, name = item[0], item[1]
                else:
                    continue
                try:
                    entry_id = int(entry_id)
                except (TypeError, ValueError):
                    continue
                name = str(name or "").strip()
                if entry_id >= 0 and name:
                    result[kind].append((entry_id, name, source))

    def _toggle_mod_support(self, checked: bool):
        self.mod_support = bool(checked)
        self._save_custom_entries()
        self._refresh_mod_check_states()
        if self.save:
            self.refresh_character_selector()
        if self.card is not None:
            self._rebuild_card_tab(self.card)

    def _toggle_system_theme(self, checked: bool):
        self.prefer_system_theme = bool(checked)
        self.editor_settings.setValue(
            PREFER_SYSTEM_THEME_KEY, "true" if checked else "false"
        )
        self.editor_settings.sync()
        app = QApplication.instance()
        if app is not None:
            apply_color_theme(app, self.prefer_system_theme)

    def _toggle_mod_entry(self, key: str, checked: bool):
        self.enabled_mods[key] = bool(checked)
        self._save_custom_entries()
        if self.save and self.mod_support:
            self.refresh_character_selector()
        if self.card is not None:
            self._rebuild_card_tab(self.card)

    def _refresh_mod_check_states(self):
        for key, check in getattr(self, "mod_checks", {}).items():
            check.blockSignals(True)
            check.setEnabled(self.mod_support)
            check.setChecked(bool(self.enabled_mods.get(key, False)))
            check.blockSignals(False)

    def _refresh_mod_labels(self):
        for key, check in getattr(self, "mod_checks", {}).items():
            info = MOD_INFO[key]
            detected = "detected" if self.mod_presence.get(key) else "not detected"
            check.setText(f"{info['label']} — {info['note']} ({detected})")

    def _load_custom_entries(self) -> dict[str, list[dict]]:
        default = {kind: [] for kind, _label in self.custom_kinds}
        raw = self.editor_settings.value("custom_entries", "")
        if not raw:
            return default
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return default
        if not isinstance(data, dict):
            return default
        for kind in default:
            items = data.get(kind, [])
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                try:
                    entry_id = int(item.get("id"))
                    name = str(item.get("name", "")).strip()
                except (TypeError, ValueError):
                    continue
                if name and entry_id >= 0:
                    source = str(item.get("source", "") or "").strip()
                    default[kind].append({
                        "id": entry_id, "name": name, "source": source or "Custom"
                    })
        return default

    def _refresh_custom_table(self):
        if not hasattr(self, "custom_table"):
            return
        rows = []
        for kind, label in self.custom_kinds:
            for entry in self.custom_entries.get(kind, []):
                rows.append((
                    label, int(entry["id"]), str(entry["name"]),
                    str(entry.get("source") or "Custom"), kind
                ))
        rows.sort(key=lambda row: (row[0], row[1]))
        self.custom_table.setRowCount(len(rows))
        for row, (label, entry_id, name, source, _kind) in enumerate(rows):
            self.custom_table.setItem(row, 0, QTableWidgetItem(label))
            id_item = QTableWidgetItem(str(entry_id))
            id_item.setTextAlignment(Qt.AlignCenter)
            self.custom_table.setItem(row, 1, id_item)
            self.custom_table.setItem(row, 2, QTableWidgetItem(name))
            self.custom_table.setItem(row, 3, QTableWidgetItem(source))

    def _builtin_entry_source(self, kind: str, entry_id: int) -> str | None:
        if not self.mod_support:
            return None
        for mod_key in MOD_KEYS:
            if not self.enabled_mods.get(mod_key, False):
                continue
            for item_id, _name in MOD_INFO[mod_key]["entries"].get(kind, []):
                if int(item_id) == entry_id:
                    return MOD_INFO[mod_key]["label"]
        for item_id, _name, source in self.auto_entries.get(kind, []):
            if int(item_id) == entry_id:
                return source
        return None

    def _custom_entry_conflict(self, kind: str, entry_id: int) -> str | None:
        builtin = self._builtin_entry_source(kind, entry_id)
        if builtin:
            return builtin
        for entry in self.custom_entries.get(kind, []):
            if int(entry["id"]) == entry_id:
                return "an existing custom entry"
        return None

    def _add_custom_entry(self):
        kind = self.custom_type.currentData()
        entry_id = self.custom_id.value()
        name = self.custom_name.text().strip()
        source = self.custom_source.text().strip() or "Custom"
        if not kind or not name:
            QMessageBox.information(
                self.window,
                "Missing entry data",
                "Choose a type and enter a name.",
            )
            return
        existing = next((entry for entry in self.custom_entries.get(kind, [])
                         if int(entry["id"]) == entry_id), None)
        if existing is None:
            conflict = self._custom_entry_conflict(kind, entry_id)
            if conflict:
                answer = QMessageBox.question(
                    self.window,
                    "Duplicate entry ID",
                    f"ID {entry_id} is already provided by {conflict}.\n\n"
                    "Add a custom entry anyway? It will override the name while "
                    "modded entries are enabled.",
                    QMessageBox.Yes | QMessageBox.Cancel,
                    QMessageBox.Cancel,
                )
                if answer != QMessageBox.Yes:
                    return
        entries = self.custom_entries.setdefault(kind, [])
        for entry in entries:
            if int(entry["id"]) == entry_id:
                entry["name"] = name
                entry["source"] = source
                break
        else:
            entries.append({"id": entry_id, "name": name, "source": source})
        entries.sort(key=lambda entry: int(entry["id"]))
        self._save_custom_entries()
        self._refresh_custom_table()
        self.custom_name.clear()
        self.custom_source.clear()
        if self.save and self.mod_support:
            self.refresh_character_selector()

    def _remove_custom_entry(self):
        row = self.custom_table.currentRow()
        if row < 0:
            return
        label_item = self.custom_table.item(row, 0)
        id_item = self.custom_table.item(row, 1)
        if label_item is None or id_item is None:
            return
        label = label_item.text()
        entry_id = int(id_item.text())
        kind = next((key for key, value in self.custom_kinds if value == label), None)
        if not kind:
            return
        entries = self.custom_entries.get(kind, [])
        self.custom_entries[kind] = [
            entry for entry in entries if int(entry["id"]) != entry_id
        ]
        self._save_custom_entries()
        self._refresh_custom_table()
        if self.save and self.mod_support:
            self.refresh_character_selector()

    @staticmethod
    def _normalize_custom_entries(data) -> dict[str, list[dict]] | None:
        if not isinstance(data, dict):
            return None
        entries = data.get("entries", data)
        if not isinstance(entries, dict):
            return None
        result = {kind: [] for kind in ("trait", "preference", "belonging",
                                        "job", "personality")}
        for kind in result:
            items = entries.get(kind, [])
            if not isinstance(items, list):
                continue
            by_id = {}
            for item in items:
                if not isinstance(item, dict):
                    continue
                try:
                    entry_id = int(item.get("id"))
                except (TypeError, ValueError):
                    continue
                name = str(item.get("name", "")).strip()
                source = str(item.get("source", "") or "").strip() or "Custom"
                if entry_id >= 0 and name:
                    by_id[entry_id] = {
                        "id": entry_id, "name": name, "source": source
                    }
            result[kind] = sorted(by_id.values(), key=lambda entry: entry["id"])
        return result

    def export_custom_entries(self):
        initial = os.path.join(self._guess_dir(), "svs_custom_entries.json")
        path, _ = QFileDialog.getSaveFileName(
            self.window,
            "Export custom entries",
            initial,
            "JSON (*.json);;All files (*)",
        )
        if not path:
            return
        payload = {
            "format": "svs-editor-custom-entries",
            "version": 1,
            "entries": self.custom_entries,
        }
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
        except OSError as exc:
            QMessageBox.critical(self.window, "Could not export entries", str(exc))
            return
        self._set_status(f"Exported custom entries to {path}.")

    def import_custom_entries(self):
        path, _ = QFileDialog.getOpenFileName(
            self.window,
            "Import custom entries",
            self._guess_dir(),
            "JSON (*.json);;All files (*)",
        )
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self.window, "Could not import entries", str(exc))
            return
        imported = self._normalize_custom_entries(data)
        if imported is None:
            QMessageBox.warning(
                self.window, "Invalid entry file", "This is not a custom-entry file."
            )
            return
        count = sum(len(items) for items in imported.values())
        if count == 0:
            QMessageBox.information(
                self.window, "No entries", "No valid custom entries were found."
            )
            return
        answer = QMessageBox.question(
            self.window,
            "Import custom entries",
            f"Found {count} entr{'y' if count == 1 else 'ies'}.\n\n"
            "Yes: replace the current list.\n"
            "No: merge into the current list.\n"
            "Cancel: do nothing.",
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
            QMessageBox.Cancel,
        )
        if answer == QMessageBox.Cancel:
            return
        if answer == QMessageBox.Yes:
            self.custom_entries = imported
        else:
            for kind, items in imported.items():
                current = self.custom_entries.setdefault(kind, [])
                by_id = {int(entry["id"]): entry for entry in current}
                for entry in items:
                    by_id[int(entry["id"])] = entry
                self.custom_entries[kind] = sorted(
                    by_id.values(), key=lambda entry: int(entry["id"])
                )
        conflicts = []
        if self.mod_support:
            for kind, items in self.custom_entries.items():
                for entry in items:
                    source = self._builtin_entry_source(kind, int(entry["id"]))
                    if source:
                        conflicts.append(
                            f"{kind} {entry['id']} overrides {source}"
                        )
        self._save_custom_entries()
        self._refresh_custom_table()
        if self.save and self.mod_support:
            self.refresh_character_selector()
        if self.card is not None:
            self._rebuild_card_tab(self.card)
        self._set_status(f"Imported custom entries from {path}.")
        if conflicts:
            QMessageBox.warning(
                self.window,
                "Duplicate custom IDs",
                "Some imported entries override enabled mod entries:\n\n"
                + "\n".join(f"• {message}" for message in conflicts[:20]),
            )

    def _confirm_discard(self) -> bool:
        if not self.modified or not self.save:
            return True
        answer = QMessageBox.question(
            self.window,
            "Unsaved changes",
            "The current save has unsaved changes. Save them first?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        if answer == QMessageBox.Cancel:
            return False
        if answer == QMessageBox.Save:
            self.save_file(force_save=True)
            if self.modified:
                return False
        return True

    def _confirm_card_discard(self) -> bool:
        if self.card is None or not self.card.binary_dirty:
            return True
        answer = QMessageBox.question(
            self.window,
            "Unsaved card changes",
            "Save the unsaved changes to this character card?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        if answer == QMessageBox.Cancel:
            return False
        if answer == QMessageBox.Save:
            self.save_card()
            return not self.card.binary_dirty
        return True

    @staticmethod
    def _drop_paths(mime) -> list[str]:
        if not mime.hasUrls():
            return []
        paths = []
        for url in mime.urls():
            path = url.toLocalFile()
            if path and os.path.isfile(path) and path.lower().endswith((".dat", ".png")):
                paths.append(path)
        return paths

    def _choose_dropped_file(self, paths: Sequence[str], kind: str) -> str | None:
        if len(paths) == 1:
            return paths[0]
        labels = [
            f"{os.path.basename(path)} — {os.path.dirname(path)}"
            for path in paths
        ]
        choice, accepted = QInputDialog.getItem(
            self.window,
            f"Multiple {kind}s dropped",
            f"Choose the {kind} to open:",
            labels,
            0,
            False,
        )
        if not accepted:
            return None
        return paths[labels.index(choice)]

    def handle_dropped_files(self, paths: Sequence[str]):
        saves = [path for path in paths if path.lower().endswith(".dat")]
        cards = [path for path in paths if path.lower().endswith(".png")]
        if saves:
            chosen = self._choose_dropped_file(saves, "save")
            if chosen and self._confirm_discard():
                self.open_file(chosen)
        if cards:
            chosen = self._choose_dropped_file(cards, "card")
            if chosen and self._confirm_card_discard():
                self.load_card(chosen)

    def open_favor_dialog(self):
        if not self.save:
            return
        source: int | None = None
        if self._current_subject and self._current_subject[0] == "actor":
            source = self._current_subject[2]
        if source is None and self._char_actor_index is not None:
            source = self._char_actor_index
        if source is None and self.save.pc_indices:
            source = self.save.pc_indices[0]
        if source is None and self.save.actors:
            source = 0
        if source is None:
            self._set_status("No character is available for favour editing.")
            return
        self.open_favor_tab(source)

    def refresh_current_subject(self):
        if not self._current_subject:
            return
        kind, path, index = self._current_subject
        self._refresh_subjects()
        if kind == "actor" and index is not None:
            self._select_actor(index)
        self._show_subject(kind, path, index)

    # -- file ---------------------------------------------------------------

    def choose_file(self):
        if not self._confirm_discard():
            return
        initial = os.path.dirname(self.save_path) if self.save_path else self._guess_dir()
        path, _ = QFileDialog.getOpenFileName(
            self.window, "Open SVS save", initial, "SVS save (*.dat);;All files (*)"
        )
        if path:
            self.open_file(path)

    def open_file(self, path: str):
        try:
            save = WorldSave.load(path)
        except (SaveError, OSError) as exc:
            QMessageBox.critical(self.window, "Could not open save", str(exc))
            return
        self.save = save
        self.save_path = path
        if self._ui_state_enabled():
            self.editor_settings.setValue(
                "last_save_dir", os.path.dirname(os.path.abspath(path))
            )
        self._remember_recent_file(path)
        self.modified = False
        self._save_undo.clear()
        self._save_redo.clear()
        self._save_clean = self._compress(save.to_bytes())
        detected_root = self._detect_game_root(path)
        if detected_root is not None and not self._game_root_explicit:
            self.game_root = detected_root
            self._clothing_catalog = None
            self._update_game_path_display()
        self.mod_presence = self._scan_mods()
        if not self.mod_toggles_explicit:
            self.enabled_mods = dict(self.mod_presence)
        if hasattr(self, "mod_checks"):
            self._refresh_mod_labels()
            self._refresh_mod_check_states()
        self.path_label.setText(path)
        self.path_label.setToolTip(path)
        self._set_status(
            f"{save.world_name or '(no world name)'} — {len(save.actors)} character(s), "
            f"{'PC #' + str(save.pc_indices[0]) if save.pc_indices else 'no PC flagged'}"
        )
        self._refresh_subjects()
        self._show_subject("world", ("world",))
        self.refresh_world_tab()
        self.refresh_character_selector()
        self.favor_editor.refresh()
        self.tabs.setCurrentWidget(self.world_tab)
        self._update_dirty_indicators()
        self._update_undo_actions()

    def _confirm_validation(self, errors: Sequence[str], warnings: Sequence[str],
                           what: str) -> bool:
        if errors:
            shown = "\n".join(f"• {message}" for message in errors[:20])
            if len(errors) > 20:
                shown += f"\n…and {len(errors) - 20} more."
            QMessageBox.critical(
                self.window,
                f"Invalid {what}",
                f"{what.capitalize()} validation failed:\n\n{shown}",
            )
            return False
        if warnings:
            shown = "\n".join(f"• {message}" for message in warnings[:20])
            if len(warnings) > 20:
                shown += f"\n…and {len(warnings) - 20} more."
            answer = QMessageBox.warning(
                self.window,
                f"{what.capitalize()} warnings",
                f"{shown}\n\nSave anyway?",
                QMessageBox.Save | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            if answer != QMessageBox.Save:
                return False
        return True

    def _validate_save_for_write(self) -> bool:
        if self.save is None:
            return False
        return self._confirm_validation(*self.save.validate(), "save")

    def _validate_card_for_write(self) -> bool:
        if self.card is None:
            return False
        return self._confirm_validation(*self.card.validate(), "character card")

    def save_file(self, force_save: bool = False):
        if (not force_save and self.tabs.currentWidget() is self.cards_tab
                and self.card is not None):
            self.save_card()
            return
        if not self.save or not self.save_path:
            return
        if not self._validate_save_for_write():
            return
        try:
            self.save.save(self.save_path, backup=True)
        except (OSError, SaveError) as exc:
            QMessageBox.critical(self.window, "Could not save", str(exc))
            return
        self.modified = False
        self._save_clean = self._compress(self.save.to_bytes())
        self._update_dirty_indicators()
        self._set_status(f"Saved {self.save_path} (backup created).")

    def _apply_card_parameter_data(self, card: CharacterCard, data: dict,
                                   source: str) -> bool:
        self._push_card_undo()
        try:
            card.apply_parameter_data(data)
        except (SaveError, KeyError, TypeError, ValueError) as exc:
            self._undo_card()
            QMessageBox.warning(
                self.window, "Could not apply card parameters", str(exc)
            )
            return False
        errors, _warnings = card.validate()
        if errors:
            self._undo_card()
            QMessageBox.warning(
                self.window,
                "Invalid card parameters",
                "\n".join(errors[:20]),
            )
            return False
        self._rebuild_card_tab(card)
        self._set_status(f"Applied card parameters {source} to {card.name}.")
        return True

    def export_card_parameters(self):
        card = self.card
        if card is None:
            return
        initial = os.path.splitext(card.path)[0] + "_parameters.json"
        path, _ = QFileDialog.getSaveFileName(
            self.window,
            "Export card parameters",
            initial,
            "JSON (*.json);;All files (*)",
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(
                    card.parameter_data(), handle,
                    ensure_ascii=False, indent=2,
                )
        except OSError as exc:
            QMessageBox.critical(self.window, "Could not export parameters", str(exc))
            return
        self._set_status(f"Exported card parameters to {path}.")

    def import_card_parameters(self):
        card = self.card
        if card is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self.window,
            "Import card parameters",
            self._guess_card_dir(),
            "JSON (*.json);;All files (*)",
        )
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self.window, "Could not import parameters", str(exc))
            return
        self._apply_card_parameter_data(card, data, f"from {path}")

    def copy_card_parameters(self):
        card = self.card
        if card is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self.window,
            "Copy parameters from card",
            self._guess_card_dir(),
            "SVS character card (*.png);;All files (*)",
        )
        if not path:
            return
        try:
            source = CharacterCard.load(path)
        except (OSError, SaveError) as exc:
            QMessageBox.critical(self.window, "Could not open source card", str(exc))
            return
        answer = QMessageBox.question(
            self.window,
            "Copy card parameters",
            f"Copy parameters from {source.name} into {card.name}?\n\n"
            "The target card's image, body, clothes and other visual data "
            "will not be changed.",
            QMessageBox.Yes | QMessageBox.Cancel,
            QMessageBox.Cancel,
        )
        if answer != QMessageBox.Yes:
            return
        self._apply_card_parameter_data(
            card, source.parameter_data(), f"from {source.name}"
        )

    @staticmethod
    def _flatten_save(value, path: tuple, out: dict):
        if isinstance(value, dict):
            for key, item in value.items():
                SaveEditorApp._flatten_save(item, path + (key,), out)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                SaveEditorApp._flatten_save(item, path + (index,), out)
        else:
            out[path] = value

    @classmethod
    def _diff_saves(cls, left: WorldSave, right: WorldSave):
        left_data: dict = {}
        right_data: dict = {}
        cls._flatten_save(left.world, ("world",), left_data)
        cls._flatten_save(right.world, ("world",), right_data)
        for index in range(max(len(left.actors), len(right.actors))):
            if index < len(left.actors):
                cls._flatten_save(
                    left.actors[index].data, ("actors", index), left_data
                )
            if index < len(right.actors):
                cls._flatten_save(
                    right.actors[index].data, ("actors", index), right_data
                )
        diffs = []
        for path in sorted(set(left_data) | set(right_data), key=str):
            left_value = left_data.get(path, _MISSING)
            right_value = right_data.get(path, _MISSING)
            if left_value is _MISSING or right_value is _MISSING:
                diffs.append((path, left_value, right_value))
            elif left_value != right_value:
                diffs.append((path, left_value, right_value))
        return diffs

    def compare_saves(self):
        if not self.save:
            QMessageBox.information(
                self.window, "No save", "Open a save before comparing."
            )
            return
        path, _ = QFileDialog.getOpenFileName(
            self.window,
            "Compare with save",
            self._guess_dir(),
            "SVS save (*.dat);;All files (*)",
        )
        if not path:
            return
        try:
            other = WorldSave.load(path)
        except (OSError, SaveError) as exc:
            QMessageBox.critical(self.window, "Could not open save", str(exc))
            return
        diffs = self._diff_saves(self.save, other)
        dialog = SaveDiffDialog(
            self.window,
            diffs,
            self.save_path or "(current save)",
            path,
            self.save,
            other,
        )
        dialog.exec()

    def restore_card_backup(self):
        card = self.card
        if card is None:
            return
        backups = sorted(
            glob.glob(glob.escape(card.path) + ".*.bak"), reverse=True
        )
        if not backups:
            QMessageBox.information(
                self.window,
                "No card backups",
                "No timestamped backups were found next to this card.",
            )
            return
        dialog = CardBackupDialog(self.window, card.path, backups)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        path = dialog.selected_path()
        if not path:
            return
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
            restored = CharacterCard(path=card.path, binary=raw)
            errors, _warnings = restored.validate()
        except (OSError, SaveError) as exc:
            QMessageBox.warning(self.window, "Could not restore backup", str(exc))
            return
        if errors:
            QMessageBox.warning(
                self.window,
                "Invalid backup",
                "\n".join(errors[:20]),
            )
            return
        self._push_card_undo()
        self.card = restored
        self.card.binary_dirty = self._compress(raw) != self._card_clean
        self._rebuild_card_tab(self.card)
        self._update_dirty_indicators()
        self._update_undo_actions()
        self._set_status(f"Restored card backup {os.path.basename(path)}.")

    def _guess_card_dir(self) -> str:
        if self.game_root is not None:
            candidate = self.game_root / "UserData" / "chara"
            if candidate.is_dir():
                return str(candidate)
        env = os.environ.get("SVS_CARD_DIR")
        if env and os.path.isdir(env):
            return env
        saved = self.editor_settings.value("last_card_dir", "")
        if saved and os.path.isdir(saved):
            return str(saved)
        root = self._detect_game_root(self.save_path)
        if root is not None:
            candidate = root / "UserData" / "chara"
            if candidate.is_dir():
                return str(candidate)
        return os.path.expanduser("~")

    def _card_folder_for_path(self, path: str) -> str:
        """Pick the browser folder for an opened card.

        Cards are commonly stored in ``chara/female`` and ``chara/male``.
        Opening one card should keep the whole ``chara`` folder in the browser
        instead of replacing the lists with only that card's subfolder.
        """
        folder = Path(path).resolve().parent
        if folder.name.lower() in ("female", "male", "futa", "futanari"):
            parent = folder.parent
            try:
                if any((parent / name).is_dir()
                       for name in ("female", "male")):
                    return str(parent)
            except OSError:
                pass
        root = self._guess_card_dir()
        if root:
            try:
                root_path = Path(root).resolve()
                if folder.is_relative_to(root_path):
                    return str(root_path)
            except (OSError, ValueError):
                pass
        return str(folder)

    def _get_clothing_catalog(self):
        if self._clothing_catalog is not None:
            return self._clothing_catalog
        if self.game_root is None:
            QMessageBox.warning(
                self.window, "No game folder",
                "Choose the game folder in Editor Settings first.",
            )
            return None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._set_status("Loading clothing lists…")
            QApplication.processEvents()
            self._clothing_catalog = ClothingCatalog.load(self.game_root)
        except Exception as exc:
            QMessageBox.critical(
                self.window, "Could not load clothing lists", str(exc)
            )
            return None
        finally:
            QApplication.restoreOverrideCursor()
        return self._clothing_catalog

    def show_character_clothes(self):
        if (not self.save or self._char_actor_index is None):
            return
        catalog = self._get_clothing_catalog()
        if catalog is None:
            return
        index = self._char_actor_index
        working = copy.deepcopy(self.save.actor(index))
        dialog = ClothingEditorDialog(
            self.window, working, catalog,
            include_mods=(self.mod_support
                          and self.enabled_mods.get("sardine_tail", False)),
            include_extra_outfits=(self.mod_support
                                   and self.enabled_mods.get("more_outfits", False)),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.modified:
            self._push_save_undo()
            self.save.actors[index] = working
            self.modified = True
            self.refresh_character_selector(index)
            self._update_dirty_indicators()
            self._update_undo_actions()
            self._set_status(f"Updated clothes for {working.name}.")

    def show_card_clothes(self):
        if self.card is None:
            return
        catalog = self._get_clothing_catalog()
        if catalog is None:
            return
        working = CharacterCard(
            path=self.card.path, binary=self.card.to_bytes()
        )
        dialog = ClothingEditorDialog(
            self.window, working, catalog,
            include_mods=(self.mod_support
                          and self.enabled_mods.get("sardine_tail", False)),
            include_extra_outfits=(self.mod_support
                                   and self.enabled_mods.get("more_outfits", False)),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.modified:
            self._push_card_undo()
            self.card = working
            self.card.binary_dirty = True
            self._update_dirty_indicators()
            self._update_undo_actions()
            self._set_status("Updated clothes in the card.")

    def show_sardine_data(self):
        if self.card is None:
            return
        working = CharacterCard(
            path=self.card.path, binary=self.card.to_bytes()
        )
        dialog = SardineDataDialog(self.window, working)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.modified:
            self._push_card_undo()
            self.card = working
            self.card.binary_dirty = True
            self._update_dirty_indicators()
            self._update_undo_actions()
            self._set_status("Updated Sardine data in the card.")

    def choose_card(self):
        if not self._confirm_card_discard():
            return
        initial = (os.path.dirname(self.card.path) if self.card
                   else self._guess_card_dir())
        path, _ = QFileDialog.getOpenFileName(
            self.window,
            "Open SVS character card",
            initial,
            "SVS character card (*.png);;All files (*)",
        )
        if not path:
            return
        self.load_card(path)

    def choose_card_folder(self):
        initial = self.card_folder or self._guess_card_dir()
        folder = QFileDialog.getExistingDirectory(
            self.window, "Choose character card folder", initial
        )
        if folder:
            self._populate_card_folder(folder)

    def _populate_card_folder(self, folder: str, select_path: str | None = None):
        self.card_folder = folder
        for card_list in self.card_lists.values():
            card_list.clear()
        self._thumbnail_queue.clear()
        base = Path(folder)
        try:
            files = sorted(base.rglob("*.png"))
        except OSError:
            files = []
        counts = {0: 0, 1: 0}
        skipped = 0
        for path in files:
            try:
                card = CharacterCard.load(path)
                sex = card.sex
            except (OSError, SaveError):
                skipped += 1
                continue
            if sex not in counts:
                skipped += 1
                continue
            label = card.name if card.name != "(unnamed)" else path.name
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, str(path))
            item.setToolTip(f"{label}\n{path}")
            self.card_lists[sex].addItem(item)
            self._thumbnail_queue.append(item)
            counts[sex] += 1
        self.card_list_tabs.setTabText(0, f"Females ({counts[1]})")
        self.card_list_tabs.setTabText(1, f"Males ({counts[0]})")
        target = select_path
        if target is None and self.card is not None:
            target = self.card.path
        self._select_card_in_list(target)
        message = f"Loaded {sum(counts.values())} card(s) from {folder}."
        if skipped:
            message += f" Skipped {skipped} invalid card file(s)."
        self._set_status(message)
        self._load_thumbnail_batch()

    def _load_thumbnail_batch(self):
        if not self._thumbnail_queue:
            return
        batch = self._thumbnail_queue[:8]
        del self._thumbnail_queue[:8]
        try:
            for item in batch:
                path = item.data(Qt.UserRole)
                pixmap = QPixmap(path)
                if not pixmap.isNull():
                    item.setIcon(QIcon(pixmap.scaled(
                        QSize(64, 89), Qt.KeepAspectRatio,
                        Qt.SmoothTransformation,
                    )))
        except RuntimeError:
            return
        if self._thumbnail_queue:
            QTimer.singleShot(0, self._load_thumbnail_batch)

    def _select_card_in_list(self, path: str | None):
        if not hasattr(self, "card_lists"):
            return
        self._loading_card_list = True
        try:
            normal = None
            if path:
                normal = os.path.normcase(os.path.abspath(path))
            for card_list in self.card_lists.values():
                card_list.clearSelection()
                if normal is None:
                    continue
                for index in range(card_list.count()):
                    item = card_list.item(index)
                    item_path = item.data(Qt.UserRole)
                    if item_path and os.path.normcase(
                        os.path.abspath(item_path)
                    ) == normal:
                        card_list.setCurrentItem(item)
                        card_list.scrollToItem(item)
                        self.card_list_tabs.setCurrentWidget(card_list)
                        return
        finally:
            self._loading_card_list = False

    def _card_list_selected(self, current: QListWidgetItem | None,
                            _previous: QListWidgetItem | None):
        if self._loading_card_list or current is None:
            return
        for card_list in self.card_lists.values():
            if card_list is not current.listWidget():
                self._loading_card_list = True
                try:
                    card_list.clearSelection()
                finally:
                    self._loading_card_list = False
        path = current.data(Qt.UserRole)
        if not isinstance(path, str):
            return
        if self.card is not None and os.path.abspath(path) == os.path.abspath(
            self.card.path
        ):
            return
        if not self._confirm_card_discard():
            self._select_card_in_list(self.card.path if self.card else None)
            return
        self.load_card(path, from_list=True)

    def load_card(self, path: str, from_list: bool = False):
        try:
            card = CharacterCard.load(path)
        except (OSError, SaveError) as exc:
            QMessageBox.critical(self.window, "Could not open card", str(exc))
            return
        if self._ui_state_enabled():
            self.editor_settings.setValue(
                "last_card_dir", os.path.dirname(os.path.abspath(path))
            )
        self._remember_recent_file(path)
        self._card_undo.clear()
        self._card_redo.clear()
        self._card_clean = self._compress(card.to_bytes())
        card.binary_dirty = False
        self._rebuild_card_tab(card)
        if not from_list:
            folder = self._card_folder_for_path(path)
            if self.card_folder != folder:
                self._populate_card_folder(folder, select_path=path)
        self._select_card_in_list(path)
        self.tabs.setCurrentWidget(self.cards_tab)
        self._update_dirty_indicators()
        self._update_undo_actions()
        self._set_status(f"Loaded character card {path}.")

    def save_card(self):
        card = self.card
        if card is None:
            return
        if not self._validate_card_for_write():
            return
        try:
            card.save(card.path)
        except (OSError, SaveError) as exc:
            QMessageBox.critical(self.window, "Could not save card", str(exc))
            return
        self._card_clean = self._compress(card.to_bytes())
        self._update_dirty_indicators()
        self._update_undo_actions()
        self._set_status(f"Saved character card {card.path} (backup created).")

    def save_card_as(self):
        card = self.card
        if card is None:
            return
        if not self._validate_card_for_write():
            return
        initial = card.path or os.path.join(self._guess_card_dir(), "card.png")
        path, _ = QFileDialog.getSaveFileName(
            self.window,
            "Save SVS character card",
            initial,
            "SVS character card (*.png);;All files (*)",
        )
        if not path:
            return
        try:
            card.save(path, backup=True)
        except (OSError, SaveError) as exc:
            QMessageBox.critical(self.window, "Could not save card", str(exc))
            return
        self._card_clean = self._compress(card.to_bytes())
        if self._ui_state_enabled():
            self.editor_settings.setValue(
                "last_card_dir", os.path.dirname(os.path.abspath(card.path))
            )
        self._remember_recent_file(card.path)
        self._update_dirty_indicators()
        self._update_undo_actions()
        self._set_status(f"Saved character card {card.path}.")

    def save_file_as(self):
        if self.tabs.currentWidget() is self.cards_tab and self.card is not None:
            self.save_card_as()
            return
        if not self.save:
            return
        if not self._validate_save_for_write():
            return
        initial = self.save_path or os.path.join(self._guess_dir(), "edited.dat")
        path, _ = QFileDialog.getSaveFileName(
            self.window, "Save as", initial, "SVS save (*.dat);;All files (*)"
        )
        if not path:
            return
        try:
            self.save.save(path, backup=True)
        except (OSError, SaveError) as exc:
            QMessageBox.critical(self.window, "Could not save", str(exc))
            return
        self.save_path = path
        if self._ui_state_enabled():
            self.editor_settings.setValue(
                "last_save_dir", os.path.dirname(os.path.abspath(path))
            )
        self._remember_recent_file(path)
        self.modified = False
        self._save_clean = self._compress(self.save.to_bytes())
        self._update_dirty_indicators()
        self._set_status(f"Saved {path}")

    def export_json(self):
        if not self.save:
            return
        path, _ = QFileDialog.getSaveFileName(
            self.window, "Export save as JSON", "", "JSON (*.json);;All files (*)"
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(dump_save(self.save), handle, ensure_ascii=False, indent=2)
        except OSError as exc:
            QMessageBox.critical(self.window, "Could not export", str(exc))
            return
        self._set_status(f"Exported {path}")

    # -- subjects -----------------------------------------------------------

    def _refresh_subjects(self):
        self.subjects.clear()
        self.subject_items.clear()
        if not self.save:
            return
        world = self.save
        name = world.world_name or "(no world name)"
        week, day = world.day
        when = f" — week {week}, day {day}" if week or day else ""
        world_item = QTreeWidgetItem([f"World: {name}{when}", "world"])
        world_item.setData(0, Qt.UserRole, 0)
        self.subjects.addTopLevelItem(world_item)
        self.subject_items[id(world_item)] = ("world", None)

        for actor in world.actors:
            prefix = "★ PC  " if actor.is_pc else "     "
            sex = ""
            if actor.sex == 1:
                sex = " ♀"
            elif actor.sex == 0:
                sex = " ♂"
            item = QTreeWidgetItem([prefix + actor.name + sex, "character"])
            item.setData(0, Qt.UserRole, actor.index + 1)
            world_item.addChild(item)
            self.subject_items[id(item)] = ("actor", actor.index)
        world_item.setExpanded(True)
        self.subjects.setCurrentItem(world_item)
        self.subjects.scrollToItem(world_item)

    def on_subject_select(self):
        items = self.subjects.selectedItems()
        if not items:
            return
        item = items[0]
        value = item.data(0, Qt.UserRole)
        if value is None:
            return
        if value == 0:
            self._show_subject("world", ("world",))
        else:
            index = int(value) - 1
            self._show_subject("actor", ("actors", index), index)

    # -- data tree ----------------------------------------------------------

    def _show_subject(self, kind: str, path: tuple, actor_index: int | None = None):
        if not self.save:
            return
        self._current_subject = (kind, path, actor_index)
        self.tree.clear()
        self.row_nodes.clear()
        self.search_edit.clear()

        if kind == "world":
            node = self.save.world_node
            label = "World"
            self._build_world_quick_edit()
        else:
            actor = self.save.actor(actor_index if actor_index is not None else 0)
            node = actor.msg_node
            label = actor.name + (" (PC)" if actor.is_pc else "")
            self._build_actor_quick_edit(actor)

        root = self._create_item(None, label, node, path)
        self._populate_children(root, node, path)
        root.setExpanded(True)
        self.tree.setCurrentItem(root)
        self._set_detail(node, path)
        QTimer.singleShot(0, self._fit_quick_widget)

    def _create_item(self, parent: QTreeWidgetItem | None, key, node: MsgNode, path: tuple) -> QTreeWidgetItem:
        if node.kind in ("map", "array"):
            preview = f"{len(node.pairs or node.items or [])} item(s)"
        else:
            preview = _pretty(node.to_python())
        item = QTreeWidgetItem([str(key), preview, _kind(node)])
        if parent is None:
            self.tree.addTopLevelItem(item)
        else:
            parent.addChild(item)
        self.row_nodes[id(item)] = (node, path, item)
        if node.kind in ("map", "array"):
            QTreeWidgetItem(item, ["…", "", ""])
        return item

    def _populate_children(self, item: QTreeWidgetItem, node: MsgNode, path: tuple):
        # Remove placeholder children, if any.
        while item.childCount():
            item.removeChild(item.child(0))
        for key, child in node.children():
            self._create_item(item, key, child, path + (key,))

    def on_tree_expanded(self, item: QTreeWidgetItem):
        entry = self.row_nodes.get(id(item))
        if not entry:
            return
        node, path, _ = entry
        if item.childCount() == 1 and item.child(0).text(0) == "…":
            self._populate_children(item, node, path)
            self._mark_matches()

    def on_tree_select(self):
        items = self.tree.selectedItems()
        if not items:
            return
        entry = self.row_nodes.get(id(items[0]))
        if entry:
            node, path, _ = entry
            self._set_detail(node, path)

    def on_tree_double_click(self, item: QTreeWidgetItem, _column: int):
        entry = self.row_nodes.get(id(item))
        if not entry:
            return
        node, path, _ = entry
        if node.kind in ("map", "array", "bin", "ext"):
            item.setExpanded(not item.isExpanded())
            if item.isExpanded():
                self.on_tree_expanded(item)
            return
        self.edit_node(node, path)

    def _set_detail(self, node: MsgNode, path: tuple):
        text = json.dumps(node.to_python(), ensure_ascii=False, indent=2)
        if len(text) > 20000:
            text = text[:20000] + "\n… (truncated for display)"
        self.detail_text.setPlainText(text)

    def edit_selected(self):
        items = self.tree.selectedItems()
        if not items:
            return
        entry = self.row_nodes.get(id(items[0]))
        if not entry:
            return
        node, path, _ = entry
        if node.kind in ("map", "array", "bin", "ext"):
            QMessageBox.information(
                self.window,
                "Not a scalar",
                "Select a text, number, boolean or null field to edit.\n"
                "Container values are edited through their children.",
            )
            return
        self.edit_node(node, path)

    def edit_node(self, node: MsgNode, path: tuple):
        def apply(value):
            self._push_save_undo()
            try:
                node.set_value([], value)
            except SaveError as exc:
                raise SaveError(str(exc)) from exc
            self._mark_save_modified()
            self._refresh_row(node)
            self._set_detail(node, path)
            if path and path[-1] == "isPC":
                self.save.sync_pc_flags()
                self._refresh_subjects()
                if path[0] == "actors":
                    self._select_actor(path[1])
            self._set_status(f"Edited {_path_text(path)}")

        dialog = ValueDialog(self.window, node, path, apply)
        dialog.exec()

    def _refresh_row(self, node: MsgNode):
        for row_node, _path, item in self.row_nodes.values():
            if row_node is node:
                value = node.to_python()
                preview = (
                    f"{len(value)} item(s)"
                    if isinstance(value, (dict, list))
                    else _pretty(value)
                )
                item.setText(1, preview)
                item.setText(2, _kind(node))
                return

    # -- search -------------------------------------------------------------

    def _mark_matches(self):
        query = self.search_edit.text().strip().casefold()
        for _node, _path, item in self.row_nodes.values():
            if not query:
                item.setBackground(0, QBrush())
                item.setBackground(1, QBrush())
                item.setBackground(2, QBrush())
                continue
            text = " ".join(item.text(i) for i in range(3)).casefold()
            if query in text:
                brush = QBrush(
                    QColor(
                        "#5c4d00" if _is_dark_palette(self.tree) else "#fff2b2"
                    )
                )
                item.setBackground(0, brush)
                item.setBackground(1, brush)
                item.setBackground(2, brush)
            else:
                item.setBackground(0, QBrush())
                item.setBackground(1, QBrush())
                item.setBackground(2, QBrush())

    def find_next(self):
        query = self.search_edit.text().strip().casefold()
        if not query:
            return
        for i in range(self.tree.topLevelItemCount()):
            self._load_all(self.tree.topLevelItem(i))
        matches = []
        for _node, _path, item in self.row_nodes.values():
            text = " ".join(item.text(i) for i in range(3)).casefold()
            if query in text:
                matches.append(item)
        if not matches:
            self._set_status(f"No loaded value matches {self.search_edit.text()!r}.")
            return
        self._search_index = (self._search_index + 1) % len(matches)
        item = matches[self._search_index]
        parent = item.parent()
        while parent is not None:
            parent.setExpanded(True)
            self.on_tree_expanded(parent)
            parent = parent.parent()
        self.tree.setCurrentItem(item)
        self.tree.scrollToItem(item)
        self._set_status(f"Match {self._search_index + 1} of {len(matches)}.")

    def _load_all(self, item: QTreeWidgetItem):
        self.on_tree_expanded(item)
        for i in range(item.childCount()):
            self._load_all(item.child(i))

    # -- quick edits --------------------------------------------------------

    def _clear_quick(self):
        if self.quick_widget.layout() is not None:
            _clear_layout(self.quick_widget.layout())
        self.quick_widget.setMinimumHeight(0)
        self._quick_fields.clear()
        self._quick_actor = None
        self.quick_scroll.verticalScrollBar().setValue(0)

    def _fit_quick_widget(self):
        layout = self.quick_widget.layout()
        if layout is None:
            return
        layout.activate()
        self.quick_widget.setMinimumHeight(layout.sizeHint().height())

    def _add_group(self, text: str):
        layout = self.quick_widget.layout()
        label = QLabel(text)
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        layout.addWidget(_separator())
        layout.addWidget(label)

    def _add_field(self, key: str, label: str, value) -> QLineEdit:
        container = QWidget()
        container.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        label_widget = QLabel(label)
        label_widget.setMinimumWidth(115)
        edit = QLineEdit(str(value))
        row.addWidget(label_widget)
        row.addWidget(edit, 1)
        self.quick_widget.layout().addWidget(container)
        self._quick_fields[key] = edit
        return edit

    def _add_check(self, key: str, label: str, value: bool) -> QCheckBox:
        check = QCheckBox(label)
        check.setChecked(bool(value))
        self.quick_widget.layout().addWidget(check)
        self._quick_fields[key] = check
        return check

    def _add_buttons(self, actor: ActorRecord | None):
        container = QWidget()
        container.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 8, 0, 0)
        row.setSpacing(6)
        apply_button = QPushButton("Apply")
        apply_button.clicked.connect(lambda: self._apply_quick(False))
        row.addWidget(apply_button)
        apply_save = QPushButton("Apply + save")
        apply_save.clicked.connect(lambda: self._apply_quick(True))
        row.addWidget(apply_save)
        if actor is not None:
            max_button = QPushButton("Max stats")
            max_button.clicked.connect(self._max_actor_stats)
            row.addWidget(max_button)
        row.addStretch(1)
        self.quick_widget.layout().addWidget(container)
        self.quick_widget.layout().addStretch(1)

    def _build_world_quick_edit(self):
        self._clear_quick()
        if not self.save:
            return
        world = self.save.world
        data_count = world.get("dataCount") or {}
        self.quick_title.setText("World quick edits")
        self.quick_hint.setText("Basic information shown in the save/load screen.")
        self._add_field("WorldName", "Save Data Name", world.get("WorldName", ""))
        self._add_field("Memo", "Note", world.get("Memo", ""))
        self._add_field("Week", "Week", data_count.get("Week", 0))
        self._add_field("Day", "Day", data_count.get("Day", 0))
        self._add_buttons(None)
        self._fit_quick_widget()

    def _stat_entries(self, actor: ActorRecord):
        cgp = actor.charas_game_param
        base = cgp.get("baseParameter") or {}
        params = base.get("SaveParam") or {}
        memory = cgp.get("memory") or {}
        counts = memory.get("countParam") or {}
        return base, params, counts

    def _build_actor_quick_edit(self, actor: ActorRecord):
        self._clear_quick()
        self._quick_actor = actor
        self.quick_title.setText(f"Quick edits — {actor.name}")
        pc = ", PC" if actor.is_pc else ""
        self.quick_hint.setText(f"Index {actor.index}{pc}. Numbers are clamped by the game later if too large.")

        favor_button = QPushButton("Favour points…")
        favor_button.clicked.connect(self.open_favor_dialog)
        self.quick_widget.layout().addWidget(favor_button)

        human = actor.human_parameter
        _base, params, counts = self._stat_entries(actor)

        self._add_group("Name")
        self._add_field("name.first", "First name", human.get("firstname", ""))
        self._add_field("name.last", "Last name", human.get("lastname", ""))

        self._add_group("Base Parameters")
        for key, label in [
            ("Stamina", "Strength"), ("Conversation", "Speech"),
            ("Study", "Academics"), ("Living", "Lifestyle"), ("JobPoint", "Job Points"),
        ]:
            self._add_field(f"base.{key}", label, params.get(key, 0))
        for key, label in [
            ("StaminaLV", "Strength LV"), ("ConversationLV", "Speech LV"),
            ("StudyLV", "Academics LV"), ("LivingLV", "Lifestyle LV"),
            ("JobPointLV", "Job Points LV"),
        ]:
            self._add_field(f"base.{key}", label, params.get(key, 0))

        self._add_group("Record")
        for key, label in [
            ("kissCount", "Kisses"), ("hCounter", "Total Sex"),
            ("hCharaNum", "Sex Partners"), ("loverCount", "Partners"),
            ("rejectedCount", "Rejections"), ("contestWinCount", "Wins Over Someone"),
        ]:
            self._add_field(f"mem.{key}", label, counts.get(key, 0))

        self._add_group("Virginity")
        for key, label in [
            ("isVirgin", "Virgin"), ("isMaleVirgin", "Male Virgin"),
            ("isAnalVirgin", "Anal Virgin"), ("isMaleAnalVirgin", "Male Anal Virgin"),
        ]:
            self._add_check(key, label, bool(actor.charas_game_param.get(key, False)))

        self._add_buttons(actor)
        self._fit_quick_widget()

    def _apply_quick(self, save_after: bool):
        if not self.save:
            return
        if self._quick_actor is None:
            self._apply_world_quick(save_after)
        else:
            self._apply_actor_quick(save_after)

    def _apply_world_quick(self, save_after: bool):
        if not self.save:
            return
        self._push_save_undo()
        try:
            self.save.set(("world", "WorldName"), self._quick_fields["WorldName"].text())
            self.save.set(("world", "Memo"), self._quick_fields["Memo"].text())
            self.save.set(("world", "dataCount", "Week"), int(self._quick_fields["Week"].text()))
            self.save.set(("world", "dataCount", "Day"), int(self._quick_fields["Day"].text()))
        except (SaveError, ValueError) as exc:
            QMessageBox.warning(self.window, "Invalid world data", str(exc))
            return
        self._mark_save_modified()
        self._refresh_subjects()
        self._show_subject("world", ("world",))
        self._set_status("World information updated.")
        if save_after:
            self.save_file()

    def _apply_actor_quick(self, save_after: bool):
        if not self.save or self._quick_actor is None:
            return
        actor = self._quick_actor
        self._push_save_undo()
        try:
            if "name.first" in self._quick_fields or "name.last" in self._quick_fields:
                current = actor.human_parameter
                first = (
                    self._quick_fields["name.first"].text()
                    if "name.first" in self._quick_fields
                    else current.get("firstname", "")
                )
                last = (
                    self._quick_fields["name.last"].text()
                    if "name.last" in self._quick_fields
                    else current.get("lastname", "")
                )
                actor.set_real_name(last, first)
            for key, field in self._quick_fields.items():
                if key.startswith("name."):
                    continue
                if key.startswith("base."):
                    actor.msg_node.set_value(
                        ["charasGameParam", "baseParameter", "SaveParam", key[5:]],
                        int(field.text()),
                    )
                elif key.startswith("mem."):
                    actor.msg_node.set_value(
                        ["charasGameParam", "memory", "countParam", key[4:]],
                        int(field.text()),
                    )
                elif key in ("isVirgin", "isMaleVirgin", "isAnalVirgin", "isMaleAnalVirgin"):
                    actor.msg_node.set_value(["charasGameParam", key], field.isChecked())
        except (SaveError, ValueError) as exc:
            QMessageBox.warning(self.window, "Invalid character data", str(exc))
            return
        self._mark_save_modified()
        self._refresh_subjects()
        self._select_actor(actor.index)
        self._show_subject("actor", ("actors", actor.index), actor.index)
        self._set_status(f"Updated {actor.name}.")
        if save_after:
            self.save_file()

    def _max_actor_stats(self):
        if not self.save or self._quick_actor is None:
            return
        actor = self._quick_actor
        self._push_save_undo()
        try:
            for key in ("Stamina", "Conversation", "Study", "Living", "JobPoint"):
                actor.msg_node.set_value(
                    ["charasGameParam", "baseParameter", "SaveParam", key], 999
                )
            for key in ("StaminaLV", "ConversationLV", "StudyLV", "LivingLV", "JobPointLV"):
                actor.msg_node.set_value(
                    ["charasGameParam", "baseParameter", "SaveParam", key], 9
                )
        except SaveError as exc:
            QMessageBox.warning(self.window, "Could not update stats", str(exc))
            return
        self._mark_save_modified()
        self._refresh_subjects()
        self._select_actor(actor.index)
        self._show_subject("actor", ("actors", actor.index), actor.index)
        self._set_status(f"Maxed base stats for {actor.name}.")

    def _select_actor(self, index: int):
        for top in range(self.subjects.topLevelItemCount()):
            root = self.subjects.topLevelItem(top)
            for i in range(root.childCount()):
                item = root.child(i)
                if item.data(0, Qt.UserRole) == index + 1:
                    self.subjects.setCurrentItem(item)
                    return

    # -- misc ---------------------------------------------------------------

    def copy_path(self):
        items = self.tree.selectedItems()
        if not items:
            return
        entry = self.row_nodes.get(id(items[0]))
        if entry:
            QApplication.clipboard().setText(_path_text(entry[1]))
            self._set_status("Path copied to clipboard.")

    def copy_value(self):
        items = self.tree.selectedItems()
        if not items:
            return
        entry = self.row_nodes.get(id(items[0]))
        if entry:
            QApplication.clipboard().setText(
                json.dumps(entry[0].to_python(), ensure_ascii=False)
            )
            self._set_status("Value copied to clipboard.")

    def about(self):
        QMessageBox.information(
            self.window,
            "About",
            f"SVS Save Editor v{APP_VERSION}\n\n"
            "Save/Card editor for Summer Vacation Scramble, powered by Python and PyQt6.\n"
            "Always keep a backup before loading an edited save.",
        )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Qt editor for SVS save files")
    parser.add_argument("save", nargs="?", help="save .dat to open")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv[:1])
    app.setApplicationName("SVS Save Editor")
    apply_color_theme(
        app, _prefer_system_theme(QSettings("SVS_SaveEditor", "SVS_SaveEditor"))
    )
    if ICON_FILE.is_file():
        app.setWindowIcon(QIcon(str(ICON_FILE)))
    controller = SaveEditorApp(UI_FILE, args.save)
    controller.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

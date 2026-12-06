from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QFileDialog
    from svs_save_gui import (
        AllTraitsDialog, ClothingEditorDialog, FavorabilityDialog, RecordDialog,
        SardineDataDialog, SaveEditorApp, UI_FILE,
    )
    from svs_save import CharacterCard, WorldSave

    HAS_QT = True
except Exception:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, "PySide6 is not installed")
class QtSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_ui_loads(self):
        controller = SaveEditorApp(UI_FILE)
        try:
            self.assertIsNotNone(controller.subjects)
            self.assertIsNotNone(controller.tree)
            self.assertIsNotNone(controller.quick_widget)
            self.assertEqual(controller.subjects.columnCount(), 2)
            for key in ("more_outfits", "sardine_tail", "sardine_head"):
                self.assertIn(key, controller.mod_checks)
            self.assertEqual(controller.tree.columnCount(), 3)
            self.assertEqual(controller.tabs.count(), 6)
            self.assertIsNotNone(controller.cards_tab)
            self.assertIsNotNone(controller.open_card_button)
            self.assertIsNotNone(controller.card_path_label)
            self.assertIsNotNone(controller.card_preview)
            self.assertIsNotNone(controller.char_preview)
            self.assertIsNotNone(controller.world_name_edit)
            self.assertIsNotNone(controller.recent_menu)
            self.assertEqual(controller.favor_editor.table.columnCount(), 7)
            self.assertEqual(controller.action_apply.shortcut().toString(),
                             "Ctrl+Return")
            self.assertEqual(controller.action_apply_save.shortcut().toString(),
                             "Ctrl+Shift+Return")
        finally:
            controller.window.close()

    def test_system_theme_setting(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QWidget
        from svs_save_gui import (
            PREFER_SYSTEM_THEME_KEY,
            _is_dark_palette,
            _prefer_system_theme,
        )

        with tempfile.TemporaryDirectory() as folder:
            settings = QSettings(
                os.path.join(folder, "test.ini"), QSettings.IniFormat
            )
            self.assertTrue(_prefer_system_theme(settings))
            settings.setValue(PREFER_SYSTEM_THEME_KEY, "false")
            self.assertFalse(_prefer_system_theme(settings))
            settings.setValue(PREFER_SYSTEM_THEME_KEY, "true")
            self.assertTrue(_prefer_system_theme(settings))

        widget = QWidget()
        palette = widget.palette()
        palette.setColor(QPalette.Window, QColor("#1e1e1e"))
        widget.setPalette(palette)
        self.assertTrue(_is_dark_palette(widget))
        palette.setColor(QPalette.Window, QColor("#f5f5f5"))
        widget.setPalette(palette)
        self.assertFalse(_is_dark_palette(widget))

    def test_system_theme_toggle_is_windows_only(self):
        controller = SaveEditorApp(UI_FILE)
        try:
            if sys.platform == "win32":
                self.assertTrue(
                    hasattr(controller, "prefer_system_theme_check")
                )
            else:
                self.assertFalse(
                    hasattr(controller, "prefer_system_theme_check")
                )
        finally:
            controller.window.close()

    def test_apply_color_theme_ignores_non_windows(self):
        if sys.platform == "win32":
            self.skipTest("Windows applies the real theme switch")
        from svs_save_gui import apply_color_theme

        before = self.app.style().name()
        apply_color_theme(self.app, True)
        self.assertEqual(self.app.style().name(), before)

    def test_open_and_show_world(self):
        from tests.test_svs_save import GAME_SAVE_DIR

        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        controller = SaveEditorApp(UI_FILE, path)
        try:
            self.assertIsNotNone(controller.save)
            self.assertEqual(controller.subjects.topLevelItemCount(), 1)
            self.assertGreater(controller.subjects.topLevelItem(0).childCount(), 0)
            self.assertEqual(controller.tree.topLevelItem(0).text(0), "World")
            self.assertGreater(len(controller.char_fields), 0)
            self.assertIn("job", controller.char_fields)
            self.assertIn("fangs", controller.char_fields)
            self.assertIsNotNone(controller.char_preview.pixmap())
            self.assertFalse(controller.char_preview.pixmap().isNull())
            self.assertEqual(
                controller.world_name_edit.text(), controller.save.world_name
            )
        finally:
            controller.window.close()

    def test_birthday_day_limit_follows_month(self):
        import glob
        from tests.test_svs_save import GAME_CARD_DIR

        cards = sorted(glob.glob(os.path.join(GAME_CARD_DIR, "*.png")))
        if not cards:
            self.skipTest("no character cards are available")
        controller = SaveEditorApp(UI_FILE)
        try:
            controller.load_card(cards[0])
            self.app.processEvents()
            month = controller.card_fields["birth_month"]
            day = controller.card_fields["birth_day"]
            day.setValue(31)
            month.setValue(2)
            self.assertEqual(day.maximum(), 29)
            self.assertEqual(day.value(), 29)
            month.setValue(4)
            self.assertEqual(day.maximum(), 30)
            month.setValue(1)
            self.assertEqual(day.maximum(), 31)
        finally:
            controller.window.close()

    def test_card_editor_does_not_touch_save(self):
        import glob
        from tests.test_svs_save import GAME_CARD_DIR, GAME_SAVE_DIR

        cards = sorted(glob.glob(os.path.join(GAME_CARD_DIR, "*.png")))
        save_source = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not cards or not os.path.isfile(save_source):
            self.skipTest("character cards or auto.dat are not available")
        with tempfile.TemporaryDirectory() as tmp:
            card_path = os.path.join(tmp, "card.png")
            save_path = os.path.join(tmp, "save.dat")
            shutil.copyfile(cards[0], card_path)
            shutil.copyfile(save_source, save_path)
            controller = SaveEditorApp(UI_FILE, save_path)
            try:
                before = WorldSave.load(save_path).actor(0).human_parameter["firstname"]
                controller.load_card(card_path)
                self.app.processEvents()
                self.assertIn("Job", controller.card_fields)
                self.assertIsNotNone(controller.card_preview.pixmap())
                self.assertFalse(controller.card_preview.pixmap().isNull())
                controller.card_fields["first"].setText("CardOnly")
                controller.card_fields["Job"].setCurrentIndex(
                    controller.card_fields["Job"].findData(6)
                )
                controller.card_fields["isVirgin"].setChecked(False)
                controller.card_fields["isMaleVirgin"].setChecked(False)
                controller._apply_card_tab(False)
                controller.save_card()

                saved_card = CharacterCard.load(card_path)
                self.assertEqual(saved_card.human_parameter["firstname"], "CardOnly")
                self.assertEqual(saved_card.human_game_parameter["job"], 6)
                self.assertFalse(saved_card.human_game_parameter["isVirgin"])
                self.assertFalse(saved_card.human_game_parameter["isMaleVirgin"])
                saved_save = WorldSave.load(save_path)
                self.assertEqual(
                    saved_save.actor(0).human_parameter["firstname"], before
                )
            finally:
                controller.window.close()

    def test_dropped_save_and_card_are_loaded(self):
        import glob
        from PySide6.QtCore import QMimeData, QUrl
        from tests.test_svs_save import GAME_CARD_DIR, GAME_SAVE_DIR

        cards = sorted(glob.glob(os.path.join(GAME_CARD_DIR, "*.png")))
        save_source = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not cards or not os.path.isfile(save_source):
            self.skipTest("character cards or auto.dat are not available")
        with tempfile.TemporaryDirectory() as tmp:
            card_path = os.path.join(tmp, "card.png")
            save_path = os.path.join(tmp, "save.dat")
            shutil.copyfile(cards[0], card_path)
            shutil.copyfile(save_source, save_path)
            controller = SaveEditorApp(UI_FILE)
            try:
                mime = QMimeData()
                mime.setUrls([QUrl.fromLocalFile(save_path),
                              QUrl.fromLocalFile(card_path)])
                paths = controller._drop_paths(mime)
                self.assertEqual(paths, [save_path, card_path])
                controller.handle_dropped_files(paths)
                self.assertIsNotNone(controller.save)
                self.assertIsNotNone(controller.card)
                self.assertEqual(controller.save_path, save_path)
                self.assertEqual(controller.card.path, card_path)
            finally:
                controller.window.close()

    def test_blackmail_updates_both_sides(self):
        from tests.test_svs_save import GAME_SAVE_DIR

        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        controller = SaveEditorApp(UI_FILE, path)
        try:
            actor = controller.save.actor(0)
            controller._set_blackmail(actor, [2], [3], True)
            memory = actor.charas_game_param["memory"]
            self.assertEqual(memory["activeWeaks"], [2])
            self.assertEqual(memory["passiveWeaks"], [3])
            self.assertIn(0, controller.save.actor(2).charas_game_param[
                "memory"]["passiveWeaks"])
            self.assertIn(0, controller.save.actor(3).charas_game_param[
                "memory"]["activeWeaks"])

            controller._set_blackmail(actor, [], [3], True)
            self.assertEqual(actor.charas_game_param["memory"]["activeWeaks"], [])
            self.assertNotIn(0, controller.save.actor(2).charas_game_param[
                "memory"]["passiveWeaks"])
        finally:
            controller.window.close()

    def test_undo_redo_save_and_card(self):
        import glob
        from tests.test_svs_save import GAME_CARD_DIR, GAME_SAVE_DIR

        cards = sorted(glob.glob(os.path.join(GAME_CARD_DIR, "*.png")))
        save_source = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not cards or not os.path.isfile(save_source):
            self.skipTest("character cards or auto.dat are not available")
        with tempfile.TemporaryDirectory() as tmp:
            save_path = os.path.join(tmp, "save.dat")
            card_path = os.path.join(tmp, "card.png")
            shutil.copyfile(save_source, save_path)
            shutil.copyfile(cards[0], card_path)
            controller = SaveEditorApp(UI_FILE, save_path)
            try:
                controller.tabs.setCurrentWidget(controller.characters_tab)
                self.app.processEvents()
                stamina = controller.char_fields["base.Stamina"]
                original = stamina.value()
                stamina.setValue(original + 1)
                controller._apply_character_tab(False)
                self.assertTrue(controller.modified)

                controller.undo_active()
                self.assertEqual(controller.char_fields["base.Stamina"].value(),
                                 original)
                self.assertFalse(controller.modified)
                controller.redo_active()
                self.assertEqual(controller.char_fields["base.Stamina"].value(),
                                 original + 1)

                controller.load_card(card_path)
                controller.tabs.setCurrentWidget(controller.cards_tab)
                self.app.processEvents()
                original_first = controller.card_fields["first"].text()
                controller.card_fields["first"].setText("UndoTest")
                controller._apply_card_tab(False)
                self.assertTrue(controller.card.binary_dirty)
                controller.undo_active()
                self.assertEqual(controller.card_fields["first"].text(),
                                 original_first)
                controller.redo_active()
                self.assertEqual(controller.card_fields["first"].text(),
                                 "UndoTest")
            finally:
                controller.window.close()

    def test_open_card_keeps_both_sex_lists(self):
        import glob
        from tests.test_svs_save import GAME_CARD_DIR

        cards = sorted(glob.glob(
            os.path.join(os.path.dirname(GAME_CARD_DIR), "**", "*.png"),
            recursive=True,
        ))
        female = male = None
        for path in cards:
            try:
                sex = CharacterCard.load(path).sex
            except Exception:
                continue
            if sex == 1 and female is None:
                female = path
            elif sex == 0 and male is None:
                male = path
            if female and male:
                break
        if not female or not male:
            self.skipTest("both male and female cards are needed")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "chara"
            (root / "female").mkdir(parents=True)
            (root / "male").mkdir(parents=True)
            female_path = root / "female" / "card.png"
            male_path = root / "male" / "card.png"
            shutil.copyfile(female, female_path)
            shutil.copyfile(male, male_path)
            controller = SaveEditorApp(UI_FILE)
            try:
                controller.load_card(str(female_path))
                self.assertGreaterEqual(controller.card_female_list.count(), 1)
                self.assertGreaterEqual(controller.card_male_list.count(), 1)
                controller.load_card(str(male_path))
                self.assertGreaterEqual(controller.card_female_list.count(), 1)
                self.assertGreaterEqual(controller.card_male_list.count(), 1)
                self.assertEqual(
                    os.path.abspath(controller.card.path),
                    os.path.abspath(male_path),
                )
            finally:
                controller.window.close()

    def test_game_folder_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Game"
            save_dir = root / "UserData" / "save" / "game"
            card_dir = root / "UserData" / "chara"
            save_dir.mkdir(parents=True)
            card_dir.mkdir(parents=True)
            controller = SaveEditorApp(UI_FILE)
            try:
                self.assertEqual(
                    controller._normalize_game_root(save_dir), root
                )
                controller._set_game_root(root)
                self.assertEqual(controller.game_root, root)
                self.assertEqual(controller._guess_dir(), str(save_dir))
                self.assertEqual(controller._guess_card_dir(), str(card_dir))
                self.assertEqual(controller.game_path_edit.text(), str(root))
                self.assertGreaterEqual(
                    controller.card_list_tabs.parentWidget().minimumWidth(), 260
                )
                controller._detect_game_root = lambda *args, **kwargs: None
                controller.auto_detect_game_folder()
                self.assertEqual(controller.game_root, root)
                self.assertEqual(controller.game_path_edit.text(), str(root))
            finally:
                controller.window.close()

    def test_sardine_data_dialog(self):
        from tests.test_svs_save import SARDINE_CARD
        if not os.path.isfile(SARDINE_CARD):
            self.skipTest("SardineHead test card is not available")
        controller = SaveEditorApp(UI_FILE)
        try:
            controller.load_card(SARDINE_CARD)
            self.assertTrue(controller.sardine_card_button.isEnabled())
            dialog = SardineDataDialog(controller.window, controller.card)
            try:
                self.assertEqual(len(dialog.archives), 1)
                self.assertGreaterEqual(len(dialog.textures), 1)
                self.assertIsNotNone(dialog.archives[0].head_modifications)
                self.assertIsNotNone(dialog.archives[0].tail_modifications)
            finally:
                dialog.close()
        finally:
            controller.window.close()

    def test_sardine_data_editing(self):
        from tests.test_svs_save import SARDINE_CARD
        if not os.path.isfile(SARDINE_CARD):
            self.skipTest("SardineHead test card is not available")
        controller = SaveEditorApp(UI_FILE)
        try:
            controller.load_card(SARDINE_CARD)
            working = CharacterCard(
                path=controller.card.path,
                binary=controller.card.to_bytes(),
            )
            dialog = SardineDataDialog(controller.window, working)
            try:
                head = json.loads(dialog.head_view.toPlainText())
                head["_editor_test"] = {"IntValues": {"Test": 1}}
                dialog.head_view.setPlainText(json.dumps(head))
                dialog.apply_changes()
                self.assertTrue(dialog.modified)
                edited = working.sardine_archives()[0].head_modifications
                self.assertEqual(
                    edited["_editor_test"], {"IntValues": {"Test": 1}}
                )
                self.assertEqual(working.validate()[0], [])
            finally:
                dialog.close()
        finally:
            controller.window.close()

    def test_sardine_texture_replacement(self):
        from tests.test_svs_save import SARDINE_CARD
        if not os.path.isfile(SARDINE_CARD):
            self.skipTest("SardineHead test card is not available")
        controller = SaveEditorApp(UI_FILE)
        try:
            controller.load_card(SARDINE_CARD)
            working = CharacterCard(
                path=controller.card.path,
                binary=controller.card.to_bytes(),
            )
            dialog = SardineDataDialog(controller.window, working)
            png = base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
                "AAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
            )
            fd, path = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            with open(path, "wb") as handle:
                handle.write(png)
            try:
                with patch.object(
                    QFileDialog, "getOpenFileName",
                    return_value=(path, "PNG image (*.png)"),
                ):
                    dialog.texture_list.setCurrentRow(0)
                    dialog.replace_texture()
                dialog.apply_changes()
                self.assertTrue(dialog.modified)
                archive = working.sardine_archives()[0]
                new_hash = hashlib.sha256(png).hexdigest().upper()
                self.assertTrue(any(
                    name.endswith(new_hash) for name in archive.textures
                ))
            finally:
                os.unlink(path)
                dialog.close()
        finally:
            controller.window.close()

    def test_character_job_and_fangs(self):
        from tests.test_svs_save import GAME_SAVE_DIR
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        controller = SaveEditorApp(UI_FILE, path)
        try:
            controller.char_selector.setCurrentIndex(0)
            self.app.processEvents()
            actor = controller.save.actors[0]
            archives = [a.data for a in actor.sardine_archives()]
            job = controller.char_fields["job"]
            target_job = 3 if job.currentData() != 3 else 1
            job.setCurrentIndex(job.findData(target_job))
            controller.char_fields["fangs"].setChecked(True)
            controller._apply_character_tab(False)
            self.assertEqual(actor.human_game_parameter["job"], target_job)
            self.assertTrue(actor.human_block("Custom")["doubleTooth"])
            self.assertEqual(
                [a.data for a in actor.sardine_archives()], archives
            )
            self.assertEqual(actor.validate()[0], [])
        finally:
            controller.window.close()

    def test_card_fangs(self):
        from tests.test_svs_save import SARDINE_CARD
        if not os.path.isfile(SARDINE_CARD):
            self.skipTest("SardineHead test card is not available")
        controller = SaveEditorApp(UI_FILE)
        try:
            controller.load_card(SARDINE_CARD)
            archives = [a.data for a in controller.card.sardine_archives()]
            controller.card_fields["fangs"].setChecked(True)
            controller._apply_card_tab(False)
            self.assertTrue(
                controller.card.human_block("Custom")["doubleTooth"]
            )
            self.assertEqual(
                [a.data for a in controller.card.sardine_archives()], archives
            )
            self.assertEqual(controller.card.validate()[0], [])
        finally:
            controller.window.close()

    def test_clothing_editor_dialog(self):
        from svs_clothing import ClothingCatalog
        from tests.test_svs_save import GAME_SAVE_DIR, SARDINE_CARD
        if not os.path.isfile(SARDINE_CARD):
            self.skipTest("SardineHead test card is not available")
        game_root = Path(GAME_SAVE_DIR).parents[2]
        catalog = ClothingCatalog.load(game_root)
        if not catalog.items:
            self.skipTest("clothing catalog is not available")
        card = CharacterCard.load(SARDINE_CARD)
        dialog = ClothingEditorDialog(None, card, catalog)
        try:
            self.assertEqual(dialog.table.rowCount(), 8)
            self.assertGreaterEqual(dialog.outfit_combo.count(), 1)
            self.assertTrue(any(
                entry.thumbnail for entry in catalog.items
                if entry.source != "vanilla"
            ))
            item = next(
                (entry for entry in catalog.by_category[105]
                 if entry.source == "vanilla"),
                None,
            )
            if item is None:
                self.skipTest("no vanilla top item")
            dialog.pending[0] = item
            dialog._refresh_rows()
            dialog.apply_changes()
            self.assertTrue(dialog.modified)
            self.assertEqual(
                card.human_block("Coordinate")["parts"][0]["id"], item.id
            )
            self.assertEqual(card.validate()[0], [])
        finally:
            dialog.close()

    def test_card_folder_browser(self):
        import glob
        from tests.test_svs_save import GAME_CARD_DIR

        cards = sorted(glob.glob(os.path.join(GAME_CARD_DIR, "*.png")))
        if len(cards) < 2:
            self.skipTest("at least two character cards are needed")
        with tempfile.TemporaryDirectory() as tmp:
            first = os.path.join(tmp, "a.png")
            second = os.path.join(tmp, "b.png")
            shutil.copyfile(cards[0], first)
            shutil.copyfile(cards[1], second)
            controller = SaveEditorApp(UI_FILE)
            try:
                controller._populate_card_folder(tmp)
                total = (controller.card_female_list.count()
                         + controller.card_male_list.count())
                self.assertEqual(total, 2)
                self.assertIn("Females", controller.card_list_tabs.tabText(0))
                self.assertIn("Males", controller.card_list_tabs.tabText(1))
                self.assertEqual(controller.card_folder, tmp)
                items = []
                for sex, card_list in controller.card_lists.items():
                    for index in range(card_list.count()):
                        item = card_list.item(index)
                        card = CharacterCard.load(item.data(Qt.UserRole))
                        self.assertEqual(card.sex, sex)
                        items.append((card_list, item))
                for card_list, item in items:
                    card_list.setCurrentItem(item)
                    self.app.processEvents()
                    expected = item.data(Qt.UserRole)
                    self.assertEqual(os.path.abspath(controller.card.path),
                                     os.path.abspath(expected))
            finally:
                controller.window.close()

    def test_save_is_context_aware(self):
        import glob
        from tests.test_svs_save import GAME_CARD_DIR

        cards = sorted(glob.glob(os.path.join(GAME_CARD_DIR, "*.png")))
        if not cards:
            self.skipTest("no character cards are available")
        with tempfile.TemporaryDirectory() as tmp:
            card_path = os.path.join(tmp, "card.png")
            shutil.copyfile(cards[0], card_path)
            controller = SaveEditorApp(UI_FILE)
            try:
                controller.load_card(card_path)
                controller.tabs.setCurrentWidget(controller.cards_tab)
                calls: list[str] = []
                controller.save_card = lambda: calls.append("card")
                controller.save_card_as = lambda: calls.append("card_as")
                controller.save_file()
                controller.save_file_as()
                self.assertEqual(calls, ["card", "card_as"])
            finally:
                controller.window.close()

    def test_pc_toggle_and_max_all_stats(self):
        from tests.test_svs_save import GAME_SAVE_DIR

        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        controller = SaveEditorApp(UI_FILE, path)
        try:
            controller.char_selector.setCurrentIndex(
                controller.char_selector.findData(1)
            )
            self.app.processEvents()
            self.assertFalse(controller.char_pc_check.isChecked())
            controller.char_pc_check.setChecked(True)
            self.app.processEvents()
            self.assertTrue(controller.save.actor(1).is_pc)
            self.assertFalse(controller.save.actor(0).is_pc)
            self.assertEqual(controller.save.pc_indices, [1])

            # The last PC cannot be unchecked.
            controller.char_pc_check.setChecked(False)
            self.app.processEvents()
            self.assertTrue(controller.char_pc_check.isChecked())
            self.assertTrue(controller.save.actor(1).is_pc)

            controller._max_all_character_stats()
            for actor in controller.save.actors:
                params = actor.charas_game_param["baseParameter"]["SaveParam"]
                self.assertEqual(params["Stamina"], 999)
                self.assertEqual(params["StaminaLV"], 9)
        finally:
            controller.window.close()

    def test_record_dialog_values(self):
        controller = SaveEditorApp(UI_FILE)
        dialog = RecordDialog(
            controller.window, "Test", {"kissCount": 7, "hCounter": 3}, 4
        )
        try:
            self.assertEqual(dialog.spins["kissCount"].value(), 7)
            self.assertEqual(dialog.spins["hCounter"].value(), 3)
            self.assertEqual(dialog.result_counts()["kissCount"], 7)
            self.assertFalse(dialog.apply_to_all())
        finally:
            dialog.close()
            controller.window.close()

    def test_card_parameter_copy_is_undoable(self):
        import glob
        from tests.test_svs_save import GAME_CARD_DIR

        cards = sorted(glob.glob(os.path.join(GAME_CARD_DIR, "*.png")))
        if len(cards) < 2:
            self.skipTest("at least two cards are needed")
        source = CharacterCard.load(cards[0])
        controller = SaveEditorApp(UI_FILE)
        try:
            controller.load_card(cards[1])
            original = controller.card_fields["first"].text()
            self.assertTrue(controller._apply_card_parameter_data(
                controller.card, source.parameter_data(), "test"
            ))
            self.assertEqual(controller.card_fields["first"].text(),
                             source.human_parameter["firstname"])
            self.assertTrue(controller.card.binary_dirty)
            controller.undo_active()
            self.assertEqual(controller.card_fields["first"].text(), original)
        finally:
            controller.window.close()

    def test_field_filter_and_compare_saves(self):
        from tests.test_svs_save import GAME_SAVE_DIR

        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        controller = SaveEditorApp(UI_FILE, path)
        try:
            controller.window.show()
            controller.tabs.setCurrentWidget(controller.characters_tab)
            self.app.processEvents()
            controller.char_filter.setText("black")
            self.app.processEvents()
            groups = {}
            for index in range(controller.char_form_layout.count()):
                widget = controller.char_form_layout.itemAt(index).widget()
                if hasattr(widget, "title"):
                    groups[widget.title()] = widget
            self.assertFalse(groups["Blackmail"].isHidden())
            self.assertTrue(groups["Record"].isHidden())

            other = WorldSave.load(path)
            other.actor(0).msg_node.set_value(
                ["charasGameParam", "baseParameter", "SaveParam", "Stamina"], -1
            )
            diffs = SaveEditorApp._diff_saves(controller.save, other)
            self.assertTrue(any("Stamina" in str(path) for path, _a, _b in diffs))
        finally:
            controller.window.close()

    def test_mod_manifest_entries(self):
        from svs_data import MOD_KEYS

        controller = SaveEditorApp(UI_FILE)
        try:
            target = {kind: [] for kind, _label in controller.custom_kinds}
            controller._merge_entry_manifest(
                target,
                {"source": "Test Mod",
                 "entries": {"trait": [[999, "Manifest Trait"]]}},
                "/tmp/svs_save_editor.json",
            )
            controller.mod_support = True
            controller.enabled_mods = {key: False for key in MOD_KEYS}
            controller.auto_entries = target
            self.assertEqual(dict(controller._choices_for("trait", []))[999],
                             "Manifest Trait")
            self.assertEqual(controller._entry_sources("trait")[999],
                             "Test Mod")
        finally:
            controller.window.close()

    def test_male_card_has_read_only_gender_and_no_futanari(self):
        import glob
        from tests.test_svs_save import GAME_CARD_DIR

        male_dir = os.path.join(os.path.dirname(GAME_CARD_DIR), "male")
        cards = sorted(glob.glob(os.path.join(male_dir, "*.png")))
        if not cards:
            self.skipTest("no male character cards are available")
        controller = SaveEditorApp(UI_FILE)
        try:
            controller.window.show()
            controller.load_card(cards[0])
            self.app.processEvents()
            self.assertTrue(controller.card_fields["sex"].text().startswith("Male"))
            self.assertTrue(controller.card_fields["futanari"].isHidden())
        finally:
            controller.window.close()

    def test_favour_dialog(self):
        from tests.test_svs_save import GAME_SAVE_DIR

        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        controller = SaveEditorApp(UI_FILE, path)
        dialog = FavorabilityDialog(controller.window, controller, 0)
        try:
            self.assertGreater(len(dialog.editor.rows), 0)
            self.assertEqual(dialog.editor.table.columnCount(), 7)
            self.assertEqual(len(dialog.editor.rows[0]["spins"]), 4)
            self.assertIsNotNone(dialog.editor.relationship_button)
            self.assertIsNotNone(controller.save.get_favorability_counts(0, 1, "source"))
        finally:
            dialog.close()
            controller.window.close()

    def test_modded_entry_choices(self):
        from svs_data import JOBS, MOD_KEYS, PERSONALITIES, TRAITS

        controller = SaveEditorApp(UI_FILE)
        try:
            controller.mod_support = False
            choices = dict(controller._choices_for("trait", TRAITS))
            self.assertNotIn(40, choices)
            controller.mod_support = True
            controller.enabled_mods = {key: False for key in MOD_KEYS}
            choices = dict(controller._choices_for("trait", TRAITS))
            self.assertNotIn(40, choices)
            controller.enabled_mods["custom_logic"] = True
            choices = dict(controller._choices_for("trait", TRAITS))
            self.assertEqual(choices[40], "Sibling")
            self.assertEqual(choices[45], "Lazy")
            self.assertNotIn(999, choices)
            controller.enabled_mods["pregnancy"] = True
            self.assertEqual(dict(controller._choices_for("trait", []))[50], "Infertile")
            self.assertEqual(dict(controller._choices_for("preference", []))[20], "Likes No Condom")
            controller.enabled_mods["custom_maps"] = True
            self.assertEqual(dict(controller._choices_for("job", []))[6], "Baseball Club")
            self.assertEqual(dict(controller._choices_for("job", JOBS))[0], "No Job")
            self.assertEqual(dict(controller._choices_for("personality", PERSONALITIES))[0], "Ordinary")
            controller.enabled_mods["aa2_personality"] = True
            self.assertEqual(dict(controller._choices_for("personality", []))[200], "Lively")
            controller.custom_entries["job"] = [{"id": 77, "name": "MyJob"}]
            self.assertIn((77, "MyJob"), controller._choices_for("job", []))
        finally:
            controller.window.close()

    def test_all_traits_dialog(self):
        from tests.test_svs_save import GAME_SAVE_DIR

        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        controller = SaveEditorApp(UI_FILE, path)
        actor = controller.save.actor(0)
        dialog = AllTraitsDialog(controller.window, actor.name, actor.traits)
        try:
            self.assertEqual(dialog.table.rowCount(), len(actor.traits))
            self.assertEqual(len(dialog.combos), len(actor.traits))
            self.assertEqual(len(dialog.result_values()), len(actor.traits))
        finally:
            dialog.close()
            controller.window.close()


if __name__ == "__main__":
    unittest.main()

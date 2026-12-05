from __future__ import annotations

import glob
import json
import os
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import msgpack

from svs_save import (
    CharacterCard,
    SaveError,
    WorldSave,
    encode_node,
    parse_msgpack,
    rebuild_zip_archive,
    validate_sardine_head,
    validate_sardine_tail,
)

GAME_SAVE_DIR = (
    "/mnt/5ec8cdaf-5630-4914-b165-100a7f09b041/Games/"
    "Summer Vacation Scramble/UserData/save/game"
)
GAME_CARD_DIR = (
    "/mnt/5ec8cdaf-5630-4914-b165-100a7f09b041/Games/"
    "Summer Vacation Scramble/UserData/chara/female"
)
SARDINE_CARD = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..", "..",
    "SVS_Misc", "Cards", "SV_F_20260415183547454.png",
))


def _world_bytes() -> bytes:
    return msgpack.packb(
        {
            "version": "0.0.1",
            "dataCount": {
                "mobTimes": 0,
                "circularNotice": -1,
                "isCircularNoticeUse": False,
                "Week": 1,
                "Day": 1,
            },
            "MaleCount": 1,
            "FemaleCount": 1,
            "UserID": "4b54f6d2-7d0b-441b-9560-caf22855bd07",
            "WorldName": "Test World",
            "WorldTime": 12.5,
            "Memo": "hello",
            "CharaEntryMode": 0,
            "UUID": "313f8cc0-41bb-41d0-9ece-b37e8791789a",
        },
        use_bin_type=True,
    )


def _actor_bytes(name: str, pc: bool, stamina: int) -> tuple[bytes, bytes]:
    data = {
        "version": "0.0.0",
        "charasGameParam": {
            "version": "0.0.0",
            "isPC": pc,
            "isRelationshipSet": True,
            "Index": 0,
            "ArrayIndex": 0,
            "baseParameter": {
                "Job": 0,
                "SaveParam": {
                    "Stamina": stamina,
                    "Conversation": 100,
                    "Study": 100,
                    "Living": 100,
                    "JobPoint": 100,
                    "StaminaLV": 1,
                    "ConversationLV": 1,
                    "StudyLV": 1,
                    "LivingLV": 1,
                    "JobPointLV": 1,
                    "HAffinityTable": {},
                },
            },
            "sensitivity": {"tableFavorabiliry": {}, "tableHighFavorability": {}},
            "state": {"State": 0, "shorts": [], "longs": [], "trashs": []},
            "memory": {"countParam": {"hCounter": 0, "kissCount": 0}},
            "isVirgin": True,
            "isMaleVirgin": True,
            "isAnalVirgin": True,
            "isMaleAnalVirgin": True,
            "HPlayJudge": -1,
            "MasturbatingMap": -1,
            "correlationTable": {},
            "wontAllowItTable": {},
            "onesPropertys": [
                {"name": name, "id": 0, "item": 0, "NameFirst": name, "NameLast": ""}
            ],
            "menstruations": [0] * 14,
        },
    }
    msg = msgpack.packb(data, use_bin_type=True)
    binary = b"CHARACTER-BLOB\x00\x01\x02"
    record = struct.pack("<I", len(msg)) + msg + binary
    return msg, record


def _synthetic_save() -> tuple[bytes, list[int]]:
    world = _world_bytes()
    actors = [
        _actor_bytes("Alice", False, 123),
        _actor_bytes("Bob", True, 456),
        _actor_bytes("Carol", False, 789),
    ]
    out = bytearray()
    out += struct.pack("<I", len(world))
    out += world
    data_end_pos = len(out)
    out += b"\x00" * 8
    out += struct.pack("<i", len(actors))
    starts = []
    for _msg, record in actors:
        starts.append(len(out))
        out += struct.pack("<i", len(record))
        out += record
    actors_end = len(out)
    out += struct.pack("<i", 1)
    out += struct.pack("<q", starts[1])
    struct.pack_into("<Q", out, data_end_pos, actors_end)
    return bytes(out), starts


class MessagePackTests(unittest.TestCase):
    def test_roundtrip_unchanged(self):
        value = {
            "int": 123456,
            "negative": -7,
            "float32": 12.5,
            "text": "こんにちは",
            "bool": True,
            "null": None,
            "list": [1, 2, 3, {"nested": "yes"}],
            "map": {"a": 1, "2": "two"},
        }
        packed = msgpack.packb(value, use_bin_type=True)
        node = parse_msgpack(packed)
        self.assertEqual(packed, encode_node(node))

    def test_float32_width_is_preserved(self):
        packed = b"\xca" + struct.pack(">f", 1.25)
        node = parse_msgpack(packed)
        self.assertEqual(encode_node(node), packed)
        node.set_value([], 2.5)
        self.assertEqual(encode_node(node), b"\xca" + struct.pack(">f", 2.5))

    def test_map_int_keys(self):
        packed = msgpack.packb({1: "a", 2: "b"}, use_bin_type=True)
        node = parse_msgpack(packed)
        self.assertEqual(node.find([2]).to_python(), "b")
        node.set_value([2], "changed")
        self.assertEqual(parse_msgpack(encode_node(node)).find([2]).to_python(), "changed")

    def test_truncated_data_rejected(self):
        with self.assertRaises(SaveError):
            parse_msgpack(b"\x92\x01")


class SaveFormatTests(unittest.TestCase):
    def test_synthetic_roundtrip(self):
        raw, _starts = _synthetic_save()
        save = WorldSave(raw)
        self.assertEqual(save.to_bytes(), raw)
        self.assertEqual(save.world_name, "Test World")
        self.assertEqual(save.day, (1, 1))
        self.assertEqual([a.name for a in save.actors], ["Alice", "Bob", "Carol"])
        self.assertEqual([a.is_pc for a in save.actors], [False, True, False])

    def test_edit_actor_keeps_other_data_and_pc_index(self):
        raw, _starts = _synthetic_save()
        save = WorldSave(raw)
        save.set(("actors", 2, "charasGameParam", "baseParameter", "SaveParam", "Stamina"), 999)
        edited = save.to_bytes()
        reparsed = WorldSave(edited)

        self.assertEqual(reparsed.actor(2).charas_game_param["baseParameter"]["SaveParam"]["Stamina"], 999)
        self.assertEqual(reparsed.actor(0).data, save.actor(0).data)
        self.assertEqual([a.is_pc for a in reparsed.actors], [False, True, False])
        self.assertEqual(reparsed.actor(2).binary, save.actor(2).binary)

    def test_world_name_change(self):
        raw, _starts = _synthetic_save()
        save = WorldSave(raw)
        save.set(("world", "WorldName"), "A much longer world name")
        save.set(("world", "dataCount", "Day"), 30)
        edited = WorldSave(save.to_bytes())
        self.assertEqual(edited.world_name, "A much longer world name")
        self.assertEqual(edited.day, (1, 30))

    def test_real_saves_roundtrip(self):
        files = sorted(glob.glob(os.path.join(GAME_SAVE_DIR, "*.dat")))
        if not files:
            self.skipTest("no installed game saves available")
        for path in files:
            with self.subTest(path=os.path.basename(path)):
                save = WorldSave.load(path)
                self.assertEqual(save.to_bytes(), save.raw)
                errors, warnings = save.validate()
                self.assertEqual(errors, [])
                self.assertEqual(warnings, [])

    def test_pc_offset_table_matches_isPC_flag(self):
        files = sorted(glob.glob(os.path.join(GAME_SAVE_DIR, "*.dat")))
        if not files:
            self.skipTest("no installed game saves available")
        for path in files:
            with self.subTest(path=os.path.basename(path)):
                save = WorldSave.load(path)
                flagged = [
                    actor.index
                    for actor in save.actors
                    if actor.charas_game_param.get("isPC") is True
                ]
                self.assertEqual(sorted(flagged), sorted(save.pc_indices))
                for index in save.pc_indices:
                    self.assertTrue(save.actors[index].is_pc)

    def test_real_name_comes_from_human_data(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        actor = save.actors[0]
        param = actor.human_parameter
        self.assertIn("firstname", param)
        self.assertIn("lastname", param)
        expected = " ".join(
            part for part in (param.get("lastname", ""), param.get("firstname", "")) if part
        )
        self.assertEqual(actor.name, expected)
        # The card name must win over the ADV name-swap table.

    def test_rename_updates_parameter_block(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        actor = save.actors[0]
        old_blocks = {
            name: actor.binary[
                actor.human_layout["base"] + pos:
                actor.human_layout["base"] + pos + size
            ]
            for name, (pos, size) in actor.human_layout["blocks"].items()
        }
        others = {a.index: a.binary for a in save.actors if a.index != actor.index}
        actor.set_real_name("Editor", "Test")

        edited = WorldSave(save.to_bytes())
        renamed = edited.actors[0]
        self.assertEqual(renamed.name, "Editor Test")
        self.assertEqual(renamed.human_parameter["lastname"], "Editor")
        self.assertEqual(renamed.human_parameter["firstname"], "Test")
        for name, data in old_blocks.items():
            if name == "Parameter":
                continue
            pos, size = renamed.human_layout["blocks"][name]
            self.assertEqual(
                renamed.binary[renamed.human_layout["base"] + pos:
                              renamed.human_layout["base"] + pos + size],
                data,
                f"block {name} changed unexpectedly",
            )
        for index, data in others.items():
            self.assertEqual(edited.actors[index].binary, data)

    def test_changing_isPC_updates_offset_table(self):
        raw, _starts = _synthetic_save()
        save = WorldSave(raw)
        self.assertEqual(save.pc_indices, [1])

        save.set(("actors", 1, "charasGameParam", "isPC"), False)
        save.set(("actors", 0, "charasGameParam", "isPC"), True)
        edited = WorldSave(save.to_bytes())
        self.assertEqual(edited.pc_indices, [0])
        self.assertEqual([a.is_pc for a in edited.actors], [True, False, False])

    def test_favorability_set_and_roundtrip(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        target_before = save.actor(1).data
        self.assertIsNotNone(save.get_favorability_counts(0, 1, "source"))

        save.set_favorability(0, 1, [10, 5, 3, 2], "source")
        info = save.get_favorability(0, 1, "source")
        self.assertEqual(info["longSensitivityCounts"], [10, 5, 3, 2])
        self.assertEqual(info["ranks"], [0, 0, 0, 0])
        self.assertEqual(len(info["longStocks"]), 20)
        self.assertEqual(info["mostRanks"], [0])
        self.assertEqual(info["mostRankCount"], 10)
        self.assertEqual(save.actor(1).data, target_before)

        save.set_favorability(0, 1, [30, 0, 0, 0], "source")
        info = save.get_favorability(0, 1, "source")
        self.assertEqual(info["longSensitivityCounts"], [30, 0, 0, 0])
        self.assertEqual(info["ranks"], [2, 0, 0, 0])
        self.assertEqual(len(info["longStocks"]), 30)
        self.assertEqual(info["mostRanks"], [0])
        self.assertEqual(info["mostRankCount"], 30)
        high = save.actor(0).charas_game_param["sensitivity"]["tableHighFavorability"]
        self.assertIn(1, high[0])

        reloaded = WorldSave(save.to_bytes())
        self.assertEqual(reloaded.get_favorability_counts(0, 1, "source"), [30, 0, 0, 0])
        self.assertEqual(reloaded.actor(1).data, target_before)

    def test_favorability_other_direction(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        source_before = save.actor(0).data
        save.set_favorability(0, 1, [5, 10, 15, 0], "target")
        self.assertEqual(save.get_favorability_counts(0, 1, "target"), [5, 10, 15, 0])
        self.assertEqual(save.actor(0).data, source_before)
        reloaded = WorldSave(save.to_bytes())
        self.assertEqual(reloaded.get_favorability_counts(0, 1, "target"), [5, 10, 15, 0])

    def test_favorability_validation(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        with self.assertRaises(SaveError):
            save.set_favorability(0, 1, [20, 20, 0, 0], "source")
        with self.assertRaises(SaveError):
            save.set_favorability(0, 1, [-1, 0, 0, 0], "source")

    def test_human_game_parameter_edit(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        actor = save.actor(0)
        param_before = actor.human_block("Parameter")
        actor.set_human_block_values("GameParameter_SV", [
            (["sexualTarget"], 4),
            (["lvChastity"], 7),
            (["individuality", "answer", 0], 5),
            (["individuality", "answer", 1], 7),
        ])
        game = actor.human_game_parameter
        self.assertEqual(game["sexualTarget"], 4)
        self.assertEqual(game["lvChastity"], 7)
        self.assertEqual(game["individuality"]["answer"][:2], [5, 7])
        self.assertEqual(actor.human_block("Parameter"), param_before)

        reloaded = WorldSave(save.to_bytes())
        game = reloaded.actor(0).human_game_parameter
        self.assertEqual(game["sexualTarget"], 4)
        self.assertEqual(game["lvChastity"], 7)
        self.assertEqual(game["individuality"]["answer"][:2], [5, 7])

    def test_all_trait_slots(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        actor = save.actor(0)
        values = actor.traits
        self.assertGreater(len(values), 4)
        values[0] = 5
        values[1] = 7
        values[4] = 12
        actor.set_traits(values)
        self.assertEqual(actor.traits[:5], [5, 7, -1, -1, 12])
        reloaded = WorldSave(save.to_bytes())
        self.assertEqual(reloaded.actor(0).traits[:5], [5, 7, -1, -1, 12])

    def test_preferences_and_belongings(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        actor = save.actor(0)
        prefs = actor.h_preferences
        items = actor.belongings
        self.assertGreater(len(prefs), 2)
        self.assertEqual(len(items), 2)
        prefs[0] = 0
        prefs[1] = 3
        prefs[2] = 9
        actor.set_h_preferences(prefs)
        actor.set_belongings([29, 0])
        self.assertEqual(actor.h_preferences[:3], [0, 3, 9])
        self.assertEqual(actor.belongings, [29, 0])
        reloaded = WorldSave(save.to_bytes())
        self.assertEqual(reloaded.actor(0).h_preferences[:3], [0, 3, 9])
        self.assertEqual(reloaded.actor(0).belongings, [29, 0])


    def test_pair_stats_and_partner_editing(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        source = 0
        target = 3
        self.assertIsNone(save.partner_info(source, target))
        save.set_pair_stats(source, target, {
            "totalH": 7, "contact": 99, "confession": -1,
        })
        self.assertEqual(save.pair_stats(source, target)["totalH"], 7)
        save.set_partner(source, target, True, 4, 12)
        self.assertEqual(save.partner_info(source, target)["Days"], 4)
        self.assertEqual(save.partner_info(target, source)["Days"], 4)
        self.assertEqual(
            save.actor(source).charas_game_param["memory"]["countParam"][
                "loverCount"
            ],
            len(save.actor(source).charas_game_param["memory"]["lovers"]),
        )
        self.assertEqual(save.validate()[0], [])
        save.set_partner(source, target, False, 0, 0)
        self.assertIsNone(save.partner_info(source, target))
        self.assertIsNone(save.partner_info(target, source))
        self.assertEqual(save.validate()[0], [])

    def test_character_reference_indices_are_respected(self):
        files = sorted(glob.glob(os.path.join(GAME_SAVE_DIR, "*.dat")))
        if not files:
            self.skipTest("no saves are available")
        save = None
        target = None
        for path in files:
            candidate = WorldSave.load(path)
            found = next(
                (actor for actor in candidate.actors
                 if actor.ref_index != actor.index
                 or actor.array_index != actor.index),
                None,
            )
            if found is not None and found.index != 0:
                save = candidate
                target = found
                break
        if save is None or target is None:
            self.skipTest("no save with non-trivial Index/ArrayIndex values")
        original = save.get_favorability_counts(0, target.index, "source")
        if original is None:
            self.skipTest("source/target pair has no favour data")
        save.set_favorability(0, target.index, [4, 5, 6, 7], "source")
        self.assertEqual(
            save.get_favorability_counts(0, target.index, "source"),
            [4, 5, 6, 7],
        )
        self.assertEqual(save.validate()[0], [])

    def test_character_delete_move(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        original_count = len(save.actors)
        original_pc = save.pc_indices[0]

        save.move_actor(0, 2)
        save = WorldSave(save.to_bytes())
        self.assertEqual(len(save.actors), original_count)
        self.assertEqual(len(save.pc_indices), 1)
        self.assertEqual(save.validate()[0], [])

        save.delete_actor(2)
        save = WorldSave(save.to_bytes())
        self.assertEqual(len(save.actors), original_count - 1)
        self.assertEqual(len(save.pc_indices), 1)
        self.assertEqual(save.validate()[0], [])

    def test_character_card_round_trip_and_edit(self):
        import shutil
        import tempfile

        files = sorted(glob.glob(os.path.join(GAME_CARD_DIR, "*.png")))
        if not files:
            self.skipTest("no character cards are available")
        source = files[0]
        with open(source, "rb") as handle:
            original = handle.read()
        card = CharacterCard.load(source)
        self.assertEqual(card.to_bytes(), original)
        self.assertTrue(card.name)
        custom_before = card.human_block("Custom")

        card.set_human_block_values(
            "Parameter",
            [(["firstname"], "CardTest"), (["birthMonth"], 2), (["birthDay"], 30)],
        )
        card.set_human_block_values(
            "GameParameter_SV",
            [(["job"], 6), (["isVirgin"], False), (["isMaleVirgin"], False)],
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "card.png")
            card.save(path, backup=False)
            with open(path, "rb") as handle:
                saved = handle.read()
            png_end = original.find(b"IEND") + 8
            self.assertEqual(saved[:png_end], original[:png_end])
            reparsed = CharacterCard.load(path)
            self.assertEqual(reparsed.human_parameter["firstname"], "CardTest")
            self.assertEqual(reparsed.human_parameter["birthMonth"], 2)
            self.assertEqual(reparsed.human_parameter["birthDay"], 30)
            self.assertEqual(reparsed.human_game_parameter["job"], 6)
            self.assertFalse(reparsed.human_game_parameter["isVirgin"])
            self.assertFalse(reparsed.human_game_parameter["isMaleVirgin"])
            self.assertEqual(reparsed.human_block("Custom"), custom_before)

    def test_character_card_validation(self):
        files = sorted(glob.glob(os.path.join(GAME_CARD_DIR, "*.png")))
        if not files:
            self.skipTest("no character cards are available")
        card = CharacterCard.load(files[0])
        errors, _warnings = card.validate()
        self.assertEqual(errors, [])
        card.set_human_block_values(
            "Parameter", [(["birthMonth"], 2), (["birthDay"], 30)]
        )
        errors, _warnings = card.validate()
        self.assertTrue(any("Birthday day" in message for message in errors))

    def test_save_validation_rejects_bad_blackmail_index(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        errors, _warnings = save.validate()
        self.assertEqual(errors, [])
        save.actor(0).msg_node.set_int_array(
            ["charasGameParam", "memory", "activeWeaks"], [999]
        )
        errors, _warnings = save.validate()
        self.assertTrue(any("activeWeaks" in message for message in errors))

    def test_character_card_parameter_transfer(self):
        files = sorted(glob.glob(os.path.join(GAME_CARD_DIR, "*.png")))
        if len(files) < 2:
            self.skipTest("at least two character cards are needed")
        source = CharacterCard.load(files[0])
        data = source.parameter_data()
        self.assertEqual(data["format"], "svs-card-parameters")
        target = CharacterCard.load(files[1])
        target.apply_parameter_data(data)
        errors, _warnings = target.validate()
        self.assertEqual(errors, [])
        self.assertEqual(target.human_parameter["firstname"],
                         source.human_parameter["firstname"])
        self.assertEqual(target.human_parameter["lastname"],
                         source.human_parameter["lastname"])
        self.assertEqual(target.traits[:2], source.traits[:2])
        self.assertEqual(target.h_preferences[:2], source.h_preferences[:2])
        self.assertEqual(target.human_game_parameter["job"],
                         source.human_game_parameter["job"])
        self.assertEqual(
            target.human_block("Custom")["doubleTooth"],
            source.human_block("Custom")["doubleTooth"],
        )

    def test_card_parameter_transfer_preserves_gender(self):
        female_cards = sorted(glob.glob(os.path.join(GAME_CARD_DIR, "*.png")))
        male_dir = os.path.join(os.path.dirname(GAME_CARD_DIR), "male")
        male_cards = sorted(glob.glob(os.path.join(male_dir, "*.png")))
        if not female_cards or not male_cards:
            self.skipTest("male/female character cards are not available")
        source = CharacterCard.load(female_cards[0])
        target = CharacterCard.load(male_cards[0])
        original_sex = target.human_parameter.get("sex")
        target.apply_parameter_data(source.parameter_data())
        self.assertEqual(target.human_parameter.get("sex"), original_sex)
        self.assertEqual(target.validate()[0], [])

    def test_sardine_archive_read_only(self):
        if not os.path.isfile(SARDINE_CARD):
            self.skipTest("SardineHead test card is not available")
        card = CharacterCard.load(SARDINE_CARD)
        original = card.to_bytes()
        archives = card.sardine_archives()
        self.assertEqual(len(archives), 1)
        archive = archives[0]
        self.assertEqual(archive.source, "card image")
        names = [entry.name for entry in archive.entries]
        self.assertTrue(any(name.endswith("SardineHead/modifications.json")
                            for name in names))
        self.assertTrue(any(name.endswith("SardineTail/mods.json")
                            for name in names))
        self.assertIsInstance(archive.head_modifications, dict)
        self.assertIsInstance(archive.tail_modifications, dict)
        self.assertEqual(validate_sardine_head(archive.head_modifications), [])
        self.assertEqual(validate_sardine_tail(archive.tail_modifications), [])
        self.assertGreaterEqual(len(archive.textures), 1)
        self.assertTrue(all(data.startswith(b"\x89PNG")
                            for data in archive.textures.values()))
        self.assertEqual(card.to_bytes(), original)
        self.assertEqual(card.validate()[0], [])

    def test_sardine_archive_edit_round_trip(self):
        if not os.path.isfile(SARDINE_CARD):
            self.skipTest("SardineHead test card is not available")
        card = CharacterCard.load(SARDINE_CARD)
        with open(SARDINE_CARD, "rb") as handle:
            original = handle.read()
        archive = card.sardine_archives()[0]
        head = json.loads(json.dumps(archive.head_modifications))
        head["_editor_test"] = {"IntValues": {"Test": 1}}
        target = next(
            entry.name for entry in archive.entries
            if entry.name.endswith("SardineHead/modifications.json")
        )
        new_zip = rebuild_zip_archive(
            archive.data,
            {target: json.dumps(head).encode("utf-8")},
        )
        card.replace_sardine_archive(archive, new_zip)
        self.assertNotEqual(card.to_bytes(), original)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            with open(path, "wb") as handle:
                handle.write(card.to_bytes())
            edited = CharacterCard.load(path)
            edited_archive = edited.sardine_archives()[0]
            self.assertEqual(
                edited_archive.head_modifications["_editor_test"],
                {"IntValues": {"Test": 1}},
            )
            self.assertEqual(edited.validate()[0], [])
        finally:
            os.unlink(path)

    def test_multiple_coordinate_editing(self):
        path = os.path.join(GAME_SAVE_DIR, "auto.dat")
        if not os.path.isfile(path):
            self.skipTest("auto.dat is not available")
        save = WorldSave.load(path)
        actor = save.actors[0]
        coordinates = actor.human_coordinates()
        if len(coordinates) < 2:
            self.skipTest("save has only one coordinate")
        archives = [archive.data for archive in actor.sardine_archives()]
        actor.set_coordinate_values(1, [(['parts', 0, 'id'], 1)])
        reloaded = WorldSave(save.to_bytes())
        edited = reloaded.actors[0].human_coordinates()
        self.assertEqual(edited[0]['parts'][0]['id'],
                         coordinates[0]['parts'][0]['id'])
        self.assertEqual(edited[1]['parts'][0]['id'], 1)
        self.assertEqual(
            [archive.data for archive in reloaded.actors[0].sardine_archives()],
            archives,
        )
        self.assertEqual(reloaded.validate()[0], [])

    def test_old_sardine_tail_filename(self):
        path = os.path.join(GAME_SAVE_DIR, "s_20250615184814824.dat")
        if not os.path.isfile(path):
            self.skipTest("old SardineTail save is not available")
        save = WorldSave.load(path)
        archive = save.actors[0].sardine_archives()[0]
        self.assertTrue(any(
            entry.name.endswith("SardineTail/modifications.json")
            for entry in archive.entries
        ))
        self.assertIsInstance(archive.tail_modifications, dict)
        self.assertIn("Coordinates", archive.tail_modifications)

    def test_sardine_json_validation(self):
        valid_head = {
            "Face": {
                "cf_O_face": {
                    "IntValues": {"A": "1"},
                    "FloatValues": {"B": "0.5"},
                    "RangeValues": {},
                    "ColorValues": {"C": {"x": "1", "y": "0.5", "z": "0", "w": "1"}},
                    "VectorValues": {},
                    "TextureHashes": {"T": "ABC"},
                }
            }
        }
        self.assertEqual(validate_sardine_head(valid_head), [])
        invalid_head = {"Face": {"m": {"IntValues": {"A": "not-int"}}}}
        self.assertTrue(validate_sardine_head(invalid_head))
        self.assertEqual(
            validate_sardine_tail({"Face": {"Eyes": {"0": {"Highlights": {}}}}}),
            [],
        )
        self.assertTrue(validate_sardine_tail({"Face": {"PkgId": 1}}))

    def test_card_save_backup_and_tmp_cleanup(self):
        if not os.path.isfile(SARDINE_CARD):
            self.skipTest("SardineHead test card is not available")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "card.png")
            with open(SARDINE_CARD, "rb") as handle:
                data = handle.read()
            with open(path, "wb") as handle:
                handle.write(data)
            card = CharacterCard.load(path)
            card.save(path)
            self.assertFalse(os.path.exists(path + ".tmp"))
            card.save(path)
            self.assertFalse(os.path.exists(path + ".tmp"))
            self.assertTrue(glob.glob(path + ".*.bak"))
            with patch("svs_save.os.replace", side_effect=OSError("test")):
                with self.assertRaises(OSError):
                    card.save(path)
            self.assertFalse(os.path.exists(path + ".tmp"))

    def test_character_card_rejects_non_card_file(self):
        with self.assertRaises(SaveError):
            CharacterCard.load(__file__)


if __name__ == "__main__":
    unittest.main()

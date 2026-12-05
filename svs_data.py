"""Small data tables recovered from the game's own data assets."""

from __future__ import annotations

# Reconstructed from abdata/action/list/individualityinfo/000_00.unity3d.
# Answer slot -1 means "no trait".
TRAITS: list[tuple[int, str]] = [
    (-1, "None"),
    (0, "Easygoing"),
    (1, "Affable"),
    (2, "Bad with Guys"),
    (3, "Bad with Girls"),
    (4, "Charming"),
    (5, "Chivalrous"),
    (6, "Trendy"),
    (7, "Obedient"),
    (8, "Positive"),
    (9, "Shy"),
    (10, "Jealous"),
    (11, "Melancholy"),
    (12, "Perverted"),
    (13, "Serious"),
    (14, "Calm"),
    (15, "Nervous"),
    (16, "Impulsive"),
    (17, "Absentminded"),
    (18, "Hot-headed"),
    (19, "Carnivorous"),
    (20, "Herbivorous"),
    (21, "Meddlesome"),
    (22, "Leader"),
    (23, "Musclehead"),
    (24, "Chatty"),
    (25, "Gluttonous"),
    (26, "Diligent"),
    (27, "Romantic"),
    (28, "Selfish"),
    (29, "Singleminded"),
    (30, "Indecisive"),
    (31, "Schemer"),
    (32, "Inoffensive"),
    (33, "Workaholic"),
    (34, "Wild"),
    (35, "Masochist"),
    (36, "Evil"),
    (37, "Thick-headed"),
    (38, "Blind"),
    (39, "Lucky"),
]

# Nature/ability levels, from the in-game Trait Details screen.
# Six values share the same five levels; Fight Style has its own three.
ABILITY_LEVELS: list[tuple[int, str]] = [
    (0, "Lowest"),
    (1, "Low"),
    (2, "Ordinary"),
    (3, "High"),
    (4, "Highest"),
]

FIGHT_STYLES: list[tuple[int, str]] = [
    (0, "Shouting"),
    (1, "Sarcasm"),
    (2, "Refutation"),
]

# Vanilla job table, from abdata/etcetra/list/200_00/job.unity3d.
# Custom Maps adds the custom jobs 4–11; see MOD_INFO below.
JOBS: list[tuple[int, str]] = [
    (0, "No Job"),
    (1, "Lifeguard"),
    (2, "Café Staff"),
    (3, "Shrine Maiden (Male/Female)"),
]

# Vanilla personalities, from abdata/etcetra/list/000_00/config.unity3d and
# 020_00/config.unity3d.  English names come from Personalities.txt.
PERSONALITIES: list[tuple[int, str]] = [
    (0, "Ordinary"),
    (1, "Cheeky"),
    (2, "Cool"),
    (3, "Gyaru"),
    (4, "Hesitant"),
    (5, "Bewitching"),
    (6, "Innocent"),
    (7, "Motherly"),
    (8, "Devilish"),
    (9, "Yankee"),
    (10, "Reserved"),
    (11, "Ojousama"),
    (12, "Relaxed"),
    (13, "Otaku"),
    (14, "Mischievous"),
    (15, "Energetic"),
    (100, "Agreeable"),
    (101, "Bold"),
    (102, "Naive"),
    (103, "Nonchalant"),
]

# Traits added by SVS_CustomLogic (the TestTrait/999 entry is deliberately
# excluded).
MODDED_TRAITS: list[tuple[int, str]] = [
    (40, "Sibling"),
    (41, "Parent"),
    (42, "Son or Daughter"),
    (43, "Loyal"),
    (44, "Stalker"),
    (45, "Lazy"),
]

# Per-mod built-in entries.  Keys are used in Editor Settings.
MOD_INFO: dict[str, dict] = {
    "custom_maps": {
        "label": "SVS Custom Maps",
        "note": "custom jobs 4–11",
        "entries": {
            "job": [
                (4, "Student"),
                (5, "Teacher"),
                (6, "Baseball Club"),
                (7, "Tennis Club"),
                (8, "Swimming Club"),
                (9, "Volleyball Club"),
                (10, "Running Club"),
                (11, "Kendo Club"),
            ],
        },
    },
    "custom_logic": {
        "label": "SVS Custom Logic",
        "note": "traits 40–45",
        "entries": {"trait": list(MODDED_TRAITS)},
    },
    "personality_trait_loader": {
        "label": "SVS Custom Personality Trait Loader",
        "note": "no built-in names; allows arbitrary IDs",
        "entries": {},
    },
    "eternal_virgin": {
        "label": "SVS Eternal Virgin",
        "note": "trait 55",
        "entries": {"trait": [(55, "Eternal Virgin")]},
    },
    "pregnancy": {
        "label": "SVS Pregnancy",
        "note": "traits 50–52, H preferences 20–21",
        "entries": {
            "trait": [
                (50, "Infertile"),
                (51, "Babymaker"),
                (52, "Highly Fertile"),
            ],
            "preference": [
                (20, "Likes No Condom"),
                (21, "Likes Safe Sex"),
            ],
        },
    },
    "more_outfits": {
        "label": "SVS MoreOutfits",
        "note": "extra outfit coordinates",
        "entries": {},
    },
    "sardine_tail": {
        "label": "SVS SardineTail",
        "note": "softmod clothing packages",
        "entries": {},
    },
    "sardine_head": {
        "label": "SVS SardineHead",
        "note": "material and texture overrides",
        "entries": {},
    },
    "aa2_personality": {
        "label": "AA2 Personality Pack",
        "note": "personalities 200–229",
        "entries": {
            "personality": [
                (200, "Lively"),
                (201, "Delicate"),
                (202, "Cheerful"),
                (203, "Quiet"),
                (204, "Playful"),
                (205, "Frisky"),
                (206, "Kind"),
                (207, "Joyful"),
                (208, "Ordinary"),
                (209, "Irritated"),
                (210, "Harsh"),
                (211, "Sweet"),
                (212, "Creepy"),
                (213, "Reserved"),
                (214, "Dignified"),
                (215, "Aloof"),
                (216, "Smart"),
                (217, "Genuine"),
                (218, "Mature"),
                (219, "Lazy"),
                (220, "Manly"),
                (221, "Cadet"),
                (222, "Caring"),
                (223, "Carefree"),
                (224, "Gentle"),
                (225, "Positive"),
                (226, "Otaku"),
                (227, "Savage"),
                (228, "Schemer"),
                (229, "Warm"),
            ],
        },
    },
}

MOD_KEYS: tuple[str, ...] = tuple(MOD_INFO)

# Values seen in HumanDataGameParameter_SV.sexualTarget.
SEXUAL_TARGETS: list[tuple[int, str]] = [
    (0, "Hetero"),
    (1, "Lean hetero"),
    (2, "Bisexual"),
    (3, "Lean homo"),
    (4, "Homo"),
]

# Recovered from abdata/action/list/preference_hinfo/000_01.unity3d
# with English labels from Maker_CharacterProfile.txt.
PREFERENCE_H: list[tuple[int, str]] = [
    (-1, "None"),
    (0, "Submissive"),
    (1, "Dominant"),
    (2, "Caressing"),
    (3, "Service"),
    (4, "Blowjob Pro"),
    (5, "Anal Play"),
    (6, "Face to Face"),
    (7, "Doggy Style"),
    (8, "Creampies"),
    (9, "Bukkake"),
    (10, "Swallowing"),
]

# Recovered from abdata/action/list/belongingsinfo/000_00.unity3d
# with English labels from Maker_CharacterProfile.txt.
BELONGINGS: list[tuple[int, str]] = [
    (0, "Dumbbell"),
    (1, "Cookbook"),
    (2, "Disinfectant Wipe"),
    (3, "Laptop"),
    (4, "Textbook"),
    (5, "Notepad"),
    (6, "Portable Console"),
    (7, "Adult Magazine"),
    (8, "Seasoning Set"),
    (9, "Bath Salts"),
    (10, "Strategy Guide"),
    (11, "Lock of Hair"),
    (12, "It's a secret!"),
    (13, "Perfume"),
    (14, "Handkerchief"),
    (15, "Hairband"),
    (16, "Plushie"),
    (17, "Wallet"),
    (18, "Figurine"),
    (19, "Glasses"),
    (20, "Homemade Sweets"),
    (21, "Charm"),
    (22, "Onigiri"),
    (23, "Homemade Bento"),
    (24, "Key"),
    (25, "Poem"),
    (26, "Doujinshi"),
    (27, "Clothes"),
    (28, "Something"),
    (29, "Selfie"),
]

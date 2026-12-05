"""Read SVS clothing lists and SardineTail package items.

The game stores character-customisation lists as MemoryPack ``ChaListData``
payloads inside Unity ``TextAsset`` objects.  SardineTail stores softmod
clothing in `.stp` packages or development directories.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import re
import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path

try:
    import UnityPy
except Exception:  # pragma: no cover - shown to the user at runtime
    UnityPy = None


CATEGORIES = {
    105: ("top", "Top"),
    106: ("bot", "Bottom"),
    107: ("bra", "Bra"),
    108: ("shorts", "Panties"),
    109: ("gloves", "Gloves"),
    110: ("panst", "Pantyhose"),
    111: ("socks", "Socks"),
    112: ("shoes", "Shoes"),
}
CATEGORY_BY_NAME = {name: number for number, (name, _label) in CATEGORIES.items()}

# ChaListDefine.KeyType values used here.
KEY_ID = 26
KEY_KIND = 27
KEY_MAIN_AB = 31
KEY_MAIN_DATA = 32
KEY_NAME = 42
KEY_SEX = 60
KEY_THUMB_AB = 67
KEY_THUMB_TEX = 68
KEY_SORT = 137


@dataclass(frozen=True)
class ClothingItem:
    category: int
    id: int
    name: str
    sex: int | None
    thumbnail: bytes | None
    source: str
    mod_info: dict | None = None

    @property
    def category_name(self) -> str:
        return CATEGORIES[self.category][0]

    @property
    def category_label(self) -> str:
        return CATEGORIES[self.category][1]


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def byte(self) -> int:
        value = self.data[self.pos]
        self.pos += 1
        return value

    def int32(self) -> int:
        value = struct.unpack_from("<i", self.data, self.pos)[0]
        self.pos += 4
        return value

    def string(self) -> str | None:
        length = self.int32()
        if length == -1:
            return None
        if length == 0:
            return ""
        if length > 0:
            raw = self.data[self.pos:self.pos + length * 2]
            self.pos += length * 2
            return raw.decode("utf-16-le", "replace")
        byte_count = ~length
        _utf16 = self.int32()
        raw = self.data[self.pos:self.pos + byte_count]
        self.pos += byte_count
        return raw.decode("utf-8", "replace")


def parse_cha_list(data: bytes) -> dict:
    """Parse one MemoryPack ``ChaListData`` TextAsset."""
    reader = _Reader(data)
    header = reader.byte()
    if header == 0xFF:
        raise ValueError("null ChaListData")
    category = reader.int32()
    distribution = reader.int32()
    key_count = reader.int32()
    if key_count < 0 or key_count > 10000:
        raise ValueError("invalid ChaListData key count")
    keys = [reader.int32() for _ in range(key_count)]
    entry_count = reader.int32()
    if entry_count < 0 or entry_count > 1000000:
        raise ValueError("invalid ChaListData entry count")
    entries = {}
    for _ in range(entry_count):
        item_id = reader.int32()
        value_count = reader.int32()
        if value_count < 0 or value_count > 10000:
            raise ValueError("invalid ChaListData value count")
        values = [reader.string() for _ in range(value_count)]
        entries[item_id] = values
    return {
        "category": category,
        "distribution": distribution,
        "keys": keys,
        "entries": entries,
    }


def _value(values: list[str | None], keys: list[int], key: int,
           default: str = "") -> str:
    try:
        index = keys.index(key)
    except ValueError:
        return default
    if index >= len(values):
        return default
    return values[index] or default


def _as_int(value: str, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _thumbnail(game_root: Path, bundle: str, texture: str,
               cache: dict[tuple[str, str], bytes | None]) -> bytes | None:
    if not bundle or not texture or UnityPy is None:
        return None
    key = (bundle, texture)
    if key in cache:
        return cache[key]
    path = game_root / "abdata" / bundle
    result = None
    if path.is_file():
        try:
            environment = UnityPy.load(str(path))
            for obj in environment.objects:
                if obj.type.name != "Texture2D":
                    continue
                data = obj.read()
                if getattr(data, "m_Name", None) != texture:
                    continue
                image = data.image
                buffer = io.BytesIO()
                image.save(buffer, format="PNG")
                result = buffer.getvalue()
                break
        except Exception:
            result = None
    cache[key] = result
    return result


def _game_root(value: str | Path) -> Path:
    path = Path(value)
    if (path / "abdata").is_dir():
        return path
    if path.name.lower() == "userdata":
        return path.parent
    return path


def _vanilla_items(game_root: Path) -> list[ClothingItem]:
    if UnityPy is None:
        return []
    folder = game_root / "abdata" / "list" / "characustom"
    if not folder.is_dir():
        return []
    thumb_cache: dict[tuple[str, str], bytes | None] = {}
    items: list[ClothingItem] = []
    seen: set[tuple[int, int]] = set()
    for path in sorted(folder.glob("*.unity3d")):
        try:
            environment = UnityPy.load(str(path))
        except Exception:
            continue
        for obj in environment.objects:
            if obj.type.name != "TextAsset":
                continue
            try:
                asset = obj.read()
                name = getattr(asset, "m_Name", "")
                if not any(name.startswith("co_" + cat + "[")
                           for cat in CATEGORY_BY_NAME):
                    continue
                raw = asset.m_Script
                if isinstance(raw, str):
                    raw = raw.encode("utf-8", "surrogateescape")
                data = parse_cha_list(raw)
            except Exception:
                continue
            category = data["category"]
            if category not in CATEGORIES:
                continue
            keys = data["keys"]
            for item_id, values in data["entries"].items():
                item_name = _value(values, keys, KEY_NAME)
                actual_id = _as_int(_value(values, keys, KEY_ID), item_id)
                if not item_name or actual_id <= 0:
                    continue
                key = (category, actual_id)
                if key in seen:
                    continue
                seen.add(key)
                sex = _as_int(_value(values, keys, KEY_SEX), -1)
                bundle = _value(values, keys, KEY_THUMB_AB)
                texture = _value(values, keys, KEY_THUMB_TEX)
                items.append(ClothingItem(
                    category=category,
                    id=actual_id,
                    name=item_name,
                    sex=sex if sex >= 0 else None,
                    thumbnail=_thumbnail(
                        game_root, bundle, texture, thumb_cache
                    ),
                    source="vanilla",
                ))
    items.sort(key=lambda item: (item.category, item.id))
    return items


def _package_identity(name: str) -> tuple[str, str]:
    stem = name[:-4] if name.lower().endswith(".stp") else name
    match = re.match(r"^(.*)-(\d+(?:\.\d+){1,3})$", stem)
    if match:
        return match.group(1), match.group(2)
    return stem, ""


def _bundle_thumbnail(data: bytes, texture: str) -> bytes | None:
    if not texture or UnityPy is None:
        return None
    try:
        environment = UnityPy.load(data)
    except Exception:
        return None
    for obj in environment.objects:
        if obj.type.name != "Texture2D":
            continue
        try:
            asset = obj.read()
            if getattr(asset, "m_Name", None) != texture:
                continue
            image = asset.image
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            return buffer.getvalue()
        except Exception:
            continue
    return None


def _csv_items(files: dict[str, bytes], category: int, category_name: str,
               pkg_id: str, version: str) -> list[ClothingItem]:
    csv_name = f"co_{category_name}.csv"
    raw = files.get(csv_name) or files.get(csv_name.upper())
    if raw is None:
        return []
    try:
        text = raw.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(text)))
    except (UnicodeDecodeError, csv.Error):
        return []
    if len(rows) < 2:
        return []
    headers = [cell.strip() for cell in rows[0]]
    try:
        name_index = headers.index("Name")
    except ValueError:
        return []
    thumb_ab_index = headers.index("ThumbAB") if "ThumbAB" in headers else -1
    thumb_tex_index = headers.index("ThumbTex") if "ThumbTex" in headers else -1
    sex_index = headers.index("Sex") if "Sex" in headers else -1
    items = []
    for row in rows[1:]:
        if len(row) <= name_index:
            continue
        name = row[name_index].strip()
        if not name:
            continue
        thumb = None
        if thumb_ab_index >= 0 and thumb_tex_index >= 0:
            thumb_ab = row[thumb_ab_index].strip()
            thumb_tex = row[thumb_tex_index].strip()
            if thumb_tex.startswith("co_") or "/" in thumb_tex:
                thumb = files.get(thumb_tex)
            elif thumb_ab in files:
                thumb = _bundle_thumbnail(files[thumb_ab], thumb_tex)
        sex = None
        if sex_index >= 0 and len(row) > sex_index:
            sex = _as_int(row[sex_index], -1)
            if sex < 0:
                sex = None
        items.append(ClothingItem(
            category=category,
            id=0,
            name=name,
            sex=sex,
            thumbnail=thumb,
            source=f"SardineTail: {pkg_id} {version}".strip(),
            mod_info={
                "PkgId": pkg_id,
                "ModId": f"{csv_name}/{name}",
                "Category": category,
                "PkgVersion": version,
            },
        ))
    return items


def _mod_items_from_files(files: dict[str, bytes], pkg_id: str,
                          version: str, header: str) -> list[ClothingItem]:
    items: list[ClothingItem] = []
    for category, (category_name, _label) in CATEGORIES.items():
        items.extend(_csv_items(
            files, category, category_name, pkg_id, version
        ))
        prefix = f"co_{category_name}/"
        seen: set[str] = set()
        for path, raw in files.items():
            normalized = path.replace("\\", "/")
            if (not normalized.startswith(prefix)
                    or not normalized.endswith("/values.json")):
                continue
            mod_id = normalized.rsplit("/", 1)[0]
            if mod_id in seen:
                continue
            seen.add(mod_id)
            try:
                values = json.loads(raw.decode("utf-8-sig"))
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(values, dict):
                continue
            name = str(values.get("Name") or mod_id.rsplit("/", 1)[-1])
            thumb = None
            thumb_ab = str(values.get("ThumbAB") or "")
            thumb_tex = str(values.get("ThumbTex") or "")
            if thumb_tex.startswith("co_") or "/" in thumb_tex:
                thumb = files.get(thumb_tex)
            elif thumb_ab in files:
                thumb = _bundle_thumbnail(files[thumb_ab], thumb_tex)
            sex = None
            try:
                sex = int(values.get("Sex")) if values.get("Sex") is not None else None
            except (TypeError, ValueError):
                sex = None
            items.append(ClothingItem(
                category=category,
                id=0,
                name=name,
                sex=sex,
                thumbnail=thumb,
                source=f"SardineTail: {pkg_id} {version}".strip(),
                mod_info={
                    "PkgId": pkg_id,
                    "ModId": mod_id,
                    "Category": category,
                    "PkgVersion": version,
                },
            ))
    return items


def _stp_items(path: Path) -> list[ClothingItem]:
    pkg_id, version = _package_identity(path.name)
    try:
        with zipfile.ZipFile(path) as archive:
            files = {
                info.filename.replace("\\", "/"): archive.read(info)
                for info in archive.infolist()
                if not info.is_dir()
            }
    except (OSError, zipfile.BadZipFile):
        return []
    return _mod_items_from_files(files, pkg_id, version, "release")


def _dev_items(path: Path) -> list[ClothingItem]:
    pkg_id, version = _package_identity(path.name)
    files: dict[str, bytes] = {}
    try:
        for file in path.rglob("*"):
            if not file.is_file():
                continue
            rel = file.relative_to(path).as_posix()
            try:
                files[rel] = file.read_bytes()
            except OSError:
                pass
    except OSError:
        return []
    return _mod_items_from_files(files, pkg_id, version, "development")


def _mod_items(game_root: Path) -> list[ClothingItem]:
    items: list[ClothingItem] = []
    sardines = game_root / "sardines"
    if sardines.is_dir():
        for path in sorted(sardines.rglob("*.stp")):
            items.extend(_stp_items(path))
    dev = game_root / "UserData" / "plugins" / "SardineTail" / "packages"
    if dev.is_dir():
        for path in sorted(child for child in dev.iterdir() if child.is_dir()):
            items.extend(_dev_items(path))
    return items


def _signature(root: Path) -> str:
    digest = hashlib.sha256()
    paths = [root / "abdata" / "list" / "characustom", root / "sardines"]
    paths.append(root / "UserData" / "plugins" / "SardineTail" / "packages")
    for folder in paths:
        if not folder.exists():
            digest.update(b"missing")
            continue
        try:
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    stat = path.stat()
                    digest.update(str(path).encode("utf-8", "replace"))
                    digest.update(str(stat.st_mtime_ns).encode())
                    digest.update(str(stat.st_size).encode())
        except OSError:
            continue
    return digest.hexdigest()


def _cache_path(root: Path) -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    folder = Path(base) / "SVS_SaveEditor"
    key = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
    return folder / f"clothing-v3-{key}.json"


def _item_to_json(item: ClothingItem) -> dict:
    return {
        "category": item.category,
        "id": item.id,
        "name": item.name,
        "sex": item.sex,
        "thumbnail": (base64.b64encode(item.thumbnail).decode("ascii")
                      if item.thumbnail else None),
        "source": item.source,
        "mod_info": item.mod_info,
    }


def _item_from_json(data: dict) -> ClothingItem | None:
    try:
        thumbnail = (base64.b64decode(data["thumbnail"])
                     if data.get("thumbnail") else None)
        return ClothingItem(
            category=int(data["category"]),
            id=int(data["id"]),
            name=str(data["name"]),
            sex=data.get("sex"),
            thumbnail=thumbnail,
            source=str(data["source"]),
            mod_info=data.get("mod_info"),
        )
    except (KeyError, TypeError, ValueError):
        return None


class ClothingCatalog:
    def __init__(self, items: list[ClothingItem]):
        self.items = items
        self.by_category: dict[int, list[ClothingItem]] = {
            category: [] for category in CATEGORIES
        }
        for item in items:
            self.by_category[item.category].append(item)

    @classmethod
    def load(cls, game_root: str | Path) -> "ClothingCatalog":
        root = _game_root(game_root)
        signature = _signature(root)
        cache = _cache_path(root)
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            if (cached.get("signature") == signature
                    and cached.get("root") == str(root)):
                items = [
                    item for item in (
                        _item_from_json(value)
                        for value in cached.get("items", [])
                    ) if item is not None
                ]
                if items:
                    return cls(items)
        except (OSError, ValueError, TypeError):
            pass
        items = _vanilla_items(root) + _mod_items(root)
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            temporary = cache.with_suffix(".tmp")
            temporary.write_text(json.dumps({
                "signature": signature,
                "root": str(root),
                "items": [_item_to_json(item) for item in items],
            }), encoding="utf-8")
            temporary.replace(cache)
        except OSError:
            pass
        return cls(items)

    def find(self, category: int, item_id: int) -> ClothingItem | None:
        if item_id < 1000000000:
            for item in self.by_category.get(category, ()):
                if item.source == "vanilla" and item.id == item_id:
                    return item
        return None

    def find_mod(self, category: int, mod_info: dict | None) -> ClothingItem | None:
        if not isinstance(mod_info, dict):
            return None
        pkg_id = mod_info.get("PkgId")
        mod_id = mod_info.get("ModId")
        for item in self.by_category.get(category, ()):
            info = item.mod_info
            if info and info.get("PkgId") == pkg_id \
                    and info.get("ModId") == mod_id:
                return item
        return None

    def search(self, category: int, text: str) -> list[ClothingItem]:
        needle = text.strip().casefold()
        items = self.by_category.get(category, [])
        if not needle:
            return list(items)
        return [
            item for item in items
            if needle in item.name.casefold() or needle in item.source.casefold()
        ]

"""Read and edit Summer Vacation Scramble (SVS) save files.

The .dat files are a thin binary wrapper around MessagePack data:

    int32   world_msgpack_length
    byte[]  world_msgpack          (WorldData map, 10 fields)
    int64   actors_end             (patched by the game, points at the PC index)
    int32   actor_count
    repeated actor_count times:
        int32   actor_record_length
        byte[]  actor_record
            int32   actor_msgpack_length
            byte[]  actor_msgpack  (Actor map: version + charasGameParam)
            byte[]  character_binary (HumanData.SaveFile blob; standalone
                                    .png cards are edited via CharacterCard)
    int32   pc_offset_count
    int64[] pc_offsets             (absolute file offsets to PC actor records)

The MessagePack data and card parameter blocks are interpreted.  Appearance
and all untouched data are copied byte-for-byte, so a save that is loaded and
saved without edits is identical to the original file.
"""

from __future__ import annotations

import argparse
import calendar
import datetime as _dt
import io
import json
import os
import shutil
import msgpack
import struct
import sys
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Sequence

__all__ = [
    "SaveError",
    "MsgNode",
    "ActorRecord",
    "CharacterCard",
    "SardineArchive",
    "SardineEntry",
    "WorldSave",
    "load_world",
    "parse_value",
    "main",
    "rebuild_zip_archive",
    "validate_sardine_head",
    "validate_sardine_tail",
]


def _atomic_write(path: str, data: bytes, *, backup: bool = True) -> None:
    """Write bytes with backup, fsync and atomic replacement."""
    if backup and os.path.exists(path):
        stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        shutil.copy2(path, f"{path}.{stamp}.bak")
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        if os.name != "nt":
            try:
                directory = os.path.dirname(os.path.abspath(path)) or "."
                dir_fd = os.open(directory, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


FAVOR_CATEGORIES = ("Love", "Friend", "Distant", "Hate")
FAVOR_MAX_TOTAL = 30
PAIR_SAVE_INFO_FIELDS = (
    "continueDayH", "oneDayH", "yesterdayH", "totalH", "caress",
    "service", "insertion", "anal", "special", "finish", "hold",
    "hide", "togetherDays", "confession", "contact", "quarrel",
    "sneakingVisit", "WithCommand", "SkinshipCommand",
)


def _favor_rank(count: int) -> int:
    """Mirror SensitivityParameter.CalcRank."""
    if count <= 0:
        return 0
    if count <= 10:
        return 0
    if count <= 20:
        return 1
    return 2


def _rebuild_long_stocks(existing: Sequence[int], counts: Sequence[int]) -> list[int]:
    """Adjust a longStocks history to match the requested category counts."""
    out = [int(value) for value in existing if int(value) in (0, 1, 2, 3)]
    for category, desired in enumerate(counts):
        current = out.count(category)
        if desired < current:
            remove = current - desired
            for index in range(len(out) - 1, -1, -1):
                if out[index] == category:
                    out.pop(index)
                    remove -= 1
                    if remove == 0:
                        break
        elif desired > current:
            out.extend([category] * (desired - current))
    return out


class SaveError(Exception):
    """Raised when a save file is malformed or an edit is invalid."""


# ---------------------------------------------------------------------------
# Minimal MessagePack tree with byte spans
# ---------------------------------------------------------------------------

class MsgNode:
    """A MessagePack value that remembers its original encoded bytes.

    Unmodified nodes are written back from the original buffer, which keeps
    float32 values, integer widths and map ordering exactly as the game wrote
    them.  Editing a scalar marks only that node and its ancestors dirty.
    """

    __slots__ = (
        "kind", "start", "end", "value", "items", "pairs",
        "dirty", "parent", "code", "buf",
    )

    def __init__(self, kind: str, start: int, end: int, *, value=None,
                 items=None, pairs=None, code=None, buf=b""):
        self.kind = kind
        self.start = start
        self.end = end
        self.value = value
        self.items = items
        self.pairs = pairs
        self.dirty = False
        self.parent: MsgNode | None = None
        self.code = code
        self.buf = buf
        if items:
            for item in items:
                item.parent = self
        if pairs:
            for key, val in pairs:
                key.parent = self
                val.parent = self

    # -- value access -------------------------------------------------------

    def to_python(self) -> Any:
        if self.kind == "map":
            out = {}
            for key, val in self.pairs or ():
                k = key.to_python()
                try:
                    out[k] = val.to_python()
                except TypeError:
                    # Non-hashable key: MessagePack allows it, saves do not use it.
                    out[repr(k)] = val.to_python()
            return out
        if self.kind == "array":
            return [item.to_python() for item in self.items or ()]
        if self.kind in ("bin",):
            return self.value
        if self.kind == "ext":
            return {"__ext__": self.code, "data": self.value.hex()}
        return self.value

    def children(self) -> Iterator[tuple[Any, "MsgNode"]]:
        if self.kind == "map":
            for key, val in self.pairs or ():
                yield key.to_python(), val
        elif self.kind == "array":
            for index, item in enumerate(self.items or ()):
                yield index, item

    # -- lookup -------------------------------------------------------------

    def find(self, path: Sequence[Any]) -> "MsgNode":
        node = self
        for segment in path:
            node = node._child(segment)
        return node

    def _child(self, segment: Any) -> "MsgNode":
        if self.kind == "array":
            try:
                index = int(segment)
                return (self.items or [])[index]
            except (TypeError, ValueError, IndexError):
                raise KeyError(f"array index out of range: {segment!r}") from None

        if self.kind == "map":
            pairs = self.pairs or []
            # Prefer an exact type match, then fall back to a string/number form.
            for key, val in pairs:
                if _key_equals(key, segment, exact=True):
                    return val
            if isinstance(segment, str):
                try:
                    number = int(segment)
                except ValueError:
                    number = None
                if number is not None:
                    for key, val in pairs:
                        if _key_equals(key, number, exact=True):
                            return val
            elif isinstance(segment, int) and not isinstance(segment, bool):
                for key, val in pairs:
                    if key.kind == "str" and key.value == str(segment):
                        return val
            raise KeyError(f"map key not found: {segment!r}")

        raise KeyError(f"cannot descend into {self.kind} with {segment!r}")

    # -- editing ------------------------------------------------------------

    def set_value(self, path: Sequence[Any], value: Any) -> Any:
        node = self.find(path)
        node._assign(value)
        return node

    def set_int_array(self, path: Sequence[Any], values: Sequence[int]) -> "MsgNode":
        """Replace an integer array, creating the map key if it is absent."""
        if not path:
            raise SaveError("array path cannot be empty")
        new_node = _array_node([int(value) for value in values])
        try:
            old_node = self.find(path)
        except KeyError:
            parent = self.find(path[:-1])
            if parent.kind != "map" or not isinstance(path[-1], str):
                raise SaveError(f"cannot create array at {path!r}")
            key_node = MsgNode("str", 0, 0, value=str(path[-1]), buf=b"")
            key_node.dirty = True
            new_node.parent = parent
            parent.pairs = list(parent.pairs or ())
            parent.pairs.append((key_node, new_node))
            parent.dirty = True
            node = parent
            while node.parent is not None:
                node.parent.dirty = True
                node = node.parent
            return new_node
        if old_node.kind != "array":
            raise SaveError(f"{path!r} is not an array")
        old_node.replace_with(new_node)
        return new_node

    def replace_with(self, new_node: "MsgNode") -> None:
        """Replace this node in its parent with an already-built node."""
        parent = self.parent
        if parent is None:
            raise SaveError("cannot replace the root MessagePack node")
        parent._replace_child(self, new_node)

    def _replace_child(self, old_node: "MsgNode", new_node: "MsgNode") -> None:
        if self.kind == "array":
            for index, item in enumerate(self.items or ()):
                if item is old_node:
                    self.items[index] = new_node
                    break
            else:
                raise SaveError("node is not part of its parent array")
        elif self.kind == "map":
            for index, (key, val) in enumerate(self.pairs or ()):
                if val is old_node:
                    self.pairs[index] = (key, new_node)
                    break
            else:
                raise SaveError("node is not part of its parent map")
        else:
            raise SaveError(f"cannot replace a child of {self.kind!r}")
        new_node.parent = self
        self.dirty = True
        parent = self.parent
        while parent is not None:
            parent.dirty = True
            parent = parent.parent

    def _assign(self, value: Any) -> None:
        if self.kind == "int":
            if isinstance(value, bool):
                raise SaveError("expected an integer, got a boolean")
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise SaveError(f"expected an integer, got {value!r}") from None
        elif self.kind == "float":
            if isinstance(value, bool):
                raise SaveError("expected a number, got a boolean")
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise SaveError(f"expected a number, got {value!r}") from None
        elif self.kind == "bool":
            if isinstance(value, str):
                low = value.strip().lower()
                if low in ("true", "1", "yes", "on"):
                    value = True
                elif low in ("false", "0", "no", "off"):
                    value = False
                else:
                    raise SaveError(f"expected a boolean, got {value!r}")
            value = bool(value)
        elif self.kind == "str":
            if not isinstance(value, str):
                value = str(value)
        elif self.kind == "bin":
            if isinstance(value, str):
                raise SaveError("expected bytes, got text")
            try:
                value = bytes(value)
            except (TypeError, ValueError):
                raise SaveError(f"expected bytes, got {value!r}") from None
        elif self.kind == "nil":
            if value is not None:
                raise SaveError("only null can be written to a nil value")
        else:
            raise SaveError(
                f"editing a {self.kind} value is not supported; choose a scalar field"
            )

        if self.value == value and type(self.value) is type(value):
            return
        self.value = value
        self.dirty = True
        parent = self.parent
        while parent is not None:
            parent.dirty = True
            parent = parent.parent

    # -- display ------------------------------------------------------------

    @property
    def path(self) -> tuple:
        """Path from the root of this tree, as typed map keys / list indices."""
        parts = []
        node: MsgNode | None = self
        while node is not None and node.parent is not None:
            parent = node.parent
            if parent.kind == "map":
                for key, val in parent.pairs or ():
                    if val is node:
                        parts.append(key.to_python())
                        break
            else:
                for index, item in enumerate(parent.items or ()):
                    if item is node:
                        parts.append(index)
                        break
            node = parent
        return tuple(reversed(parts))


def _key_equals(key: MsgNode, value: Any, *, exact: bool = False) -> bool:
    if exact:
        if key.kind == "int" and isinstance(value, int) and not isinstance(value, bool):
            return key.value == value
        if key.kind == "str" and isinstance(value, str):
            return key.value == value
        if key.kind == "bool" and isinstance(value, bool):
            return key.value == value
        if key.kind == "nil" and value is None:
            return True
        return False
    try:
        return key.to_python() == value
    except Exception:
        return False


def _parse_msgpack(buf: bytes, pos: int = 0) -> tuple[MsgNode, int]:
    if pos >= len(buf):
        raise SaveError("unexpected end of MessagePack data")
    start = pos
    code = buf[pos]
    pos += 1

    def take(n: int) -> bytes:
        nonlocal pos
        if pos + n > len(buf):
            raise SaveError("truncated MessagePack value")
        chunk = buf[pos:pos + n]
        pos += n
        return chunk

    # positive fixint
    if code <= 0x7F:
        return MsgNode("int", start, pos, value=code, buf=buf), pos
    # fixmap
    if 0x80 <= code <= 0x8F:
        return _parse_map(buf, start, pos, code & 0x0F)
    # fixarray
    if 0x90 <= code <= 0x9F:
        return _parse_array(buf, start, pos, code & 0x0F)
    # fixstr
    if 0xA0 <= code <= 0xBF:
        return _parse_str(buf, start, pos, code & 0x1F)
    # negative fixint
    if code >= 0xE0:
        return MsgNode("int", start, pos, value=code - 0x100, buf=buf), pos

    if code == 0xC0:
        return MsgNode("nil", start, pos, value=None, buf=buf), pos
    if code == 0xC2:
        return MsgNode("bool", start, pos, value=False, code=code, buf=buf), pos
    if code == 0xC3:
        return MsgNode("bool", start, pos, value=True, code=code, buf=buf), pos
    if code == 0xC4:
        length = take(1)[0]
        return MsgNode("bin", start, pos + length, value=take(length), buf=buf), pos
    if code == 0xC5:
        length = struct.unpack(">H", take(2))[0]
        return MsgNode("bin", start, pos + length, value=take(length), buf=buf), pos
    if code == 0xC6:
        length = struct.unpack(">I", take(4))[0]
        return MsgNode("bin", start, pos + length, value=take(length), buf=buf), pos
    if code in (0xC7, 0xC8, 0xC9):
        size_fmt = {0xC7: ">B", 0xC8: ">H", 0xC9: ">I"}[code]
        size = struct.unpack(size_fmt, take(struct.calcsize(size_fmt)))[0]
        ext_type = struct.unpack(">b", take(1))[0]
        return MsgNode("ext", start, pos + size, value=take(size), code=ext_type, buf=buf), pos
    if code == 0xCA:
        return MsgNode("float", start, pos + 4,
                       value=struct.unpack(">f", take(4))[0], code=code, buf=buf), pos
    if code == 0xCB:
        return MsgNode("float", start, pos + 8,
                       value=struct.unpack(">d", take(8))[0], code=code, buf=buf), pos
    if code in (0xCC, 0xCD, 0xCE, 0xCF):
        fmt = {0xCC: ">B", 0xCD: ">H", 0xCE: ">I", 0xCF: ">Q"}[code]
        size = struct.calcsize(fmt)
        return MsgNode("int", start, pos + size, value=struct.unpack(fmt, take(size))[0],
                       code=code, buf=buf), pos
    if code in (0xD0, 0xD1, 0xD2, 0xD3):
        fmt = {0xD0: ">b", 0xD1: ">h", 0xD2: ">i", 0xD3: ">q"}[code]
        size = struct.calcsize(fmt)
        return MsgNode("int", start, pos + size, value=struct.unpack(fmt, take(size))[0],
                       code=code, buf=buf), pos
    if code in (0xD4, 0xD5, 0xD6, 0xD7, 0xD8):
        size = {0xD4: 1, 0xD5: 2, 0xD6: 4, 0xD7: 8, 0xD8: 16}[code]
        ext_type = struct.unpack(">b", take(1))[0]
        return MsgNode("ext", start, pos + size, value=take(size), code=ext_type, buf=buf), pos
    if code == 0xD9:
        length = take(1)[0]
        return _parse_str(buf, start, pos, length)
    if code == 0xDA:
        length = struct.unpack(">H", take(2))[0]
        return _parse_str(buf, start, pos, length)
    if code == 0xDB:
        length = struct.unpack(">I", take(4))[0]
        return _parse_str(buf, start, pos, length)
    if code == 0xDC:
        length = struct.unpack(">H", take(2))[0]
        return _parse_array(buf, start, pos, length)
    if code == 0xDD:
        length = struct.unpack(">I", take(4))[0]
        return _parse_array(buf, start, pos, length)
    if code == 0xDE:
        length = struct.unpack(">H", take(2))[0]
        return _parse_map(buf, start, pos, length)
    if code == 0xDF:
        length = struct.unpack(">I", take(4))[0]
        return _parse_map(buf, start, pos, length)

    raise SaveError(f"unsupported MessagePack code 0x{code:02x} at offset {start}")


def _parse_str(buf: bytes, start: int, pos: int, length: int) -> tuple[MsgNode, int]:
    end = pos + length
    if end > len(buf):
        raise SaveError("truncated MessagePack string")
    raw = buf[pos:end]
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError:
        value = raw.decode("utf-8", "replace")
    return MsgNode("str", start, end, value=value, buf=buf), end


def _parse_array(buf: bytes, start: int, pos: int, length: int) -> tuple[MsgNode, int]:
    items = []
    for _ in range(length):
        item, pos = _parse_msgpack(buf, pos)
        items.append(item)
    return MsgNode("array", start, pos, items=items, buf=buf), pos


def _parse_map(buf: bytes, start: int, pos: int, length: int) -> tuple[MsgNode, int]:
    pairs = []
    for _ in range(length):
        key, pos = _parse_msgpack(buf, pos)
        val, pos = _parse_msgpack(buf, pos)
        pairs.append((key, val))
    return MsgNode("map", start, pos, pairs=pairs, buf=buf), pos


def _encode_int(value: int) -> bytes:
    if 0 <= value <= 0x7F:
        return bytes((value,))
    if -32 <= value < 0:
        return bytes((value & 0xFF,))
    if 0 <= value <= 0xFF:
        return b"\xcc" + struct.pack(">B", value)
    if 0 <= value <= 0xFFFF:
        return b"\xcd" + struct.pack(">H", value)
    if 0 <= value <= 0xFFFFFFFF:
        return b"\xce" + struct.pack(">I", value)
    if 0 <= value <= 0xFFFFFFFFFFFFFFFF:
        return b"\xcf" + struct.pack(">Q", value)
    if -0x80 <= value:
        return b"\xd0" + struct.pack(">b", value)
    if -0x8000 <= value:
        return b"\xd1" + struct.pack(">h", value)
    if -0x80000000 <= value:
        return b"\xd2" + struct.pack(">i", value)
    if -0x8000000000000000 <= value:
        return b"\xd3" + struct.pack(">q", value)
    raise SaveError(f"integer out of range: {value}")


def _encode_str(value: str, preferred_code: int | None = None) -> bytes:
    raw = value.encode("utf-8")
    length = len(raw)
    if preferred_code == 0xD9 and length <= 0xFF:
        return b"\xd9" + struct.pack(">B", length) + raw
    if preferred_code == 0xDA and length <= 0xFFFF:
        return b"\xda" + struct.pack(">H", length) + raw
    if preferred_code == 0xDB and length <= 0xFFFFFFFF:
        return b"\xdb" + struct.pack(">I", length) + raw
    if length <= 0x1F:
        return bytes((0xA0 | length,)) + raw
    if length <= 0xFF:
        return b"\xd9" + struct.pack(">B", length) + raw
    if length <= 0xFFFF:
        return b"\xda" + struct.pack(">H", length) + raw
    return b"\xdb" + struct.pack(">I", length) + raw


def _encode_array_header(length: int) -> bytes:
    if length <= 0x0F:
        return bytes((0x90 | length,))
    if length <= 0xFFFF:
        return b"\xdc" + struct.pack(">H", length)
    return b"\xdd" + struct.pack(">I", length)


def _encode_map_header(length: int) -> bytes:
    if length <= 0x0F:
        return bytes((0x80 | length,))
    if length <= 0xFFFF:
        return b"\xde" + struct.pack(">H", length)
    return b"\xdf" + struct.pack(">I", length)


def encode_node(node: MsgNode) -> bytes:
    """Serialize a node, reusing original bytes for untouched values."""
    if not node.dirty and node.buf:
        return node.buf[node.start:node.end]

    kind = node.kind
    if kind == "nil":
        return b"\xc0"
    if kind == "bool":
        return b"\xc3" if node.value else b"\xc2"
    if kind == "int":
        return _encode_int(int(node.value))
    if kind == "float":
        if node.code == 0xCA:
            try:
                return b"\xca" + struct.pack(">f", float(node.value))
            except (OverflowError, struct.error):
                pass
        return b"\xcb" + struct.pack(">d", float(node.value))
    if kind == "str":
        return _encode_str(str(node.value), node.code)
    if kind == "bin":
        raw = bytes(node.value)
        length = len(raw)
        if length <= 0xFF:
            return b"\xc4" + struct.pack(">B", length) + raw
        if length <= 0xFFFF:
            return b"\xc5" + struct.pack(">H", length) + raw
        return b"\xc6" + struct.pack(">I", length) + raw
    if kind == "ext":
        return node.buf[node.start:node.end]
    if kind == "array":
        items = node.items or []
        return _encode_array_header(len(items)) + b"".join(encode_node(item) for item in items)
    if kind == "map":
        pairs = node.pairs or []
        return _encode_map_header(len(pairs)) + b"".join(
            encode_node(key) + encode_node(val) for key, val in pairs
        )
    raise SaveError(f"cannot encode MessagePack node of kind {kind!r}")


def parse_msgpack(buf: bytes) -> MsgNode:
    node, end = _parse_msgpack(buf, 0)
    if end != len(buf):
        raise SaveError(
            f"MessagePack blob has {len(buf) - end} trailing byte(s)"
        )
    return node


def _int_node(value: int) -> MsgNode:
    node = MsgNode("int", 0, 0, value=int(value), buf=b"")
    node.dirty = True
    return node


def _array_node(values: Sequence[int]) -> MsgNode:
    node = MsgNode("array", 0, 0, items=[_int_node(value) for value in values], buf=b"")
    node.dirty = True
    return node


# ---------------------------------------------------------------------------
# Save model
# ---------------------------------------------------------------------------

def _node_from_python(value: Any) -> MsgNode:
    """Build an independent MsgNode tree from plain Python data."""
    return parse_msgpack(msgpack.packb(value, use_bin_type=True))


HUMAN_HEADER_MAGIC = b"\x81\xa7lstInfo"


def _parse_human_layout(binary: bytes) -> dict | None:
    """Locate the Character.HumanData block header and its blocks.

    The card blob is: PNG, a small prelude, ``int32 header_length``, the
    MessagePack ``BlockHeader`` map, an int64 payload length, then the block
    payloads.  ``pos`` values in ``BlockHeader.lstInfo`` are relative to the
    start of the payload area.
    """
    search = 4
    while True:
        header_start = binary.find(HUMAN_HEADER_MAGIC, search)
        if header_start < 4:
            return None
        search = header_start + 1
        try:
            header, header_end = _parse_msgpack(binary, header_start)
            lst = header.find(["lstInfo"])
        except (SaveError, KeyError):
            continue
        if header.kind != "map" or lst.kind != "array":
            continue
        blocks: dict[str, tuple[int, int]] = {}
        order: list[str] = []
        for info_node in lst.items or ():
            if info_node.kind != "map":
                continue
            try:
                name = info_node.find(["name"]).to_python()
                pos = info_node.find(["pos"]).to_python()
                size = info_node.find(["size"]).to_python()
            except KeyError:
                continue
            if isinstance(name, str) and isinstance(pos, int) and isinstance(size, int):
                blocks[name] = (pos, size)
                order.append(name)
        if "Parameter" not in blocks:
            continue
        # Eight bytes after the header hold the total payload length; the block
        # ``pos`` values are relative to the payload start.
        base = header_end + 8
        if base > len(binary):
            continue
        return {
            "header": header,
            "header_start": header_start,
            "header_end": header_end,
            "base": base,
            "blocks": blocks,
            "order": order,
            "lst": lst,
        }


def _find_block_node(block: bytes, required: Sequence[str] | None = None):
    """Find the MessagePack map at the start of a HumanData block."""
    for offset in range(0, min(64, len(block))):
        try:
            node, _end = _parse_msgpack(block, offset)
        except SaveError:
            continue
        if node.kind != "map":
            continue
        if required:
            try:
                keys = node.to_python().keys()
            except Exception:
                continue
            if not all(key in keys for key in required):
                continue
        return node, offset
    return None


_DROP = object()


def _map_actor_ref(value, mapping: dict[int, int | None]) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return mapping.get(value, value)
    return value


def _remap_value_list(values, mapping):
    if not isinstance(values, list):
        return values
    result = []
    for value in values:
        mapped = _map_actor_ref(value, mapping)
        if mapped is not None:
            result.append(mapped)
    return result


def _remap_dict_keys(values, mapping, *, remap_values: bool = False):
    if not isinstance(values, dict):
        return values
    result = {}
    for key, value in values.items():
        new_key = _map_actor_ref(key, mapping) if not isinstance(key, str) else key
        if new_key is None:
            continue
        if remap_values:
            value = _remap_value_list(value, mapping)
        result[new_key] = value
    return result


def _remap_comehere(value, mapping):
    if isinstance(value, list):
        result = []
        for item in value:
            mapped = _remap_comehere(item, mapping)
            if mapped is not _DROP:
                result.append(mapped)
        return result
    if isinstance(value, dict):
        result = dict(value)
        for key in ("targetID", "thatID"):
            if key in result:
                mapped = _map_actor_ref(result[key], mapping)
                if mapped is None:
                    return _DROP
                result[key] = mapped
        return result
    return value


def _remap_optional_scalar(value, mapping):
    mapped = _map_actor_ref(value, mapping)
    return -1 if mapped is None else mapped


def _remap_actor_data(data: dict, index_mapping: dict[int, int | None],
                      array_mapping: dict[int, int | None] | None = None) -> None:
    if array_mapping is None:
        array_mapping = {}
    cgp = data.get("charasGameParam")
    if not isinstance(cgp, dict):
        return
    if "thatPersonCharaArrayIndex" in cgp:
        cgp["thatPersonCharaArrayIndex"] = _remap_optional_scalar(
            cgp["thatPersonCharaArrayIndex"], array_mapping
        )

    sensitivity = cgp.get("sensitivity") or {}
    if isinstance(sensitivity, dict):
        sensitivity["tableFavorabiliry"] = _remap_dict_keys(
            sensitivity.get("tableFavorabiliry"), index_mapping
        )
        high = sensitivity.get("tableHighFavorability")
        if isinstance(high, dict):
            sensitivity["tableHighFavorability"] = {
                key: _remap_value_list(values, index_mapping)
                for key, values in high.items()
            }

    memory = cgp.get("memory") or {}
    if isinstance(memory, dict):
        if "pairTable" in memory:
            memory["pairTable"] = _remap_dict_keys(
                memory.get("pairTable"), index_mapping
            )
        logs = memory.get("logInfoTables")
        if isinstance(logs, dict):
            for entries in logs.values():
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if isinstance(entry, dict) and isinstance(
                        entry.get("charas"), list
                    ):
                        entry["charas"] = _remap_value_list(
                            entry["charas"], index_mapping
                        )
        for key in ("activeWeaks", "passiveWeaks", "activePromiseHousePartys"):
            if key in memory:
                memory[key] = _remap_value_list(memory[key], index_mapping)
        promises = memory.get("passivePromiseHousePartys")
        if isinstance(promises, list):
            result = []
            for item in promises:
                if not isinstance(item, dict):
                    result.append(item)
                    continue
                mapped = _map_actor_ref(item.get("Item1"), index_mapping)
                if mapped is None:
                    continue
                item = dict(item)
                item["Item1"] = mapped
                result.append(item)
            memory["passivePromiseHousePartys"] = result
        lovers = memory.get("lovers")
        if isinstance(lovers, list):
            result = []
            for item in lovers:
                if not isinstance(item, dict):
                    result.append(item)
                    continue
                mapped = _map_actor_ref(item.get("id"), index_mapping)
                if mapped is None:
                    continue
                item = dict(item)
                item["id"] = mapped
                result.append(item)
            memory["lovers"] = result
        for key in ("activeComeHereInfos", "passiveComeHereInfos"):
            if key in memory:
                memory[key] = _remap_comehere(memory[key], index_mapping)

    for key in ("correlationTable", "wontAllowItTable"):
        cgp[key] = _remap_dict_keys(cgp.get(key), index_mapping)
    if isinstance(cgp.get("hContestLose"), dict):
        contest = cgp["hContestLose"]
        for key in ("rivalID", "selectID"):
            if key in contest:
                contest[key] = _remap_optional_scalar(
                    contest[key], index_mapping
                )
    if isinstance(cgp.get("thinkingPropertyTemp"), dict):
        thinking = cgp["thinkingPropertyTemp"]
        for key in ("targetArrayKey", "thatArrayKey"):
            if key in thinking:
                thinking[key] = _remap_optional_scalar(
                    thinking[key], array_mapping
                )


def _validate_card_parameters(human: dict, game: dict,
                              label: str) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    def err(message: str):
        errors.append(f"{label}: {message}")

    if not isinstance(human, dict) or not human:
        err("missing Parameter block")
        return errors, warnings

    def is_int(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    sex = human.get("sex")
    if sex not in (0, 1):
        err(f"invalid Gender value {sex!r}")
    personality = human.get("personality")
    if not is_int(personality) or personality < 0:
        err(f"invalid Personality value {personality!r}")
    blood = human.get("bloodType")
    if not is_int(blood) or not 0 <= blood <= 3:
        err(f"invalid Blood Type value {blood!r}")
    month = human.get("birthMonth")
    day = human.get("birthDay")
    if not is_int(month) or not 1 <= month <= 12:
        err(f"invalid Birthday month {month!r}")
    elif not is_int(day) or not 1 <= day <= calendar.monthrange(2000, month)[1]:
        err(f"invalid Birthday day {day!r} for month {month}")
    voice = human.get("voiceRate")
    if not isinstance(voice, (int, float)) or isinstance(voice, bool) or voice < 0:
        err(f"invalid Voice Pitch value {voice!r}")

    if not isinstance(game, dict) or not game:
        return errors, warnings
    job = game.get("job")
    if not is_int(job) or job < 0:
        err(f"invalid Job value {job!r}")
    target = game.get("sexualTarget")
    if not is_int(target) or not 0 <= target <= 4:
        err(f"invalid Orientation value {target!r}")

    for key in ("lvChastity", "lvSociability", "lvTalk", "lvStudy",
                "lvLiving", "lvPhysical"):
        value = game.get(key)
        if not is_int(value) or not 0 <= value <= 4:
            err(f"invalid {key} value {value!r}")
    value = game.get("lvDefeat")
    if not is_int(value) or not 0 <= value <= 2:
        err(f"invalid Fight Style value {value!r}")

    for group in ("individuality", "preferenceH"):
        values = ((game.get(group) or {}).get("answer") or [])
        if not isinstance(values, list):
            err(f"{group}.answer is not a list")
            continue
        for value in values:
            if not is_int(value) or value < -1:
                err(f"invalid {group} entry {value!r}")
                break
    belongings = game.get("belongings")
    if not isinstance(belongings, list):
        err("belongings is not a list")
    else:
        for value in belongings:
            if not is_int(value) or value < 0:
                err(f"invalid belongings entry {value!r}")
                break
    return errors, warnings


@dataclass(frozen=True)
class SardineEntry:
    name: str
    size: int
    packed_size: int


@dataclass(frozen=True)
class SardineArchive:
    source: str
    entries: tuple[SardineEntry, ...]
    head_modifications: dict | None
    tail_modifications: dict | None
    textures: dict[str, bytes]
    data: bytes
    png: bytes = b""
    chunk_start: int = -1
    chunk_length: int = 0


_MOD_FIELDS = {
    "IntValues", "FloatValues", "RangeValues", "ColorValues",
    "VectorValues", "TextureHashes",
}


def _as_number(value) -> bool:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return True
    if isinstance(value, str):
        try:
            float(value)
            return True
        except ValueError:
            return False
    return False


def _as_integer(value) -> bool:
    if isinstance(value, int) and not isinstance(value, bool):
        return True
    if isinstance(value, str):
        try:
            int(value)
            return True
        except ValueError:
            return False
    return False


def _validate_sardine_mods_object(value: dict, path: str,
                                  errors: list[str]) -> None:
    if not isinstance(value, dict):
        errors.append(f"{path}: expected an object")
        return
    if "Shader" in value and value["Shader"] is not None \
            and not isinstance(value["Shader"], str):
        errors.append(f"{path}.Shader: expected text or null")
    if "Rendering" in value:
        rendering = value["Rendering"]
        if not (
            (isinstance(rendering, int) and not isinstance(rendering, bool))
            or rendering in ("0", "1", "2")
            or rendering in ("Unmanaged", "Enabled", "Disabled")
        ):
            errors.append(f"{path}.Rendering: expected 0/1/2 or a mode name")
    for key in ("IntValues", "FloatValues", "RangeValues",
                "ColorValues", "VectorValues", "TextureHashes"):
        if key not in value:
            continue
        table = value[key]
        if not isinstance(table, dict):
            errors.append(f"{path}.{key}: expected an object")
            continue
        for name, item in table.items():
            if not isinstance(name, str):
                errors.append(f"{path}.{key}: keys must be text")
                continue
            if key == "IntValues":
                if not _as_integer(item):
                    errors.append(f"{path}.{key}.{name}: expected an integer")
            elif key in ("FloatValues", "RangeValues"):
                if not _as_number(item):
                    errors.append(f"{path}.{key}.{name}: expected a number")
            elif key == "TextureHashes":
                if not isinstance(item, str):
                    errors.append(f"{path}.{key}.{name}: expected text")
            else:
                if isinstance(item, dict):
                    for axis in ("x", "y", "z", "w"):
                        if axis in item and not _as_number(item[axis]):
                            errors.append(
                                f"{path}.{key}.{name}.{axis}: expected a number"
                            )
                elif isinstance(item, (list, tuple)) and len(item) == 4:
                    if not all(_as_number(component) for component in item):
                        errors.append(
                            f"{path}.{key}.{name}: expected four numbers"
                        )
                else:
                    errors.append(
                        f"{path}.{key}.{name}: expected x/y/z/w or four numbers"
                    )


def validate_sardine_head(data) -> list[str]:
    """Validate the structural types in SardineHead modifications JSON."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["SardineHead: expected an object"]
    if _MOD_FIELDS.intersection(data) or "Shader" in data or "Rendering" in data:
        _validate_sardine_mods_object(data, "SardineHead", errors)
        return errors

    def walk(value, path: str):
        if not isinstance(value, dict):
            errors.append(f"{path}: expected an object")
            return
        if (_MOD_FIELDS.intersection(value)
                or "Shader" in value or "Rendering" in value):
            _validate_sardine_mods_object(value, path, errors)
            return
        for key, item in value.items():
            walk(item, f"{path}.{key}")

    walk(data, "SardineHead")
    return errors


def validate_sardine_tail(data) -> list[str]:
    """Validate the structural types in SardineTail mods JSON."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["SardineTail: expected an object"]

    def walk(value, path: str):
        if isinstance(value, dict):
            lowered = {str(key): item for key, item in value.items()}
            if "PkgId" in lowered and not isinstance(lowered["PkgId"], str):
                errors.append(f"{path}.PkgId: expected text")
            if "ModId" in lowered and not isinstance(lowered["ModId"], str):
                errors.append(f"{path}.ModId: expected text")
            if "PkgVersion" in lowered and not isinstance(
                    lowered["PkgVersion"], str):
                errors.append(f"{path}.PkgVersion: expected text")
            if "Category" in lowered and not isinstance(
                    lowered["Category"], (str, int)):
                errors.append(f"{path}.Category: expected text or integer")
            for key, item in value.items():
                walk(item, f"{path}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{path}[{index}]")
        elif value is not None and not isinstance(value, (str, int, float, bool)):
            errors.append(f"{path}: invalid JSON value")

    walk(data, "SardineTail")
    return errors


def rebuild_zip_archive(
    data: bytes,
    replacements: dict[str, bytes] | None = None,
    additions: dict[str, bytes] | None = None,
    removals: set[str] | None = None,
) -> bytes:
    """Rebuild a ZIP archive, preserving order and entry metadata."""
    replacements = replacements or {}
    additions = additions or {}
    removals = removals or set()
    with zipfile.ZipFile(io.BytesIO(data)) as source:
        comment = source.comment
        entries = [(info, source.read(info)) for info in source.infolist()]
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as target:
        target.comment = comment
        for info, payload in entries:
            normalized = info.filename.replace("\\", "/")
            if normalized in removals:
                continue
            payload = replacements.get(normalized, payload)
            clone = zipfile.ZipInfo(info.filename, info.date_time)
            clone.compress_type = info.compress_type
            clone.external_attr = info.external_attr
            clone.internal_attr = info.internal_attr
            clone.create_system = info.create_system
            target.writestr(clone, payload)
        for name, payload in additions.items():
            target.writestr(name, payload)
    return output.getvalue()


class HumanDataCard:
    """Shared HumanData block reader/editor used by save actors and cards."""

    def validate(self) -> tuple[list[str], list[str]]:
        if not self.human_layout:
            return [f"{self.name}: missing HumanData block header"], []
        return _validate_card_parameters(
            self.human_parameter, self.human_game_parameter, self.name
        )

    @property
    def human_parameter(self) -> dict:
        return self.human_block("Parameter") or {}

    @staticmethod
    def _png_end(blob: bytes) -> int:
        marker = b"IEND\xaeB`\x82"
        position = blob.rfind(marker)
        return position + len(marker) if position >= 0 else 0

    @staticmethod
    def _fsbn_chunks(blob: bytes):
        """Yield (chunk_start, data_length, data) for Fishbone PNG chunks."""
        if not blob.startswith(b"\x89PNG\r\n\x1a\n"):
            return
        position = 8
        while position + 12 <= len(blob):
            length = struct.unpack_from(">I", blob, position)[0]
            chunk_type = blob[position + 4:position + 8]
            data_start = position + 8
            data_end = data_start + length
            if data_end + 4 > len(blob):
                return
            if chunk_type == b"fsBN":
                yield position, length, blob[data_start:data_end]
            position = data_end + 4

    @classmethod
    def _archives_in_png(cls, blob: bytes):
        """Yield (archive, chunk_start, data_length, png) from a PNG image."""
        found = False
        for chunk_start, length, data in cls._fsbn_chunks(blob):
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as handle:
                    handle.infolist()
            except (OSError, zipfile.BadZipFile):
                continue
            found = True
            yield data, chunk_start, length, blob
        if found:
            return
        # Fallback for archives not wrapped in a Fishbone fsBN chunk.
        position = 0
        while True:
            eocd = blob.find(b"PK\x05\x06", position)
            if eocd < 0:
                return
            position = eocd + 4
            if eocd + 22 > len(blob):
                continue
            try:
                (_signature, _disk, _cd_disk, _disk_entries,
                 total_entries, cd_size, cd_offset,
                 comment_length) = struct.unpack_from("<IHHHHIIH", blob, eocd)
            except struct.error:
                continue
            if not total_entries:
                continue
            start = eocd - cd_size - cd_offset
            end = eocd + 22 + comment_length
            if (start < 0 or end > len(blob)
                    or not blob.startswith(b"PK\x03\x04", start)):
                continue
            archive = blob[start:end]
            try:
                with zipfile.ZipFile(io.BytesIO(archive)) as handle:
                    handle.infolist()
            except (OSError, zipfile.BadZipFile):
                continue
            yield archive, -1, 0, b""

    def _png_blobs(self):
        layout = self.human_layout
        if layout:
            prefix = self.binary[:layout["header_start"]]
            end = self._png_end(prefix)
            if end:
                yield "card image", prefix[:end]
        image_data = self.human_game_parameter.get("imageData")
        if isinstance(image_data, (bytes, bytearray)):
            image = bytes(image_data)
            if image.startswith(b"\x89PNG\r\n\x1a\n"):
                end = self._png_end(image)
                if end:
                    yield "preview image", image[:end]

    def sardine_archives(self) -> list[SardineArchive]:
        """Read SardineHead/SardineTail archives embedded in card images."""
        archives: list[SardineArchive] = []
        seen: set[bytes] = set()
        for source, blob in self._png_blobs():
            for raw, chunk_start, chunk_length, png in self._archives_in_png(blob):
                if raw in seen:
                    continue
                try:
                    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                        names = [
                            info.filename.replace("\\", "/")
                            for info in archive.infolist()
                        ]
                        if not any(
                            "SardineHead/" in name or "SardineTail/" in name
                            for name in names
                        ):
                            continue
                        entries: list[SardineEntry] = []
                        head = None
                        tail = None
                        textures: dict[str, bytes] = {}
                        for info, name in zip(archive.infolist(), names):
                            entries.append(SardineEntry(
                                name, info.file_size, info.compress_size
                            ))
                            if name.endswith("SardineHead/modifications.json"):
                                try:
                                    value = json.loads(archive.read(info))
                                except (ValueError, KeyError):
                                    value = None
                                if isinstance(value, dict):
                                    head = value
                            elif (name.endswith("SardineTail/mods.json")
                                  or name.endswith(
                                      "SardineTail/modifications.json")):
                                try:
                                    value = json.loads(archive.read(info))
                                except (ValueError, KeyError):
                                    value = None
                                if isinstance(value, dict):
                                    tail = value
                            elif ("SardineHead/textures/" in name
                                  or "SardineTail/textures/" in name):
                                textures[name] = archive.read(info)
                except (OSError, zipfile.BadZipFile):
                    continue
                seen.add(raw)
                archives.append(SardineArchive(
                    source=source,
                    entries=tuple(entries),
                    head_modifications=head,
                    tail_modifications=tail,
                    textures=textures,
                    data=raw,
                    png=png,
                    chunk_start=chunk_start,
                    chunk_length=chunk_length,
                ))
        return archives

    def replace_sardine_archive(self, archive: SardineArchive,
                                new_data: bytes) -> None:
        """Replace one card-embedded Sardine archive with rebuilt ZIP bytes."""
        if archive.chunk_start < 0 or not archive.png:
            raise SaveError(
                "this Sardine archive is not wrapped in an editable PNG chunk"
            )
        chunk_data = archive.png[
            archive.chunk_start + 8:
            archive.chunk_start + 8 + archive.chunk_length
        ]
        if chunk_data != archive.data:
            raise SaveError("Sardine archive changed while editing")
        if not new_data.startswith(b"PK\x03\x04"):
            raise SaveError("rebuilt Sardine archive is not a ZIP file")
        chunk = (
            struct.pack(">I", len(new_data))
            + b"fsBN"
            + new_data
            + struct.pack(">I", zlib.crc32(b"fsBN" + new_data) & 0xFFFFFFFF)
        )
        chunk_end = archive.chunk_start + 12 + archive.chunk_length
        new_png = (
            archive.png[:archive.chunk_start]
            + chunk
            + archive.png[chunk_end:]
        )
        if archive.source == "card image":
            layout = self.human_layout
            if not layout:
                raise SaveError("could not locate the character card block header")
            prefix = self.binary[:layout["header_start"] - 4]
            png_end = self._png_end(prefix)
            if prefix[:png_end] != archive.png:
                raise SaveError("card image changed while editing Sardine data")
            suffix = self.binary[layout["header_start"] - 4:]
            self.binary = new_png + prefix[png_end:] + suffix
            self.binary_dirty = True
            self._human_layout = None
            self._human_param = None
            self._human_blocks.clear()
        elif archive.source == "preview image":
            self.set_human_block_values(
                "GameParameter_SV", [(["imageData"], new_png)]
            )
        else:
            raise SaveError(f"unsupported Sardine archive source: {archive.source}")

    def human_block(self, name: str) -> dict | None:
        if name in self._human_blocks:
            return self._human_blocks[name]
        layout = self.human_layout
        if not layout or name not in layout["blocks"]:
            self._human_blocks[name] = None
            return None
        pos, size = layout["blocks"][name]
        block = self.binary[layout["base"] + pos:layout["base"] + pos + size]
        required = ("sex", "firstname") if name == "Parameter" else None
        found = _find_block_node(block, required)
        data = found[0].to_python() if found else None
        self._human_blocks[name] = data
        return data

    def human_block_node(self, name: str, *, allow_array: bool = False,
                         required: Sequence[str] | None = None):
        layout = self.human_layout
        if not layout or name not in layout["blocks"]:
            return None
        pos, size = layout["blocks"][name]
        block = self.binary[layout["base"] + pos:layout["base"] + pos + size]
        for offset in range(0, min(64, len(block))):
            try:
                node, end = _parse_msgpack(block, offset)
            except SaveError:
                continue
            if allow_array and node.kind == "array" and end == len(block):
                return node, offset
            if node.kind != "map":
                continue
            if required:
                try:
                    keys = node.to_python().keys()
                except Exception:
                    continue
                if not all(key in keys for key in required):
                    continue
            return node, offset
        return None

    @staticmethod
    def _coordinate_map(data: bytes):
        found = _find_block_node(data)
        if not found:
            return None
        node, offset = found
        try:
            _node, end = _parse_msgpack(data, offset)
        except SaveError:
            return None
        return node, offset, end

    def human_coordinates(self) -> list[dict]:
        found = self.human_block_node("Coordinate", allow_array=True)
        if not found:
            return []
        node, _offset = found
        if node.kind != "array":
            return [node.to_python()]
        coordinates = []
        for item in (node.items or ()):
            if item.kind == "map":
                coordinates.append(item.to_python())
            elif item.kind == "bin":
                parsed = self._coordinate_map(item.value)
                coordinates.append(parsed[0].to_python() if parsed else {})
            else:
                coordinates.append({})
        return coordinates

    def set_coordinate_values(
        self, index: int, updates: Sequence[tuple[Sequence[Any], Any]]
    ) -> None:
        layout = self.human_layout
        if not layout:
            raise SaveError("could not locate the character card block header")
        found = self.human_block_node("Coordinate", allow_array=True)
        if not found:
            raise SaveError("character card Coordinate block not found")
        node, offset = found
        if node.kind == "array":
            if not 0 <= index < len(node.items or ()):
                raise SaveError(f"coordinate index out of range: {index}")
            target = (node.items or ())[index]
            if target.kind == "bin":
                parsed = self._coordinate_map(target.value)
                if not parsed:
                    raise SaveError(f"coordinate {index} is not readable")
                coordinate, map_offset, map_end = parsed
                for path, value in updates:
                    coordinate.set_value(path, value)
                target.set_value(
                    [], target.value[:map_offset]
                    + encode_node(coordinate)
                    + target.value[map_end:]
                )
            elif target.kind == "map":
                for path, value in updates:
                    target.set_value(path, value)
            else:
                raise SaveError(f"coordinate {index} is not editable")
        elif index == 0 and node.kind == "map":
            for path, value in updates:
                node.set_value(path, value)
        else:
            raise SaveError(f"coordinate index out of range: {index}")
        pos, size = layout["blocks"]["Coordinate"]
        block = self.binary[layout["base"] + pos:layout["base"] + pos + size]
        new_block = block[:offset] + encode_node(node)
        self._rebuild_binary(layout, "Coordinate", new_block)

    def set_human_block_values(
        self, name: str, updates: Sequence[tuple[Sequence[Any], Any]]
    ) -> None:
        """Rewrite one HumanData block (Parameter, GameParameter_SV, ...)."""
        layout = self.human_layout
        if not layout:
            raise SaveError("could not locate the character card block header")
        if name not in layout["blocks"]:
            raise SaveError(f"character card block not found: {name}")
        pos, size = layout["blocks"][name]
        block = self.binary[layout["base"] + pos:layout["base"] + pos + size]
        required = ("sex", "firstname") if name == "Parameter" else None
        found = _find_block_node(block, required)
        if not found:
            raise SaveError(f"could not parse character card block: {name}")
        node, offset = found
        for path, value in updates:
            node.set_value(path, value)
        new_block = block[:offset] + encode_node(node)
        self._rebuild_binary(layout, name, new_block)

    def _rebuild_binary(self, layout: dict, changed_name: str, new_block: bytes) -> None:
        payloads = {}
        for name in layout["order"]:
            pos, size = layout["blocks"][name]
            payloads[name] = self.binary[layout["base"] + pos:layout["base"] + pos + size]
        payloads[changed_name] = new_block

        new_pos = 0
        for info_node in layout["lst"].items or ():
            name = info_node.find(["name"]).to_python()
            data = payloads[name]
            info_node.find(["pos"]).set_value([], new_pos)
            info_node.find(["size"]).set_value([], len(data))
            new_pos += len(data)

        header_bytes = encode_node(layout["header"])
        prefix = self.binary[:layout["header_start"] - 4]
        payload = b"".join(payloads[name] for name in layout["order"])
        self.binary = (
            prefix
            + struct.pack("<i", len(header_bytes))
            + header_bytes
            + struct.pack("<q", len(payload))
            + payload
        )
        self.binary_dirty = True
        self._human_layout = None
        self._human_param = None
        self._human_blocks.clear()

    @property
    def human_layout(self) -> dict | None:
        if self._human_layout is None:
            self._human_layout = _parse_human_layout(self.binary)
        return self._human_layout

    @property
    def human_game_parameter(self) -> dict:
        return self.human_block("GameParameter_SV") or {}

    @property
    def traits(self) -> list[int]:
        answer = (self.human_game_parameter.get("individuality") or {}).get("answer")
        return [int(value) for value in answer] if isinstance(answer, list) else []

    def set_traits(self, values: Sequence[int]) -> None:
        existing = self.traits
        if not existing:
            raise SaveError("character has no individuality answer array")
        if len(values) > len(existing):
            raise SaveError(f"individuality answer has only {len(existing)} slots")
        updates = [
            (["individuality", "answer", index], int(value))
            for index, value in enumerate(values)
        ]
        self.set_human_block_values("GameParameter_SV", updates)

    @property
    def h_preferences(self) -> list[int]:
        answer = (self.human_game_parameter.get("preferenceH") or {}).get("answer")
        return [int(value) for value in answer] if isinstance(answer, list) else []

    def set_h_preferences(self, values: Sequence[int]) -> None:
        existing = self.h_preferences
        if not existing:
            raise SaveError("character has no preferenceH answer array")
        if len(values) > len(existing):
            raise SaveError(f"preferenceH answer has only {len(existing)} slots")
        updates = [
            (["preferenceH", "answer", index], int(value))
            for index, value in enumerate(values)
        ]
        self.set_human_block_values("GameParameter_SV", updates)

    @property
    def belongings(self) -> list[int]:
        values = self.human_game_parameter.get("belongings")
        return [int(value) for value in values] if isinstance(values, list) else []

    def set_belongings(self, values: Sequence[int]) -> None:
        existing = self.belongings
        if not existing:
            raise SaveError("character has no belongings array")
        if len(values) > len(existing):
            raise SaveError(f"belongings array has only {len(existing)} slots")
        if any(int(value) < 0 for value in values):
            raise SaveError("belongings IDs must be non-negative")
        updates = [
            (["belongings", index], int(value))
            for index, value in enumerate(values)
        ]
        self.set_human_block_values("GameParameter_SV", updates)


@dataclass
class ActorRecord(HumanDataCard):
    index: int
    original_start: int
    original_record: bytes      # bytes after the record length prefix
    msg_len: int
    msg_node: MsgNode
    binary: bytes               # HumanData.SaveFile blob
    is_pc: bool = False
    binary_dirty: bool = False
    _human_layout: dict | None = None
    _human_param: dict | None = None
    _human_blocks: dict[str, dict | None] = field(default_factory=dict, repr=False)

    @property
    def record(self) -> bytes:
        if not self.msg_node.dirty and not self.binary_dirty:
            return self.original_record
        msg = encode_node(self.msg_node)
        return struct.pack("<I", len(msg)) + msg + self.binary

    @property
    def data(self) -> dict:
        return self.msg_node.to_python()

    @property
    def charas_game_param(self) -> dict:
        data = self.data
        return data.get("charasGameParam", {})

    @property
    def ref_index(self) -> int:
        value = self.charas_game_param.get("Index")
        return value if isinstance(value, int) and not isinstance(value, bool) else self.index

    @property
    def array_index(self) -> int:
        value = self.charas_game_param.get("ArrayIndex")
        return value if isinstance(value, int) and not isinstance(value, bool) else self.index

    @property
    def ones_name(self) -> str | None:
        props = self.charas_game_param.get("onesPropertys") or []
        for prop in props:
            if isinstance(prop, dict):
                name = prop.get("name")
                if isinstance(name, str) and name.strip():
                    return name.strip()
        return None

    @property
    def name(self) -> str:
        param = self.human_parameter
        last = str(param.get("lastname", "") or "").strip()
        first = str(param.get("firstname", "") or "").strip()
        if last or first:
            return " ".join(part for part in (last, first) if part)
        return self.ones_name or "(unnamed)"

    @property
    def sex(self) -> int | None:
        value = self.human_parameter.get("sex")
        return value if isinstance(value, int) else None

    def set_real_name(self, last: str, first: str) -> None:
        self.set_human_block_values(
            "Parameter",
            [
                (["lastname"], str(last)),
                (["firstname"], str(first)),
            ],
        )


@dataclass
class CharacterCard(HumanDataCard):
    """A standalone SVS character card file.

    Card files are PNG images with a HumanData payload appended after the PNG
    IEND chunk.  Only the HumanData blocks are edited; the image and all
    untouched bytes are preserved.
    """

    path: str
    binary: bytes
    binary_dirty: bool = False
    _human_layout: dict | None = field(default=None, repr=False)
    _human_param: dict | None = field(default=None, repr=False)
    _human_blocks: dict[str, dict | None] = field(default_factory=dict, repr=False)

    @classmethod
    def load(cls, path: str | os.PathLike) -> "CharacterCard":
        path = os.fspath(path)
        with open(path, "rb") as handle:
            raw = handle.read()
        card = cls(path=path, binary=raw)
        if not card.human_layout:
            raise SaveError("not a valid SVS character card")
        return card

    @property
    def name(self) -> str:
        param = self.human_parameter
        last = str(param.get("lastname", "") or "").strip()
        first = str(param.get("firstname", "") or "").strip()
        if last or first:
            return " ".join(part for part in (last, first) if part)
        return "(unnamed)"

    @property
    def sex(self) -> int | None:
        value = self.human_parameter.get("sex")
        return value if isinstance(value, int) else None

    def set_real_name(self, last: str, first: str) -> None:
        self.set_human_block_values(
            "Parameter",
            [
                (["lastname"], str(last)),
                (["firstname"], str(first)),
            ],
        )

    def parameter_data(self) -> dict:
        """Return copyable, non-visual card parameters as plain JSON data."""
        human = self.human_parameter
        game = self.human_game_parameter
        parameter_keys = (
            "firstname", "lastname", "sex", "personality", "bloodType",
            "birthMonth", "birthDay", "voiceRate", "isFutanari",
        )
        game_keys = (
            "job", "sexualTarget", "lvChastity", "lvSociability", "lvTalk",
            "lvStudy", "lvLiving", "lvPhysical", "lvDefeat",
            "isVirgin", "isMaleVirgin",
        )
        return {
            "format": "svs-card-parameters",
            "version": 1,
            "name": self.name,
            "fangs": bool((self.human_block("Custom") or {}).get(
                "doubleTooth", False
            )),
            "parameter": {
                key: human[key] for key in parameter_keys if key in human
            },
            "game_parameter_sv": {
                **{key: game[key] for key in game_keys if key in game},
                "individuality": list(self.traits),
                "preferenceH": list(self.h_preferences),
                "belongings": list(self.belongings),
            },
        }

    def apply_parameter_data(self, data: dict) -> None:
        """Apply data produced by :meth:`parameter_data`."""
        if not isinstance(data, dict):
            raise SaveError("card parameter data must be an object")
        if data.get("format") != "svs-card-parameters":
            raise SaveError("not an SVS card parameter file")
        parameter = data.get("parameter")
        game = data.get("game_parameter_sv")
        if not isinstance(parameter, dict) or not isinstance(game, dict):
            raise SaveError("card parameter data is missing sections")

        parameter_updates = []
        for key, value in parameter.items():
            if key in ("firstname", "lastname"):
                parameter_updates.append(([key], str(value)))
            elif key == "voiceRate":
                parameter_updates.append(([key], float(value)))
            elif key == "isFutanari":
                if self.human_parameter.get("sex") != 0:
                    parameter_updates.append(([key], bool(value)))
            elif key in ("bloodType", "birthMonth", "birthDay", "personality"):
                parameter_updates.append(([key], int(value)))
            elif key == "sex":
                # Gender is fixed for a card; importing parameters never changes it.
                continue
        if parameter_updates:
            self.set_human_block_values("Parameter", parameter_updates)
        if isinstance(data.get("fangs"), bool) and self.human_block("Custom"):
            self.set_human_block_values(
                "Custom", [(["doubleTooth"], data["fangs"])]
            )

        game_updates = []
        for key in ("job", "sexualTarget", "lvChastity", "lvSociability",
                    "lvTalk", "lvStudy", "lvLiving", "lvPhysical", "lvDefeat"):
            if key in game:
                game_updates.append(([key], int(game[key])))
        for key in ("isVirgin", "isMaleVirgin"):
            if key in game:
                game_updates.append(([key], bool(game[key])))
        for group, fallback in (
            ("individuality", -1),
            ("preferenceH", -1),
            ("belongings", 0),
        ):
            values = game.get(group)
            if not isinstance(values, list):
                continue
            if group == "individuality":
                slots = self.traits
            elif group == "preferenceH":
                slots = self.h_preferences
            else:
                slots = self.belongings
            for index, value in enumerate(values[:len(slots)]):
                item = int(value)
                if item < fallback:
                    raise SaveError(f"invalid {group} value {value!r}")
                if group == "belongings" and item < 0:
                    raise SaveError(f"invalid {group} value {value!r}")
                game_updates.append(([group, "answer", index]
                                     if group != "belongings"
                                     else [group, index], item))
        if game_updates:
            self.set_human_block_values("GameParameter_SV", game_updates)

    def to_bytes(self) -> bytes:
        return self.binary

    def save(self, path: str | os.PathLike | None = None, *,
             backup: bool = True) -> None:
        target = os.fspath(path) if path is not None else self.path
        _atomic_write(target, self.binary, backup=backup)
        self.path = target
        self.binary_dirty = False


class WorldSave:
    def __init__(self, raw: bytes, *, source: str | None = None):
        self.raw = raw
        self.source = source
        self.world_node: MsgNode
        self.actors: list[ActorRecord] = []
        self.pc_indices: list[int] = []
        self._parse()

    # -- constructors -------------------------------------------------------

    @classmethod
    def load(cls, path: str | os.PathLike) -> "WorldSave":
        path = os.fspath(path)
        with open(path, "rb") as handle:
            raw = handle.read()
        return cls(raw, source=path)

    # -- parsing ------------------------------------------------------------

    def _parse(self) -> None:
        raw = self.raw
        if len(raw) < 4:
            raise SaveError("file is too short to be a save")

        world_len = struct.unpack_from("<I", raw, 0)[0]
        world_end = 4 + world_len
        if world_end + 12 > len(raw):
            raise SaveError("world data length points outside the file")
        self.world_node = parse_msgpack(raw[4:world_end])

        pos = world_end
        actors_end = struct.unpack_from("<Q", raw, pos)[0]
        actor_count = struct.unpack_from("<i", raw, pos + 8)[0]
        pos += 12
        if actor_count < 0:
            raise SaveError("negative actor count")

        pc_offset_pos = actors_end
        if pc_offset_pos < pos or pc_offset_pos + 4 > len(raw):
            raise SaveError("invalid actor index offset")
        pc_count = struct.unpack_from("<i", raw, pc_offset_pos)[0]
        if pc_count < 0 or pc_offset_pos + 4 + 8 * pc_count > len(raw):
            raise SaveError("invalid PC offset table")
        pc_offsets = list(struct.unpack_from(f"<{pc_count}q", raw, pc_offset_pos + 4)) if pc_count else []

        offset_to_index = {}
        for index in range(actor_count):
            if pos + 4 > len(raw):
                raise SaveError("truncated actor table")
            record_len = struct.unpack_from("<i", raw, pos)[0]
            if record_len < 4 or pos + 4 + record_len > len(raw):
                raise SaveError(f"actor {index} has an invalid record length")
            # WorldData.GetBytes records the PC offsets before writing the actor
            # length prefix, so record_start is the value stored in the table.
            record_start = pos
            record = raw[pos + 4:pos + 4 + record_len]
            msg_len = struct.unpack_from("<I", record, 0)[0]
            if msg_len + 4 > len(record):
                raise SaveError(f"actor {index} has an invalid MessagePack length")
            msg_node = parse_msgpack(record[4:4 + msg_len])
            binary = record[4 + msg_len:]
            self.actors.append(ActorRecord(
                index=index,
                original_start=record_start,
                original_record=record,
                msg_len=msg_len,
                msg_node=msg_node,
                binary=binary,
            ))
            offset_to_index[record_start] = index
            pos += 4 + record_len

        if pos != actors_end:
            raise SaveError(
                f"actor table ends at {pos}, but index starts at {actors_end}"
            )

        for offset in pc_offsets:
            index = offset_to_index.get(offset)
            if index is None:
                raise SaveError(f"PC offset {offset} does not point at an actor record")
            self.pc_indices.append(index)
        for index in set(self.pc_indices):
            self.actors[index].is_pc = True

    # -- info ---------------------------------------------------------------

    @property
    def world(self) -> dict:
        return self.world_node.to_python()

    @property
    def world_name(self) -> str:
        return str(self.world.get("WorldName", ""))

    @property
    def memo(self) -> str:
        return str(self.world.get("Memo", ""))

    @property
    def day(self) -> tuple[int, int]:
        data = self.world.get("dataCount") or {}
        return int(data.get("Week", 0)), int(data.get("Day", 0))

    def actor(self, index: int) -> ActorRecord:
        try:
            return self.actors[index]
        except IndexError:
            raise KeyError(f"actor index out of range: {index}") from None

    def actor_by_ref(self, ref_index: int) -> ActorRecord:
        for actor in self.actors:
            if actor.ref_index == ref_index:
                return actor
        raise KeyError(f"character reference out of range: {ref_index}")

    def actors_by_name(self) -> list[ActorRecord]:
        return sorted(self.actors, key=lambda actor: actor.name.casefold())

    # -- editing ------------------------------------------------------------

    def _resolve(self, path: Sequence[Any]) -> MsgNode:
        path = list(path)
        if not path:
            raise KeyError("empty path")
        head = path[0]
        if head == "world":
            return self.world_node.find(path[1:])
        if head in ("actor", "actors"):
            if len(path) < 2:
                raise KeyError("expected an actor index after 'actors'")
            try:
                index = int(path[1])
            except (TypeError, ValueError):
                raise KeyError(f"invalid actor index: {path[1]!r}") from None
            return self.actor(index).msg_node.find(path[2:])
        raise KeyError(
            "path must start with 'world' or 'actors/<index>'"
        )

    def get(self, path: Sequence[Any]) -> Any:
        return self._resolve(path).to_python()

    def set(self, path: Sequence[Any], value: Any) -> None:
        self._resolve(path).set_value([], value)
        self.sync_pc_flags()

    def sync_pc_flags(self) -> None:
        """Keep the PC offset table and the per-actor ``isPC`` flags aligned.

        The game writes both: the offset table is used by the save-preview
        reader, and ``isPC`` lives inside each actor.  They agree in every
        unmodified save.  If the user edits one of the flags, rebuild the
        offset table from the flags so the two representations do not drift.
        """
        flags = [
            actor.index
            for actor in self.actors
            if actor.charas_game_param.get("isPC") is True
        ]
        if flags:
            self.pc_indices = flags
        pc_set = set(self.pc_indices)
        for actor in self.actors:
            actor.is_pc = actor.index in pc_set

    def set_many(self, patches: Iterable[tuple[Sequence[Any], Any]]) -> None:
        for path, value in patches:
            self.set(path, value)

    # -- character operations -----------------------------------------------

    def _update_world_counts(self) -> None:
        males = sum(1 for actor in self.actors
                    if actor.human_parameter.get("sex") == 0)
        females = len(self.actors) - males
        for key, value in (("MaleCount", males), ("FemaleCount", females)):
            try:
                self.world_node.find([key]).set_value([], value)
            except KeyError:
                pass

    @staticmethod
    def _set_actor_data(actor: ActorRecord, data: dict) -> None:
        actor.msg_node = _node_from_python(data)
        actor.original_record = b""
        actor.binary_dirty = True

    def _ensure_one_pc(self) -> None:
        if not self.actors:
            return
        if not any(actor.charas_game_param.get("isPC") is True
                   for actor in self.actors):
            self.actors[0].msg_node.set_value(
                ["charasGameParam", "isPC"], True
            )
        self.sync_pc_flags()

    def delete_actor(self, index: int) -> None:
        if len(self.actors) <= 1:
            raise SaveError("cannot delete the last character")
        removed = self.actor(index)
        index_mapping = {removed.ref_index: None}
        array_mapping = {removed.array_index: None}
        self.actors.pop(index)
        for new_index, actor in enumerate(self.actors):
            data = actor.data
            _remap_actor_data(data, index_mapping, array_mapping)
            memory = ((data.get("charasGameParam") or {}).get("memory") or {})
            if isinstance(memory, dict):
                count_param = memory.get("countParam")
                if isinstance(count_param, dict):
                    lovers = memory.get("lovers")
                    if isinstance(lovers, list):
                        count_param["loverCount"] = len(lovers)
                    pair_table = memory.get("pairTable")
                    if isinstance(pair_table, dict):
                        count_param["hCharaNum"] = sum(
                            1 for key, pair in pair_table.items()
                            if key != 9000 and isinstance(pair, dict)
                            and (pair.get("saveInfo") or {}).get("totalH", 0) > 0
                        )
            actor.index = new_index
            self._set_actor_data(actor, data)
        if removed.is_pc:
            self._ensure_one_pc()
        else:
            self.sync_pc_flags()
        self._update_world_counts()

    def move_actor(self, index: int, new_index: int) -> None:
        if index == new_index:
            return
        if not 0 <= index < len(self.actors):
            raise KeyError(f"actor index out of range: {index}")
        if not 0 <= new_index < len(self.actors):
            raise KeyError(f"actor index out of range: {new_index}")
        actor = self.actors.pop(index)
        self.actors.insert(new_index, actor)
        for new_position, old in enumerate(self.actors):
            old.index = new_position
        self.sync_pc_flags()

    # -- favour points ------------------------------------------------------

    def _favor_holder(self, source_index: int, target_index: int, direction: str):
        if direction == "source":
            return self.actor(source_index), self.actor(target_index).ref_index
        if direction == "target":
            return self.actor(target_index), self.actor(source_index).ref_index
        raise SaveError(f"unknown favour direction: {direction!r}")

    def _favor_info_node(self, source_index: int, target_index: int, direction: str) -> MsgNode:
        holder, key = self._favor_holder(source_index, target_index, direction)
        try:
            return holder.msg_node.find([
                "charasGameParam", "sensitivity", "tableFavorabiliry", key
            ])
        except KeyError:
            raise SaveError(
                f"no favour record for actor {holder.index} -> {key}"
            ) from None

    def get_favorability(self, source_index: int, target_index: int,
                         direction: str = "source") -> dict | None:
        """Return the FavorabiliryInfo map for one directed pair."""
        try:
            node = self._favor_info_node(source_index, target_index, direction)
        except SaveError:
            return None
        return node.to_python()

    def get_favorability_counts(self, source_index: int, target_index: int,
                                direction: str = "source") -> list[int] | None:
        info = self.get_favorability(source_index, target_index, direction)
        if not info:
            return None
        counts = info.get("longSensitivityCounts")
        if not isinstance(counts, list) or len(counts) != 4:
            return None
        return [int(value) for value in counts]

    def set_favorability(self, source_index: int, target_index: int,
                         counts: Sequence[int], direction: str = "source") -> None:
        """Set displayed Love/Friend/Distant/Hate points for one directed pair.

        The game displays ``FavorabiliryInfo.longSensitivityCounts`` (0..30
        total).  To keep the game's own calculation stable, the matching
        ``longStocks`` history, ``ranks``, ``mostRanks``/``mostRankCount`` and
        ``tableHighFavorability`` are rebuilt as well.
        """
        counts = [int(value) for value in counts]
        if len(counts) != 4:
            raise SaveError("favour counts must have four values")
        if any(value < 0 or value > FAVOR_MAX_TOTAL for value in counts):
            raise SaveError(f"each favour value must be 0..{FAVOR_MAX_TOTAL}")
        total = sum(counts)
        if total > FAVOR_MAX_TOTAL:
            raise SaveError(f"the four favour values may total at most {FAVOR_MAX_TOTAL}")

        holder, _key = self._favor_holder(source_index, target_index, direction)
        info_node = self._favor_info_node(source_index, target_index, direction)
        try:
            long_stocks = info_node.find(["longStocks"])
            long_counts = info_node.find(["longSensitivityCounts"])
            ranks = info_node.find(["ranks"])
            most_ranks = info_node.find(["mostRanks"])
            most_count = info_node.find(["mostRankCount"])
        except KeyError as exc:
            raise SaveError(f"incomplete favour record: {exc}") from None

        existing = long_stocks.to_python()
        new_stocks = _rebuild_long_stocks(existing if isinstance(existing, list) else [], counts)
        long_stocks.replace_with(_array_node(new_stocks))

        for index, value in enumerate(counts):
            long_counts.items[index].set_value([], value)
            ranks.items[index].set_value([], _favor_rank(value))

        highest = max(counts)
        most = [i for i, value in enumerate(counts) if value == highest] if highest > 0 else []
        most_ranks.replace_with(_array_node(most))
        most_count.set_value([], highest)

        self._refresh_high_favorability(holder)

    # -- relationship records ----------------------------------------------

    def pair_stats(self, source_index: int, target_index: int) -> dict:
        actor = self.actor(source_index)
        target_ref = self.actor(target_index).ref_index
        memory = actor.charas_game_param.get("memory") or {}
        pair = (memory.get("pairTable") or {}).get(target_ref) or {}
        info = pair.get("saveInfo") if isinstance(pair, dict) else None
        return dict(info) if isinstance(info, dict) else {}

    def set_pair_stats(self, source_index: int, target_index: int,
                       values: dict) -> None:
        actor = self.actor(source_index)
        target_ref = self.actor(target_index).ref_index
        for key, value in values.items():
            if key not in PAIR_SAVE_INFO_FIELDS:
                raise SaveError(f"unknown pair relationship field: {key}")
            minimum = -1 if key == "confession" else 0
            if (not isinstance(value, int) or isinstance(value, bool)
                    or value < minimum):
                raise SaveError(f"invalid relationship value for {key}: {value!r}")
            try:
                actor.msg_node.set_value([
                    "charasGameParam", "memory", "pairTable",
                    target_ref, "saveInfo", key,
                ], int(value))
            except KeyError:
                raise SaveError(
                    f"no pair relationship record for {actor.name} -> "
                    f"{self.actor(target_index).name}"
                ) from None

    def partner_info(self, source_index: int, target_index: int) -> dict | None:
        actor = self.actor(source_index)
        target_ref = self.actor(target_index).ref_index
        memory = actor.charas_game_param.get("memory") or {}
        for entry in (memory.get("lovers") or []):
            if isinstance(entry, dict) and entry.get("id") == target_ref:
                return dict(entry)
        return None

    @staticmethod
    def _lover_entry(target_ref: int, days: int, contact: int) -> dict:
        days = max(0, int(days))
        contact = max(0, int(contact))
        return {
            "count": {"days": days, "contactCount": contact},
            "Days": days,
            "ContactCount": contact,
            "id": int(target_ref),
        }

    def _write_lovers(self, actor: ActorRecord, entries: list[dict]) -> None:
        entries = sorted(
            entries,
            key=lambda entry: (-int(entry.get("Days", 0)),
                               int(entry.get("id", -1))),
        )
        try:
            node = actor.msg_node.find(["charasGameParam", "memory", "lovers"])
        except KeyError:
            raise SaveError(f"{actor.name} has no lovers list") from None
        node.replace_with(_node_from_python(entries))
        try:
            actor.msg_node.set_value(
                ["charasGameParam", "memory", "countParam", "loverCount"],
                len(entries),
            )
        except KeyError:
            pass

    def _set_first_lover(self, actor: ActorRecord, other: ActorRecord) -> None:
        try:
            first = actor.msg_node.find([
                "charasGameParam", "memory", "FirstLoversNameParam"
            ]).to_python()
        except KeyError:
            return
        if not isinstance(first, dict) or first.get("First") or first.get("Last"):
            return
        param = other.human_parameter
        try:
            actor.msg_node.set_value(
                ["charasGameParam", "memory", "FirstLoversNameParam", "First"],
                str(param.get("firstname", "") or ""),
            )
            actor.msg_node.set_value(
                ["charasGameParam", "memory", "FirstLoversNameParam", "Last"],
                str(param.get("lastname", "") or ""),
            )
        except KeyError:
            return

    def set_partner(self, source_index: int, target_index: int, partner: bool,
                    days: int, contact: int) -> None:
        source = self.actor(source_index)
        target = self.actor(target_index)
        if source is target:
            raise SaveError("a character cannot be their own partner")
        source_ref = source.ref_index
        target_ref = target.ref_index
        source_memory = source.charas_game_param.get("memory") or {}
        target_entries = [
            dict(entry) for entry in (target.charas_game_param.get("memory") or {}).get("lovers") or []
            if isinstance(entry, dict)
        ]
        source_entries = [
            dict(entry) for entry in (source_memory.get("lovers") or [])
            if isinstance(entry, dict)
        ]
        source_entries = [entry for entry in source_entries
                          if entry.get("id") != target_ref]
        target_entries = [entry for entry in target_entries
                          if entry.get("id") != source_ref]
        if partner:
            source_entries.append(self._lover_entry(target_ref, days, contact))
            target_entries.append(self._lover_entry(source_ref, days, contact))
        self._write_lovers(source, source_entries)
        self._write_lovers(target, target_entries)
        if partner:
            self._set_first_lover(source, target)
            self._set_first_lover(target, source)
            for actor, ref in ((source, target_ref), (target, source_ref)):
                try:
                    actor.msg_node.set_value([
                        "charasGameParam", "memory", "pairTable", ref,
                        "saveInfo", "togetherDays",
                    ], max(0, int(days)))
                except KeyError:
                    pass

    def _refresh_high_favorability(self, holder: ActorRecord) -> None:
        """Rebuild tableHighFavorability from the edited rank data."""
        try:
            table = holder.msg_node.find([
                "charasGameParam", "sensitivity", "tableHighFavorability"
            ])
            favor = holder.msg_node.find([
                "charasGameParam", "sensitivity", "tableFavorabiliry"
            ])
        except KeyError:
            return
        if table.kind != "map" or favor.kind != "map":
            return

        infos: dict[int, list[int]] = {}
        for key_node, value_node in favor.pairs or ():
            key = key_node.to_python()
            if not isinstance(key, int):
                continue
            try:
                counts = value_node.find(["longSensitivityCounts"]).to_python()
            except KeyError:
                continue
            if isinstance(counts, list) and len(counts) == 4:
                infos[key] = [int(value) for value in counts]

        desired: dict[int, list[int]] = {}
        for category in range(4):
            high = [
                (key, counts[category])
                for key, counts in infos.items()
                if counts[category] >= 21
            ]
            if not high:
                desired[category] = []
                continue
            best = max(count for _key, count in high)
            desired[category] = [key for key, count in high if count == best]

        for key_node, list_node in table.pairs or ():
            category = key_node.to_python()
            if isinstance(category, int) and category in desired and list_node.kind == "array":
                list_node.replace_with(_array_node(desired[category]))

    # -- writing ------------------------------------------------------------

    def validate(self) -> tuple[list[str], list[str]]:
        errors: list[str] = []
        warnings: list[str] = []
        ref_ids = {actor.ref_index for actor in self.actors}
        array_ids = {actor.array_index for actor in self.actors}

        for field in ("Index", "ArrayIndex"):
            values = []
            for actor in self.actors:
                value = actor.charas_game_param.get(field)
                if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                    errors.append(f"{actor.name}: invalid {field} value {value!r}")
                else:
                    values.append(value)
            if len(set(values)) != len(values):
                errors.append(f"duplicate {field} values in actor list")

        def valid_ref(value) -> bool:
            return (isinstance(value, int) and not isinstance(value, bool)
                    and value in ref_ids)

        def valid_optional_ref(value) -> bool:
            return value == -1 or valid_ref(value)

        def valid_comehere_ref(value) -> bool:
            return (value == -1
                    or valid_ref(value)
                    or (isinstance(value, int) and not isinstance(value, bool)
                        and value in array_ids))

        for actor in self.actors:
            actor_errors, actor_warnings = actor.validate()
            errors.extend(actor_errors)
            warnings.extend(actor_warnings)
            job = (actor.charas_game_param.get("baseParameter") or {}).get("Job")
            if not isinstance(job, int) or isinstance(job, bool) or job < 0:
                errors.append(f"{actor.name}: invalid runtime Job value {job!r}")
            ref = actor.ref_index

            if "thatPersonCharaArrayIndex" in actor.charas_game_param:
                value = actor.charas_game_param["thatPersonCharaArrayIndex"]
                if not (value == -1
                        or (isinstance(value, int)
                            and not isinstance(value, bool)
                            and value in array_ids)):
                    errors.append(
                        f"{actor.name}: invalid thatPersonCharaArrayIndex {value!r}"
                    )

            sensitivity = actor.charas_game_param.get("sensitivity") or {}
            if isinstance(sensitivity, dict):
                for key in (sensitivity.get("tableFavorabiliry") or {}):
                    if not valid_ref(key) or key == ref:
                        errors.append(f"{actor.name}: invalid favour-table key {key!r}")
                high = sensitivity.get("tableHighFavorability") or {}
                if isinstance(high, dict):
                    for values in high.values():
                        for value in values or []:
                            if not valid_ref(value):
                                errors.append(
                                    f"{actor.name}: invalid high-favour target {value!r}"
                                )

            memory = actor.charas_game_param.get("memory") or {}
            if isinstance(memory, dict):
                for key, pair in (memory.get("pairTable") or {}).items():
                    if key != 9000 and (not valid_ref(key) or key == ref):
                        errors.append(f"{actor.name}: invalid pair-table key {key!r}")
                    info = pair.get("saveInfo") if isinstance(pair, dict) else None
                    if isinstance(info, dict):
                        for field in PAIR_SAVE_INFO_FIELDS:
                            if field not in info:
                                continue
                            value = info[field]
                            minimum = -1 if field == "confession" else 0
                            if (not isinstance(value, int)
                                    or isinstance(value, bool)
                                    or value < minimum):
                                errors.append(
                                    f"{actor.name}: invalid pair {key} {field} "
                                    f"value {value!r}"
                                )
                for key in ("activeWeaks", "passiveWeaks", "activePromiseHousePartys"):
                    for value in (memory.get(key) or []):
                        if not valid_ref(value):
                            errors.append(f"{actor.name}: invalid {key} index {value!r}")
                for item in (memory.get("passivePromiseHousePartys") or []):
                    if (not isinstance(item, dict)
                            or not valid_optional_ref(item.get("Item1"))):
                        errors.append(
                            f"{actor.name}: invalid passive promise entry {item!r}"
                        )
                for item in (memory.get("lovers") or []):
                    if not isinstance(item, dict) or not valid_ref(item.get("id")):
                        errors.append(f"{actor.name}: invalid lover entry {item!r}")
                        continue
                    for field in ("Days", "ContactCount"):
                        value = item.get(field, 0)
                        if (not isinstance(value, int)
                                or isinstance(value, bool) or value < 0):
                            errors.append(
                                f"{actor.name}: invalid lover {field} "
                                f"value {value!r}"
                            )
                logs = memory.get("logInfoTables") or {}
                if isinstance(logs, dict):
                    for entries in logs.values():
                        for entry in entries or []:
                            for value in (entry.get("charas") or []):
                                if not valid_ref(value):
                                    errors.append(
                                        f"{actor.name}: invalid log character {value!r}"
                                    )

            for key in ("correlationTable", "wontAllowItTable"):
                for target in (actor.charas_game_param.get(key) or {}):
                    if not valid_ref(target) or target == ref:
                        errors.append(f"{actor.name}: invalid {key} key {target!r}")

            for key in ("activeComeHereInfos", "passiveComeHereInfos"):
                stack = [memory.get(key) if isinstance(memory, dict) else None]
                while stack:
                    value = stack.pop()
                    if isinstance(value, list):
                        stack.extend(value)
                    elif isinstance(value, dict):
                        for ref_key in ("targetID", "thatID"):
                            if ref_key in value and not valid_comehere_ref(
                                value[ref_key]
                            ):
                                errors.append(
                                    f"{actor.name}: invalid {key} {ref_key} "
                                    f"{value[ref_key]!r}"
                                )

            for key, other_key in (
                ("activeWeaks", "passiveWeaks"),
                ("passiveWeaks", "activeWeaks"),
            ):
                values = memory.get(key) or []
                if not isinstance(values, list):
                    errors.append(f"{actor.name}: {key} is not a list")
                    continue
                for value in values:
                    if not valid_ref(value):
                        errors.append(
                            f"{actor.name}: {key} contains invalid character reference {value!r}"
                        )
                        continue
                    if value == ref:
                        warnings.append(
                            f"{actor.name}: {key} contains the character itself"
                        )
                        continue
                    try:
                        other = self.actor_by_ref(value)
                    except KeyError:
                        continue
                    other_memory = other.charas_game_param.get("memory") or {}
                    if ref not in (other_memory.get(other_key) or []):
                        warnings.append(
                            f"{actor.name}: {key} and {other.name}."
                            f"{other_key} are inconsistent"
                        )
        return errors, warnings

    def to_bytes(self) -> bytes:
        self.sync_pc_flags()
        world = encode_node(self.world_node)
        out = bytearray()
        out += struct.pack("<I", len(world))
        out += world
        data_end_pos = len(out)
        out += b"\x00" * 8
        out += struct.pack("<i", len(self.actors))

        new_starts = []
        for actor in self.actors:
            new_starts.append(len(out))
            record = actor.record
            out += struct.pack("<i", len(record))
            out += record

        actors_end = len(out)
        out += struct.pack("<i", len(self.pc_indices))
        for index in self.pc_indices:
            out += struct.pack("<q", new_starts[index])
        struct.pack_into("<Q", out, data_end_pos, actors_end)
        return bytes(out)

    def save(self, path: str | os.PathLike, *, backup: bool = True) -> None:
        path = os.fspath(path)
        _atomic_write(path, self.to_bytes(), backup=backup)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_world(path: str | os.PathLike) -> WorldSave:
    return WorldSave.load(path)


def _split_path(text: str) -> list[Any]:
    """Split a slash/dot path.  Numeric segments are tried as map keys too."""
    text = text.strip()
    if not text:
        return []
    parts: list[Any] = []
    for chunk in text.replace(".", "/").split("/"):
        chunk = chunk.strip()
        if not chunk:
            continue
        if chunk.startswith("[") and chunk.endswith("]"):
            chunk = chunk[1:-1]
        try:
            parts.append(int(chunk))
        except ValueError:
            parts.append(chunk)
    return parts


def parse_value(text: str) -> Any:
    """Parse a command-line value, preferring JSON but accepting raw strings."""
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _dump_actor(actor: ActorRecord) -> dict:
    return {
        "index": actor.index,
        "is_pc": actor.is_pc,
        "name": actor.name,
        "sex": actor.sex,
        "ones_name": actor.ones_name,
        "original_offset": actor.original_start,
        "record_size": len(actor.original_record) + 4,
        "data": actor.data,
    }


def dump_save(save: WorldSave) -> dict:
    return {
        "world": save.world,
        "actors": [_dump_actor(actor) for actor in save.actors],
    }


def _format_day(save: WorldSave) -> str:
    week, day = save.day
    return f"week {week}, day {day}" if week or day else ""


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def _print_info(save: WorldSave, path: str) -> None:
    print(f"file:       {path}")
    print(f"world:      {save.world_name!r}")
    print(f"date:       {_format_day(save)}")
    print(f"memo:       {save.memo!r}")
    print(f"actors:     {len(save.actors)}")
    for index in save.pc_indices:
        actor = save.actor(index)
        flag = actor.charas_game_param.get("isPC")
        print(
            f"pc actor:   #{actor.index} {actor.name!r} "
            f"(isPC={flag}, table_offset={actor.original_start})"
        )
    if save.actors:
        print()
        print(f"{'#':>3}  {'PC':2}  {'isPC':4}  {'name':30}  {'offset':>10}  {'size':>10}")
        for actor in save.actors:
            flag = actor.charas_game_param.get("isPC")
            print(
                f"{actor.index:3d}  {'*' if actor.is_pc else ' ':2}  "
                f"{str(flag):4}  {actor.name[:30]:30}  {actor.original_start:10d}  "
                f"{len(actor.original_record) + 4:10d}"
            )


def _cmd_info(args: argparse.Namespace) -> int:
    save = load_world(args.save)
    _print_info(save, args.save)
    return 0


def _cmd_dump(args: argparse.Namespace) -> int:
    save = load_world(args.save)
    text = json.dumps(dump_save(save), ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"wrote {args.out}")
    else:
        print(text)
    return 0


def _cmd_get(args: argparse.Namespace) -> int:
    save = load_world(args.save)
    value = save.get(_split_path(args.path))
    if isinstance(value, (dict, list)):
        print(json.dumps(value, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(value, ensure_ascii=False))
    return 0


def _cmd_set(args: argparse.Namespace) -> int:
    save = load_world(args.save)
    path = _split_path(args.path)
    node = save._resolve(path)
    raw = args.value
    if node.kind == "str":
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        else:
            value = parsed if isinstance(parsed, str) else raw
    else:
        value = parse_value(raw)
    save.set(path, value)
    out = args.out or args.save
    if args.dry_run:
        data = save.to_bytes()
        print(f"would write {len(data)} bytes to {out}")
    else:
        save.save(out, backup=not args.no_backup)
        print(f"wrote {out}")
    return 0


def _cmd_patch(args: argparse.Namespace) -> int:
    save = load_world(args.save)
    with open(args.json_file, "r", encoding="utf-8") as handle:
        patches = json.load(handle)
    if isinstance(patches, dict):
        patches = patches.get("patches", patches)
        items = patches.items() if isinstance(patches, dict) else patches
    else:
        items = ((item["path"], item["value"]) for item in patches)
    for path, value in items:
        save.set(_split_path(path) if isinstance(path, str) else path, value)
    out = args.out or args.save
    save.save(out, backup=not args.no_backup)
    print(f"wrote {out}")
    return 0


def _cmd_rename(args: argparse.Namespace) -> int:
    save = load_world(args.save)
    actor = save.actor(args.actor)
    actor.set_real_name(args.last, args.first)
    out = args.out or args.save
    save.save(out, backup=not args.no_backup)
    print(f"renamed actor {actor.index} to {actor.name!r}; wrote {out}")
    return 0


def _cmd_favor_list(args: argparse.Namespace) -> int:
    save = load_world(args.save)
    print(f"favour points for actor {args.source} ({save.actor(args.source).name}), "
          f"direction={args.direction}")
    print(f"{'target':>6}  {'name':28}  {'love':>4}  {'friend':>6}  {'distant':>7}  {'hate':>4}")
    for actor in save.actors:
        if actor.index == args.source:
            continue
        counts = save.get_favorability_counts(args.source, actor.index, args.direction)
        if counts is None:
            continue
        print(f"{actor.index:6d}  {actor.name[:28]:28}  "
              f"{counts[0]:4d}  {counts[1]:6d}  {counts[2]:7d}  {counts[3]:4d}")
    return 0


def _cmd_favor(args: argparse.Namespace) -> int:
    save = load_world(args.save)
    counts = [args.love, args.friend, args.distant, args.hate]
    save.set_favorability(args.source, args.target, counts, args.direction)
    out = args.out or args.save
    save.save(out, backup=not args.no_backup)
    print(
        f"set actor {args.source} <-> {args.target} favour to "
        f"{counts} (direction={args.direction}); wrote {out}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="svs_save.py",
        description="Read and edit Summer Vacation Scramble save files (.dat).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    info = sub.add_parser("info", help="show world info and character list")
    info.add_argument("save")
    info.set_defaults(func=_cmd_info)

    dump = sub.add_parser("dump", help="dump the editable data as JSON")
    dump.add_argument("save")
    dump.add_argument("-o", "--out")
    dump.set_defaults(func=_cmd_dump)

    get = sub.add_parser("get", help="read one value")
    get.add_argument("save")
    get.add_argument("path", help="e.g. world/WorldName or actors/0/charasGameParam/isPC")
    get.set_defaults(func=_cmd_get)

    setp = sub.add_parser("set", help="write one value")
    setp.add_argument("save")
    setp.add_argument("path")
    setp.add_argument("value", help="JSON value, or raw text for strings")
    setp.add_argument("-o", "--out")
    setp.add_argument("--dry-run", action="store_true")
    setp.add_argument("--no-backup", action="store_true")
    setp.set_defaults(func=_cmd_set)

    patch = sub.add_parser("patch", help="apply a JSON object of path -> value")
    patch.add_argument("save")
    patch.add_argument("json_file")
    patch.add_argument("-o", "--out")
    patch.add_argument("--no-backup", action="store_true")
    patch.set_defaults(func=_cmd_patch)

    rename = sub.add_parser("rename", help="change a character's real name")
    rename.add_argument("save")
    rename.add_argument("actor", type=int, help="actor index from 'info'")
    rename.add_argument("last", help="last name")
    rename.add_argument("first", help="first name")
    rename.add_argument("-o", "--out")
    rename.add_argument("--no-backup", action="store_true")
    rename.set_defaults(func=_cmd_rename)

    favor_list = sub.add_parser("favor-list", help="print directed favour points")
    favor_list.add_argument("save")
    favor_list.add_argument("source", type=int, help="actor index from 'info'")
    favor_list.add_argument(
        "--direction", choices=("source", "target"), default="source",
        help="source: selected likes others; target: others like selected",
    )
    favor_list.set_defaults(func=_cmd_favor_list)

    favor = sub.add_parser("favor", help="set directed favour points")
    favor.add_argument("save")
    favor.add_argument("source", type=int)
    favor.add_argument("target", type=int)
    favor.add_argument("love", type=int)
    favor.add_argument("friend", type=int)
    favor.add_argument("distant", type=int)
    favor.add_argument("hate", type=int)
    favor.add_argument(
        "--direction", choices=("source", "target"), default="source",
        help="source: selected likes others; target: others like selected",
    )
    favor.add_argument("-o", "--out")
    favor.add_argument("--no-backup", action="store_true")
    favor.set_defaults(func=_cmd_favor)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (SaveError, OSError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

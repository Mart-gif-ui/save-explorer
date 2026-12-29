"""ASAV v1/v2, mode 3, flags 0x180; JSAV v3.

Format references (independent implementation):
https://github.com/alfizari/GTA-6-Save-decrypt
https://github.com/Noamb15/gta6-save-to-anything
https://github.com/TJohn00/ps5-to-larp-saves

The input JSON can contain duplicate object keys. Preserve token byte positions
and edit individual scalar tokens instead of round-tripping through a dict.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import hmac
import json
import math
import os
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

HDR = 0x170
LIMIT = 16 * 1024 * 1024
M = 0xFFFFFFFF
# Public format parameters. The local key is never included in exports.

COUNTER = bytes.fromhex("6370edc3c58aa56eaac4550b68556e06")
INNER = (0x4710EAAA, 0x037CCC2C, 0x6F0951E4, 0xF47E5CAB, 0x4336B48A, 0xD406CCBD, 0xFFB06142, 0x3AB12B69)
OUTER = (0x249F1D72, 0x38AF7FB4, 0xFB751A8B, 0x18CC9974, 0x1983CA88, 0x9600194A, 0x1F423665, 0x81B17751)
# Public SHA-256 round constants from FIPS 180-4.
K = (
    0x428A2F98,
    0x71374491,
    0xB5C0FBCF,
    0xE9B5DBA5,
    0x3956C25B,
    0x59F111F1,
    0x923F82A4,
    0xAB1C5ED5,
    0xD807AA98,
    0x12835B01,
    0x243185BE,
    0x550C7DC3,
    0x72BE5D74,
    0x80DEB1FE,
    0x9BDC06A7,
    0xC19BF174,
    0xE49B69C1,
    0xEFBE4786,
    0x0FC19DC6,
    0x240CA1CC,
    0x2DE92C6F,
    0x4A7484AA,
    0x5CB0A9DC,
    0x76F988DA,
    0x983E5152,
    0xA831C66D,
    0xB00327C8,
    0xBF597FC7,
    0xC6E00BF3,
    0xD5A79147,
    0x06CA6351,
    0x14292967,
    0x27B70A85,
    0x2E1B2138,
    0x4D2C6DFC,
    0x53380D13,
    0x650A7354,
    0x766A0ABB,
    0x81C2C92E,
    0x92722C85,
    0xA2BFE8A1,
    0xA81A664B,
    0xC24B8B70,
    0xC76C51A3,
    0xD192E819,
    0xD6990624,
    0xF40E3585,
    0x106AA070,
    0x19A4C116,
    0x1E376C08,
    0x2748774C,
    0x34B0BCB5,
    0x391C0CB3,
    0x4ED8AA4A,
    0x5B9CCA4F,
    0x682E6FF3,
    0x748F82EE,
    0x78A5636F,
    0x84C87814,
    0x8CC70208,
    0x90BEFFFA,
    0xA4506CEB,
    0xBEF9A3F7,
    0xC67178F2,
)


def u32(raw: bytes, pos: int) -> int:
    return struct.unpack_from("<I", raw, pos)[0]


def joaat(raw: bytes, seed: int = 0) -> int:
    value = seed
    for byte in raw:
        value = (value + (byte if byte < 128 else byte - 256)) & M
        value = (value + (value << 10)) & M
        value ^= value >> 6
    value = (value + (value << 3)) & M
    value ^= value >> 11
    return (value + (value << 15)) & M


def header_hash(raw: bytes) -> int:
    return joaat(raw[:0x160] + bytes(4) + raw[0x164:HDR], 0x4BF672ED)


def _r(x: int, n: int) -> int:
    return (x >> n) | ((x << (32 - n)) & M)


def _sha_continue(state, message: bytes, prefix_length: int = 64) -> bytes:
    total = prefix_length + len(message)
    padded = message + b"\x80" + b"\0" * ((55 - total) % 64) + struct.pack(">Q", total * 8)
    for off in range(0, len(padded), 64):
        w = list(struct.unpack_from(">16I", padded, off))
        for i in range(16, 64):
            x, y = w[i - 15], w[i - 2]
            w.append(
                (
                    w[i - 16]
                    + (_r(x, 7) ^ _r(x, 18) ^ (x >> 3))
                    + w[i - 7]
                    + (_r(y, 17) ^ _r(y, 19) ^ (y >> 10))
                )
                & M
            )
        a, b, c, d, e, f, g, h = state
        for k, word in zip(K, w):
            t = (h + (_r(e, 6) ^ _r(e, 11) ^ _r(e, 25)) + ((e & f) ^ ((~e) & g)) + k + word) & M
            q = ((_r(a, 2) ^ _r(a, 13) ^ _r(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) & M
            a, b, c, d, e, f, g, h = (t + q) & M, a, b, c, (d + t) & M, e, f, g
        state = tuple((x + y) & M for x, y in zip(state, (a, b, c, d, e, f, g, h)))
    return struct.pack(">8I", *state)


def integrity(raw: bytes) -> bytes:
    return _sha_continue(OUTER, _sha_continue(INNER, raw))


def _format_key() -> bytes:
    try:
        value = os.environ.get("GTA_VI_KEY") or (
            Path(__file__).resolve().parents[2] / "gta_vi.key"
        ).read_text(encoding="ascii")
        key = bytes.fromhex(value)
        if len(key) == 32:
            return key
    except (OSError, ValueError):
        pass
    raise ValueError("Для правки нужен локальный ключ формата в gta_vi.key (64 hex-символа).")


def crypt(data: bytes) -> bytes:
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise ValueError("Установите cryptography из requirements.txt.") from exc
    ctx = Cipher(algorithms.AES(_format_key()), modes.CTR(COUNTER)).encryptor()
    return ctx.update(data) + ctx.finalize()


def _lz4_library():
    name = ctypes.util.find_library("lz4")
    if not name:
        raise ValueError("Установите lz4 из requirements.txt.")
    lib = ctypes.CDLL(name)
    for fn in (lib.LZ4_decompress_safe, lib.LZ4_compress_default):
        fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        fn.restype = ctypes.c_int
    lib.LZ4_compressBound.argtypes = [ctypes.c_int]
    lib.LZ4_compressBound.restype = ctypes.c_int
    return lib


def decompress(blob: bytes, size: int) -> bytes:
    if not 0 < size <= LIMIT:
        raise ValueError("Недопустимый размер JSAV.")
    try:
        import lz4.block
    except ImportError:
        lib = _lz4_library()
        dst = ctypes.create_string_buffer(size)
        count = lib.LZ4_decompress_safe(blob, dst, len(blob), size)
        if count != size:
            raise ValueError("Некорректный блок LZ4.")
        return dst.raw
    try:
        result = lz4.block.decompress(blob, uncompressed_size=size)
    except lz4.block.LZ4BlockError as exc:
        raise ValueError("Некорректный блок LZ4.") from exc
    if len(result) != size:
        raise ValueError("Размер распакованных данных не совпадает.")
    return result


def compress(blob: bytes) -> bytes:
    blob = bytes(blob)
    if not 0 < len(blob) <= LIMIT:
        raise ValueError("Недопустимый размер JSAV.")
    try:
        import lz4.block
    except ImportError:
        lib = _lz4_library()
        bound = lib.LZ4_compressBound(len(blob))
        dst = ctypes.create_string_buffer(bound)
        count = lib.LZ4_compress_default(blob, dst, len(blob), bound)
        if count <= 0:
            raise ValueError("Ошибка сжатия LZ4.")
        return dst.raw[:count]
    return lz4.block.compress(blob, store_size=False)


@dataclass
class Token:
    start: int
    end: int
    kind: str
    value: object = None
    children: list[tuple[str, Token]] = field(default_factory=list)


_STRING = re.compile(rb'"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"')
_NUMBER = re.compile(rb"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_SPACE = re.compile(rb"[ \r\n\t]*")


class TokenReader:
    def __init__(self, raw: bytes):
        self.raw = raw
        self.pos = 0
        self.count = 0

    def space(self):
        self.pos = _SPACE.match(self.raw, self.pos).end()

    def take(self, byte: bytes) -> bool:
        self.space()
        if self.raw[self.pos : self.pos + 1] == byte:
            self.pos += 1
            return True
        return False

    def string(self) -> str:
        m = _STRING.match(self.raw, self.pos)
        if m is None:
            raise ValueError("Некорректная строка JSON.")
        self.pos = m.end()
        return json.loads(m.group())

    def value(self, depth=0) -> Token:
        self.space()
        self.count += 1
        if depth > 64 or self.count > 600000:
            raise ValueError("JSON превышает предел глубины или количества узлов.")
        start = self.pos
        b = self.raw[start : start + 1]
        if b in (b"{", b"["):
            self.pos += 1
            is_obj = b == b"{"
            end = b"}" if is_obj else b"]"
            children = []
            if not self.take(end):
                while True:
                    self.space()
                    if is_obj:
                        name = self.string()
                        if not self.take(b":"):
                            raise ValueError("В JSON ожидалось двоеточие.")
                    else:
                        name = f"[{len(children)}]"
                    children.append((name, self.value(depth + 1)))
                    if self.take(end):
                        break
                    if not self.take(b","):
                        raise ValueError("В JSON ожидалась запятая.")
            return Token(start, self.pos, "object" if is_obj else "array", children=children)
        if b == b'"':
            value = self.string()
            return Token(start, self.pos, "scalar", value)
        for word, value in ((b"true", True), (b"false", False), (b"null", None)):
            if self.raw.startswith(word, start):
                self.pos += len(word)
                return Token(start, self.pos, "scalar", value)
        match = _NUMBER.match(self.raw, start)
        if match:
            self.pos = match.end()
            number = json.loads(match.group())
            if isinstance(number, float) and not math.isfinite(number):
                raise ValueError("Неподдерживаемое числовое значение JSON.")
            return Token(start, self.pos, "scalar", number)
        raise ValueError("Некорректное значение JSON.")


@dataclass
class Document:
    jsav: bytes
    body_offset: int
    root: Token
    entries: tuple[tuple[int, int, int, int, int], ...]
    leaves: dict[int, Token]

    @classmethod
    def parse(cls, raw: bytes) -> Document:
        if len(raw) < 16 or len(raw) > LIMIT:
            raise ValueError("Недопустимый JSAV.")
        magic, version, nc, ns = struct.unpack_from("<4sIII", raw)
        if magic != b"JSAV" or version != 3 or nc + ns > 10000:
            raise ValueError("Поддерживается только JSAV v3.")
        idx_end = 16 + 20 * (nc + ns)
        off = (idx_end + 15) & ~15
        if off >= len(raw) or any(raw[idx_end:off]):
            raise ValueError("Неизвестный формат индекса JSAV.")
        body = raw[off:].rstrip(b"\0")
        reader = TokenReader(body)
        root = reader.value()
        reader.space()
        if reader.pos != len(body) or root.kind != "object":
            raise ValueError("Некорректный корневой JSON.")
        if [k for k, _ in root.children] != ["CodeSaveBlocks", "ScriptSaveBlocks"]:
            raise ValueError("Неизвестный формат корневого JSAV.")
        code, script = [v for _, v in root.children]
        if (
            code.kind != "array"
            or script.kind != "array"
            or (len(code.children), len(script.children)) != (nc, ns)
        ):
            raise ValueError("Число блоков JSAV не совпадает.")
        entries = tuple(struct.unpack_from("<5I", raw, 16 + 20 * i) for i in range(nc + ns))
        for entry, (_, block) in zip(entries, code.children + script.children):
            key, flag, reserved, pos, length = entry
            if (flag, reserved, pos, length) != (1, 0, off + block.start, block.end - block.start):
                raise ValueError("Несовпадение индекса JSAV.")
            if block.kind != "object" or not block.children:
                raise ValueError("Неверная структура блока JSAV.")
            inner = block.children[0][1]
            if not inner.children or inner.children[0][0] != f"$0x{key:08x}":
                raise ValueError("Хеш блока не совпадает с индексом.")
        leaves = {}

        def visit(t):
            if t.kind == "scalar":
                leaves[t.start] = t
            for _, child in t.children:
                visit(child)

        visit(root)
        return cls(raw, off, root, entries, leaves)

    def rebuild(self, changes: dict[int, object]) -> bytes:
        if not changes:
            return self.jsav
        patches = []
        for pos, value in sorted(changes.items()):
            token = self.leaves.get(pos)
            if token is None or token.value is None or type(token.value) is not type(value):
                raise ValueError("Изменение типа или неизвестного поля запрещено.")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("Число должно быть конечным.")
            if value != token.value:
                txt = json.dumps(value, ensure_ascii=True, allow_nan=False).encode("ascii")
                patches.append((token.start, token.end, txt))
        if not patches:
            return self.jsav
        body = self.jsav[self.body_offset :].rstrip(b"\0")
        chunks = []
        last = 0
        offsets = []
        delta = 0
        for a, b, v in patches:
            chunks.extend((body[last:a], v))
            delta += len(v) - (b - a)
            offsets.append((b, delta))
            last = b
        chunks.append(body[last:])
        edited = b"".join(chunks)
        from bisect import bisect_right

        positions = [p for p, _ in offsets]

        def shifted(pos):
            i = bisect_right(positions, pos) - 1
            return pos + (offsets[i][1] if i >= 0 else 0)

        prefix = bytearray(self.jsav[: self.body_offset])
        for i, (key, flags, reserved, absolute, size) in enumerate(self.entries):
            a = absolute - self.body_offset
            start, end = shifted(a), shifted(a + size)
            struct.pack_into(
                "<5I", prefix, 16 + i * 20, key, flags, reserved, self.body_offset + start, end - start
            )
        result = bytes(prefix) + edited
        result += bytes(16 - len(result) % 16)
        Document.parse(result)
        return result


@dataclass
class Asav:
    raw: bytes
    document: Document

    @classmethod
    def open(cls, raw: bytes) -> Asav:
        if not HDR + 48 <= len(raw) <= LIMIT or raw[:4] != b"ASAV":
            raise ValueError("Неполный или слишком большой ASAV.")
        platform, kind, mode, flags, hs, clear, decoded = struct.unpack_from("<7I", raw, 4)
        end = u32(raw, 0x168)
        if platform not in (1, 2) or (kind, mode, flags, hs) != (1, 3, 0x180, HDR):
            raise ValueError("Неподдерживаемый вариант ASAV.")
        if not HDR + 48 <= end <= len(raw) or (end - HDR - 32) % 16:
            raise ValueError("Недопустимый размер ASAV.")
        if platform == 2 and end != len(raw):
            raise ValueError("Неизвестный хвост Xbox ASAV.")
        if not HDR < clear <= end or not HDR < decoded <= LIMIT + HDR:
            raise ValueError("Недопустимые размеры содержимого.")
        if header_hash(raw) != u32(raw, 0x160):
            raise ValueError("Контрольная сумма заголовка ASAV не совпадает.")
        if not hmac.compare_digest(integrity(raw[: end - 32]), raw[end - 32 : end]):
            raise ValueError("Проверка кода целостности ASAV не пройдена.")
        padded = crypt(raw[HDR : end - 32])
        pad = padded[-1]
        if not 1 <= pad <= 16 or padded[-pad:] != bytes([pad]) * pad:
            raise ValueError("Некорректное дополнение PKCS#7.")
        comp = padded[:-pad]
        if len(comp) + HDR != clear:
            raise ValueError("Размер сжатых данных не совпадает.")
        return cls(raw, Document.parse(decompress(comp, decoded - HDR)))

    def encode(self, changes: dict[int, object]) -> bytes:
        jsav = self.document.rebuild(changes)
        if jsav == self.document.jsav:
            return self.raw
        comp = compress(jsav)
        pad = 16 - len(comp) % 16
        ct = crypt(comp + bytes([pad]) * pad)
        end = HDR + len(ct) + 32
        if end > LIMIT:
            raise ValueError("Размер результата превышает предел сохранения.")
        oldend = u32(self.raw, 0x168)
        if oldend < len(self.raw) and end > len(self.raw):
            raise ValueError("Результат не помещается в исходный фиксированный контейнер.")
        hdr = bytearray(self.raw[:HDR])
        struct.pack_into("<II", hdr, 0x18, HDR + len(comp), HDR + len(jsav))
        struct.pack_into("<I", hdr, 0x168, end)
        struct.pack_into("<I", hdr, 0x160, header_hash(hdr))
        covered = bytes(hdr) + ct
        result = covered + integrity(covered)
        if oldend < len(self.raw):
            result += self.raw[end:]
        checked = Asav.open(result)
        if checked.document.jsav != jsav:
            raise ValueError("Ошибка повторной проверки сохранения.")
        return result


def companion(raw: bytes, template: bytes) -> bytes:
    """Rebuild the Xbox Save Game Header, preserving all other metadata."""
    if len(template) != 296 or u32(template, 0) != 6 or u32(raw, 4) != 2:
        raise ValueError("Неизвестный формат файла 1.")
    out = bytearray(template)
    struct.pack_into("<II", out, 4, len(raw), joaat(raw))
    out[0x10:0x18] = raw[0x20:0x28]
    # The list value at 0x18 and the final unknown bytes remain untouched.
    out[0x1C:0x24] = raw[0x18:0x20]
    out[0x24:0x124] = raw[0x28:0x128]
    value = 0
    for a, b in ((0x10, 0x18), (0x24, 0x124), (0x18, 0x1C), (0x1C, 0x20), (0x20, 0x24), (8, 12)):
        value = joaat(out[a:b], value)
    struct.pack_into("<I", out, 12, value)
    return bytes(out)

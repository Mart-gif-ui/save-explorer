"""Утилиты: магик-байты, безопасный unpickle, diff, JSON-сериализация."""
from __future__ import annotations

import base64
import builtins
import io
import json
import pickle
from typing import Any


class RestrictedPickleError(Exception):
    """Pickle потребовал загрузку небезопасных объектов."""


class NeedsConfirmation(Exception):
    """Для продолжения нужно явное согласие пользователя (риск выполнения кода)."""


_ALLOWED_BUILTINS = {
    "dict", "list", "tuple", "set", "frozenset", "str", "bytes", "bytearray",
    "int", "float", "bool", "complex", "range", "slice", "object",
}


class _RestrictedUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str):
        if module in ("builtins", "__main__") and name in _ALLOWED_BUILTINS:
            obj = getattr(builtins, name, None)
            if obj is not None:
                return obj
        raise RestrictedPickleError(f"Запрещённый объект в pickle: {module}.{name}")


def safe_unpickle(data: bytes):
    """Ограниченный unpickle: позволяет только безопасные встроенные типы."""
    try:
        return _RestrictedUnpickler(io.BytesIO(data)).load()
    except RestrictedPickleError:
        raise
    except Exception as exc:
        raise RestrictedPickleError(f"Не удалось безопасно распаковать: {exc}") from exc


def unpickle_full(data: bytes):
    """Полное распаковывание pickle (выполняет код движка — только после предупреждения)."""
    return pickle.loads(data)


# --------------------------------------------------------------------------
# "Мягкий" (lenient) unpickle: объекты движка заменяются на их состояние.
# Код НЕ выполняется, модули движка НЕ импортируются — безопасно.
# --------------------------------------------------------------------------

_SAFE_REPLICAS: dict = {}  # {(module, name): replica-класс}


class _ShimNode:
    """Контейнер и «рецепт» объекта движка Ren'Py.

    При распаковке pickle подменяет классы движка и ЗАПОМИНАЕТ точный рецепт,
    чтобы при пересохранении воспроизвести способ создания объекта:
    - ``_call_args`` — объект создавался вызовом ``REDUCE fn(args)``;
    - ``_listitems`` / ``_dictitems`` — содержимое list/dict-подклассов
      (опкоды ``APPENDS`` / ``SETITEMS``);
    - ``_state`` — состояние объекта (``SETSTATE``, обычно ``__dict__``).

    ``__reduce__`` возвращает ``(тип, (), state, listitems, dictitems)`` или
    ``(тип, call_args)`` — при ``pickle.dumps`` это даёт ``GLOBAL <модуль.имя>``
    с исходным именем при записи через ``pickle_dump_lenient``.
    """

    # Классовые дефолты важны: pickle создаёт объекты через NEWOBJ (без __init__),
    # и атрибуты-состояния должны существовать с самого начала.
    _call_args = None
    _listitems = None
    _dictitems = None
    _state = None
    _new_args = ()
    _new_kwargs = None

    def __new__(cls, *args, **kwargs):
        node = object.__new__(cls)
        node._new_args = args
        node._new_kwargs = kwargs
        return node

    def __init__(self, *args, **kwargs):
        self._call_args = None
        self._listitems = None
        self._dictitems = None
        self._state = None
        # __init__ runs for REDUCE, including calls with no arguments.
        # NEWOBJ skips it and retains the arguments captured by __new__.
        self._call_args = args

    def __setstate__(self, state):
        self._state = state

    def append(self, item):
        if self._listitems is None:
            self._listitems = []
        self._listitems.append(item)

    def extend(self, items):
        if self._listitems is None:
            self._listitems = []
        self._listitems.extend(items)

    def __setitem__(self, key, value):
        # SETITEM(S) can contain integer dictionary keys. Only APPEND(S)
        # establishes a list; the key's type does not identify the container.
        if self._listitems is not None:
            self._listitems[key] = value
        elif self._dictitems is None and isinstance(self._state, dict):
            self._state[key] = value
        else:
            if self._dictitems is None:
                self._dictitems = {}
            self._dictitems[key] = value

    # --- "python-представление" для дерева/правок ----------------------
    def _body(self):
        if self._dictitems is not None:
            return self._dictitems
        if self._listitems is not None:
            return self._listitems
        if isinstance(self._state, dict):
            return {k: v for k, v in self._state.items()
                    if not (isinstance(k, str) and k.startswith("__"))}
        return {}

    def shim_kind(self) -> str:
        if self._call_args is not None:
            return "call"
        if self._listitems is not None:
            return "list"
        if self._dictitems is not None:
            return "dict"
        return "obj"

    def items(self):
        return self._body().items()

    def keys(self):
        return self._body().keys()

    def values(self):
        return self._body().values()

    def __iter__(self):
        return iter(self._body())

    def __len__(self):
        return len(self._body())

    def __contains__(self, key):
        return key in self._body()

    def __getitem__(self, key):
        return self._body()[key]

    def get(self, key, default=None):
        return self._body().get(key, default) if isinstance(self._body(), dict) else default

    def update(self, other):
        self._dictitems.update(other)

    def __reduce__(self):
        if self._call_args is not None:
            return (type(self), self._call_args, self._state,
                    iter(self._listitems) if self._listitems else None,
                    iter(self._dictitems.items()) if self._dictitems else None)
        import copyreg
        if self._new_kwargs:
            return (copyreg.__newobj_ex__, (type(self), self._new_args, self._new_kwargs),
                    self._state, iter(self._listitems) if self._listitems else None,
                    iter(self._dictitems.items()) if self._dictitems else None)
        # Современный pickle не эмитит опкод NEWOBJ (которым писал Ren'Py):
        # он применяет REDUCE. Чтобы воспроизвести те же МЕХАНИКИ, что у
        # Ren'Py (NEWOBJ = только __new__, без __init__), восстанавливаем
        # реплику через copyreg.__newobj__ — это ровно cls.__new__(cls).
        return (copyreg.__newobj__, (type(self),) + self._new_args, self._state,
                iter(self._listitems) if self._listitems else None,
                iter(self._dictitems.items()) if self._dictitems else None)

    def __repr__(self):
        return f"<ShimNode {type(self).__module__}.{type(self).__qualname__}: {self._body()!r}>"


def _make_replica(module: str, name: str):
    key = (module, name)
    if key not in _SAFE_REPLICAS:
        _SAFE_REPLICAS[key] = type(name, (_ShimNode,), {
            "__module__": module,
            "__qualname__": name,
            "_pickle_global": key,
        })
    return _SAFE_REPLICAS[key]


class _ShimPickler(pickle._Pickler):
    """Write original GLOBAL names without installing fake Python modules."""

    def save_type(self, obj):
        if issubclass(obj, _ShimNode) and obj is not _ShimNode:
            module, name = obj._pickle_global
            if "\n" in module or "\n" in name:
                raise pickle.PicklingError("Invalid pickle global name")
            self.write(pickle.GLOBAL + module.encode("utf-8") + b"\n"
                       + name.encode("utf-8") + b"\n")
            self.memoize(obj)
        else:
            super().save_type(obj)

    dispatch = pickle._Pickler.dispatch.copy()
    dispatch[type] = save_type


def pickle_dump_lenient(value: Any) -> bytes:
    stream = io.BytesIO()
    _ShimPickler(stream, protocol=2).dump(value)
    return stream.getvalue()


class _ShimUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str):
        # Resolve only primitive constructors. All other globals, including
        # datetime with an unavailable third-party tzinfo, remain recipes.
        # Mixing real stdlib objects with engine shims breaks their invariants.
        if module in ("builtins", "__builtin__") and name in _ALLOWED_BUILTINS:
            return getattr(builtins, name)
        if module == "_codecs" and name == "encode":
            # Python's protocol-2 representation of bytes.
            import codecs
            return codecs.encode
        return _make_replica(module, name)


_CYCLE_MARKER = {"__cycle__": "циклическая ссылка — не показывается"}


def is_dictlike(value: Any) -> bool:
    """Простые dict ИЛИ dict-контейнеры распентов (не list/call и не скаляр)."""
    if isinstance(value, _ShimNode):
        return value.shim_kind() in ("dict", "obj")
    if isinstance(value, (str, bytes, bytearray, list, tuple, set, frozenset)):
        return False
    return isinstance(value, dict) or (
        hasattr(type(value), "keys") and hasattr(type(value), "items"))


def is_listlike(value: Any) -> bool:
    """Простые list/tuple ИЛИ shim-контейнеры-списки."""
    if isinstance(value, (list, tuple)):
        return True
    return (
        isinstance(value, _ShimNode)
        and value.shim_kind() == "list")


def _plainify(value: Any, _memo: dict | None = None) -> Any:
    """Преобразование shim-структур в простые list/dict/scalar (циклы → маркер)."""
    if _memo is None:
        _memo = {}

    if isinstance(value, (bool, int, float, str, bytes, type(None))):
        return value
    if isinstance(value, _ShimNode):
        if value.shim_kind() == "call":
            return {"__call__": f"{type(value).__module__}.{type(value).__qualname__}"}
        return _plainify(value._body(), _memo)

    obj_id = id(value)
    if obj_id in _memo:
        return _memo[obj_id]
    _memo[obj_id] = _CYCLE_MARKER

    if isinstance(value, dict):
        result = {_plainify(k, _memo): _plainify(v, _memo) for k, v in value.items()}
        _memo[obj_id] = result
        return result
    if isinstance(value, (list, tuple)):
        items = [_plainify(v, _memo) for v in value]
        result = items if isinstance(value, list) else tuple(items)
        _memo[obj_id] = result
        return result
    _memo[obj_id] = value
    return value


def pickle_load_lenient(data: bytes) -> Any:
    """Распаковка pickle без выполнения кода: классы движка → реплики-«рецепты».

    Результат пригоден и для чтения, и для пересборки через ``pickle_dump_lenient``.
    """
    try:
        return _ShimUnpickler(io.BytesIO(data)).load()
    except Exception as exc:
        raise RestrictedPickleError(f"Не удалось «мягко» распаковать pickle: {exc}") from exc


# --------------------------------------------------------------------------
# UTF-16-обёртка ZIP (файлы, прошедшие порчу кодировки).
# --------------------------------------------------------------------------

def unwrap_utf16_zip(data: bytes) -> bytes | None:
    """Пытается распаковать UTF-16-текст, содержащий ZIP. Возвращает байты или None.

    Файл вида ``FE FF 00 50 00 4B ...`` — это ZIP, где каждый байт записан
    UTF-16-символом (байт + старший 0x00). Такой файл — результат порчи
    при перекодировке; распаковываем, если получившееся — валидный ZIP.
    """
    if not data or len(data) < 4:
        return None
    try:
        text = data.decode("utf-16")
    except (UnicodeDecodeError, ValueError):
        return None
    try:
        real = bytearray(len(text))
        for i, ch in enumerate(text):
            code = ord(ch)
            if code > 0xFF:
                return None
            real[i] = code
    except (TypeError, OverflowError):
        return None
    return bytes(real)


def looks_like_utf16_zip(data: bytes) -> bool:
    """True, если файл содержит UTF-16-текст, начинающийся с ``PK`` (ZIP в порче).

    Используется, чтобы не показывать такое как «бинарный hex-мусор», а дать
    понятное пояснение.
    """
    try:
        if len(data) >= 4 and data[:2] in (b"\xfe\xff", b"\xff\xfe"):
            return data.decode("utf-16").startswith("PK")
    except (UnicodeDecodeError, ValueError):
        return False
    return False


def magic_bytes(path: str, n: int = 16) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read(n)
    except OSError:
        return b""


def human_size(num: float | None, suffix: str = "Б") -> str:
    if num is None:
        return "—"
    if num < 1024:
        return f"{num:.0f} {suffix}"
    for unit in ["КБ", "МБ", "ГБ", "ТБ"]:
        num /= 1024.0
        if num < 1024:
            return f"{num:.1f} {unit}"
    return f"{num:.1f} ПБ"


def hex_dump(data: bytes, columns: int = 16) -> list[str]:
    lines: list[str] = []
    for off in range(0, len(data), columns):
        chunk = data[off : off + columns]
        hexpart = " ".join(f"{b:02X}" for b in chunk)
        hexpart = hexpart.ljust(columns * 3 - 1)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{off:08X}  {hexpart}  |{asc}|")
    return lines


def contains_magic(path: str, magic: bytes) -> bool:
    return magic_bytes(path, len(magic)) == magic


def get_by_ref(root: Any, ref: tuple) -> Any:
    cur = root
    for key in ref:
        cur = cur[key]
    return cur


def set_by_ref(root: Any, ref: tuple, value: Any) -> None:
    def replace(container, path):
        key = path[0]
        updated = replace(container[key], path[1:]) if len(path) > 1 else value
        if isinstance(container, tuple):
            items = list(container)
            items[key] = updated
            return tuple(items)
        container[key] = updated
        return container

    replace(root, ref)


def to_jsonable(value: Any, _memo: set | None = None) -> Any:
    """Преобразует любое значение в JSON-совместимое (с защитой от циклов)."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, bytes):
        return {"__bytes__": base64.b64encode(value).decode("ascii")}
    if _memo is None:
        _memo = set()
    obj_id = id(value)
    if obj_id in _memo:
        return {"__cycle__": True}
    _memo.add(obj_id)
    try:
        if is_listlike(value):
            return [to_jsonable(_v, _memo) for _v in value]
        if is_dictlike(value):
            return {str(_k): to_jsonable(_v, _memo) for _k, _v in value.items()}
        if isinstance(value, (set, frozenset)):
            return [to_jsonable(_v, _memo) for _v in value]
    finally:
        _memo.discard(obj_id)
    return {"__repr__": repr(value)}


def json_dumps_pretty(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return repr(value)


def node_to_dict(node) -> dict:
    return {
        "key": node.key,
        "type": node.node_type,
        "value": to_jsonable(node.value),
        "children": [node_to_dict(_c) for _c in node.children],
    }


def export_state(engine: str, source_path: str, root, edits: list) -> dict:
    return {
        "app": "Save Explorer",
        "version": 1,
        "engine": engine,
        "source_path": source_path,
        "tree": node_to_dict(root),
        "edits": [e.as_dict() for e in edits],
    }


def import_state(payload: dict) -> tuple[str | None, dict | None, object | None]:
    """Возвращает (source_path, tree_dict, edits)."""
    path = payload.get("source_path")
    tree = payload.get("tree")
    edits = payload.get("edits")
    return path, tree, edits


# --------------------------------------------------------------------------
# Простой diff значений "до"/"после".
# --------------------------------------------------------------------------

def value_to_lines(value: Any, limit: int = 4000) -> list[str]:
    text = json_dumps_pretty(to_jsonable(value))
    lines = text.splitlines()
    if len(lines) > limit:
        return lines[:limit] + ["… (обрезано)"]
    return lines


def diff_lines(a: list[str], b: list[str]) -> list[tuple[str, str]]:
    """LCS-дифф. Возвращает строки с кодами: ' ' совпала, '-' удалена, '+' добавлена."""
    n, m = len(a), len(b)
    if n * m > 4_000_000:
        return [("", "+")] * 0 + [("".join(b), "+")]  # грубая замена для гигантских текстов
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if a[i] == b[j]:
                dp[i][j] = 1 + dp[i + 1][j + 1]
            else:
                dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
    out: list[tuple[str, str]] = []
    i = j = 0
    while i < n and j < m:
        if a[i] == b[j]:
            out.append((a[i], " "))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            out.append((a[i], "-"))
            i += 1
        else:
            out.append((b[j], "+"))
            j += 1
    while i < n:
        out.append((a[i], "-"))
        i += 1
    while j < m:
        out.append((b[j], "+"))
        j += 1
    return out

"""Узел дерева сохранения."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class TreeNode:
    """Узел, из которого строится дерево в UI.

    children — вложенные узлы; parent проставляется автоматически.
    meta — служебная информация движка (например, ``ref`` — путь к значению
    внутри корневого объекта сохранения).
    """

    key: str
    value: Any = None
    children: list[TreeNode] = field(default_factory=list)
    node_type: str = "value"  # value | dir | file | table | row | cell | hex
    parent: TreeNode | None = field(default=None, repr=False, compare=False)
    meta: dict = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        for _c in self.children:
            _c.parent = self

    def add_child(self, child: TreeNode) -> TreeNode:
        child.parent = self
        self.children.append(child)
        return child

    def insert_child(self, index: int, child: TreeNode) -> TreeNode:
        child.parent = self
        self.children.insert(index, child)
        return child

    def remove_child(self, child: TreeNode) -> None:
        if child in self.children:
            self.children.remove(child)
            child.parent = None

    def path_tokens(self) -> list[str]:
        out: list[str] = []
        node: TreeNode | None = self
        while node is not None:
            out.append(node.key)
            node = node.parent
        out.reverse()
        return out

    def path_str(self, sep: str = "/") -> str:
        return sep.join(self.path_tokens())

    def find(self, predicate: Callable[[TreeNode], bool]) -> TreeNode | None:
        """Поиск узла в поддереве (включая сам узел)."""
        if predicate(self):
            return self
        for _c in self.children:
            hit = _c.find(predicate)
            if hit is not None:
                return hit
        return None

    def walk(self):
        """Обход узлов в глубину."""
        yield self
        for _c in self.children:
            yield from _c.walk()

    def count_nodes(self) -> int:
        return 1 + sum(c.count_nodes() for c in self.children)


def value_type_name(value: Any) -> str:
    if value is None:
        return "none"
    name = type(value).__name__
    if name == "bool":
        return "bool"
    if name == "int":
        return "int"
    if name == "float":
        return "float"
    if name == "str":
        return "str"
    if name == "bytes":
        return "bytes"
    if name in ("list", "tuple", "set", "frozenset", "dict"):
        return name
    return name


def display_value(value: Any, limit: int = 120) -> str:
    """Человекочитаемое значение для таблицы."""
    if value is None:
        return "None"
    if isinstance(value, bytes):
        if len(value) > 16:
            return f"bytes[{len(value)}] {value[:16].hex()}…"
        return f"bytes {value.hex()}"
    text = repr(value)
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text
"""Модель дерева для QTreeView с поиском/фильтром и подсветкой совпадений."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractItemModel, QModelIndex, Qt
from PySide6.QtGui import QBrush, QColor

from core.models.tree_node import TreeNode, display_value, value_type_name

_ROOT_INDEX = QModelIndex()
MATCH_COLOR = QBrush(QColor("#ffd54f"))


class TreeModel(QAbstractItemModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._root: TreeNode | None = None
        self._filter: str = ""
        self._only_matches = True
        self._filter_cache: dict[int, bool] = {}
        self._visible_cache: dict[int, list[TreeNode]] = {}

    # ---------------------------------------------------------------- root

    def set_root(self, root: TreeNode | None) -> None:
        self.beginResetModel()
        self._root = root
        self._filter_cache.clear()
        self._visible_cache.clear()
        self.endResetModel()

    def refresh(self) -> None:
        if self._only_matches and self._filter.startswith("value:"):
            self.set_filter(self._filter, True)
            return
        self._filter_cache.clear()
        self._visible_cache.clear()
        self.layoutChanged.emit()

    def root_node(self) -> TreeNode | None:
        return self._root

    def set_filter(self, text: str, only_matches: bool = True) -> None:
        self.beginResetModel()
        self._filter = (text or "").strip().lower()
        self._only_matches = only_matches
        self._filter_cache.clear()
        self._visible_cache.clear()
        self.endResetModel()

    # ---------------------------------------------------------------- helpers

    def node_from_index(self, index: QModelIndex) -> TreeNode | None:
        if not index.isValid() or self._root is None:
            return None
        return index.internalPointer()

    def index_from_node(self, node: TreeNode | None) -> QModelIndex:
        if node is None or node is self._root or node.parent is None:
            return QModelIndex()
        for row, child in enumerate(self._visible_children(node.parent)):
            if child is node:
                return self.createIndex(row, 0, node)
        return QModelIndex()

    def _node_visible(self, node: TreeNode) -> bool:
        if not self._filter:
            return True
        key = id(node)
        if key in self._filter_cache:
            return self._filter_cache[key]
        hit = self._is_match(node)
        if not hit:
            for child in node.children:
                if self._node_visible(child):
                    hit = True
                    break
        self._filter_cache[key] = hit
        return hit

    def _visible_children(self, node: TreeNode) -> list[TreeNode]:
        if not self._filter or not self._only_matches:
            return node.children
        if id(node) not in self._visible_cache:
            self._visible_cache[id(node)] = [c for c in node.children if self._node_visible(c)]
        return self._visible_cache[id(node)]

    def _is_match(self, node: TreeNode) -> bool:
        if self._filter.startswith("value:"):
            query = self._filter[6:].strip()
            return bool(query and node.node_type in ("value", "cell")
                        and str(node.value).lower() == query)
        return bool(self._filter and node.key and (self._filter in node.key.lower()))

    # ---------------------------------------------------------------- Qt API

    def index(self, row: int, column: int, parent: QModelIndex = _ROOT_INDEX) -> QModelIndex:
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        node = self.node_from_index(parent) or self._root
        if node is None:
            return QModelIndex()
        children = self._visible_children(node)
        if row >= len(children):
            return QModelIndex()
        return self.createIndex(row, column, children[row])

    def parent(self, index: QModelIndex) -> QModelIndex:
        if not index.isValid():
            return QModelIndex()
        node = index.internalPointer()
        if node is None or node.parent is None or node.parent is self._root:
            return QModelIndex()
        return self.index_from_node(node.parent)

    def rowCount(self, parent: QModelIndex = _ROOT_INDEX) -> int:
        if parent.column() > 0:
            return 0
        node = self.node_from_index(parent) if parent.isValid() else self._root
        if node is None:
            return 0
        return len(self._visible_children(node))

    def columnCount(self, parent: QModelIndex = _ROOT_INDEX) -> int:
        return 3

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        node = index.internalPointer() if index.isValid() else None
        if node is None:
            return None
        col = index.column()
        if role == Qt.DisplayRole:
            if col == 0:
                return node.key
            if col == 1:
                return self._value_text(node)
            if col == 2:
                if node.node_type == "file":
                    info = node.meta.get("entry")
                    if info is not None and hasattr(info, "file_size"):
                        return "файл"
                    return "файл"
                return value_type_name(node.value)
        if role == Qt.ForegroundRole:
            if self._filter and self._is_match(node):
                return MATCH_COLOR
            if node.node_type == "file":
                return QBrush(QColor("#8fd3ff"))
            if node.node_type == "table":
                return QBrush(QColor("#b492ff"))
        if role == Qt.ToolTipRole:
            return node.path_str("/")
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlags:
        if not index.isValid():
            return Qt.NoItemFlags
        return Qt.ItemIsEnabled | Qt.ItemIsSelectable

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole) -> Any:
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return ["Имя", "Значение", "Тип"][section]
        return None

    @staticmethod
    def _value_text(node: TreeNode) -> str:
        if node.node_type in ("dir", "table", "row"):
            return f"({len(node.children)} элементов)" if node.children else ""
        if node.node_type == "file":
            info = node.meta.get("entry")
            if info is not None and hasattr(info, "file_size"):
                from core.utils import human_size

                return human_size(info.file_size)
            return "файл"
        return display_value(node.value)

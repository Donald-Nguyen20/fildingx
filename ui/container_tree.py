"""ui/container_tree.py — Org-chart container manager widget.

Three ways to show them, picked over the search field:
  LIST — a tree (the first shown)
  TB   — an org chart from the top down
  LR   — an org chart from left to right
"""
from __future__ import annotations
import os
from typing import Dict, List, Optional, Tuple

from PySide6.QtWidgets import (
    QGraphicsView, QGraphicsScene, QGraphicsItem,
    QMenu, QInputDialog, QMessageBox, QSplitter, QStackedWidget,
    QWidget, QVBoxLayout, QListWidget, QListWidgetItem, QLineEdit,
    QTreeWidget, QTreeWidgetItem,
)
from PySide6.QtCore import Qt, Signal, QRectF
from PySide6.QtGui import QColor, QPen, QPainter, QFont, QCursor

from core import doc_category, long_paths
from ui import icons, kit, rows, themes

# ── Node dimensions ───────────────────────────────────────────────────────────
NODE_W = 160
NODE_H = 46

# ── LR layout constants ───────────────────────────────────────────────────────
LR_H_GAP = 40
LR_V_GAP = 14

# ── TB layout constants ───────────────────────────────────────────────────────
TB_V_GAP = 40
TB_H_GAP = 20

ROOT_X = 20
ROOT_Y = 20

# ── What a file's row carries: its kind (a key of doc_category), and whether it is still there
_KIND_ROLE, _THERE_ROLE = Qt.UserRole + 1, Qt.UserRole + 2


# ── LR layout algorithm ───────────────────────────────────────────────────────

def _lr_subtree_height(name: str, children: Dict[str, List[str]]) -> float:
    kids = children.get(name, [])
    if not kids:
        return NODE_H
    return max(NODE_H,
               sum(_lr_subtree_height(k, children) for k in kids)
               + LR_V_GAP * (len(kids) - 1))


def _lr_place(name: str, x: float, y: float,
              children: Dict[str, List[str]],
              positions: Dict[str, Tuple[float, float]]):
    h = _lr_subtree_height(name, children)
    positions[name] = (x, y + h / 2 - NODE_H / 2)
    kids = children.get(name, [])
    cy = y
    for k in kids:
        kh = _lr_subtree_height(k, children)
        _lr_place(k, x + NODE_W + LR_H_GAP, cy, children, positions)
        cy += kh + LR_V_GAP


def _lr_compute(roots: List[str],
                children: Dict[str, List[str]]) -> Dict[str, Tuple[float, float]]:
    positions: Dict[str, Tuple[float, float]] = {}
    y = ROOT_Y
    for r in roots:
        _lr_place(r, ROOT_X, y, children, positions)
        y += _lr_subtree_height(r, children) + LR_V_GAP * 3
    return positions


# ── TB layout algorithm ───────────────────────────────────────────────────────

def _tb_subtree_width(name: str, children: Dict[str, List[str]]) -> float:
    kids = children.get(name, [])
    if not kids:
        return NODE_W
    return max(NODE_W,
               sum(_tb_subtree_width(k, children) for k in kids)
               + TB_H_GAP * (len(kids) - 1))


def _tb_place(name: str, x: float, y: float,
              children: Dict[str, List[str]],
              positions: Dict[str, Tuple[float, float]]):
    w = _tb_subtree_width(name, children)
    positions[name] = (x + (w - NODE_W) / 2, y)
    kids = children.get(name, [])
    cx = x
    for k in kids:
        kw = _tb_subtree_width(k, children)
        _tb_place(k, cx, y + NODE_H + TB_V_GAP, children, positions)
        cx += kw + TB_H_GAP


def _tb_compute(roots: List[str],
                children: Dict[str, List[str]]) -> Dict[str, Tuple[float, float]]:
    positions: Dict[str, Tuple[float, float]] = {}
    x = ROOT_X
    for r in roots:
        _tb_place(r, x, ROOT_Y, children, positions)
        x += _tb_subtree_width(r, children) + TB_H_GAP * 3
    return positions


# ── Node item ─────────────────────────────────────────────────────────────────

class _ContainerNode(QGraphicsItem):
    def __init__(self, name: str, canvas: "ContainerCanvas", file_count: int = 0):
        super().__init__()
        self.name       = name
        self.canvas     = canvas
        self.file_count = file_count
        self._hovered      = False
        self._dimmed       = False
        self._highlighted  = False
        self.setFlag(QGraphicsItem.ItemIsSelectable)
        self.setAcceptHoverEvents(True)

    def boundingRect(self) -> QRectF:
        return QRectF(0, 0, NODE_W, NODE_H)

    def paint(self, painter: QPainter, option, widget=None):
        c = themes.now()
        if self._dimmed:
            ground, edge, ink = c.page, c.line, c.ink3
        elif self.isSelected():
            ground, edge, ink = c.accent, c.accent, c.on_accent
        elif self._highlighted:
            ground, edge, ink = c.amber_bg, c.amber, c.ink
        else:
            ground, edge, ink = (c.soft if self._hovered else c.card), (c.accent if self._hovered else c.line), c.ink

        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(edge), 1.2))
        painter.setBrush(QColor(ground))
        painter.drawRoundedRect(self.boundingRect().adjusted(1, 1, -1, -1), 10, 10)
        font = QFont(themes.FONT[0])
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(QColor(ink))
        painter.drawText(QRectF(10, 0, NODE_W - 44, NODE_H), Qt.AlignVCenter | Qt.AlignLeft | Qt.TextWordWrap, self.name)

        pill = QRectF(NODE_W - 32, NODE_H / 2 - 9, 25, 18)
        ground = QColor(ink)
        ground.setAlpha(28)
        painter.setPen(Qt.NoPen)
        painter.setBrush(ground)
        painter.drawRoundedRect(pill, 9, 9)
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor(ink))
        painter.drawText(pill, Qt.AlignCenter, str(self.file_count))

    def hoverEnterEvent(self, e):
        self._hovered = True;  self.update()

    def hoverLeaveEvent(self, e):
        self._hovered = False; self.update()

    def mousePressEvent(self, e):
        super().mousePressEvent(e)
        self.canvas.on_node_clicked(self.name)

    def contextMenuEvent(self, e):
        self.canvas.widget.show_container_menu(self.name)


# ── Canvas ────────────────────────────────────────────────────────────────────

class ContainerCanvas(QGraphicsView):
    def __init__(self, widget: "ContainerOrgChartWidget"):
        super().__init__(objectName="chart")
        self.widget       = widget
        self._scene       = QGraphicsScene(self)
        self._search_text = ""
        self.setScene(self._scene)
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setMinimumHeight(160)
        self._nodes: Dict[str, _ContainerNode] = {}

    def rebuild(self, containers: Dict, parents: Dict[str, str],
                selected: Optional[str], direction: str = "TB"):
        self._scene.clear()
        self._nodes = {}
        if not containers:
            return

        all_names = list(containers.keys())
        children: Dict[str, List[str]] = {n: [] for n in all_names}
        roots: List[str] = []
        for name in all_names:
            p = parents.get(name)
            if p and p in children:
                children[p].append(name)
            else:
                roots.append(name)

        positions = _tb_compute(roots, children) if direction == "TB" \
                    else _lr_compute(roots, children)

        edge_pen = QPen(QColor(themes.now().ink3), 1.2)
        for name, (x, y) in positions.items():
            kids = children.get(name, [])
            if not kids:
                continue
            if direction == "TB":
                px_c  = x + NODE_W / 2
                py_b  = y + NODE_H
                mid_y = py_b + TB_V_GAP / 2
                self._scene.addLine(px_c, py_b, px_c, mid_y, edge_pen).setZValue(-1)
                cx_list = [positions[k][0] + NODE_W / 2 for k in kids]
                self._scene.addLine(min(cx_list), mid_y, max(cx_list), mid_y, edge_pen).setZValue(-1)
                for k in kids:
                    ckx = positions[k][0] + NODE_W / 2
                    self._scene.addLine(ckx, mid_y, ckx, positions[k][1], edge_pen).setZValue(-1)
            else:
                px    = x + NODE_W
                py_c  = y + NODE_H / 2
                mid_x = px + LR_H_GAP / 2
                self._scene.addLine(px, py_c, mid_x, py_c, edge_pen).setZValue(-1)
                cy_list = [positions[k][1] + NODE_H / 2 for k in kids]
                self._scene.addLine(mid_x, min(cy_list), mid_x, max(cy_list), edge_pen).setZValue(-1)
                for k in kids:
                    cky = positions[k][1] + NODE_H / 2
                    self._scene.addLine(mid_x, cky, positions[k][0], cky, edge_pen).setZValue(-1)

        for name, (x, y) in positions.items():
            count = len(containers.get(name, []))
            node  = _ContainerNode(name, self, file_count=count)
            node.setPos(x, y)
            node.setSelected(name == selected)
            self._scene.addItem(node)
            self._nodes[name] = node

        self._scene.setSceneRect(
            self._scene.itemsBoundingRect().adjusted(-20, -20, 20, 20)
        )
        self._apply_highlight()

    def highlight(self, text: str):
        self._search_text = text.strip().lower()
        self._apply_highlight()

    def _apply_highlight(self):
        q = self._search_text
        for name, node in self._nodes.items():
            node._dimmed      = bool(q) and q not in name.lower()
            node._highlighted = bool(q) and q in name.lower()
            node.update()

    def on_node_clicked(self, name: str):
        self.widget.on_container_selected(name)

    def contextMenuEvent(self, event):
        if self.itemAt(event.pos()) is None:
            menu = QMenu(self)
            menu.addAction(icons.icon("plus"), "New Container").triggered.connect(
                self.widget.create_root_container
            )
            menu.exec(event.globalPos())
        else:
            super().contextMenuEvent(event)

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.scale(factor, factor)


# ── Main widget ───────────────────────────────────────────────────────────────

class ContainerOrgChartWidget(QWidget):
    containers_changed          = Signal(dict, dict)
    file_open_requested         = Signal(str)
    file_clicked                = Signal(str)
    file_context_menu_requested = Signal(str, str, bool)
    fullscreen_requested        = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._containers: Dict           = {}
        self._parents:    Dict[str, str] = {}
        self._selected:   Optional[str]  = None
        self._setup_ui()

    # ── UI setup ──────────────────────────────────────────────────────────────

    def _setup_ui(self):
        """The containers, as a list or as a chart, over the files of the one that is picked."""
        self._shapes = kit.Segments([("LIST", "List", "The containers as a list"),
                                     ("TB", "Down", "A chart, from the top down"),
                                     ("LR", "Across", "A chart, from left to right")])
        self._shapes.picked.connect(lambda _shape: self._show_containers())
        self._btn_whole = kit.button("", "expand", self.fullscreen_requested.emit,
                                     "Give the containers the whole window, or make room for the tab again", "quiet")
        self.search_bar = QLineEdit(placeholderText="Search containers…")
        self.search_bar.textChanged.connect(self._on_search_changed)

        self._containers_list = tree = QTreeWidget()
        tree.setHeaderHidden(True)
        tree.setIndentation(18)
        tree.itemClicked.connect(lambda item, _col: self.on_container_selected(item.data(0, Qt.UserRole)))
        tree.setContextMenuPolicy(Qt.CustomContextMenu)
        tree.customContextMenuRequested.connect(self._show_list_context_menu)
        self.canvas = ContainerCanvas(self)
        self._top_stack = QStackedWidget()
        self._top_stack.addWidget(tree)
        self._top_stack.addWidget(self.canvas)

        self._lbl_files = kit.label("", "2")
        self.btn_add_file = kit.button("Add file", "plus", tip="Put the file picked in File Search into this container",
                                       kind="quiet")
        self.btn_del_file = kit.button("Remove", "x", self.remove_selected_file,
                                       "Take the file picked below out of the container; the file itself stays", "quiet")
        self.file_list = QListWidget()
        self.file_list.itemClicked.connect(self._on_file_clicked)
        self.file_list.itemDoubleClicked.connect(self._on_file_double_clicked)
        self.file_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.file_list.customContextMenuRequested.connect(self._show_file_context_menu)
        rows.dress(self.file_list, self._describe_file)
        bottom = QWidget()
        below = QVBoxLayout(bottom)
        below.setContentsMargins(0, 0, 0, 0)
        below.setSpacing(4)
        below.addLayout(kit.line((self._lbl_files, 1), self.btn_add_file, self.btn_del_file, gap=2, margins=(6, 0, 0, 0)))
        below.addWidget(self.file_list, 1)

        self._inner_splitter = QSplitter(Qt.Vertical)
        self._inner_splitter.addWidget(self._top_stack)
        self._inner_splitter.addWidget(bottom)
        self._inner_splitter.setHandleWidth(10)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        col.addLayout(kit.line(kit.label("Containers", "title"), None, self._shapes, self._btn_whole, gap=4, margins=(6, 0, 0, 0)))
        col.addLayout(kit.line((self.search_bar, 1), kit.button("New", "plus", self.create_root_container, "A new container")))
        col.addWidget(self._inner_splitter, 1)
        self._initial_sizes_set = False

    def show_whole(self, on: bool):
        """The containers have the whole window, or share it."""
        self._btn_whole.setIcon(icons.icon("shrink" if on else "expand", on="accent"))

    def restyle(self):
        """Other colours: the chart holds the old ones."""
        self.refresh(self._containers, self._parents)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._initial_sizes_set:
            self._initial_sizes_set = True
            h = self._inner_splitter.height()
            if h > 0:
                self._inner_splitter.setSizes([h * 12 // 20, h * 8 // 20])

    # ── Direction / mode ──────────────────────────────────────────────────────

    def _show_containers(self):
        """As the list or the chart that is picked, with what is searched for."""
        shape = self._shapes.key()
        self._top_stack.setCurrentIndex(0 if shape == "LIST" else 1)
        if shape == "LIST":
            self._refresh_containers_list()
        else:
            self.canvas.rebuild(self._containers, self._parents, self._selected, shape)
        self._on_search_changed(self.search_bar.text())

    def _on_search_changed(self, text: str):
        if self._shapes.key() == "LIST":
            self._filter_containers_list(text)
        else:
            self.canvas.highlight(text)

    # ── List-mode helpers ─────────────────────────────────────────────────────

    def _refresh_containers_list(self):
        self._containers_list.clear()

        all_names = list(self._containers.keys())
        children: Dict[str, List[str]] = {n: [] for n in all_names}
        roots: List[str] = []
        for name in all_names:
            p = self._parents.get(name)
            if p and p in children:
                children[p].append(name)
            else:
                roots.append(name)

        def _make(name: str) -> QTreeWidgetItem:
            count = len(self._containers.get(name, []))
            it    = QTreeWidgetItem([f"{name}  ({count})" if count else name])
            it.setIcon(0, icons.icon("folders" if children[name] else "folder-open", "accent", "accent"))
            it.setData(0, Qt.UserRole, name)
            for kid in children.get(name, []):
                it.addChild(_make(kid))
            return it

        for root in roots:
            self._containers_list.addTopLevelItem(_make(root))

        self._containers_list.expandAll()
        self._sync_list_selection()

    def _sync_list_selection(self):
        """Highlight item khớp với _selected trong QTreeWidget."""
        def _find(item: QTreeWidgetItem) -> bool:
            if item.data(0, Qt.UserRole) == self._selected:
                self._containers_list.setCurrentItem(item)
                return True
            for i in range(item.childCount()):
                if _find(item.child(i)):
                    return True
            return False
        root = self._containers_list.invisibleRootItem()
        for i in range(root.childCount()):
            if _find(root.child(i)):
                break

    def _filter_containers_list(self, text: str):
        q = text.strip().lower()

        def _matches(item: QTreeWidgetItem) -> bool:
            name = item.data(0, Qt.UserRole) or ""
            if q in name.lower():
                return True
            return any(_matches(item.child(i)) for i in range(item.childCount()))

        def _apply(item: QTreeWidgetItem):
            visible = not q or _matches(item)
            item.setHidden(not visible)
            for i in range(item.childCount()):
                _apply(item.child(i))

        root = self._containers_list.invisibleRootItem()
        for i in range(root.childCount()):
            _apply(root.child(i))

    def _show_list_context_menu(self, pos):
        item = self._containers_list.itemAt(pos)
        if item:
            self.show_container_menu(item.data(0, Qt.UserRole))

    def show_container_menu(self, name: str):
        menu = QMenu(self)
        for choice in (("plus", "New Sub Container", self.create_sub_container),
                       ("square-pen", "Rename", self.rename_container), None,
                       ("link-2", "Set Parent…", self.set_parent_for),
                       ("arrow-up", "Make Root", self.make_root), None,
                       ("trash-2", "Delete", self.delete_container)):
            if choice is None:
                menu.addSeparator()
                continue
            picture, text, call = choice
            menu.addAction(icons.icon(picture), text).triggered.connect(lambda _checked=False, call=call: call(name))
        menu.exec(QCursor.pos())

    # ── Public API ────────────────────────────────────────────────────────────

    def refresh(self, containers: Dict, parents: Dict[str, str]):
        self._containers = containers
        self._parents    = parents
        if self._selected and self._selected not in containers:
            self._selected = None
        self._show_containers()
        self._refresh_file_list()

    @property
    def selected_container(self) -> Optional[str]:
        return self._selected

    def add_file_to_selected(self, file_path: str) -> bool:
        if not self._selected:
            return False
        files = self._containers.setdefault(self._selected, [])
        if file_path in [f[0] for f in files]:
            return False
        files.append((file_path, {"text": ""}))
        self._emit_changed()
        return True

    # ── Container CRUD ────────────────────────────────────────────────────────

    def create_root_container(self):
        name, ok = QInputDialog.getText(self, "New Container", "Container name:")
        if not ok or not name.strip():
            return
        name = name.strip()
        if name in self._containers:
            QMessageBox.warning(self, "Exists", "Container already exists.")
            return
        self._containers[name] = []
        self._emit_changed()
        self.on_container_selected(name)

    def create_sub_container(self, parent_name: str):
        name, ok = QInputDialog.getText(
            self, "New Sub Container",
            f"Sub container name (under '{parent_name}'):"
        )
        if not ok or not name.strip():
            return
        name = name.strip()
        if name in self._containers:
            QMessageBox.warning(self, "Exists", "Container already exists.")
            return
        self._containers[name] = []
        self._parents[name]    = parent_name
        self._emit_changed()
        self.on_container_selected(name)

    def rename_container(self, old_name: str):
        name, ok = QInputDialog.getText(
            self, "Rename Container", "New name:", text=old_name
        )
        if not ok or not name.strip() or name.strip() == old_name:
            return
        name = name.strip()
        if name in self._containers:
            QMessageBox.warning(self, "Exists", "Name already exists.")
            return
        self._containers[name] = self._containers.pop(old_name)
        if old_name in self._parents:
            self._parents[name] = self._parents.pop(old_name)
        for k, v in list(self._parents.items()):
            if v == old_name:
                self._parents[k] = name
        if self._selected == old_name:
            self._selected = name
        self._emit_changed()

    def delete_container(self, name: str):
        descendants = self._collect_descendants(name)
        msg = (
            f"Delete '{name}' and {len(descendants)-1} sub-container(s)?"
            if len(descendants) > 1
            else f"Delete container '{name}'?"
        )
        if QMessageBox.question(
            self, "Confirm Delete", msg,
            QMessageBox.Yes | QMessageBox.No
        ) != QMessageBox.Yes:
            return
        for n in descendants:
            self._containers.pop(n, None)
            self._parents.pop(n, None)
        if self._selected in descendants:
            self._selected = None
        self._emit_changed()

    def set_parent_for(self, name: str):
        invalid    = set(self._collect_descendants(name))
        candidates = [n for n in self._containers if n not in invalid]
        if not candidates:
            QMessageBox.information(self, "No Candidates",
                "No other containers available to set as parent.")
            return
        current = self._parents.get(name, "")
        if current in candidates:
            candidates.remove(current)
            candidates.insert(0, current)
        chosen, ok = QInputDialog.getItem(
            self, "Set Parent", f"Choose parent for '{name}':",
            candidates, 0, False
        )
        if not ok or not chosen:
            return
        self._parents[name] = chosen
        self._emit_changed()

    def make_root(self, name: str):
        if name in self._parents:
            self._parents.pop(name)
            self._emit_changed()

    def remove_selected_file(self):
        if not self._selected:
            return
        item = self.file_list.currentItem()
        if not item:
            return
        fp    = item.toolTip()
        files = self._containers.get(self._selected, [])
        for i, (f, _) in enumerate(files):
            if f == fp:
                del files[i]
                self._emit_changed()
                self._refresh_file_list()
                break

    # ── Internal ──────────────────────────────────────────────────────────────

    def on_container_selected(self, name: str):
        self._selected = name
        # Sync selection trong canvas
        for n, node in self.canvas._nodes.items():
            node.setSelected(n == name)
            node.update()
        # Sync selection trong list
        self._sync_list_selection()
        self._refresh_file_list()

    def _collect_descendants(self, name: str) -> List[str]:
        result = [name]
        for k, v in self._parents.items():
            if v == name:
                result.extend(self._collect_descendants(k))
        return result

    def _refresh_file_list(self):
        self.file_list.clear()
        files = self._containers.get(self._selected, [])
        self._lbl_files.setText(f"{self._selected}  ·  {len(files)} file{'' if len(files) == 1 else 's'}"
                                if self._selected else "Pick a container to see its files")
        for fp, _ in files:
            item = QListWidgetItem(os.path.basename(fp))
            item.setToolTip(fp)
            item.setData(_KIND_ROLE, doc_category.classify_name(item.text(), fp))
            item.setData(_THERE_ROLE, long_paths.exists(fp))
            self.file_list.addItem(item)

    def _describe_file(self, index) -> rows.Row:
        kind = doc_category.BY_KEY[index.data(_KIND_ROLE)]
        return rows.Row(index.data(), os.path.dirname(index.data(Qt.ToolTipRole)), kind.picture, kind.tint,
                        badge="" if index.data(_THERE_ROLE) else "missing")

    def _emit_changed(self):
        self.containers_changed.emit(self._containers, self._parents)
        self._show_containers()
        self._refresh_file_list()

    def _on_file_clicked(self, item: QListWidgetItem):
        self.file_clicked.emit(item.toolTip())

    def _on_file_double_clicked(self, item: QListWidgetItem):
        fp = item.toolTip()
        if long_paths.exists(fp):
            self.file_open_requested.emit(fp)

    def _show_file_context_menu(self, pos):
        item = self.file_list.itemAt(pos)
        if not item or not self._selected:
            return
        fp   = item.toolTip()
        menu = QMenu(self)
        menu.addAction(icons.icon("folder-open"), "Open Folder").triggered.connect(
            lambda: os.startfile(os.path.dirname(fp))
        )
        menu.addSeparator()
        menu.addAction(icons.icon("notebook-pen"), "Add this file to NotebookLM").triggered.connect(
            lambda: self.file_context_menu_requested.emit(self._selected, fp, False)
        )
        menu.addAction(icons.icon("notebook-pen"), "Add all files in container to NotebookLM").triggered.connect(
            lambda: self.file_context_menu_requested.emit(self._selected, fp, True)
        )
        menu.exec(QCursor.pos())

"""One search box for every net, component and pin of a design."""

from PySide6.QtCore import QModelIndex, QSize, Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QCompleter, QLineEdit

from schem2net.ir import Design, net_label

KEY = Qt.ItemDataRole.UserRole
SHOWN = 40  # matches listed at once


class Finder(QLineEdit):
    chosen = Signal(str, str)  # the list it is in, and its id there

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setPlaceholderText("Find a net, component or pin (Ctrl+F)")
        self.setClearButtonEnabled(True)
        # Name, value or pin name, a note to show beside them, and the list and id it is in
        self.entries: list[tuple[str, str, str, str, str]] = []
        self.found = QStandardItemModel(self)
        completer = QCompleter(self.found, self)
        completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        completer.setMaxVisibleItems(14)
        completer.activated[QModelIndex].connect(lambda index: self.chosen.emit(*index.data(KEY)))
        self.setCompleter(completer)
        self.textEdited.connect(self._search)
        self.returnPressed.connect(self._first)

    def sizeHint(self) -> QSize:  # which a corner of the tabs goes by, not a least width
        return QSize(320, super().sizeHint().height())

    def fill(self, design: Design | None):
        self.entries = []
        if design is None:
            return
        net_of = {tuple(pin): net for net in design.nets for pin in net.pins}
        for k, part in enumerate(design.components):
            self.entries.append((part.ref, part.value or "", "", "components", str(k)))
        for net in design.nets:
            count = f"net, {len(net.pins)} pin{'s' * (len(net.pins) != 1)}"
            self.entries.append((net_label(net), "", count, "nets", net.id))
        for k, part in enumerate(design.components):
            for pin in part.pins:
                net = net_of.get((part.ref, pin.num))
                note = f"on {net_label(net)}" if net else "on no net"
                to = ("nets", net.id) if net else ("components", str(k))
                self.entries.append((f"{part.ref}.{pin.num}", pin.name or "", note, *to))

    def matches(self, text: str) -> list[tuple[str, str, str, str, str]]:
        """What the text names: exactly, then from its start, then anywhere in its name, then
        in its value or pin name."""
        text = text.strip().lower()
        ranked = []
        for entry in self.entries if text else []:
            name = entry[0].lower()
            if text in name:
                ranked.append((0 if name == text else 1 if name.startswith(text) else 2, entry))
            elif text in entry[1].lower():
                ranked.append((3, entry))
        return [entry for _, entry in sorted(ranked, key=lambda r: r[0])[:SHOWN]]

    def _search(self, text):
        self.found.clear()
        for *texts, kind, key in self.matches(text):
            item = QStandardItem("    ".join(filter(None, texts)))
            item.setData((kind, key), KEY)
            self.found.appendRow(item)
        self.completer().complete()

    def _first(self):
        """Enter without a choice from the list takes the best match."""
        found = self.matches(self.text())
        if found:
            self.completer().popup().hide()
            self.chosen.emit(*found[0][3:])

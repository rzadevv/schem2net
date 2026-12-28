"""The schem2net desktop application: a schematic PDF, the nets extracted from it, and
what to check. Extraction runs `schem2net.gui.worker` in a process of its own; the nets
are shown in the page `schem2net report` writes, driven through `view.js`."""

import base64
import contextlib
import hashlib
import json
import os
import pickle
import signal
import socket
import sys
from pathlib import Path
from urllib.parse import unquote

from PySide6.QtCore import (
    QElapsedTimer,
    QEvent,
    QLibraryInfo,
    QPointF,
    QProcess,
    QSettings,
    QSocketNotifier,
    QStandardPaths,
    Qt,
    QTemporaryDir,
    QTimer,
    QUrl,
    qFormatLogMessage,
    qInstallMessageHandler,
)
from PySide6.QtGui import QAction, QColor, QCursor, QIcon, QKeySequence, QPixmap
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineScript,
    QWebEngineSettings,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from schem2net import __version__, compare, export, library, report
from schem2net.files import protect_source, stem, write_text
from schem2net.gui import corrections
from schem2net.gui.comparison import Comparison
from schem2net.gui.finder import Finder
from schem2net.gui.painter import Painter
from schem2net.ir import LOW_CONFIDENCE, Component, Design, Net, natural_key, net_label

WORLD = QWebEngineScript.ScriptWorldId.ApplicationWorld  # view.js, apart from the page's
KEY = Qt.ItemDataRole.UserRole  # an item's id, or a group's kind
SORT = Qt.ItemDataRole.UserRole + 1  # an item's sort key, where its text sorts badly
ZOOM_STEP = 1.25
RECENT = 8  # files kept in the list of those opened last
HOW = {  # how a pin's number was found, as the IR records it
    "read": "printed",
    "row": "printed",
    "library": "part library",
    "label": "label in the PDF",
    "unnumbered": "not shown",
    corrections.CORRECTED: "corrected by you",
}
SEVERITY = {"error": 2, "warn": 1, "info": 0}
SEVERITY_TEXT = {"error": "Error", "warn": "Warning", "info": "Note"}
GENERATORS = {
    "kicad": "KiCad",
    "altium": "Altium",
    "eagle": "Eagle",
    "easyeda": "EasyEDA",
    "orcad": "OrCAD Capture",
}
BOM = "\ufeff"  # by which Excel knows a CSV file for UTF-8, or Ω comes out as two letters
EXPORTS = [  # menu entry, file type, pattern, suffix, write(window, path)
    (
        "&KiCad Netlist…",
        "KiCad netlist",
        "*.net",
        ".net",
        lambda w, p: write_text(p, export.kicad_netlist(w.design)),
    ),
    ("&JSON…", "schem2net JSON", "*.json", ".ir.json", lambda w, p: w.design.save(p)),
    (
        "&HTML Report…",
        "HTML report",
        "*.html",
        ".html",
        lambda w, p: write_text(p, w._report()),
    ),
    (
        "&Parts List…",
        "parts list",
        "*.csv",
        ".parts.csv",
        lambda w, p: write_text(p, BOM + export.parts_csv(w.design)),
    ),
    (
        "P&in List…",
        "pin list",
        "*.csv",
        ".pins.csv",
        lambda w, p: write_text(p, BOM + export.pins_csv(w.design)),
    ),
]
CONTROLS = """On the drawing
Click: select the net or component there
Double-click: correct it
Right-click: what can be done with it
Drag, or the wheel: move the sheet
Ctrl+wheel: zoom at the pointer

Ctrl+F: find a net, component or pin, such as VCC, U3 or U3.5
Alt+Left, Alt+Right: back to what was selected before, and forward
F8, Shift+F8: next and previous issue
Ctrl+Return: tick the issue off and go to the next
F2: correct what is selected
Ctrl+Shift+N: a note on what is selected
Ctrl+Z, Ctrl+Shift+Z: take a correction back, and make it again
Page Up, Page Down: previous and next page
Ctrl+0: the whole page
Ctrl+U: the sheet alone, without what was read over it
Esc: select nothing"""


class Item(QTreeWidgetItem):
    """A row that sorts by its SORT data where it has some."""

    def __lt__(self, other):
        column = self.treeWidget().sortColumn()
        mine, theirs = self.data(column, SORT), other.data(column, SORT)
        if mine is not None and theirs is not None:
            return mine < theirs
        return self.text(column).lower() < other.text(column).lower()


class ReportPage(QWebEnginePage):
    """Shows the report it is given and goes nowhere else. Its settings keep a local
    page from reading other files or the network."""

    def __init__(self, parent):
        super().__init__(parent)  # Qt's default profile keeps nothing on disk
        self.allowed = QUrl()
        settings = self.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False
        )

    def acceptNavigationRequest(self, url, kind, main_frame):
        return url == self.allowed or url.scheme() in ("data", "about")


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.file: Path | None = None
        self.reading: corrections.Reading | None = None  # the results, as corrected so far
        self.base: corrections.Reading | None = None  # the results as extracted
        self.extraction = None  # what the report draws, read once a correction needs it
        self.kept: Path | None = None  # where corrections and ticks are saved
        self.kept_text: str | None = None  # what this window last read or wrote there
        self.pins, self.net_of, self.guessed = {}, {}, set()  # lookups into the design
        self.out: QTemporaryDir | None = None  # the worker's output, kept while shown
        self.process: QProcess | None = None
        self.clock = QElapsedTimer()
        self.picked: tuple[str, str] | None = None  # (list, id) of what is highlighted
        self.pointed = False  # a click on the drawing is being handled
        self.fresh = None  # an item made current by the click being handled
        self.report_pages: list[int] = []  # numbers of the pages the report shows
        self.report_index: int | None = None  # which of them is in view
        self.on_page: dict[int, str] = {}  # what was last drawn over each sheet of it
        self.sheets: dict[int, str] = {}  # what the drawing calls its pages, by number
        self.folder = Path.cwd()
        self.settings = QSettings("schem2net", "schem2net-gui")
        default = self.settings.value("library")  # "" where none was chosen
        if default is None or (default and not Path(default).is_dir()):
            default = os.environ.get("SCHEM2NET_LIBRARY")  # the command line's default too
        self.library: Path | None = Path(default) if default else None
        self.comparison = Comparison(self._worker, self._why, self)
        self.comparison.made.connect(self._compared)
        self.comparison.failed.connect(self._comparison_failed)
        self.comparison.ended.connect(lambda: self.busy.setVisible(self.process is not None))
        self.checked: set[str] = set()  # ids of the review entries ticked off
        self.undone: list[corrections.Reading] = []  # what each correction replaced
        self.redone: list[corrections.Reading] = []  # what each undo replaced
        self.trail: list[tuple[str, str]] = []  # what was selected, for Back and Forward
        self.step = -1  # where in the trail the selection is
        self.unsaved = False  # corrections that could not be saved, nor exported since

        self.setWindowTitle("schem2net")
        self.setAcceptDrops(True)
        self._actions()
        self._center()
        self._docks()
        self._menus()
        self._status()
        self._recent()
        self._show_panels(False)
        self.stack.setFocus()
        # The report view draws with the GPU. Shown first after the window is, it would make
        # Qt create the window again, and a screen recorder following it would lose it; so
        # it is in view when the window is created, and the empty page is put back on show.
        self.stack.setCurrentWidget(self.tabs)
        self.tabs.setCurrentWidget(self.web)
        self.web.setHtml("")
        self.tabs.currentChanged.connect(self._update)
        self._update()

    @property
    def design(self) -> Design | None:
        return self.reading and self.reading.design

    @property
    def review(self) -> list[dict]:
        return self.reading.review if self.reading else []

    # Layout

    def _action(self, text, slot, keys=None, icon=None, tip=None, low=False):
        action = QAction(text, self)
        action.triggered.connect(slot)
        if keys:
            keys = keys if isinstance(keys, list) else [keys]
            action.setShortcuts(list(dict.fromkeys(map(QKeySequence, keys))))
        if icon:
            action.setIcon(_icon(*icon))
        if tip:
            action.setStatusTip(tip)
        if low:  # shown as an icon alone in the toolbar
            action.setPriority(QAction.Priority.LowPriority)
        return action

    def _actions(self):
        key = QKeySequence.StandardKey
        sp = QStyle.StandardPixmap
        self.open_action = self._action(
            "&Open…",
            self.choose,
            key.Open,
            ("document-open", sp.SP_DialogOpenButton),
            "Open a schematic PDF",
        )
        self.extract_action = self._action(
            "&Extract Again",
            self.extract_again,
            "Ctrl+E",
            ("view-refresh", sp.SP_BrowserReload),
            "Extract components and nets from the open PDF anew",
        )
        self.stop_action = self._action(
            "S&top",
            self.stop,
            None,
            ("process-stop", sp.SP_BrowserStop),
            "Stop the extraction; nothing is kept",
        )
        self.quit_action = self._action("&Quit", self.close, key.Quit)
        self.exports = [
            self._action(e[0], lambda _=False, e=e: self._export(*e[1:])) for e in EXPORTS
        ]
        self.exports[0].setShortcut(key.Save)
        self.zoom_in_action = self._action(
            "Zoom &In",
            lambda: self.zoom(ZOOM_STEP),
            [QKeySequence(key.ZoomIn), "Ctrl+="],
            ("zoom-in", None),
            low=True,
        )
        self.zoom_out_action = self._action(
            "Zoom &Out",
            lambda: self.zoom(1 / ZOOM_STEP),
            key.ZoomOut,
            ("zoom-out", None),
            low=True,
        )
        self.fit_action = self._action(
            "&Fit Page", self.fit, "Ctrl+0", ("zoom-fit-best", None), low=True
        )
        self.previous_action = self._action(
            "&Previous Page",
            lambda: self.turn(-1),
            "PgUp",
            ("go-up", sp.SP_ArrowUp),
            low=True,
        )
        self.next_action = self._action(
            "&Next Page",
            lambda: self.turn(1),
            "PgDown",
            ("go-down", sp.SP_ArrowDown),
            low=True,
        )
        self.library_action = self._action(
            "Part &Library…",
            self.choose_library,
            tip="Choose a folder made by schem2net index-library, to read pin numbers from",
        )
        self.no_library_action = self._action("&No Part Library", lambda: self._set_library(None))
        self.plain_action = self._action(
            "&Hide What Was Read",
            self.show_plain,
            "Ctrl+U",
            tip="Show the sheet alone, where it is, to check it against what was read",
        )
        self.plain_action.setCheckable(True)
        self.compare_action = self._action(
            "&Compare with a Board, Netlist or PDF…",
            self.choose_netlist,
            tip="List where the drawing disagrees with a KiCad board, a netlist or another PDF",
        )
        self.no_compare_action = self._action("End Co&mparison", self.end_comparison)
        self.find_action = self._action("&Find…", self.find, key.Find)
        self.correct_action = self._action(
            "&Correct…",
            self.correct,
            "F2",
            ("document-edit", sp.SP_FileDialogDetailedView),
            "Correct the selected component's name, value and pins, or the net's name and pins",
        )
        self.add_action = self._action(
            "&Add Component…", self.add, "Ins", tip="Add a component the extraction missed"
        )
        self.note_action = self._action(
            "&Note…", self.write_note, "Ctrl+Shift+N", tip="Write a note on what is selected"
        )
        self.remove_action = self._action(
            "&Remove Component",
            self.remove,
            "Del",
            tip="Take the selected component out of the design; Undo brings it back",
        )
        self.discard_action = self._action(
            "&Discard All Corrections",
            self.discard,
            tip="Go back to the design as it was extracted",
        )
        self.undo_action = self._action(
            "&Undo Correction",
            self.undo,
            key.Undo,
            ("edit-undo", sp.SP_ArrowBack),
            "Take back the last correction",
        )
        self.redo_action = self._action(
            "&Redo Correction",
            self.redo,
            [*QKeySequence.keyBindings(key.Redo), "Ctrl+Shift+Z"],
            tip="Make the correction taken back last again",
        )
        self.back_action = self._action(
            "&Back", lambda: self.walk(-1), "Alt+Left", tip="Go to what was selected before"
        )
        self.forward_action = self._action("For&ward", lambda: self.walk(1), "Alt+Right")
        self.check_action = self._action(
            "Chec&ked, Next Issue",
            self.check,
            ["Ctrl+Return", "Ctrl+Enter"],
            ("dialog-ok-apply", sp.SP_DialogApplyButton),
            "Tick the selected issue off and go to the next",
        )
        self.next_issue_action = self._action(
            "&Next Issue",
            lambda: self.step_issue(1),
            "F8",
            ("go-next", sp.SP_ArrowForward),
            "Go to the next issue not ticked off",
        )
        self.previous_issue_action = self._action(
            "P&revious Issue", lambda: self.step_issue(-1), "Shift+F8"
        )
        self.clear_action = self._action("&Clear Selection", self.clear, "Esc")
        self.check_action.setIconText("Checked")  # in the toolbar
        self.undo_action.setIconText("Undo")
        for action in (self.previous_action, self.next_action):
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)

    def _center(self):
        self.drawing = QPdfView()
        self.drawing.setPageMode(QPdfView.PageMode.MultiPage)
        self.drawing.zoomModeChanged.connect(self._scroll_bars)
        self.drawing.setZoomMode(QPdfView.ZoomMode.FitInView)
        self.drawing.pageNavigator().currentPageChanged.connect(self._page_shown)
        self.drawing.viewport().installEventFilter(self)
        self.document = QPdfDocument(self)

        self.web = QWebEngineView()
        page = self.report_page = ReportPage(self.web)
        script = QWebEngineScript()
        script.setName("schem2net")
        script.setSourceCode((Path(__file__).with_name("view.js")).read_text(encoding="utf-8"))
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        script.setWorldId(WORLD)
        page.scripts().insert(script)
        page.titleChanged.connect(self._report_title)
        page.renderProcessTerminated.connect(self._report_crashed)
        page.loadFinished.connect(self._report_loaded)
        self.web.setPage(page)
        self.web.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.web.setAcceptDrops(False)
        self.painter = Painter(self)
        self.painter.painted.connect(self._painted)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.drawing, "Original")
        self.tabs.addTab(self.web, "Extracted Nets")
        self.finder = Finder()
        self.finder.chosen.connect(self._found)
        self.tabs.setCornerWidget(self.finder)
        for action in (self.previous_action, self.next_action):
            self.tabs.addAction(action)

        title = QLabel("Open a schematic PDF")
        title.setStyleSheet("font-size: 20px")
        hint = QLabel(
            "KiCad, Altium, Eagle, EasyEDA or OrCAD, exported as a PDF. Or drop one here."
        )
        button = QPushButton("Open…")
        button.setDefault(True)
        button.clicked.connect(self.choose)
        self.recent_label = QLabel("Opened before")
        self.recent = QListWidget()
        self.recent.setMaximumSize(560, 220)
        self.recent.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.recent.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent.itemActivated.connect(self._open_recent)
        self.recent.itemClicked.connect(self._open_recent)
        empty = QWidget()
        layout = QVBoxLayout(empty)
        layout.setSpacing(12)
        layout.addStretch(2)
        for widget in (title, hint, button, self.recent_label, self.recent):
            layout.addWidget(widget, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.recent.setMinimumWidth(560)
        layout.addStretch(3)
        self.stack = QStackedWidget()
        self.stack.addWidget(empty)
        self.stack.addWidget(self.tabs)
        self.setCentralWidget(self.stack)

    def _list(self, title, columns, hint):
        tree = QTreeWidget()
        tree.setHeaderLabels(columns)
        tree.setRootIsDecorated(False)
        tree.setUniformRowHeights(True)
        tree.setAlternatingRowColors(True)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        tree.currentItemChanged.connect(lambda item: self._current(tree, item))
        tree.itemClicked.connect(lambda item: self._clicked(tree, item))
        tree.setProperty("kind", title.lower())
        search = QLineEdit()
        search.setPlaceholderText(hint)
        search.setClearButtonEnabled(True)
        search.textChanged.connect(lambda text: _filter(tree, text))
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(search)
        layout.addWidget(tree)
        dock = QDockWidget(title, self)
        dock.setObjectName(title)
        dock.setWidget(box)
        dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
        )
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, dock)
        return dock, tree, search

    def _docks(self):
        self.nets_dock, self.nets, _ = self._list(
            "Nets", ["Net", "Pins", "Confidence"], "Filter nets"
        )
        self.parts_dock, self.parts, _ = self._list(
            "Components", ["Reference", "Value", "Pins"], "Filter components"
        )
        self.issues_dock, self.issues, _ = self._list("Issues", ["Issue"], "Filter issues")
        self.differences_dock, self.differences, _ = self._list(
            "Differences", ["Difference"], "Filter differences"
        )
        self.lists = (self.nets, self.parts, self.issues, self.differences)
        self.differences.setRootIsDecorated(True)
        self.differences.setHeaderHidden(True)
        self.nets.headerItem().setToolTip(
            2, "Evidence weight, not a probability: a net above 0.8 may still have a wrong pad"
        )
        self.issues.setRootIsDecorated(True)
        self.issues.setHeaderHidden(True)
        for tree in (self.nets, self.parts):
            tree.setSortingEnabled(True)
            tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
            header = tree.header()
            header.setStretchLastSection(False)
            header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

        self.properties = QTreeWidget()
        self.properties.setHeaderLabels(["Property", "Value"])
        self.properties.setAlternatingRowColors(True)
        self.properties.setColumnWidth(0, 170)
        self.properties.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.properties.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.properties_dock = QDockWidget("Properties", self)
        self.properties_dock.setObjectName("Properties")
        self.properties_dock.setWidget(self.properties)
        self.properties_dock.setFeatures(self.nets_dock.features())
        self.addDockWidget(
            Qt.DockWidgetArea.LeftDockWidgetArea, self.properties_dock, Qt.Orientation.Vertical
        )
        self.tabifyDockWidget(self.nets_dock, self.parts_dock)
        self.tabifyDockWidget(self.parts_dock, self.issues_dock)
        self.tabifyDockWidget(self.issues_dock, self.differences_dock)
        self.differences_dock.hide()  # until a netlist is compared with
        self.setTabPosition(Qt.DockWidgetArea.LeftDockWidgetArea, QTabWidget.TabPosition.North)
        for dock in (self.nets_dock, self.parts_dock, self.issues_dock, self.differences_dock):
            dock.setTitleBarWidget(QWidget())  # their tabs name them
        for tree in (self.nets, self.parts, self.differences):
            tree.itemDoubleClicked.connect(lambda item: self._correct_item(item))
        for tree in self.lists:
            tree.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
            tree.addActions([self.correct_action, self.note_action])
        self.parts.addActions([self.remove_action, self.add_action])
        self.properties.itemDoubleClicked.connect(self._go)
        self.issues.itemChanged.connect(self._ticked)

    def _show_panels(self, shown: bool):
        """The side panels, hidden while they have nothing to list."""
        for dock in (self.nets_dock, self.parts_dock, self.issues_dock, self.properties_dock):
            dock.setVisible(shown)
        if shown:
            self.nets_dock.raise_()
            QTimer.singleShot(0, self._size_docks)  # once shown: before, sizes do not hold

    def _size_docks(self):
        self.resizeDocks([self.nets_dock], [max(340, self.width() // 5)], Qt.Orientation.Horizontal)
        height = self.height()
        self.resizeDocks(
            [self.nets_dock, self.properties_dock],
            [height * 3 // 5, height * 2 // 5],
            Qt.Orientation.Vertical,
        )

    def _menus(self):
        bar = self.menuBar()
        file = bar.addMenu("&File")
        file.addAction(self.open_action)
        self.recent_menu = file.addMenu("Open &Recent")
        self.recent_menu.setToolTipsVisible(True)
        file.addSeparator()
        file.addAction(self.extract_action)
        file.addAction(self.stop_action)
        libraries = file.addMenu("Part Li&brary")
        libraries.addActions([self.library_action, self.no_library_action])
        file.addSeparator()
        file.addActions([self.compare_action, self.no_compare_action])
        exports = file.addMenu("E&xport")
        exports.addActions(self.exports)
        file.addSeparator()
        file.addAction(self.quit_action)

        edit = bar.addMenu("&Edit")
        edit.addActions([self.undo_action, self.redo_action, self.discard_action])
        edit.addSeparator()
        edit.addActions([self.correct_action, self.add_action, self.remove_action])
        edit.addAction(self.note_action)
        edit.addSeparator()
        edit.addActions([self.check_action, self.next_issue_action, self.previous_issue_action])
        edit.addSeparator()
        edit.addAction(self.find_action)
        edit.addAction(self.clear_action)

        view = bar.addMenu("&View")
        view.addActions([self.zoom_in_action, self.zoom_out_action, self.fit_action])
        view.addAction(self.plain_action)
        view.addSeparator()
        view.addActions([self.previous_action, self.next_action])
        view.addSeparator()
        view.addActions([self.back_action, self.forward_action])
        view.addSeparator()
        panels = view.addMenu("&Panels")
        for dock in (self.nets_dock, self.parts_dock, self.issues_dock, self.properties_dock):
            panels.addAction(dock.toggleViewAction())

        help_ = bar.addMenu("&Help")
        help_.addAction(self._action("&Mouse and Keyboard", self.controls, "F1"))
        help_.addAction(self._action("&About schem2net", self.about))
        help_.addAction(self._action("About &Qt", QApplication.aboutQt))

        tools = self.addToolBar("Main")
        tools.setObjectName("Main")
        tools.setMovable(False)
        tools.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        tools.addActions([self.open_action, self.extract_action, self.stop_action])
        button = QToolButton()
        button.setText("Export")
        button.setIcon(_icon("document-save-as", QStyle.StandardPixmap.SP_DialogSaveButton))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        button.setMenu(exports)
        tools.addWidget(button)
        self.export_button = button
        tools.addSeparator()
        tools.addActions([self.next_issue_action, self.check_action])
        tools.addSeparator()
        tools.addActions([self.correct_action, self.undo_action])
        tools.addSeparator()
        tools.addActions([self.zoom_out_action, self.zoom_in_action, self.fit_action])
        tools.addSeparator()
        tools.addAction(self.previous_action)
        self.page_box = QComboBox()
        self.page_box.setToolTip("Go to a page")
        self.page_box.setMaximumWidth(220)
        self.page_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.page_box.activated.connect(self.go_to_page)
        tools.addWidget(self.page_box)
        tools.addAction(self.next_action)
        panels.addAction(tools.toggleViewAction())

    def _status(self):
        bar = self.statusBar()
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)  # the extractor reports no progress, so none is shown
        self.busy.setMaximumWidth(120)
        self.busy.setTextVisible(False)
        self.busy.hide()
        self.file_label = QLabel()
        self.page_label = QLabel()
        self.counts_label = QLabel()
        self.state_label = QLabel()
        for widget in (
            self.busy,
            self.file_label,
            self.page_label,
            self.counts_label,
            self.state_label,
        ):
            if isinstance(widget, QLabel):
                widget.setTextFormat(Qt.TextFormat.PlainText)
                widget.setContentsMargins(6, 0, 6, 0)
            bar.addPermanentWidget(widget)

    # Files

    def choose(self):
        file, _ = QFileDialog.getOpenFileName(
            self, "Open Schematic PDF", str(self.folder), "PDF files (*.pdf *.PDF);;All files (*)"
        )
        if file:
            self.open(Path(file))

    def open(self, file: Path) -> bool:
        """Show a PDF, leaving the one open as it was if it cannot be read."""
        file = file.expanduser().absolute()
        if not file.is_file():
            self._error("Cannot open file", f"{file}: no such file.")
            return False
        document = QPdfDocument(self)
        error = document.load(str(file))
        if error != QPdfDocument.Error.None_:
            why = {
                QPdfDocument.Error.InvalidFileFormat: "not a PDF that can be read",
                QPdfDocument.Error.IncorrectPassword: "protected by a password",
                QPdfDocument.Error.UnsupportedSecurityScheme: "encrypted in a way not supported",
                QPdfDocument.Error.FileNotFound: "no such file",
            }.get(error, "could not be read")
            document.deleteLater()
            self._error("Cannot open file", f"{file.name}: {why}.")
            return False
        if not self._may_drop_corrections():
            document.deleteLater()
            return False
        if self.file is None:
            self._show_panels(True)
        self.stop()
        self.comparison.end()
        self._forget()
        self.document.deleteLater()
        self.document = document
        self.drawing.setDocument(document)
        self.drawing.setZoomMode(QPdfView.ZoomMode.FitInView)
        self.file = file
        self.folder = file.parent
        self.setWindowTitle(f"{file.name} — schem2net")
        self.file_label.setText(file.name)
        self.file_label.setToolTip(str(file))
        self.state_label.setText("Not extracted")
        self.stack.setCurrentWidget(self.tabs)
        self.tabs.setCurrentWidget(self.drawing)
        self._page_shown(0)
        self._recent(file)
        self.extract()
        return True

    def _open_recent(self, item):
        if self.file is None:  # some desktops report one click as both signals
            self.open(Path(item.data(KEY)))

    def _recent(self, file: Path | None = None):
        """The files opened last, newest first, with this one added."""
        files = self.settings.value("recent") or []
        files = [files] if isinstance(files, str) else list(files)  # Qt gives one bare
        if file:
            files = [str(file), *(f for f in files if f != str(file))][:RECENT]
            self.settings.setValue("recent", files)
        self.recent.clear()
        self.recent_menu.clear()
        for name in files:
            if Path(name).is_file():
                shown = Path(name).name.replace("&", "&&")
                action = self.recent_menu.addAction(shown, lambda n=name: self.open(Path(n)))
                action.setToolTip(name)
                self.recent.addItem(f"{Path(name).name}    {Path(name).parent}")
                self.recent.item(self.recent.count() - 1).setData(KEY, name)
        self.recent_menu.setEnabled(self.recent.count() > 0)
        self.recent.setVisible(self.recent.count() > 0)
        self.recent_label.setVisible(self.recent.count() > 0)

    def dragEnterEvent(self, event):
        if _dropped_pdf(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        file = _dropped_pdf(event)
        if file:
            event.acceptProposedAction()
            self.open(file)

    # Extraction

    def extract_again(self):
        if self._may_drop_corrections():
            self.extract()

    def extract(self):
        if not self.file or self.process:
            return
        self._forget()
        self.out = QTemporaryDir()
        process = self._worker(self.file, self.out.path())
        process.finished.connect(self._extracted)
        process.errorOccurred.connect(self._failed_to_start)
        self.process = process
        self.painter.show(self.file)
        self.clock.start()
        self.busy.show()
        self.state_label.setText("Extracting…")
        self.statusBar().showMessage(f"Extracting {self.file.name}…")
        self._update()
        self._summary()
        process.start()  # last: one that cannot start may say so before this returns

    def _worker(self, file: Path, folder: str, *options: str) -> QProcess:
        """The extractor, ready to read a file into a folder."""
        process = QProcess(self)
        process.setProgram(sys.executable)
        # -P: a folder named schem2net in the working directory is not imported
        arguments = ["-P", "-m", "schem2net.gui.worker", *options, str(file), folder]
        process.setArguments(arguments + ([str(self.library)] if self.library else []))
        process.setWorkingDirectory(folder)
        process.setStandardOutputFile(QProcess.nullDevice())
        return process

    def _why(self, process: QProcess, code: int) -> str:
        if process.exitStatus() == QProcess.ExitStatus.CrashExit:  # its last line says nothing
            return "The extractor crashed, possibly for lack of memory."
        lines = bytes(process.readAllStandardError()).decode(errors="replace").split("\n")
        why = next((line for line in reversed(lines) if line.strip()), "")
        return why.strip() or f"the extractor stopped with code {code}"

    def stop(self):
        """Stop the reading under way; what it wrote so far is deleted with its folder."""
        if self.comparison.drop():
            self.statusBar().showMessage("Comparison stopped.", 5000)
            self._update()
        process, self.process = self.process, None
        if process is None:
            return
        process.finished.disconnect()
        process.errorOccurred.disconnect()
        process.kill()
        process.waitForFinished(3000)
        process.deleteLater()
        self._forget()
        self.statusBar().showMessage("Extraction stopped; nothing was kept.", 5000)

    def _failed_to_start(self, error):
        if error == QProcess.ProcessError.FailedToStart and self.process:
            self.process.deleteLater()
            self.process = None
            self._fail(f"{sys.executable}: {self.sender().errorString()}")

    def _extracted(self, code, status):
        process, self.process = self.process, None
        if process is None:
            return
        process.deleteLater()
        self.busy.hide()
        done = self.out and os.path.exists(self._output("design.ir.json"))
        if status != QProcess.ExitStatus.NormalExit or code != 0 or not done:
            self._fail(self._why(process, code))
            return
        design = Design.load(self._output("design.ir.json"))
        review = json.loads(self._output("review.json").read_text(encoding="utf-8"))
        sheets = json.loads(self._output("sheets.json").read_text(encoding="utf-8"))
        self.sheets = {int(number): name for number, name in sheets.items()}
        self.base = self.reading = corrections.Reading.first(design, review)
        restored = self._restore()
        self._fill()
        self._summary()
        seconds = self.clock.elapsed() / 1000
        self.state_label.setText("Extracted")
        unknown = next((i for i in self.design.issues if i.kind == "no_profile"), None)
        if unknown or not self.design.components:
            why = (
                f"The PDF was not drawn by a tool schem2net reads (it says: {unknown.detail})."
                if unknown
                else "No component was found on any page."
            )
            self._error("Nothing extracted", f"{why} There is nothing to export.")
        else:
            todo = sum(e["id"] not in self.checked for e in self.review)
            self.statusBar().showMessage(
                f"Extracted in {seconds:.1f} s. {restored}"
                + (
                    f"{todo} to check: F8 goes through them."
                    if todo
                    else "No issues left; check the pin numbers against the drawing."
                )
            )
        self.report_page.allowed = QUrl.fromLocalFile(str(self._output("report.html")))
        self.web.load(self.report_page.allowed)
        self._update()

    def _fail(self, why):
        self._forget()
        self.state_label.setText("Extraction failed")
        self._error("Extraction failed", why)

    def _output(self, name) -> Path:
        return Path(self.out.path()) / name

    def _forget(self):
        """Drop the results shown, with the folder they were read from."""
        self.comparison.drop()
        self.reading, self.base, self.extraction, self.kept = None, None, None, None
        self.picked = None
        self.checked, self.unsaved = set(), False
        self.undone, self.redone, self.trail, self.step = [], [], [], -1
        self.report_pages, self.report_index, self.sheets = [], None, {}
        self.finder.fill(None)
        self.finder.clear()
        self.plain_action.setChecked(False)  # the next report starts with all shown
        self.report_page.allowed = QUrl()
        self.web.setHtml("")
        self.comparison.disagreed = []
        for tree in (*self.lists, self.properties):
            _empty(tree)
        self.counts_label.clear()
        self.busy.hide()
        if self.out:
            self.out.remove()
            self.out = None
        if self.file:
            self.state_label.setText("Not extracted")
            if self.tabs.currentWidget() is self.web:
                self.tabs.setCurrentWidget(self.drawing)
        self._update()
        self._summary()

    def _fill(self):
        design = self.design
        self.pins = {(c.ref, p.num): p for c in design.components for p in c.pins}
        self.net_of = {tuple(pin): net for net in design.nets for pin in net.pins}
        self.guessed = {
            tuple(pin) for i in design.issues if i.kind == "pin_number_guessed" for pin in i.pins
        }
        for net in design.nets:
            label = net_label(net)
            item = Item([label, str(len(net.pins)), f"{net.confidence:.2f}"])
            item.setData(0, KEY, net.id)
            item.setData(0, SORT, natural_key(label))
            item.setData(1, SORT, len(net.pins))
            item.setData(2, SORT, net.confidence)
            item.setIcon(0, _swatch(report.hue(net.id)))
            if net.confidence < LOW_CONFIDENCE:
                item.setForeground(2, QColor("#c62828"))
                item.setToolTip(2, "Joined on weak evidence: check this net")
            item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight)
            item.setTextAlignment(2, Qt.AlignmentFlag.AlignRight)
            self.nets.addTopLevelItem(item)
        for k, part in enumerate(design.components):  # by index: a designator may repeat
            item = Item([part.ref, part.value or "", str(len(part.pins))])
            item.setData(0, KEY, str(k))
            item.setData(0, SORT, natural_key(part.ref))
            item.setData(2, SORT, len(part.pins))
            item.setTextAlignment(2, Qt.AlignmentFlag.AlignRight)
            self.parts.addTopLevelItem(item)
        groups: dict[str, QTreeWidgetItem] = {}
        worst: dict[str, str] = {}
        for entry in self.review:
            group = groups.get(entry["kind"])
            if group is None:
                group = QTreeWidgetItem([report.ISSUE_TEXT.get(entry["kind"], entry["kind"])])
                group.setData(0, KEY, None)
                group.setFirstColumnSpanned(True)
                groups[entry["kind"]] = group
                self.issues.addTopLevelItem(group)
                group.setExpanded(len(groups) <= report.OPEN_GROUPS)
            child = QTreeWidgetItem([entry["what"]])
            child.setData(0, KEY, entry["id"])
            child.setIcon(0, _severity_icon(entry["severity"]))
            child.setToolTip(0, entry["what"])
            ticked = (
                Qt.CheckState.Checked if entry["id"] in self.checked else Qt.CheckState.Unchecked
            )
            child.setCheckState(0, ticked)
            group.addChild(child)
            if SEVERITY[entry["severity"]] >= SEVERITY[worst.get(entry["kind"], "info")]:
                worst[entry["kind"]] = entry["severity"]
        for kind, group in groups.items():
            group.setIcon(0, _severity_icon(worst[kind]))
            group.setText(0, f"{group.text(0)} ({group.childCount()})")
        self.counts_label.setText(
            f"{len(design.components)} components · {len(design.nets)} nets · "
            f"{len(self.review)} issues"
        )
        self._compare()
        self.finder.fill(design)
        self.nets_dock.setWindowTitle(f"Nets ({len(design.nets)})")
        self.parts_dock.setWindowTitle(f"Components ({len(design.components)})")
        self._count_checked()

    def choose_netlist(self):
        file, _ = QFileDialog.getOpenFileName(
            self,
            "Compare with a Board, Netlist or PDF",
            str(self.folder),
            "Boards, netlists and PDFs (*.kicad_pcb *.net *.json *.pdf);;All files (*)",
        )
        if file:
            self.compare_with(Path(file))

    def compare_with(self, file: Path):
        """List where the design and this board, netlist or other PDF disagree, and keep the
        list up to date with the corrections made."""
        if self.comparison.start(file, self.file):
            self.busy.show()
            self.statusBar().showMessage(f"Reading {file.name} to compare…")
        self._update()

    def _comparison_failed(self, why):
        self._update()
        self.statusBar().clearMessage()  # which says it is being read
        self._error("Cannot compare", why)

    def _compared(self, file: Path):
        self._refill()
        self.differences_dock.raise_()
        width = max(self.differences_dock.width(), 460)  # which its tab and the others need
        self.resizeDocks([self.differences_dock], [width], Qt.Orientation.Horizontal)
        other = self.comparison.other
        said = f"Differences from {other.source.file}: {len(self.comparison.disagreed) or 'none'}."
        if file.suffix.lower() == ".pdf":
            said += " Some may be mistakes of either reading: check them on the drawing."
        self.statusBar().showMessage(said)

    def end_comparison(self):
        self.comparison.end()
        self.statusBar().clearMessage()
        self._refill()

    def _compare(self):
        other = self.comparison.other
        disagreed = self.comparison.against(self.design)
        self.differences_dock.setVisible(other is not None)
        if other is None:
            return
        for kind, text in compare.DIFFERENCE_TEXT.items():
            entries = [entry for entry in disagreed if entry["kind"] == kind]
            if not entries:
                continue
            group = QTreeWidgetItem([f"{text} ({len(entries)})"])
            for entry in entries:
                child = QTreeWidgetItem([entry["what"]])
                child.setData(0, KEY, _difference_key(entry))
                child.setToolTip(0, entry["what"])
                group.addChild(child)
            self.differences.addTopLevelItem(group)
            group.setExpanded(True)
        self.differences_dock.setWindowTitle(f"Differences ({len(disagreed)})")
        self.differences_dock.setToolTip(f"Compared with {other.source.file}")

    def _difference(self, key) -> dict:
        return next(d for d in self.comparison.disagreed if _difference_key(d) == key)

    def _count_checked(self):
        ticked = len(self.checked & self._entries())
        done = f"{ticked} of " if ticked else ""
        self.issues_dock.setWindowTitle(f"Issues ({done}{len(self.review)})")

    def _ticked(self, item):
        """An issue ticked off, or no longer."""
        key = item.data(0, KEY)
        if key is None:
            return
        if item.checkState(0) == Qt.CheckState.Checked:
            self.checked.add(key)
        else:
            self.checked.discard(key)
        self.fresh = item  # the click that ticked it does not clear the selection
        self._count_checked()
        self._keep()
        self._update()

    def step_issue(self, step: int):
        """Select the next issue not ticked off, round to the first after the last."""
        items = [
            group.child(c)
            for group in map(self.issues.topLevelItem, range(self.issues.topLevelItemCount()))
            for c in range(group.childCount())
        ]
        left = [k for k, item in enumerate(items) if item.data(0, KEY) not in self.checked]
        if not left:
            return
        kind, key = self.picked or (None, None)
        at = next(
            (k for k, i in enumerate(items) if kind == "issues" and i.data(0, KEY) == key), None
        )
        if at is None:
            at = -1 if step > 0 else len(items)
        ahead = [k for k in left if (k > at if step > 0 else k < at)]
        chosen = items[(ahead or left)[0 if step > 0 else -1]]
        chosen.parent().setExpanded(True)
        self._select(self.issues_dock, self.issues, chosen)

    def check(self):
        """Tick off the issue selected, and go on to the next."""
        item = _find(self.issues, self.picked[1])
        item.setCheckState(0, Qt.CheckState.Checked)
        self.fresh = None  # no click ticked it
        self.step_issue(1)

    def _found(self, kind, key):
        """Go to what was chosen in the search box."""
        dock, tree = {
            "nets": (self.nets_dock, self.nets),
            "components": (self.parts_dock, self.parts),
            "issues": (self.issues_dock, self.issues),
            "differences": (self.differences_dock, self.differences),
        }[kind]
        item = _find(tree, key)
        tree.setCurrentItem(None)  # else what is selected already would not be gone to
        item.setHidden(False)  # whatever its list is filtered by
        self._select(dock, tree, item)
        tree.setFocus()

    def walk(self, step: int):
        """Go back to what was selected before, or forward again, past what is no longer."""
        at = self.step if step < 0 and not self.picked else self.step + step
        while 0 <= at < len(self.trail):
            kind, name = self.trail[at]
            key = self._part_called(name) if kind == "components" else name
            there = {
                "nets": {n.id for n in self.design.nets},
                "issues": self._entries(),
                "differences": {_difference_key(d) for d in self.comparison.disagreed},
            }
            if key is not None and (kind == "components" or key in there[kind]):
                self.step = at
                self._found(kind, key)
                return
            at += step

    def _entries(self) -> set[str]:
        return {entry["id"] for entry in self.review}

    def _part_called(self, ref) -> str | None:
        """The place in the list, as an id there, of the component of this name."""
        # shortcut: the first of two of one name; keep ids for components if that matters
        return next((str(k) for k, c in enumerate(self.design.components) if c.ref == ref), None)

    def _select(self, dock, tree, item):
        dock.show()
        dock.raise_()
        tree.setCurrentItem(item)
        tree.scrollToItem(item)

    # Corrections

    def _net_picked(self) -> Net | None:
        """The net selected, or the weakly joined one the selected issue is about."""
        kind, key = self.picked or (None, None)
        if kind == "issues":
            key = self._entry(key).get("net")
        return next((n for n in self.design.nets if n.id == key), None) if self.design else None

    def _part_picked(self) -> int | None:
        """The component selected, or the one the selected issue is about."""
        kind, key = self.picked or (None, None)
        if kind == "components":
            return int(key)
        if kind == "differences":
            part = self._part_called(self._difference(key)["part"])
            return None if part is None else int(part)
        if kind != "issues":
            return None
        entry = self._entry(key)  # named by its part or pin, as R3 or R3.2, or only by pins
        named = {entry["what"], entry["what"].rpartition(".")[0]}
        for refs in (named, {ref for ref, _ in entry["pins"]}):
            about = [k for k, c in enumerate(self.design.components) if c.ref in refs]
            if len(about) == 1:
                return about[0]
        return None

    def _note_key(self) -> str | None:
        """What a note on the selection is kept under: a part by its designator, as its place
        in the list changes."""
        kind, key = self.picked or (None, None)
        if not self.reading or kind not in ("nets", "components", "issues"):
            return None
        if kind == "components":
            key = self.design.components[int(key)].ref
        return f"{dict(nets='net', components='part', issues='issue')[kind]}:{key}"

    def write_note(self):
        key = self._note_key()
        if not key:
            return
        text, done = QInputDialog.getMultiLineText(
            self, "Note", "Note on what is selected:", self.reading.notes.get(key, "")
        )
        if done:
            self._apply(lambda: corrections.note(self.reading, key, text), "Note kept.")

    def _correct_item(self, item):
        self._pick(item.treeWidget(), item.data(0, KEY))
        self.correct()

    def _entry(self, key) -> dict:
        return next(e for e in self.review if e["id"] == key)

    def correct(self):
        """Ask for the right names, numbers and connections of what is selected."""
        net = self._net_picked()
        if net:
            self._correct_net(net)
            return
        index = self._part_picked()
        if index is not None:
            self._correct_part(index)

    def _correct_part(self, index: int | None):
        dialog = PartDialog(self, self.design, index)
        while dialog.exec() == QDialog.DialogCode.Accepted:
            if self._apply(lambda: corrections.part(self.reading, index, *dialog.values())):
                return

    def _correct_net(self, net: Net):
        dialog = NetDialog(self, self.design, net)
        while dialog.exec() == QDialog.DialogCode.Accepted:
            name, *pins = dialog.values()
            other = None
            if name and name != net.name:
                other, *more = corrections.nets_named(self.design, name, net.id) or [None]
                if more:
                    self._error("Cannot correct", f"More than one other net is called {name}.")
                    continue
            if other and not self._ask(f"There is another net called {name}. Join the two nets?"):
                continue
            if self._apply(lambda: self._net_corrected(net, name, pins, other)):  # noqa: B023
                return

    def _net_corrected(self, net, name, pins, other):
        if not other:
            return corrections.net(self.reading, net.id, name, *pins)
        # Without its name first, which the pins split off may be given
        changed = corrections.net(self.reading, net.id, "", *pins)
        changed = corrections.join(changed, net.id, other.id)
        self.picked = ("nets", other.id)
        return changed

    def add(self):
        """Ask for a component the extraction missed, and show it in the list."""
        count = len(self.design.components)
        self._correct_part(None)
        if len(self.design.components) > count:
            self._select(self.parts_dock, self.parts, _find(self.parts, str(count)))

    def remove(self):
        index = self._part_picked()
        ref = self.design.components[index].ref
        said = f"{ref} removed. Ctrl+Z brings it back."
        self._apply(lambda: corrections.remove(self.reading, index), said)

    def _apply(self, correct, said="Corrected. Exports use the correction.") -> bool:
        """Make a correction, or say why it cannot be made."""
        try:
            reading = correct()
        except ValueError as e:
            self._error("Cannot correct", str(e))
            return False
        if reading != self.reading:
            self.undone.append(self.reading)
            self.redone.clear()
            self._change(reading, said)
        return True

    def undo(self):
        if self.undone:
            self.redone.append(self.reading)
            self._change(self.undone.pop(), "Correction taken back. Ctrl+Shift+Z makes it again.")

    def redo(self):
        if self.redone:
            self.undone.append(self.reading)
            self._change(self.redone.pop(), "Correction made again.")

    def discard(self):
        self.undone.append(self.reading)
        self.redone.clear()
        self._change(self.base, "Corrections and notes taken back. Ctrl+Z brings them back.")

    def _change(self, reading, said):
        """Show another state of the results, keep it, and say what was done."""
        before, self.reading = self.design.components, reading
        self.statusBar().showMessage(said, 8000)
        self._keep()  # before anything that may fail
        kind, key = self.picked or (None, None)
        if kind == "components":
            ref = before[int(key)].ref  # its place in the list may be another's now
            at = self._part_called(ref)
            if at is None and len(before) == len(self.design.components):  # renamed
                at = key
            self.picked = None if at is None else (kind, at)
        self._redraw()
        self._refill()
        self._update()

    # What a correction changes in the report, and what is kept for next time

    def _redraw(self):
        if not self.report_pages:
            return
        if self.extraction is None:
            self.extraction = pickle.loads(self._output("extraction.pickle").read_bytes())
        drawn = corrections.drawn(self.extraction, self.reading)
        entries = report.entries(self.design, self.review, self.report_pages)
        marks = report.overlay(drawn, self.review)
        # Only the sheets that changed: all of a big board's takes the page a third of a second
        changed = {page: what for page, what in marks.items() if what != self.on_page.get(page)}
        self.on_page = marks
        self._run(f"s2n.redraw({json.dumps(entries)}, {json.dumps(changed)})")

    def _report(self) -> str:
        """The report to export."""
        written = self._output("report.html").read_text(encoding="utf-8")
        if self.reading is self.base and not self.checked:
            return written
        extraction = pickle.loads(self._output("extraction.pickle").read_bytes())
        made = (self.checked, self.reading.notes, corrections.changes(self.base, self.reading))
        drawn = corrections.drawn(extraction, self.reading)
        return report.render(drawn, report.printed(written), made, self.review)

    def _restore(self) -> str:
        """Bring back the corrections and ticks last made to this reading of this file, and
        say so. A reading that differs, as with another part library, has its own."""
        source = self.base.design.source
        nameless = source.model_copy(update={"file": ""})  # the file may be renamed or copied
        design = self.base.design.model_copy(update={"source": nameless}).model_dump_json()
        file = (source.sha256 or "")[:16]
        folder = _saves()
        self.kept = folder / f"{file}-{hashlib.sha256(design.encode()).hexdigest()[:16]}.json"
        self.kept_text = None
        try:
            if not self.kept.is_file():
                if any(folder.glob(f"{file}-*.json")):
                    return "What you corrected before was on another reading of this file. "
                return ""
            text = self.kept.read_text(encoding="utf-8")
            saved = corrections.Saved.model_validate_json(text)
        except (OSError, ValueError):
            with contextlib.suppress(OSError):
                self.kept.replace(self.kept.with_suffix(".unreadable"))
            return "Your earlier corrections could not be read. "
        self.kept_text = text
        saved.reading.design.source = source
        self.checked = set(saved.checked)
        if saved.reading == self.base:
            return ""
        self.reading = saved.reading
        return "Your corrections are back. "

    def _keep(self):
        """Save corrections and ticks for the next time this file is opened."""
        text = None
        if self.reading is not self.base or self.checked:
            saved = corrections.Saved(reading=self.reading, checked=sorted(self.checked))
            text = saved.model_dump_json(by_alias=True)
        try:
            there = self.kept.read_text(encoding="utf-8") if self.kept.exists() else None
            if there != self.kept_text:
                raise OSError("another window has changed them since")
            if text is None:
                self.kept.unlink(missing_ok=True)
            else:
                self.kept.parent.mkdir(parents=True, exist_ok=True)
                write_text(self.kept, text)
            self.kept_text = text
            self.unsaved = False
        except (OSError, ValueError) as e:  # ValueError: the file there is no text
            self.unsaved = self.reading is not self.base
            self.statusBar().showMessage(f"Corrections could not be saved: {e}")

    def _refill(self):
        """The lists anew, with what was selected selected still."""
        picked = self.picked
        for tree in self.lists:
            tree.blockSignals(True)
            _empty(tree)
        self._fill()
        for tree in self.lists:
            tree.blockSignals(False)
            _filter(tree, tree.parent().findChild(QLineEdit).text())
        tree = next((t for t in self.lists if picked and t.property("kind") == picked[0]), None)
        item = _find(tree, picked[1]) if tree else None
        self.pointed = True  # the view stays where it is
        if item:
            tree.setCurrentItem(item)
        else:
            self.clear()
        self.pointed = False
        self._update()

    def _may_drop_corrections(self) -> bool:
        """Whether corrections that could not be saved may go, which only the reader can say."""
        return not self.unsaved or self._ask(
            "Your corrections could not be saved, and have not been exported. Lose them?"
        )

    # Selection

    def _current(self, tree, item):
        if item is None or item.data(0, KEY) is None:
            return
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            self.fresh = item  # the click about to be reported made it current
        self._pick(tree, item.data(0, KEY))

    def _clicked(self, tree, item):
        """A second click on what is highlighted clears it."""
        fresh, self.fresh = self.fresh, None
        if item is fresh or item.data(0, KEY) is None:
            return
        if self.picked == (tree.property("kind"), item.data(0, KEY)):
            self.clear()
        else:
            self._pick(tree, item.data(0, KEY))

    def _clear_trees(self, keep=None):
        for tree in self.lists:
            if tree is not keep:
                tree.blockSignals(True)
                tree.setCurrentItem(None)
                tree.clearSelection()
                tree.blockSignals(False)

    def _pick(self, tree, key):
        kind = tree.property("kind")
        self.picked = (kind, key)
        self._clear_trees(keep=tree)
        # A component by its name: its place in the list changes as others are removed
        place = (kind, self.design.components[int(key)].ref if kind == "components" else key)
        if self.trail[self.step : self.step + 1] != [place]:
            self.trail[self.step + 1 :] = [place]
            self.step += 1
        stay = json.dumps(self.pointed)  # what was clicked on the drawing is in view
        if kind == "nets":
            net = next(n for n in self.design.nets if n.id == key)
            self._properties(self._net_properties(net))
            self._run(f"s2n.net({json.dumps(key)}, {stay})")
        elif kind == "components":
            part = self.design.components[int(key)]
            self._properties(self._part_properties(part))
            self._show_part(part, stay)
        elif kind == "differences":
            entry, index = self._difference(key), self._part_picked()
            rows = [
                ("Difference", compare.DIFFERENCE_TEXT[entry["kind"]]),
                ("About", entry["what"]),
                ("Compared with", self.comparison.other.source.file),
            ]
            if index is None:
                self._run("s2n.clear()")
            else:
                part = self.design.components[index]
                rows += self._part_properties(part)
                self._show_part(part, stay)
                if entry["pin"]:
                    self._run(f"s2n.pin({json.dumps('.'.join(entry['pin']))}, {stay})")
            self._properties(rows)
        else:
            entry = self._entry(key)
            self._properties(self._issue_properties(entry))
            if entry["spots"]:
                self._run(f"s2n.mark({json.dumps(entry['id'])}, {stay})")
            else:
                self._run("s2n.clear()")
        if self.report_pages:
            self.tabs.setCurrentWidget(self.web)
        self._update()

    def _show_part(self, part, stay):
        if part.page and part.bbox:
            box = ", ".join(f"{v:.3f}" for v in part.bbox)
            self._run(f"s2n.part({part.page}, {box}, {stay})")
        else:
            self._run("s2n.clear()")
            self.statusBar().showMessage(f"{part.ref}: where it is drawn is not known.", 5000)

    def clear(self):
        self.picked = None
        self._update()
        self._clear_trees()
        self._summary()
        self._run("s2n.clear()")

    def find(self):
        self.finder.setFocus()
        self.finder.selectAll()

    # Properties

    def _properties(self, rows):
        """Rows of (property, value) or (property, value, [(child, value)])."""
        self.properties.clear()
        key = self._note_key()
        if key and key in self.reading.notes:
            rows = [("Note", self.reading.notes[key]), *rows]
        for row in rows:
            item = QTreeWidgetItem([row[0], row[1]])
            item.setToolTip(1, row[1])
            for name, value, *to in row[2] if len(row) > 2 else []:
                sub = QTreeWidgetItem([name, value])
                sub.setToolTip(0, name)  # the column may cut it short
                sub.setToolTip(1, value)
                if to:
                    sub.setData(0, KEY, to[0])
                    sub.setToolTip(0, "Double-click to go there")
                item.addChild(sub)
            self.properties.addTopLevelItem(item)
            item.setExpanded(True)

    def _go(self, item):
        """From a pin in the properties to its net or component."""
        kind, key = item.data(0, KEY) or (None, None)
        if kind == "page":
            self.tabs.setCurrentWidget(self.web)
            net = json.dumps(self.picked[1])
            self._run(f"s2n.net({net}, false, {key})")
        elif kind:
            self._found(kind, key if kind == "nets" else self._part_called(key))

    def _pin_text(self, ref, num, with_net=False) -> tuple:
        """A pin, how it was read, and what a double-click on it goes to."""
        pin = self.pins.get((ref, num))
        how = pin.how if pin else None
        text = HOW.get(how, f"inferred ({how})") if how else "not recorded"
        if (ref, num) in self.guessed:
            text = f"guessed ({how})" if how else "guessed"
        name = f"{pin.name} · " if pin and pin.name else ""
        if not with_net:
            return f"{ref}.{num}", f"{name}{text}", ("components", ref)
        net = self.net_of.get((ref, num))
        if not net:
            return f"{ref}.{num}", f"{name}{text} · no net"
        return f"{ref}.{num}", f"{name}{text} · {net_label(net)}", ("nets", net.id)

    def _issues_of(self, pins) -> list[tuple[str, str]]:
        pins = {tuple(p) for p in pins}
        return [
            (report.ISSUE_TEXT.get(e["kind"], e["kind"]), e["what"])
            for e in self.review
            if pins & {tuple(p) for p in e["pins"]}
        ]

    def _net_properties(self, net: Net):
        evidence = [
            (e.type.replace("_", " "), f"{e.count}" + (f" ({e.label})" if e.label else ""))
            for e in sorted(net.evidence, key=lambda e: -e.count)
        ]
        confidence = f"{net.confidence:.2f}" + (
            " (low: check this net)" if net.confidence < LOW_CONFIDENCE else ""
        )
        rows = [
            ("Net", net_label(net)),
            ("Confidence", confidence),
            ("Evidence", "" if evidence else "none", evidence),
        ]
        others = [n for n in net.names_seen if n != net.name]
        if others:
            rows.append(("Also named", ", ".join(others)))
        if len(net.pages) > 1:
            pages = [(f"Page {n}", self.sheets.get(n, ""), ("page", n)) for n in net.pages]
            rows.append((f"Pages ({len(pages)})", "", pages))
        else:
            rows.append(("Page", "".join(map(str, net.pages)) or "unknown"))
        rows.append((f"Pins ({len(net.pins)})", "", [self._pin_text(r, n) for r, n in net.pins]))
        issues = self._issues_of(net.pins)
        if issues:
            rows.append((f"Issues ({len(issues)})", "", issues))
        return rows

    def _part_properties(self, part):
        rows = [("Reference", part.ref), ("Value", part.value or "none read")]
        if part.symbol:
            rows.append(("Symbol", part.symbol))
        page = str(part.page) if part.page else "unknown"
        if len(part.units) > 1:  # the IR places a part by its first unit
            page += f" (first of units {', '.join(part.units)})"
        rows.append(("Page", page))
        pins = [self._pin_text(part.ref, p.num, with_net=True) for p in part.pins]
        rows.append((f"Pins ({len(pins)})", "", pins))
        issues = self._issues_of([(part.ref, p.num) for p in part.pins])
        if issues:
            rows.append((f"Issues ({len(issues)})", "", issues))
        return rows

    def _summary(self):
        """What is open and how it was read, shown while nothing is selected."""
        if not self.file:
            self.properties.clear()
            return
        rows = [("File", self.file.name), ("Pages", str(self.document.pageCount()))]
        design = self.design
        if design is None:
            rows.append(("Extraction", "running" if self.process else "not run"))
            self._properties(rows)
            return
        generator = design.source.generator
        rows.append(("Drawn with", GENERATORS.get(generator, generator)))
        if self.report_index is not None:
            pages = self.report_pages
            rows.append(
                (
                    "Nets read from",
                    f"the drawing, {len(pages)} of {design.source.pages} pages"
                    if pages
                    else "the netlist the PDF carries; not shown on the drawing"
                    if design.components
                    else "nothing",
                )
            )
        rows.append(("Part library", design.source.library or "none"))
        low = sum(n.confidence < LOW_CONFIDENCE for n in design.nets)
        rows += [
            ("Components", str(len(design.components))),
            ("Nets", f"{len(design.nets)}, {low} of low confidence"),
            ("To check", str(len(self.review))),
        ]
        lacks = report.coverage(design, self.report_pages)
        lacks = [(text, str(count)) for text, count in lacks]
        lacks.append(("Never read", "pins a symbol hides"))
        rows.append(("Not read or unsure", "", lacks))
        self._properties(rows)

    def _issue_properties(self, entry):
        pages = sorted({page for page, _ in entry["spots"]})
        rows = [
            ("Issue", report.ISSUE_TEXT.get(entry["kind"], entry["kind"])),
            ("Severity", SEVERITY_TEXT.get(entry["severity"], entry["severity"])),
            ("About", entry["what"]),
            ("Where", ", ".join(f"page {p}" for p in pages) or "not marked on the drawing"),
        ]
        if entry["pins"]:
            pins = [self._pin_text(r, n, with_net=True) for r, n in entry["pins"]]
            rows.append((f"Pins ({len(pins)})", "", pins))
        return rows

    # Viewing

    def _run(self, code):
        if self.report_pages:
            self.web.page().runJavaScript(code, WORLD)

    def _report_title(self, title):
        """view.js names the page in view in the title: "s2n 2 of 1,2,5" for the third of
        the pages numbered 1, 2 and 5. Unlike a script result, nothing waits on it."""
        words = title.split()
        if words and words[0] in ("s2n-at", "s2n-menu", "s2n-edit") and self.design:
            self._clicked_at(*words[1:])
            if words[0] == "s2n-menu":
                self.menu().popup(QCursor.pos())
            elif words[0] == "s2n-edit" and self.correct_action.isEnabled():
                self.correct()
            return
        if words and words[0] == "s2n-see":
            numbers = list(map(int, words[1:]))
            parts = [numbers[k : k + 7] for k in range(0, len(numbers), 7)]
            self.painter.ask([(page, (w, h), tuple(box)) for page, w, h, *box in parts])
            return
        if len(words) != 4 or words[0] != "s2n" or not self.design:
            return
        loaded = self.report_index is None
        self.report_index = int(words[1])
        self.report_pages = [int(n) for n in words[3].split(",") if n.isdigit()]
        if loaded:
            self.on_page = {}  # the page holds what was extracted again
        if loaded and self.reading is not self.base:
            self._redraw()
        if loaded:  # what was chosen while it loaded is not yet on it
            self.show_plain(self.plain_action.isChecked())
            if self.picked:
                self._refill()
        if loaded and not self.picked:
            self._summary()
        if loaded and self.report_pages:
            self.tabs.setCurrentWidget(self.web)
        elif loaded and self.design.components:  # parts found, yet no page read
            self.statusBar().showMessage(
                "The nets were read from the netlist this PDF carries, not from its drawing, "
                "so they cannot be shown on it."
            )
        self._update()

    def _painted(self, page, box, png):
        """Part of a page has been drawn as finely as it is shown."""
        uri = f"data:image/png;base64,{base64.b64encode(png).decode()}"
        self._run(f"s2n.sharp({page}, {', '.join(map(str, box))}, {json.dumps(uri)})")

    def menu(self) -> QMenu:
        """What can be done with what is selected, or else with the drawing."""
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        net, part = self._net_picked(), self._part_picked()
        if net or part is not None:
            name = net_label(net) if net else self.design.components[part].ref
            menu.addActions([self.correct_action])
            if self.remove_action.isEnabled():
                menu.addAction(self.remove_action)
            menu.addAction("Cop&y Name", lambda: QApplication.clipboard().setText(name))
            if net:
                pins = "\n".join(f"{ref}.{number}" for ref, number in net.pins)
                menu.addAction("Copy &Pins", lambda: QApplication.clipboard().setText(pins))
            menu.addSeparator()
        menu.addActions([self.back_action, self.forward_action, self.fit_action, self.add_action])
        return menu

    def _clicked_at(self, page, x, y, net=""):
        """A click on the drawing: select the net there, else the smallest part, else none."""
        self.pointed = True
        try:
            self._select_at(int(page), float(x), float(y), unquote(net))
        finally:
            self.pointed = False

    def _select_at(self, page, x, y, net):
        item = _find(self.nets, net) if net else None
        if item:
            self._select(self.nets_dock, self.nets, item)
            return
        under = [
            ((c.bbox[2] - c.bbox[0]) * (c.bbox[3] - c.bbox[1]), k)
            for k, c in enumerate(self.design.components)
            if c.bbox and c.page == page
            if c.bbox[0] <= x <= c.bbox[2] and c.bbox[1] <= y <= c.bbox[3]
        ]
        if under:
            self._select(self.parts_dock, self.parts, _find(self.parts, str(min(under)[1])))
        else:
            self.clear()

    def _report_crashed(self, status, code):
        if status == QWebEnginePage.RenderProcessTerminationStatus.NormalTerminationStatus:
            return
        self.statusBar().showMessage(f"The report view stopped (code {code}); reloading it.")
        self.picked, self.report_index = None, None
        self.plain_action.setChecked(False)  # the report comes back with all shown
        self._clear_trees()
        # Reloaded from within this signal, the view often comes back without view.js
        QTimer.singleShot(200, self.web.reload)

    def _report_loaded(self, ok):
        self.web.page().runJavaScript("typeof s2n", WORLD, self._report_checked)

    def _report_checked(self, kind):
        """Without view.js the sheets would show the reading uncorrected, saying nothing."""
        if kind == "undefined" and self.design:
            self._error(
                "Report view",
                "The report view did not come back whole, so it may not show your "
                "corrections. They are kept: extract the file again.",
            )

    def _page_shown(self, index):
        if self.tabs.currentWidget() is self.drawing:
            self._show_page(index + 1)

    def _show_page(self, number):
        self.page_label.setText(f"Page {number} of {self.document.pageCount()}")
        self.page_box.setCurrentIndex(self.page_box.findData(number))

    def _fill_pages(self):
        """The pages of the view shown, to go to: the report leaves out those not read."""
        report = self.tabs.currentWidget() is self.web
        numbers = self.report_pages if report else range(1, self.document.pageCount() + 1)
        texts = [f"{n}  {self.sheets.get(n, '')}".strip() for n in numbers]
        if texts != [self.page_box.itemText(k) for k in range(self.page_box.count())]:
            self.page_box.clear()
            for number, text in zip(numbers, texts, strict=True):
                self.page_box.addItem(text, number)
        self.page_box.setEnabled(self.page_box.count() > 1)

    def go_to_page(self, index: int):
        if self.tabs.currentWidget() is self.web:
            self._run(f"s2n.page({index})")
        else:
            navigator = self.drawing.pageNavigator()
            navigator.jump(index, QPointF(), navigator.currentZoom())

    def zoom(self, factor):
        if self.tabs.currentWidget() is self.web:
            self._run(f"s2n.zoomBy({factor})")
            return
        view = self.drawing
        bars = view.horizontalScrollBar(), view.verticalScrollBar()
        middle = [bar.pageStep() / 2 for bar in bars]
        spots = [bar.value() + m for bar, m in zip(bars, middle, strict=True)]
        self._zoom_drawing(factor, middle, spots)

    def _zoom_drawing(self, factor, at, spots):
        """Zoom the PDF, keeping the point at `at` in the view where it is."""
        view = self.drawing
        before = self._drawing_zoom()
        after = min(32.0, max(0.1, before * factor))
        view.setZoomMode(QPdfView.ZoomMode.Custom)
        view.setZoomFactor(after)
        k = after / before
        for bar, a, spot in zip(
            (view.horizontalScrollBar(), view.verticalScrollBar()), at, spots, strict=True
        ):
            bar.setValue(round(spot * k - a))

    def _scroll_bars(self, mode):
        """Keep the bars as they are while a page is fitted: at some sizes Qt otherwise
        shows one, fits the page beside it, hides it and fits again, without end."""
        fitted = mode != QPdfView.ZoomMode.Custom
        policy = Qt.ScrollBarPolicy
        self.drawing.setVerticalScrollBarPolicy(
            policy.ScrollBarAlwaysOn if fitted else policy.ScrollBarAsNeeded
        )
        self.drawing.setHorizontalScrollBarPolicy(
            policy.ScrollBarAlwaysOff if fitted else policy.ScrollBarAsNeeded
        )

    def _drawing_zoom(self) -> float:
        """The zoom shown, which a fitting mode does not keep in zoomFactor."""
        view = self.drawing
        if view.zoomMode() == QPdfView.ZoomMode.Custom:
            return view.zoomFactor()
        page = self.document.pagePointSize(view.pageNavigator().currentPage())
        if page.isEmpty():
            return 1.0
        dpi = view.logicalDpiX() / 72
        margins = view.documentMargins()
        width = (view.viewport().width() - margins.left() - margins.right()) / (page.width() * dpi)
        height = (view.viewport().height() - margins.top() - margins.bottom()) / (
            page.height() * dpi
        )
        return min(width, height) if view.zoomMode() == QPdfView.ZoomMode.FitInView else width

    def fit(self):
        if self.tabs.currentWidget() is self.web:
            self._run("s2n.fit()")
        else:
            self.drawing.setZoomMode(QPdfView.ZoomMode.FitInView)

    def show_plain(self, plain):
        self._run(f"document.body.classList.toggle('s2n-plain', {json.dumps(bool(plain))})")

    def turn(self, step):
        if self.tabs.currentWidget() is self.web:
            self._run(f"s2n.page(s2n.current() + {step})")
            return
        navigator = self.drawing.pageNavigator()
        page = min(max(navigator.currentPage() + step, 0), self.document.pageCount() - 1)
        navigator.jump(page, QPointF(), navigator.currentZoom())

    def eventFilter(self, watched, event):
        # Ctrl and the wheel zoom the PDF about the pointer, as they do the nets.
        if (
            event.type() == QEvent.Type.Wheel
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
            and watched is self.drawing.viewport()
        ):
            delta = event.angleDelta().y()
            if delta:
                at = event.position()
                bars = self.drawing.horizontalScrollBar(), self.drawing.verticalScrollBar()
                spots = [bars[0].value() + at.x(), bars[1].value() + at.y()]
                self._zoom_drawing(2 ** (delta / 480), [at.x(), at.y()], spots)
            return True
        return super().eventFilter(watched, event)

    # Exports

    def _export(self, label, pattern, suffix, write):
        if not self._exportable():
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            f"Export {label}",
            str(self.folder / (stem(self.file) + suffix)),
            f"{label} ({pattern});;All files (*)",
        )  # the dialog asks before replacing a file
        if not path:
            return
        if not Path(path).suffix:  # a name typed without one gets the format's
            path += suffix
            if Path(path).exists() and not self._ask(f"{path} already exists. Replace?"):
                return
        try:
            protect_source(self.file, Path(path))
            write(self, Path(path))
        except OSError as e:
            self._error("Export failed", f"{path}: {e.strerror}" if e.strerror else str(e))
            return
        self.folder = Path(path).parent
        if not suffix.endswith(".csv"):  # a list holds only some of what was corrected
            self.unsaved = False
        self.statusBar().showMessage(f"Wrote {path}", 10000)
        if suffix == ".net" and (left := export.shared_note(self.design)):
            self._error("Netlist written, with pins left out", left)

    def choose_library(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Choose a Part Library Index", str(self.library or self.folder)
        )
        if not folder:
            return
        if not any(library.path(Path(folder), kind).is_file() for kind in ("kicad", "eagle")):
            self._error(
                "Not a part library index",
                f"{folder} holds no index. Make one with: schem2net index-library LIBRARIES -o "
                "FOLDER",
            )
            return
        self._set_library(Path(folder))

    def _set_library(self, folder: Path | None):
        """Use this part library, reading the open file again with it."""
        if not self._may_drop_corrections():
            return
        self.library = folder
        other = self.comparison.other
        if other and other.source.file.lower().endswith(".pdf"):  # read with the old one
            self.comparison.end()
        self.settings.setValue("library", str(folder) if folder else "")
        self.stop()
        self.extract()
        self._update()

    def _ask(self, question) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, "schem2net", question, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)  # a net's name may look like HTML
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _exportable(self) -> bool:
        design = self.design
        return bool(
            design
            and self.out
            and design.components
            and not any(i.kind == "no_profile" for i in design.issues)
        )

    # State

    def _update(self, *_):
        opened = self.file is not None
        running = self.process is not None
        for action in (self.zoom_in_action, self.zoom_out_action, self.fit_action):
            action.setEnabled(opened)
        pages = (
            self.document.pageCount()
            if self.tabs.currentWidget() is self.drawing
            else len(self.report_pages)
        )
        self.previous_action.setEnabled(opened and pages > 1)
        self.next_action.setEnabled(opened and pages > 1)
        self.extract_action.setEnabled(opened and not running)
        self.stop_action.setEnabled(running or self.comparison.reading is not None)
        exportable = self._exportable()
        for action in self.exports:
            action.setEnabled(exportable)
        self.export_button.setEnabled(exportable)
        self.tabs.setTabEnabled(1, bool(self.report_pages) or self.tabs.currentWidget() is self.web)
        self.find_action.setEnabled(self.design is not None)
        self.plain_action.setEnabled(
            bool(self.report_pages) and self.tabs.currentWidget() is self.web
        )
        left = any(e["id"] not in self.checked for e in self.review)
        self.next_issue_action.setEnabled(left)
        self.previous_issue_action.setEnabled(left)
        about = self._net_picked() or self._part_picked() is not None
        self.correct_action.setEnabled(bool(about))
        # Of an issue, Del would read as taking the issue away
        self.remove_action.setEnabled(bool(self.picked) and self.picked[0] == "components")
        self.add_action.setEnabled(exportable)
        self.note_action.setEnabled(self._note_key() is not None)
        self.compare_action.setEnabled(exportable)
        self.no_compare_action.setEnabled(
            self.comparison.other is not None and self.design is not None
        )
        self.discard_action.setEnabled(self.reading is not self.base)
        self.undo_action.setEnabled(bool(self.undone))
        self.redo_action.setEnabled(bool(self.redone))
        self.check_action.setEnabled(bool(self.picked) and self.picked[0] == "issues")
        self.back_action.setEnabled(self.step >= (1 if self.picked else 0))
        self.forward_action.setEnabled(self.step < len(self.trail) - 1)
        self.finder.setEnabled(self.design is not None)
        self._fill_pages()
        carried = (
            self.design is not None and self.report_index is not None and not self.report_pages
        )
        self.tabs.setTabToolTip(
            1,
            "The nets came from the netlist this PDF carries; its drawing was not read."
            if carried
            else "",
        )
        self.no_library_action.setEnabled(self.library is not None)
        if not opened:
            self.page_label.clear()
        elif self.tabs.currentWidget() is self.drawing:
            self._show_page(self.drawing.pageNavigator().currentPage() + 1)
        elif self.report_pages and self.report_index is not None:
            self._show_page(self.report_pages[min(self.report_index, len(self.report_pages) - 1)])
        else:
            self.page_label.clear()

    def _error(self, title, text):
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    def controls(self):
        box = QMessageBox(QMessageBox.Icon.NoIcon, "Mouse and Keyboard", CONTROLS, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    def about(self):
        box = QMessageBox(self)
        box.setWindowTitle("About schem2net")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(
            f"schem2net {__version__}\n\n"
            "Recovers netlists from vector schematic PDFs. An extracted netlist is a reading "
            "of the drawing: check it, and its pin numbers above all, before using it.\n\n"
            "Apache License 2.0\nhttps://github.com/rzadevv/schem2net"
        )
        box.exec()

    def showEvent(self, event):
        super().showEvent(event)
        if self.file is None:
            self.stack.setCurrentIndex(0)

    def closeEvent(self, event):
        if not self._may_drop_corrections():
            event.ignore()
            return
        self.settings.setValue("geometry", self.saveGeometry())
        self.stop()
        self.painter.close()
        if self.out:  # the results shown; not left to object teardown at exit
            self.out.remove()
        super().closeEvent(event)


class NetCells(QStyledItemDelegate):
    """Completes the names of nets while one is typed into a cell."""

    def __init__(self, parent, names):
        super().__init__(parent)
        self.names = names

    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        editor.setCompleter(_completer(editor, self.names))
        return editor


class PartDialog(QDialog):
    """A component's designator, value and pins, to correct or, without an index, to add."""

    def __init__(self, parent, design, index):
        super().__init__(parent)
        part = Component(ref="") if index is None else design.components[index]
        self.setWindowTitle(f"Correct {part.ref}" if part.ref else "Add Component")
        self.ref, self.value = QLineEdit(part.ref), QLineEdit(part.value or "")
        self.pins = QTableWidget(0, 3)
        self.pins.setHorizontalHeaderLabels(["Pin number", "Name", "Net"])
        self.pins.verticalHeader().hide()
        self.pins.horizontalHeader().setStretchLastSection(True)
        self.pins.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        names = sorted((net_label(net) for net in design.nets), key=natural_key)
        self.pins.setItemDelegateForColumn(2, NetCells(self.pins, names))
        for source, pin in sorted(enumerate(part.pins), key=lambda p: natural_key(p[1].num)):
            net = corrections.net_text(design, (part.ref, pin.num))
            self._row(source, pin.num, pin.name or "", net)
        form = QFormLayout()
        form.addRow("Reference:", self.ref)
        form.addRow("Value:", self.value)
        add, remove = QPushButton("Add Pin"), QPushButton("Remove Pin")
        add.clicked.connect(self._add)
        remove.clicked.connect(self._remove)
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch()
        hint = QLabel(
            "Net: the name of one, a new name, or a pin such as R5.1 to join what it is on. "
            "Empty for no net."
        )
        hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.pins)
        layout.addLayout(row)
        layout.addWidget(hint)
        layout.addWidget(_buttons(self))
        self.resize(520, min(700, 330 + 30 * len(part.pins)))

    def _row(self, source, *texts):
        row = self.pins.rowCount()
        self.pins.insertRow(row)
        for column, text in enumerate(texts):
            cell = QTableWidgetItem(text)
            if column == 1:
                cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.pins.setItem(row, column, cell)
        self.pins.item(row, 0).setData(KEY, source)  # which of the part's pins it is

    def _add(self):
        self._row(None, "", "", "")
        cell = self.pins.item(self.pins.rowCount() - 1, 0)
        self.pins.setCurrentItem(cell)
        self.pins.editItem(cell)

    def _remove(self):
        rows = {index.row() for index in self.pins.selectionModel().selectedIndexes()}
        for row in sorted(rows, reverse=True):
            self.pins.removeRow(row)

    def values(self) -> tuple[str, str, list[tuple]]:
        cell = self.pins.item
        rows = [
            (cell(row, 0).data(KEY), cell(row, 0).text(), cell(row, 2).text())
            for row in range(self.pins.rowCount())
        ]
        return self.ref.text(), self.value.text(), rows


class NetDialog(QDialog):
    """A net's name and pins, to correct."""

    def __init__(self, parent, design, net):
        super().__init__(parent)
        self.setWindowTitle("Correct Net")
        self.name = QLineEdit(net.name or "")
        names = sorted((net_label(n) for n in design.nets if n is not net), key=natural_key)
        self.name.setCompleter(_completer(self.name, names))
        self.pins = QListWidget()
        values = {c.ref: c.value for c in design.components}
        for ref, number in net.pins:
            value = f"    {values[ref]}" if values.get(ref) else ""
            item = QListWidgetItem(f"{ref}.{number}{value}")
            item.setData(KEY, (ref, number))
            item.setCheckState(Qt.CheckState.Checked)
            self.pins.addItem(item)
        self.pins.itemChanged.connect(self._unticked)
        self.add = QLineEdit()
        self.add.setPlaceholderText("such as R3.2, U1.4")
        self.rest = QComboBox()
        self.rest.setEditable(True)
        self.rest.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.rest.addItem("A new net")
        self.rest.addItem("No net")
        self.rest.addItems(names)
        self.rest.setCompleter(_completer(self.rest, names))
        self.rest.setEnabled(False)
        form = QFormLayout()
        form.addRow("Name:", self.name)
        form.addRow("Pins:", self.pins)
        form.addRow("Unticked pins go to:", self.rest)
        form.addRow("Add pins:", self.add)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(_buttons(self))
        self.resize(480, min(640, 260 + 24 * len(net.pins)))

    def _items(self):
        return map(self.pins.item, range(self.pins.count()))

    def _unticked(self):
        ticked = Qt.CheckState.Checked
        self.rest.setEnabled(any(item.checkState() != ticked for item in self._items()))

    def values(self) -> tuple[str, list, str, str | None]:
        keep = [
            tuple(item.data(KEY))
            for item in self._items()
            if item.checkState() == Qt.CheckState.Checked
        ]
        to = {self.rest.itemText(0): "", self.rest.itemText(1): None, "": None}
        rest = self.rest.currentText().strip()
        return self.name.text().strip(), keep, self.add.text(), to.get(rest, rest)


def _buttons(dialog) -> QDialogButtonBox:
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    return buttons


def _completer(parent, names) -> QCompleter:
    completer = QCompleter(names, parent)
    completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    completer.setFilterMode(Qt.MatchFlag.MatchContains)
    return completer


def _saves() -> Path:
    """Where corrections are kept, a file for each reading corrected."""
    place = QStandardPaths.StandardLocation.AppDataLocation
    return Path(QStandardPaths.writableLocation(place)) / "corrections"


def _find(tree: QTreeWidget, key: str) -> QTreeWidgetItem | None:
    """The row, or the row of a group, with this id."""
    for item in map(tree.topLevelItem, range(tree.topLevelItemCount())):
        for row in (item, *map(item.child, range(item.childCount()))):
            if row.data(0, KEY) == key:
                return row
    return None


def _difference_key(entry: dict) -> str:
    """What it says, by which it is the same one after a correction elsewhere."""
    return f"{entry['kind']} {entry['what']}"


def _empty(tree: QTreeWidget):
    tree.setCurrentItem(None)  # else Qt takes most of a second over a list of a thousand
    tree.clear()


def _filter(tree: QTreeWidget, text: str):
    """Hide rows not containing the text; a group shows while any of its rows does."""
    text = text.strip().lower()
    for k in range(tree.topLevelItemCount()):
        item = tree.topLevelItem(k)
        shown = 0
        group = item.childCount() and text in item.text(0).lower()
        for c in range(item.childCount()):
            child = item.child(c)
            hide = bool(text) and not group and text not in child.text(0).lower()
            child.setHidden(hide)
            shown += not hide
        texts = " ".join(item.text(c) for c in range(tree.columnCount())).lower()
        item.setHidden(bool(text) and (shown == 0 if item.childCount() else text not in texts))


def _dropped_pdf(event) -> Path | None:
    urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
    if len(urls) == 1 and urls[0].isLocalFile() and urls[0].toLocalFile().lower().endswith(".pdf"):
        return Path(urls[0].toLocalFile())
    return None


def _icon(name, fallback):
    icon = QIcon.fromTheme(name)
    if icon.isNull() and fallback is not None:
        icon = QApplication.style().standardIcon(fallback)
    return icon


def _swatch(hue: float) -> QIcon:
    pixmap = QPixmap(10, 10)
    pixmap.fill(QColor.fromHslF(hue / 360, 0.7, 0.42))
    return QIcon(pixmap)


def _severity_icon(severity: str) -> QIcon:
    sp = QStyle.StandardPixmap
    pixmap = {
        "error": sp.SP_MessageBoxCritical,
        "warn": sp.SP_MessageBoxWarning,
    }.get(severity, sp.SP_MessageBoxInformation)
    return QApplication.style().standardIcon(pixmap)


# Qt messages that say nothing about this application: the portal finding no
# schem2net.desktop when installed with pip, links in a PDF that QtPdf cannot follow,
# and focus changes Qt's Wayland text input reports. Everything else is printed.
HARMLESS = (
    "Failed to register with host portal",
    "link with invalid location",
    "skipping link with invalid page number",
    "QWaylandTextInputv3::",
)


def _qt_message(mode, context, message):
    if not any(known in message for known in HARMLESS):
        sys.stderr.write(qFormatLogMessage(mode, context, message) + "\n")


def application(argv: list[str]) -> QApplication:
    # PySide6 from PyPI carries its own Qt, without the desktop's theme plugins such as
    # KDE's; its portal theme still follows the desktop's choice of light or dark.
    themes = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath)) / "platformthemes"
    wanted = os.environ.get("QT_QPA_PLATFORMTHEME")
    if wanted and not any(themes.glob(f"*{wanted}*")):
        os.environ["QT_QPA_PLATFORMTHEME"] = "xdgdesktopportal"
    QApplication.setApplicationName("schem2net")
    QApplication.setApplicationVersion(__version__)
    QApplication.setDesktopFileName("schem2net")  # the Wayland app id
    qInstallMessageHandler(_qt_message)  # first, to cover startup
    app = QApplication(argv)
    if QIcon.themeName() in ("", "hicolor"):  # no icon theme found: use a common one
        dark = app.styleHints().colorScheme() == Qt.ColorScheme.Dark
        QIcon.setFallbackThemeName("breeze-dark" if dark else "breeze")
    return app


def _quit_on_interrupt(app):
    """Let Ctrl+C in the terminal quit. Python handles a signal only once it runs again,
    which Qt's loop does not bring about, so the signal wakes that loop through a socket."""
    ours, app.waker = socket.socketpair()
    app.waker.setblocking(False)
    signal.set_wakeup_fd(app.waker.fileno())
    app.interrupts = QSocketNotifier(ours.fileno(), QSocketNotifier.Type.Read, app)
    app.interrupts.activated.connect(lambda: ours.recv(64))
    signal.signal(signal.SIGINT, lambda *_: app.quit())


def main() -> None:
    app = application(sys.argv)
    window = Window()
    screen = app.primaryScreen().availableGeometry()
    window.resize(min(1600, int(screen.width() * 0.9)), min(1000, int(screen.height() * 0.9)))
    if window.settings.value("geometry"):
        window.restoreGeometry(window.settings.value("geometry"))
    window.show()
    _quit_on_interrupt(app)
    if len(sys.argv) > 1:  # once running: an error shown before could not be quit from
        QTimer.singleShot(0, lambda: window.open(Path(sys.argv[1])))
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

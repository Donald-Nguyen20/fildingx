# ui/ — how the interface is built

Loaded when you work with files under `ui/`; the repo-wide rules are in the root `CLAUDE.md`.

**One look, put together from few pieces.** A tab or a window is not styled by itself: it takes its parts from `kit.py` and gets its colours from `themes.py`. A new kind of button or list belongs there, not in the tab that needs it first.

- `themes.py`: seventeen palettes (`PALETTES`, the light ones first: dawn, dusk, ocean, jade, pine, indigo, sakura, sand, lavender, silver; then the dark: night, moon, galaxy, aurora, ember, deepsea, blackgold) and the one stylesheet made from them, set on the whole application, so that a dialog looks like the window it came from. A palette names each colour by the job it does (`accent`, `soft`, `card`, `line`, `ink2`, `red_bg`...); widgets that paint themselves and HTML read it from `themes.now()`. A colour is written anywhere else only where the colour itself is the message (a kind of document). Look at anything new in `dawn` and in `night`, a light one and a dark one.
- The palette in use is kept in `ui_state.json` and changed with the button at the top of the bar at the left, or with `@colour0`...`@colour16` typed in File Search. `main_window._set_colours` then calls `restyle()` of every tab, of the containers and of the preview: a widget that holds HTML makes it again there. **HTML made when a module is imported keeps the colours of that moment.**
- `kit.py`: `button(text, picture, slot, tip, kind)`, `label`, `line` (a row of widgets, `None` where the free room goes), `Card`, `FoldSplitter` (list and content; the arrow in the gap folds the list), `Chips` (the kinds of a list, counted), `SortButton`, `Segments`, `Pill`, `Shown` (something in use that is only read: as wide as its text, the whole in its tooltip), `Pulse`, `say` (a line that goes by itself, for what needs no OK), and `Window`, the base of every dialog: put what it shows into `.col`.
- `rows.py` draws the rows of every list: `rows.dress(view, describe)` leaves the view, its items and its signals as they are. `paper.py` is rich text with chips, cards and tables with round corners, which Qt's cannot draw; `chat.py` is the conversation of Data Brain and NotebookLM.
- `icons.py` holds Lucide's pictures as SVG text. **Qt does not resolve SVG `currentColor`, it renders black**, so each is tinted after it is drawn. `icons.icon(name)` follows the palette and the button's state; `icon(name, ink)` and `pixmap(name, ink, size)` take a colour or the name of one in the palette. To add one, paste what stands inside its `<svg>` into `_LINES`.
- `workers.Job.begin(about, work, slot)` runs one piece of work off the UI thread and calls `slot(about, answer, error)` in it. `about` is what tells an answer that is no longer wanted.
- `ui_state.get` / `put` is what the app remembers of its use.

**What Qt does behind one's back**, each found by a bug:

- `QSplitterHandle.splitter()` makes PySide take the splitter for a child of its handle, and the next garbage collection deletes the splitter with all that is in it. Ask `parentWidget()`.
- `QTreeWidget.clear()` drops the Python side of its items first and may lay the tree out after that: a delegate reads what it hung on an item with `getattr(item, "row", None)`.
- An item that is expanded or picked asks for its icon in the state *On*, where `icons.icon(name)` is `on_accent`, white on white: give both colours, `icons.icon(name, tint, tint)`.
- A layout with a stretch keeps its share of the room when all its widgets are hidden. Put them into a widget and hide that.
- `QScrollArea.setWidget()` turns `autoFillBackground` on: turn it off after it, or the page's lights end at a grey box.
- A `border-radius` of more than half the widget's height is dropped, not cut down.
- A dialog with wrapped text takes `setMinimumWidth` and no `resize`, or its last lines are cut off.
- `insertHtml` gives the first paragraph the format of the line it is put on, not its own margins (`Chat.write` sets them after it). A paragraph's margin before a table is lost; the table's own holds.
- `clicked` and `itemClicked` come also when the click ticked the row; `itemChanged` comes before them.
- `QDialog.closeEvent` calls `reject()`: a dialog that is to stay open on Esc ignores the key, not the call.
- A `QThread` needs a reference until its thread has ended (`Job` and `notebooklm_window.run` keep one).
- `QScreen` and `Windows` ask for real pixels: a picture for the screen is made `devicePixelRatio` times as large (`icons.pixmap` does it).

# ui/ — theming and icons

Loaded when you work with files under `ui/`; the repo-wide rules are in the root `CLAUDE.md`.

- `ui/themes.py` holds **8** themes (0 Metal Blue … 7 Daylight). `_current_index` is module-level and **not persisted**, so every launch starts on **5 Arctic**, the ice-blue one. The only way to switch is the hidden keyword `@colour0`…`@colour7` typed into the Keyword box (matched in `ui/main_window.py` around line 821). There is no visible picker.
- Three surfaces, three questions, and a theme may answer them separately: `is_light()` for the frame (toolbar, sidebar, buttons), `light_page()` for the content page (tree, text views) and `light_bar()` for the window behind the tab bar. Arctic answers False / True / True — a near-white window framing a white page while wearing the dark frame. A theme may also carry its own `"chrome"` dict, which `chrome()` merges last and which beats all three; Arctic uses it for its sidebar.
- The theme QSS styles the results-tree body too, and its background is **white under Metal Blue, Arctic and Daylight but dark under the other five** — any fixed colour chosen against a white tree will fail on the dark ones.
- `ui/icons.py` embeds 25 monochrome Lucide SVGs. **Qt does not resolve SVG `currentColor` — it renders black.** Icons are tinted by painting the shape, then `QPainter.CompositionMode_SourceIn` + `fillRect(colour)`. That is why every call site passes an explicit colour.
- Which colour depends on the surface. *Themed* widgets live under `self.main_widget` and follow `themes.ink()`. *Native* surfaces — `QMenu`, `MultiFolderDialog`, anything parented straight to the `QMainWindow` — are light Windows surfaces and must use the fixed dark `icons.INK_NATIVE`.
- **A widget's own `setStyleSheet` overrides the theme QSS** applied to `main_widget`. This is why parts of the chrome stay blue in every theme.
- `HudPanel` in `ui/hud_widgets.py` is never instantiated, so all seven `"hud"` dicts in `ui/themes.py` are dead configuration.

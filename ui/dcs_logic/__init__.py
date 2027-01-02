# -*- coding: utf-8 -*-
"""Read-only logic lookup over the Toshiba DCS engineering databases.

These are the CAD databases the plant's control logic was actually designed in
-- one SQLite file per controller, ~21 of them for Unit 1 -- as opposed to the
logic-diagram PDFs indexed in the document library. The PDFs carry the same
sheets, but text extraction throws away the geometry that said which gate feeds
which, so they can answer "does this signal exist" and not "what trips it".
These files answer the second question, which is the one worth asking.

Copied verbatim from T_Designer_Lite/core so the engine stays a drop-in: the
modules import each other by relative name and read their macro tables from
this directory, so they behave the same here as they do there. Only the package
header is ours. Keeping the sources untouched means a fix upstream can be
re-copied rather than re-merged.

What was deliberately left behind: the Qt UI, the sheet renderer's symbol
geometry, the sheet simulators, and importer.py -- which is why this __init__ does not
mirror the original's. importer.py reads DEF text and PDFs and pulls in PyMuPDF
and pdfplumber to do it; nothing in a logic lookup needs either, and importing
it here would make this package fail to load wherever those are absent.
The symbol drawings (symbol_shapes.json) were copied here later, on their own,
for the logic sheet window (ui/logic_sheet.py), which draws a sheet in its own
code; nothing in this package reads them. So were, on 2027-01-02, the modules
that run an operator station by the vendor's instruction body: def_sim,
macro_def, def_root (which finds DEF/SR21E beside ui/) and block_params, all as
they are but for two imports of def_sim made relative.

Entry points, in the order a lookup normally uses them:

    project_index.find(name)            locate a signal across every controller
    cond_tree.formula(db, sheet, net)   one-line cause, e.g. "AND( a, /b )"
    cond_tree.build(...)                the full condition tree behind a signal
    cond_tree.blockers(tree, env)       of those conditions, which are unmet
    signal_graph.trace_project(...)     the graph, across sheets and controllers

Three departures from the original. Two are about not writing to the plant's data:

    - dbreader.connect() opened the file read-write. Every caller here only
      reads, and these are the design masters, so the connection now says so --
      file:...?mode=ro, the way db_query.py opens the document library. The
      other two places that opened a source DB directly, project_index.build()
      and ce_matrix, go through the same dbreader.ro_uri().
    - project_index writes its index beside whatever index_path() resolves to,
      which is ~/.tdesigner_index.db -- shared with T_Designer_Lite itself, so
      the two would evict each other and rebuild on every switch. Callers here
      pass out_path= instead; logic_query.py names it after a hash of the DCS
      folder and keeps it with the app's own files (CACHE_DIR), one index per unit.

The third is made below, not in the table it corrects: macro_pins.json takes some
unnamed inputs for outputs. A transfer push button (8242) has sixteen lamps and an
"ABN" on its left; pins 10 to 17 are marked "out", so 427 signals of Unit 1 were
read as made by a lamp instead of by the logic that lights it. A pin drawn on the
left edge of a block is an input, whatever the table says.

Everything else is left as it came, so that this copy stays a copy.
"""

from functools import lru_cache

from . import cond_tree, dbreader, project_index, sheet_render, signal_graph  # noqa: F401

__all__ = ["cond_tree", "dbreader", "project_index", "signal_graph"]

_pins_as_copied = sheet_render._macro_pins


@lru_cache(maxsize=None)
def _macro_pins() -> dict:
    table = _pins_as_copied()
    for spec in table.values():
        box = spec.get("box") or {} if isinstance(spec, dict) else {}
        if box.get("rx"):
            for pin in (spec.get("pins") or {}).values():
                if pin.get("side") == "out" and pin.get("dx") == box.get("lx"):
                    pin["side"] = "in"
    return table


sheet_render._macro_pins = _macro_pins       # every reader of the table asks for it by this name

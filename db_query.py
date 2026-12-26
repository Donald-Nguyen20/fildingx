"""db_query.py — Helper để Claude chạy SQL query read-only trên SQLite DB.

Usage:
    python db_query.py "<db_path>" "<sql>"
"""
import json
import re
import sqlite3
import sys

# A SELECT written without a LIMIT can hand back the whole corpus: files.content
# alone holds 684 MB of extracted document text, and one row of it would fill
# any model's context on its own. The caps below are what the answer is allowed
# to carry. Truncating silently would be worse than not truncating at all --
# the fragment would be summarised as if it were the complete result -- so
# anything cut sets "truncated" and says what to do about it.
MAX_ROWS  = 200          # rows per answer
MAX_CHARS = 120_000      # total text per answer, roughly 30k tokens
MAX_CELL  = 4_000        # per cell; a chunk is ~1.2k, a files.content cell is unbounded

# The query's own closing "LIMIT 60" cuts as silently: of the 72 rows that name
# CEP A in the as-built set point list, the last ones, its motor temperatures on
# page 37, were left out, and the answer said the list does not have them. One row
# more is asked for than the query wants, only to say that there are more.
_LIMIT_RE = re.compile(r"\bLIMIT\s+(\d+)\s*;?\s*$", re.I)


def _one_more(sql: str) -> tuple:
    """(the query with one more row, the LIMIT it was written with), or
    (sql, 0) when it does not end in a plain LIMIT."""
    m = _LIMIT_RE.search(sql)
    if not m:
        return sql, 0
    n = int(m.group(1))
    return f"{sql[:m.start(1)]}{n + 1}", n


def main():
    # Document text comes out of the plant's own files, not out of this program,
    # and json.dumps is called with ensure_ascii=False. Roughly 40% of the
    # indexed chunks carry a character the Windows console codepage cannot
    # encode -- primes in dimensions, Greek letters in formulas, katakana in the
    # Toshiba manuals -- and each one would otherwise end the query with a
    # UnicodeEncodeError reported as though the database itself had failed.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    if len(sys.argv) < 3:
        print("Usage: db_query.py <db_path> <sql>")
        sys.exit(1)

    db_path = sys.argv[1]
    sql     = sys.argv[2].strip()

    # Chỉ cho phép SELECT
    if not sql.upper().lstrip().startswith("SELECT"):
        print("ERROR: Chỉ cho phép câu lệnh SELECT.")
        sys.exit(1)

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        cur  = conn.cursor()
        sql, limit = _one_more(sql)
        cur.execute(sql)
        cols = [d[0] for d in (cur.description or [])]

        # One row past the cap, so the answer can report that more exist
        # without reading them -- the same trick ui/index_search_window.py uses.
        raw  = cur.fetchmany(MAX_ROWS + 1)
        left_out = 0 < limit < len(raw)
        if left_out:
            raw = raw[:limit]
        more = len(raw) > MAX_ROWS
        raw  = raw[:MAX_ROWS]

        rows, budget, cut_cells = [], MAX_CHARS, 0
        for row in raw:
            if budget <= 0:
                more = True
                break
            out = []
            for v in row:
                if isinstance(v, str) and len(v) > MAX_CELL:
                    v = v[:MAX_CELL] + f"\u2026 [+{len(v) - MAX_CELL} chars cut]"
                    cut_cells += 1
                out.append(v)
                budget -= len(v) if isinstance(v, str) else 8
            rows.append(out)

        payload = {"columns": cols, "rows": rows}
        if left_out:
            payload["limit"] = (f"LIMIT {limit} left rows out: what is not here may be in "
                                "them. Raise it or narrow the query before calling "
                                "something missing.")
        if more or cut_cells:
            why = []
            if more:
                why.append(f"only the first {len(rows)} row(s) are shown")
            if cut_cells:
                why.append(f"{cut_cells} long cell(s) were cut at {MAX_CELL} chars")
            payload["truncated"] = True
            payload["note"] = ("; ".join(why) +
                               ". Narrow the query -- add WHERE, COUNT(*), "
                               "substr() or LIMIT -- rather than treating this "
                               "as the complete result.")
        print(json.dumps(payload, ensure_ascii=False))
        conn.close()
    except Exception as e:
        print(f"ERROR: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()

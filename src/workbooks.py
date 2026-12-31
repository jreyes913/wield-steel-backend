"""Building Excel files. No database access: the routes pass in what to write.

Every value a person typed is written with write_string, so text starting with "=" stays
text. The two options below stop the library guessing otherwise anywhere else.
"""

from __future__ import annotations

import io
import re
import unicodedata
import zipfile

import xlsxwriter

CELL_LIMIT = 32_767


def clean(value) -> str:
    """Text Excel will take: no unpaired surrogates, no longer than a cell holds."""
    return str(value).encode("utf-8", "ignore").decode("utf-8")[:CELL_LIMIT]


def new_workbook(buffer: io.BytesIO) -> xlsxwriter.Workbook:
    return xlsxwriter.Workbook(buffer, {
        "in_memory": True, "strings_to_formulas": False, "strings_to_urls": False,
    })


def safe_name(text: str, limit: int = 80) -> str:
    """Usable as a file name on Windows and Mac."""
    text = unicodedata.normalize("NFC", clean(text))
    text = "".join(" " if unicodedata.category(c).startswith("C") or c in '\\/:*?"<>|' else c for c in text)
    return " ".join(text.split())[:limit].strip(" .") or "Workbook"


def unique(name: str, used: set[str], limit: int | None = None) -> str:
    """The name, or the name with (2), (3)… Case is ignored, as Windows and Excel ignore it."""
    found, n = name, 1
    while found.lower() in used:
        n += 1
        suffix = f" ({n})"
        found = (name[:limit - len(suffix)] if limit else name) + suffix
    used.add(found.lower())
    return found


def sheet_name(text: str, used: set[str]) -> str:
    """31 characters, none of []:*?/\\, not starting or ending with an apostrophe."""
    name = " ".join(re.sub(r"[\[\]:*?/\\\x00-\x1f]", " ", clean(text)).split())[:31].strip("' ")
    if not name or name.lower() == "history":  # Excel reserves it
        name = "Day"
    return unique(name, used, 31)


def zipped(files: list[tuple[str, bytes]]) -> bytes:
    """Workbooks are compressed already, so they are only stored."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name, data in files:
            archive.writestr(name, data)
    return buffer.getvalue()


# ---------- Program workbook ----------

_WIDTHS = (5, 26, 6, 5, 11, 10, 9, 12, 22)
_ROW_HEIGHT = 24       # room to write in by hand
_PAGE_HEIGHT = 690     # points of rows below the headings on one printed page, with room to spare
_LETTER, _A4 = 1, 9


def _block_letters(sets: list[dict]) -> dict[int, str]:
    """Set id -> the letter the app gives its block: sets with the same exercises share one."""
    letters: dict[tuple, str] = {}
    out = {}
    for s in sets:
        key = tuple(sorted(x["exercise_id"] for x in s["exercises"]))
        if key not in letters:
            n, label = len(letters) + 1, ""
            while n:
                n, rest = divmod(n - 1, 26)
                label = chr(65 + rest) + label
            letters[key] = label
        out[s["id"]] = letters[key]
    return out


def program_workbook(athlete: str, program: str, unit: str, days: list[dict]) -> bytes:
    """One sheet per day, laid out to print. days: [{name, sets: [{id, position, exercises:
    [{exercise_id, name, reps, rir, weight, note, missing}]}]}]."""
    buffer = io.BytesIO()
    book = new_workbook(buffer)
    title = book.add_format({"bold": True, "font_size": 13})
    heading = book.add_format({"bold": True, "border": 1, "text_wrap": True, "valign": "vcenter",
                               "bg_color": "#D9D9D9"})
    formats: dict = {}

    def cell_format(first, last, column, shaded=False):
        """Thin lines inside a set, a heavier one around it."""
        key = (first, last, column == 0, column == len(_WIDTHS) - 1, shaded)
        if key not in formats:
            spec = {"border": 1, "valign": "vcenter", "text_wrap": True,
                    "top": 2 if first else 1, "bottom": 2 if last else 1,
                    "left": 2 if column == 0 else 1, "right": 2 if column == len(_WIDTHS) - 1 else 1}
            if shaded:
                spec["bg_color"] = "#FFE699"
            formats[key] = book.add_format(spec)
        return formats[key]

    headings = ("Set", "Exercise", "Reps", "RIR", f"Target ({unit})", "Done reps", "Done RIR",
                f"Done weight ({unit})", "Note")
    used: set[str] = set()
    for day in days:
        sheet = book.add_worksheet(sheet_name(day["name"], used))
        for column, width in enumerate(_WIDTHS):
            sheet.set_column(column, column, width)
        sheet.write_string(0, 0, clean(f"{athlete} · {program} · {day['name']}"), title)
        for column, text in enumerate(headings):
            sheet.write_string(2, column, text, heading)
        sheet.set_row(2, 30)

        letters = _block_letters(day["sets"])
        row, height, breaks = 3, 0, []
        for s in day["sets"]:
            count = max(len(s["exercises"]), 1)
            if height and height + count * _ROW_HEIGHT > _PAGE_HEIGHT:
                breaks.append(row)  # before the set, so a set is never split
                height = 0
            for i, x in enumerate(s["exercises"]):
                first, last = i == 0, i == count - 1
                sheet.set_row(row, _ROW_HEIGHT)
                name = f"{letters[s['id']]}{i + 1} {x['name']}" if count > 1 else x["name"]
                values = (None, name, x["reps"], x["rir"], x["weight"], None, None, None, x["note"])
                for column, value in enumerate(values):
                    style = cell_format(first, last, column, x["missing"] and column in (4, 8))
                    if column == 0:
                        continue
                    if value is None:
                        sheet.write_blank(row, column, None, style)
                    elif isinstance(value, str):
                        sheet.write_string(row, column, clean(value), style)
                    else:
                        sheet.write_number(row, column, value, style)
                row += 1
                height += _ROW_HEIGHT
            if s["exercises"]:
                top = row - count
                style = cell_format(True, True, 0)
                if count > 1:
                    sheet.merge_range(top, 0, row - 1, 0, "", style)
                sheet.write_number(top, 0, s["position"], style)

        sheet.repeat_rows(0, 2)
        sheet.print_area(0, 0, max(row - 1, 2), len(_WIDTHS) - 1)
        sheet.set_paper(_LETTER if unit == "lb" else _A4)
        sheet.set_margins(left=0.3, right=0.3, top=0.5, bottom=0.5)
        sheet.center_horizontally()
        # A fixed scale, not "fit to page": fitting makes Excel ignore the page breaks.
        sheet.set_print_scale(88)
        sheet.set_h_pagebreaks(breaks)
    book.close()
    return buffer.getvalue()


# ---------- Training data workbook ----------

# The tables and their columns are a contract: coaches' formulas and pivot tables name them.
# Add a column only at the end; never rename, reorder or remove one.
TABLES = {
    "Athletes": ("tblAthletes", (
        "athlete_id", "athlete_name", "first_name", "last_name", "date_of_birth", "gender",
        "height_cm", "height_in", "archived")),
    "Sessions": ("tblSessions", (
        "session_id", "athlete_id", "athlete_name", "session_date", "program_name", "program_day_name",
        "body_weight_kg", "body_weight_lb", "performed_entries")),
    "Sets": ("tblSets", (
        "entry_id", "set_id", "session_id", "athlete_id", "athlete_name", "session_date", "set_number",
        "exercise_order", "exercise_id", "exercise_name", "muscle_group", "program_name",
        "program_day_name", "reps", "rir", "weight_kg", "weight_lb", "target_reps", "target_rir",
        "target_weight_kg", "target_weight_lb")),
    "Body weight": ("tblBodyWeight", (
        "session_id", "athlete_id", "athlete_name", "session_date", "body_weight_kg", "body_weight_lb")),
}
_DATES = {"date_of_birth", "session_date"}
_WIDE = {"athlete_name", "exercise_name", "program_name", "program_day_name", "muscle_group"}


def data_workbook(about: list[tuple[str, str]], data: dict[str, list[dict]]) -> bytes:
    """A "Read me" sheet of (label, text), then one named table per sheet of TABLES.

    data holds a list of rows, keyed by column, for each sheet. None leaves a cell empty.
    """
    buffer = io.BytesIO()
    book = new_workbook(buffer)
    bold = book.add_format({"bold": True})
    day = book.add_format({"num_format": "yyyy-mm-dd"})
    wrap = book.add_format({"text_wrap": True, "valign": "top"})

    notes = book.add_worksheet("Read me")
    notes.set_column(0, 0, 22, wrap)
    notes.set_column(1, 1, 90, wrap)
    for row, (label, text) in enumerate(about):
        notes.write_string(row, 0, clean(label), bold)
        notes.write_string(row, 1, clean(text), wrap)

    for title, (name, columns) in TABLES.items():
        sheet = book.add_worksheet(title)
        rows = data[title]
        for column, header in enumerate(columns):
            sheet.set_column(column, column, 24 if header in _WIDE else max(len(header) + 4, 12))
        # A table needs a row under its headings, even an empty one.
        sheet.add_table(0, 0, max(len(rows), 1), len(columns) - 1,
                        {"name": name, "columns": [{"header": c} for c in columns]})
        sheet.freeze_panes(1, 0)
        for r, values in enumerate(rows, 1):
            for c, column in enumerate(columns):
                value = values[column]
                if value is None:
                    continue
                if isinstance(value, bool):
                    sheet.write_boolean(r, c, value)
                elif isinstance(value, str):
                    sheet.write_string(r, c, clean(value))
                elif column in _DATES:
                    sheet.write_datetime(r, c, value, day)
                else:
                    sheet.write_number(r, c, value)
    book.close()
    return buffer.getvalue()

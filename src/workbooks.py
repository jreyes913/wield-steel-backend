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

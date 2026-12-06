"""Spreadsheet tables for the Roster editor's export and import: one table per sheet, a CSV zip for the same tables,
the typed cells, the CSV injection guard and the refusals. The roster's own tables are book.py; this module knows
nothing of the game. Standard library only (AGENTS rule 8).

- Writing: an .xlsx workbook (xlsx.py) or a CSV zip (UTF-8 with BOM, one .csv per table).
- Reading: an .xlsx or a CSV zip. CSV sniffs the separator (`,` `;` tab) and the encoding (UTF-8 with or without BOM,
  then cp1250, then cp1252: a Slovak Excel saves `;` in cp1250).
- Every size or shape limit is here: 5 MB a file, 20 MB a member, 12k rows, 300 columns, 256 characters a cell.
- Text that starts with = + - @ (or a tab or CR) is written with a leading apostrophe; import takes it off again.
  A cell that still starts with = or @ after that is a formula and is refused.
"""
import csv
import datetime
import io
import math
import re
import zipfile

from . import xlsx as X

FORMAT = 1
MAX_CSV_MEMBER = 20 * 1024 * 1024
MAX_CSV_TOTAL = 60 * 1024 * 1024        # all members together, unpacked
MAX_CSV_MEMBERS = 100
# '1,000' or '2.500' as a whole number: a thousands separator in one locale, a decimal one in another. Refused,
# not guessed (as_int only: a decimal column reads the comma as the decimal one, as a Slovak Excel writes it).
THOUSANDS = re.compile(r'-?[1-9]\d{0,2}([.,]\d{3})+')
SPACES = (' ', '\u00a0', '\u202f')      # a space, a no-break space, a narrow no-break space (Slovak thousands)
DATE_DAYS = (1, 2958465)                # Excel's day numbers for 1900-01-01 .. 9999-12-31
# a dotted date is day first in every language that writes one (a Slovak or German Excel saves CSV dates so)
DOTTED = re.compile(r'(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})')
GUARD = ('=', '+', '-', '@', '\t', '\r')
EXCEL_EPOCH = datetime.date(1899, 12, 30)
ENCODINGS = ('utf-8-sig', 'cp1250', 'cp1252')
SEPARATORS = (',', ';', '\t')


class SheetError(ValueError):
    """A file or cell that is refused: the message names the sheet, row or column in words."""


class Table:
    """One sheet: `headers` (the column names, in order) and `rows` (lists, a blank cell None)."""

    def __init__(self, name, headers, rows=None):
        self.name, self.headers, self.rows = name, list(headers), [list(r) for r in (rows or [])]

    def as_rows(self):
        return [list(self.headers)] + self.rows


# --- the injection guard --------------------------------------------------------------------------------------
def guard(value):
    """A text cell that starts with a formula sign gets a leading apostrophe (spreadsheets then show it as text)."""
    if isinstance(value, str) and value[:1] in GUARD:
        return "'" + value
    return value


def unguard(value):
    """Takes the apostrophe off a guarded text cell; a cell still starting with = or @ is refused (a formula)."""
    if not isinstance(value, str):
        return value
    text = value
    if len(text) > 1 and text[0] == "'" and text[1] in GUARD:
        text = text[1:]
    if text[:1] in ('=', '@'):
        raise SheetError('a formula is not allowed: paste it as values and try again')
    return text


# --- writing -------------------------------------------------------------------------------------------------
def _guarded_rows(table):
    return [[guard(v) for v in row] for row in table.as_rows()]


def to_xlsx(tables):
    """The .xlsx bytes of `tables` (a list of Table)."""
    return X.write(io.BytesIO(), [(t.name, _guarded_rows(t)) for t in tables])


def to_csv_zip(tables):
    """The CSV zip bytes of `tables`: one UTF-8 (with BOM) .csv per table, the table's name as the file name."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for t in tables:
            text = io.StringIO()
            w = csv.writer(text, delimiter=',', lineterminator='\r\n')
            for row in _guarded_rows(t):
                w.writerow(['' if v is None else v for v in row])
            z.writestr(f'{t.name}.csv', '﻿' + text.getvalue())
    return buf.getvalue()


# --- reading -------------------------------------------------------------------------------------------------
def check_shape(name, rows):
    if len(rows) > 12000:
        raise SheetError(f'the sheet {name} has more than 12000 rows')
    for r, row in enumerate(rows, start=1):
        if len(row) > 300:
            raise SheetError(f'the sheet {name}, row {r}, has more than 300 columns')
        for c, v in enumerate(row, start=1):
            if isinstance(v, str) and len(v) > 256:
                raise SheetError(f'the sheet {name}, row {r}, column {c}, is longer than 256 characters')


def decode(blob):
    for enc in ENCODINGS:
        try:
            return blob.decode(enc)
        except UnicodeDecodeError:
            continue
    raise SheetError('the CSV text is not UTF-8, cp1250 or cp1252')


def sniff_separator(text):
    """`,` `;` or tab: the one that splits the first non-empty line into the most fields (ties: the order above)."""
    first = next((line for line in text.splitlines() if line.strip()), '')
    best, count = ',', 0
    for sep in SEPARATORS:
        n = len(next(csv.reader([first], delimiter=sep), []))
        if n > count:
            best, count = sep, n
    return best


def parse_csv(blob, name='sheet'):
    """A CSV's rows (lists of str, blank cells None). Refuses text beyond the limits."""
    if len(blob) > MAX_CSV_MEMBER:
        raise SheetError(f'the table {name} is bigger than 20 MB')
    text = decode(blob)
    if text.startswith('﻿'):
        text = text[1:]
    sep = sniff_separator(text)
    rows = []
    try:
        for row in csv.reader(io.StringIO(text), delimiter=sep):
            rows.append([v if v != '' else None for v in row])
    except csv.Error as err:     # a cell over csv's own field limit (128 KB), a NUL byte
        raise SheetError(f'the table {name} cannot be read as CSV ({err})') from None
    while rows and not any(v is not None for v in rows[-1]):
        rows.pop()
    check_shape(name, rows)
    return rows


def read_csv_zip(data):
    """{table name: rows} of a CSV zip (bytes). Member names: the table name plus .csv; folders are ignored."""
    if len(data) > 5 * 1024 * 1024:
        raise SheetError('the file is bigger than 5 MB')
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise SheetError('this is not a CSV zip or an .xlsx workbook') from None
    out, total = {}, 0
    with z:
        if len(z.infolist()) > MAX_CSV_MEMBERS:
            raise SheetError(f'the CSV zip has more than {MAX_CSV_MEMBERS} files')
        for info in z.infolist():
            if info.is_dir() or not info.filename.lower().endswith('.csv'):
                continue
            with z.open(info) as f:
                blob = f.read(MAX_CSV_MEMBER + 1)
            total += len(blob)
            if total > MAX_CSV_TOTAL:
                raise SheetError('the CSV zip unpacks to more than 60 MB')
            name = info.filename.rsplit('/', 1)[-1][:-4]
            out[name] = parse_csv(blob, name)
    if not out:
        raise SheetError('the CSV zip has no .csv table')
    return out


def read_book(data):
    """{sheet name: rows} of an .xlsx or a CSV zip (bytes). Refuses anything else."""
    if X.is_xlsx(data):
        try:
            books = X.read(data)
        except X.XlsxError as err:
            raise SheetError(str(err)) from None
        for name, rows in books.items():
            check_shape(name, rows)
        return books
    return read_csv_zip(data)


# --- typed cells ------------------------------------------------------------------------------------------------
def as_int(value):
    """An int from a cell (84, 84.0, ' 84 '); None when blank; raises SheetError otherwise."""
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        raise SheetError(f'{value!r} is not a whole number')
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    text = _plain(value)
    if THOUSANDS.fullmatch(text):
        raise SheetError(f'{value!r} is not clear: write the whole number without a thousands separator')
    try:
        f = float(text.replace(',', '.')) if text else None
    except ValueError:
        f = None
    if f is None or not f.is_integer():
        raise SheetError(f'{value!r} is not a whole number')
    return int(f)


def as_float(value):
    """A number from a cell: '1,5' and '1.5' alike; None when blank."""
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        raise SheetError(f'{value!r} is not a number')
    if isinstance(value, (int, float)):
        f = float(value)
    else:
        text = _plain(value)
        if ',' in text and '.' not in text:     # a decimal comma: the number columns (cap hit in $M) never hold 1000s
            text = text.replace(',', '.')
        try:
            f = float(text)
        except ValueError:
            raise SheetError(f'{value!r} is not a number') from None
    if not math.isfinite(f):
        raise SheetError(f'{value!r} is not a number')
    return f


def _plain(value):
    """A cell's text without spaces of any kind (the thousands spaces of some locales)."""
    text = str(value).strip()
    for space in SPACES:
        text = text.replace(space, '')
    return text


def as_date(value):
    """A date from a cell: YYYY-MM-DD text, a dotted day-first date (13. 1. 1997), or an Excel date number (1899 day
    count). None when blank. Slashed dates are refused: 1/2/1997 is January or February by language."""
    if value is None or value == '':
        return None
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not (math.isfinite(value) and DATE_DAYS[0] <= value <= DATE_DAYS[1]):
            raise SheetError(f'{value!r} is not a date (write it as YYYY-MM-DD)')
        return EXCEL_EPOCH + datetime.timedelta(days=int(value))
    text = str(value).strip()
    dotted = DOTTED.fullmatch(text)
    try:
        if dotted:
            return datetime.date(int(dotted.group(3)), int(dotted.group(2)), int(dotted.group(1)))
        return datetime.date.fromisoformat(text)
    except ValueError:
        raise SheetError(f'{value!r} is not a date (write it as YYYY-MM-DD)') from None


def match_headers(found, expected):
    """Column index per expected key. `expected` {key: (label, field id)}; a header matches the label or the field id,
    ignoring case and spaces. Returns ({key: column}, [unknown header names])."""
    def norm(s):
        return ''.join(str(s or '').lower().split())
    by_name = {}
    for key, (label, field) in expected.items():
        by_name[norm(label)] = key
        by_name[norm(field)] = key
    cols, unknown = {}, []
    for c, h in enumerate(found):
        if h is None or str(h).strip() == '':
            continue
        key = by_name.get(norm(h))
        if key is None:
            unknown.append(str(h))
        elif key in cols:
            raise SheetError(f'the column {h!r} is there twice')
        else:
            cols[key] = c
    return cols, unknown

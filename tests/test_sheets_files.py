"""legacy_roster.sheets: the stdlib workbook reader and writer (xlsx.py) and the tables, limits, guard and CSV zip
(files.py). Made-up cells only; hostile files are built here."""
import datetime
import io
import shutil
import subprocess
import zipfile

import pytest

from legacy_roster.sheets import files as S
from legacy_roster.sheets import xlsx as X


def zip_of(parts):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, text)
    return buf.getvalue()


def minimal(sheet_xml, sheet_path='xl/worksheets/sheet1.xml', extra=None):
    parts = {
        '[Content_Types].xml': '<Types/>',
        'xl/workbook.xml': ('<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                            '<sheets><sheet name="Players" sheetId="1" r:id="rId1"/></sheets></workbook>'),
        'xl/_rels/workbook.xml.rels': ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
                                       'relationships"><Relationship Id="rId1" Type="x/worksheet" Target="'
                                       + sheet_path.replace('xl/', '') + '"/></Relationships>'),
        sheet_path: sheet_xml,
    }
    parts.update(extra or {})
    return zip_of(parts)


def sheet(rows_xml):
    return ('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            + rows_xml + '</sheetData></worksheet>')


def test_round_trip_keeps_types_and_text(tmp_path):
    rows = [
        ['game_id', 'Name', 'OVR', 'Captain', 'Cap hit', 'Note'],
        [101, 'Ana Čermáková & Co', 84, True, 1.5, 'line one\nline two'],
        [102, '=SUM(A1:A2)', -3, False, None, ' spaced '],
        [None, '', 0, None, 2.25, '<tag>"quoted" \'x\''],
    ]
    path = tmp_path / 'book.xlsx'
    X.write(str(path), [('Players', rows), ('About', [['format', 1]])])
    back = X.read(path.read_bytes())
    assert list(back) == ['Players', 'About']
    got = back['Players']
    assert got[0] == rows[0]
    assert got[1] == rows[1]
    assert got[2][1] == '=SUM(A1:A2)' and got[2][2] == -3 and got[2][3] is False
    assert got[3][0] is None and got[3][1] is None and got[3][5] == '<tag>"quoted" \'x\''
    assert back['About'] == [['format', 1]]


def test_sheet_names_are_cut_and_made_unique():
    data = X.write(io.BytesIO(), [('A very long sheet name that goes past the limit', [[1]]), ('a/b', [[2]]),
                                  ('A/B', [[3]])])
    names = list(X.read(data))
    assert len(set(n.lower() for n in names)) == 3 and all(len(n) <= 31 for n in names)


def test_doctype_and_entities_are_refused():
    body = sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>x</t></is></c></row>')
    bad = '<?xml version="1.0"?><!DOCTYPE worksheet [<!ENTITY e "boom">]>' + body
    with pytest.raises(X.XlsxError, match='DOCTYPE'):
        X.read(minimal(bad))
    with pytest.raises(X.XlsxError, match='ENTITY'):
        X.read(minimal(body.replace('<sheetData>', '<!-- --><sheetData>') + '<!ENTITY x "y">'))


def test_formula_cells_are_refused_with_their_cell_named():
    xml = sheet('<row r="2"><c r="C2"><f>1+1</f><v>2</v></c></row>')
    with pytest.raises(X.XlsxError, match='C2'):
        X.read(minimal(xml))


def test_size_caps(monkeypatch):
    monkeypatch.setattr(X, 'MAX_FILE', 100)
    with pytest.raises(X.XlsxError, match='5 MB'):
        X.read(b'0' * 200)
    monkeypatch.setattr(X, 'MAX_FILE', 5 * 1024 * 1024)
    monkeypatch.setattr(X, 'MAX_PART', 50)
    big = sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>' + 'x' * 200 + '</t></is></c></row>')
    with pytest.raises(X.XlsxError, match='20 MB'):
        X.read(minimal(big))


def test_non_finite_numbers_stay_text_and_the_zip_total_is_capped(monkeypatch):
    """1.02 review: NaN and infinity came back as floats; parts were capped one by one but not together."""
    rows = X.read(minimal(sheet('<row r="1"><c r="A1"><v>NaN</v></c><c r="B1"><v>inf</v></c>'
                                '<c r="C1"><v>2.5</v></c></row>')))
    assert rows['Players'] == [['NaN', 'inf', 2.5]]
    monkeypatch.setattr(X, 'MAX_TOTAL', 300)
    with pytest.raises(X.XlsxError, match='unpacks to more than'):
        X.read(minimal(sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>' + 'x' * 200 + '</t></is></c></row>')))
    monkeypatch.setattr(X, 'MAX_TOTAL', 60 * 1024 * 1024)
    monkeypatch.setattr(X, 'MAX_PARTS', 3)
    with pytest.raises(X.XlsxError, match='more than 3 parts'):
        X.read(minimal(sheet('')))


def test_cell_and_row_caps(monkeypatch):
    long_text = sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>' + 'x' * 300 + '</t></is></c></row>')
    with pytest.raises(X.XlsxError, match='256'):
        X.read(minimal(long_text))
    monkeypatch.setattr(X, 'MAX_ROWS', 2)
    rows = ''.join(f'<row r="{r}"><c r="A{r}"><v>{r}</v></c></row>' for r in range(1, 4))
    with pytest.raises(X.XlsxError, match='rows'):
        X.read(minimal(sheet(rows)))


def test_not_a_workbook_is_refused():
    with pytest.raises(X.XlsxError):
        X.read(b'not a zip at all')
    assert X.is_xlsx(b'not a zip') is False


def test_sheet_is_found_through_the_workbook_rels_not_by_its_file_name():
    xml = sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>hello</t></is></c></row>')
    data = minimal(xml, sheet_path='xl/worksheets/sheet7.xml')
    assert X.read(data)['Players'] == [['hello']]


def test_shared_strings_rich_text_and_booleans():
    shared = ('<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<si><t>plain</t></si><si><r><t>Ri</t></r><r><t>ch</t></r></si></sst>')
    rows = ('<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>'
            '<c r="C1" t="b"><v>1</v></c><c r="D1" t="n"><v>2.5</v></c></row>')
    data = minimal(sheet(rows), extra={'xl/sharedStrings.xml': shared})
    assert X.read(data)['Players'] == [['plain', 'Rich', True, 2.5]]


def test_writer_only_writes_inline_strings_and_no_formulas():
    data = X.write(io.BytesIO(), [('Players', [['=1+1', '+5', '-2', '@x']])])
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        body = z.read('xl/worksheets/sheet1.xml').decode('utf-8')
    assert '<f>' not in body and 'inlineStr' in body


def test_control_characters_are_dropped():
    data = X.write(io.BytesIO(), [('Players', [['a\x01b']])])
    assert X.read(data)['Players'] == [['ab']]


@pytest.mark.skipif(shutil.which('soffice') is None, reason='LibreOffice (soffice) is not on PATH')
def test_a_libreoffice_resaved_book_reads(tmp_path):
    src = tmp_path / 'in.xlsx'
    X.write(str(src), [('Players', [['game_id', 'OVR'], [7, 80]])])
    out = tmp_path / 'out'
    out.mkdir()
    subprocess.run(['soffice', '--headless', '--convert-to', 'xlsx', '--outdir', str(out), str(src)], check=True,
                   timeout=120)
    back = X.read((out / 'in.xlsx').read_bytes())
    assert back['Players'][1] == [7, 80]


@pytest.mark.skip(reason='needs an Excel-saved fixture: the owner opens and saves one export once (plan C tests)')
def test_an_excel_saved_book_reads():
    pass


@pytest.mark.skip(reason='needs a Google Sheets fixture: one export saved from Sheets (plan C tests)')
def test_a_google_sheets_book_reads():
    pass


# --- files.py ----------------------------------------------------------------------------------------------------


def table(name='Players', rows=None):
    return S.Table(name, ['game_id', 'Last name', 'OVR'], rows or [[1, 'Novák', 80], [2, '=cmd', None]])


def test_csv_zip_round_trip_with_bom_and_utf8():
    data = S.to_csv_zip([table()])
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        raw = z.read('Players.csv')
    assert raw.startswith(b'\xef\xbb\xbf')
    back = S.read_csv_zip(data)
    assert back['Players'][0] == ['game_id', 'Last name', 'OVR']
    assert back['Players'][1] == ['1', 'Novák', '80']
    assert back['Players'][2] == ['2', "'=cmd", None]


def test_numbers_that_are_not_clear_or_not_finite_are_refused():
    """1.02 review: '1,000' read as 1 (a thousands comma taken for a decimal one); NaN and infinity passed."""
    for bad in ('1,000', '2,500', '12,345,678', '1.000'):
        with pytest.raises(S.SheetError, match='not clear'):
            S.as_int(bad)
    assert S.as_float('1,125') == 1.125 and S.as_float('2,500') == 2.5      # a Slovak Excel's CSV: cap hit in $M
    with pytest.raises(S.SheetError, match='not a number'):
        S.as_float('1,000,000')
    for bad in ('nan', 'inf', '-Infinity', float('nan'), float('inf')):
        with pytest.raises(S.SheetError):
            S.as_float(bad)
        with pytest.raises(S.SheetError):
            S.as_int(bad)
    for bad in (float('inf'), float('nan'), 1e300, -5, 0):
        with pytest.raises(S.SheetError, match='not a date'):
            S.as_date(bad)
    # still read: decimal commas and dots, a leading zero, a dot with three decimals, spaced thousands
    assert S.as_float('1,5') == 1.5 and S.as_float('0,925') == 0.925 and S.as_float('1.125') == 1.125
    assert S.as_int('1 000') == 1000 and S.as_int('1\u00a0000') == 1000 and S.as_float('8\u202f700\u202f000') == 8.7e6
    assert S.as_int('84,0') == 84 and S.as_int('-3') == -3


def test_csv_zip_totals_and_csv_field_size_are_refused_as_sheet_errors(monkeypatch):
    """1.02 review: each member was capped but not the whole zip; a cell over csv's field limit raised csv.Error."""
    big = 'a,b\n' + 'x' * 200_000 + ',1\n'
    with pytest.raises(S.SheetError, match='cannot be read as CSV'):
        S.parse_csv(big.encode('utf-8'), 'Players')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for i in range(3):
            z.writestr(f't{i}.csv', 'a,b\n' + '1,2\n' * 50)
    monkeypatch.setattr(S, 'MAX_CSV_TOTAL', 500)
    with pytest.raises(S.SheetError, match='unpacks to more than'):
        S.read_csv_zip(buf.getvalue())
    monkeypatch.setattr(S, 'MAX_CSV_TOTAL', 60 * 1024 * 1024)
    monkeypatch.setattr(S, 'MAX_CSV_MEMBERS', 2)
    with pytest.raises(S.SheetError, match='more than 2 files'):
        S.read_csv_zip(buf.getvalue())


def test_injection_guard_is_written_and_taken_off():
    assert S.guard('=1+1') == "'=1+1" and S.guard('-Smith') == "'-Smith" and S.guard('Smith') == 'Smith'
    assert S.unguard("'-Smith") == '-Smith'
    assert S.unguard('-3') == '-3'                      # a negative number is not a formula
    assert S.unguard("'-cmd") == '-cmd'
    with pytest.raises(S.SheetError, match='formula'):
        S.unguard('=SUM(A1:A2)')
    with pytest.raises(S.SheetError, match='formula'):
        S.unguard('@cmd')


def test_separator_is_sniffed_semicolon_tab_and_comma():
    assert S.sniff_separator('a;b;c\n1;2;3') == ';'
    assert S.sniff_separator('a\tb\tc') == '\t'
    assert S.sniff_separator('a,b,c') == ','
    assert S.sniff_separator('a,b;c;d;e') == ';'      # the most fields wins


def test_slovak_excel_csv_in_cp1250_with_semicolons_imports():
    text = 'game_id;Priezvisko;Číslo\n7;Čermák;"12,5"\n'
    rows = S.parse_csv(text.encode('cp1250'))
    assert rows == [['game_id', 'Priezvisko', 'Číslo'], ['7', 'Čermák', '12,5']]


def test_utf8_without_bom_and_cp1252_both_read():
    assert S.parse_csv('a,b\nöl,ü\n'.encode('utf-8'))[1] == ['öl', 'ü']
    # cp1250 is tried before cp1252 (plan X order) and decodes almost any byte, so a cp1252 file only reads right
    # where the two code pages agree: this one (é, ü are the same bytes in both)
    assert S.parse_csv('a,b\ncafé,ü\n'.encode('cp1252'))[1] == ['café', 'ü']


def test_blank_cells_and_trailing_blank_rows():
    rows = S.parse_csv(b'a,b,c\n1,,3\n,,\n,,\n')
    assert rows == [['a', 'b', 'c'], ['1', None, '3']]


def test_xlsx_and_csv_zip_both_come_through_read_book(tmp_path):
    t = table()
    assert S.read_book(S.to_csv_zip([t]))['Players'][1][1] == 'Novák'
    assert S.read_book(S.to_xlsx([t]))['Players'][1] == [1, 'Novák', 80]


def test_typed_cells():
    assert S.as_int('84') == 84 and S.as_int(84.0) == 84 and S.as_int(' 7 ') == 7 and S.as_int(None) is None
    with pytest.raises(S.SheetError):
        S.as_int('84.5')
    with pytest.raises(S.SheetError):
        S.as_int(True)
    assert S.as_float('1,5') == 1.5 and S.as_float('1.5') == 1.5 and S.as_float(2) == 2.0
    assert S.as_date('1997-01-13') == datetime.date(1997, 1, 13)
    assert S.as_date(35796) == datetime.date(1998, 1, 1)  # Excel's day count (1998-01-01)
    # a Slovak Excel's CSV writes dates day first with dots; slashes stay refused (month or day first by language)
    assert S.as_date('13.1.1997') == S.as_date('13. 1. 1997') == datetime.date(1997, 1, 13)
    for bad in ('1/2/1997', '31. 2. 1997', '13.1.97'):
        with pytest.raises(S.SheetError):
            S.as_date(bad)


def test_header_match_by_label_or_field_id_ignoring_case_and_spaces():
    expected = {'ovr': ('OVR', 'skill_overall'), 'speed': ('Speed', 'c_speed')}
    cols, unknown = S.match_headers(['ovr', ' c_speed ', 'Colour'], expected)
    assert cols == {'ovr': 0, 'speed': 1} and unknown == ['Colour']
    with pytest.raises(S.SheetError, match='twice'):
        S.match_headers(['OVR', 'skill_overall'], expected)


def test_size_and_shape_limits(monkeypatch):
    with pytest.raises(S.SheetError, match='12000'):
        S.check_shape('Players', [[1]] * 12001)
    with pytest.raises(S.SheetError, match='256'):
        S.check_shape('Players', [['x' * 257]])
    with pytest.raises(S.SheetError, match='300'):
        S.check_shape('Players', [[1] * 301])
    monkeypatch.setattr(S, 'MAX_CSV_MEMBER', 10)
    with pytest.raises(S.SheetError, match='20 MB'):
        S.parse_csv(b'a,b\n' + b'1,2\n' * 10)


def test_a_file_that_is_neither_refused():
    with pytest.raises(S.SheetError):
        S.read_book(b'plain text, not a zip')
    empty = io.BytesIO()
    with zipfile.ZipFile(empty, 'w') as z:
        z.writestr('readme.txt', 'nothing')
    with pytest.raises(S.SheetError, match='no .csv'):
        S.read_csv_zip(empty.getvalue())

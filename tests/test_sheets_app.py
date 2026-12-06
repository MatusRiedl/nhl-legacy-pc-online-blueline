"""The Roster editor's spreadsheet buttons (app/sheets.py) with a pretend window: export, the import's preview, Apply,
Take back, and what refuses an import. Needs the base roster (conftest.py); nothing is written outside the test's folder."""
import json
import os

from legacy_roster import savedata

import pytest

from legacy_roster import edits, layout as L, lines as LN
from legacy_roster.sheets import book as B, files as F

from .test_app import app, idle, read_roster, wait  # noqa: F401  (app is the fixture)


@pytest.fixture
def sheets(app):  # noqa: F811
    from legacy_roster.app.lines import LinesController
    from legacy_roster.app.sheets import SheetsController
    from legacy_roster.app.strategy import StrategyController
    host, upd, ed, _uni, sd = app
    ln, st = LinesController(host, ed), StrategyController(host, ed)
    sh = SheetsController(host, ed)
    read_roster(ed, upd)
    return host, upd, ed, sh, ln, st


def exported(ed):
    return {t.name: t for t in B.export_tables(ed.snap, ed.teams, 'test')}      # as the Export button makes it


def put(tables, sheet, key, header, value):
    t = tables[sheet]
    row = next(r for r in t.rows if r[0] == key)
    row[t.headers.index(header)] = value


def oilers(ed):
    edm = L.API_TO_SLOT['EDM']
    return edm, [p for p in ed.snap.by_who.values() if p.clubs and p.clubs[0] == edm and p.pos != 'G']


def read_in(sh, ed, tables, name='changes.xlsx'):
    sh.import_bytes(F.to_xlsx(list(tables.values())), name)
    wait(lambda: sh.preview is not None or sh.report is not None)
    idle(ed)
    s = sh.snapshot()
    json.dumps(s)
    return s


def test_an_export_is_written_and_read_back_changes_nothing(sheets, tmp_path):
    host, _upd, ed, sh, _ln, _st = sheets
    s = sh.snapshot()
    assert s['export']['enabled'] and s['import']['enabled'] and not s['take_back']['enabled']
    host.pick = str(tmp_path / 'my roster')                  # no extension typed: .xlsx
    sh.export()
    blob = (tmp_path / 'my roster.xlsx').read_bytes()
    assert blob[:2] == b'PK' and 'Exported' in ed.status[0]
    host.pick = str(tmp_path / 'my roster.zip')              # the CSV files in a zip
    sh.export()
    assert (tmp_path / 'my roster.zip').read_bytes()[:2] == b'PK'
    host.pick = str(tmp_path / 'my roster.xlsx')
    sh.import_file()
    wait(lambda: sh.preview is not None or sh.report is not None)
    idle(ed)
    p = sh.snapshot()['preview']
    assert p['summary'].startswith('Nothing changed') and not p['apply']['enabled'] and p['groups'] == []
    sh.close()
    assert sh.snapshot()['preview'] is None


def test_an_import_previews_applies_and_is_taken_back(sheets):
    host, upd, ed, sh, _ln, _st = sheets
    _edm, skaters = oilers(ed)
    one, two, three = skaters[:3]
    num = 98 if one.num != 98 else 96
    tables = exported(ed)
    put(tables, B.PLAYERS, one.pid, 'Number', num)
    put(tables, B.SKATERS, two.pid, 'Speed', max(40, two.ratings['Speed'] - 3))
    put(tables, B.SKATERS, three.pid, 'Passing', 120)                       # over the card's 99: left out, in red
    s = read_in(sh, ed, tables)
    p = s['preview']
    assert p['apply']['enabled'] and p['apply']['text'] == 'Apply 2 changes'
    groups = {g['sheet']: g for g in p['groups']}
    assert groups[B.PLAYERS]['count'] == 1 and groups[B.SKATERS]['count'] == 1
    assert groups[B.SKATERS]['refused_count'] == 1 and 'Passing' in groups[B.SKATERS]['refused'][0]['why']
    assert ed.edits == {}                                                   # nothing goes in before Apply
    sh.apply()
    idle(ed)
    assert set(ed.edits) == {one.who, two.who} and {one.who, two.who} <= ed.session
    assert edits.load() == ed.edits                                         # edits.json, as the card writes it
    assert next(q for q in ed.snap.by_who.values() if q.pid == one.pid or q.who == one.who).num == num
    s = sh.snapshot()
    assert s['preview'] is None and s['take_back']['enabled'] and 'changes.xlsx' in s['take_back']['tip']
    assert ed.snapshot()['edits_count'] == 2 and ed.snapshot()['unsaved']
    sh.take_back()
    idle(ed)
    assert ed.edits == {} and edits.load() == {} and not ({one.who, two.who} & ed.session)
    assert next(q for q in ed.snap.by_who.values() if q.who == one.who).num == one.num
    assert not sh.snapshot()['take_back']['enabled']


def test_take_back_keeps_what_was_typed_on_the_card_after_the_import(sheets):
    _host, _upd, ed, sh, _ln, _st = sheets
    _edm, skaters = oilers(ed)
    one = skaters[0]
    tables = exported(ed)
    put(tables, B.PLAYERS, one.pid, 'Number', 98 if one.num != 98 else 96)
    read_in(sh, ed, tables)
    sh.apply()
    idle(ed)
    ed.set_league('NHL')
    ed.pick_team(L.API_TO_SLOT['EDM'])
    row = next(r for r in ed.snapshot()['rows'] if r['name'] == one.name)
    ed.pick_player(row['id'])
    card = ed.snapshot()['card']
    assert ed.apply(dict(card['values'], num='77')) == 'applied'            # typed over the imported number
    idle(ed)
    sh.take_back()
    idle(ed)
    assert ed.edits[one.who]['set']['num'] == 77                            # his own typing stays
    assert 'made since stay' in str(ed.next_note or ed.status)


def test_an_import_wins_over_lines_and_strategy_not_applied(sheets):
    _host, _upd, ed, sh, ln, st = sheets
    edm, _skaters = oilers(ed)
    ed.set_league('NHL')
    ed.pick_team(edm)
    ln.open()
    ln.pick_slot('l1lw')
    ln.place(ln.slots['l2lw'])                                              # a draft on the Lines tab, not applied
    st.open()
    st.set('oz_forecheck', (st.values['oz_forecheck'] + 1) % 4)             # and one on the Strategy tab
    assert ln.touched and st.snapshot()['can_apply']
    tables = exported(ed)
    t = tables[B.LINES]
    row = next(r for r in t.rows if r[0] == edm)
    c1, c2 = t.headers.index(LN.slot_label('l1c')), t.headers.index(LN.slot_label('l2c'))
    row[c1], row[c2] = row[c2], row[c1]                                     # the first two centres change places
    s = read_in(sh, ed, tables)
    assert s['preview']['apply']['enabled'], s['preview']
    sh.apply()
    idle(ed)
    assert 'lines' in ed.teams[str(edm)] and edm not in ln.kept and not ln.touched
    assert st.values == st.base or edm not in st.kept


def test_an_import_is_refused_on_a_roster_file_while_busy_and_once_stale(sheets, tmp_path):
    _host, upd, ed, sh, _ln, _st = sheets
    _edm, skaters = oilers(ed)
    one = skaters[0]
    tables = exported(ed)
    put(tables, B.PLAYERS, one.pid, 'Number', 98 if one.num != 98 else 96)
    read_in(sh, ed, tables)
    ed.set_league('NHL')
    ed.pick_team(L.API_TO_SLOT['EDM'])
    row = next(r for r in ed.snapshot()['rows'] if r['name'] == skaters[1].name)
    ed.pick_player(row['id'])
    assert ed.apply(dict(ed.snapshot()['card']['values'], num='71')) == 'applied'   # an edit after the file was read
    idle(ed)
    sh.apply()
    s = sh.snapshot()
    assert s['preview'] is None and 'import it again' in s['report']['lines'][0]['text']
    assert one.who not in ed.edits
    sh.close()
    with ed.lock:
        ed.busy = True
        try:
            assert not sh.snapshot()['import']['enabled'] and not sh.snapshot()['export']['enabled']
        finally:
            ed.busy = False
    raw = open(upd.selected_slot().sys_data, 'rb').read()
    path = tmp_path / 'file' / 'SYS-DATA'
    path.parent.mkdir()
    path.write_bytes(raw)
    upd.set_export_only(True)
    wait(lambda: not upd.scanning)
    upd.use_export_file(str(path))
    ed.show_tab('roster')
    idle(ed)
    s = sh.snapshot()
    assert s['export']['enabled'] and not s['import']['enabled'] and 'roster file' in s['import']['tip'].lower()


def test_take_back_ends_once_the_roster_is_saved_in_place_or_as_new(sheets):
    _host, upd, ed, sh, _ln, _st = sheets
    _edm, skaters = oilers(ed)
    one, two = skaters[:2]
    tables = exported(ed)
    put(tables, B.PLAYERS, one.pid, 'Number', 98 if one.num != 98 else 96)
    read_in(sh, ed, tables)
    sh.apply()
    idle(ed)
    assert sh.snapshot()['take_back']['enabled']
    upd.set_save_mode('update')
    sys_data = upd.selected_slot().sys_data
    stamp = os.stat(sys_data).st_mtime_ns
    ed.save()
    wait(lambda: os.stat(sys_data).st_mtime_ns != stamp and not ed.busy and ed.status[0] != "Saving...")
    before = edits.load()
    sh.take_back()                          # straight away: no snapshot() in between to notice the save
    idle(ed)
    assert sh.taken is None and edits.load() == before and one.who in ed.edits
    ed.opened()
    idle(ed)
    wait(lambda: not upd.scanning)
    assert not sh.snapshot()['take_back']['enabled'] and ed.snapshot()['unsaved'] == 0
    # the same after an import saved as a new roster: the tabs go on with the new one
    tables = exported(ed)
    put(tables, B.PLAYERS, two.pid, 'Number', 97 if two.num != 97 else 95)
    read_in(sh, ed, tables)
    sh.apply()
    idle(ed)
    assert sh.snapshot()['take_back']['enabled']
    upd.set_save_mode('new')
    old = {s.folder for s in savedata.list_rosters(upd.rpcs3.savedata)}
    ed.save()
    wait(lambda: len(savedata.list_rosters(upd.rpcs3.savedata)) == len(old) + 1 and not ed.busy
         and ed.status[0] != "Saving...")
    sh.take_back()
    idle(ed)
    assert sh.taken is None and two.who in ed.edits
    new = ({s.folder for s in savedata.list_rosters(upd.rpcs3.savedata)} - old).pop()
    wait(lambda: ed.slot is not None and ed.slot.folder == new and ed.view is not None and not upd.scanning)
    idle(ed)
    assert not sh.snapshot()['take_back']['enabled']


def test_a_file_older_than_the_roster_is_said_and_only_its_old_cells_show(sheets):
    _host, _upd, ed, sh, _ln, _st = sheets
    edm, skaters = oilers(ed)
    one, two = skaters[:2]
    # edits already made and a team name not saved yet: an untouched export of that is not "older"
    ed.set_league('NHL')
    ed.pick_team(edm)
    row = next(r for r in ed.snapshot()['rows'] if r['name'] == two.name)
    ed.pick_player(row['id'])
    assert ed.apply(dict(ed.snapshot()['card']['values'], num='71' if two.num != 71 else '72')) == 'applied'
    idle(ed)
    ed.teams[str(edm)] = dict(ed.teams.get(str(edm)) or {}, full='Edmonton Test')
    ed._edits_saved(players=False)
    tables = exported(ed)
    plan = B.plan(F.to_xlsx(list(tables.values())), ed.snap, ed.edits, ed.teams)
    assert plan.stale == '' and plan.empty
    # a card edit after the export: the old file says so and lists exactly that cell
    old = {name: [list(r) for r in t.rows] for name, t in tables.items()}
    row = next(r for r in ed.snapshot()['rows'] if r['name'] == one.name)
    ed.pick_player(row['id'])
    num = 77 if one.num != 77 else 78
    assert ed.apply(dict(ed.snapshot()['card']['values'], num=str(num))) == 'applied'
    idle(ed)
    for name, t in tables.items():
        t.rows = [list(r) for r in old[name]]
    s = read_in(sh, ed, tables, 'old.xlsx')
    p = s['preview']
    assert 'changed since this file was exported' in p['stale']
    assert [(g['sheet'], g['count']) for g in p['groups']] == [(B.PLAYERS, 1)] and p['apply']['enabled']
    sh.close()
    # a file read after it went in: nothing to do, nothing to warn about
    tables = exported(ed)
    put(tables, B.PLAYERS, one.pid, 'Number', num + 2)
    read_in(sh, ed, tables, 'new.xlsx')
    sh.apply()
    idle(ed)
    s = read_in(sh, ed, tables, 'new.xlsx')
    p = s['preview']
    assert p['summary'].startswith('Nothing changed') and p['stale'] == ''

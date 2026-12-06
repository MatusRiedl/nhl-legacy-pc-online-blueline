"""The roster as a workbook (sheets/book.py): export, import as the Roster editor's own edits, the card's checks."""
import copy

import pytest

from legacy_roster import contracts, gamepatch, layout as L, lines as LN, pipeline, schedule, strategy as ST
from legacy_roster.editor import card as C, model
from legacy_roster.roster import Roster
from legacy_roster.sheets import book as B, files as F


@pytest.fixture(scope='module')
def snap(base_bytes):
    return model.Snapshot(base_bytes, season_year=2026)


def rebuild_of(raw):
    def rebuild(edits, teams, *_touched):
        res = model.apply_edits(raw, edits, teams, 2026)
        skipped = [r for r in res.log if r[0] == 'edits' and r[1] == 'edit skipped']
        return model.Snapshot(res.data, season_year=2026), res.problems, skipped
    return rebuild


def book_of(tables):
    return {t.name: t.as_rows() for t in tables}


def table(tables, name):
    return next(t for t in tables if t.name == name)


def set_cell(tables, sheet, key, header, value, key_header=B.ID):
    t = table(tables, sheet)
    k, c = t.headers.index(key_header), t.headers.index(header)
    row = next(r for r in t.rows if r[k] == key)
    row[c] = value
    return row


def by_name(snap, name):
    return next(p for p in snap.by_who.values() if p.name == name)


def test_an_export_imported_again_changes_nothing(snap):
    tables = B.export_tables(snap, {}, '1.01.0')
    assert [t.name for t in tables] == list(B.SHEETS)
    for blob in (F.to_xlsx(tables), F.to_csv_zip(tables)):
        plan = B.plan(blob, snap, {}, {})
        assert plan.empty and plan.edits == {} and plan.teams == {}
        assert plan.changes == [] and plan.refused == [] and plan.notes == []


def test_every_sheet_fits_the_files_limits(snap):
    tables = B.export_tables(snap, {}, '1.01.0')
    blob = F.to_xlsx(tables)
    assert len(blob) < 3 * 1024 * 1024
    for t in tables:
        rows = t.as_rows()
        F.check_shape(t.name, rows)
        assert len(rows) <= 12000 and max(len(r) for r in rows) <= 300
    assert len(table(tables, B.PLAYERS).rows) == len(snap.by_who)          # one row per person


def test_every_team_cell_names_its_own_team(snap):
    tables = B.export_tables(snap, {}, '1.01.0')
    imp = B._Import({}, snap, {}, {}, None)
    imp.index_teams()
    t = table(tables, B.PLAYERS)
    team = t.headers.index('Team')
    for row in t.rows:
        p = snap.players[row[0]]
        assert imp.team(row[team]) == (p.clubs[0] if p.clubs else B.FA)
    assert imp.team('FA') == B.FA and imp.team(0) == 0 and imp.team('EDM') == L.API_TO_SLOT['EDM']


def test_one_changed_cell_is_one_edit_through_the_card(snap):
    mcd = by_name(snap, 'Connor McDavid')
    tables = B.export_tables(snap, {}, '1.01.0')
    set_cell(tables, B.PLAYERS, mcd.pid, 'Number', 98)
    set_cell(tables, B.SKATERS, mcd.pid, 'Passing', mcd.ratings['Passing'] - 3)
    plan = B.plan(F.to_xlsx(tables), snap, {}, {})
    assert plan.refused == [] and plan.touched == {mcd.who} and list(plan.edits) == [mcd.who]
    edit = plan.edits[mcd.who]
    assert edit['set'] == {'num': 98} and edit['ratings'] == {'Passing': mcd.ratings['Passing'] - 3}
    assert [c[0] for c in plan.changes] == [B.PLAYERS] and 'Number 97 → 98' in plan.changes[0][2]
    # the same as the card makes from the same typing
    typed = C.typed(mcd)
    typed.update({'style': '', 'head': '', 'skin': '', 'eyes': '', 'num': '98',
                  'ratings': {'Passing': str(mcd.ratings['Passing'] - 3)}})
    values, problem = C.read(typed, model.SKATER_ATTRIBUTES, False, model.team_choices(snap), mcd.ratings, snap.heads)
    assert problem is None and C.player_edit(mcd, values)[0] == edit


def test_refused_rows_say_why_and_leave_the_rest(snap):
    mcd, drai = by_name(snap, 'Connor McDavid'), by_name(snap, 'Leon Draisaitl')
    tables = B.export_tables(snap, {}, '1.01.0')
    set_cell(tables, B.PLAYERS, mcd.pid, B.NAME, 'Wayne Gretzky')        # the roster changed since: export again
    set_cell(tables, B.PLAYERS, mcd.pid, 'Number', 99)
    set_cell(tables, B.SKATERS, drai.pid, 'Passing', 120)                # the card's 40-99
    set_cell(tables, B.PLAYERS, drai.pid, 'Team', 'Nowhere Wanderers')
    set_cell(tables, B.PLAYERS, drai.pid, 'Born', '=1+1')                # a formula
    plan = B.plan(F.to_xlsx(tables), snap, {}, {})
    assert plan.empty
    why = {(r[0], r[2]): r[3] for r in plan.refused}
    assert 'export again' in why[(B.PLAYERS, B.NAME)]
    assert 'no team' in why[(B.PLAYERS, 'Team')] and 'formula' in why[(B.PLAYERS, 'Born')]
    assert any('Passing' in r[3] and r[0] == B.SKATERS for r in plan.refused)


def test_a_row_without_an_id_is_a_new_player(snap, base_bytes):
    tables = B.export_tables(snap, {}, '1.01.0')
    t = table(tables, B.PLAYERS)
    row = [None] * len(t.headers)
    for header, value in (('Team', 'EDM'), ('First name', 'Ondrej'), ('Last name', 'Testovic'), ('Number', 77),
                          ('Position', 'C'), ('Shoots', 'L'), ('Born', '13. 1. 2005'), ('Country', 'svk'),
                          ('Height cm', 185), ('Weight kg', 88), ('OVR', 72)):
        row[t.headers.index(header)] = value
    t.rows.append(row)
    plan = B.plan(F.to_xlsx(tables), snap, {}, {}, rebuild=rebuild_of(base_bytes))
    assert plan.refused == [] and len(plan.touched) == 1
    who = next(iter(plan.touched))
    edit = plan.edits[who]
    assert edit.get('new') and edit['team'] == L.API_TO_SLOT['EDM'] and edit['ovr'] == 72 and edit['set']['country'] == 'SVK'
    assert plan.problems == [] and not any('could not be added' in n for n in plan.notes)


def test_a_custom_slot_renamed_and_filled_in_one_file(snap, base_bytes):
    slot = 240
    assert slot not in snap.copies and not snap.rosters.get(slot)
    tables = B.export_tables(snap, {}, '1.01.0')
    set_cell(tables, B.TEAMS, slot, 'Full name', 'Capitals', key_header='Slot')
    set_cell(tables, B.TEAMS, slot, 'City', 'Bratislava', key_header='Slot')
    set_cell(tables, B.TEAMS, slot, 'Abbreviation', 'BRC', key_header='Slot')
    # the free agents first (the community roster has 17, no goalie), then Coachella Valley's spares (40 players)
    pool = list(snap.roster(model.FREE_AGENTS)) + snap.roster(234)
    free = list({p.who: p for p in pool if snap.by_who.get(p.who) is p and not p.created}.values())
    goalies = [p for p in free if p.pos == 'G'][:2]
    skaters = [p for p in free if p.pos != 'G'][:18]
    assert sum(p.pos == 'G' for p in snap.roster(234)) >= 4 and len(goalies + skaters) == 20
    for p in goalies + skaters:
        set_cell(tables, B.PLAYERS, p.pid, 'Team', 'Capitals')
    plan = B.plan(F.to_xlsx(tables), snap, {}, {}, rebuild=rebuild_of(base_bytes))
    assert plan.refused == [] and plan.problems == []
    assert plan.teams[str(slot)] == {'full': 'Capitals', 'city': 'Bratislava', 'abbr': 'BRC'}
    assert len(plan.touched) == 20 and all(plan.edits[p.who]['team'] == slot for p in goalies + skaters)
    after = rebuild_of(base_bytes)(plan.edits, plan.teams)[0]
    assert after.team_names[slot] == 'Capitals' and len(after.rosters[slot]) == 20


def test_lines_and_strategy_go_in_as_the_tabs_write_them(snap):
    edm = L.API_TO_SLOT['EDM']
    slots, letters, players = model.team_lines(snap, edm)
    tables = B.export_tables(snap, {}, '1.01.0')
    lines = table(tables, B.LINES)
    row = next(r for r in lines.rows if r[0] == edm)
    c1, c2 = lines.headers.index(LN.slot_label('l1c')), lines.headers.index(LN.slot_label('l2c'))
    row[c1], row[c2] = row[c2], row[c1]                                  # the first two centres swap
    field = next(f for _, rows in ST.SECTIONS for f, kind in rows if kind == 'slider')
    header = next(h for f, h in B._strategy_columns() if f == field)
    now = ST.read(snap.R, edm)[field]
    set_cell(tables, B.STRATEGY, edm, header, (now + 1) % (ST.top(field) + 1), key_header='Slot')
    plan = B.plan(F.to_xlsx(tables), snap, {}, {})
    assert plan.refused == [] and plan.touched == set() and plan.touched_teams == {str(edm)}
    mine = plan.teams[str(edm)]
    want = dict(slots)
    want['l1c'], want['l2c'] = slots['l2c'], slots['l1c']
    assert mine['lines'] == {'slots': dict(sorted(want.items())), 'letters': dict(sorted(letters.items()))}
    assert mine['strategy'] == {field: (now + 1) % (ST.top(field) + 1)}


def test_a_player_moved_and_put_on_a_line_in_the_same_file(snap, base_bytes):
    edm = L.API_TO_SLOT['EDM']
    new = next(p for p in snap.roster(model.FREE_AGENTS) if p.pos == 'C' and snap.by_who.get(p.who) is p)
    slots = model.team_lines(snap, edm)[0]
    spots = [s for s, who in slots.items() if who == slots['l4c']]          # the fourth centre's places, special teams too
    tables = B.export_tables(snap, {}, '1.01.0')
    set_cell(tables, B.PLAYERS, new.pid, 'Team', 'EDM')
    lines = table(tables, B.LINES)
    row = next(r for r in lines.rows if r[0] == edm)
    for spot in spots:
        row[lines.headers.index(LN.slot_label(spot))] = B.line_cell(new)
    spot = 'l4c'
    plan = B.plan(F.to_xlsx(tables), snap, {}, {}, rebuild=rebuild_of(base_bytes))
    assert plan.refused == [], plan.refused
    assert plan.edits[new.who]['team'] == edm and plan.teams[str(edm)]['lines']['slots'][spot] == new.who
    after, problems, skipped = rebuild_of(base_bytes)(plan.edits, plan.teams)
    assert model.team_lines(after, edm)[0][spot] == new.who and problems == [] and skipped == []
    once = model.apply_edits(base_bytes, plan.edits, plan.teams, 2026)     # the lines survive the build's own re-deal
    assert model.apply_edits(once.data, plan.edits, plan.teams, 2026).data == once.data


def test_a_contract_goes_in_as_the_contract_window_writes_it(snap):
    mcd = by_name(snap, 'Connor McDavid')
    scale = contracts.scale_of(gamepatch.is_patch_roster(snap.R))
    deal = contracts.deal_of(snap.R.P, mcd.prow, scale)
    tables = B.export_tables(snap, {}, '1.01.0')
    set_cell(tables, B.CONTRACTS, mcd.pid, 'Cap hit $', deal['cap'] + 1_002_300)
    set_cell(tables, B.CONTRACTS, mcd.pid, 'Two-way', 'Maybe')
    assert B.plan(F.to_xlsx(tables), snap, {}, {}).refused[0][2] == 'Two-way'
    set_cell(tables, B.CONTRACTS, mcd.pid, 'Two-way', 'No')
    plan = B.plan(F.to_xlsx(tables), snap, {}, {})
    assert plan.refused == [] and plan.touched == {mcd.who}
    got = plan.edits[mcd.who]['contract']
    assert got['cap'] == deal['cap'] + 1_000_000 and got['years'] == deal['years'] and got['two_way'] == 0


def test_the_edits_built_twice_give_the_same_roster(snap, base_bytes):
    """Rule 4: the roster with an imported workbook's edits, built again with the same edits, is byte-identical."""
    mcd = by_name(snap, 'Connor McDavid')
    tables = B.export_tables(snap, {}, '1.01.0')
    set_cell(tables, B.PLAYERS, mcd.pid, 'Number', 98)
    set_cell(tables, B.TEAMS, 240, 'Full name', 'Capitals', key_header='Slot')
    plan = B.plan(F.to_xlsx(tables), snap, {}, {})
    once = model.apply_edits(base_bytes, plan.edits, plan.teams, 2026)
    twice = model.apply_edits(once.data, plan.edits, plan.teams, 2026)
    assert once.problems == [] and twice.data == once.data


def test_a_roster_for_the_patched_game_round_trips(base_bytes, data, pack):
    patch = copy.copy(data)
    patch.schedule, patch.leagues, patch.calendar = pack['schedule'], {'ahl': pack['leagues']['ahl']}, schedule.ALL_PATCH
    res = pipeline.build(base_bytes, patch, list(pipeline.CORE_STEPS) + [pipeline.SCHEDULE, 'ahl'], game_patch=True)
    out, problems, _ = pipeline.patch_roster(res, base_bytes, pack, patch.season_year)
    assert problems == [] and gamepatch.is_patch_roster(Roster(out))
    snap = model.Snapshot(out, season_year=2026, farm_ahl=True)
    tables = B.export_tables(snap, {}, '1.01.0')
    plan = B.plan(F.to_xlsx(tables), snap, {}, {})
    assert plan.empty and plan.refused == [] and plan.notes == []
    deals = table(tables, B.CONTRACTS)
    assert any(r[3] >= 10_000_000 for r in deals.rows)                    # real dollars on the patched game too

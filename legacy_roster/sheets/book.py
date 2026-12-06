"""The roster as a workbook, and an imported workbook as the Roster editor's own edits (standard library only).

    export_tables(snap, team_edits, version, now)        the sheets of the roster the editor shows: [files.Table]
    plan(book, snap, my_edits, team_edits, rebuild)      what an imported workbook changes: a Plan
    fingerprint(snap)                                    a short mark of the roster a workbook was made from

An import is the same as typing into the Roster editor. Every changed cell becomes an entry of the edits (edits.json's
shape), checked by the editor's own functions: the player card (editor/card.py: read, refusal, player_edit,
new_player), the contract window's rules (contracts.edit_problems), the Lines tab's (lines.check_lineup with free
letters), the Strategy tab's (strategy.clean) and the Team window's names. Nothing reaches a save until the player
presses Save, which runs the safety checks (verify) and keeps a backup.

A blank cell changes nothing, and a cell equal to what was exported is no change, so a workbook exported and imported
again changes nothing. Rows are found by the Id (the player's record in the roster, one row per person) and the name
at export: a row whose name no longer matches (the roster changed since) is refused with "export again".

`rebuild(edits, teams)` -> (model.Snapshot, problems, skipped) makes the roster with the edits the way the editor
shows it (the window's own, or model.apply_edits in the tests). With it, a workbook may move players and use them in
its Lines in one go, and the preview names what the safety checks would refuse; without it, Lines are checked against
the roster as exported.
"""
import copy
import datetime
import hashlib
import re

from .. import contracts, gamepatch, lines as LN, ratings, strategy as ST
from .. import layout as L
from ..editor import card as C, model
from . import files as F

FORMAT = 1
ABOUT, PLAYERS, SKATERS, GOALIES = 'About', 'Players', 'Skater ratings', 'Goalie ratings'
CONTRACTS, TEAMS, LINES, STRATEGY = 'Contracts', 'Teams', 'Lines', 'Strategy'
SHEETS = (ABOUT, PLAYERS, SKATERS, GOALIES, CONTRACTS, TEAMS, LINES, STRATEGY)
FA = model.FREE_AGENTS

ID, NAME = 'Id', 'Player'
PLAYER_COLUMNS = (('id', ID), ('name', NAME), ('league', 'League'), ('team', 'Team'), ('first', 'First name'),
                  ('last', 'Last name'), ('num', 'Number'), ('pos', 'Position'), ('shoots', 'Shoots'),
                  ('birth', 'Born'), ('country', 'Country'), ('height', 'Height cm'), ('weight', 'Weight kg'),
                  ('style', 'Type'), ('head', 'Face'), ('skin', 'Skin'), ('eyes', 'Eyes'), ('ovr', 'OVR'))
EDITABLE = ('team', 'first', 'last', 'num', 'pos', 'shoots', 'birth', 'country', 'height', 'weight', 'style',
            'head', 'skin', 'eyes')
HEADER = dict(PLAYER_COLUMNS)
CONTRACT_COLUMNS = (('id', ID), ('name', NAME), ('team', 'Team'), ('cap', 'Cap hit $'), ('years', 'Years'),
                    ('two_way', 'Two-way'), ('ext_years', 'Extension years'), ('ext_cap', 'Extension cap hit $'))
TEAM_COLUMNS = (('slot', 'Slot'), ('league', 'League'), ('full', 'Full name'), ('city', 'City'),
                ('abbr', 'Abbreviation'))
TEAM_FIELDS = (('full', 'fullname'), ('city', 'shortname'), ('abbr', 'abbrname'))
LETTER_COLUMNS = (('C', 'Captain (C)'), ('A', 'Alternates (A)'))
YES, NO = ('yes', 'y', '1', 'true', 'two-way', 'x'), ('no', 'n', '0', 'false', 'one-way', '')
NOBODY = ('none', 'nobody', '-')
LEGEND = (
    "Change the cells you want, save the file and import it in the Roster tab: a preview shows every change first.",
    "Nothing goes into the roster until you press Save there (a backup is kept).",
    "A blank cell changes nothing. Leave the Id and Player columns as they are: they find the player.",
    "A new player: a row on Players without an Id, with his OVR (40-99).",
    "Team: as the Team column writes it, the team's number, or FA for the free agents.",
    "Lines: Last, First [Id] of a player on that team. Captain / Alternates: several separated by ;, or none.",
    "Money is in real dollars. Two-way: Yes or No (only in an NHL organisation).",
)


class Plan:
    """What an imported workbook changes. `edits` / `teams` are the whole edits with the import in (copies: the
    editor's own are not touched); `touched` / `touched_teams` the keys the import changed; `changes` [(sheet, row,
    text)], `refused` [(sheet, row, column, why)] (row 0: the whole sheet), `notes` [text], `problems` what the safety
    checks found on the roster with the import (a Save would be refused while there are any), `stale` a warning when
    the roster changed since the file was exported (its About sheet's Contents mark)."""

    def __init__(self, my_edits, team_edits):
        self.edits = copy.deepcopy(dict(my_edits or {}))
        self.teams = copy.deepcopy(dict(team_edits or {}))
        self.touched, self.touched_teams = set(), set()
        self.changes, self.refused, self.notes, self.problems = [], [], [], []
        self.stale = ''             # said when the roster changed since the file was exported

    @property
    def empty(self):
        return not self.touched and not self.touched_teams

    def change(self, sheet, row, text):
        self.changes.append((sheet, row, text))

    def refuse(self, sheet, row, column, why):
        self.refused.append((sheet, row, column, str(why)))


def fingerprint(snap):
    """12 letters that change when the roster's people change (the About sheet's Roster)."""
    text = '\n'.join(sorted(f"{p.pid}|{p.who}" for p in snap.by_who.values()))
    return hashlib.sha1(text.encode('utf-8')).hexdigest()[:12]


def contents_mark(tables):
    """12 letters that change when anything the sheets other than About hold changes (the About sheet's Contents):
    each sheet's rows are taken sorted, so their order does not count."""
    h = hashlib.sha1()
    for t in tables:
        if t.name == ABOUT:
            continue
        h.update(''.join([t.name] + [str(c) for c in t.headers]).encode('utf-8') + b'')
        for line in sorted(''.join('' if v is None else str(v) for v in row) for row in t.rows):
            h.update(line.encode('utf-8') + b'')
        h.update(b'')
    return h.hexdigest()[:12]


# --- export ------------------------------------------------------------------------------------------------------
def team_labels(snap):
    """{slot or 'FA': the Team column's words}: the card's team choices, a name two teams share with the slot in [ ]."""
    choices = model.team_choices(snap)
    count = {}
    for text in choices.values():
        count[text.lower()] = count.get(text.lower(), 0) + 1
    return {t: text if count[text.lower()] == 1 or t == FA else f"{text} [{t}]" for t, text in choices.items()}


def _team_of(p):
    return p.clubs[0] if p.clubs else FA


def people(snap):
    """One Player per person, by team (free agents last), then name."""
    return sorted(snap.by_who.values(), key=lambda p: (_team_of(p) if _team_of(p) != FA else 10 ** 6,
                                                       p.last.lower(), p.first.lower(), p.pid))


def _export_player(snap, p, labels):
    team = _team_of(p)
    face = p.face or {}
    return {'id': p.pid, 'name': p.name, 'league': 'Free agents' if team == FA else snap.team_league.get(team, ''),
            'team': labels.get(team, f"[{team}]"), 'first': p.first, 'last': p.last, 'num': p.num, 'pos': p.pos,
            'shoots': p.shoots, 'birth': "%04d-%02d-%02d" % tuple(p.birth), 'country': p.country,
            'height': C.cm(p.height_in), 'weight': C.kg(p.weight_lb), 'style': p.style_label or None,
            'head': face.get('head'), 'skin': face.get('skin'), 'eyes': face.get('eyes'), 'ovr': p.ovr}


def _lines_teams(snap):
    return [t for t in sorted(t for t in snap.rosters if t != FA) if t not in snap.copies]


def line_cell(p):
    return f"{p.last}, {p.first} [{p.pid}]"


def _letter_cell(snap, letters, kind):
    who = sorted((w for w, l in letters.items() if l == kind), key=lambda w: snap.by_who[w].pid if w in snap.by_who else 0)
    cells = [line_cell(snap.by_who[w]) for w in who if w in snap.by_who]
    text = '; '.join(cells)
    if len(text) > F.X.MAX_CELL:
        text = '; '.join(f"[{snap.by_who[w].pid}]" for w in who if w in snap.by_who)
    return (text if len(text) <= F.X.MAX_CELL else None) or None


def _strategy_columns():
    return [(field, f"{title}: {ST.label(field)}") for title, rows in ST.SECTIONS for field, _ in rows]


def _strategy_cell(field, value):
    if field in ST.CHOICES and 0 <= value < len(ST.CHOICES[field][1]):
        return ST.CHOICES[field][1][value]
    return value


def export_tables(snap, team_edits=None, version='', now=None):
    """The sheets of the roster `snap` (the one the editor shows, with this visit's edits): [files.Table]."""
    team_edits = team_edits or {}
    labels = team_labels(snap)
    now = now or datetime.datetime.now().replace(microsecond=0)
    persons = people(snap)
    rows = [_export_player(snap, p, labels) for p in persons]
    players = F.Table(PLAYERS, [h for _, h in PLAYER_COLUMNS], [[r[k] for k, _ in PLAYER_COLUMNS] for r in rows])
    sheets = [players]
    for goalie, name, attrs in ((False, SKATERS, model.SKATER_ATTRIBUTES), (True, GOALIES, model.GOALIE_ATTRIBUTES)):
        sheets.append(F.Table(name, [ID, NAME] + attrs,
                              [[p.pid, p.name] + [p.ratings.get(a) for a in attrs]
                               for p in persons if (p.pos == 'G') == goalie and p.ratings]))
    R = snap.R
    scale = contracts.scale_of(gamepatch.is_patch_roster(R))
    clubs = contracts.contract_clubs(R)
    deals = []
    for p in persons:
        home = contracts.contract_home(R.P, p.prow, set(p.teams), clubs)
        if home is None:
            continue
        d = contracts.deal_of(R.P, p.prow, scale)
        ext = d.get('ext')
        deals.append([p.pid, p.name, labels.get(home[0], f"[{home[0]}]"), d['cap'], d['years'],
                      'Yes' if d['two_way'] else 'No', ext[0] if ext else 0, ext[1] if ext else 0])
    sheets.append(F.Table(CONTRACTS, [h for _, h in CONTRACT_COLUMNS], deals))
    T = R.T
    team_rows = []
    for t in range(T.cur_rec):
        if t in snap.copies:
            continue
        mine = team_edits.get(str(t)) or {}
        team_rows.append([t, snap.team_league.get(t, '')] + [mine.get(part) or T.get(t, field) for part, field in TEAM_FIELDS])
    sheets.append(F.Table(TEAMS, [h for _, h in TEAM_COLUMNS], team_rows))
    teams = _lines_teams(snap)
    found = model.lines_of(snap, set(teams))
    slot_names = list(LN.S)
    line_rows = []
    for t in teams:
        if found[t] is None:
            continue
        slots, letters, _ = found[t]
        line_rows.append([t, snap.team_name(t)]
                         + [line_cell(snap.by_who[slots[s]]) if slots.get(s) in snap.by_who else None for s in slot_names]
                         + [_letter_cell(snap, letters, kind) for kind, _ in LETTER_COLUMNS])
    sheets.append(F.Table(LINES, ['Slot', 'Team'] + [LN.slot_label(s) for s in slot_names]
                          + [h for _, h in LETTER_COLUMNS], line_rows))
    columns = _strategy_columns()
    strat_rows = []
    for t in teams:
        values = ST.read(R, t)
        if values is not None:
            strat_rows.append([t, snap.team_name(t)] + [_strategy_cell(f, values[f]) for f, _ in columns])
    sheets.append(F.Table(STRATEGY, ['Slot', 'Team'] + [h for _, h in columns], strat_rows))
    about = F.Table(ABOUT, ['Item', 'Value'], [['Format', FORMAT], ['Program', f"Blueline {version}".strip()],
                                               ['Roster', fingerprint(snap)], ['Contents', contents_mark(sheets)],
                                               ['Exported', now.isoformat(sep=' ')],
                                               [None, None]] + [['How to', line] for line in LEGEND])
    return [about] + sheets


# --- import ------------------------------------------------------------------------------------------------------
class _Sheet:
    """One imported sheet: its header row matched to `columns` [(key, header)], its rows by number (2 = the first row
    under the headers)."""

    def __init__(self, name, rows, columns):
        self.name = name
        self.cols, self.unknown = F.match_headers(rows[0] if rows else [], {k: (h, k) for k, h in columns})
        self.rows = [(n, row) for n, row in enumerate(rows[1:], start=2)
                     if any(v not in (None, '') for v in row)]

    def has(self, key):
        return key in self.cols

    def cell(self, row, key):
        """The cell's value (texts stripped, the formula guard taken off), None when blank. SheetError: a formula."""
        c = self.cols.get(key)
        value = row[c] if c is not None and c < len(row) else None
        value = F.unguard(value)
        if isinstance(value, str):
            value = value.strip()
        return None if value in (None, '') else value


def _text(value):
    return ' '.join(str(value).split())


def _same_text(value, shown):
    return shown is not None and _text(value).lower() == _text(shown).lower()


def _style(value, pos):
    """A player type from a cell: its number, 'Type 3', or the game's letters (PLY, 'PLY · Playmaker') for `pos`."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return F.as_int(value)
    text = str(value).split('·')[0].strip().upper()
    m = re.fullmatch(r'(?:TYPE\s*)?(\d+)', text)
    if m:
        return int(m.group(1))
    if pos in C.POSITIONS:
        kind = ratings.style_class(C.POSITIONS.index(pos))
        for n in ratings.FREE_STYLES[kind]:
            if ratings.style_name(n, pos == 'G') == text:
                return n
    raise F.SheetError(f"there is no player type {value!r} for a {pos}")


def _yes(value):
    text = _text(value).lower()
    if text in YES:
        return True
    if text in NO:
        return False
    raise F.SheetError(f"{value!r}: write Yes or No")


class _Import:
    def __init__(self, book, snap, my_edits, team_edits, rebuild):
        self.snap, self.rebuild = snap, rebuild
        self.team_edits = copy.deepcopy(dict(team_edits or {}))     # as the export saw them (the plan's copy changes)
        self.old_edits = dict(my_edits or {})
        self.plan = Plan(my_edits, team_edits)
        self.sheets = {}
        names = {s.lower(): s for s in SHEETS}
        for name, rows in book.items():
            canon = names.get(str(name).strip().lower())
            if canon is None:
                self.plan.notes.append(f"The sheet {name} is not one of this program's: left alone.")
            elif canon in self.sheets:
                self.plan.refuse(canon, 0, '', "the sheet is in the file twice: the first one is used")
            else:
                self.sheets[canon] = rows
        self.renamed = {}           # slot -> the full name this file gives it
        self.moved = set()          # person keys (as exported) whose team this file changes
        self.labels = team_labels(snap)

    # --- the parts -------------------------------------------------------------------------------------------
    def run(self):
        self.about()
        self.team_names()
        self.index_teams()
        self.players()
        self.contracts()
        after = self.snap
        if self.plan.touched and self.rebuild is not None:
            after = self.rebuilt()
        self.lines(after)
        self.strategy()
        return self.plan

    def sheet(self, name, columns):
        rows = self.sheets.get(name)
        if rows is None:
            return None
        try:
            s = _Sheet(name, rows, columns)
        except F.SheetError as err:          # a column twice
            self.plan.refuse(name, 0, '', f"{err}: the sheet is left alone")
            return None
        for h in s.unknown:
            self.plan.notes.append(f"{name}: the column {h} is not one of this program's: left alone.")
        return s

    def about(self):
        rows = self.sheets.get(ABOUT) or []
        found = {str(r[0]).strip().lower(): r[1] for r in rows[1:] if len(r) > 1 and r[0] not in (None, '')}
        fmt = found.get('format')
        try:
            if fmt is not None and F.as_int(fmt) > FORMAT:
                self.plan.notes.append("This file was made by a newer Blueline: update the program if a column is "
                                       "left alone.")
        except F.SheetError:
            pass
        mark = found.get('contents')
        if mark is None or str(mark).strip() == contents_mark(export_tables(self.snap, self.team_edits)):
            return
        who = found.get('roster')
        if who is not None and str(who).strip() != fingerprint(self.snap):
            self.plan.stale = ("This file was exported from another roster, or players came and went since. Rows are "
                               "found by Id and name (a row whose name no longer matches is left out), and a cell the "
                               "file still holds from before counts as a change: export again to be sure.")
        else:
            self.plan.stale = ("The roster changed since this file was exported (an edit, an import or an update). A "
                               "cell the file still holds from before counts as a change and would undo that: check "
                               "the list, or export again and make your changes there.")

    def team_names(self):
        s = self.sheet(TEAMS, TEAM_COLUMNS)
        if s is None:
            return
        if not s.has('slot'):
            self.plan.refuse(TEAMS, 0, 'Slot', "the sheet has no Slot column: export again")
            return
        snap, T = self.snap, self.snap.R.T
        seen = set()
        for n, row in s.rows:
            try:
                slot = F.as_int(s.cell(row, 'slot'))
            except F.SheetError as err:
                self.plan.refuse(TEAMS, n, 'Slot', err)
                continue
            if slot is None or not 0 <= slot < T.cur_rec or slot in snap.copies:
                self.plan.refuse(TEAMS, n, 'Slot', "there is no such team: export again")
                continue
            if slot in seen:
                self.plan.refuse(TEAMS, n, 'Slot', "this team is in the sheet twice: the first row is used")
                continue
            seen.add(slot)
            mine = dict(self.plan.teams.get(str(slot)) or {})
            said = []
            for part, field in TEAM_FIELDS:
                header = dict(TEAM_COLUMNS)[part]
                try:
                    value = s.cell(row, part)
                except F.SheetError as err:
                    self.plan.refuse(TEAMS, n, header, err)
                    continue
                if value is None:
                    continue
                value = _text(value)
                shown = mine.get(part) or T.get(slot, field)
                if value == shown:
                    continue
                limit = T.field(field).bits // 8 - 1
                if len(value.encode('utf-8')) > limit:
                    self.plan.refuse(TEAMS, n, header, f"{value!r} is too long: the game keeps {limit} letters")
                    continue
                if value == T.get(slot, field):
                    mine.pop(part, None)        # back to what the roster has, as the Team window does
                else:
                    mine[part] = value
                said.append(f"{header} {shown} → {value}")
                if part == 'full':
                    self.renamed[slot] = value
            if said:
                if mine:
                    self.plan.teams[str(slot)] = mine
                else:
                    self.plan.teams.pop(str(slot), None)
                self.plan.touched_teams.add(str(slot))
                self.plan.change(TEAMS, n, f"{snap.team_name(slot)}: {', '.join(said)}")

    def index_teams(self):
        """The ways a Team cell may name a team, the names this file gives in."""
        snap, T = self.snap, self.snap.R.T
        self.choices = dict(model.team_choices(snap))
        for slot, name in self.renamed.items():
            self.choices.setdefault(slot, f"{snap.team_league.get(slot, '')} · {name}")
        self.by_label, self.by_name, self.by_abbr = {}, {}, {}

        def put(index, text, slot):
            if text and str(text).strip():
                index.setdefault(_text(text).lower(), set()).add(slot)
        for slot, text in self.choices.items():
            if slot == FA:
                continue
            put(self.by_label, text, slot)
            put(self.by_label, self.labels.get(slot), slot)
            put(self.by_name, snap.team_names.get(slot), slot)
            put(self.by_name, self.renamed.get(slot), slot)
            mine = self.plan.teams.get(str(slot)) or {}
            put(self.by_abbr, mine.get('abbr') or T.get(slot, 'abbrname'), slot)
            put(self.by_abbr, snap.team_codes.get(slot), slot)

    def team(self, value):
        """A Team cell -> a slot or 'FA'. SheetError when it names no team or more than one."""
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            slot = F.as_int(value)
            if slot in self.choices and slot != FA:
                return slot
            raise F.SheetError(f"there is no team {slot} to put a player on")
        text = _text(value)
        low = text.lower()
        if low in ('fa', 'free agent', 'free agents'):
            return FA
        m = re.search(r'\[(\d+)\]$', text) or re.fullmatch(r'(\d+)', text)
        if m:
            slot = int(m.group(1))
            if slot in self.choices and slot != FA:
                return slot
            raise F.SheetError(f"there is no team {slot} to put a player on")
        for index in (self.by_label, self.by_name, self.by_abbr):
            hits = index.get(low)
            if hits and len(hits) == 1:
                return next(iter(hits))
            nhl = (hits or set()) & L.NHL_PRIMARY
            if len(nhl) == 1:               # EDM is Edmonton, also when a Winter Classic team or a club is EDM too
                return next(iter(nhl))
            if hits:
                raise F.SheetError(f"{text!r} names more than one team: write it as the Team column does")
        raise F.SheetError(f"there is no team {text!r}: write it as the Team column does, or the team's number")

    def person(self, sheet, n, s, row):
        """The Player of a row's Id (one per person), or None after refusing the row."""
        try:
            pid = F.as_int(s.cell(row, 'id'))
        except F.SheetError as err:
            self.plan.refuse(sheet, n, ID, err)
            return None
        p = self.snap.players.get(pid)
        if p is None:
            self.plan.refuse(sheet, n, ID, f"no player with the Id {pid} in this roster: export again")
            return None
        try:
            name = s.cell(row, 'name')
        except F.SheetError:
            name = None
        if name is not None and _text(name) != _text(p.name):
            self.plan.refuse(sheet, n, NAME, f"the Id {pid} is {p.name} in this roster, not {name}: export again")
            return None
        return self.snap.by_who.get(p.who, p)

    # --- players ---------------------------------------------------------------------------------------------
    def players(self):
        """Players, Skater ratings and Goalie ratings: one card per person, the card's own checks."""
        cards = {}                  # person key -> {'p', 'at': (sheet, row), 'typed': {}, 'ratings': {}, 'said': []}
        news = []
        s = ps = self.sheet(PLAYERS, PLAYER_COLUMNS)
        if s is not None:
            if not s.has('id'):
                self.plan.refuse(PLAYERS, 0, ID, "the sheet has no Id column: export again")
            else:
                seen = set()
                for n, row in s.rows:
                    try:
                        blank = s.cell(row, 'id') is None
                    except F.SheetError:
                        blank = False
                    if blank:
                        news.append((n, row))
                        continue
                    p = self.person(PLAYERS, n, s, row)
                    if p is None:
                        continue
                    if p.who in seen:
                        self.plan.refuse(PLAYERS, n, ID, "this player is in the sheet twice: the first row is used")
                        continue
                    seen.add(p.who)
                    card = cards.setdefault(p.who, {'p': p, 'at': (PLAYERS, n), 'typed': {}, 'ratings': {}, 'said': []})
                    self.player_cells(s, n, row, card)
        for name, goalie, labels in ((SKATERS, False, model.SKATER_ATTRIBUTES),
                                     (GOALIES, True, model.GOALIE_ATTRIBUTES)):
            s = self.sheet(name, [('id', ID), ('name', NAME)] + [(a, a) for a in labels])
            if s is None:
                continue
            if not s.has('id'):
                self.plan.refuse(name, 0, ID, "the sheet has no Id column: export again")
                continue
            seen = set()
            for n, row in s.rows:
                p = self.person(name, n, s, row)
                if p is None:
                    continue
                if p.who in seen:
                    self.plan.refuse(name, n, ID, "this player is in the sheet twice: the first row is used")
                    continue
                seen.add(p.who)
                if (p.pos == 'G') != goalie:
                    self.plan.refuse(name, n, ID, f"{p.name} is {'a goalie' if p.pos == 'G' else 'a skater'}: his "
                                     f"ratings are on {GOALIES if p.pos == 'G' else SKATERS}")
                    continue
                card = cards.setdefault(p.who, {'p': p, 'at': (name, n), 'typed': {}, 'ratings': {}, 'said': []})
                for label in labels:
                    try:
                        value = F.as_int(s.cell(row, label))
                    except F.SheetError as err:
                        self.plan.refuse(name, n, label, err)
                        continue
                    if value is None or value == p.ratings.get(label):
                        continue
                    card['ratings'][label] = str(value)
                    card.setdefault('rated_at', (name, n))
                    card['said'].append(f"{label} {p.ratings.get(label)} → {value}")
        for who, card in cards.items():
            if card['typed'] or card['ratings']:
                self.take_card(card)
        for n, row in news:
            self.new_player(ps, n, row)

    def player_cells(self, s, n, row, card):
        """The changed cells of an existing player's Players row into his card."""
        p, typed = card['p'], card['typed']
        shown = _export_player(self.snap, p, self.labels)
        pos = p.pos
        try:
            cell = s.cell(row, 'pos')
            pos = _text(cell).upper() if cell is not None else p.pos
        except F.SheetError:
            pass
        for key in EDITABLE:
            header = HEADER[key]
            try:
                value = s.cell(row, key)
                if value is None or _same_text(value, shown[key]):
                    continue
                new, old = self.player_value(key, value, p, pos)
            except F.SheetError as err:
                self.plan.refuse(PLAYERS, n, header, err)
                continue
            if new is None:
                continue
            typed[key] = new
            card['said'].append(f"{header} {old} → {_text(value)}")
            if key == 'team':
                self.moved.add(p.who)

    def player_value(self, key, value, p, pos):
        """(what the card is sent, the value shown before) for a changed cell, or (None, None) when it is the same."""
        face = p.face or {}
        if key == 'team':
            team = self.team(value)
            old = _team_of(p)
            return (None, None) if team == old else (team, self.labels.get(old, old))
        if key in ('first', 'last', 'country', 'pos'):
            text = _text(value)
            text = text.upper() if key in ('country', 'pos') else text
            old = getattr(p, key)
            return (None, None) if text == old else (text, old)
        if key == 'shoots':
            text = _text(value).upper()[:1]
            if text not in ('L', 'R'):
                raise F.SheetError(f"{value!r}: write L or R")
            return (None, None) if text == p.shoots else (text, p.shoots)
        if key == 'birth':
            day = F.as_date(value)
            return (None, None) if (day.year, day.month, day.day) == tuple(p.birth) else \
                (day.isoformat(), "%04d-%02d-%02d" % tuple(p.birth))
        if key == 'style':
            number = _style(value, pos)
            return (None, None) if number == p.style else (str(number), p.style_label)
        number = F.as_int(value)
        old = {'num': p.num, 'height': C.cm(p.height_in), 'weight': C.kg(p.weight_lb)}.get(key, face.get(key))
        return (None, None) if number == old else (str(number), old)

    def take_card(self, card):
        p, (sheet, n) = card['p'], card['at']
        if not card['typed'] and card.get('rated_at'):     # only ratings changed: the change is shown on their sheet
            sheet, n = card['rated_at']
        snap = self.snap
        if p.look and any(k in card['typed'] for k in ('head', 'skin', 'eyes')):
            self.plan.refuse(sheet, n, HEADER['head'], f"{p.name} wears a created look: change it with Look... in the "
                             "Roster tab")
            return
        typed = C.typed(p)
        typed.update({'style': '', 'head': '', 'skin': '', 'eyes': ''})     # '' = as he is
        typed.update(card['typed'])
        typed['ratings'] = dict(card['ratings'])
        labels = model.GOALIE_ATTRIBUTES if p.pos == 'G' else model.SKATER_ATTRIBUTES
        choices = dict(self.choices)
        choices.setdefault(_team_of(p), '')         # the team he is on is always a choice, as on the card
        values, problem = C.read(typed, labels, False, choices, p.ratings, snap.heads)
        if problem:
            column = next((label for label in card['ratings'] if problem.startswith(f"{label}:")), '')
            if column:                      # a rating's problem is shown on the ratings sheet
                sheet, n = card['rated_at']
            self.plan.refuse(sheet, n, column, f"{p.name}: {problem}")
            return
        key = C.edit_key(self.plan.edits, p.who)
        pro = bool((self.plan.edits.get(key) or {}).get('pro'))
        why = C.refusal(p, values, pro, snap.by_who)
        if why:
            self.plan.refuse(sheet, n, '', f"{p.name}: {why}")
            return
        edit, real = C.player_edit(p, values, self.plan.edits.get(key))
        if not real:
            self.moved.discard(p.who)
            return
        self.plan.edits[key] = edit
        self.plan.touched.add(key)
        self.plan.change(sheet, n, f"{p.name}: {', '.join(card['said'])}")

    def new_player(self, s, n, row):
        """A Players row without an Id: a new player, through the card as Add player does."""
        typed = {'look': None, 'ratings': {}, 'team': FA}
        try:
            pos = _text(s.cell(row, 'pos') or '').upper()
        except F.SheetError:
            pos = ''
        for key in EDITABLE + ('ovr',):
            try:
                value = s.cell(row, key)
                if value is None:
                    continue
                if key == 'team':
                    typed[key] = self.team(value)
                elif key == 'birth':
                    typed[key] = F.as_date(value).isoformat()
                elif key == 'style':
                    typed[key] = str(_style(value, pos))
                elif key in ('num', 'height', 'weight', 'head', 'skin', 'eyes', 'ovr'):
                    typed[key] = str(F.as_int(value))
                else:
                    typed[key] = _text(value)
            except F.SheetError as err:
                self.plan.refuse(PLAYERS, n, HEADER[key], err)
                return
        labels = model.GOALIE_ATTRIBUTES if typed.get('pos', '').upper() == 'G' else model.SKATER_ATTRIBUTES
        typed['pos'] = str(typed.get('pos', '')).upper()
        values, problem = C.read(typed, labels, True, self.choices, None, self.snap.heads)
        if problem:
            self.plan.refuse(PLAYERS, n, '', f"New player: {problem}")
            return
        why = C.refusal(None, values, False, self.snap.by_who)
        if why:
            self.plan.refuse(PLAYERS, n, '', f"{values['first']} {values['last']}: {why}")
            return
        who, edit = C.new_player(values)
        if who in self.plan.edits:
            self.plan.refuse(PLAYERS, n, '', f"{values['first']} {values['last']} is a new player already (an earlier "
                             "row or an earlier edit)")
            return
        self.plan.edits[who] = edit
        self.plan.touched.add(who)
        self.plan.change(PLAYERS, n, f"New player {values['first']} {values['last']}, {values['pos']}, OVR "
                         f"{values['ovr']}, {self.choices.get(values['team'], values['team'])}")

    # --- contracts -------------------------------------------------------------------------------------------
    def contracts(self):
        s = self.sheet(CONTRACTS, CONTRACT_COLUMNS)
        if s is None:
            return
        if not s.has('id'):
            self.plan.refuse(CONTRACTS, 0, ID, "the sheet has no Id column: export again")
            return
        snap = self.snap
        R = snap.R
        scale = contracts.scale_of(gamepatch.is_patch_roster(R))
        clubs = contracts.contract_clubs(R)
        head = dict(CONTRACT_COLUMNS)
        seen = set()
        for n, row in s.rows:
            p = self.person(CONTRACTS, n, s, row)
            if p is None:
                continue
            if p.who in seen:
                self.plan.refuse(CONTRACTS, n, ID, "this player is in the sheet twice: the first row is used")
                continue
            seen.add(p.who)
            now = contracts.deal_of(R.P, p.prow, scale)
            ext = now.get('ext')
            shown = {'cap': now['cap'], 'years': now['years'], 'two_way': bool(now['two_way']),
                     'ext_years': ext[0] if ext else 0, 'ext_cap': ext[1] if ext else 0}
            wanted, bad = dict(shown), False
            for key in ('cap', 'years', 'two_way', 'ext_years', 'ext_cap'):
                try:
                    value = s.cell(row, key)
                    if value is None:
                        continue
                    wanted[key] = _yes(value) if key == 'two_way' else F.as_int(value)
                except F.SheetError as err:
                    self.plan.refuse(CONTRACTS, n, head[key], err)
                    bad = True
            if bad or wanted == shown:
                continue
            home = contracts.contract_home(R.P, p.prow, set(p.teams), clubs)
            if home is None:
                self.plan.refuse(CONTRACTS, n, '', f"{p.name} is on no club and with no NHL organisation: no contract")
                continue
            if p.who in self.moved:
                self.plan.refuse(CONTRACTS, n, '', f"{p.name} changes team in this file: import the move first, then "
                                 "export again for his contract")
                continue
            if wanted['two_way'] and not home[1]:
                self.plan.refuse(CONTRACTS, n, head['two_way'], "two-way only in an NHL organisation (a club's deal has "
                                 "no farm)")
                continue
            for key in ('cap', 'ext_cap'):
                if wanted[key] != shown[key]:           # the contract window's steps of $5,000
                    wanted[key] = max(0, min(round(wanted[key] / 5000) * 5000, 99_995_000))
            two = 1 if wanted['two_way'] else 0
            ext_two = ext[2] if ext and wanted['ext_years'] == ext[0] and wanted['ext_cap'] == ext[1] else 0
            deal = {'cap': wanted['cap'], 'years': wanted['years'], 'two_way': two,
                    'ext': [wanted['ext_years'], wanted['ext_cap'], ext_two] if wanted['ext_years'] else None}
            if deal == {'cap': now['cap'], 'years': now['years'], 'two_way': now['two_way'], 'ext': ext}:
                continue
            problems = contracts.edit_problems(deal, nhl=home[1])
            if problems:
                self.plan.refuse(CONTRACTS, n, '', f"{p.name}: this contract cannot go into the roster: {problems[0]}")
                continue
            key = C.edit_key(self.plan.edits, p.who)
            e = dict(self.plan.edits.get(key) or {'label': p.name})
            e['contract'] = {'cap': int(deal['cap']), 'years': int(deal['years']), 'two_way': two,
                             'ext': [int(x) for x in deal['ext']] if deal['ext'] else None}
            self.plan.edits[key] = e
            self.plan.touched.add(key)
            said = [f"{head[k]} {self._money(k, shown[k])} → {self._money(k, wanted[k])}"
                    for k in ('cap', 'years', 'two_way', 'ext_years', 'ext_cap') if wanted[k] != shown[k]]
            self.plan.change(CONTRACTS, n, f"{p.name}: {', '.join(said)}")

    @staticmethod
    def _money(key, value):
        if key == 'two_way':
            return 'Yes' if value else 'No'
        return contracts.money(value) if key in ('cap', 'ext_cap') and value else value

    # --- the roster with the import ---------------------------------------------------------------------------
    def rebuilt(self):
        """The roster with the edits, as the editor would show it: the safety checks' findings and the edits the
        build had to leave out come into the plan. Returns the Snapshot. `rebuild(edits, teams, touched,
        touched_teams)`: the keys and slots this import changed, so the editor builds the roster as its Save would."""
        try:
            after, problems, skipped = self.rebuild(self.plan.edits, self.plan.teams, set(self.plan.touched),
                                                    set(self.plan.touched_teams))
        except Exception as err:            # the build's own words; the import is still previewed
            self.plan.problems.append(f"The roster could not be made with these changes: {err}")
            return self.snap
        self.plan.problems.extend(problems or [])
        labels = {(self.plan.edits.get(k) or {}).get('label') for k in self.plan.touched}
        labels |= {self.snap.team_name(int(t)) for t in self.plan.touched_teams}
        for row in skipped or []:
            if row[2] in labels:
                self.plan.notes.append(f"Left out by the roster: {row[2]}: {row[3]}")
        for key in sorted(self.plan.touched):
            e = self.plan.edits.get(key) or {}
            if e.get('new') and key not in after.by_who:
                self.plan.notes.append(f"{e.get('label', key)} could not be added (the roster has no room for "
                                       "another player, or his team is full).")
        return after

    def follow(self, who):
        """The person key a player shown as `who` at export has in the roster with the import (a rename moves it)."""
        ahead = {k: w for w, k in C.renamed(self.plan.edits).items()}
        key = C.edit_key(self.old_edits, who)
        return ahead.get(key, who)

    # --- lines and strategy -----------------------------------------------------------------------------------
    def lines(self, after):
        slot_names = list(LN.S)
        columns = [('slot', 'Slot'), ('team', 'Team')] + [(s, LN.slot_label(s)) for s in slot_names] + \
            list(LETTER_COLUMNS)
        s = self.sheet(LINES, columns)
        if s is None:
            return
        if not s.has('slot'):
            self.plan.refuse(LINES, 0, 'Slot', "the sheet has no Slot column: export again")
            return
        snap = self.snap
        rows = []
        for n, row in s.rows:
            try:
                slot = F.as_int(s.cell(row, 'slot'))
            except F.SheetError as err:
                self.plan.refuse(LINES, n, 'Slot', err)
                continue
            if slot is None or slot not in snap.rosters or slot in snap.copies:
                self.plan.refuse(LINES, n, 'Slot', "there is no such team: export again")
                continue
            rows.append((n, row, slot))
        teams = {slot for _, _, slot in rows}
        before = model.lines_of(snap, teams)
        now = before if after is snap else model.lines_of(after, teams)
        seen = set()
        for n, row, slot in rows:
            if slot in seen:
                self.plan.refuse(LINES, n, 'Slot', "this team is in the sheet twice: the first row is used")
                continue
            seen.add(slot)
            self.team_lines(s, n, row, slot, before[slot], now[slot], after)

    def team_lines(self, s, n, row, slot, before, now, after):
        """A Lines row with a changed cell is taken whole, as typed: a blank cell keeps the slot as the import's moves
        left it, an unchanged cell whose player left the team too; a changed cell must name a player of the team."""
        snap, label = self.snap, dict(LETTER_COLUMNS)
        name = snap.team_name(slot)
        exported = {}
        if before is not None:
            slots0, letters0, _ = before
            exported = {k: line_cell(snap.by_who[w]) for k, w in slots0.items() if w in snap.by_who}
            for kind, _ in LETTER_COLUMNS:
                exported[kind] = _letter_cell(snap, letters0, kind)
        typed, changed = {}, []
        for key in list(LN.S) + [kind for kind, _ in LETTER_COLUMNS]:
            try:
                value = s.cell(row, key)
            except F.SheetError as err:
                self.plan.refuse(LINES, n, label.get(key) or LN.slot_label(key), err)
                return
            if value is None:
                continue
            typed[key] = value
            if not _same_text(value, exported.get(key)):
                changed.append(key)
        if not changed:
            return
        if now is None:
            self.plan.refuse(LINES, n, '', f"{name} cannot dress 2 goalies and 18 skaters: no lines")
            return
        slots, letters, players = now
        slots = dict(slots)
        wanted = {kind: {w for w, l in letters.items() if l == kind} for kind, _ in LETTER_COLUMNS}
        for key, value in typed.items():
            try:
                if key in label:
                    wanted[key] = set() if _text(value).lower() in NOBODY else \
                        {self.line_player(part, players, after) for part in str(value).split(';') if part.strip()}
                else:
                    slots[key] = self.line_player(value, players, after)
            except F.SheetError as err:
                if key in changed:
                    self.plan.refuse(LINES, n, label.get(key) or LN.slot_label(key), err)
                    return
                # unchanged since the export, but its player left the team in this file: the slot stays as dealt
        both = wanted['C'] & wanted['A']
        if both:
            self.plan.refuse(LINES, n, label['A'],
                             f"{players[min(both)]['name']} cannot be captain and alternate at once")
            return
        letters = {w: kind for kind, who in wanted.items() for w in who}
        if slots == now[0] and letters == now[1]:
            return
        pos = {w: p['pos'] for w, p in players.items()}
        names = {w: p['name'] for w, p in players.items()}
        problems = LN.check_lineup(slots, letters, pos, names, nhl=slot in L.NHL_PRIMARY, repeats=True,
                                   free_letters=True)
        if problems:
            self.plan.refuse(LINES, n, '', f"{name}: {problems[0]}")
            return
        mine = dict(self.plan.teams.get(str(slot)) or {})
        mine['lines'] = {'slots': dict(sorted(slots.items())), 'letters': dict(sorted(letters.items()))}
        self.plan.teams[str(slot)] = mine
        self.plan.touched_teams.add(str(slot))
        said = [label.get(key) or LN.slot_label(key) for key in changed]
        self.plan.change(LINES, n, f"{name}: {', '.join(said)}")

    def line_player(self, value, players, after):
        """A Lines cell -> the person key of a player on the team: 'Last, First [Id]' (the Id wins) or a name only
        one player of the team has."""
        text = _text(value)
        m = re.search(r'\[(\d+)\]$', text) or re.fullmatch(r'(\d+)', text)
        if m:
            p = self.snap.players.get(int(m.group(1)))
            who = self.follow(p.who) if p is not None else None
            if who is None:
                raise F.SheetError(f"no player with the Id {m.group(1)} in this roster: export again")
            if who not in players:
                raise F.SheetError(f"{p.name} is not on this team")
            return who
        low = text.lower()
        hits = []
        for w, info in players.items():
            first, _, last = info['name'].partition(' ')
            if low in (info['name'].lower(), f"{last}, {first}".lower(), f"{last} {first}".lower()):
                hits.append(w)
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise F.SheetError(f"two players of the team are called {text}: write Last, First [Id]")
        raise F.SheetError(f"no player called {text} on this team: write Last, First [Id]")

    def strategy(self):
        columns = _strategy_columns()
        s = self.sheet(STRATEGY, [('slot', 'Slot'), ('team', 'Team')] + columns)
        if s is None:
            return
        if not s.has('slot'):
            self.plan.refuse(STRATEGY, 0, 'Slot', "the sheet has no Slot column: export again")
            return
        snap = self.snap
        header = dict(columns)
        seen = set()
        for n, row in s.rows:
            try:
                slot = F.as_int(s.cell(row, 'slot'))
            except F.SheetError as err:
                self.plan.refuse(STRATEGY, n, 'Slot', err)
                continue
            base = ST.read(snap.R, slot) if slot is not None and slot not in snap.copies and slot in snap.rosters \
                else None
            if base is None:
                self.plan.refuse(STRATEGY, n, 'Slot', "there is no such team: export again")
                continue
            if slot in seen:
                self.plan.refuse(STRATEGY, n, 'Slot', "this team is in the sheet twice: the first row is used")
                continue
            seen.add(slot)
            changed, said, bad = {}, [], False
            for field, _ in columns:
                try:
                    value = s.cell(row, field)
                    if value is None or _same_text(value, _strategy_cell(field, base[field])):
                        continue
                    number = self.strategy_value(field, value)
                except F.SheetError as err:
                    self.plan.refuse(STRATEGY, n, header[field], err)
                    bad = True
                    continue
                if number != base[field]:
                    changed[field] = number
                    said.append(f"{header[field]} {_strategy_cell(field, base[field])} → {_strategy_cell(field, number)}")
            if bad or not changed:
                continue
            ok, problems = ST.clean(changed)
            if problems:
                self.plan.refuse(STRATEGY, n, '', f"{snap.team_name(slot)}: {problems[0]}")
                continue
            mine = dict(self.plan.teams.get(str(slot)) or {})
            values = dict(mine.get('strategy') or {})
            values.update(ok)
            mine['strategy'] = dict(sorted(ST.clean(values)[0].items()))
            self.plan.teams[str(slot)] = mine
            self.plan.touched_teams.add(str(slot))
            self.plan.change(STRATEGY, n, f"{snap.team_name(slot)}: {', '.join(said)}")

    @staticmethod
    def strategy_value(field, value):
        if field in ST.CHOICES and isinstance(value, str) and not value.strip().isdigit():
            words = [w.lower() for w in ST.CHOICES[field][1]]
            if _text(value).lower() in words:
                return words.index(_text(value).lower())
            raise F.SheetError(f"{value!r}: pick one of {', '.join(ST.CHOICES[field][1])}")
        return F.as_int(value)


def plan(book, snap, my_edits, team_edits, rebuild=None):
    """What the workbook `book` ({sheet: rows} or the file's bytes) changes in the roster `snap` the editor shows, on
    top of the edits `my_edits` / `team_edits` (never changed here). SheetError: the file cannot be read."""
    if isinstance(book, (bytes, bytearray)):
        book = F.read_book(bytes(book))
    return _Import(book, snap, my_edits, team_edits, rebuild).run()

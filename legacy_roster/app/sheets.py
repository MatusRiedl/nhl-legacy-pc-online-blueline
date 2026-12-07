"""Spreadsheets in the Roster tab, without a window toolkit: export the roster the editor shows as a workbook, import
one as the editor's own edits, take an import back.

An import is the same as typing on the card: sheets/book.py turns the changed cells into edits.json entries through
the card's own checks (editor/card.py), the Lines and Strategy tabs' rules and the contract window's. A preview lists
every change and every refused cell first; Apply puts them into the editor's edits (and edits.json, as every edit
does) and the roster is rebuilt with them; nothing reaches a save until the player presses Save in the Save bar, which
runs the safety checks and keeps a backup (AGENTS rules 1 and 3). Take back puts the entries from before the import
back, until the roster is saved.
"""
import copy
import datetime
import os
import threading

from .. import __version__
from ..editor import model
from ..sheets import book as B, files as F

SLICE = 'sheets'
SAVE_KINDS = ['Excel workbook (*.xlsx)', 'CSV files in a zip (*.zip)', 'All files (*.*)']
OPEN_KINDS = ['Spreadsheet (*.xlsx;*.zip)', 'All files (*.*)']
PREVIEW_LINES = 40                  # changes / refused cells listed per sheet, then "and N more"
NO_ROSTER = "Pick a roster in Setup first."
BUSY = "Wait until the roster is read."
FROM_FILE = ("This is the roster file an export starts from: import a spreadsheet into a roster of the game's save "
             "folder (pick it in Setup).")
CLOSE_IT = "close it in Excel (or the program that has it open) and try again"


def _plural(n, word):
    return f"1 {word}" if n == 1 else f"{n} {word}s"


class SheetsController:
    def __init__(self, host, editor):
        self.host, self.editor = host, editor
        self.lock = threading.RLock()
        self.preview = None         # {'plan', 'view', 'base': (edits, teams), 'source'}: an import read, not applied
        self.taken = None           # what Take back puts back: {'source', 'old', 'old_teams', 'new', 'new_teams', ...}
        self.report = None          # {'title', 'lines'}: a file that could not be read or written
        editor.sheets = self

    def changed(self):
        self.host.changed(SLICE)

    def roster_done(self):
        """The roster was saved, or another one is shown (the editor says so, under its lock): Take back is over."""
        with self.lock:
            if self.taken is not None:
                self.taken = None
                self.changed()

    # --- export ------------------------------------------------------------------------------------------------
    def _export_why(self):
        ed = self.editor
        if ed.snap is None:
            return BUSY if ed.busy else NO_ROSTER
        if ed.busy:
            return BUSY
        return None

    def export(self):
        """Save the roster shown (with this visit's edits) as a workbook the player picks: .xlsx, or CSV files in a
        .zip."""
        ed = self.editor
        with ed.lock:
            why = self._export_why()
            if why:
                ed.set_status(why, 'warn')
                return
            snap, teams = ed.snap, copy.deepcopy(ed.teams)
            name = (ed.slot.name if ed.slot is not None else '') or "roster"
        safe = ''.join(c if c.isalnum() or c in ' -_' else ' ' for c in name).strip() or "roster"
        default = f"{safe} {datetime.date.today().isoformat()}.xlsx"
        path = self.host.ask_save("Export the roster to a spreadsheet", default, SAVE_KINDS)
        if not path:
            return
        zipped = path.lower().endswith('.zip')
        if not zipped and not path.lower().endswith('.xlsx'):
            path += '.xlsx'
        try:
            tables = B.export_tables(snap, teams, __version__)
            blob = F.to_csv_zip(tables) if zipped else F.to_xlsx(tables)
            with open(path, 'wb') as f:
                f.write(blob)
        except PermissionError:
            ed.set_status(f"{os.path.basename(path)} could not be written: {CLOSE_IT}.", 'bad')
            return
        except (OSError, ValueError) as err:
            ed.set_status(f"The spreadsheet could not be saved: {getattr(err, 'strerror', None) or err}.", 'bad')
            return
        players = len(tables[1].rows)
        ed.set_status(f"Exported {_plural(players, 'player')} to {os.path.basename(path)}. Change cells there, save the "
                      "file, then press Import.", 'good')

    # --- import ------------------------------------------------------------------------------------------------
    def _import_why(self):
        ed = self.editor
        why = self._export_why()
        if why:
            return why
        if getattr(ed.slot, 'file', False):
            return FROM_FILE
        return None

    def import_file(self):
        """Read a workbook the player picks and preview what it changes."""
        ed = self.editor
        with ed.lock:
            why = self._import_why()
        if why:
            ed.set_status(why, 'warn')
            return
        path = self.host.ask_open("Pick a spreadsheet to import", OPEN_KINDS)
        if not path:
            return
        source = os.path.basename(path)
        try:
            if os.path.getsize(path) > F.X.MAX_FILE:
                self._report(f"Import {source}", [("The file is bigger than 5 MB: it is not a Blueline export.", 'bad')])
                return
            with open(path, 'rb') as f:
                data = f.read()
        except PermissionError:
            self._report(f"Import {source}", [(f"The file could not be read: {CLOSE_IT}.", 'bad')])
            return
        except OSError as err:
            self._report(f"Import {source}", [(f"The file could not be read: {err.strerror or err}.", 'bad')])
            return
        self.import_bytes(data, source)

    def import_bytes(self, data, source="the file"):
        """Preview what the workbook `data` (its bytes) changes in the roster shown. The roster is built with the
        changes in a worker, as the editor's Save would build it."""
        ed = self.editor
        with ed.lock:
            if self._import_why():
                return
            view, snap = ed.view, ed.snap
            mine, teams = copy.deepcopy(ed.edits), copy.deepcopy(ed.teams)
            session, session_teams = set(ed.session), set(ed.session_teams)
            raw, offset, season = ed.raw_bytes, ed.offset, ed.season
            names = ed.league_names()
            patched = getattr(view[0], 'patched', False)

        def rebuild(edits, team_edits, touched, touched_teams):
            keys, slots = session | set(touched), session_teams | set(touched_teams)
            res = model.apply_edits(raw, {k: v for k, v in edits.items() if k in keys},
                                    {k: v for k, v in team_edits.items() if k in slots}, season)
            skipped = [r for r in res.log if r[0] == 'edits' and r[1] == 'edit skipped']
            return model.Snapshot(res.data, offset, season, farm_ahl=patched, league_names=names), res.problems, skipped

        def job():
            try:
                return B.plan(data, snap, mine, teams, rebuild), None
            except (ValueError, OSError) as err:        # F.SheetError is a ValueError
                return None, str(err)

        def done(result):
            plan, error = result
            with self.lock:
                self.preview, self.report = None, None
                if error:
                    self.report = {'title': f"Import {source}",
                                   'lines': [{'text': f"The file could not be read: {error}", 'tone': 'bad'}]}
                    ed.status = ("The spreadsheet could not be read.", 'bad')
                elif ed.view is not view:
                    self.report = {'title': f"Import {source}",
                                   'lines': [{'text': "The roster changed while the file was read: import it again.",
                                              'tone': 'warn'}]}
                    ed.status = ("Import the spreadsheet again.", 'warn')
                else:
                    self.preview = {'plan': plan, 'view': view, 'base': (mine, teams), 'source': source}
                    ed.status = ("The spreadsheet is read: check the changes, then press Apply.", 'info')
            self.changed()
        ed._work("Reading the spreadsheet...", job, done)

    def _report(self, title, lines):
        with self.lock:
            self.preview = None
            self.report = {'title': title, 'lines': [{'text': t, 'tone': tone} for t, tone in lines]}
        self.changed()

    def apply(self):
        """Put the previewed changes into the editor's edits (and edits.json); the roster is rebuilt with them."""
        ed = self.editor
        with ed.lock, self.lock:
            pv = self.preview
            if pv is None or ed.busy:
                return
            plan = pv['plan']
            if ed.view is not pv['view'] or (ed.edits, ed.teams) != pv['base']:
                self.preview = None
                self.report = {'title': f"Import {pv['source']}",
                               'lines': [{'text': "The roster or your edits changed since the file was read: import "
                                                  "it again.", 'tone': 'warn'}]}
                self.changed()
                return
            self.preview = None
            if plan.empty:
                self.changed()
                return
            keys, slots = set(plan.touched), set(plan.touched_teams)
            self.taken = {'source': ed.source, 'title': pv['source'],
                          'old': {k: copy.deepcopy(ed.edits.get(k)) for k in keys},
                          'old_teams': {k: copy.deepcopy(ed.teams.get(k)) for k in slots},
                          'new': {k: copy.deepcopy(plan.edits.get(k)) for k in keys},
                          'new_teams': {k: copy.deepcopy(plan.teams.get(k)) for k in slots},
                          'session': {k for k in keys if k not in ed.session},
                          'session_teams': {k for k in slots if k not in ed.session_teams}}
            for k in keys:
                if plan.edits.get(k) is None:
                    ed.edits.pop(k, None)
                else:
                    ed.edits[k] = copy.deepcopy(plan.edits[k])
            for k in slots:
                if plan.teams.get(k) is None:
                    ed.teams.pop(k, None)
                else:
                    ed.teams[k] = copy.deepcopy(plan.teams[k])
            ed.session |= keys
            ed.session_teams |= slots
            ed._edits_saved()
            ed._edits_saved(players=False)
            ed.player, ed.card_open, ed.pending_photo = None, False, None       # the card's player is the old roster's
            n = len(keys) + len(slots)
            ed.next_note = (f"Imported {_plural(n, 'change')} from {pv['source']}. Press Save to write them into the "
                            "roster; Take back import undoes them.", 'good')
        self._forget(slots)
        ed.refresh()
        self.changed()

    def take_back(self):
        """Put the edits from before the last import back (those changed again since keep the newer edit)."""
        ed = self.editor
        with ed.lock, self.lock:
            t = self.taken
            if t is None or ed.busy or ed.source != t['source']:
                return
            self.taken = None
            kept = 0
            for store, session, old, new, added in ((ed.edits, ed.session, t['old'], t['new'], t['session']),
                                                     (ed.teams, ed.session_teams, t['old_teams'], t['new_teams'],
                                                      t['session_teams'])):
                for k, before in old.items():
                    if store.get(k) != new.get(k):          # changed again after the import: the newer edit stays
                        kept += 1
                        continue
                    if before is None:
                        store.pop(k, None)
                    else:
                        store[k] = before
                    if k in added:
                        session.discard(k)
            ed._edits_saved()
            ed._edits_saved(players=False)
            ed.player, ed.card_open, ed.pending_photo = None, False, None
            ed.next_note = ((f"The import of {t['title']} is taken back"
                             + (f" ({_plural(kept, 'edit')} made since stay)" if kept else "") + "."), 'info')
            slots = set(t['old_teams'])
        self._forget(slots)
        ed.refresh()
        self.changed()

    def _forget(self, slots):
        """The Lines and Strategy tabs drop what they keep unapplied for the teams an import changed, so a kept draft
        does not cover the file's lines (never called with the editor's lock held: a follower takes its own first)."""
        teams = {int(s) for s in slots if str(s).lstrip('-').isdigit()}
        if not teams:
            return
        for tab in ('lines', 'strategy'):
            f = self.editor.followers.get(tab)
            if f is not None and hasattr(f, 'forget'):
                f.forget(teams)

    def close(self):
        with self.lock:
            self.preview, self.report = None, None
        self.changed()

    # --- what the page shows -----------------------------------------------------------------------------------
    def _preview_view(self):
        pv = self.preview
        if pv is None:
            return None
        plan = pv['plan']
        groups = []
        for sheet in B.SHEETS:
            items = [(row, text) for s, row, text in plan.changes if s == sheet]
            bad = [(row, column, why) for s, row, column, why in plan.refused if s == sheet]
            if not items and not bad:
                continue
            groups.append({'sheet': sheet, 'count': len(items), 'refused_count': len(bad),
                           'changes': [{'row': r, 'text': t} for r, t in items[:PREVIEW_LINES]],
                           'more': max(0, len(items) - PREVIEW_LINES),
                           'refused': [{'row': r, 'column': c, 'why': w} for r, c, w in bad[:PREVIEW_LINES]],
                           'refused_more': max(0, len(bad) - PREVIEW_LINES)})
        n = len(plan.touched) + len(plan.touched_teams)
        if n:
            summary = (f"{_plural(n, 'change')} to put into the roster"
                       + (f"; {_plural(len(plan.refused), 'cell')} left out (in red)" if plan.refused else "") + ".")
        elif plan.refused:
            summary = f"Nothing to put in: {_plural(len(plan.refused), 'cell')} left out (in red)."
        else:
            summary = "Nothing changed: every cell is as the roster has it."
        return {'source': pv['source'], 'summary': summary, 'groups': groups,
                'stale': plan.stale if n or plan.refused else '',
                'notes': plan.notes[:PREVIEW_LINES], 'problems': plan.problems[:PREVIEW_LINES],
                'problems_note': ("With these changes the roster does not pass the safety checks: Save will refuse it "
                                  "until they are put right." if plan.problems else ''),
                'apply': {'enabled': n > 0 and not self.editor.busy, 'text': f"Apply {_plural(n, 'change')}" if n
                          else "Apply"}}

    def snapshot(self):
        ed = self.editor
        with ed.lock, self.lock:
            export_why, import_why = self._export_why(), self._import_why()
            t = self.taken
            if t is not None and ed.source != t['source'] and not ed.busy and ed.source is not None:
                self.taken = t = None               # the roster was saved (or another one picked): My edits takes over
            back = t is not None and ed.source == t['source']
            return {'export': {'enabled': export_why is None, 'tip': export_why or
                               "Save every player, rating, contract, team, line and strategy of this roster as an "
                               "Excel file (or CSV files in a zip)."},
                    'import': {'enabled': import_why is None, 'tip': import_why or
                               "Read a spreadsheet exported here and changed in Excel: a preview shows every change "
                               "before anything goes in."},
                    'take_back': {'enabled': back and not ed.busy,
                                  'tip': f"Undo the import of {t['title']} (until you save)." if back else ''},
                    'preview': self._preview_view(),
                    'report': self.report}

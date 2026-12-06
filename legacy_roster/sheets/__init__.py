"""The Roster editor's spreadsheets: export every player, rating, contract, team, line-up, strategy and piece of
equipment to an Excel workbook (or a CSV zip), and read one back as edits that go through the editor's own checks.

- xlsx.py: a small reader and writer for .xlsx files (zip + XML, standard library only).
- files.py: tables, limits, the formula guard, the CSV zip, typed cells.
- book.py: the roster's sheets and the plan of an import (what changes, what is refused and why).
"""

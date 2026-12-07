"""Rosters with teams in NHL Legacy Native's leagues 16-31 (port 1.0.4+, its "more leagues"; a tester's ask, 2026-12-07).

The port saves the league field with 5 bits when a team is in league 16-31 (16-21 are the game's own groups, 22-31 free for
mods). The program never moves a team there (rule 2); it shows such teams under their league's name, keeps them through an
update and a save, and says which game can load such a roster."""
import os

import pytest

from legacy_roster import datasource, layout as L, pipeline, savedata
from legacy_roster.editor import model
from legacy_roster.roster import Roster

from .test_native import INI, fake_native, port, window   # noqa: F401 (fixtures)

MOD, GROUP = 238, 239           # two custom slots of the community roster, switched off there
OWN = 240                       # a custom slot a modder switched on and filled


def with_port_leagues(raw, own=False):
    """`raw` as the port saves it with "more leagues": the league field 5 bits, slot MOD in league 22, GROUP in 16."""
    R = Roster(raw)
    R.T.widen('jjMx', 5)
    R.T.set(MOD, 'jjMx', 22)
    R.T.set(GROUP, 'jjMx', 16)
    if own:     # a modder's own team in league 18, switched on, with the players of a prospect pool moved onto it
        pool = next(t for t in range(32, min(L.MIRROR_OF)) if 'System' in R.team_name(t))
        R.T.set(OWN, 'jjMx', 18)
        R.T.set(OWN, 'NYKk', 1)
        R.T.set(OWN, 'JkmY', 'Test Club')
        for e, *_ in R.team_roster(pool):
            R.U.set(e, 'BSXd', OWN)
    return R.f.build()


def test_league_names_of_the_port():
    assert L.league_name(0) == 'NHL' and L.league_name(13) == 'Custom'
    assert [L.league_name(n) for n in (16, 18, 21, 22, 31)] == ['CHL', 'KHL', 'Legends', 'League 22', 'League 31']
    names = L.parse_league_names(" 22 = KHL ;23=AHL; 40=Nope; x=1; 24= ;16=Juniors")
    assert names == {22: 'KHL', 23: 'AHL', 16: 'Juniors'}
    assert [L.league_name(n, names) for n in (16, 22, 23, 24)] == ['Juniors', 'KHL', 'AHL (23)', 'League 24']
    assert L.league_name(77) == 'Other'


def test_the_port_settings_name_the_leagues(tmp_path, monkeypatch):
    monkeypatch.delenv('NHL_MORE_LEAGUES', raising=False)
    monkeypatch.delenv('NHL_LEAGUE_NAMES', raising=False)
    found = savedata.Native(str(fake_native(tmp_path / 'a')))
    assert not found.more_leagues and found.league_names == {}
    found = savedata.Native(str(fake_native(tmp_path / 'b', INI + "[game]\nmore_leagues = 1\nleague_names = 22=KHL;23=Liga\n")))
    assert found.more_leagues and found.league_names == {22: 'KHL', 23: 'Liga'}
    monkeypatch.setenv('NHL_LEAGUE_NAMES', '22=Other KHL')
    assert found.league_names == {22: 'Other KHL'}


def test_the_roster_editor_lists_teams_under_the_ports_leagues(base_bytes):
    raw = with_port_leagues(base_bytes)
    assert L.port_leagues(Roster(raw)) and not L.port_leagues(Roster(base_bytes))
    snap = model.Snapshot(raw, league_names={22: 'KHL'})
    assert snap.team_league[MOD] == 'KHL' and snap.team_league[GROUP] == 'CHL'
    assert model.Snapshot(raw).team_league[MOD] == 'League 22'


def test_an_update_keeps_teams_in_the_ports_leagues_and_a_second_changes_nothing(base_bytes, pack):
    """A slot in league 16-31 is never taken for a prospect pool or an extra club, even switched off; the wider field stays."""
    raw = with_port_leagues(base_bytes, own=True)
    steps = pipeline.steps_for(pack)

    def update(src):
        data = datasource.gather(Roster(src), set(steps), pack, offline=True)
        res = pipeline.build(src, data, steps)
        assert res.ok, res.problems[:5]
        return res.data
    first = update(raw)
    R = Roster(first)
    assert R.T.field('jjMx').bits == 5
    assert [(R.T.get(t, 'jjMx'), R.team_name(t), R.T.get(t, 'NYKk')) for t in (MOD, GROUP)] == [
        (22, Roster(raw).team_name(MOD), 0), (16, Roster(raw).team_name(GROUP), 0)]
    assert not R.team_roster(MOD) and not R.team_roster(GROUP)
    # the modder's own team keeps its league, name and switch; players a real club lists go to it, as on any custom team
    assert (R.T.get(OWN, 'jjMx'), R.T.get(OWN, 'NYKk'), R.team_name(OWN)) == (18, 1, 'Test Club') and R.team_roster(OWN)
    assert update(first) == first


def test_setup_says_which_game_loads_such_a_roster(window, port, base_bytes, monkeypatch):   # noqa: F811
    from legacy_roster.app import texts as X
    from legacy_roster.app.online import OnlineController
    from .test_app import FakeHost, wait
    monkeypatch.delenv('NHL_MORE_LEAGUES', raising=False)
    found = savedata.find_rpcs3(str(port))
    source = savedata.DiscSlot(savedata.NATIVE_TITLE, str(port / 'game'))
    slot = savedata.install(found.savedata, source, with_port_leagues(base_bytes), 'Leagues')
    window.set_rpcs3(str(port))
    wait(lambda: not window.scanning and slot.folder in window.port_rosters)
    s = next(s for s in window.slots if s.folder == slot.folder)
    assert window.misfit(s) == X.MISFIT_MORE_LEAGUES and window.misfit_chip(s) == "turn on More leagues"
    with open(port / 'nhl_settings.ini', 'a', encoding='utf-8') as f:
        f.write("[game]\nmore_leagues = 1\n")
    assert window.misfit(s) is None
    window.selected = s.folder
    assert OnlineController(FakeHost(), window).bring() == ('Leagues', X.ONLINE_PORT_LEAGUES)
    window.rpcs3 = type('R', (), {'native': False, 'plain': False})()
    assert window.misfit(s) == X.MISFIT_LEAGUES

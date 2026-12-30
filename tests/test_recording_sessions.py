import asyncio
from dataclasses import replace

from juice_lyrics.services.catalogue import CataloguePage
from juice_lyrics.services.recording_sessions import join_sessions
from juice_lyrics.tui.icons import NERD
from test_tui_browse import _app, _open_browse, _result, _submit, _text


def _song(number, title, era="DRFL", category="unreleased"):
    return replace(_result(number, title), era=era, category=category)


def _session(number, title, era="DRFL"):
    return replace(_result(number, title, downloadable=False), era=era, category="recording_session", length=None,
                   facts=(("Vocal takes", "42"),))


def _shape(results):
    return [(song.song_id, song.recording.song_id if song.recording else None) for song in results]


def test_a_song_and_its_session_join_in_either_order():
    song, session = _song(1, "Money’s Hunt "), _session(2, "money's  hunt")
    assert _shape(join_sessions((song, session))) == [(1, 2)]
    assert _shape(join_sessions((session, song))) == [(1, 2)]


def test_sessions_stay_when_it_is_unclear_or_nothing_matches():
    two_songs = (_song(1, "Go"), _song(2, "Go"), _session(3, "Go"))
    two_sessions = (_song(1, "Go"), _session(2, "Go"), _session(3, "Go"))
    versions = (_song(1, "Fenty (v1)"), _session(2, "Fenty"))
    for results in (two_songs, two_sessions, versions):
        assert join_sessions(results, complete=True) == results


def test_the_era_decides_between_songs_with_the_same_name():
    results = (_song(1, "Tick", "WOD"), _song(2, "Tick", "GB&GR"), _session(3, "Tick", "GB&GR"))
    assert _shape(join_sessions(results, complete=True)) == [(1, None), (2, 3)]


def test_another_era_only_joins_when_every_entry_is_known():
    results = (_session(1, "Well", "GB&GR"), _song(2, "Well", "POST"))
    assert join_sessions(results) == results
    assert _shape(join_sessions(results, complete=True)) == [(2, 1)]
    rival = (*results, _song(3, "Well", "WOD"))
    assert join_sessions(rival, complete=True) == rival


def test_browse_shows_one_row_and_joins_across_pages(tmp_path):
    first = (*(_song(n, f"Song {n}") for n in range(1, 50)), _session(50, "Split"))
    second = (_song(51, "Split"), _session(52, "Alone"))

    def search(settings, query, **kwargs):
        page = kwargs["page"]
        return CataloguePage((first, second)[page - 1], page, 50, 52, 2 if page == 1 else None, None)

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test(size=(120, 40)) as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "split")
            await pilot.press("end")
            await pilot.app.workers.wait_for_complete()
            await pilot.pause()
            browse = app.screen
            assert _shape(browse.results)[-2:] == [(51, 50), (52, None)]
            assert browse.selected.song_id == 51
            rows = _text(app, "#browse-results").splitlines()
            assert NERD.session in rows[49] and NERD.no_audio not in rows[50]
            assert "51 songs" in _text(app, "#browse-status")
            details = _text(app, "#browse-details")
            assert "Has a recording session" in details and "Vocal takes" in details
            await pilot.press("end")
            assert "Recording session, no audio on the site" in _text(app, "#browse-details")

    asyncio.run(scenario())


def test_a_category_filter_still_shows_the_session_icon(tmp_path):
    def search(settings, query, **kwargs):
        if kwargs["category"] == "recording_session":
            return (_session(2, "One"), _session(3, "Elsewhere"))
        return (_song(1, "One"),)

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test(size=(120, 40)) as pilot:
            await _open_browse(app, pilot)
            browse = app.screen
            from juice_lyrics.tui.screens.browse import SearchRequest

            browse._start_search(SearchRequest("one", "unreleased", None, 1, False))
            await pilot.app.workers.wait_for_complete()
            await pilot.pause()
            assert _shape(browse.results) == [(1, 2)]
            assert "Has a recording session" in _text(app, "#browse-details")

    asyncio.run(scenario())

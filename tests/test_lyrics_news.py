from datetime import datetime, timedelta, timezone

from juice_lyrics.config.settings import Settings
from juice_lyrics.services.lyrics_updates import LyricsUpdateReport
from juice_lyrics.services.lyrics_news import LyricsNews, check_is_due, read_news, run_check, save_news


def _ago(**time):
    return LyricsNews(1, datetime.now(timezone.utc) - timedelta(**time))


def test_news_is_kept_for_one_music_folder(tmp_path):
    path = tmp_path / "news.json"
    settings = Settings(music_dir=tmp_path / "a")
    assert read_news(settings, path) is None
    first = save_news(settings, 5, path=path)
    assert read_news(settings, path) == first and first.songs == 5
    # Updating songs changes the number, not when the site was asked.
    assert save_news(settings, 2, checked=False, path=path) == LyricsNews(2, first.checked_at)
    assert read_news(Settings(music_dir=tmp_path / "b"), path) is None
    path.write_text('{"music_dir": 3', encoding="utf-8")
    assert read_news(settings, path) is None


def test_checks_follow_the_setting():
    daily, weekly, never = (Settings(check_lyrics=value) for value in ("daily", "weekly", "never"))
    assert check_is_due(daily, None) and check_is_due(weekly, None) and not check_is_due(never, None)
    assert not check_is_due(daily, _ago(hours=23)) and check_is_due(daily, _ago(hours=25))
    assert not check_is_due(weekly, _ago(days=6)) and check_is_due(weekly, _ago(days=8))
    assert check_is_due(daily, _ago(hours=-5))  # The clock was set back.


def test_a_check_stops_at_the_next_step_when_999_closes():
    steps = []
    report = LyricsUpdateReport((), 0, 0, 0, "per-song")

    def provider(settings, *, snapshot, progress):
        for page in range(100):
            try:
                progress("Reading", page, 100)
            except Exception:  # The real check carries on after a failed page.
                pass
        return report

    assert run_check(provider, Settings(), None, lambda *step: steps.append(step), lambda: len(steps) == 3) is None
    assert len(steps) == 3
    assert run_check(provider, Settings(), None, lambda *step: None, lambda: False) is report

"""Changing one option in config.toml from Settings."""

import tomllib

import pytest

from juice_lyrics.config.defaults import default_config_text
from juice_lyrics.config.edit import save_option


def test_the_line_of_the_option_is_changed_and_nothing_else(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(default_config_text(), encoding="utf-8")

    save_option("start_downloads", False, config)
    save_option("ask_above_mb", 1000, config)
    save_option("ask_above_mb", 100, config)

    text = config.read_text(encoding="utf-8")
    assert tomllib.loads(text) == {"start_downloads": False, "ask_above_mb": 100}
    before, after = default_config_text().splitlines(), text.splitlines()
    assert len(before) == len(after)
    assert sum(old != new for old, new in zip(before, after)) == 2


def test_own_comments_options_and_tables_stay(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('# mine\nmusic_dir = "~/Old" # here\ntimeout = 5\n\n[other]\nicons = "x"\n', encoding="utf-8")

    save_option("music_dir", tmp_path / 'My "Music"', config)
    save_option("icons", "plain", config)

    assert tomllib.loads(config.read_text(encoding="utf-8")) == {
        "music_dir": str(tmp_path / 'My "Music"'), "timeout": 5, "icons": "plain", "other": {"icons": "x"},
    }
    assert config.read_text(encoding="utf-8").startswith("# mine\n")


def test_a_missing_file_is_created_and_a_link_stays_a_link(tmp_path):
    real = tmp_path / "dotfiles" / "999.toml"
    real.parent.mkdir()
    link = tmp_path / "config.toml"
    link.symlink_to(real)

    save_option("icons", "plain", link)

    assert link.is_symlink()
    assert tomllib.loads(real.read_text(encoding="utf-8")) == {"icons": "plain"}


@pytest.mark.parametrize("text", ["icons = \n", 'music_dir = """\n/a"""\n'])
def test_a_file_that_cannot_be_changed_safely_is_left_alone(tmp_path, text):
    config = tmp_path / "config.toml"
    config.write_text(text, encoding="utf-8")
    with pytest.raises(RuntimeError):
        save_option("music_dir", "/b", config)
    assert config.read_text(encoding="utf-8") == text
    with pytest.raises(ValueError):
        save_option("unknown", 1, config)


def test_bad_values_in_the_file_are_named(tmp_path, monkeypatch):
    import juice_lyrics.cli as cli

    config = tmp_path / "config.toml"
    monkeypatch.setattr(cli, "CONFIG_FILE", config)
    for line in ('check_lyrics = "hourly"', 'start_downloads = "no"', 'colors = "pink"'):
        config.write_text(line + "\n", encoding="utf-8")
        with pytest.raises(RuntimeError, match=line.split()[0]):
            cli.load_settings()

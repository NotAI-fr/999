"""Default config generation: `999 config init` and first-run creation."""

from __future__ import annotations

import argparse
import dataclasses
import tomllib

import pytest


def test_default_config_lists_every_setting_and_loads_as_defaults(tmp_path, monkeypatch):
    import juice_lyrics.cli as cli
    from juice_lyrics.config.defaults import OPTIONS, default_config_text
    from juice_lyrics.config.settings import Settings

    text = default_config_text()
    # Every user-facing Settings field is documented (lyrics_dir is deprecated).
    internal = {"lyrics_dir", "lyrics_dir_explicit"}
    fields = {f.name for f in dataclasses.fields(Settings)} - internal
    assert {key for key, _, _ in OPTIONS} == fields
    for key in fields:
        assert f"# {key} = " in text

    # As written (all commented out) it changes nothing.
    config = tmp_path / "config.toml"
    monkeypatch.setattr(cli, "CONFIG_FILE", config)
    config.write_text(text, encoding="utf-8")
    assert tomllib.loads(text) == {}
    assert cli.load_settings() == Settings()

    # Uncommenting every option gives the same defaults back.
    uncommented = "\n".join(
        line[2:] if any(line.startswith(f"# {k} = ") for k in fields) else line
        for line in text.splitlines()
    )
    assert set(tomllib.loads(uncommented)) == fields
    config.write_text(uncommented, encoding="utf-8")
    assert cli.load_settings() == Settings()


def test_config_init_never_replaces_without_force_and_backs_up_with_it(tmp_path, monkeypatch, capsys):
    import juice_lyrics.cli as cli

    config = tmp_path / "999" / "config.toml"
    monkeypatch.setattr(cli, "CONFIG_FILE", config)
    assert cli.command_config(argparse.Namespace(action="init", force=False)) == 0
    assert "# music_dir = " in config.read_text(encoding="utf-8")

    config.write_text('timeout = 60\n', encoding="utf-8")
    with pytest.raises(RuntimeError, match="already exists"):
        cli.command_config(argparse.Namespace(action="init", force=False))
    assert config.read_text(encoding="utf-8") == 'timeout = 60\n'

    capsys.readouterr()
    assert cli.command_config(argparse.Namespace(action="init", force=True)) == 0
    backups = list(config.parent.glob("config.toml.bak-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == 'timeout = 60\n'
    assert "# timeout = " in config.read_text(encoding="utf-8")
    assert str(backups[0]) in capsys.readouterr().out


def test_config_init_print_writes_nothing(tmp_path, monkeypatch, capsys):
    import juice_lyrics.cli as cli
    from juice_lyrics.config.defaults import default_config_text

    config = tmp_path / "config.toml"
    monkeypatch.setattr(cli, "CONFIG_FILE", config)
    assert cli.main(["config", "init", "--print"]) == 0
    assert capsys.readouterr().out == default_config_text()
    assert not config.exists()


def test_first_run_creates_config_once_and_keeps_user_edits(tmp_path, monkeypatch, capsys):
    import juice_lyrics.cli as cli

    config = tmp_path / "999" / "config.toml"
    monkeypatch.setattr(cli, "CONFIG_FILE", config)
    assert cli.main(["config", "show"]) == 0
    assert config.exists()
    assert "Created default config" in capsys.readouterr().err

    config.write_text('timeout = 45\n', encoding="utf-8")
    assert cli.main(["config", "show"]) == 0
    captured = capsys.readouterr()
    assert "Created default config" not in captured.err
    assert config.read_text(encoding="utf-8") == 'timeout = 45\n'


def test_first_run_tolerates_unwritable_config_folder(tmp_path):
    from juice_lyrics.config.defaults import ensure_default_config

    blocker = tmp_path / "not-a-folder"
    blocker.write_text("", encoding="utf-8")
    assert ensure_default_config(blocker / "config.toml") is False

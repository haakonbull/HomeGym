"""Defaults that work on a stock machine, .env on top."""

import datetime as dt

import pytest

from homegym.settings import (
    PROJECT_ROOT,
    Settings,
    SettingsError,
    load_settings,
)


def env_file(tmp_path, text):
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


class TestDefaults:
    def test_defaults_resolve_inside_the_project(self):
        settings = load_settings(env_file=PROJECT_ROOT / "no-such-env-file")
        assert settings == Settings()
        assert (
            settings.workbook_path
            == PROJECT_ROOT / "examples" / "example_workouts.xlsx"
        )
        assert settings.session_log_path == PROJECT_ROOT / "session_log.sqlite3"

    def test_the_spec_numbers(self):
        settings = Settings()
        assert settings.fallback_interval == dt.timedelta(minutes=5)
        assert settings.default_exercise_time == dt.timedelta(seconds=60)
        assert settings.stretch_markers == ("_no_stretching_before_this_",)
        assert settings.no_stretch_markers == ("_x_", "_nostretch_")
        assert settings.no_stretch_before_markers == (
            "_no_stretches_before_this_",
            "_nostretchpriorthis_",
            "_nostretchprior_",
            "_nopri_",
            "_noprior_",
            "_no_prior_",
            "_no_stretch_prior_",
            "__no_stretch_prior__",
            "_no_stretches_prior_",
            "_no_stretch_before_",
            "_no_stretches_before_",
        )
        assert settings.no_stretch_after_markers == (
            "_no_stretches_after_this_",
            "_nostretchafterthis_",
            "_nostretchafter_",
            "_noafter_",
            "_no_after_",
            "_no_stretch_after_",
            "_no_stretches_after_",
        )
        assert settings.allow_stretches_after_last_exercise is True
        assert settings.voice is None  # the machine's own default voice
        assert settings.speech_rate == 250  # brisk but clear, in words per minute


class TestEnvOverrides:
    def test_every_kind_of_value_overrides(self, tmp_path):
        settings = load_settings(
            env_file(
                tmp_path,
                """
                # my machine
                WORKBOOK_PATH=my_workouts.xlsx
                WORKOUTS_PATH=workouts.json
                FALLBACK_INTERVAL_SECONDS=240
                DEFAULT_EXERCISE_TIME_SECONDS=90
                STRETCH_MARKERS=_x_, _stretch_from_now_
                NO_STRETCH_MARKERS=_nostretch_, _rest_only_
                NO_STRETCH_BEFORE_MARKERS=_no_stretches_before_this_, _rest_only_before_
                NO_STRETCH_AFTER_MARKERS=_no_stretches_after_this_, _rest_only_after_
                ALLOW_STRETCHES_AFTER_LAST_EXERCISE=yes
                COLLISIONS={"deadlift": ["back stretch"]}
                VOICE="Microsoft Zira Desktop"
                SPEECH_RATE=180
                SESSION_LOG_PATH=C:/elsewhere/log.sqlite3
                WEBVIEW_PORT=9000
                """,
            )
        )
        assert settings.workbook_path == PROJECT_ROOT / "my_workouts.xlsx"
        assert settings.workouts_path == PROJECT_ROOT / "workouts.json"
        assert settings.fallback_interval == dt.timedelta(minutes=4)
        assert settings.default_exercise_time == dt.timedelta(seconds=90)
        assert settings.stretch_markers == ("_x_", "_stretch_from_now_")
        assert settings.no_stretch_markers == ("_nostretch_", "_rest_only_")
        assert settings.no_stretch_before_markers == (
            "_no_stretches_before_this_",
            "_rest_only_before_",
        )
        assert settings.no_stretch_after_markers == (
            "_no_stretches_after_this_",
            "_rest_only_after_",
        )
        assert settings.allow_stretches_after_last_exercise is True
        assert settings.collisions == {"deadlift": ("back stretch",)}
        assert settings.voice == "Microsoft Zira Desktop"
        assert settings.speech_rate == 180
        assert settings.session_log_path.as_posix() == "C:/elsewhere/log.sqlite3"
        assert settings.webview_port == 9000

    def test_untouched_keys_keep_their_defaults(self, tmp_path):
        settings = load_settings(env_file(tmp_path, "WEBVIEW_PORT=9000\n"))
        assert settings.workouts_path is None
        assert settings.fallback_interval == dt.timedelta(minutes=5)
        assert settings.allow_stretches_after_last_exercise is True

    def test_can_turn_off_stretches_after_last_exercise(self, tmp_path):
        settings = load_settings(
            env_file(tmp_path, "ALLOW_STRETCHES_AFTER_LAST_EXERCISE=false\n")
        )
        assert settings.allow_stretches_after_last_exercise is False

    def test_unknown_key_is_named(self, tmp_path):
        with pytest.raises(SettingsError, match="FALLBACK_INTERVAL_SECS"):
            load_settings(env_file(tmp_path, "FALLBACK_INTERVAL_SECS=240\n"))

    @pytest.mark.parametrize(
        "line",
        [
            "FALLBACK_INTERVAL_SECONDS=soon",
            "FALLBACK_INTERVAL_SECONDS=0",
            "WEBVIEW_PORT=99999",
            "COLLISIONS=not json",
            'COLLISIONS={"deadlift": "back stretch"}',
            "ALLOW_STRETCHES_AFTER_LAST_EXERCISE=maybe",
            "VOICE=",
            "just some words",
        ],
    )
    def test_bad_values_fail_loudly(self, tmp_path, line):
        with pytest.raises(SettingsError):
            load_settings(env_file(tmp_path, line + "\n"))

    @pytest.mark.parametrize(
        "text",
        [
            "EDITOR_PORT=8231\n",
            "WEBVIEW_PORT=8232\n",
            "EDITOR_PORT=9000\nWEBVIEW_PORT=9000\n",
        ],
    )
    def test_the_editor_and_the_session_view_need_a_port_each(self, tmp_path, text):
        with pytest.raises(SettingsError, match="EDITOR_PORT and WEBVIEW_PORT"):
            load_settings(env_file(tmp_path, text))

    def test_the_editor_port_is_read(self, tmp_path):
        assert (
            load_settings(env_file(tmp_path, "EDITOR_PORT=9001\n")).editor_port == 9001
        )

    def test_duplicate_key_is_rejected_naming_both_lines(self, tmp_path):
        # A key set twice must not silently let the later line win; the error
        # names the key and both offending line numbers so the user can fix it.
        text = (
            "WEBVIEW_PORT=9000\n"  # line 1
            "SPEECH_RATE=180\n"  # line 2
            "WEBVIEW_PORT=9001\n"  # line 3: duplicate of line 1
        )
        with pytest.raises(SettingsError) as exc:
            load_settings(env_file(tmp_path, text))
        message = str(exc.value)
        assert "WEBVIEW_PORT" in message
        assert "line 1" in message  # the first occurrence
        assert "line 3" in message  # the duplicate

    def test_duplicate_detection_ignores_comments_and_blank_lines(self, tmp_path):
        # Comment and blank lines between the two occurrences must not throw off
        # the reported line numbers or hide the duplicate.
        text = (
            "\n"  # line 1: blank
            "# a note\n"  # line 2: comment
            "VOICE=David\n"  # line 3
            "\n"  # line 4: blank
            "VOICE=Zira\n"  # line 5: duplicate
        )
        with pytest.raises(SettingsError, match="line 3"):
            load_settings(env_file(tmp_path, text))

    def test_non_duplicate_keys_still_load(self, tmp_path):
        # The check must not false-positive on distinct keys.
        settings = load_settings(
            env_file(tmp_path, "WEBVIEW_PORT=9000\nSPEECH_RATE=180\n")
        )
        assert settings.webview_port == 9000
        assert settings.speech_rate == 180


def test_settings_know_which_keys_were_set(tmp_path):
    settings = load_settings(
        env_file(tmp_path, "WORKBOOK_PATH=examples/example_workouts.xlsx\n")
    )
    assert settings.env_keys == frozenset({"WORKBOOK_PATH"})
    assert settings == Settings()  # the same settings, whichever way they came

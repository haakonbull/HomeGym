"""The editor's voice check, with a silent engine and a stand-in for the player.

No test here speaks: the sentence goes to :class:`FakeEngine` or to a player
that only records, and tests/conftest.py refuses the real voice to them all.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time

import pytest

from homegym import edit, session_lock, speech, store, voice_check
from homegym.session_lock import SessionLock, lock_path
from homegym.settings import Settings
from homegym.voice_check import NO_VOICE, SENTENCE, VoiceCheckError

DAVID = "Microsoft David Desktop - English (United States)"
ZIRA = "Microsoft Zira Desktop - English (United States)"


class FakeEngine:
    def __init__(self, voices=((DAVID, "id-david"), (ZIRA, "id-zira"))):
        self._voices = list(voices)
        self._name = self._voices[0][0] if self._voices else None
        self.told = []

    def voices(self):
        return list(self._voices)

    def set_voice(self, voice_id):
        self.told.append(("voice", voice_id))
        self._name = next(name for name, own in self._voices if own == voice_id)

    def voice_name(self):
        return self._name

    def set_rate(self, rate):
        self.told.append(("rate", rate))

    def say(self, text):
        self.told.append(("say", text))


# --- The sentence -----------------------------------------------------------------


@pytest.mark.parametrize("name", [ZIRA, "microsoft zira desktop"])
def test_the_sentence_is_said_as_a_session_would(name):
    engine = FakeEngine()
    settings = Settings(voice=name, speech_rate=180)
    assert voice_check.say_sentence(settings, engine) == (ZIRA, True)
    assert engine.told == [("voice", "id-zira"), ("rate", 180), ("say", SENTENCE)]


def test_with_no_voice_named_the_pcs_own_speaks():
    engine = FakeEngine()
    assert voice_check.say_sentence(Settings(speech_rate=200), engine) == (DAVID, True)
    assert engine.told == [("rate", 200), ("say", SENTENCE)]


def test_a_voice_that_is_not_here_is_said_to_be_missing():
    engine = FakeEngine()
    settings = Settings(voice="Some Other Voice", speech_rate=200)
    assert voice_check.say_sentence(settings, engine) == (DAVID, False)
    assert engine.told == [("rate", 200), ("say", SENTENCE)]


@pytest.mark.parametrize(
    "wanted, installed",
    [
        (None, True),
        (ZIRA, True),
        ("Microsoft Zira Desktop", True),
        (DAVID, False),  # a male voice this PC does not have
        ("Microsoft Jon", False),  # one in another language
    ],
)
def test_a_pc_with_one_voice_speaks_with_it_whatever_is_asked_for(wanted, installed):
    engine = FakeEngine(voices=[(ZIRA, "id-zira")])
    spoken = voice_check.say_sentence(Settings(voice=wanted), engine)
    assert spoken == (ZIRA, installed)
    assert engine.told[-1] == ("say", SENTENCE)


def test_a_pc_with_no_voice_says_nothing_and_tells_why():
    engine = FakeEngine(voices=())
    with pytest.raises(VoiceCheckError) as raised:
        voice_check.say_sentence(Settings(), engine)
    assert str(raised.value) == NO_VOICE
    assert engine.told == []


def test_play_speaks_through_the_real_engines_place(monkeypatch):
    pytest.importorskip("pythoncom")
    engine = FakeEngine()
    monkeypatch.setattr(speech, "SapiEngine", lambda: engine)
    assert voice_check.play(Settings(voice=ZIRA, speech_rate=180)) == (ZIRA, True)
    assert engine.told[-1] == ("say", SENTENCE)


class _ComError(Exception):
    """Shaped like pywin32's com_error."""

    def __init__(self, strerror, excepinfo):
        super().__init__(-2147352567, strerror, excepinfo, None)
        self.strerror = strerror
        self.excepinfo = excepinfo


@pytest.mark.parametrize(
    "failure, reason",
    [
        (_ComError("Exception occurred.", (0, None, "No device. ", None, 0, 0)), None),
        (_ComError("No device.", None), None),
        (_ComError("No device.", (0, None, None, None, 0, 0)), None),
        (RuntimeError("No device"), None),
        (RuntimeError(), "RuntimeError"),
    ],
)
def test_a_failure_to_speak_is_told_in_plain_words(monkeypatch, failure, reason):
    pytest.importorskip("pythoncom")

    def fails():
        raise failure

    monkeypatch.setattr(speech, "SapiEngine", fails)
    with pytest.raises(VoiceCheckError) as raised:
        voice_check.play(Settings())
    said = f"The voice could not be played: {reason or 'No device'}."
    assert str(raised.value) == said


def test_play_lets_go_of_com_also_when_it_fails(monkeypatch):
    pythoncom = pytest.importorskip("pythoncom")
    calls = []
    monkeypatch.setattr(pythoncom, "CoInitialize", lambda: calls.append("in"))
    monkeypatch.setattr(pythoncom, "CoUninitialize", lambda: calls.append("out"))
    monkeypatch.setattr(speech, "SapiEngine", lambda: FakeEngine(voices=()))
    with pytest.raises(VoiceCheckError):
        voice_check.play(Settings())
    assert calls == ["in", "out"]


# --- The editor -------------------------------------------------------------------


class _Player:
    """Records what it is asked to play. With ``hold`` it speaks until
    ``end`` is set, like a long sentence or a voice that is stuck."""

    def __init__(self, installed=True, fails=None, hold=False):
        self.installed = installed
        self.fails = fails
        self.played = []
        self.speaking = threading.Event()
        self.end = threading.Event()
        self.hold = hold

    def __call__(self, settings):
        self.played.append((settings.voice, settings.speech_rate))
        self.speaking.set()
        if self.hold:
            assert self.end.wait(30), "the test never ended the sentence"
        if self.fails is not None:
            raise self.fails
        return DAVID, self.installed


class _Started:
    def __init__(self):
        self.code = None

    def poll(self):
        return self.code


@pytest.fixture
def editor(tmp_path):
    """Makes editors with a player of the test's own; each is stopped after,
    and every sentence ended. ``starts`` counts the sessions started."""
    path = tmp_path / "workouts.json"
    document = {
        "schema": 4,
        "tonight": {"exercise_set": "Legs", "stretch_set": "Pool"},
        "pools": {"exercises": [], "stretches": []},
        "exercise_sets": [{"name": "Legs", "rows": [{"name": "squat", "time": 240}]}],
        "stretch_sets": [{"name": "Pool", "rows": [{"name": "calf", "time": 30}]}],
    }
    path.write_text(store.dumps(document), encoding="utf-8")
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    free = probe.getsockname()[1]
    probe.close()
    assert free not in (8231, 8232)
    made = []

    def make(player, settings=None, **kwargs):
        settings = Settings(speech_rate=250) if settings is None else settings
        starts = []

        def starter(command):
            starts.append(command)
            return _Started()

        server = edit.EditServer(
            path,
            settings,
            port=0,
            session_port=free,
            starter=starter,
            session_settings=lambda: Settings(workouts_path=path),
            voice_player=player,
            **kwargs,
        )
        server.starts = starts
        server.start()
        made.append((server, player))
        return server

    yield make
    for server, player in made:
        if player is not None:
            player.end.set()
        server.stop()


def post(server, path="/api/voice-check", body=b"{}", host=None, **headers):
    sent = {
        "Origin": f"http://127.0.0.1:{server.port}",
        "X-Edit-Token": server.token,
        "Content-Type": "application/json",
        "Host": host or f"127.0.0.1:{server.port}",
    }
    sent.update({k.replace("_", "-"): v for k, v in headers.items()})
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=30)
    try:
        connection.request(
            "POST", path, body, {k: v for k, v in sent.items() if v is not None}
        )
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def in_thread(function, *args, **kwargs):
    """Run ``function`` beside the test; ``answer()`` waits for its result."""
    results = []
    thread = threading.Thread(
        target=lambda: results.append(function(*args, **kwargs)), daemon=True
    )
    thread.start()

    def answer():
        thread.join(30)
        assert results, "no answer"
        return results[0]

    return answer


def test_the_voice_and_the_speed_on_the_page_are_played(editor, tmp_path):
    player = _Player()
    server = editor(player)
    before = sorted(p.name for p in tmp_path.iterdir())
    body = json.dumps({"voice": ZIRA, "speech_rate": 180}).encode()
    status, answer = post(server, body=body)
    assert (status, answer["voice"], answer["installed"]) == (200, ZIRA, True)
    # Blank on the page: this PC's own values.
    assert post(server) == (200, {"voice": None, "installed": True, "spoke": DAVID})
    assert player.played == [(ZIRA, 180), (None, 250)]
    # Nothing is saved by it.
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_what_is_saved_does_not_count_only_what_the_page_holds(editor, tmp_path):
    (tmp_path / "settings.json").write_text('{"voice": "Zira"}', encoding="utf-8")
    player = _Player()
    assert post(editor(player), body=b'{"voice": "David"}')[0] == 200
    assert player.played == [("David", 250)]


def test_the_settings_file_of_this_pc_wins(editor):
    player = _Player()
    own = Settings(voice="David", speech_rate=300, env_keys=frozenset({"VOICE"}))
    server = editor(player, own)
    status, answer = post(server, body=b'{"voice": "Zira", "speech_rate": 180}')
    assert (status, answer["voice"]) == (200, "David")
    assert player.played == [("David", 180)]


def test_a_voice_that_is_not_here_is_named_and_so_is_the_one_that_spoke(editor):
    server = editor(_Player(installed=False))
    assert post(server, body=b'{"voice": "Some Other Voice"}') == (
        200,
        {"voice": "Some Other Voice", "installed": False, "spoke": DAVID},
    )


def test_a_voice_that_fails_is_told_and_can_be_tried_again(editor):
    player = _Player(fails=VoiceCheckError(NO_VOICE))
    server = editor(player)
    assert post(server) == (503, {"error": NO_VOICE})
    player.fails = None
    assert post(server)[0] == 200


def test_a_value_that_is_wrong_is_named_as_on_the_page(editor):
    server = editor(_Player())
    said = post(server, body=b'{"speech_rate": 0}')[1]["error"]
    assert said.startswith("Speech rate: expected a whole number above zero")
    said = post(server, body=b'{"voice": ""}')[1]["error"]
    assert said.startswith("Voice: expected the name of a voice")


@pytest.mark.parametrize(
    "body, status",
    [
        (b'{"voice": ""}', 422),
        (b'{"voice": 3}', 422),
        (b'{"speech_rate": "fast"}', 422),
        (b'{"speech_rate": 0}', 422),
        (b'{"text": "say this"}', 400),
        (b'{"voice": "Zira", "fallback_interval": "1:00"}', 400),
        (b"[]", 400),
        (b"", 400),
    ],
)
def test_only_a_voice_and_a_speed_are_taken(editor, body, status):
    player = _Player()
    assert post(editor(player), body=body)[0] == status
    assert player.played == []


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": None},
        {"Origin": "http://evil.example"},
        {"X_Edit_Token": None},
        {"X_Edit_Token": "wrong"},
        {"host": "evil.example"},
    ],
)
def test_a_page_from_elsewhere_cannot_make_the_pc_speak(editor, headers):
    player = _Player()
    assert post(editor(player), **headers) == (403, {"error": "forbidden"})
    assert player.played == []


def test_a_form_from_another_site_cannot_either(editor):
    player = _Player()
    server = editor(player)
    assert post(server, Content_Type="text/plain")[0] == 415
    assert player.played == []


def test_two_presses_never_speak_at_once(editor):
    player = _Player(hold=True)
    server = editor(player)
    first = in_thread(post, server)
    assert player.speaking.wait(10)
    assert post(server) == (409, {"error": edit.VOICE_BUSY})
    player.end.set()
    assert first()[0] == 200
    assert len(player.played) == 1
    assert post(server)[0] == 200


def test_it_is_refused_while_a_session_started_here_runs(editor):
    player = _Player()
    server = editor(player)
    assert post(server, "/api/start", b"")[0] == 200
    # It holds no lock and shows no page: on its way in, or in its message box.
    assert post(server) == (409, {"error": f"{edit.SESSION_MESSAGE}."})
    server._started.code = 0
    assert post(server)[0] == 200
    assert len(player.played) == 1


def test_it_is_refused_while_a_session_holds_the_start_lock(editor, tmp_path):
    player = _Player()
    log = tmp_path / "elsewhere" / "session_log.sqlite3"
    log.parent.mkdir()
    server = editor(player, Settings(session_log_path=log))
    held = SessionLock(lock_path(log))
    assert held.acquire() and not held.broken
    try:
        assert post(server) == (409, {"error": edit.VOICE_IN_SESSION})
    finally:
        held.release()
    assert player.played == []
    assert post(server)[0] == 200


def test_it_is_refused_while_a_session_view_says_it_runs(editor, monkeypatch):
    player = _Player()
    server = editor(player)
    monkeypatch.setattr(server, "session_running", lambda: True)
    assert post(server) == (409, {"error": edit.VOICE_IN_SESSION})
    assert player.played == []


# --- Start workout while the voice speaks -----------------------------------------


def test_a_start_waits_for_the_sentence_to_end(editor):
    player = _Player(hold=True)
    server = editor(player)
    check = in_thread(post, server)
    assert player.speaking.wait(10)
    start = in_thread(post, server, "/api/start", b"")
    time.sleep(0.3)
    assert server.starts == []
    player.end.set()
    assert start() == (200, {"started": True})
    assert check()[0] == 200
    assert len(server.starts) == 1


def test_a_save_does_not_wait_for_the_voice_or_for_the_start(editor):
    player = _Player(hold=True)
    server = editor(player)
    in_thread(post, server)
    assert player.speaking.wait(10)
    in_thread(post, server, "/api/start", b"")
    time.sleep(0.3)
    # What a save holds while it writes is free.
    assert server._lock.acquire(timeout=1)
    server._lock.release()


def test_a_stuck_voice_does_not_stop_a_workout(editor):
    player = _Player(hold=True)
    server = editor(player, voice_wait=0.2)
    in_thread(post, server)
    assert player.speaking.wait(10)
    assert post(server, "/api/start", b"") == (200, {"started": True})
    assert len(server.starts) == 1
    # The voice still has its lock, so no second one comes on top of it.
    assert post(server) == (409, {"error": edit.VOICE_BUSY})


def test_no_new_sentence_while_a_start_that_gave_up_waiting_goes_on(
    editor, monkeypatch
):
    player = _Player(hold=True)
    server = editor(player, voice_wait=0.1)
    begun, go_on = threading.Event(), threading.Event()
    real = server._start_session

    def slow():
        begun.set()
        assert go_on.wait(30)
        return real()

    monkeypatch.setattr(server, "_start_session", slow)
    check = in_thread(post, server)
    assert player.speaking.wait(10)
    start = in_thread(post, server, "/api/start", b"")
    assert begun.wait(10)
    # The first sentence ends only now: its lock is free, the start is not done.
    player.end.set()
    assert check()[0] == 200
    assert post(server) == (409, {"error": edit.VOICE_BUSY})
    go_on.set()
    assert start() == (200, {"started": True})
    assert post(server) == (409, {"error": f"{edit.SESSION_MESSAGE}."})
    assert len(player.played) == 1


def test_a_refused_start_lets_the_voice_speak_after(editor, monkeypatch):
    player = _Player()
    server = editor(player)
    monkeypatch.setattr(session_lock, "is_free", lambda path: False)
    assert post(server, "/api/start", b"")[0] == 409
    monkeypatch.setattr(session_lock, "is_free", lambda path: True)
    assert post(server)[0] == 200


def test_stopping_the_editor_does_not_wait_for_a_stuck_voice(editor):
    player = _Player(hold=True)
    server = editor(player)
    in_thread(post, server)
    assert player.speaking.wait(10)
    began = time.monotonic()
    server.stop()
    assert time.monotonic() - began < 3
    # What still speaks is on a thread that ends with the process.
    assert all(t.daemon for t in threading.enumerate() if "process_request" in t.name)


def test_a_real_editor_plays_through_windows(editor, monkeypatch):
    # With no player given, voice_check.play is asked: here a stand-in.
    player = _Player()
    monkeypatch.setattr(voice_check, "play", player)
    assert post(editor(None), body=b'{"voice": "Zira"}')[0] == 200
    assert player.played == [("Zira", 250)]
    assert edit.VOICE_WAIT < 15  # the page gives up on a start after 15 s

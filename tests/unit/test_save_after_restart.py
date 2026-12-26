"""An editor that is stopped and started again under a page with unsaved work.

The new editor has a new token, so it refuses the page (403). The page then
reads the new token from the editor's own page and sends the request once more,
but only to an editor with the same workout file. Here a real editor is stopped
and started on a port of the test's own, and the page's two functions for it
run in node, with node's own fetch in place of the browser's.
"""

from __future__ import annotations

import http.client
import json
import shutil
import subprocess

import pytest

from homegym import edit, editor_page, store
from homegym.settings import Settings

EXAMPLE = edit.PROJECT_ROOT / "examples" / "example_workouts.json"


def _write(path):
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(EXAMPLE.read_bytes())
    return path


@pytest.fixture
def workouts(tmp_path):
    # An ampersand and a quote, which stand escaped in the page.
    return _write(tmp_path / "Tom & Ida's" / "workouts.json")


@pytest.fixture
def start():
    """Start an editor, on the port of an earlier one when it is given."""
    running = []

    def start(path, port=0):
        # Port 1: nothing answers there, so no session is ever found.
        server = edit.EditServer(path, Settings(), port=port, session_port=1)
        server.start()
        running.append(server)
        return server

    yield start
    for server in running:
        server.stop()


def _again(start, server, path):
    """Stop ``server`` and start a new one on its port."""
    port = server.port
    server.stop()
    return start(path, port)


def _put(server, token, body):
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    connection.request(
        "PUT",
        "/api/doc",
        json.dumps(body),
        {
            "Origin": f"http://127.0.0.1:{server.port}",
            "Content-Type": "application/json",
            "X-Edit-Token": token,
        },
    )
    response = connection.getresponse()
    answer = json.loads(response.read())
    connection.close()
    return response.status, answer


def _edited(server):
    """What a page that has read the file would save: one new time."""
    read = server.load()
    read["doc"]["pools"]["exercises"][0]["time"] = "9:59"
    return {"version": read["version"], "doc": read["doc"]}


# --- What the server does: nothing of its guard is changed ------------------------


def test_a_new_editor_refuses_the_token_of_the_one_before(start, workouts):
    first = start(workouts)
    body, before = _edited(first), workouts.read_bytes()
    second = _again(start, first, workouts)
    assert second.token != first.token
    assert _put(second, first.token, body) == (403, {"error": "forbidden"})
    assert workouts.read_bytes() == before


def test_the_new_token_saves_what_the_page_read_before_the_restart(start, workouts):
    first = start(workouts)
    body = _edited(first)
    second = _again(start, first, workouts)
    assert _put(second, second.token, body)[0] == 200
    assert b'"9:59"' in workouts.read_bytes()


# --- What the page does -----------------------------------------------------------

# node's fetch needs the whole address, and sends no Origin of its own. The
# parser finds the two tags as a browser's does, entities and all.
_PAGE = r"""
const given = JSON.parse(require("fs").readFileSync(0, "utf8"));
const realFetch = globalThis.fetch, sent = [];
globalThis.fetch = (url, options = {}) => {
  sent.push(`${options.method || "GET"} ${url}`);
  if (given.unreadable && url === "/") return Promise.reject(new Error("gone"));
  const headers = { ...options.headers, Origin: given.origin };
  if (given.spoiled && headers["X-Edit-Token"]) headers["X-Edit-Token"] = "x";
  return realFetch(given.origin + url, { ...options, headers });
};
const plain = (s) => s.replace(/&quot;/g, '"').replace(/&#x27;/g, "'")
  .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");
class DOMParser {
  parseFromString(text) {
    return { querySelector(selector) {
      const name = selector.match(/^meta\[name="([\w-]+)"\]$/)[1];
      const found = text.match(new RegExp(`<meta name="${name}" content="([^"]*)">`));
      return found && !(given.without === name) ? { content: plain(found[1]) } : null;
    } };
  }
}
const saveSignal = () => AbortSignal.timeout(10000);
const isDirty = () => given.dirty;
let token = given.token, docPath = given.path;
"""
_SAVE = r"""
(async () => {
  const res = await ask("/api/doc", { method: "PUT", limited: true,
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(given.body) });
  console.log(JSON.stringify({ status: res.status, refusal: res.refusal || null, sent, token }));
})();
"""

ONCE_MORE = ["PUT /api/doc", "GET /", "PUT /api/doc"]
NOT_AGAIN = ["PUT /api/doc", "GET /"]


# A save and a download on their way at once, both with the old token.
_TWO_AT_ONCE = r"""
(async () => {
  const [save, download] = await Promise.all([
    ask("/api/doc", { method: "PUT", limited: true,
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(given.body) }),
    ask("/api/download", { cache: "no-store" }),
  ]);
  console.log(JSON.stringify([save.status, save.refusal || null, download.status, download.refusal || null]));
})();
"""


def _page_saves(tmp_path, server, token, path, body, does=_SAVE, **more):
    js = editor_page._JS
    start = js.index("async function ask(")
    functions = js[start : js.index("function savePickSoon()", start)]
    script = tmp_path / "ask.js"
    script.write_text(_PAGE + functions + does, encoding="utf-8")
    given = {
        "origin": f"http://127.0.0.1:{server.port}",
        "token": token,
        "path": str(path),
        "body": body,
        "dirty": True,
        **more,
    }
    result = subprocess.run(
        ["node", str(script)],
        input=json.dumps(given),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


needs_node = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)


@needs_node
def test_with_the_token_it_has_the_page_asks_once(start, workouts, tmp_path):
    server = start(workouts)
    found = _page_saves(tmp_path, server, server.token, server.path, _edited(server))
    assert found["status"] == 200
    assert found["sent"] == ["PUT /api/doc"]


@needs_node
def test_after_a_restart_the_page_saves_with_the_new_token(start, workouts, tmp_path):
    first = start(workouts)
    body = _edited(first)
    second = _again(start, first, workouts)
    found = _page_saves(tmp_path, second, first.token, first.path, body)
    assert found == {
        "status": 200,
        "refusal": None,
        "sent": ONCE_MORE,
        "token": second.token,
    }
    assert b'"9:59"' in workouts.read_bytes()


@needs_node
def test_a_file_that_changed_meanwhile_is_still_not_written_over(
    start, workouts, tmp_path
):
    first = start(workouts)
    body = _edited(first)
    document = store.loads(workouts.read_text("utf-8"))
    document["pools"]["exercises"][0]["time"] = "8:58"
    workouts.write_text(store.dumps(document), encoding="utf-8", newline="\n")
    before = workouts.read_bytes()
    second = _again(start, first, workouts)
    found = _page_saves(tmp_path, second, first.token, first.path, body)
    assert (found["status"], found["sent"]) == (409, ONCE_MORE)
    assert workouts.read_bytes() == before


@needs_node
def test_the_editor_of_another_folder_never_gets_the_save(start, workouts, tmp_path):
    # The two files are alike to the byte, so the version would let it through.
    first = start(workouts)
    body = _edited(first)
    other = _write(tmp_path / "other" / "workouts.json")
    before = other.read_bytes()
    assert before == workouts.read_bytes()
    second = _again(start, first, other)
    assert second.load()["version"] == body["version"]
    found = _page_saves(tmp_path, second, first.token, first.path, body)
    assert (found["status"], found["sent"]) == (403, NOT_AGAIN)
    assert found["token"] == first.token
    assert str(second.path) in found["refusal"] and str(first.path) in found["refusal"]
    assert "still on this page" in found["refusal"]
    assert other.read_bytes() == before == workouts.read_bytes()


@needs_node
@pytest.mark.parametrize(
    "more, sent, says",
    [
        # An editor from before it said which file it has.
        ({"without": "edit-file"}, NOT_AGAIN, "does not tell which workout file"),
        ({"without": "edit-token"}, NOT_AGAIN, "has no new token"),
        ({"unreadable": True}, NOT_AGAIN, "could not be read"),
        # Refused also with the new token: once more, and no loop.
        ({"spoiled": True}, ONCE_MORE, "with its new token too"),
    ],
)
def test_when_it_does_not_help_the_page_says_why(
    start, workouts, tmp_path, more, sent, says
):
    first = start(workouts)
    body, before = _edited(first), workouts.read_bytes()
    second = _again(start, first, workouts)
    found = _page_saves(tmp_path, second, first.token, first.path, body, **more)
    assert (found["status"], found["sent"]) == (403, sent)
    assert says in found["refusal"]
    assert "keep it open, and do not reload it" in found["refusal"]
    assert workouts.read_bytes() == before


@needs_node
def test_with_nothing_unsaved_the_page_does_not_speak_of_changes(
    start, workouts, tmp_path
):
    first = start(workouts)
    body = _edited(first)
    second = _again(start, first, workouts)
    found = _page_saves(
        tmp_path, second, first.token, first.path, body, unreadable=True, dirty=False
    )
    assert "unsaved" not in found["refusal"]


@needs_node
def test_two_requests_refused_at_once_both_go_through(start, workouts, tmp_path):
    # The first takes over the new token before the second has looked for it.
    first = start(workouts)
    body = _edited(first)
    second = _again(start, first, workouts)
    found = _page_saves(
        tmp_path, second, first.token, first.path, body, does=_TWO_AT_ONCE
    )
    assert found == [200, None, 200, None]
    assert b'"9:59"' in workouts.read_bytes()


@needs_node
@pytest.mark.parametrize("same", [True, False])
def test_the_page_never_reads_another_file_in_by_itself(tmp_path, same):
    js = editor_page._JS
    begin = js.index("async function load() {")
    load = js[begin : js.index("\n}\n", begin) + 3]
    begin = js.index("const otherFile = ")
    words = js[begin : js.index("const stillHere", begin)]
    script = tmp_path / "load.js"
    script.write_text(
        "let doc = 'mine', version = 'v1', docPath = 'C:/a/workouts.json';\n"
        "let docReadAt, missed = ['kept'], perWeek, sessionsCounted, logNote, ei, si;\n"
        "let SETTINGS_DEFAULTS = {}, SETTINGS_LOCKED, settingsDoc, settingsVersion;\n"
        "let settingsPath, settingsError, saved, said = null;\n"
        "const h = () => null, $ = () => ({ replaceChildren() {} });\n"
        "const showFatal = (...words) => { said = words.join(' '); };\n"
        "const prepare = (d) => d, norm = (x) => x, docSnapshot = () => null;\n"
        "const sameText = () => null, ownSettings = () => null;\n"
        "const exerciseSets = () => [], stretchSets = () => [];\n"
        "const render = () => {}, checkSession = () => {};\n"
        "const fetch = async () => ({ ok: true, status: 200 });\n"
        "const readBody = async () => ({ json: { doc: { theirs: true },\n"
        f"  version: 'v2', path: '{'C:/a' if same else 'C:/b'}/workouts.json' }} }});\n"
        + words
        + load
        + "load().then(() => console.log(JSON.stringify([doc, version, docPath, said])));\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr
    doc, version, path, said = json.loads(result.stdout)
    assert path == "C:/a/workouts.json"
    if same:
        assert version == "v2" and said is None
    else:
        assert (doc, version) == ("mine", "v1")
        assert "C:/a/workouts.json" in said and "C:/b/workouts.json" in said


def test_no_notice_says_the_changes_are_lost():
    assert "changes here are lost" not in editor_page._JS
    # Every request with the token goes through ask(), but the two that act on
    # more than a file: they wait for the user to press once more.
    js = editor_page._JS
    direct = [line for line in js.splitlines() if '"X-Edit-Token": token' in line]
    assert len(direct) == 3
    assert "headers: { ...options.headers" in direct[0]
    assert "/api/start" in direct[1] and "/api/quit" in direct[2]

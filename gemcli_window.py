"""Ask models that only the Gemini window offers, by driving its mini chat through GemcliHelper."""
from __future__ import annotations

import contextlib
import ctypes
import fcntl
import json
import os
import re
import select
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable, Iterator

WINDOW_MODELS = {"neon": "Neon", "carbon": "Carbon"}
HELPER_APP = Path.home() / "Applications/GemcliHelper.app"
GEMINI_PROCESS = "Gemini.app/Contents/MacOS/Gemini$"

EXIT_ERROR = 1
EXIT_NO_APP = 3
EXIT_NO_PERMISSION = 6
EXIT_TIMEOUT = 124

HELPER_REPLY_SEC = 40
# GemcliHelper stops listing elements here, so a tree this big may be cut off.
HELPER_MAX_NODES = 5000
LAUNCH_SEC = 30
WINDOW_SEC = 8
STEP_SEC = 4
POLL_SEC = 0.1
ANSWER_POLL_SEC = 0.5
# How long the window may show neither progress nor an answer before that counts as a failure.
STALLED_SEC = 15
# Gemini ignores a window request sent the moment it becomes active.
FOCUS_SETTLE_SEC = 0.3
# Gemini may hide the chat if focus leaves too soon; each retry gives it longer.
OPEN_SETTLE_SEC = (0.8, 1.5, 2.5)
VANISH_CHECK_SEC = 0.8
# Opening the chat takes focus for about a second, so wait until nobody is typing.
TYPING_PAUSE_SEC = "2"

Node = dict
Find = Callable[[list], "Node | None"]


class WindowError(Exception):
    def __init__(self, message: str, code: int = EXIT_ERROR):
        super().__init__(message)
        self.code = code


class Helper:
    """JSON-lines conversation with GemcliHelper."""

    def __init__(self, path: Path):
        self.buffer = b""
        self.is_stuck = False
        self.folder = tempfile.mkdtemp(prefix="gemcli-")
        try:
            if path.suffix == ".app":
                # Started through `open`, so macOS checks the helper's own permission, not the terminal's.
                pipes = [os.path.join(self.folder, name) for name in ("in", "out")]
                for pipe in pipes:
                    os.mkfifo(pipe, 0o600)
                # O_RDWR keeps open() from blocking if the helper never starts.
                self.writer, self.reader = (os.open(pipe, os.O_RDWR) for pipe in pipes)
                self.process = subprocess.Popen(["open", "-n", "-g", "-W", "-a", str(path),
                                                 "--stdin", pipes[0], "--stdout", pipes[1]],
                                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                stderr=subprocess.DEVNULL)
            else:
                self.process = subprocess.Popen([str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                self.writer, self.reader = (os.dup(s.fileno()) for s in (self.process.stdin, self.process.stdout))
                self.process.stdin.close()
                self.process.stdout.close()
        except BaseException:
            shutil.rmtree(self.folder, ignore_errors=True)
            raise

    def call(self, cmd: str, **fields) -> dict:
        if self.is_stuck:
            raise WindowError("GemcliHelper is not responding.")
        data = (json.dumps({"cmd": cmd, **fields}) + "\n").encode()
        while data:
            data = data[os.write(self.writer, data):]
        deadline = time.monotonic() + HELPER_REPLY_SEC
        while b"\n" not in self.buffer:
            ready, _, _ = select.select([self.reader], [], [], max(0, deadline - time.monotonic()))
            chunk = os.read(self.reader, 65536) if ready else b""
            if not chunk:
                self.is_stuck = True
                raise WindowError("GemcliHelper is not responding.")
            self.buffer += chunk
        line, self.buffer = self.buffer.split(b"\n", 1)
        try:
            reply = json.loads(line)
        except ValueError:
            raise WindowError("GemcliHelper sent an unreadable reply.") from None
        if not reply.get("ok"):
            raise WindowError(f"Could not control the Gemini window: {reply.get('error')}")
        return reply

    def close(self) -> None:
        os.close(self.writer)
        os.close(self.reader)
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
        shutil.rmtree(self.folder, ignore_errors=True)


def find_helper() -> Path:
    path = Path(os.environ.get("GEMCLI_HELPER") or HELPER_APP)
    if not path.exists():
        raise WindowError("GemcliHelper was not found. Build it with helper/build.sh in the project folder.",
                          EXIT_NO_APP)
    return path


def by(role: str, description: str = "", identifier: str = "") -> Find:
    def find(nodes: list) -> Node | None:
        return next((n for n in nodes if n.get("role") == role and description in n.get("description", "")
                     and identifier in n.get("identifier", "")), None)
    return find


FIELD = by("AXTextArea", "Ask ")
TEMPORARY_FIELD = by("AXTextArea", "temporary chat")
MODEL_BUTTON = by("AXButton", identifier="tab_stop_model_selector")
SEND = by("AXButton", identifier="send_button")
STOP = by("AXButton", "Stop response")
COPY = by("AXButton", "Copy response")
CLOSE = by("AXButton", "Close mini chat")


def seconds_since_input() -> float:
    services = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    since = services.CGEventSourceSecondsSinceLastEventType
    since.restype = ctypes.c_double
    since.argtypes = [ctypes.c_int32, ctypes.c_uint32]
    left_click, right_click, key_down = 1, 3, 10
    return min(since(0, event) for event in (left_click, right_click, key_down))


def gemini_pid() -> int | None:
    found = subprocess.run(["pgrep", "-U", str(os.getuid()), "-f", GEMINI_PROCESS], capture_output=True, text=True)
    return int(found.stdout.split()[0]) if found.stdout.strip() else None


class MiniChat:
    def __init__(self, helper: Helper, deadline: float):
        self.helper = helper
        self.deadline = deadline
        self.user_pid: int | None = None

    def nodes(self) -> list:
        """Elements of the mini chat only; the main Gemini window is never touched."""
        kept: set = set()
        result = []
        everything = self.helper.call("tree").get("nodes", [])
        if len(everything) >= HELPER_MAX_NODES:
            raise WindowError("The Gemini windows hold too much text, so the answer might be read only in part. "
                              "Close the main Gemini window and try again.")
        for node in everything:
            is_mini = node["parent"] == -1 and node.get("title", "").startswith("Gemini Mini Chat")
            if is_mini or node["parent"] in kept:
                kept.add(node["id"])
                result.append(node)
        return result

    def check_time(self) -> None:
        if time.monotonic() >= self.deadline:
            raise WindowError("Gemini did not answer in time.", EXIT_TIMEOUT)

    def wait(self, find: Find, seconds: float, problem: str) -> Node:
        limit = time.monotonic() + seconds
        while True:
            node = find(self.nodes())
            if node:
                return node
            self.check_time()
            if time.monotonic() >= limit:
                raise WindowError(problem)
            time.sleep(POLL_SEC)

    def press(self, node: Node) -> None:
        self.helper.call("press", id=node["id"])

    def wait_for_typing_pause(self) -> None:
        pause = float(os.environ.get("GEMCLI_TYPING_PAUSE", TYPING_PAUSE_SEC))
        while pause and seconds_since_input() < pause:
            self.check_time()
            time.sleep(POLL_SEC)

    def running_pid(self) -> int:
        pid = gemini_pid()
        if pid:
            return pid
        self.helper.call("launch")
        limit = time.monotonic() + LAUNCH_SEC
        while not pid and time.monotonic() < limit:
            self.check_time()
            time.sleep(POLL_SEC)
            pid = gemini_pid()
        if not pid:
            raise WindowError("Gemini did not start.", EXIT_NO_APP)
        time.sleep(STEP_SEC)
        return pid

    def open(self, prompt: str) -> None:
        pid = self.running_pid()
        for settle in OPEN_SETTLE_SEC:
            self.open_once(pid, prompt, settle)
            time.sleep(VANISH_CHECK_SEC)
            if TEMPORARY_FIELD(self.nodes()):
                return
        raise WindowError("Gemini hides the mini chat right away. The question was not sent, try again.")

    def open_once(self, pid: int, prompt: str, settle: float) -> None:
        self.wait_for_typing_pause()
        self.user_pid = self.helper.call("state")["front_pid"]
        try:
            self.helper.call("activate", pid=pid)
            time.sleep(FOCUS_SETTLE_SEC)
            self.helper.call("menu", path=["File", "Open Mini Chat"])
            field = self.wait(FIELD, WINDOW_SEC, "The Gemini mini chat did not open. "
                                                  "Open Gemini and check that you are signed in.")
            if field.get("value", "").strip() not in ("", prompt.strip()):
                raise WindowError("The Gemini mini chat holds your draft. Send or clear it and try again.")
            if CLOSE(self.nodes()):
                raise WindowError("Another conversation is open in the Gemini mini chat. Close it and try again.")
            self.helper.call("menu", path=["File", "New Temporary Chat"])
            self.wait(TEMPORARY_FIELD, STEP_SEC, "Could not open a temporary Gemini chat.")
            time.sleep(settle)
        finally:
            with contextlib.suppress(WindowError):
                self.helper.call("activate", pid=self.user_pid)

    def choose_model(self, name: str) -> None:
        selected = by("AXButton", f"{name}, ", "tab_stop_model_selector")
        button = self.wait(MODEL_BUTTON, STEP_SEC, "The Gemini model menu was not found.")
        if selected([button]):
            return
        self.press(button)
        option = self.wait(lambda nodes: next((n for n in nodes if n.get("role") == "AXButton" and re.search(
            rf", \d\S* {name}$", n.get("description", ""))), None), STEP_SEC, f"The Gemini menu has no {name} model.")
        self.press(option)
        self.wait(selected, STEP_SEC, f"Could not select the {name} model.")

    def send(self, prompt: str) -> None:
        field = self.wait(TEMPORARY_FIELD, STEP_SEC, "The Gemini input field was not found.")
        self.helper.call("set_value", id=field["id"], text=prompt)
        button = self.wait(SEND, STEP_SEC, "The Gemini send button was not found.")
        field = TEMPORARY_FIELD(self.nodes())
        if not field or field.get("value", "").strip() != prompt.strip():
            if field:
                self.helper.call("set_value", id=field["id"], text="")
            raise WindowError("The text in the Gemini window did not match the request, so the question was not sent.")
        button = SEND(self.nodes()) or button
        # A press may report an error and still work, so trust the window, and never press twice.
        with contextlib.suppress(WindowError):
            self.press(button)
        self.wait(lambda nodes: STOP(nodes) or CLOSE(nodes), WINDOW_SEC, "Gemini did not accept the question.")

    def read_answer(self) -> tuple[str, list]:
        previous = None
        progress = time.monotonic()
        while True:
            nodes = self.nodes()
            answer = "" if STOP(nodes) else answer_text(nodes)
            if answer and answer == previous:
                return answer, nodes
            previous = answer
            if STOP(nodes) or answer:
                progress = time.monotonic()
            self.check_time()
            if time.monotonic() - progress > STALLED_SEC:
                if COPY(nodes):
                    raise WindowError("Gemini answered, but gemcli could not read the answer in the window.")
                raise WindowError("Gemini finished without an answer." if nodes else
                                  "The Gemini mini chat closed before the answer was complete.")
            time.sleep(ANSWER_POLL_SEC)

    def close(self) -> None:
        """Best effort: the answer or the real error matters more than a window left open."""
        with contextlib.suppress(WindowError, OSError):
            stop = STOP(self.nodes())
            if stop:
                self.press(stop)
            close = CLOSE(self.nodes())
            if close:
                self.press(close)


def answer_text(nodes: list) -> str:
    """Gemini puts the answer's Markdown into the description of an element next to the answer's buttons."""
    copy = COPY(nodes)
    if not copy:
        return ""
    parents = {n["id"]: n["parent"] for n in nodes}
    buttons = copy["parent"]
    return "\n".join(n["description"].strip() for n in nodes
                     if n["parent"] == parents[buttons] and n["id"] != buttons
                     and holds_text(n) and n.get("description", "").strip())


def holds_text(node: Node) -> bool:
    # An answer made of a single code block is exposed as one big button.
    return node.get("role") in ("AXGroup", "AXStaticText") or "code-widget" in node.get("identifier", "")


@contextlib.contextmanager
def single_user(state: Path, deadline: float) -> Iterator[None]:
    """There is one mini chat, so parallel gemcli calls take turns."""
    state.mkdir(parents=True, exist_ok=True)
    with open(state / "window.lock", "w") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise WindowError("The Gemini window is busy with another gemcli request.", EXIT_TIMEOUT) from None
                time.sleep(ANSWER_POLL_SEC)
        yield


def ask_window(model: str, prompt: str, timeout: int, state: Path) -> dict:
    name = WINDOW_MODELS[model]
    started = time.monotonic()
    deadline = started + timeout
    path = find_helper()
    with single_user(state, deadline), contextlib.closing(Helper(path)) as helper:
        if not helper.call("trusted")["trusted"]:
            raise WindowError("No permission to control the window. Turn on GemcliHelper in System Settings → "
                              "Privacy & Security → Accessibility.", EXIT_NO_PERMISSION)
        chat = MiniChat(helper, deadline)
        chat.open(prompt)
        try:
            chat.choose_model(name)
            chat.send(prompt)
            answer, nodes = chat.read_answer()
        finally:
            chat.close()
    shown = (MODEL_BUTTON(nodes) or {}).get("description", "").split(",")[0]
    shown = shown or "an unknown model"
    warning = None
    if shown != name:
        warning = f"the Gemini window now shows {shown} instead of {name}, so the answer may not come from {name}"
    return {"ok": True, "response": answer, "conversation_id": None,
            "duration_seconds": round(time.monotonic() - started, 1), "usage": None, "warning": warning,
            "model": model}

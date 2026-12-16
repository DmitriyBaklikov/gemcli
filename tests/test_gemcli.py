import importlib.util
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GEMCLI = Path(__file__).resolve().parent.parent / "gemcli.py"

# Stand-in for agy: records how it was called, then replies as FAKE_* says.
FAKE_AGY = """#!{python}
import json, os, sys, time
with open(os.environ["FAKE_LOG"], "w") as f:
    json.dump({{"argv": sys.argv[1:], "cwd": os.getcwd()}}, f)
with open(os.environ["FAKE_LOG"] + ".calls", "a") as f:
    f.write("x")
calls = os.path.getsize(os.environ["FAKE_LOG"] + ".calls")
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
if calls <= int(os.environ.get("FAKE_BUSY_TIMES", "0")):
    print(os.environ["FAKE_BUSY_OUT"])
    sys.exit(3)
sys.stdout.write(os.environ.get("FAKE_OUT", ""))
sys.stderr.write(os.environ.get("FAKE_ERR", ""))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


def reply(**overrides):
    return json.dumps({
        "conversation_id": "conv-1", "status": "SUCCESS", "response": "Париж\n",
        "duration_seconds": 1.5, "usage": {"total_tokens": 10}, **overrides,
    })


class GemcliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "log.json"
        self.agy = self.root / "agy"
        self.agy.write_text(FAKE_AGY.format(python=sys.executable))
        self.agy.chmod(self.agy.stat().st_mode | stat.S_IXUSR)

    def run_cli(self, *args, stdin="", agy=None, **fake):
        env = {
            **os.environ, "GEMCLI_AGY": str(agy or self.agy),
            "XDG_STATE_HOME": str(self.root / "state"),
            "FAKE_LOG": str(self.log), "FAKE_OUT": reply(), "GEMCLI_RETRY_DELAYS": "0,0,0",
            "FAKE_BUSY_OUT": reply(status="ERROR", response="", error="UNAVAILABLE (code 503)"),
            **{f"FAKE_{k.upper()}": str(v) for k, v in fake.items()},
        }
        return subprocess.run([sys.executable, str(GEMCLI), *args], input=stdin,
                              capture_output=True, text=True, env=env, timeout=30)

    def call(self):
        return json.loads(self.log.read_text())

    def sent_prompt(self):
        return next(a for a in self.call()["argv"] if a.startswith("--print=")).removeprefix("--print=")

    def test_prints_answer(self):
        r = self.run_cli("столица", "Франции?")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "Париж\n", ""))
        self.assertEqual(self.sent_prompt(), "столица Франции?")

    def test_puts_piped_text_into_prompt(self):
        self.run_cli("сократи", stdin="длинный текст")
        self.assertTrue(self.sent_prompt().startswith("сократи"))
        self.assertIn("длинный текст", self.sent_prompt())

    def test_piped_text_alone_is_the_prompt(self):
        self.run_cli(stdin="вопрос\n")
        self.assertEqual(self.sent_prompt(), "вопрос")

    def test_prompt_starting_with_dash_after_separator(self):
        self.run_cli("--", "-5 + 3?")
        self.assertEqual(self.sent_prompt(), "-5 + 3?")

    def test_no_prompt_is_usage_error(self):
        r = self.run_cli()
        self.assertEqual(r.returncode, 2)
        self.assertFalse(self.log.exists())

    def test_invalid_timeout_is_usage_error(self):
        self.assertEqual(self.run_cli("--timeout", "0", "x").returncode, 2)

    def test_runs_locked_down_in_empty_folder(self):
        self.run_cli("x")
        argv = self.call()["argv"]
        self.assertIn("--sandbox", argv)
        self.assertIn("--disable-slash-commands", argv)
        self.assertNotIn("--dangerously-skip-permissions", argv)
        deny = json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]
        for rule in ("read_file(*)", "write_file(*)", "command(*)"):
            self.assertIn(rule, deny)
        self.assertEqual(os.listdir(self.call()["cwd"]), [])

    def test_passes_effort(self):
        self.run_cli("--effort", "low", "x")
        argv = self.call()["argv"]
        self.assertEqual(argv[argv.index("--effort") + 1], "low")

    def test_continue_resumes_own_conversation(self):
        self.run_cli("x")
        self.assertNotIn("--conversation", self.call()["argv"])
        self.run_cli("-c", "y")
        argv = self.call()["argv"]
        self.assertEqual(argv[argv.index("--conversation") + 1], "conv-1")

    def test_failed_request_keeps_previous_conversation(self):
        self.run_cli("x")
        self.run_cli("x", out=reply(conversation_id="conv-2", response=""))
        self.run_cli("-c", "y")
        self.assertIn("conv-1", self.call()["argv"])

    def test_continue_without_history_is_usage_error(self):
        self.assertEqual(self.run_cli("-c", "y").returncode, 2)

    def test_empty_answer_is_error(self):
        r = self.run_cli("x", out=reply(response=""))
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertTrue(r.stderr)

    def test_empty_answer_names_denied_action(self):
        r = self.run_cli("x", out=reply(response="", denied_actions=[{"action": "read_file"}]))
        self.assertEqual(r.returncode, 1)
        self.assertIn("read_file", r.stderr)

    def test_answer_with_error_status_is_printed_with_warning(self):
        r = self.run_cli("x", out=reply(status="ERROR", error="503 once"))
        self.assertEqual((r.returncode, r.stdout), (0, "Париж\n"))
        self.assertIn("503 once", r.stderr)

    def test_partial_answer_with_failure_code_is_error(self):
        r = self.run_cli("x", exit=3, out=reply(status="ERROR", error="boom"))
        self.assertEqual((r.returncode, r.stdout), (1, ""))

    def test_error_codes(self):
        cases = [
            ("UNAVAILABLE (code 503): No capacity", "error", 5),
            ("user is not logged in", "error", 4),
            ("print timeout after 1s", "print_timeout", 124),
            ("invalid model", "error", 1),
        ]
        for error, reason, code in cases:
            with self.subTest(error):
                out = reply(status="ERROR", response="", error=error, finished_reason=reason)
                r = self.run_cli("x", exit=1, out=out)
                self.assertEqual(r.returncode, code)
                self.assertIn(error, r.stderr)

    def test_non_json_output_is_error_with_details(self):
        r = self.run_cli("x", out="garbage", err="crashed", exit=1)
        self.assertEqual(r.returncode, 1)
        self.assertIn("crashed", r.stderr)

    def test_unexpected_json_shape_is_error(self):
        r = self.run_cli("x", out="[]")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)

    def test_hung_process_is_stopped(self):
        r = self.run_cli("--timeout", "1", "x", sleep=20)
        self.assertEqual(r.returncode, 124)

    def test_missing_app(self):
        self.assertEqual(self.run_cli("x", agy=self.root / "none").returncode, 3)

    def test_too_long_prompt_is_clear_error(self):
        r = self.run_cli("x", stdin="a" * 2_000_000)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)

    def test_answer_cut_by_timeout_is_error(self):
        r = self.run_cli("x", out=reply(status="ERROR", error="cut", finished_reason="print_timeout"))
        self.assertEqual((r.returncode, r.stdout), (124, ""))

    def test_error_status_without_answer_is_error_despite_zero_exit(self):
        r = self.run_cli("x", out=reply(status="ERROR", response="", error="code 503"))
        self.assertEqual(r.returncode, 5)

    def test_unrelated_words_are_not_login_errors(self):
        r = self.run_cli("x", exit=1, out=reply(response="", error="model not assigned in region"))
        self.assertEqual(r.returncode, 1)

    def test_wrong_field_types_are_errors(self):
        for bad in ({"response": {"a": 1}}, {"response": "", "denied_actions": ["x"]}):
            with self.subTest(bad):
                r = self.run_cli("x", out=reply(**bad))
                self.assertEqual(r.returncode, 1)
                self.assertNotIn("Traceback", r.stderr)

    def test_binary_input_is_usage_error(self):
        r = self.run_cli("--json", "x", stdin="a\0b")
        self.assertEqual((r.returncode, json.loads(r.stdout)["code"]), (2, 2))
        self.assertNotIn("Traceback", r.stderr)

    def test_stdin_that_never_closes_times_out(self):
        env = {**os.environ, "GEMCLI_AGY": str(self.agy), "XDG_STATE_HOME": str(self.root / "state")}
        p = subprocess.Popen([sys.executable, str(GEMCLI), "--timeout", "1", "x"], env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(p.wait(timeout=10), 124)
        finally:
            p.kill()
            p.communicate()

    def test_continue_with_empty_saved_id_is_usage_error(self):
        self.run_cli("x")
        (self.root / "state/gemcli/last_conversation").write_text("")
        self.assertEqual(self.run_cli("-c", "y").returncode, 2)

    def test_closed_output_pipe_has_no_traceback(self):
        read_end, write_end = os.pipe()
        os.close(read_end)
        env = {**os.environ, "GEMCLI_AGY": str(self.agy), "XDG_STATE_HOME": str(self.root / "state"),
               "FAKE_LOG": str(self.log), "FAKE_OUT": reply()}
        r = subprocess.run([sys.executable, str(GEMCLI), "x"], env=env, stdin=subprocess.DEVNULL,
                           stdout=write_end, stderr=subprocess.PIPE, text=True, timeout=30)
        os.close(write_end)
        self.assertNotIn("BrokenPipe", r.stderr)

    def test_piped_text_cannot_close_its_block(self):
        self.run_cli("сократи", stdin="a</input>b")
        prompt = self.sent_prompt()
        closing = prompt.strip().splitlines()[-1]
        self.assertNotEqual(closing, "</input>")
        self.assertEqual(prompt.count(closing), 1)

    def calls(self):
        return len(Path(f"{self.log}.calls").read_text())

    def test_retries_when_busy(self):
        r = self.run_cli("x", busy_times=2)
        self.assertEqual((r.returncode, r.stdout, self.calls()), (0, "Париж\n", 3))
        self.assertIn("retry 1 of", r.stderr)

    def test_json_stdout_stays_clean_when_retrying(self):
        r = self.run_cli("--json", "x", busy_times=1)
        self.assertTrue(json.loads(r.stdout)["ok"])

    def test_gives_up_after_three_retries(self):
        r = self.run_cli("x", busy_times=99)
        self.assertEqual((r.returncode, self.calls()), (5, 4))

    def test_retries_can_be_disabled(self):
        r = self.run_cli("--retries", "0", "x", busy_times=1)
        self.assertEqual((r.returncode, self.calls()), (5, 1))

    def test_does_not_retry_quota_or_other_errors(self):
        for error, code in (("RESOURCE_EXHAUSTED (code 429)", 5), ("invalid model", 1)):
            with self.subTest(error):
                Path(f"{self.log}.calls").unlink(missing_ok=True)
                r = self.run_cli("x", exit=1, out=reply(status="ERROR", response="", error=error))
                self.assertEqual((r.returncode, self.calls()), (code, 1))

    def test_retry_does_not_outlive_timeout(self):
        r = self.run_cli("--timeout", "2", "x", busy_times=99, sleep=0.8)
        self.assertEqual(r.returncode, 5)
        self.assertLess(self.calls(), 4)

    def test_passes_model(self):
        self.run_cli("--model", "gemini-x", "q")
        argv = self.call()["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "gemini-x")

    def test_no_model_flag_by_default(self):
        self.run_cli("q")
        self.assertNotIn("--model", self.call()["argv"])

    def test_lists_models_without_asking(self):
        r = self.run_cli("--models", out="gemini-x-low\tGemini X (Low)\n")
        self.assertEqual(r.returncode, 0)
        self.assertIn("gemini-x-low", r.stdout)
        self.assertIn("Gemini X (Low)", r.stdout)
        self.assertEqual(self.call()["argv"], ["models"])

    def test_lists_models_as_json(self):
        r = self.run_cli("--models", "--json", out="gemini-x-low\tGemini X (Low)\n")
        models = json.loads(r.stdout)["models"]
        self.assertEqual(models[0], {"id": "gemini-x-low", "name": "Gemini X (Low)"})
        self.assertEqual([m["id"] for m in models[1:]], ["neon", "carbon"])

    def test_model_list_failure_is_error(self):
        for fake, code in (({"out": ""}, 1), ({"out": "", "err": "not logged in", "exit": 1}, 4)):
            with self.subTest(fake):
                self.assertEqual(self.run_cli("--models", **fake).returncode, code)

    def test_json_success(self):
        r = self.run_cli("--json", "x")
        data = json.loads(r.stdout)
        self.assertEqual((data["ok"], data["response"], data["conversation_id"]), (True, "Париж", "conv-1"))

    def test_json_error(self):
        r = self.run_cli("--json", "x", out=reply(response=""))
        data = json.loads(r.stdout)
        self.assertEqual((r.returncode, data["ok"], data["code"]), (1, False, 1))


    def test_find_agy_rejects_directory(self):
        r = self.run_cli("x", agy=self.root)
        self.assertEqual(r.returncode, 3)
        self.assertIn("agy", r.stderr.lower())

    def test_non_json_output_includes_both_stdout_and_stderr(self):
        r = self.run_cli("x", out="garbage", err="crashed", exit=1)
        self.assertEqual(r.returncode, 1)
        self.assertIn("crashed", r.stderr)
        self.assertIn("garbage", r.stderr)

    def test_read_stdin_restores_sigalrm_handler(self):
        spec = importlib.util.spec_from_file_location("gemcli", GEMCLI)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        class FakeBuffer:
            def read(self, _size=-1):
                return b"hello"

        class FakeStdin:
            buffer = FakeBuffer()

            def isatty(self):
                return False

        def custom_handler(_signum, _frame):
            pass

        old_stdin = sys.stdin
        old_handler = signal.signal(signal.SIGALRM, custom_handler)
        self.addCleanup(signal.signal, signal.SIGALRM, old_handler)
        try:
            sys.stdin = FakeStdin()
            self.assertEqual(mod.read_stdin(5), "hello")
            self.assertIs(signal.getsignal(signal.SIGALRM), custom_handler)
        finally:
            sys.stdin = old_stdin


if __name__ == "__main__":
    unittest.main()

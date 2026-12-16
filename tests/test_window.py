import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class WindowTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "log"
        self.helper = self.root / "helper"
        self.helper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{ROOT}/tests/fake_helper.py"\n')
        self.helper.chmod(0o755)
        pgrep = self.root / "bin/pgrep"
        pgrep.parent.mkdir()
        pgrep.write_text("#!/bin/sh\necho 1\n")
        pgrep.chmod(0o755)

    def run_cli(self, *args, stdin="", helper=None, **ui):
        env = {**os.environ, "GEMCLI_HELPER": str(helper or self.helper), "GEMCLI_TYPING_PAUSE": "0",
               "GEMCLI_AGY": "/nonexistent",
               "PATH": f"{self.root}/bin:{os.environ['PATH']}", "XDG_STATE_HOME": str(self.root / "state"),
               "FAKE_LOG": str(self.log), "FAKE_UI": json.dumps(ui)}
        return subprocess.run([sys.executable, str(ROOT / "gemcli.py"), *args], input=stdin,
                              capture_output=True, text=True, env=env, timeout=60)

    def commands(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def typed(self):
        return [c["text"] for c in self.commands() if c["cmd"] == "set_value"]

    def test_neon_answer_keeps_markdown(self):
        r = self.run_cli("--model", "neon", "вопрос")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "## Тест\n* a\n", ""))
        self.assertEqual(self.typed(), ["вопрос"])

    def test_short_answer_in_static_text(self):
        r = self.run_cli("--model", "neon", "q", answer="**Париж**\n", answer_role="AXStaticText")
        self.assertEqual((r.returncode, r.stdout), (0, "**Париж**\n"))

    def test_code_only_answer_is_a_button(self):
        r = self.run_cli("--model", "neon", "q", answer="```\nx\n```\n", answer_role="AXButton",
                         answer_identifier="code-widget-copy-button")
        self.assertEqual((r.returncode, r.stdout), (0, "```\nx\n```\n"))

    def test_reopens_chat_that_vanished_before_sending(self):
        r = self.run_cli("--model", "neon", "q", vanishes=1)
        self.assertEqual((r.returncode, self.typed()), (0, ["q"]))

    def test_gives_up_when_chat_keeps_vanishing(self):
        r = self.run_cli("--model", "neon", "q", vanishes=9)
        self.assertEqual((r.returncode, self.typed()), (1, []))

    def test_own_unsent_question_is_not_a_draft(self):
        self.assertEqual(self.run_cli("--model", "neon", "q", draft="q").returncode, 0)

    def test_open_conversation_is_left_alone(self):
        r = self.run_cli("--model", "neon", "q", busy=True)
        self.assertEqual((r.returncode, self.typed()), (1, []))
        self.assertNotIn("press", [c["cmd"] for c in self.commands()])

    def test_cut_off_tree_is_an_error(self):
        r = self.run_cli("--model", "neon", "q", padding=5000)
        self.assertEqual((r.returncode, r.stdout), (1, ""))

    def test_model_name_ignores_case(self):
        self.assertEqual(self.run_cli("--model", "Carbon", "q").returncode, 0)

    def test_json_names_model(self):
        data = json.loads(self.run_cli("--model", "carbon", "--json", "q").stdout)
        self.assertEqual((data["ok"], data["response"], data["model"]), (True, "## Тест\n* a", "carbon"))

    def test_piped_text_is_typed(self):
        self.run_cli("--model", "neon", "сократи", stdin="строка 1\nстрока 2")
        self.assertIn("строка 1\nстрока 2", self.typed()[0])

    def test_uses_temporary_chat_and_returns_focus(self):
        self.run_cli("--model", "neon", "q")
        menus = [c["path"][-1] for c in self.commands() if c["cmd"] == "menu"]
        self.assertEqual(menus, ["Open Mini Chat", "New Temporary Chat"])
        self.assertEqual([c["pid"] for c in self.commands() if c["cmd"] == "activate"], [1, 4242])

    def test_existing_draft_is_left_alone(self):
        r = self.run_cli("--model", "neon", "q", draft="мой черновик")
        self.assertEqual((r.returncode, self.typed()), (1, []))
        self.assertIn("черновик", r.stderr)

    def test_changed_text_is_not_sent(self):
        r = self.run_cli("--model", "neon", "q", garble=True)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("не отправлен", r.stderr)

    def test_model_missing_from_menu(self):
        r = self.run_cli("--model", "carbon", "q", models=["Neon"])
        self.assertEqual((r.returncode, self.typed()), (1, []))

    def test_warns_when_gemini_switched_model(self):
        r = self.run_cli("--model", "carbon", "q", fallback="Neon")
        self.assertEqual(r.returncode, 0)
        self.assertIn("Neon", r.stderr)

    def test_no_permission(self):
        r = self.run_cli("--model", "neon", "q", trusted=False)
        self.assertEqual(r.returncode, 6)
        self.assertIn("Универсальный доступ", r.stderr)

    def test_missing_helper(self):
        r = self.run_cli("--model", "neon", "q", helper=self.root / "none")
        self.assertEqual(r.returncode, 3)
        self.assertIn("build.sh", r.stderr)

    def test_window_does_not_open(self):
        self.assertEqual(self.run_cli("--model", "neon", "q", opens=False).returncode, 1)

    def test_menu_failure_is_clear_error(self):
        r = self.run_cli("--model", "neon", "q", menu_error="no_menu_item: File")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)

    def test_timeout_while_answering(self):
        r = self.run_cli("--model", "neon", "--timeout", "4", "q", finishes=False)
        self.assertEqual((r.returncode, r.stdout), (124, ""))

    def test_unsupported_flags(self):
        for flags in (["-c"], ["--effort", "low"]):
            with self.subTest(flags):
                self.assertEqual(self.run_cli("--model", "neon", *flags, "q").returncode, 2)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()

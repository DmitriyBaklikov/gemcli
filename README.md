# gemcli

Ask Google Gemini from the terminal and from scripts on macOS. There are two routes:

- **Standard (Hydrogen)**: through `agy`, Google's command line tool bundled inside `Gemini.app`. No window opens, and the app does not have to be running.
- **Through the window (Neon and Carbon)**: `agy` does not offer these models, so `gemcli` types the question into the Gemini mini chat and reads the answer back.

This is an unofficial project, not affiliated with or endorsed by Google.

## Supported system

gemcli is written for **macOS only**: it relies on the Gemini desktop app for Mac and on macOS Accessibility. It does not work on Windows or Linux.

- **macOS 15 or later**, as required by the Gemini app. Tested on macOS 27.3.
- **A Mac with Apple silicon**: the tested version of the Gemini app has no Intel build.

## Prerequisites

For every model:

- **Gemini desktop app** in `/Applications` or `~/Applications`, signed in to your Google account. Tested with version 1.153.4 and its bundled `agy` 1.5.5.
- **Python 3.9 or later**. No third-party packages are needed.

Only for Neon and Carbon:

- **Apple Command Line Tools**, to build the helper: `xcode-select --install`.
- **Accessibility permission** for `GemcliHelper` (see [Installation](#installation)).
- **English interface language** in the Gemini app.

The models you can use depend on your Google account. Messages and `--help` in gemcli itself are currently in Russian.

## Installation

```bash
git clone https://github.com/DmitriyBaklikov/gemcli.git
cd gemcli
mkdir -p ~/.local/bin
ln -s "$PWD/gemcli.py" ~/.local/bin/gemcli
```

`~/.local/bin` must be in your `PATH`. Keep the project folder: the command is a link to it.

Neon and Carbon also need the `GemcliHelper` helper:

```bash
helper/build.sh
```

Then turn on **GemcliHelper** in System Settings → Privacy & Security → Accessibility. You have to grant the permission again after every rebuild. The helper's code limits its access to one app, Gemini, but any program on this Mac can start the helper and use it to read the open Gemini chat.

## Examples

```bash
gemcli "capital of France?"
cat doc.txt | gemcli "summarize in three bullet points"
gemcli -c "tell me more"
gemcli --json --effort low "2+2?"
gemcli --models
gemcli --model gemini-4-hydrogen-low "2+2?"
gemcli --model neon "compare these two approaches"
gemcli --model carbon "find the bug" < script.py
gemcli -- "-5 + 3?"
```

- `-c` (`--continue`) continues the last successful `gemcli` conversation. With parallel runs, the last one is the one that finished latest.
- `--models`: list the models available to your account through `agy`, plus `neon` and `carbon`. Add `--json` for JSON output.
- `--model`: a model from that list. Without this option, `agy` picks the model.
- `--effort`: `low`, `medium`, `high` or `xhigh`. It cannot be combined with a model whose ID already names a different level: use either `--model gemini-4-hydrogen-low` or `--model gemini-4-hydrogen --effort low`.
- `--timeout`: seconds, `300` by default. Retries count towards it.
- `--retries`: how many times to retry when Gemini is overloaded, `3` by default. `--retries 0` turns retries off.
- `--json`: print the result as JSON (`ok`, `response`, `conversation_id`, `duration_seconds`, `usage`, `warning`; Neon and Carbon also return `model`, while `conversation_id` and `usage` are empty).
- In scripts with no input text, add `</dev/null`; otherwise `gemcli` may wait for the end of stdin until `--timeout` expires.

## Neon and Carbon through the window

- The Gemini mini chat appears on top of other windows and takes focus for about a second, then `gemcli` gives it back. Before that, it waits for 2 seconds without key presses so that your typing does not end up in Gemini. Do not close the mini chat while the answer is being written.
- The question goes to a temporary chat, so it does not appear in your Gemini history. The mini chat closes after the answer.
- If the mini chat already holds your draft or an open conversation, `gemcli` leaves it alone and tells you about it.
- The Gemini app keeps the model you requested last as its selected model.
- Requests run one at a time; the others wait in a queue. There are no automatic retries and `--retries` has no effect. A question is never sent twice.
- `-c` and `--effort` do not work with these models.
- The window uses your own Gemini settings and connected services (such as mail or Drive, if you enabled them): the restrictions that `gemcli` sets for `agy` do not apply here. Do not pipe in text you do not trust.
- An update of the Gemini app may break this mode.

## Retries on overload (standard route only)

If Gemini's servers are temporarily overloaded (`UNAVAILABLE` or `code 503`), `gemcli` repeats the request automatically:

- By default, up to 3 retries with pauses of `5`, `15` and `30` seconds before each next attempt. If there are more retries than pauses, the last pause repeats.
- Retry messages go to `stderr`.
- The total `--timeout` applies: if less than 1 second would remain after the pause, no retry starts and the overload error is returned (code `5`).
- An exhausted quota (`RESOURCE_EXHAUSTED`, `code 429`), a sign-in error (`code 401`), timeouts and other errors are not retried.
- Turn retries off with `--retries 0`, or change the pauses with `GEMCLI_RETRY_DELAYS`.

## Environment variables

- `GEMCLI_AGY`: path to the `agy` executable. If it is not set, `gemcli` looks for `/Applications/Gemini.app/Contents/Helpers/agy` and `~/Applications/Gemini.app/Contents/Helpers/agy`.
- `GEMCLI_HELPER`: path to the helper (`~/Applications/GemcliHelper.app` by default).
- `GEMCLI_TYPING_PAUSE`: how many seconds without key presses to wait for before opening the mini chat (`2` by default).
- `GEMCLI_RETRY_DELAYS`: comma-separated pauses before retries, in seconds (`5,15,30` by default; fractions are allowed).
- `XDG_STATE_HOME`: directory for state (`~/.local/state` by default). Its `gemcli/` folder holds the `last_conversation` file (ID of the last conversation, for `-c`) and the `workspace` folder where `agy` runs.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | answer received |
| 1 | Gemini error, empty answer or output cut off |
| 2 | invalid call, input that is not UTF-8 or a request that is too long |
| 3 | `Gemini.app`, the `GEMCLI_AGY` executable or `GemcliHelper` not found |
| 4 | probably not signed in |
| 5 | Gemini is overloaded (retries did not help) or the quota is exhausted |
| 6 | `GemcliHelper` has no Accessibility permission |
| 124 | timed out |
| 130 | interrupted by the user (`Ctrl+C`) |

With `--json`, errors also go to stdout: `{"ok": false, "error": "...", "code": 5}`. The exceptions are invalid command line options and interruption with `Ctrl+C`.

## Limits of the standard route

- The agent has no access to files: reading and writing files, running commands, opening links, slash commands and connected MCP servers are denied, and `agy` itself runs with `--sandbox` in a separate state folder. Web search works.
- A request can hold about 900 KB of text (UTF-8 only, no null bytes).
- Each request spends about 14,500 input tokens on `agy`'s own instructions.
- The request text is visible in the process list (`ps`) while the request runs. Do not pass passwords or keys.
- An update of `Gemini.app` may change `agy`.

## Tests

```bash
python3 -m unittest discover -s tests
```

## License

See [LICENSE](LICENSE).

#!/usr/bin/env python3
"""`say.py [--ask | --inform] [--to <session>] [--provider <harness>] [--provider-session <id>] <session> <text|->`:
say something on this session's own enrollment token — to the session `--to` names, or to whoever
holds the steering role. From another machine the untargeted form reaches the seated session, or
the brain's Needs You when nobody holds the seat, never the resident brain (#3381). A name the
workspace minted for another session is refused (#1077).

To the brain a say only informs: it starts no turn, and is read with the brain's next waking
frame. A question, blocker or decision the brain owes is said with `--ask`, which starts one. To a
peer the two stand the other way round: a say starts its turn, and `--inform` is an FYI that
waits for its next."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import os

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from bind import Refused  # noqa: E402
from connect import speaker_flags, speaking_as  # noqa: E402
from verb import VERBS as BOARD_VERBS, invocation as board_invocation  # noqa: E402
from door import occurrence, retry_args  # noqa: E402
from local_workspace import required_workspace_root  # noqa: E402


from verb_help import error, help_requested, script_help  # noqa: E402


# The plugin's own copy, which the mirror packages, never the workspace's: a tenant's repository
# holds none.
RULES = HERE.parents[1] / "credentialscan" / "gitleaks.toml"


SAY_TEXT_BYTES, SAY_TEXT_CHARS = 4096, 4000


# A scan is of windows, as the platform's own is (credentialscan.Rules): the rules' 64 KiB, each
# sharing 8 KiB with the next, so a credential one window's edge cuts is whole in the other. gitleaks
# passes over a file it cannot read, or takes for an archive or a PDF, and exits as if it were clean.
# So each window opens with a line a rule matches, and one whose line is not reported was not read;
# the blank lines after it reach past where a kind of file is marked. The line is composed, so that
# this source holds none.
_WINDOW, _OVERLAP = 64 << 10, 8 << 10
_CANARY = ("my token: " + ("aB9" + "cD0e1-") * 4 + "\n").encode()
_PAD = b"\n" * 512
SCAN_SECONDS = 180


class ScanFailed(Exception):
    """gitleaks is here and did not scan all it was given: why, never anything of what that was."""


def credential_rules(data: bytes, rules: Path) -> list[str] | None:
    """The ids of the gitleaks rules `data` matches anywhere, empty when it matches none, and None
    where gitleaks is not installed. A match is reported by its rule alone, never its words."""
    import json
    import shutil
    import subprocess
    import tempfile
    if not shutil.which("gitleaks"):
        return None
    if not data:
        return []
    try:
        with tempfile.TemporaryDirectory() as top:
            # The scan runs where the windows are, so no checkout's ignore file silences a finding
            # and no path it allows is one a window has.
            windows, report = Path(top) / "windows", Path(top) / "report.json"
            windows.mkdir()
            names = set()
            for n, start in enumerate(range(0, len(data), _WINDOW - _OVERLAP)):
                (windows / f"{n}.txt").write_bytes(_CANARY + _PAD + data[start:start + _WINDOW])
                names.add(f"{n}.txt")
            try:
                scan = subprocess.run(
                    ["gitleaks", "dir", ".", "--config", str(rules.resolve()), "--exit-code", "10",
                     "--ignore-gitleaks-allow", "--gitleaks-ignore-path", os.devnull,
                     "--report-format", "json", "--report-path", str(report),
                     "--no-banner", "--redact", "--log-level", "error", "--timeout", str(SCAN_SECONDS)],
                    cwd=windows, capture_output=True, timeout=SCAN_SECONDS + 5)
            except subprocess.TimeoutExpired:
                raise ScanFailed(f"gitleaks did not finish in {SCAN_SECONDS} s") from None
            except (OSError, subprocess.SubprocessError) as e:
                raise ScanFailed(f"gitleaks could not be started ({type(e).__name__})") from None
            if scan.returncode not in (0, 10):
                raise ScanFailed(f"gitleaks exited {scan.returncode}")
            try:
                findings = [(Path(f["File"]).name, int(f["StartLine"]), str(f["RuleID"]))
                            for f in json.loads(report.read_text())]
            except (OSError, ValueError, KeyError, TypeError):
                raise ScanFailed("gitleaks left no report that reads") from None
    except OSError as e:
        raise ScanFailed(f"the scan could not be set up ({type(e).__name__})") from None
    if unread := names - {name for name, line, _ in findings if line == 1}:
        raise ScanFailed(f"gitleaks did not read {len(unread)} of {len(names)} parts of it")
    return sorted({rule for _, line, rule in findings if line != 1})


def credential_shaped(text: str, rules: Path | None) -> str:
    """`detected` when the text carries a credential-shaped string, `clean` when it does not, and
    `failed` when the scanner could not run — the gitleaks rules half of the scan the say route
    runs (#6178); the route decides on its full scan. No rules, or no gitleaks, scans nothing
    here; the route refuses there."""
    try:
        found = None if rules is None else credential_rules(text.encode(), rules)
    except ScanFailed:
        return "failed"
    if found is None:
        return "failed"
    return "detected" if found else "clean"


def _on_go(session: str, token: str, this: str, text: str, target: str | None, inform: bool = False) -> int:
    """The say on a Go workspace's own route: answered there, or refused in its words."""
    import refusal
    import session_routes
    try:
        print(session_routes.say(session, token, this, text, target, inform=inform))
        return 0
    except session_routes.Refused as e:
        if (stale := session_routes.unrepairable(e, session)) is not None:
            print(stale)
            return 1
        # A token Go no longer takes is the enrolment's to repair; sending the say again cannot.
        if e.code in session_routes.INVALID_TOKEN:
            print(refusal.reconnect(f"{session}'s token is not valid: {e}"))
            return 1
        if session_routes.settled(e):
            # The server's own sentence where its catalogue carries one; the verb's grammar only
            # where none arrived (doc 206 §6).
            print(e if refusal.titled(e) else refusal.use("say", str(e)))
            return 1
        print(refusal.retry(str(e)))
    except session_routes.Unsent as e:
        print(refusal.retry(str(e)))
    print(f"if the words may have been delivered, resend with --retry={this}; a plain resend is a second say")
    return 1


def main(argv: list[str]) -> int:
    if help_requested("say", argv):
        print(script_help("say", topic=argv[0] if len(argv) == 2 else None))
        return 0
    parsed = speaker_flags(argv, also=("--to",), switches=("--ask", "--inform"))
    if parsed is None:
        return error("say", "malformed speaker flags")
    flags, args = parsed
    target = flags.get("--to")
    if "--ask" in flags and "--inform" in flags:
        return error("say", "a say is one or the other: --ask starts a turn, --inform does not")
    # The flag is its own word wherever it stands: speech is arbitrary prose, and a flag the
    # scan missed would ride in the text as words under a fresh id — the delivery the retry
    # exists to prevent. One that is not an occurrence is refused, never swallowed.
    try:
        args, retry_id = retry_args(args)
    except ValueError as why:
        return error("say", str(why))
    if len(args) < 2:
        return error("say", "say requires a session and text")
    session = args[0]
    if not session or any(c.isspace() for c in session):
        return error("say", "say requires a session name")
    if target is not None and any(c.isspace() for c in target):
        return error("say", "--to requires one peer name")
    text = (sys.stdin.read() if args[1:] == ["-"] else " ".join(args[1:])).strip()
    if not text:
        return error("say", "nothing to say")
    # The door's own bound (protocol.DecodeSay), said here with its numbers: the door's refusal
    # names neither the bound nor the size.
    if len(text.encode()) > SAY_TEXT_BYTES or len(text) > SAY_TEXT_CHARS:
        print(f"refused: a say is at most {SAY_TEXT_CHARS} characters in {SAY_TEXT_BYTES} bytes, and this one is "
              f"{len(text)} characters in {len(text.encode())} bytes; send it in parts", file=sys.stderr)
        return 2
    verb = text.split(":", 1)[0].strip().lower() if ":" in text.split(None, 1)[0] else ""
    if verb in BOARD_VERBS:
        print(f"that is a board verb, and this sends speech: it would go as the text of a `say:`, "
              f"and the board would stay as it was. Use:\n"
              f"  {board_invocation()} {verb} {session} <text>", file=sys.stderr)
        return 2
    ws = required_workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
    # A say is speech, and a credential-shaped one is refused here rather than sent to be stored
    # or delivered (#6178). A scanner that cannot run says so; the route still scans.
    verdict = credential_shaped(text, RULES)
    if verdict == "detected":
        print("refused: the text carries a credential-shaped string; it is not sent", file=sys.stderr)
        return 2
    if verdict == "failed":
        print("the local credential scan could not run; the say route still scans", file=sys.stderr)
    try:
        session, token = speaking_as(ws, session, flags)
    except Refused as why:
        print(str(why), file=sys.stderr)
        return 1
    this = retry_id or occurrence()
    print(f"id {this}", file=sys.stderr)
    # To the brain a say informs by default (the owner, 2026-12-06): a report starts no turn, and
    # is read with the next frame that does; a question, blocker or decision the brain owes is
    # --ask. To a peer the default is the act, and --inform the FYI. The default is the client's,
    # so no session has to read a skill to be given it.
    inform = "--inform" in flags or ("--ask" not in flags and target is None)
    return _on_go(session, token, this, text, target, inform=inform)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

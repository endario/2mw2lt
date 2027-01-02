#!/usr/bin/env python3
"""`rest.py [--provider <harness>] [--provider-session <id>] [--lease] [--root] [--post [--json <body>] [--key <idempotency
key>] | --put --json <body> --key <idempotency key> | --delete --key <idempotency key>] [--delegated [--workspace <team>/<workspace>]] <path> [--all]`: a call to the steering API (doc 126) from any machine.

The path is relative to `/api/v1`, as `/knowledge/units` or `/cards?state=live`. It goes
to the door this workspace names. A session's enrolment token on stdin goes with the current
machine credential on Go's paired session carriers. It stays out of the process table; `--lease`
sends the seat holder's own enrolment, which Go judges at each call. With nothing on stdin, this
session's own enrolment token goes, found as `say.py` finds it (#3551). `--post` sends the path a POST with no body, or with `--json`'s body and
`--key` as its `Idempotency-Key`, as a room's messages take (doc 156). `--put` sends `--json`'s body under
`--key`, as appointing a goal's steward takes (doc 198). `--delete` sends a DELETE with `{}` as
its JSON body under `--key`, as ending an account's co-ownership takes: the door reads every session write as one JSON object. `--root` sends the path under the door's root
`/api/v1` rather than the workspace's, as a team's or a host's settings are, naming the workspace on
the `X-Steering-Workspace` header, since the path names none. `--delegated` exchanges the enrolment the
call would carry, the seat's with `--lease`, and its machine's credential at the console for the seat's delegated bearer (7601-seat-settings
design, decision 2) and sends that alone, as a settings write the owner granted the seat takes. The
token is kept in this process's memory only, never written or printed. `--workspace` sends a delegated
call to another workspace of the team, where the seat's authority reaches it: the exchange stays at
this workspace's own door, which is the one its enrolment belongs to.

Exits 0 with the JSON on stdout; otherwise 1, with the problem's title and remedy on stderr.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import http.client
import json
import os
import stat
import time
import urllib.error
import urllib.parse
import urllib.request

sleep = time.sleep

sys.path.insert(0, str(Path(__file__).resolve().parent))
import connect  # noqa: E402
import contract  # noqa: E402
import door  # noqa: E402
import session_routes  # noqa: E402
from verb_help import error, help_requested, script_help  # noqa: E402

# What the person does about a refusal, for each remedy the contract's Problem names (#5058). A
# remedy this client does not know is read as `none`, as the contract asks.
REMEDY_ADVICE: dict[str, str] = {
    "reconnect": "run /2mw2lt:connect, then send again",
    "fix-input": "change the request, then send it",
    "resend": "send the same request again under a fresh key",
    "wait": "send the same request again in a minute",
    "update-plugin": "update the plugin: this client and the server disagree on the contract",
    "none": "",
}

# The paths this client was taught on the incumbent's door that Go has no route for, with what to
# read there instead; said when Go answers 404 route-unknown, or 404 on a path this client's contract
# holds no route for either, so a route Go comes to serve is reached and a served route's own 404 is
# not read as a missing one.
GO_UNSERVED = (
    ("/tracks/syncs", "Go syncs the lanes as the workspace's mirror moves; GET /tracks names the "
                      "commit synced, awaited or failed"),
    ("/knowledge/brief", "read /knowledge/units, or /knowledge/units/<id>"),
    ("/pulls/", "a pull request is not read on Go"),
    ("/needs/", "a need is not read alone on Go: GET /needs?audience=owner or ?audience=seat lists "
                "the open rows raised to it, and POST /needs/<id>/transitions answers one"),
)

# The workspace a root path's call is routed to, which a workspace path names in the path itself.
WORKSPACE_HEADER = "X-Steering-Workspace"

# The console's RFC 8693 exchange, and what it is told each token is (console/src/lib/token-exchange.ts).
EXCHANGE_PATH = "/api/oauth/token-exchange"
GRANT_TYPE = "urn:ietf:params:oauth:grant-type:token-exchange"
SUBJECT_TOKEN_TYPE = "urn:2mw2lt:enrolment"
ACTOR_TOKEN_TYPE = "urn:2mw2lt:machine"
# A token this close to its expiry is exchanged again before it is sent, so no page goes on one that
# lapses in flight.
EXPIRY_MARGIN = 60.0

# The console's refusal, by RFC 8693's error, in what it means for the seat. When the workspace was
# refused, coordination refused the claims, or the console could not get them, its `error_description` names which, said in
# CLAIMS_REFUSALS.
EXCHANGE_REFUSALS: dict[str, str] = {
    "invalid_grant": "coordination refused the seat's claims: this session does not hold the seat, no grant "
                     "of the owner's stands for this workspace and no one on the team gave it theirs, or its "
                     "grantor no longer owns the team",
    "invalid_target": "the console serves another door than this workspace names",
    "temporarily_unavailable": "the console could not ask coordination; send again in a minute",
    "invalid_request": "the console refused the request's shape: a credential or a workspace it does not accept",
    "unsupported_grant_type": "this client and the console disagree on the exchange: update the plugin",
    "server_error": "the console could not sign the token; send again in a minute",
}
CLAIMS_REFUSALS: dict[str, str] = {
    # The console's own, before it asks coordination.
    "workspace-missing": "the request named no workspace; run /2mw2lt:connect, then send again",
    "workspace-malformed": "the workspace this session names is not a <team>/<workspace> address; run /2mw2lt:connect, "
                           "then send again",
    "workspace-team-reserved": "the workspace this session names begins with a name kept for the console's own pages, "
                               "which no team can have; check the address in the desk, then run /2mw2lt:connect",
    "seat-not-holder": "this session does not hold the seat; only the seated session acts for the owner",
    "delegation-none": "the owner has granted the seat nothing for this workspace; they grant it in Team settings",
    "inheritance-holds-none": "the member who started the seat gives it no setting, and the owner has granted it "
                              "nothing here; the owner grants it in Team settings, or starts the seat themselves",
    "inheritance-starter-left": "the member who started the seat has left the team, and the owner has granted it "
                                "nothing here; the owner grants it in Team settings, or starts the seat themselves",
    "inheritance-withheld": "the owner withheld the authority of whoever starts the seat, and granted nothing "
                            "here; the owner restores it or grants in Team settings",
    "inheritance-controller-moved": "the seat's session now runs on another person's login, which gives it nothing; "
                                    "the person whose seat it is seats it again",
    "inheritance-unsupported": "the console predates the authority a seat inherits; update the console, or the "
                               "owner grants in Team settings",
    "grantor-lost": "the owner who granted it no longer owns the team; the team's owner grants anew in Team settings",
    "delegation-class-unknown": "the grant names a kind of setting the cluster no longer delegates; the owner grants anew",
    "claims-timeout": "coordination did not answer the console in time; send again in a minute",
    "claims-unanswered": "the console could not reach coordination at this workspace's door; send again in a minute",
    "claims-status": "coordination failed while answering the console; send again in a minute, and report it if it lasts",
    "claims-redirected": "coordination's door answered the console with a redirect, which it never follows; "
                         "the door this workspace names is not coordination's",
    "claims-interrupted": "coordination's answer to the console was cut off; send again in a minute",
    "claims-refusal-unreadable": "coordination refused the console in words it could not read; send again, and "
                                 "report it if it lasts",
    "not-authenticated": "coordination did not accept this session's enrolment or its machine's credential: run /2mw2lt:connect",
}


def _claims_says(check: str) -> str:
    """What a claims check means for the seat. The console names the part of coordination's answer it
    could not read as `claims-<part>-…`."""
    if check in CLAIMS_REFUSALS:
        return CLAIMS_REFUSALS[check]
    if check.startswith("claims-"):
        return "the console could not read that part of coordination's answer; send again, and report it if it lasts"
    return "coordination refused the seat's claims by that check"


class ExchangeRefused(Exception):
    """The console's exchange did not answer a token, with why in the seat's words."""


def exchange(root: str, workspace: str, enrolment: str) -> tuple[str, float]:
    """The seat's delegated bearer and the monotonic time it lapses at, exchanged at the console the
    door is served from for this session's enrolment and its machine's credential. The console
    takes only its own origin as the resource, so the credentials never go to a door the client
    names."""
    # The exchange itself sends the enrolment and machine credential, so it is a direct session
    # request: an override door is admitted only when it is the workspace's recorded authority or
    # one its lineage moved from.
    door.recorded_override()
    parts = urllib.parse.urlsplit(root)
    origin = urllib.parse.urlunsplit((parts.scheme, parts.netloc, "", "", ""))
    form = urllib.parse.urlencode({
        "grant_type": GRANT_TYPE, "subject_token": enrolment, "subject_token_type": SUBJECT_TOKEN_TYPE,
        "actor_token": session_routes._machine_token(), "actor_token_type": ACTOR_TOKEN_TYPE,
        "workspace": workspace, "resource": origin,
    }).encode()
    req = urllib.request.Request(origin + EXCHANGE_PATH, data=form, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json", "User-Agent": door.USER_AGENT})
    began = time.monotonic()
    try:
        with door.open_direct(req, timeout=door.SEND_TIMEOUT) as r:
            answer = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            problem = json.loads(e.read() or b"{}")
        except ValueError:
            problem = None
        problem = problem if isinstance(problem, dict) else {}
        said, check = problem.get("error"), problem.get("error_description")
        code = said if isinstance(said, str) else f"status {e.code}"
        if isinstance(check, str) and check:
            raise ExchangeRefused(f"{e.code} the console refused the exchange [{code}: {check}]: " + _claims_says(check)) from None
        raise ExchangeRefused(f"{e.code} the console refused the exchange [{code}]: "
                              + EXCHANGE_REFUSALS.get(code, "it named no reason this client knows")) from None
    except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException, ValueError) as e:
        raise ExchangeRefused(f"the console did not answer the exchange: {e}") from None
    answer = answer if isinstance(answer, dict) else {}
    token, ttl, kind = answer.get("access_token"), answer.get("expires_in"), answer.get("token_type")
    if not isinstance(token, str) or not token:
        raise ExchangeRefused("the console's exchange answered no access_token")
    if kind != "Bearer":
        raise ExchangeRefused(f"the console's exchange answered token_type {kind!r}, not 'Bearer'")
    if not isinstance(ttl, int) or isinstance(ttl, bool) or ttl <= 0:
        raise ExchangeRefused(f"the console's exchange answered expires_in {ttl!r}, not a positive whole number of seconds")
    return token, began + ttl


def fetch(url: str, token: str | None, method: str = "GET", body: bytes | None = None,
          key: str | None = None, workspace: str | None = None, bearer: str | None = None,
          basis: str | None = None) -> tuple[int, dict]:
    """One call, sent again within one budget the call owns when the wire loses the answer — no
    answer, a reset, a gateway speaking for a silo that is down, an answer that is not JSON, as
    a captive portal's is — one line of progress per resend (#5974). A POST without an
    idempotency key is never resent: the server could not tell the resend from a second write. A
    delegated `bearer` goes alone, with no carrier beside it, which Go refuses as ambiguous."""
    headers = {"Accept": "application/json", "User-Agent": door.USER_AGENT}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    elif token:
        headers.update(session_routes.session_headers(token))
    if body is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Idempotency-Key"] = key
    if workspace:
        headers[WORKSPACE_HEADER] = workspace
    if basis:
        # The claims route answers an inherited authority only to a caller that says it reads one.
        headers["X-Steering-Claims-Basis"] = basis
    req = urllib.request.Request(url, headers=headers, method=method,
                                 data=(body if body is not None else b"") if method in ("POST", "PUT", "DELETE") else None)
    if (launch := door.launch_bearer()) and not bearer:
        # A sandboxed launch's session reaches its door through its agent alone (#10265): a door
        # request goes to the relay, and one anywhere else is refused before it is built.
        req = door.relayed(req, launch)
    again = door.resender(time.monotonic(), f"rest: {url}",
                          action="resending under the same key" if key else "asking again")
    resendable = method not in ("POST", "PUT", "DELETE") or bool(key)
    while True:
        try:
            with door.open_direct(req, timeout=door.SEND_TIMEOUT) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            paced = (e.headers.get("Retry-After") or "").strip() if e.headers else ""
            try:
                answer = json.loads(e.read() or b"{}")
            except (ValueError, OSError, http.client.HTTPException):
                answer = {"title": f"the door answered {e.code}"}
            if resendable and session_routes.gateway_down(e.code, paced, answer if isinstance(answer, dict) else {}) \
                    and (pause := again(f"the gateway answered {e.code}")) is not None:
                sleep(pause)
                continue
            return e.code, answer
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException, ValueError) as e:
            if resendable and (pause := again(f"no answer ({e})")) is not None:
                sleep(pause)
                continue
            raise


def refusal_line(status: int, answer: dict, remedy: str | None = None) -> str:
    """A refusal as the clients print it: the status and title, the check, the field and detail it
    names, and what to do about its remedy. A caller that knows the remedy does not apply passes
    `remedy` in its place."""
    if remedy is None:
        remedy = REMEDY_ADVICE.get(answer.get("remedy") if isinstance(answer.get("remedy"), str) else "", "")
    return (f"{status} {answer.get('title') or answer.get('refused') or answer}"
            + (f" [{answer['code']}]" if answer.get("code") else "")
            + (f" field {answer['field']}" if isinstance(answer.get("field"), str) and answer["field"] else "")
            + (f": {answer['detail']}" if isinstance(answer.get("detail"), str) and answer["detail"] else "")
            + (f" — {remedy}" if remedy else ""))


def own_bearer(flags: dict[str, str]) -> tuple[str | None, str | None]:
    """(token, None) for this session's own enrolment, or (None, why there is none)."""
    try:
        ws = connect.required_workspace_root(connect.project_dir())
        return connect.speaking_as(ws, None, flags)[1], None
    except (connect.Refused, SystemExit) as why:
        return None, str(why)


def page_contract(path: str, root: bool = False) -> dict | None:
    # A workspace route's address is stood in as `_/_`, its two segments, to match a pattern by.
    parts = (("/api/v1" if root else "/_/_/api/v1") + urllib.parse.urlsplit(path).path).split("/")
    for route in sorted(contract.ROUTES, key=lambda r: (r.count("{"), r)):
        method, template = route.split(" ", 1)
        segments = template.split("/")
        if method == "GET" and len(segments) == len(parts) and all(
                expected == actual or expected.startswith("{") and expected.endswith("}")
                for expected, actual in zip(segments, parts)):
            page = contract.PAGINATION.get(route)
            if page and page.get("if_query") and page["if_query"] not in dict(
                    urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query, keep_blank_values=True)):
                return None
            return page
    return None


def contracted(method: str, path: str, root: bool = False) -> bool:
    """Whether this client's own contract holds a route for the call: the method, and the path's
    segments against a template's, a `{placeholder}` matching any one segment."""
    parts = (("/api/v1" if root else "/_/_/api/v1") + urllib.parse.urlsplit(path).path).split("/")
    for route in contract.ROUTES:
        verb, template = route.split(" ", 1)
        segments = template.split("/")
        if verb == method and len(segments) == len(parts) and all(
                expected == actual or expected.startswith("{") and expected.endswith("}")
                for expected, actual in zip(segments, parts)):
            return True
    return False


def given(stdin) -> bool:
    """Whether stdin carries something a caller gave it: a pipe, a file, or a stream with no
    descriptor. A terminal or a socket is not read: Claude Code's Bash hands a command a socket that
    never closes, and a call reading it waited 3.5 hours, keeping its session at work (2026-10-20)."""
    try:
        mode = os.fstat(stdin.fileno()).st_mode
    except (OSError, ValueError):
        return not stdin.isatty()
    return stat.S_ISFIFO(mode) or stat.S_ISREG(mode)


def main(argv: list[str], stdin) -> int:
    if help_requested("rest", argv):
        print(script_help("rest", topic=argv[0] if len(argv) == 2 else None))
        return 0
    valued: dict[str, str] = {}
    rest = list(argv)
    for flag in ("--json", "--key", "--post", "--put", "--delete", "--all", "--lease", "--root", "--delegated", "--workspace", *connect.SPEAKER_FLAGS):
        if rest.count(flag) > 1:
            return error("rest", f"{flag} may appear once")
    for flag in ("--json", "--key", "--workspace", *connect.SPEAKER_FLAGS):
        if flag in rest:
            i = rest.index(flag)
            if i + 1 >= len(rest) or rest[i + 1].startswith("--"):
                return error("rest", f"{flag} requires a value")
            valued[flag] = rest[i + 1]
            del rest[i:i + 2]
    sibling = valued.pop("--workspace", None)
    speaker = {f: valued.pop(f) for f in connect.SPEAKER_FLAGS if f in valued}
    if "--provider" in speaker and speaker["--provider"] not in connect.harness_mod.PROVIDERS:
        return error("rest", "--provider names no harness this client knows")
    args = [a for a in rest if a not in ("--all", "--post", "--put", "--delete", "--lease", "--root", "--delegated")]
    if sum(m in rest for m in ("--post", "--put", "--delete")) > 1:
        return error("rest", "--post, --put and --delete name one method; give one")
    method = "POST" if "--post" in rest else "PUT" if "--put" in rest else "DELETE" if "--delete" in rest else "GET"
    if method != "GET" and "--all" in rest:
        return error("rest", f"--{method.lower()} cannot be combined with --all")
    if method == "DELETE" and ("--json" in valued or "--key" not in valued):
        return error("rest", "--delete takes --key and no --json")
    if method == "PUT" and ("--json" not in valued or "--key" not in valued):
        return error("rest", "--put takes --json and --key")
    if valued and method == "GET":
        return error("rest", "--json requires --post or --put; --key requires --post, --put or --delete")
    if sibling is not None and ("--delegated" not in rest or "--root" in rest):
        return error("rest", "--workspace goes with --delegated and without --root: no other credential reaches another workspace")
    if len(args) != 1 or not args[0].startswith("/"):
        return error("rest", "name one API path beginning with /")
    if args[0].split("?")[0].split("/")[1:3] == ["api", "v1"]:
        return error("rest", "the path goes after /api/v1, which the client adds: name it without that prefix")
    if "--json" in valued:
        try:
            json.loads(valued["--json"])
        except ValueError:
            return error("rest", "--json requires valid JSON")
    # The door reads every session write as one JSON object under application/json, a DELETE
    # included: with no body it is refused (#11679).
    body = valued["--json"].encode() if "--json" in valued else b"{}" if method == "DELETE" else None
    base = door.door_url()
    root, workspace = door.split(base)
    if workspace is None:
        print("this workspace's door names no workspace; set STEERING_DOOR to …/<team>/<workspace>", file=sys.stderr)
        return 2
    if sibling is not None:
        base = f"{root}/{sibling}"
        if door.split(base) != (root, sibling):
            return error("rest", "--workspace takes a workspace's address, <team>/<workspace>")
    why_none = None
    delegated = "--delegated" in rest
    if "--lease" in rest:
        import lease
        try:
            held = lease.held(speaker)
        except ValueError as why:
            return error("rest", str(why))
        if held is None:
            print(lease.NONE, file=sys.stderr)
            return 1
        # The seat is the holder's own enrolment, judged by Go at each call.
        token = held["token"]
    else:
        token = (stdin.read().strip() or None) if given(stdin) else None
    if token is None:
        token, why_none = own_bearer(speaker)
    if delegated and token is None:
        print(f"no enrolment to exchange: {why_none}", file=sys.stderr)
        return 1
    at_root = "--root" in rest
    url = f"{root if at_root else base}/api/v1{args[0]}"
    page = page_contract(args[0], root=at_root) if "--all" in rest else None
    collected, first = [], None
    out = None
    bearer, lapses = None, 0.0
    while True:
        try:
            if delegated and time.monotonic() >= lapses - EXPIRY_MARGIN:
                bearer, lapses = exchange(root, workspace, token)
            status, answer = fetch(url, token, method, body, valued.get("--key"), workspace if at_root else None, bearer)
        except ExchangeRefused as why:
            print(why, file=sys.stderr)
            return 1
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
            print(f"the door at {base} did not answer: {e}", file=sys.stderr)
            return 1
        if not isinstance(answer, dict):
            print(f"{status} the door answered something that is not an object", file=sys.stderr)
            return 1
        if not 200 <= status < 300:
            asked = args[0].split("?")[0]
            hint = next((h for prefix, h in GO_UNSERVED if asked.startswith(prefix)), None)
            served = contracted(method, args[0], at_root)
            unknown = status == 404 and answer.get("code") == "route-unknown"
            # A table's hint is for a path that is no route: said when Go says so, or when this
            # client's contract holds no route for the call either. A served route's own 404, a need
            # or a card not found, is Go's refusal alone.
            unserved = status == 404 and hint is not None and (unknown or not served)
            # route-unknown's remedy is the update, for a client and a door that disagree on the
            # contract. On a path this client's own contract holds no route for either they agree,
            # and no update of this one would serve it: the remedy is not said, and what to read is.
            agreed = unknown and hint is not None and not served
            print(refusal_line(status, answer, "" if agreed else None), file=sys.stderr)
            if unserved:
                print(f"{asked} is not a route on Go"
                      + (", nor of this client's contract, so no update of it would serve the path" if agreed else "")
                      + f": {hint}", file=sys.stderr)
            if delegated and answer.get("code") == "terminal-route-closed":
                print(f"{method} {args[0].split('?')[0]} takes no delegated bearer: send it without --delegated, "
                      "on the session carrier", file=sys.stderr)
            if why_none and status in (401, 403):
                print(f"no credential was sent: {why_none}", file=sys.stderr)
            return 1
        if "--all" not in rest:
            out = answer
            break
        if page is None:
            if answer.get("next"):
                print("the route has no paging contract; update the plugin before collecting its pages", file=sys.stderr)
                return 1
            out = answer
            break
        field = page["collection"]
        if not isinstance(answer.get(field), list):
            print(f"the door's paged answer has no {field} list", file=sys.stderr)
            return 1
        if first is None:
            first = {k: answer[k] for k in page.get("first", []) if k in answer}
        collected.extend(answer[field])
        if not answer.get("next") or answer.get(page.get("stop")) is True:
            out = {**answer, **first, field: collected}
            break
        parts = urllib.parse.urlsplit(url)
        replaced = {page["parameter"], *page.get("drop_query", [])}
        query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k not in replaced]
        url = urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query + [(page["parameter"], answer["next"])])))
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin))

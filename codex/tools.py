"""The typed seat, timer and checkpoint tools, read from the table the Claude module registers them
from (`hooks/mod/tools.ts`, #12043) and built and refused as `hooks/mod/frames.ts` does: a call is
judged field by field, then by the tool's rules, then made into a verb line, a JSON body or an argv
from the tool's own pieces. `hooks/mod/test/tool-cases.ts` holds both readers to the same answers.

The module's answers are JavaScript's `String()` and `JSON.stringify`, so a value is turned into
text here as they turn it."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "hooks" / "mod" / "tools.ts"
_DECLARED = re.compile(r"^export const TOOLS\b[^=\n]*= ", re.M)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_CONTROL_BUT_LINES = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_CONTROL_UNENCODABLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Half a UTF-16 pair, which a JSON string can carry and no UTF-8 can: the client's own stdin would fail on it.
_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")


def table(source: str | None = None) -> dict:
    """The tools a tools.ts states: what follows its declaration's `= ` is JSON."""
    text = TABLE.read_text() if source is None else source
    at = _DECLARED.search(text)
    if at is None:
        raise ValueError("no `export const TOOLS` declaration")
    return json.loads(text[at.end():])


def text_of(v: object) -> str:
    """`String(v)`."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, list):
        return ",".join("" if x is None else text_of(x) for x in v)
    if isinstance(v, dict):
        return "[object Object]"
    return str(v)


def _json(v: object) -> str:
    """`JSON.stringify(v)`."""
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _given(a: dict, k: str) -> bool:
    return a.get(k) is not None


def _present(a: dict, k: str) -> bool:
    return _given(a, k) and text_of(a[k]).strip() != ""


def _same(x: object, v: object) -> bool:
    """`x === v`, for the scalars a condition names."""
    if isinstance(x, bool) or isinstance(v, bool):
        return isinstance(x, bool) and isinstance(v, bool) and x == v
    if isinstance(x, (int, float)) and isinstance(v, (int, float)):
        return x == v
    return isinstance(x, str) and isinstance(v, str) and x == v


def carries(c: object, a: dict) -> bool:
    """Whether the call carries a field `c` names, by key alone, as the module's `carries`: a blank
    value, null included, is carried, and a rule that forbids it refuses it."""
    if isinstance(c, str):
        return c in a
    if isinstance(c.get("any"), list):
        return any(k in a for k in c["any"])
    return holds(c, a)


def holds(c: object, a: dict) -> bool:
    if isinstance(c, str):
        return _present(a, c)
    if isinstance(c.get("any"), list):
        return any(_present(a, k) for k in c["any"])
    return all(_same(a.get(k), v) for k, v in c.items())


def pieces(ps: list, a: dict) -> list[str]:
    out: list[str] = []
    for p in ps:
        if isinstance(p, str):
            out.append(p)
        elif "$field" in p:
            out.append(text_of(a[p["$field"]]) if _given(a, p["$field"]) else "")
        elif "$if" in p:
            out += pieces(p["then"] if holds(p["$if"], a) else p.get("else", []), a)
        elif "$join" in p:
            out.append("".join(pieces(p["$join"], a)))
        elif "$spread" in p:
            got = a.get(p["$spread"])
            out += [text_of(x) for x in ([] if got is None else got)]
        else:
            got = a.get(p["$lines"])
            out += [p["prefix"] + line for line in ("" if got is None else text_of(got)).split("\n") if line]
    return out


_ABSENT = object()


def filled(t: object, a: dict, fields: dict) -> object:
    """A JSON template with each `$field` filled, and a key whose field is absent left out."""
    if isinstance(t, list):
        return [x for x in (filled(x, a, fields) for x in t) if x is not _ABSENT]
    if not isinstance(t, dict):
        return t
    if isinstance(t.get("$field"), str):
        k = t["$field"]
        if not _given(a, k):
            return _ABSENT
        return text_of(a[k]) if (fields.get(k) or {}).get("type") == "string" else a[k]
    return {k: v for k, v in ((k, filled(v, a, fields)) for k, v in t.items()) if v is not _ABSENT}


def _whole(v: object) -> bool:
    """`Number.isInteger(v)`."""
    return not isinstance(v, bool) and (isinstance(v, int) or isinstance(v, float) and v.is_integer())


def judge(name: str, t: dict, a: dict) -> str | None:
    """Why the call is refused, or None to make it."""
    for k in t["required"]:
        if k not in a or a[k] == "":
            return f"{k} is required"
    one_of = t.get("oneOf")
    if one_of and len([k for k in one_of if k in a and a[k] != ""]) != 1:
        return f"{name} takes one of {' or '.join(one_of)}"
    for k, v in a.items():
        f = t["fields"].get(k)
        if f is None:
            return f"{name} takes no {k}"
        for x in v if isinstance(v, list) else [v]:
            s = text_of(x)
            if _LONE_SURROGATE.search(s):
                return f"{k} is not well-formed text"
            if f.get("encode") and _CONTROL_UNENCODABLE.search(s):
                return f"{k} carries a control character other than a newline, a tab or a carriage return"
            if not f.get("encode") and (_CONTROL_BUT_LINES if f.get("lines") else _CONTROL).search(s):
                return (f"{k} carries a control character other than a newline or a tab" if f.get("lines")
                        else f"{k} carries a control character or a newline")
            if (f.get("word") or f["type"] == "array") and (re.search(r"\s", s) or s == ""):
                return f"{k} is one word"
            if f.get("max") and len(s) > f["max"]:
                return f"{k} is at most {f['max']} characters"
            if f.get("maxBytes") and len(s.encode()) > f["maxBytes"]:
                return f"{k} is at most {f['maxBytes']} bytes"
        if f.get("enum") and text_of(v) not in f["enum"]:
            return f"{k} is one of {', '.join(f['enum'])}"
        if f["type"] == "integer" and not _whole(v):
            return f"{k} is a whole number"
    for r in t.get("rules", []):
        if ("when" not in r or holds(r["when"], a)) and ("need" not in r or not holds(r["need"], a)) \
                and ("forbid" not in r or carries(r["forbid"], a)):
            return r["refused"]
    return None


def encoded(s: str, how: str) -> str:
    """frames.ts's `encoded`: a field pasted into a sentence, as lease.py decodes it."""
    def broken(t: str) -> str:
        return re.sub(r" (?=because)|(?<=because) ", "%20", t.replace("\r", "%0D").replace("\n", "%0A").replace("\t", "%09"))

    if how == "verbatim":
        return re.sub(r"^ +| +\Z", lambda m: "%20" * len(m[0]), broken(s.replace("%", "%25")))
    first, *rest = [broken(label.strip()) for label in s.split(";")]
    return first + "".join((";" if label.startswith("because") else "; ") + label for label in rest)


def schema(t: dict) -> dict:
    """The input schema the model is given, as the module's `schemaOf` makes it."""
    def prop(f: dict) -> dict:
        return {"type": f["type"], "description": f["description"],
                **({"enum": f["enum"]} if f.get("enum") else {}), **({"maxLength": f.get("max") or f["maxBytes"]} if f.get("max") or f.get("maxBytes") else {}),
                **({"items": {"type": "string"}} if f["type"] == "array" else {})}
    return {"type": "object", "properties": {k: prop(f) for k, f in t["fields"].items()},
            "required": t["required"], "additionalProperties": False}


def seat_call(tools: dict, name: str, a: dict) -> dict:
    """`seatCall`: the client and what it is given, or `{"refused": why}`."""
    t = tools["seat"].get(name)
    if t is None:
        return {"refused": f"no seat tool {name}"}
    why = judge(name, t, a)
    if why is not None:
        return {"refused": why}
    c = t["call"]
    if c["client"] == "say":
        sent = {k: encoded(text_of(v), how) if (how := t["fields"][k].get("encode")) else v for k, v in a.items()}
        return {"client": "say", "stdin": "".join(pieces(c["line"], sent))}
    if c["client"] == "reply":
        return {"client": "reply", "stdin": _json(filled(c["json"], a, t["fields"]))}
    return {"client": "card", "argv": pieces(c["argv"], a)}


def timer_call(tools: dict, name: str, a: dict) -> dict:
    """`timerCall`: timer.py's argv after the session, and its stdin, or `{"refused": why}`."""
    t = tools["timer"].get(name)
    if t is None:
        return {"refused": f"no timer tool {name}"}
    why = judge(name, t, a)
    if why is not None:
        return {"refused": why}
    c = t["call"]
    return {"argv": pieces(c["argv"], a), **({"stdin": _json(filled(c["json"], a, t["fields"]))} if "json" in c else {})}


def checkpoint_call(tools: dict, a: dict) -> dict:
    """`checkpointCall`: checkpoint.py's boundary, text, lessons, mirror and card, or `{"refused": why}`."""
    boundaries = tools["checkpoint"]["inputSchema"]["properties"]["boundary"]["enum"]
    for k in a:
        if k not in ("boundary", "text", "learned", "mirror", "card"):
            return {"refused": f"checkpoint takes no {k}"}
    boundary, text, learned, mirror, card = (a.get(k) for k in ("boundary", "text", "learned", "mirror", "card"))
    if not isinstance(boundary, str) or boundary not in boundaries:
        return {"refused": f"boundary is one of {', '.join(boundaries)}"}
    if not isinstance(text, str) or text == "":
        return {"refused": "text is required"}
    if "learned" in a and not isinstance(learned, list):
        return {"refused": "learned is a list"}
    if "mirror" in a and (not isinstance(mirror, str) or mirror == ""):
        return {"refused": "mirror is a URL"}
    if "card" in a and (not isinstance(card, str) or not re.fullmatch(r"[0-9a-f]{1,24}", card)):
        return {"refused": "card is the wire id of the card the checkpoint names, or a unique prefix of one"}
    return {"boundary": boundary, "text": text, **({"learned": _json(learned)} if "learned" in a else {}),
            **({"mirror": mirror} if "mirror" in a else {}), **({"card": card} if "card" in a else {})}

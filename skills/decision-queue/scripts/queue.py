#!/usr/bin/env python3
"""Decision queue tool. It owns only time stamps, hashes, line numbers, ordering, field checks, waiting,
and adding or retiring rules.

The hub (the model) makes the judgments by the skill's instructions; this tool settles only the values a
model easily gets wrong or that only a machine can compare. The format contract is `references/card.md`;
settings, commands and exit codes are `references/config.md`. Standard library only (Python 3.11+,
settings read with tomllib).

    uv run --no-project python queue.py [--project <root>] <command> ...
    uv run --no-project python queue.py --self-test [--keep <dir>]

Clock: if the environment value DQ_NOW (ISO 8601) is set, the tool uses that time plus the time elapsed
since the process started, in DQ_NOW's offset. This keeps the self-test deterministic; hubs do not set it.
Otherwise the tool uses the machine's local time zone.
"""
import argparse
import contextlib
import copy
import fcntl
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
import tomllib
from datetime import datetime, timedelta
from pathlib import Path

_T0 = time.monotonic()

KINDS = ["post", "forward", "merge", "delete", "session-op", "choice", "todo", "confirm", "rule-change"]
RISKS = ["internal", "irreversible", "external"]
INNER = "internal"
DEFAULT_RISK = {"post": "external", "delete": "irreversible", "merge": "irreversible"}
RULE_KIND = "rule-change"
FORWARD_KIND = "forward"
SAY_KINDS = ["question", "decision", "direction", "feedback"]
HUMAN_VIA = "human"
HUB = "hub"
LISTEN_ON, LISTEN_OFF = "listening", "stopped-listening"
WATCH_STOP, WATCH_BACK = "watch-stopped", "watch-resumed"
TYPES = ["in", "changed", "add", "refresh", "merge", "auto", "askback", "drop", "note", "forward", "reroute",
         "pin", "ask", "submit", "received", "say", "reply", "running", "handoff", "result", "mark", "reopen",
         "rule", "unrule", "promise", "kept", "status", "shown"]
TOOL_ONLY = {"submit", "received", "status", "rule", "unrule"}
DEDICATED = {"in", "changed", "add"}
FROM_TYPES = {"merge", "auto", "askback", "note", "forward", "reroute"}
# Events a card accepts by its state (card.md "Card states and transitions"). running and handoff are also
# accepted on a waiting card that has a say decision
TRANSITIONS = {"running": {"submitted", "received"}, "handoff": {"submitted", "received", "running"},
               "result": {"running", "handoff"}, "mark": {"waiting", "submitted", "received"},
               "reopen": {"done", "held", "failed"}, "refresh": {"waiting"}, "drop": {"waiting"},
               "merge": {"waiting"}, "shown": {"waiting"}}
# Fields refresh may change: the hub-filled fields of the card table. Tool-written fields are refused (card.md)
PATCHABLE = {"kind", "risk", "title", "why_now", "why_person", "also", "waiting", "blocks", "due", "options", "payload", "target",
             "owner", "hold", "reopen", "context"}
CARD_TYPES = {"refresh", "merge", "ask", "reply", "running", "handoff", "result", "mark", "reopen", "shown"}
OUTCOMES = {"done": "done", "failed": "failed", "held": "held", "halted": "waiting"}
HALTED = "halted"
OPEN = {"waiting", "submitted", "received", "running", "handoff", "held"}
WORKING = {"submitted", "received", "running", "handoff"}
DISP = {"add": "new card", "merge": "merged", "auto": "by rule", "askback": "asked back", "refresh": "refreshed",
        "reopen": "reopened", "drop": "dropped", "note": "noted", "forward": "forwarded"}
REDUCED = {"merge", "auto", "askback", "drop", "note", "forward"}
WAKE = {"in", "changed", "submit", "ask", "pin", "reroute"}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# Values written by versions before 0.4.0, which stored Korean labels. Reading an old log maps them to the
# English values above. Cards added with a Korean kind or risk keep hashing with the Korean labels
# (legacy_labels) so submits and shown records made before the upgrade still match.
LEGACY = {
    "kind": {"글 게시": "post", "세션 전달": "forward", "머지 또는 적용": "merge", "삭제": "delete",
             "세션 조작": "session-op", "선택": "choice", "할 일": "todo", "확인": "confirm", "원칙 변경": "rule-change"},
    "risk": {"안쪽": "internal", "되돌리기 어려움": "irreversible", "밖으로 나감": "external"},
    "outcome": {"완료": "done", "실패": "failed", "보류": "held", "멈춤": "halted"},
    "say": {"물음": "question", "결정": "decision", "방향": "direction", "피드백": "feedback"},
    "via": {"감시": "watch", "세션 메일": "session-mail", "허브 물음": "hub-question", "사람 말": "human"},
    "what": {"듣기 시작": LISTEN_ON, "듣기 끝": LISTEN_OFF, "감시 멈춤": WATCH_STOP, "감시 다시 돎": WATCH_BACK},
    "by": {"허브": HUB},
}
LEGACY_BACK = {f: {v: k for k, v in m.items()} for f, m in LEGACY.items()}


def legacy(field, v):
    return LEGACY[field].get(v, v) if isinstance(v, str) else v


def normalize_card(card):
    """Map old Korean labels in a card (or a refresh patch) to the English values, in place"""
    if not isinstance(card, dict):
        return card
    for f in ("kind", "risk"):
        if f in card:
            card[f] = legacy(f, card[f])
    if isinstance(card.get("source"), dict) and "via" in card["source"]:
        card["source"]["via"] = legacy("via", card["source"]["via"])
    rule = (card.get("payload") or {}).get("rule") if isinstance(card.get("payload"), dict) else None
    if isinstance(rule, dict) and "kind" in rule:
        rule["kind"] = legacy("kind", rule["kind"])
    return card


def normalize_event(e):
    """Map old Korean labels in one event to the English values, in place. Returns the event"""
    t = e.get("type")
    if t == "add" and isinstance(e.get("card"), dict):
        c = e["card"]
        if c.get("kind") in LEGACY["kind"] or c.get("risk") in LEGACY["risk"]:
            c["legacy_labels"] = True
        normalize_card(c)
    elif t == "refresh" and isinstance(e.get("patch"), dict):
        normalize_card(e["patch"])
    elif t == "in" and isinstance(e.get("in"), dict):
        i = e["in"]
        for f, m in (("via", "via"), ("kind", "kind")):
            if f in i:
                i[f] = legacy(m, i[f])
    elif t == "result" and "outcome" in e:
        e["outcome"] = legacy("outcome", e["outcome"])
    elif t == "say" and "kind" in e:
        e["kind"] = legacy("say", e["kind"])
    elif t == "status" and "what" in e:
        e["what"] = legacy("what", e["what"])
    elif t == "rule" and isinstance(e.get("rule"), dict) and "kind" in e["rule"]:
        e["rule"]["kind"] = legacy("kind", e["rule"]["kind"])
    if t in ("auto", "forward"):
        for f in ("kind", "risk"):
            if f in e:
                e[f] = legacy(f, e[f])
    if "by" in e:
        e["by"] = legacy("by", e["by"])
    return e


class Refuse(Exception):
    """Refused. Exit code 1 and a one-line reason"""


class Usage(Exception):
    """Usage or settings error. Exit code 2"""


# ── Clock and forms ────────────────────────────────────────────────────────

def now_dt():
    base = os.environ.get("DQ_NOW")
    if base:
        return parse_iso(base) + timedelta(seconds=time.monotonic() - _T0)
    return datetime.now().astimezone()


def local_tz():
    """The offset times are shown in: DQ_NOW's offset when set, else the machine's local zone"""
    base = os.environ.get("DQ_NOW")
    return parse_iso(base).tzinfo if base else datetime.now().astimezone().tzinfo


def now_iso():
    return now_dt().replace(microsecond=0).isoformat()


def parse_iso(s):
    if not isinstance(s, str):
        raise ValueError("time is not a string")
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        raise ValueError("no time zone offset")
    return d


def ts(s):
    return parse_iso(s).timestamp()


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def canon(o):
    return json.dumps(o, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def dumps_line(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def one_line(s, n=100):
    s = re.sub(r"[\t\r\n]+", " ", str(s if s is not None else "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def parse_span(v, name):
    if isinstance(v, (int, float)):
        return float(v)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(s|m|h)", str(v).strip())
    if not m:
        raise Usage(f"setting {name} has the wrong form: {v!r} (e.g. 60s, 2h)")
    return float(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2)]


def base_risk(kind):
    return DEFAULT_RISK.get(kind, INNER)


def risk_ok(card):
    base = base_risk(card.get("kind"))
    return base == INNER or card.get("risk") == base


def option_hash(card, opt):
    """The hash covers the title, kind, risk, the whole chosen option, the payload and the target.
    It does not cover the evidence. Cards from before 0.4.0 hash with their old Korean kind and risk labels"""
    t = card.get("target") or None
    kind, risk = card.get("kind"), card.get("risk")
    if card.get("legacy_labels"):
        kind, risk = LEGACY_BACK["kind"].get(kind, kind), LEGACY_BACK["risk"].get(risk, risk)
    return sha(canon({
        "title": card.get("title"), "kind": kind, "risk": risk,
        "option": {"key": opt.get("key"), "label": opt.get("label"), "effect": opt.get("effect"),
                   "draft": opt.get("draft")},
        "payload": card.get("payload"),
        "target": None if t is None else {"key": t.get("key"), "value": t.get("value"), "observed": t.get("observed")},
    }))


# ── Settings and root ──────────────────────────────────────────────────────

CONF_REL = Path(".agent") / "decision-queue.toml"
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# The watch child process gets only these, QUEUE_TARGETS and the names a watch lists in env
WATCH_BASE_ENV = ("PATH", "HOME", "LANG")


def find_root(project=None, cwd=None):
    if project:
        p = Path(project).expanduser().resolve()
        if not p.is_dir():
            raise Usage(f"no project folder: {p}")
        return p
    d = Path(cwd or os.getcwd()).resolve()
    for c in [d, *d.parents]:
        if (c / CONF_REL).is_file():
            return c
    raise Usage(f"no project root: no {CONF_REL} from {d} upward. Pass --project")


def load_config(root):
    f = root / CONF_REL
    raw = {}
    if f.is_file():
        try:
            raw = tomllib.loads(f.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise Usage(f"settings TOML error {f}: {e}")
    qd = Path(raw.get("queue_dir", ".decision-queue"))
    if qd.name != ".decision-queue":
        raise Usage(f"queue_dir must end in .decision-queue: {qd}")
    queue_dir = inside(root, qd, "queue_dir")
    order = raw.get("order", {}) or {}
    watches = []
    for i, w in enumerate(raw.get("watch", []) or []):
        if not w.get("cmd"):
            raise Usage(f"watch[{i}] has no cmd")
        env = w.get("env", []) or []
        if not (isinstance(env, list) and all(isinstance(x, str) and ENV_NAME.match(x) for x in env)):
            raise Usage(f"watch[{i}].env must be a list of environment variable names")
        watches.append({"name": str(w.get("name") or f"watch{i}"), "cmd": str(w["cmd"]), "env": list(env),
                        "every": parse_span(w.get("every", "60s"), "watch.every"),
                        "timeout": parse_span(w.get("timeout", "30s"), "watch.timeout")})
    routes = []
    for i, r in enumerate(raw.get("routes", []) or []):
        if not r.get("session"):
            raise Usage(f"routes[{i}] has no session")
        routes.append({"match": dict(r.get("match", {}) or {}), "session": str(r["session"]),
                       "scope": str(r.get("scope", ""))})
    ledger = dict(raw.get("ledger", {}) or {})
    if ledger.get("open_items"):
        inside(root, Path(str(ledger["open_items"])), "ledger.open_items")
    repeat = int(order.get("repeat", 3))
    if repeat < 1:
        raise Usage("order.repeat must be 1 or more")
    return {
        "queue_dir": queue_dir,
        "artifact": bool(raw.get("artifact", False)),
        "people": dict(raw.get("people", {}) or {}),
        "safety": dict(raw.get("safety", {}) or {}),
        "watch": watches,
        "routes": routes,
        "due_soon": parse_span(order.get("due_soon", "2h"), "order.due_soon"),
        "repeat": repeat,
        "notify": dict(raw.get("notify", {}) or {}),
        "ledger": ledger,
    }


def inside(root, rel, name):
    """A settings path: relative, and still under the project root once resolved (symbolic links included)"""
    if rel.is_absolute():
        raise Usage(f"{name} must be a path relative to the project root: {rel}")
    base = root.resolve()
    p = (base / rel).resolve()
    if p != base and base not in p.parents:
        raise Usage(f"{name} leaves the project root: {rel}")
    return base / rel


# ── Ordering ───────────────────────────────────────────────────────────────

TIERS = [("pinned", "Pinned"), ("due", "Due soon"), ("person", "Person waiting"),
         ("blocked", "Session blocked"), ("reopened", "Reopened"), ("rest", "Oldest first")]


def minutes(a, b):
    return max(0, math.floor((b - a) / 60 + 0.5))


def dur(m):
    m = int(m)
    if m >= 1440:
        h = (m % 1440) // 60
        return f"{m // 1440}d" + (f" {h}h" if h else "")
    if m >= 60:
        return f"{m // 60}h" + (f" {m % 60}m" if m % 60 else "")
    return f"{m}m"


def local_hm(s):
    return parse_iso(s).astimezone(local_tz()).strftime("%H:%M")


def weight(card):
    """Light: internal, has a recommended option and the target is settled"""
    if card.get("risk") == "external":
        return {"light": False, "why": "external"}
    if card.get("risk") == "irreversible":
        return {"light": False, "why": "irreversible"}
    if card.get("kind") == RULE_KIND:
        return {"light": False, "why": "changes a rule"}
    if not any(o.get("recommended") for o in card.get("options") or []):
        return {"light": False, "why": "no recommended option"}
    if (card.get("target") or {}).get("open"):
        return {"light": False, "why": "target not settled"}
    return {"light": True, "why": "internal, recommended"}


def tier_of(card, now, due_soon):
    if card.get("pinned"):
        return 0
    if card.get("due") and ts(card["due"]["at"]) - now <= due_soon:
        return 1
    if card.get("waiting"):
        return 2
    if card.get("blocks"):
        return 3
    if card.get("reopened"):
        return 4
    return 5


def key_of(card, tier):
    if tier == 0:
        return (-ts(card["pinned"]),)
    if tier == 1:
        return (ts(card["due"]["at"]),)
    if tier == 2:
        return (ts(card["waiting"]["since"]),)
    if tier == 3:
        return (-len(card["blocks"]), ts(card["source"]["at"]))
    if tier == 4:
        return (ts(card["reopened"].get("at") or card["source"]["at"]),)
    return (ts(card["source"]["at"]),)


def reasons(card, tier, now):
    """The short reason line and the long reason, both from the order fields and the clock"""
    blocks = card.get("blocks") or []
    block_s = (f"{', '.join(blocks)} {'is' if len(blocks) == 1 else 'are'} blocked waiting for this decision."
               if blocks else "")
    w = card.get("waiting")
    wait_min = minutes(ts(w["since"]), now) if w else 0
    wait_for = "just now" if wait_min < 1 else f"for {dur(wait_min)}"
    wait_s = f"{w['who']} has been waiting for an answer {wait_for}." if w and wait_min >= 1 else (
        f"{w['who']} started waiting for an answer just now." if w else "")
    d = card.get("due")
    due_short = due_s = ""
    if d:
        hm, what = local_hm(d["at"]), d.get("what", "")
        if ts(d["at"]) < now:
            late = math.floor((now - ts(d["at"])) / 60)  # elapsed time rounds down; under a minute is "just now"
            by = "just now" if late < 1 else f"{dur(late)} ago"
            due_short = f"{what} due {hm} passed {by}"
            due_s = f"The {hm} {what} deadline passed {by}. The hub checks whether it still matters."
        else:
            left = dur(minutes(now, ts(d["at"])))
            due_short = f"{left} to {what} at {hm}"
            due_s = f"{left} left until {what} at {hm}."
    age_min = minutes(ts(card["source"]["at"]), now)
    age = "under 1m" if age_min < 1 else dur(age_min)
    if tier == 0:
        short, lead = "pinned by you", "You pinned this card."
    elif tier == 1:
        short, lead = due_short, due_s
    elif tier == 2:
        short, lead = (f"{w['who']} waiting {dur(wait_min)}" if wait_min >= 1 else f"{w['who']} waiting"), wait_s
    elif tier == 3:
        short = f"{len(blocks)} sessions blocked" if len(blocks) > 1 else f"{blocks[0]} blocked"
        lead = block_s
    elif tier == 4:
        why = card["reopened"].get("why") or ""
        short, lead = why or "reopened", f"A closed card reopened. {why}".strip()
    else:
        short = "just arrived" if age_min < 1 else f"arrived {age} ago"
        lead = f"No one is waiting and no session is blocked. It arrived {age} ago."
    rest = [s for s in (due_s, wait_s, block_s) if s and s != lead]
    return short, " ".join([lead, *rest])


def rank(cards, now, due_soon=7200.0):
    rows = []
    for c in cards:
        t = tier_of(c, now, due_soon)
        rows.append((t, key_of(c, t), c["id"], c))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    out = []
    for i, (t, _, _, c) in enumerate(rows, 1):
        short, why = reasons(c, t, now)
        out.append({**c, "rank": i, "tier": TIERS[t][0], "tierLabel": TIERS[t][1], "reason": short, "why": why,
                    "weight": weight(c)})
    return out


def pressure(ranked, now):
    sessions = []
    for c in ranked:
        for b in c.get("blocks") or []:
            if b not in sessions:
                sessions.append(b)
    people = [{"who": c["waiting"]["who"], "min": minutes(ts(c["waiting"]["since"]), now), "id": c["id"]}
              for c in ranked if c.get("waiting")]
    people.sort(key=lambda p: -p["min"])
    return {"decisions": len(ranked), "sessions": sessions, "people": people,
            "light": sum(1 for c in ranked if c["weight"]["light"])}


def pressure_line(p):
    if not p["decisions"]:
        return "pressure: 0 human decisions"
    s = (f"pressure: {p['decisions']} decisions only a human can make, {len(p['sessions'])} sessions blocked, "
         f"{len(p['people'])} people waiting")
    if p["people"]:
        s += f" (longest {dur(p['people'][0]['min'])})"
    return s


# ── Rebuilding state from events ───────────────────────────────────────────

_CHAIN_WARNED = []  # build warns about a broken chain once per process


def _void_accepted(st, c, *decisions):
    """A decision that no longer stands (voided by a changed hash, a conflicting choice or a halt) stops settling the
    refused terminal decisions before it. A decision that ran stays in st["accepted"] even if the card reopens"""
    acc = st["accepted"].get(c["id"])
    for d in decisions:
        if acc and d and d.get("n") in acc:
            acc.remove(d["n"])


def build(lines, cfg):
    """Rebuild cards, inputs, rules and check material from the event lines. Does not depend on the clock"""
    st = {"cards": {}, "inputs": {}, "rules": {}, "chain": [], "events": [], "src": {}, "changed": {},
          "corrections": [], "suggest": {}, "promises": [], "promise_closed": {}, "autos": [], "forwards": [],
          "watch": {}, "repeat": cfg["repeat"], "submit_issues": [], "unauth": [], "say_issues": [], "accepted": {},
          "id_issues": [], "line_issues": []}
    cards, inputs, rules = st["cards"], st["inputs"], st["rules"]
    prev = None
    for n, line in enumerate(lines, 1):
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            e = None
        if not isinstance(e, dict):  # Not a JSON object: reported by check as line, skipped here, writes refused
            st["line_issues"].append(n)
            prev = line
            continue
        e = normalize_event(e)
        if e.get("prev") != (sha(prev) if prev is not None else None):
            st["chain"].append(n)
        prev = line
        e["_n"] = n
        st["events"].append(e)
        t, at = e.get("type"), e.get("at")
        c = cards.get(e.get("id")) if isinstance(e.get("id"), str) else None
        frm = e.get("from")
        inp = inputs.get(frm) if isinstance(frm, int) else None
        if t == "in":
            i = dict(e.get("in") or {})
            inputs[n] = {**i, "n": n, "at": i.get("at") or at, "rec_at": at, "disp": None, "pinned": None,
                         "fixed": None}
            if i.get("src"):
                st["src"][i["src"]] = n
        elif t == "changed":
            st["changed"][e.get("key")] = e.get("value")
        elif t == "add":
            card = copy.deepcopy(e.get("card") or {})
            cid = card.get("id")
            if not (isinstance(cid, str) and ID_RE.fullmatch(cid)) or cid in cards:
                # Only do_add checks ids on the way in. A line written outside the tool with a bad id (a path such
                # as ../x) or a repeated id never becomes a card, so it cannot name a file
                st["id_issues"].append({"n": n, "id": cid})
                continue
            src_in = (card.get("source") or {}).get("in")
            card.update({"status": "waiting", "added_at": at, "add_line": n, "pinned": None, "reopened": None,
                         "reopen_last": None, "result": None, "submit": None, "submits": [], "thread": [],
                         "notes": [], "context_updated": None, "handoff_at": None, "say_decision": None,
                         "conflict": None})  # shown exists only once the card was shown (keeps the copy form of older cards)
            card.setdefault("also", [])
            card.setdefault("blocks", [])
            if src_in in inputs:
                if inputs[src_in]["pinned"]:
                    card["pinned"] = inputs[src_in]["pinned"]
                inputs[src_in]["disp"] = {"type": "add", "id": card.get("id"), "at": at}
            cards[card.get("id")] = card
            if card.get("kind") == RULE_KIND:
                st["suggest"] = {}
        elif t == "rule":
            rules[e.get("rule_id")] = {**(e.get("rule") or {}), "rule_id": e.get("rule_id"), "card": e.get("id"),
                                       "submit": e.get("submit"), "n": n, "active": True, "at": at}
        elif t == "unrule":
            if e.get("rule_id") in rules:
                rules[e["rule_id"]]["active"] = False
                rules[e["rule_id"]]["off"] = n
        elif t in ("promise", "kept"):
            # of names an earlier promise line: a promise with of replaces it, kept closes it. check compares only open promises
            if t == "promise":
                st["promises"].append(e)
            if isinstance(e.get("of"), int):
                st["promise_closed"][e["of"]] = n
        elif t == "status":
            if e.get("what") in (WATCH_STOP, WATCH_BACK):
                st["watch"][e.get("name")] = e["what"]
        # How a reduced input was handled
        if t in ("auto", "forward"):
            r = rules.get(e.get("rule"))
            (st["autos"] if t == "auto" else st["forwards"]).append(
                {**e, "rule_ok": bool(r and r["active"]), "rule_known": bool(r)})
        if t == "note" and e.get("by") == "me" and inp:
            inp["fixed"] = "set as note"
            _correct(st, "set as note", n)
        if t == "reroute" and inp:
            inp["fixed"] = f"rerouted: {e.get('to')}"
            _correct(st, f"rerouted: {e.get('to')}", n)
        if inp and t in DISP and t != "add":
            inp["disp"] = {"type": t, "id": e.get("id"), "session": e.get("session"), "rule": e.get("rule"),
                           "text": e.get("text"), "at": at}
        if t == "pin":
            if inp is not None:
                inp["pinned"] = at
                for cc in cards.values():
                    if (cc.get("source") or {}).get("in") == frm and cc["status"] == "waiting":
                        cc["pinned"] = at
                _correct(st, "pinned: from inbox", n)
            elif c:
                tl = TIERS[tier_of({**c, "pinned": None}, ts(at), cfg["due_soon"])][1] if c.get("source", {}).get("at") else "?"
                c["pinned"] = at
                _correct(st, f"pinned over: {tl}", n)
            continue
        if not c:
            if t == "submit":
                st["submit_issues"].append({"n": n, "id": e.get("id"), "why": "submit for a card that does not exist"})
            continue
        if t == "refresh":
            for k, v in (e.get("patch") or {}).items():
                if k in PATCHABLE:  # Even a line written outside the tool never overwrites tool-written fields
                    c[k] = v
            sd = c.get("say_decision")
            if sd and say_issue(c, sd) is not None:  # A changed hash voids a terminal decision
                if c["status"] == "waiting":  # The tool refreshes only waiting cards; a line inserted outside it does not void a decision that ran
                    _void_accepted(st, c, sd)
                c["say_decision"] = None
            if e.get("context_only"):
                c["context_updated"] = at
            c["notes"].append({"at": at, "text": e.get("text") or "refreshed"})
        elif t == "merge":
            if e.get("also"):
                c["also"].append(e["also"])
            for b in e.get("blocks") or []:
                if b not in c["blocks"]:
                    c["blocks"].append(b)
            c["notes"].append({"at": at, "text": e.get("text") or "merged"})
        elif t == "drop":
            c["status"] = "dropped"
        elif t == "ask":
            c["thread"].append({"from": "me", "text": e.get("text"), "at": at})
            if isinstance(e.get("hashes"), dict) and c["status"] == "waiting":
                # The panel sends the hashes it showed with a question. That question is the record that the card was shown
                c["shown"] = {"n": n, "hashes": e["hashes"], "at": at}
        elif t == "reply":
            c["thread"].append({"from": "hub", "text": e.get("text"), "at": at})
        elif t == "shown":
            c["shown"] = {"n": n, "hashes": e.get("hashes") or {}, "at": at}
        elif t == "say":
            c["thread"].append({"from": "say", "text": e.get("text"), "kind": e.get("kind"), "at": at})
            # Only a sure decision counts. An asked-back line (sure false or missing) is only recorded
            if e.get("kind") == "decision" and e.get("sure") is True:
                taken = c.get("submit") or c.get("say_decision")
                vi = choice_issue(c, e) if taken and c["status"] in WORKING | {"waiting"} else None
                if vi:  # A terminal decision with a bad choice or a stale hash does not touch the decision in progress
                    st["say_issues"].append({"n": n, "id": c["id"], "why": vi})
                elif taken and c["status"] in WORKING | {"waiting"}:
                    if e.get("choice") == taken["choice"]:
                        st["say_issues"].append({"n": n, "id": c["id"], "why": "same decision a second time: run once"})
                    else:  # A terminal decision different from the choice in progress
                        st["say_issues"].append({"n": n, "id": c["id"],
                                                 "why": f"different choice ({e.get('choice')}): {taken['choice']} is already in progress, so the hub asks again"})
                        c["conflict"] = {"n": n, "choice": e.get("choice"), "at": at}
                        if c["status"] == "waiting":
                            _void_accepted(st, c, c.get("say_decision"))
                            c["say_decision"] = None
                else:
                    issue = say_issue(c, e)
                    if issue is None:
                        c["say_decision"] = {"n": n, "choice": e.get("choice"), "hash": e.get("hash"), "at": at}
                        c["conflict"] = None
                        st["accepted"].setdefault(c["id"], []).append(n)
                    else:
                        st["say_issues"].append({"n": n, "id": c["id"], "why": issue})
        elif t == "submit":
            # A submit line records that a person pressed, so it always stays. Only a submit with the current hash on an open waiting card changes the state
            if e.get("note"):  # A note sent with a submit stays in the card thread as the person's words, accepted or not
                c["thread"].append({"from": "me", "text": e.get("note"), "via": "submit", "at": at})
            issue = submit_issue(c, e)
            if issue is None:
                c["status"] = "submitted"
                c["submit"] = {"choice": e.get("choice"), "hash": e.get("hash"), "draft": e.get("draft"), "n": n,
                               "at": at, "sent_at": e.get("sent_at")}
                if e.get("note"):
                    c["submit"]["note"] = e["note"]
                c["submits"].append(n)
                c["pinned"] = None
                c["conflict"] = None
                st["accepted"].setdefault(c["id"], []).append(n)
            else:
                st["submit_issues"].append({"n": n, "id": c["id"], "why": issue})
                if issue.startswith("different choice"):
                    c["conflict"] = {"n": n, "choice": e.get("choice"), "at": at}
                    if c["status"] == "waiting":  # A submit different from the terminal decision: run neither and ask again
                        _void_accepted(st, c, c.get("say_decision"))
                        c["say_decision"] = None
        elif t == "received":
            if c["status"] == "submitted":
                c["status"] = "received"
        elif t in ("running", "handoff"):
            if not (c.get("submit") or c.get("say_decision")):
                st["unauth"].append({"n": n, "id": c["id"], "type": t})
            c["status"] = t
            if t == "handoff":
                c["handoff_at"] = at
        elif t == "result":
            if e.get("outcome", "done") != HALTED and not (c.get("submit") or c.get("say_decision")):
                st["unauth"].append({"n": n, "id": c["id"], "type": t})
            oc = e.get("outcome", "done")
            c["status"] = OUTCOMES.get(oc, "done")
            c["result"] = {"outcome": oc, "text": e.get("text"), "by": e.get("by"), "evidence": e.get("evidence"),
                           "at": at}
            c["reopened"] = None
            if oc == HALTED:
                c["result"]["stop"] = True
                _void_accepted(st, c, c.get("submit"), c.get("say_decision"))
                c["submit"], c["say_decision"], c["conflict"] = None, None, None
                c.pop("shown", None)
        elif t == "mark":
            c["status"] = "done"
            c["result"] = {"outcome": "done", "text": e.get("text"), "by": e.get("by") or "hub (human said)", "at": at}
        elif t == "reopen":
            c["status"] = "waiting"
            c["reopened"] = {"at": at, "why": e.get("why")}
            c["reopen_last"] = at
            c["result"] = None
            c["submit"], c["say_decision"], c["conflict"] = None, None, None
            c.pop("shown", None)
    if st["chain"] and not _CHAIN_WARNED:
        _CHAIN_WARNED.append(True)
        print(f"warning: the log's hash chain is broken at line {st['chain'][0]} ({len(st['chain'])} lines). "
              "A line was edited or inserted outside the tool; run queue check", file=sys.stderr)
    for c in cards.values():
        c["hashes"] = {o.get("key"): option_hash(c, o) for o in c.get("options") or []}
    closed = [c for c in cards.values() if c.get("result") and c["result"].get("outcome") != HALTED]
    for c in cards.values():
        key = (c.get("target") or {}).get("key")
        who = (c.get("source") or {}).get("who")
        hits = []
        for p in closed:
            if p is c:
                continue
            same_t = key and (p.get("target") or {}).get("key") == key
            same_w = who and who != HUB and (p.get("source") or {}).get("who") == who
            if same_t or same_w:
                opt = next((o for o in p.get("options") or [] if o.get("key") == (p.get("submit") or {}).get("choice")), None)
                hits.append({"id": p["id"], "title": p.get("title"), "choice": opt.get("label") if opt else None,
                             "result": p["result"].get("text"), "outcome": p["result"].get("outcome"),
                             "at": p["result"].get("at"), "same": "same target" if same_t else "same requester"})
        hits.sort(key=lambda h: h["at"] or "", reverse=True)
        c["history"] = hits[:3]
    return st


def say_issue(c, e):
    """None if the say decision names a current option key of a waiting card and its hash, else the reason"""
    if c["status"] != "waiting":
        return f"not a waiting card ({c['status']})"
    opt = next((o for o in c.get("options") or [] if o.get("key") == e.get("choice")), None)
    if not opt:
        return f"no such option: {e.get('choice')}"
    if option_hash(c, opt) != e.get("hash"):
        return "hash differs from the current option hash"
    sh = c.get("shown")
    if not sh:  # No record that the person saw the card
        return "no shown record: show the card, record shown, then ask again"
    if sh.get("hashes") != current_hashes(c):
        return "card changed after it was shown: show the changed card (shown) and ask again"
    return None


def current_hashes(c):
    return {o.get("key"): option_hash(c, o) for o in c.get("options") or []}


def choice_issue(c, e):
    """None if the option key and its current hash match. Checked before comparing with the choice in progress"""
    opt = next((o for o in c.get("options") or [] if o.get("key") == e.get("choice")), None)
    if not opt:
        return f"no such option: {e.get('choice')}"
    if option_hash(c, opt) != e.get("hash"):
        return "hash differs from the current option hash: submitted after the card changed"
    return None


def submit_issue(c, e):
    """None for a submit with the current option hash on an open waiting card, else the reason"""
    if c["status"] not in WORKING | {"waiting"}:
        return f"not an open waiting card ({c['status']}): state unchanged"
    issue = choice_issue(c, e)
    if issue:  # A submit with a stale or unknown choice does not touch the decision in progress
        return issue
    taken = c.get("submit") or c.get("say_decision")  # The choice in progress, from a submit or a terminal decision
    if taken and c["status"] in WORKING:
        if e.get("choice") == taken["choice"]:
            return "same submit a second time: run once"
        return f"different choice ({e.get('choice')}): {taken['choice']} is already in progress, so the hub asks again"
    sd = c.get("say_decision")
    if sd and e.get("choice") != sd["choice"]:
        return f"different choice ({e.get('choice')}): {sd['choice']} is already in progress, so the hub asks again"
    if c["status"] != "waiting":
        return f"not an open waiting card ({c['status']}): state unchanged"
    return None  # A panel submit after a terminal decision of the same choice is accepted: it becomes the submit the person pressed


def _correct(st, direction, n):
    st["corrections"].append({"direction": direction, "n": n})
    st["suggest"][direction] = st["suggest"].get(direction, 0) + 1


def suggestions(st):
    return [(d, k) for d, k in st["suggest"].items() if k >= st["repeat"]]


def date_due(c, now):
    """'reopen' or 'hold' when a done card's reopen date or a held card's hold date has passed"""
    if c["status"] == "done":
        for r in c.get("reopen") or []:
            d = r.get("date") if isinstance(r, dict) else None
            if d and ts(d) <= now and (not c.get("reopen_last") or ts(d) > ts(c["reopen_last"])):
                return "reopen"
    if c["status"] == "held":
        u = (c.get("hold") or {}).get("until")
        if u and ts(u) <= now:
            return "hold"
    return None


def owner_names(card, cfg):
    names = {s["session"] for s in cfg["routes"]}
    o = (card.get("owner") or {}).get("name")
    if o:
        names.add(o)
    return {n for n in names if n}


def owner_leak(card, cfg):
    names = owner_names(card, cfg)
    texts = [canon(card.get("payload"))] + [str(o.get("effect") or "") + "\n" + canon(o.get("draft"))
                                            for o in card.get("options") or []]
    def hit(name, text):  # Match on word boundaries: a name inside a longer word (ui in build) does not count
        return re.search(r"(?<![A-Za-z0-9_-])" + re.escape(name) + r"(?![A-Za-z0-9_-])", text) is not None
    return sorted(n for n in names if any(hit(n, t) for t in texts))


def heavy_empty(card):
    ctx = card.get("context") or {}
    return card.get("risk") != INNER and not (ctx.get("checked") or ctx.get("unknown"))


def front_of(st, now, cfg):
    return rank([c for c in st["cards"].values() if c["status"] == "waiting"], now, cfg["due_soon"])


def flow_of(st, front):
    ins = st["inputs"].values()
    cs = st["cards"].values()
    return {"in": len(ins), "reduced": sum(1 for i in ins if i["disp"] and i["disp"]["type"] in REDUCED),
            "front": len(front), "working": sum(1 for c in cs if c["status"] in WORKING),
            "done": sum(1 for c in cs if c["status"] in ("done", "failed")),
            "open": sum(1 for i in ins if not i["disp"])}


def flow_line(f):
    return (f"flow: in {f['in']}, reduced by hub {f['reduced']}, in front {f['front']}, working {f['working']}, "
            f"done {f['done']}, not yet handled {f['open']}")


WAKE_TEXT = 100  # Characters in a wake line summary. Longer text is cut with a mark and the command for the full text


def clip(s, n):
    """Flatten to one line; past n characters, mark the cut and the full length. Read the full text with queue show"""
    s = re.sub(r"[\t\r\n]+", " ", str(s if s is not None else "")).strip()
    return s, (len(s) > n)


def wake_line(e):
    t = e["type"]
    n = e["_n"]
    if t in ("in", "submit"):
        if t == "in":
            i = e.get("in") or {}
            s = f"{i.get('who', '?')}: {i.get('text', '')}"
        else:
            s = f"choice {e.get('choice')} hash {str(e.get('hash'))[:12]}"
            if e.get("note"):
                s += f" note: {e['note']}"
        s, cut = clip(s, WAKE_TEXT)
        if cut:
            s = f"{s[: WAKE_TEXT - 1]}… [cut: {len(s)} chars in all, queue show {n}]"
        return "\t".join([str(n), t, one_line(e.get("id") or "-", 60), s])
    if t == "changed":
        s = f"{e.get('key')} = {e.get('value')}"
    elif t == "pin":
        s = f"in {e['from']}" if isinstance(e.get("from"), int) else "card pinned"
    elif t == "reroute":
        s = f"in {e.get('from')} → {e.get('to')}"
    elif t == "status":
        s = f"{e.get('what')} {e.get('name') or ''} {e.get('text') or ''}"
    elif t == "note" and isinstance(e.get("from"), int):  # An input the person set as a note: carry which in line
        s = f"in {e['from']} {e.get('text') or ''}"
    else:
        s = e.get("text") or ""
    return "\t".join([str(n), t, one_line(e.get("id") or "-", 60), one_line(s)])


def is_wake(e):
    t = e.get("type")
    return (t in WAKE or (t == "note" and e.get("by") == "me")
            or (t == "status" and e.get("what") == WATCH_STOP))


# ── Queue folder ───────────────────────────────────────────────────────────

class Queue:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config(root)
        self.dir = self.cfg["queue_dir"]
        self.events = self.dir / "events.jsonl"
        self.cursor_f = self.dir / "cursor"
        self.listening = self.dir / "listening"
        self.targets = self.dir / "targets.json"
        self.check_links()

    def check_links(self):
        """The queue folder and everything the tool writes or removes in it must not be a symbolic link: a link
        planted in a cloned repository would make writes and removals land outside the folder"""
        no_link(self.dir)
        if not self.dir.exists():
            return
        fixed = [self.dir / n for n in ("cards", "events.jsonl", "cursor", "listening", "targets.json", ".lock", ".listen")]
        for p in [*fixed, *self.dir.glob("*.tmp"), *self.dir.glob(".watch-*.out")]:
            no_link(p)
        cd = self.dir / "cards"
        if cd.is_dir():
            for p in cd.iterdir():
                no_link(p)

    def check_writable(self, st):
        """Writes need a log that reads cleanly and a queue folder that git does not track"""
        if st["line_issues"]:
            raise Refuse(f"the log has a line that is not a JSON object (line {st['line_issues'][0]}), so writes are "
                         "refused. Run queue check")
        if st["chain"]:
            raise Refuse(f"the log's hash chain is broken at line {st['chain'][0]}, so writes are refused. Run queue check")
        if self.tracked():
            raise Refuse(f"git tracks files in the queue folder {self.dir}, so writes are refused. Do not commit the "
                         "queue folder: remove it from the index (git rm -r --cached) and ignore it")

    def tracked(self):
        try:
            r = subprocess.run(["git", "-C", str(self.root), "ls-files", "--", str(self.dir)], capture_output=True,
                               text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return r.returncode == 0 and r.stdout.strip() != ""

    def raw(self):
        if not self.events.exists():
            return []
        return [l for l in self.events.read_text(encoding="utf-8").split("\n") if l]

    def state(self):
        return build(self.raw(), self.cfg)

    def cursor(self):
        try:
            return int(self.cursor_f.read_text().strip() or 0)
        except (FileNotFoundError, ValueError):
            return 0

    @contextlib.contextmanager
    def locked(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        no_link(self.dir)
        fd = os.open(self.dir / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def transact(self, make):
        """Under the lock, build the current state and append the events make(st, next line number) returns. Rewrites the copies"""
        with self.locked():
            lines = self.raw()
            st = build(lines, self.cfg)
            self.check_writable(st)
            evs = make(st, len(lines) + 1) or []
            out = []
            if evs:
                prev = lines[-1] if lines else None
                new = []
                for ev in evs:
                    rec = {"type": ev["type"], "at": now_iso()}
                    rec.update({k: v for k, v in ev.items() if k not in ("type", "at", "prev", "_n")})
                    rec["prev"] = sha(prev) if prev is not None else None
                    prev = dumps_line(rec)
                    new.append(prev)
                try:  # Before appending, compute the new state and the read outputs (order, inbox). If that breaks, write nothing
                    st = build(lines + new, self.cfg)
                    now = now_dt().timestamp()
                    front_of(st, now, self.cfg)
                    inbox_of(st)
                    for c in st["cards"].values():
                        date_due(c, now)
                except (ValueError, TypeError, KeyError, AttributeError) as e:
                    raise Refuse(f"writing this line would break the state ({type(e).__name__}: {e})")
                with open(self.events, "a", encoding="utf-8") as f:
                    for line in new:
                        f.write(line + "\n")
                        lines.append(line)
                        out.append(len(lines))
            self.write_copies(st)
            return out, st

    # Copies: cards/<id>.json. Only the tool writes them. The Orca panel reads cards not in front of the person here
    def card_text(self, c):
        return json.dumps(c, ensure_ascii=False, sort_keys=True, indent=1) + "\n"

    def write_copies(self, st):
        cd = self.dir / "cards"
        cd.mkdir(parents=True, exist_ok=True)
        real = cd.resolve()
        keep = set()
        for cid, c in st["cards"].items():
            p = cd / f"{cid}.json"
            if not (isinstance(cid, str) and ID_RE.fullmatch(cid)) or p.resolve().parent != real:
                continue  # build already refuses such ids; never write outside cards/
            keep.add(p.name)
            txt = self.card_text(c)
            if not p.exists() or p.read_text(encoding="utf-8") != txt:
                _atomic(p, txt)
        for p in cd.glob("*.json"):
            if p.name not in keep and not p.is_symlink() and p.is_file() and p.resolve().parent == real:
                p.unlink()


def inbox_of(st):
    """The "show me the inbox" list: per input, how it was handled, why, and what the person changed"""
    inbox = []
    for i in sorted(st["inputs"].values(), key=lambda x: x["n"]):
        d = i["disp"] or {}
        inbox.append({"n": i["n"], "at": i["at"], "via": i.get("via"), "who": i.get("who"),
                      "where": i.get("where"), "text": i.get("text"),
                      "disp": DISP.get(d.get("type")) if d else None, "type": d.get("type"),
                      "card": d.get("id"), "session": d.get("session"), "rule": d.get("rule"),
                      "reason": d.get("text"), "pinned": bool(i["pinned"]), "fixed": i["fixed"]})
    return inbox


def no_link(p):
    if os.path.islink(p):
        raise Usage(f"{p} is a symbolic link. The queue folder and the files in it must not be links")


def _atomic(p, txt):
    tmp = p.with_name(p.name + ".tmp")
    no_link(p)
    no_link(tmp)
    tmp.write_text(txt, encoding="utf-8")
    os.replace(tmp, p)


def read_json_file(path):
    try:
        o = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Usage(f"no such file: {path}")
    except json.JSONDecodeError as e:
        raise Usage(f"JSON error {path}: {e}")
    if not isinstance(o, dict):
        raise Usage(f"not a JSON object: {path}")
    return o


# ── Write commands ─────────────────────────────────────────────────────────

def do_in(q, body):
    """One input line. The same src only once. Returns (line number, newly written)"""
    body = normalize_event({"type": "in", "in": dict(body)})["in"]
    if not body.get("via"):
        raise Refuse("in has no via")
    if body.get("at") is not None:
        try:
            parse_iso(body["at"])
        except ValueError:
            raise Refuse(f"in.at has the wrong form: {body['at']}")
    found = []

    def make(st, nxt):
        if body.get("src") and body["src"] in st["src"]:
            found.append(st["src"][body["src"]])
            return []
        return [{"type": "in", "in": body}]

    out, _ = q.transact(make)
    return (out[0], True) if out else (found[0], False)


def iso_ok(v):
    try:
        parse_iso(v)
        return True
    except (ValueError, TypeError):
        return False


def check_card(card, st, cfg, now, self_id=None, check_due=True):
    """Field checks shared by queue add and refresh. Raises the refusal reason"""
    if card.get("kind") not in KINDS:
        raise Refuse(f"kind not in the list: {card.get('kind')}")
    if card.get("risk") not in RISKS:
        raise Refuse(f"risk not in the list: {card.get('risk')}")
    opts = card.get("options")
    if not isinstance(opts, list) or not opts or any(not isinstance(o, dict) or not o.get("key") for o in opts):
        raise Refuse("options empty or an option without key")
    if len({o["key"] for o in opts}) != len(opts):
        raise Refuse("option keys repeat")
    key = (card.get("target") or {}).get("key")
    if key:
        for c in st["cards"].values():
            # Merge only into waiting cards. A submitted or held card has a settled approval scope, so a new request is a new card
            if c["id"] != self_id and c["status"] == "waiting" and (c.get("target") or {}).get("key") == key:
                raise Refuse(f"a waiting card has the same target ({c['id']}): merge into it")
    leak = owner_leak(card, cfg)
    if leak:
        raise Refuse(f"owner session name in an option effect or the payload: {', '.join(leak)}")
    if not risk_ok(card):
        raise Refuse(f"risk lighter than the kind default: {card['kind']} is {base_risk(card['kind'])}")
    for r in card.get("reopen") or []:
        if not isinstance(r, dict) or ("date" in r and not iso_ok(r["date"])):
            raise Refuse(f"reopen date has the wrong form (ISO 8601): {r}")
    h = card.get("hold")
    if h is not None and (not isinstance(h, dict) or ("until" in h and not iso_ok(h["until"]))):
        raise Refuse(f"hold.until has the wrong form (ISO 8601): {h}")
    w = card.get("waiting")
    if w is not None and (not isinstance(w, dict) or not w.get("who")):
        raise Refuse("waiting has no who")
    d = card.get("due")
    if d and check_due:
        try:
            if ts(d.get("at")) <= now:
                raise Refuse(f"due already passed: {d.get('at')}")
        except (ValueError, TypeError):
            raise Refuse(f"due.at has the wrong form: {d.get('at')}")
    if heavy_empty(card):
        raise Refuse("heavy card with both context.checked and context.unknown empty")
    if (card.get("source") or {}).get("via") != HUMAN_VIA and not (card.get("context") or {}).get("quote"):
        raise Refuse("no context.quote (source excerpt). Only a card from a human message may leave it empty")


def explain_issue(card, fields=("why_person", "options")):
    """None if the card says why a person decides and why the recommendation is recommended, else the reason.
    Both are outside the hashes, like the evidence. fields limits the check to what a refresh patch touches"""
    if "why_person" in fields:
        v = card.get("why_person")
        if not (isinstance(v, str) and v.strip()):
            raise Refuse("no why_person: say in one line why a person decides this and the hub cannot")
    if "options" in fields:
        for o in card.get("options") or []:
            if o.get("recommended") is True and not (isinstance(o.get("why"), str) and o["why"].strip()):
                raise Refuse(f"recommended option {o.get('key')} has no why: say in one line why it is recommended")


def stamp_checked(ctx, old_ctx, at):
    old = {x.get("fact"): x.get("at") for x in ((old_ctx or {}).get("checked") or []) if isinstance(x, dict)}
    for x in (ctx or {}).get("checked") or []:
        if isinstance(x, dict):
            x["at"] = old.get(x.get("fact")) or at


def do_add(q, card):
    card = normalize_card(copy.deepcopy(card))
    if not isinstance(card.get("id"), str) or not ID_RE.fullmatch(card["id"]):
        raise Refuse(f"id has the wrong form: {card.get('id')!r}")

    def make(st, nxt):
        if card["id"] in st["cards"]:
            raise Refuse(f"card already exists: {card['id']}")
        src = card.get("source") or {}
        if not (src.get("who") and src.get("where") and src.get("in") is not None):
            raise Refuse("source missing: source.who, source.where and source.in are all required")
        if src["in"] not in st["inputs"]:
            raise Refuse(f"source.in is not an in line: {src['in']}")
        now = now_dt()
        check_card(card, st, q.cfg, now.timestamp())
        explain_issue(card)
        c = copy.deepcopy(card)
        c["source"]["at"] = st["inputs"][src["in"]]["at"]
        if c.get("waiting"):
            wi = c["waiting"].get("in", src["in"])
            if wi not in st["inputs"]:
                raise Refuse(f"waiting.in is not an in line: {wi}")
            c["waiting"]["since"] = st["inputs"][wi]["at"]
        for k in ("history", "hashes", "status"):
            c.pop(k, None)
        stamp_checked(c.get("context"), None, now.replace(microsecond=0).isoformat())
        return [{"type": "add", "id": c["id"], "card": c}]

    out, st = q.transact(make)
    return out[0], st["cards"][card["id"]]["hashes"]


def do_event(q, kind, cid, body):
    if kind in TOOL_ONLY:
        raise Refuse(f"only the tool writes {kind} (not through queue event)")
    if kind in DEDICATED:
        raise Refuse(f"{kind} is written by its own command (queue {'add' if kind == 'add' else 'in'} or a watch)")
    if kind not in TYPES:
        raise Refuse(f"unknown event type: {kind}")
    body = normalize_event({**copy.deepcopy(body), "type": kind})
    for k in ("type", "at", "prev", "id"):
        body.pop(k, None)
    msgs = []

    def make(st, nxt):
        c = st["cards"].get(cid) if cid not in (None, "-") else None
        if cid not in (None, "-") and not c:
            raise Refuse(f"no such card: {cid}")
        if kind in CARD_TYPES and not c:
            raise Refuse(f"{kind} needs a card id")
        if kind in FROM_TYPES or (kind in ("drop", "pin") and not c):
            frm = body.get("from")
            if frm not in st["inputs"]:
                raise Refuse(f"{kind} from is not an in line: {frm}")
        if kind == "kept" or (kind == "promise" and "of" in body):
            of = body.get("of")
            if not isinstance(of, int) or isinstance(of, bool) or of not in {e["_n"] for e in st["promises"]}:
                raise Refuse(f"{kind} of is not a promise line: {of!r}")
            if of in st["promise_closed"]:
                raise Refuse(f"promise line {of} is already closed (line {st['promise_closed'][of]})")
        if kind == "result" and body.get("outcome", "done") not in OUTCOMES:
            raise Refuse(f"outcome not in the list: {body.get('outcome')}")
        if c and kind in TRANSITIONS:
            allowed = TRANSITIONS[kind]
            if kind == "result" and body.get("outcome", "done") == HALTED:
                allowed = allowed | {"submitted", "received"}
            decided = c["status"] == "waiting" and c.get("say_decision")
            if c["status"] not in allowed and not (kind in ("running", "handoff") and decided):
                if kind == "merge":
                    raise Refuse(f"merge only into a waiting card ({c['status']}). A request for the same target after a submit gets a new card")
                raise Refuse(f"{kind} not allowed on a card in this state ({c['status']}). See the transition table in card.md")
        if kind == "ask" and "hashes" in body and not (
                isinstance(body["hashes"], dict) and all(isinstance(v, str) for v in body["hashes"].values())):
            raise Refuse("ask hashes must be the {option key: hash} the screen showed")
        if kind == "shown":
            cur = current_hashes(c)
            if "hashes" in body and body["hashes"] != cur:
                raise Refuse("shown hashes differ from the current hashes: the card changed. Read queue next again and show that card")
            body["hashes"] = cur
        if kind in ("auto", "forward"):
            r = st["rules"].get(body.get("rule"))
            if not r:
                raise Refuse(f"no rule for {kind}: {body.get('rule')}. Without a rule, make a card")
            if not r["active"]:
                raise Refuse(f"rule retired: {body['rule']}")
            if kind == "auto":
                k = body.get("kind")
                if not k:
                    raise Refuse("auto has no kind. Give the kind of the item")
                if k != r.get("kind"):
                    raise Refuse(f"rule kind ({r.get('kind')}) differs from the item kind ({k})")
                ik = st["inputs"][body["from"]].get("kind")
                if ik and ik != k:
                    raise Refuse(f"in line kind ({ik}) differs from the item kind ({k})")
                if body.get("risk", INNER) != INNER or base_risk(k) != INNER:
                    raise Refuse("handling by rule is only for internal-risk items")
        if kind == "forward":
            ri, sess = body.get("route"), body.get("session")
            r = st["rules"][body["rule"]]
            if r.get("kind") != FORWARD_KIND:  # Blocks forwarding to a session under a rule of another kind
                raise Refuse(f"forward only under a forward rule: {body['rule']} is {r.get('kind')}")
            if r.get("route") is not None and r["route"] != ri:
                raise Refuse(f"routes line differs from the rule route ({r['route']}): {ri}")
            if body.get("risk", INNER) != INNER:
                raise Refuse("forwarding by rule is only for internal-risk items")
            routes = q.cfg["routes"]
            if not isinstance(ri, int) or not (0 <= ri < len(routes)):
                raise Refuse(f"no routes line for forward: {ri}")
            if routes[ri]["session"] != sess:
                raise Refuse(f"routes[{ri}] session is {routes[ri]['session']}, not {sess}")
        if kind == "refresh":
            patch = body.get("patch")
            if not isinstance(patch, dict) or not patch:
                raise Refuse("refresh has no patch")
            bad = set(patch) - PATCHABLE
            if bad:
                raise Refuse(f"fields refresh cannot change: {', '.join(sorted(bad))}")
            if c["status"] != "waiting":
                raise Refuse(f"only waiting cards can be refreshed ({c['status']}). A card the person approved does not change")
            if isinstance(patch.get("waiting"), dict) and not patch["waiting"].get("since"):
                wi = patch["waiting"].get("in", (c.get("source") or {}).get("in"))
                old = (c.get("waiting") or {}).get("since")
                if wi in st["inputs"]:
                    patch["waiting"]["since"] = st["inputs"][wi]["at"]
                elif old:
                    patch["waiting"]["since"] = old
                else:
                    raise Refuse(f"waiting.in is not an in line: {wi}")
            nc = {**c, **copy.deepcopy(patch)}
            check_card(nc, st, q.cfg, now_dt().timestamp(), self_id=cid, check_due="due" in patch)
            explain_issue(nc, fields=[f for f in ("why_person", "options") if f in patch])
            if "context" in patch:
                stamp_checked(patch["context"], c.get("context"), now_iso())
            body["context_only"] = set(patch) == {"context"}
        ev = {"type": kind, **body}
        if cid not in (None, "-"):
            ev["id"] = cid
        if kind == "ask" and body.get("by") in ("orca-panel", "pane"):  # A question the person sent from a screen is also marked received
            return [ev, {"type": "received", "of": nxt, **({"id": cid} if cid not in (None, "-") else {})}]
        return [ev]

    out, st = q.transact(make)
    if kind in ("reroute", "pin") or (kind == "note" and body.get("by") == "me"):
        msgs += suggestion_msgs(st)
    if kind == "say" and body.get("kind") == "decision":  # Tell the hub right away whether it counted as a decision
        c = st["cards"].get(cid) if cid not in (None, "-") else None
        if body.get("sure") is not True:
            msgs.append("warning\tnot counted as a decision\tnot sure (sure is not true). Recorded as an asked-back line")
        elif not c:
            msgs.append("warning\tnot counted as a decision\tno card id")
        elif (c.get("say_decision") or {}).get("n") != out[0]:
            why = next((x["why"] for x in st["say_issues"] if x["n"] == out[0]), "unknown reason")
            msgs.append(f"warning\tnot counted as a decision\t{why}")
    return out[0], st, msgs


def suggestion_msgs(st):
    return [f"suggest\trule-change\t{d}\trepeated {k} times. The hub raises a rule-change card asking whether to change the routes table or a rule"
            for d, k in suggestions(st)]


def do_pin(q, target):
    if re.fullmatch(r"\d+", target):
        return do_event(q, "pin", "-", {"from": int(target)})
    st = q.state()
    c = st["cards"].get(target)
    if not c:
        raise Refuse(f"no such card: {target}")
    if c["status"] != "waiting":
        raise Refuse(f"not a card in front of the person: {c['status']}")
    return do_event(q, "pin", target, {})


def do_submit(q, cid, choice, hash_, draft=None, by="pane", note=None):
    """Record a submit the person pressed, through received (two lines: submit and received).
    The hub model never calls this. Only the pressing side (the Orca panel worker) does"""
    if by not in ("pane", "orca-panel"):
        raise Refuse(f"not a place that may record a submit: {by}")

    def make(st, nxt):
        c = st["cards"].get(cid)
        if not c:
            raise Refuse(f"no such card: {cid}")
        if choice not in (c.get("hashes") or {}):
            raise Refuse(f"no such option: {choice}")
        ev = {"type": "submit", "id": cid, "choice": choice, "hash": hash_, "by": by, "sent_at": now_iso()}
        if draft:
            ev["draft"] = draft
        if note and note.strip():  # A note sent with the submit
            ev["note"] = note.strip()
        return [ev, {"type": "received", "of": nxt, "id": cid}]
    out, st = q.transact(make)
    return out, st


def do_ack(q, n):
    with q.locked():
        q.check_writable(q.state())
        total = len(q.raw())
        if n < 0 or n > total:
            raise Refuse(f"line number out of range: {n} (log has {total} lines)")
        if n > q.cursor():
            _atomic(q.cursor_f, f"{n}\n")


def do_rule_add(q, cid):
    def make(st, nxt):
        c = st["cards"].get(cid)
        if not c:
            raise Refuse(f"no such card: {cid}")
        if c.get("kind") != RULE_KIND:
            raise Refuse(f"not a delegation card (rule-change): {c.get('kind')}")
        if c["status"] == "dropped":
            raise Refuse("a dropped delegation card does not become a rule")
        # A rule comes only from a submit that changed the card state (accepted). Submits after close and second submits do not count
        if not c.get("submit"):
            raise Refuse("no accepted submit: only a submit accepted with the current hash on the delegation card becomes a rule")
        sub = {**c["submit"], "_n": c["submit"]["n"]}
        made = [r["rule_id"] for r in st["rules"].values() if r.get("card") == cid]
        if made:
            raise Refuse(f"this delegation card already made a rule ({made[0]}). One rule per delegation card")
        if c["hashes"].get(sub.get("choice")) != sub.get("hash"):
            raise Refuse("submit hash differs from the current option hash")
        rule = (c.get("payload") or {}).get("rule")
        if not isinstance(rule, dict) or not rule.get("kind"):
            raise Refuse("delegation card has no payload.rule.kind")
        if not rule.get("option"):
            raise Refuse("delegation card has no payload.rule.option (the option key that sets the rule)")
        if sub.get("choice") != rule["option"]:
            raise Refuse(f"submitted option ({sub.get('choice')}) is not the option that sets the rule ({rule['option']})")
        if any(r.get("submit") == sub["_n"] for r in st["rules"].values()):
            raise Refuse(f"this submit line ({sub['_n']}) already made a rule")
        if rule["kind"] not in KINDS:
            raise Refuse(f"rule kind not in the list: {rule['kind']}")
        if base_risk(rule["kind"]) != INNER:
            raise Refuse(f"a kind whose default risk is not internal ({rule['kind']}, {base_risk(rule['kind'])}) cannot become a rule")
        return [{"type": "rule", "id": cid, "rule_id": f"r{nxt}", "rule": rule, "submit": sub["_n"]}]

    out, _ = q.transact(make)
    return f"r{out[0]}"


def do_rule_off(q, rid):
    def make(st, nxt):
        r = st["rules"].get(rid)
        if not r:
            raise Refuse(f"no such rule: {rid}")
        if not r["active"]:
            raise Refuse(f"rule already retired: {rid}")
        return [{"type": "unrule", "id": r["card"], "rule_id": rid}]

    q.transact(make)


# ── Check ──────────────────────────────────────────────────────────────────

def do_check(q, notes=None):
    notes = [] if notes is None else notes
    st = q.state()
    cfg = q.cfg
    now = now_dt().timestamp()
    probs = []
    add = lambda k, t, d: probs.append((k, str(t), d))
    for n in st["chain"]:
        add("chain", n, "previous line hash (prev) does not match. A line edited or inserted outside the tool")
    for n in st["line_issues"]:
        add("line", n, "not a JSON object. A line written outside the tool; skipped when reading")
    for x in st["id_issues"]:
        add("id", x["n"], f"add line with a bad or repeated card id, not read as a card: {one_line(repr(x['id']), 60)}")
    cd = q.dir / "cards"
    for cid, c in st["cards"].items():
        src = c.get("source") or {}
        if not (src.get("who") and src.get("where") and src.get("at")):
            add("source", cid, "missing one of source.who, where, at")
        p = cd / f"{cid}.json"
        if not p.exists() or p.read_text(encoding="utf-8") != q.card_text(c):
            add("copy", cid, "the cards copy differs from the card rebuilt from events")
        dd = date_due(c, now)
        if dd:
            add("reopen", cid, "reopen date passed" if dd == "reopen" else "hold date passed")
        leak = owner_leak(c, cfg)
        if leak:
            add("owner-name", cid, f"owner session name in an option effect or the payload: {', '.join(leak)}")
        if c["status"] == "running":
            add("running", cid, "running without a result. Check the target value again and record a result or halt back to waiting")
        if c["status"] in OPEN and heavy_empty(c):
            add("evidence", cid, "heavy card with both checked and unknown empty")
    if cd.exists():
        for p in cd.glob("*.json"):
            if p.stem not in st["cards"]:
                add("copy", p.stem, "copy of a card that is not in the events")
    ledger = cfg["ledger"].get("open_items")
    if not ledger:  # Without a ledger setting, promises are not compared. One note line
        if st["promises"]:
            notes.append(("ledger", "-", f"no ledger.open_items in settings, so {len(st['promises'])} promises were not compared with a ledger"))
    else:
        lp = (q.root / ledger)
        text = lp.read_text(encoding="utf-8") if lp.is_file() else ""
        for e in st["promises"]:
            if e["_n"] in st["promise_closed"]:
                continue
            line = (e.get("ledger") or "").strip()
            if not line or line not in text:
                add("promise", e["_n"], f"promise missing from the open items ledger: {one_line(e.get('text'), 60)}")
    for rid, r in st["rules"].items():
        sub = st["events"][r["submit"] - 1] if isinstance(r.get("submit"), int) and 0 < r["submit"] <= len(st["events"]) else None
        if not sub or sub.get("type") != "submit" or sub.get("id") != r["card"]:
            add("rule-submit", rid, "rule without a delegation card submit line")
        if base_risk(r.get("kind")) != INNER:
            add("rule-kind", rid, f"rule for a kind whose default risk is not internal: {r.get('kind')}")
    for x in st["submit_issues"]:
        add("submit", x["id"] or "-", f"{x['why'].split(':')[0]}: line {x['n']}. {x['why']}")
    for x in st["say_issues"]:
        # A refused terminal decision is settled once a later decision on the same card was accepted (the hub showed
        # the card again and asked again, as it should). The line stays in the log as history
        if any(m > x["n"] for m in st["accepted"].get(x["id"], [])):
            continue
        add("decision", x["id"], f"say not counted as a decision: line {x['n']}. {x['why']}")
    for x in st["unauth"]:
        add("no-submit", x["id"], f"{x['type']} written without a submit or say decision: line {x['n']}")
    for e in st["autos"]:
        r = st["rules"].get(e.get("rule")) or {}
        if not e.get("kind"):
            add("auto", e["_n"], "handled by rule without a kind")
        elif r and e["kind"] != r.get("kind"):
            add("auto", e["_n"], f"handled an item of a kind other than the rule kind ({r.get('kind')})")
        if e.get("risk", INNER) != INNER or base_risk(e.get("kind")) != INNER:
            add("auto", e["_n"], "handled an item whose risk is not internal by rule")
        if not e["rule_ok"]:
            add("auto", e["_n"], "handled by a retired rule" if e["rule_known"] else "handled by a rule that does not exist")
    routes = cfg["routes"]
    for e in st["forwards"]:
        ri = e.get("route")
        if not e.get("rule") or not e["rule_known"]:
            add("forward", e["_n"], "forward without a rule id")
        elif not e["rule_ok"]:
            add("forward-rule", e["_n"], "forward under a retired rule")
        else:
            r = st["rules"].get(e.get("rule")) or {}
            if r.get("kind") != FORWARD_KIND:
                add("forward-rule", e["_n"], f"forward under a rule that is not a forward rule ({r.get('kind')})")
            elif r.get("route") is not None and r["route"] != ri:
                add("forward-rule", e["_n"], f"forward on a line other than the rule route ({r['route']})")
            if e.get("risk", INNER) != INNER:
                add("forward-rule", e["_n"], "forwarded an item whose risk is not internal by rule")
        if not isinstance(ri, int) or not (0 <= ri < len(routes)) or routes[ri]["session"] != e.get("session"):
            add("forward", e["_n"], "forward without a routes line")
    return probs


# ── Wait ───────────────────────────────────────────────────────────────────

def pending(q, st):
    cur = q.cursor()
    for e in st["events"][cur:]:
        if is_wake(e):
            return wake_line(e)
    now = now_dt().timestamp()
    for cid in sorted(st["cards"]):
        dd = date_due(st["cards"][cid], now)
        if dd:
            return "\t".join(["-", "due", cid, dd])
    return None


def targets_of(st):
    cs = st["cards"].values()
    return {
        "open": [{"id": c["id"], "key": c["target"]["key"], "observed": c["target"].get("observed")}
                 for c in cs if c["status"] in OPEN and (c.get("target") or {}).get("key")],
        "reopen": [{"id": c["id"], "reopen": c.get("reopen") or [], "hold": c.get("hold")}
                   for c in cs if c["status"] in ("done", "held") and (c.get("reopen") or c.get("hold"))],
        "notes": [{"in": i["n"], "where": i.get("where")} for i in st["inputs"].values()
                  if i["disp"] and i["disp"]["type"] == "note" and i.get("where")],
    }


def _stop(p):
    if p and p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(timeout=2)
        except (ProcessLookupError, subprocess.TimeoutExpired, PermissionError):
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


def last_listen(q):
    """The last listening or stopped-listening status in the log, or None"""
    for raw in reversed(q.raw()):
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if e.get("type") == "status" and legacy("what", e.get("what")) in (LISTEN_ON, LISTEN_OFF):
            return legacy("what", e["what"])
    return None


# ── Watch trust ────────────────────────────────────────────────────────────
# Watch commands come from the project's settings file, which a cloned repository can bring along. They run only
# after a person records trust with `trust-watch`. The record lives outside the repository, per project path, as
# the SHA-256 of the watch commands and their env names; changing either needs trust again.

def trust_store():
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "decision-queue" / "trusted-watch.json"


def watch_digest(watches):
    return sha(canon([{k: w[k] for k in ("name", "cmd", "env", "every", "timeout")} for w in watches]))


def _trust_data():
    try:
        data = json.loads(trust_store().read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def watch_trusted(q):
    if not q.cfg["watch"]:
        return True
    rec = _trust_data().get(str(q.root))
    return isinstance(rec, dict) and rec.get("sha256") == watch_digest(q.cfg["watch"])


def watch_listing(q):
    return [f"  [{w['name']}] {w['cmd']}" + (f"  (env: {', '.join(w['env'])})" if w["env"] else "")
            for w in q.cfg["watch"]]


def do_trust_watch(q):
    """A person runs this in their own terminal, reads the commands and types yes. Records their hash for this
    project outside the repository. Without a terminal (an agent's shell) it refuses"""
    if not q.cfg["watch"]:
        raise Refuse("no [[watch]] commands in the settings")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise Refuse("trust-watch needs a person: run it in your own terminal")
    print(f"watch commands in {q.root / CONF_REL}:")
    for line in watch_listing(q):
        print(line)
    try:
        answer = input("They will run as you with sh -c. Type yes to trust them: ")
    except EOFError:
        answer = ""
    if answer.strip() != "yes":
        raise Refuse("not trusted")
    data = _trust_data()
    data[str(q.root)] = {"sha256": watch_digest(q.cfg["watch"]), "at": now_iso()}
    f = trust_store()
    f.parent.mkdir(parents=True, exist_ok=True)
    _atomic(f, json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    return []


def watch_env(w, targets):
    env = {k: os.environ[k] for k in (*WATCH_BASE_ENV, *w["env"]) if k in os.environ}
    env["QUEUE_TARGETS"] = str(targets)
    return env


def do_wait(q, tick=1.0, max_s=None):
    q.dir.mkdir(parents=True, exist_ok=True)
    lf = os.open(q.dir / ".listen", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    try:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lf)
        print("refused: another wait is listening to this queue", file=sys.stderr)
        return 3
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    first = pending(q, q.state())
    if first:
        print(first, flush=True)
        os.close(lf)
        return 0
    q.listening.write_text(now_iso() + "\n")  # Write the marker first so the panel sees the queue as listening
    # The listening state is logged only when it changes. A wait that hands over a line does not log stopped-listening,
    # so the wait the hub starts again after handling finds listening already last and writes nothing
    q.transact(lambda st, n: [] if last_listen(q) == LISTEN_ON else [{"type": "status", "what": LISTEN_ON}])
    trusted = watch_trusted(q)
    if not trusted:
        print("\n".join(["watch commands in the settings are new or changed and not trusted, so they did not run:",
                         *watch_listing(q),
                         "a person approves them by running trust-watch for this project in their own terminal"]),
              file=sys.stderr, flush=True)
    watches = {w["name"]: {"w": w, "p": None, "next": 0.0, "start": 0.0, "out": None}
               for w in (q.cfg["watch"] if trusted else [])}
    start = time.monotonic()
    line = None
    delivered = False
    try:
        while True:
            q.listening.write_text(now_iso() + "\n")
            st = q.state()
            line = pending(q, st)
            if line:
                delivered = True
                break
            busy = False
            mono = time.monotonic()
            for name, s in watches.items():
                w = s["w"]
                if s["p"] is None and mono >= s["next"]:
                    _atomic(q.targets, json.dumps(targets_of(st), ensure_ascii=False, indent=1) + "\n")
                    s["out"] = q.dir / f".watch-{re.sub(r'[^A-Za-z0-9_-]', '_', name)}.out"
                    no_link(s["out"])
                    s["p"] = subprocess.Popen(["sh", "-c", w["cmd"]], stdout=open(s["out"], "w"),
                                              stderr=subprocess.DEVNULL, start_new_session=True,
                                              env=watch_env(w, q.targets),
                                              cwd=str(q.root))
                    s["start"], s["next"] = mono, mono + w["every"]
                elif s["p"] is not None:
                    rc = s["p"].poll()
                    over = rc is None and mono - s["start"] > w["timeout"]
                    if rc is None and not over:
                        continue
                    if over:
                        _stop(s["p"])
                    s["p"] = None
                    busy = True
                    q.transact(lambda st, nxt, name=name, s=s, rc=rc, over=over: watch_events(st, name, s["out"], rc, over))
            if max_s is not None and time.monotonic() - start >= max_s:
                line = "\t".join(["-", "timeout", "-", f"{max_s:g}s"])
                delivered = False
                break
            if not busy:
                time.sleep(tick)
    finally:
        for s in watches.values():
            _stop(s["p"])
        try:
            q.listening.unlink()
        except FileNotFoundError:
            pass
        if not delivered:  # Ended without a line to hand over (time up, signal, error): listening stopped
            q.transact(lambda st, n: [{"type": "status", "what": LISTEN_OFF}])
        os.close(lf)
    print(line, flush=True)
    return 0


def watch_events(st, name, out, rc, over):
    stopped = st["watch"].get(name) == WATCH_STOP
    if over or rc != 0:
        if stopped:
            return []
        why = "timed out" if over else f"exit code {rc}"
        return [{"type": "status", "what": WATCH_STOP, "name": name, "text": why}]
    evs = [] if not stopped else [{"type": "status", "what": WATCH_BACK, "name": name}]
    seen, last = set(st["src"]), dict(st["changed"])
    keys = {}
    for c in st["cards"].values():  # Fill lowest priority first so higher ones overwrite: reopen key < open card < waiting card
        if c["status"] in ("done", "held", "failed"):
            for r in (c.get("reopen") or []) + [c.get("hold") or {}]:
                if isinstance(r, dict) and r.get("key"):
                    keys[r["key"]] = c["id"]
    for want in (OPEN - {"waiting"}, {"waiting"}):
        for c in st["cards"].values():
            if c["status"] in want and (c.get("target") or {}).get("key"):
                keys[c["target"]["key"]] = c["id"]
    for raw in out.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            o = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(o, dict):
            continue
        if o.get("type") == "new" and o.get("id") is not None:
            src = f"{name}:{o['id']}"
            if src in seen:
                continue
            seen.add(src)
            body = {k: v for k, v in o.items() if k not in ("type", "id")}
            if "at" in body and not iso_ok(body["at"]):
                body["at_raw"] = body.pop("at")  # If the source time cannot be read, the record time is used
            body.update({"via": "watch", "src": src})
            evs.append({"type": "in", "in": body})
        elif o.get("type") == "changed" and o.get("key") is not None:
            if last.get(o["key"], object()) == o.get("value"):
                continue
            last[o["key"]] = o.get("value")
            ev = {"type": "changed", "key": o["key"], "value": o.get("value"), "watch": name}
            if keys.get(o["key"]):
                ev["id"] = keys[o["key"]]
            evs.append(ev)
    return evs


# ── Read outputs ───────────────────────────────────────────────────────────

def order_rows(q):
    st = q.state()
    now = now_dt().timestamp()
    front = front_of(st, now, q.cfg)
    return st, front, pressure(front, now), flow_of(st, front)


def print_order(q, as_json):
    st, front, p, f = order_rows(q)
    if as_json:
        print(json.dumps({"pressure": p, "flow": f, "front": front,
                          "suggest": [{"direction": d, "count": k} for d, k in suggestions(st)]},
                         ensure_ascii=False, indent=1))
        return
    print(pressure_line(p))
    print(flow_line(f))
    for c in front:
        w = c["weight"]
        print("\t".join([str(c["rank"]), c["tierLabel"], c["id"], c["reason"],
                         "light" if w["light"] else f"heavy ({w['why']})"]))
    for line in suggestion_msgs(st):
        print(line)


def print_inbox(q, as_json):
    rows = inbox_of(q.state())
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return
    for i in rows:
        how = i["fixed"] or i["disp"] or "not handled"
        print("\t".join([str(i["n"]), (i["at"] or "")[:16], i.get("via") or "", i.get("who") or "", how,
                         i.get("session") or i.get("card") or "", one_line(i.get("reason") or "", 80),
                         one_line(i.get("text") or "", 100)]))


def print_next(q, as_json):
    st, front, p, f = order_rows(q)
    if not front:
        print(json.dumps({"card": None, "pressure": p}, ensure_ascii=False) if as_json else pressure_line(p))
        return
    c = front[0]
    if as_json:
        print(json.dumps({"card": c, "pressure": p}, ensure_ascii=False, indent=1))
        return
    print(pressure_line(p))
    print("\t".join([c["id"], c["tierLabel"], c["reason"]]))
    print(f"title: {c.get('title', '')}")
    print(f"why: {c['why']}")
    for k, h in c["hashes"].items():
        print("\t".join(["hash", k, h]))


# ── self-test ──────────────────────────────────────────────────────────────

def self_test(keep=None):
    """Regression tests. Builds projects in a temp folder and calls the real CLI as a subprocess, so argument
    wiring is covered. The clock is injected with DQ_NOW. Watch commands are fakes. One `ok <name>` line per case"""
    import shutil
    import tempfile
    import threading

    me = Path(__file__).resolve()
    print(f"python {sys.version.split()[0]}", flush=True)
    results = []
    td = Path(tempfile.mkdtemp(prefix="dq-selftest-"))
    NOW = "2026-12-03T10:34:00+09:00"
    T = lambda hm: f"2026-12-03T{hm}:00+09:00"

    def ok(name, cond, detail=None):
        results.append((name, bool(cond)))
        print(f"ok {name}" if cond else f"FAIL {name}" + (f"  {detail}" if detail is not None else ""), flush=True)

    def case(name):
        def deco(fn):
            try:
                r = fn()
                cond, detail = r if isinstance(r, tuple) else (r, None)
                ok(name, cond, detail)
            except Exception as e:  # An exception in one case fails that case
                ok(name, False, f"{type(e).__name__}: {e}")
            return fn
        return deco

    counter = [0]

    def proj(toml=""):
        counter[0] += 1
        p = td / f"p{counter[0]}"
        (p / ".agent").mkdir(parents=True)
        (p / ".agent" / "decision-queue.toml").write_text(toml, encoding="utf-8")
        return p

    def run(p, *args, now=NOW, env=None, cwd=None, timeout=60):
        e = {**os.environ, "DQ_NOW": now, "XDG_CONFIG_HOME": str(td / "xdg"), **(env or {})}
        cmd = [sys.executable, str(me)] + (["--project", str(p)] if p is not None else []) + list(args)
        return subprocess.run(cmd, capture_output=True, text=True, env=e, cwd=cwd, timeout=timeout)

    def jf(p, obj):
        counter[0] += 1
        f = p / f"body-{counter[0]}.json"
        f.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return str(f)

    def qin(p, now=NOW, **kw):
        body = {"via": "watch", "who": "customer", "where": "chat://c1/t1", "text": "please check", **kw}
        r = run(p, "in", jf(p, body), now=now)
        assert r.returncode == 0, r.stderr
        return int(r.stdout.split()[0])

    def card(cid, n, **kw):
        c = {"id": cid, "kind": "choice", "risk": "internal", "title": f"decide {cid}",
             "why_person": "the customer asked the person by name",
             "source": {"who": "customer", "where": "chat://c1/t1", "in": n, "via": "watch"},
             "context": {"quote": {"text": "please check", "link": "chat://c1/t1"}},
             "options": [{"key": "a", "label": "Yes", "effect": "go ahead as is", "recommended": True,
                          "why": "the value was checked and nothing else depends on it"},
                         {"key": "b", "label": "No", "effect": "stop"}],
             "target": {"key": f"t:{cid}", "value": "value", "observed": "o1"}}
        c.update(kw)
        return c

    def add(p, c, now=NOW):
        return run(p, "add", jf(p, c), now=now)

    def ev(p, kind, cid="-", body=None, now=NOW):
        args = ["event", kind, cid] + ([jf(p, body)] if body is not None else [])
        return run(p, *args, now=now)

    def qd(p):
        return p / ".decision-queue"

    def lines(p):
        f = qd(p) / "events.jsonl"
        return [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    def raw_append(p, e, at=NOW):
        """Append with the chain intact, as the tool would (to make tool-only lines and deliberately odd lines)"""
        f = qd(p) / "events.jsonl"
        ls = [l for l in f.read_text(encoding="utf-8").splitlines() if l] if f.exists() else []
        rec = {"type": e["type"], "at": at, **{k: v for k, v in e.items() if k != "type"},
               "prev": sha(ls[-1]) if ls else None}
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(dumps_line(rec) + "\n")
        return len(ls) + 1

    def copy_of(p, cid):
        return json.loads((qd(p) / "cards" / f"{cid}.json").read_text(encoding="utf-8"))

    def inbox(p):
        r = run(p, "inbox", "--json")
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    def order_json(p):
        r = run(p, "order", "--json")
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    def checks(p, now=NOW):
        r = run(p, "check", now=now)
        return r, [l.split("\t") for l in r.stdout.splitlines() if l.startswith("problem\t")]

    def submit_raw(p, cid, choice="a", hash_=None):
        h = hash_ or copy_of(p, cid)["hashes"][choice]
        n = raw_append(p, {"type": "submit", "id": cid, "choice": choice, "hash": h, "by": "orca-panel"})
        raw_append(p, {"type": "received", "id": cid, "of": n})
        return n

    def tty_trust(p, answer="yes"):
        """Run trust-watch on a pseudo terminal, as a person in their own terminal would, typing answer"""
        import pty
        import select
        mfd, sfd = pty.openpty()
        e = {**os.environ, "DQ_NOW": NOW, "XDG_CONFIG_HOME": str(td / "xdg")}
        pr = subprocess.Popen([sys.executable, str(me), "--project", str(p), "trust-watch"], stdin=sfd, stdout=sfd,
                              stderr=sfd, env=e)
        os.close(sfd)
        out, sent, t0 = b"", False, time.monotonic()
        while time.monotonic() - t0 < 20:
            r, _, _ = select.select([mfd], [], [], 0.1)
            if r:
                try:
                    chunk = os.read(mfd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            if not sent and b"yes" in out:
                os.write(mfd, (answer + "\n").encode())
                sent = True
            if pr.poll() is not None and not r:
                break
        pr.wait(timeout=10)
        os.close(mfd)
        return pr.returncode, out.decode("utf-8", "replace")

    # ── Log basics ──
    @case("event-clock-and-chain")
    def _():
        p = proj()
        qin(p)
        r = ev(p, "say", "-", {"text": "direction", "kind": "direction", "at": "1999-01-01T00:00:00+09:00"},
               now="2026-12-03T11:00:00+09:00")
        es = lines(p)
        raw = (qd(p) / "events.jsonl").read_text(encoding="utf-8").splitlines()
        chain = es[0]["prev"] is None and es[1]["prev"] == sha(raw[0])
        return (r.returncode == 0 and es[0]["at"] == NOW and es[1]["at"] == "2026-12-03T11:00:00+09:00" and chain,
                [e["at"] for e in es])

    @case("event-rejects-tool-only")
    def _():
        p = proj()
        qin(p)
        rcs = {k: ev(p, k, "-", {}) for k in ("submit", "received", "status", "rule", "unrule")}
        good = all(r.returncode == 1 and "refused" in r.stderr for r in rcs.values())
        return good and len(lines(p)) == 1, {k: r.returncode for k, r in rcs.items()}

    @case("in-records-entry")
    def _():
        p = proj()
        r = run(p, "in", jf(p, {"via": "session-mail", "who": "search owner", "where": "mail:m-1",
                                "at": T("09:42"), "text": "review request", "src": "mail:m-1"}))
        r2 = run(p, "in", jf(p, {"via": "session-mail", "who": "search owner", "where": "mail:m-1", "text": "again",
                                 "src": "mail:m-1"}))
        es = lines(p)
        e = es[0]
        return (r.stdout.strip() == "1" and r2.returncode == 0 and len(es) == 1 and e["type"] == "in"
                and e["in"]["at"] == T("09:42") and e["in"]["via"] == "session-mail" and e["at"] == NOW), r.stdout

    @case("ack-moves-cursor")
    def _():
        p = proj()
        qin(p)
        qin(p)
        a = run(p, "ack", "2")
        b = run(p, "ack", "1")
        c = run(p, "ack", "9")
        cur = (qd(p) / "cursor").read_text().strip()
        return a.returncode == 0 and b.returncode == 0 and c.returncode == 1 and cur == "2", cur

    @case("lock-concurrent-writes")
    def _():
        p = proj()
        errs = []

        def worker(k):
            for i in range(12):
                r = run(p, "in", jf(p, {"via": "watch", "who": f"w{k}", "where": "x", "text": str(i)}))
                if r.returncode:
                    errs.append(r.stderr)
        th = [threading.Thread(target=worker, args=(k,)) for k in range(3)]
        for t in th:
            t.start()
        for t in th:
            t.join()
        r, probs = checks(p)
        return not errs and len(lines(p)) == 36 and not [x for x in probs if x[1] == "chain"], (errs[:1], probs[:3])

    @case("lock-released-on-kill")
    def _():
        p = proj()
        qin(p)
        lockf = qd(p) / ".lock"
        holder = subprocess.Popen([sys.executable, "-c",
                                   "import fcntl,os,sys,time\nfd=os.open(sys.argv[1],os.O_RDWR|os.O_CREAT)\n"
                                   "fcntl.flock(fd,fcntl.LOCK_EX)\nprint('held',flush=True)\ntime.sleep(60)",
                                   str(lockf)], stdout=subprocess.PIPE, text=True)
        holder.stdout.readline()
        holder.kill()
        holder.wait()
        r = run(p, "in", jf(p, {"via": "watch", "text": "later"}), timeout=10)
        run(p, "ack", "2")
        w = subprocess.Popen([sys.executable, str(me), "--project", str(p), "wait", "--tick", "0.05", "--max", "20"],
                             env={**os.environ, "DQ_NOW": NOW}, stdout=subprocess.PIPE, text=True)
        for _ in range(100):
            if (qd(p) / "listening").exists():
                break
            time.sleep(0.05)
        w.kill()
        w.wait()
        r2 = run(p, "wait", "--tick", "0.05", "--max", "0.3", timeout=10)
        return r.returncode == 0 and r2.returncode == 0 and "\ttimeout\t" in r2.stdout, (r.stderr, r2.stdout, r2.returncode)

    @case("config-reads-project")
    def _():
        p = proj('queue_dir = "work/.decision-queue"\n')
        sub = p / "a" / "b"
        sub.mkdir(parents=True)
        r = run(None, "in", jf(p, {"via": "watch", "text": "x"}), cwd=str(sub))
        bad = proj('queue_dir = "work/queue"\n')
        rb = run(bad, "in", jf(bad, {"via": "watch", "text": "x"}))
        none = td / "noroot"
        none.mkdir()
        rn = run(None, "order", cwd=str(none))
        return (r.returncode == 0 and (p / "work" / ".decision-queue" / "events.jsonl").exists()
                and rb.returncode == 2 and rn.returncode == 2), (r.stderr, rb.returncode, rn.returncode)

    @case("config-toml-read")
    def _():
        p = proj('[order]\ndue_soon = "30m"\nrepeat = 2\n[[routes]]\nmatch = { channel = "support", keyword = "search" }\n'
                 'session = "search"\nscope = "search bugs"\n[[watch]]\nname = "m"\ncmd = "true"\nevery = "0.5s"\n'
                 'timeout = "2s"\n[notify]\npush_cmd = "echo"\n[ledger]\nopen_items = "open.md"\n')
        cfg = load_config(p)
        bad = proj("queue_dir = \n")
        rb = run(bad, "order")
        good = (sys.version_info >= (3, 11) and cfg["due_soon"] == 1800 and cfg["repeat"] == 2
                and cfg["routes"][0]["session"] == "search" and cfg["routes"][0]["match"]["keyword"] == "search"
                and cfg["watch"][0]["every"] == 0.5 and cfg["notify"]["push_cmd"] == "echo")
        return good and rb.returncode == 2, (cfg["due_soon"], rb.returncode)

    # ── Adding cards and checks ──
    def refused(r, word):
        return r.returncode == 1 and "refused" in r.stderr and word in r.stderr

    @case("add-rejects-no-source")
    def _():
        p = proj()
        n = qin(p)
        c = card("c1", n)
        del c["source"]["who"]
        r1 = add(p, c)
        r2 = add(p, card("c2", n, source={"who": "customer", "where": "x", "in": 99, "via": "watch"}))
        return refused(r1, "source") and refused(r2, "in line") and len(lines(p)) == 1, (r1.stderr, r2.stderr)

    @case("add-rejects-open-target-key")
    def _():
        p = proj()
        n = qin(p)
        a = add(p, card("c1", n, target={"key": "repo#7", "value": "PR 7"}))
        b = add(p, card("c2", n, target={"key": "repo#7", "value": "PR 7"}))
        return a.returncode == 0 and refused(b, "merge into"), b.stderr

    @case("add-rejects-owner-name")
    def _():
        p = proj('[[routes]]\nmatch = { keyword = "deploy" }\nsession = "deploy-main"\n')
        n = qin(p)
        c1 = card("c1", n, owner={"name": "search-2"})
        c1["options"][0]["effect"] = "the hub passes it to the search-2 session"
        c2 = card("c2", n, payload={"text": "sent to deploy-main"})
        c3 = card("c3", n, owner={"name": "search-2"})
        c3["options"][1]["draft"] = "search-2 will do it"
        return all(refused(add(p, c), "owner session name") for c in (c1, c2, c3))

    @case("add-rejects-lighter-risk")
    def _():
        p = proj()
        n = qin(p)
        ctx = {"quote": {"text": "q"}, "checked": [{"fact": "f", "how": "h"}]}
        r1 = add(p, card("c1", n, kind="post", risk="internal", context=ctx))
        r2 = add(p, card("c2", n, kind="merge", risk="external", context=ctx))
        r3 = add(p, card("c3", n, kind="choice", risk="irreversible", context=ctx))
        return refused(r1, "lighter than") and refused(r2, "lighter than") and r3.returncode == 0, r3.stderr

    @case("add-rejects-past-due")
    def _():
        p = proj()
        n = qin(p)
        r1 = add(p, card("c1", n, due={"at": T("10:00"), "what": "deploy", "from": "deploy at 10"}))
        r2 = add(p, card("c2", n, due={"at": "tomorrow noon", "what": "deploy"}))
        r3 = add(p, card("c3", n, due={"at": T("12:00"), "what": "deploy", "from": "deploy at 12"}))
        return refused(r1, "passed") and refused(r2, "form") and r3.returncode == 0

    @case("add-rejects-heavy-without-evidence")
    def _():
        p = proj()
        n = qin(p)
        r1 = add(p, card("c1", n, kind="delete", risk="irreversible"))
        r2 = add(p, card("c2", n, kind="delete", risk="irreversible",
                         context={"quote": {"text": "q"}, "unknown": ["could not see the end of the list: no access"]}))
        return refused(r1, "context.checked") and r2.returncode == 0, r2.stderr

    @case("add-rejects-no-quote")
    def _():
        p = proj()
        n = qin(p)
        r1 = add(p, card("c1", n, context={}))
        r2 = add(p, card("c2", n, context={},
                         source={"who": "me", "where": "terminal", "in": n, "via": "human"}))
        return refused(r1, "quote") and r2.returncode == 0, r2.stderr

    @case("add-copies-source-time")
    def _():
        p = proj()
        n = qin(p, at=T("09:42"))
        c = card("c1", n, waiting={"who": "customer", "since": T("10:30")})
        c["source"]["at"] = T("10:31")
        r = add(p, c)
        cp = copy_of(p, "c1")
        return r.returncode == 0 and cp["source"]["at"] == T("09:42") and cp["waiting"]["since"] == T("09:42"), cp["source"]

    @case("add-stamps-checked-at")
    def _():
        p = proj()
        n = qin(p)
        r = add(p, card("c1", n, context={"quote": {"text": "q"},
                                          "checked": [{"fact": "CI passed", "how": "gh run list", "at": "yesterday"}]}))
        cp = copy_of(p, "c1")
        return r.returncode == 0 and cp["context"]["checked"][0]["at"] == NOW, cp["context"]

    @case("add-attaches-history")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("old", n, target={"key": "repo#7", "value": "PR 7"}))
        submit_raw(p, "old")
        ev(p, "running", "old", {"text": "run"})
        ev(p, "result", "old", {"outcome": "done", "text": "merged", "by": "hub"})
        add(p, card("other", n, target={"key": "repo#9", "value": "PR 9"}))
        ev(p, "mark", "other", {"text": "answered"})
        add(p, card("new", n, target={"key": "repo#7", "value": "PR 7"}))
        h = copy_of(p, "new")["history"]
        same = {x["id"]: x["same"] for x in h}
        return same.get("old") == "same target" and same.get("other") == "same requester" and h[0]["result"], h

    def hc(**kw):
        c = card("h", 1, **kw)
        return option_hash(c, c["options"][0])

    @case("hash-covers-chosen-option")
    def _():
        base = card("h", 1)
        h0 = option_hash(base, base["options"][0])
        diffs = []
        for k, v in (("key", "z"), ("label", "sure"), ("draft", "new draft")):
            c = copy.deepcopy(base)
            c["options"][0][k] = v
            diffs.append(option_hash(c, c["options"][0]) != h0)
        other = copy.deepcopy(base)
        other["options"][1]["label"] = "changed"
        for k, v in (("title", "another title"), ("payload", {"text": "text"}), ("risk", "external")):
            diffs.append(hc(**{k: v}) != h0)
        return all(diffs) and option_hash(other, other["options"][0]) == h0, diffs

    @case("hash-ignores-context")
    def _():
        h0 = hc()
        same = [hc(why_now="the customer is waiting") == h0, hc(context={"checked": [{"fact": "x"}]}) == h0,
                hc(history=[{"id": "z"}]) == h0, hc(blocks=["search"]) == h0]
        return all(same), same

    @case("hash-changes-on-effect")
    def _():
        c = card("h", 1)
        h0 = option_hash(c, c["options"][0])
        c["options"][0]["effect"] = "go ahead and notify"
        t = card("h", 1, target={"key": "t:h", "value": "value", "observed": "o2"})
        return option_hash(c, c["options"][0]) != h0 and option_hash(t, t["options"][0]) != h0

    @case("refresh-context-keeps-hash")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n, context={"quote": {"text": "q"}, "checked": [{"fact": "A", "how": "h"}]}))
        h0 = copy_of(p, "c1")["hashes"]
        r = ev(p, "refresh", "c1", {"patch": {"context": {"quote": {"text": "q"}, "checked": [
            {"fact": "A", "how": "h"}, {"fact": "B", "how": "h2"}]}}, "text": "evidence added"},
               now="2026-12-03T10:40:00+09:00")
        cp = copy_of(p, "c1")
        last = lines(p)[-1]
        opts = cp["options"]
        opts[0]["effect"] = "something else"
        r2 = ev(p, "refresh", "c1", {"patch": {"options": opts}, "text": "options changed"})
        cp2 = copy_of(p, "c1")
        at = {x["fact"]: x["at"] for x in cp["context"]["checked"]}
        return (r.returncode == 0 and cp["hashes"] == h0 and last["context_only"] is True and cp["context_updated"]
                and at == {"A": NOW, "B": "2026-12-03T10:40:00+09:00"} and r2.returncode == 0
                and cp2["hashes"]["a"] != h0["a"] and cp2["context_updated"]), (at, r.stderr)

    @case("state-rebuilt-from-events")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        add(p, card("c2", n))
        submit_raw(p, "c1")
        ev(p, "running", "c1", {"text": "checks match, running"})
        ev(p, "result", "c1", {"outcome": "done", "text": "finished", "by": "hub"})
        ev(p, "drop", "c2", {"text": "no longer matters"})
        shutil.rmtree(qd(p) / "cards")
        qin(p)
        a, b = copy_of(p, "c1"), copy_of(p, "c2")
        st = Queue(p).state()
        return (a["status"] == "done" and a["submit"]["choice"] == "a" and b["status"] == "dropped"
                and st["cards"]["c1"]["result"]["text"] == "finished"), (a["status"], b["status"])

    @case("order-inbox-no-view-file")
    def _():
        # Reads go through order --json and inbox. No page view file is written
        p = proj()
        n = qin(p)
        add(p, card("c1", n, waiting={"who": "customer"}))
        o = order_json(p)
        f = o["front"][0]
        rows = inbox(p)
        tsv = run(p, "inbox").stdout.splitlines()
        return (f["id"] == "c1" and f["hashes"]["a"] == copy_of(p, "c1")["hashes"]["a"] and f["reason"]
                and o["pressure"]["decisions"] == 1 and len(rows) == 1 and rows[0]["disp"] == "new card"
                and len(tsv) == 1 and tsv[0].startswith(f"{n}\t") and "\tnew card\tc1\t" in tsv[0]
                and not (qd(p) / "page").exists()), (tsv, sorted(o))

    @case("check-chain-break")
    def _():
        p = proj()
        qin(p)
        qin(p)
        qin(p)
        f = qd(p) / "events.jsonl"
        ls = f.read_text(encoding="utf-8").splitlines()
        ls[1] = ls[1].replace("please check", "edited text")
        f.write_text("\n".join(ls) + "\n", encoding="utf-8")
        r, probs = checks(p)
        return r.returncode == 1 and ["problem", "chain", "3"] == probs[0][:3], probs

    @case("check-copy-mismatch")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        cf = qd(p) / "cards" / "c1.json"
        o = json.loads(cf.read_text(encoding="utf-8"))
        o["title"] = "edited by hand"
        cf.write_text(json.dumps(o), encoding="utf-8")
        r0, p0 = checks(p)
        return r0.returncode == 1 and any(x[1] == "copy" and x[2] == "c1" for x in p0), p0

    @case("check-reopen-due")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n, reopen=[{"date": T("11:00")}]))
        ev(p, "mark", "c1", {"text": "no answer needed"})
        _, before = checks(p)
        r, after = checks(p, now=T("11:30"))
        return (not any(x[1] == "reopen" for x in before) and any(x[1] == "reopen" and x[2] == "c1" for x in after)), after

    @case("check-promise-not-in-ledger")
    def _():
        p = proj('[ledger]\nopen_items = "open.md"\n')
        (p / "open.md").write_text("- turn the decision queue into a skill (expires 12-15)\n", encoding="utf-8")
        a = ev(p, "promise", "-", {"text": "I will turn it into a skill", "ledger": "turn the decision queue into a skill (expires 12-15)"})
        b = ev(p, "promise", "-", {"text": "I will look again tomorrow", "ledger": "look again tomorrow"})
        r, probs = checks(p)
        pr = [x for x in probs if x[1] == "promise"]
        return a.returncode == 0 and b.returncode == 0 and len(pr) == 1 and pr[0][2] == "2", probs

    @case("promise-of-replaces-earlier-line")
    def _():
        # A promise written without its ledger line is corrected by a later promise that names it with of.
        # The append-only log keeps the first line, so check must compare only the replacement
        p = proj('[ledger]\nopen_items = "open.md"\n')
        (p / "open.md").write_text("- delete the old snapshot on 12-15\n", encoding="utf-8")
        a = ev(p, "promise", "-", {"text": "I will raise a delete card on 12-15"})
        b = ev(p, "promise", "-", {"text": "I will raise a delete card on 12-15", "ledger": "delete the old snapshot on 12-15", "of": 1})
        r, probs = checks(p)
        return a.returncode == 0 and b.returncode == 0 and not [x for x in probs if x[1] == "promise"], (b.stderr, probs)

    @case("promise-kept-closes-it")
    def _():
        # A kept promise leaves the ledger. kept closes the promise line, so check stops comparing it
        p = proj('[ledger]\nopen_items = "open.md"\n')
        (p / "open.md").write_text("- look again tomorrow\n", encoding="utf-8")
        ev(p, "promise", "-", {"text": "I will look again tomorrow", "ledger": "look again tomorrow"})
        (p / "open.md").write_text("", encoding="utf-8")
        _, before = checks(p)
        k = ev(p, "kept", "-", {"of": 1, "text": "looked again; nothing changed"})
        _, after = checks(p)
        return (any(x[1] == "promise" for x in before) and k.returncode == 0
                and not [x for x in after if x[1] == "promise"]), (k.stderr, after)

    @case("promise-of-must-name-an-open-promise")
    def _():
        p = proj('[ledger]\nopen_items = "open.md"\n')
        n = qin(p)
        ev(p, "promise", "-", {"text": "I will look again", "ledger": "look again"})
        bad_in = ev(p, "kept", "-", {"of": n})  # an in line, not a promise
        bad_none = ev(p, "kept", "-", {})
        bad_far = ev(p, "promise", "-", {"text": "x", "ledger": "x", "of": 99})
        okk = ev(p, "kept", "-", {"of": 2})
        twice = ev(p, "kept", "-", {"of": 2})
        replaced_closed = ev(p, "promise", "-", {"text": "y", "ledger": "y", "of": 2})
        rcs = [x.returncode for x in (bad_in, bad_none, bad_far, okk, twice, replaced_closed)]
        return rcs == [1, 1, 1, 0, 1, 1], rcs

    @case("add-needs-why-person")
    def _():
        p = proj()
        n = qin(p)
        c = card("w1", n)
        del c["why_person"]
        r1 = add(p, c)
        r2 = add(p, card("w1", n, why_person="  "))
        r3 = add(p, card("w1", n))
        return (r1.returncode == 1 and "why_person" in r1.stdout + r1.stderr and r2.returncode == 1
                and r3.returncode == 0), (r1.stdout, r1.stderr, r3.stderr)

    @case("add-needs-why-on-the-recommended-option")
    def _():
        p = proj()
        n = qin(p)
        no_why = card("w2", n, options=[{"key": "a", "label": "Yes", "effect": "go", "recommended": True},
                                        {"key": "b", "label": "No", "effect": "stop"}])
        r1 = add(p, no_why)
        no_rec = card("w2", n, options=[{"key": "a", "label": "Yes", "effect": "go"},
                                        {"key": "b", "label": "No", "effect": "stop"}])
        r2 = add(p, no_rec)
        return (r1.returncode == 1 and "why" in r1.stdout + r1.stderr and r2.returncode == 0), (r1.stdout, r2.stderr)

    @case("say-not-counted-clears-after-a-later-accepted-decision")
    def _():
        # A terminal decision refused for a missing shown record stays in the log. Once the hub showed the card and a
        # later decision on the same card counted, the refused line is history, not a problem left to fix
        p = proj()
        n = qin(p)
        add(p, card("s1", n))
        h = copy_of(p, "s1")["hashes"]["a"]
        early = ev(p, "say", "s1", {"kind": "decision", "sure": True, "choice": "a", "hash": h, "text": "a"})
        _, before = checks(p)
        ev(p, "shown", "s1", {"hashes": copy_of(p, "s1")["hashes"]})
        ev(p, "say", "s1", {"kind": "decision", "sure": True, "choice": "a", "hash": h, "text": "a"})
        _, after = checks(p)
        # A refused line on a card with no later accepted decision still shows
        n2 = qin(p)
        add(p, card("s2", n2))
        ev(p, "say", "s2", {"kind": "decision", "sure": True, "choice": "a", "hash": copy_of(p, "s2")["hashes"]["a"], "text": "a"})
        _, other = checks(p)
        dec = lambda probs, cid: [x for x in probs if x[1] == "decision" and x[2] == cid]
        return (early.returncode == 0 and dec(before, "s1") and not dec(after, "s1") and dec(other, "s2")), (before, after, other)

    @case("say-not-counted-shows-again-when-the-later-decision-is-voided")
    def _():
        # The later decision hides the refused line only while it stands. A refresh that changes the hashes voids it,
        # and the card has no valid decision again
        p = proj()
        n = qin(p)
        add(p, card("s3", n))
        h = copy_of(p, "s3")["hashes"]["a"]
        ev(p, "say", "s3", {"kind": "decision", "sure": True, "choice": "a", "hash": h, "text": "a"})
        ev(p, "shown", "s3", {"hashes": copy_of(p, "s3")["hashes"]})
        ev(p, "say", "s3", {"kind": "decision", "sure": True, "choice": "a", "hash": h, "text": "a"})
        _, mid = checks(p)
        r = ev(p, "refresh", "s3", {"patch": {"options": [{"key": "a", "label": "Yes", "effect": "go now", "recommended": True, "why": "checked"},
                                                         {"key": "b", "label": "No", "effect": "stop"}]}, "text": "effect changed"})
        _, after = checks(p)
        dec = lambda probs: [x for x in probs if x[1] == "decision" and x[2] == "s3"]
        return r.returncode == 0 and not dec(mid) and dec(after), (r.stderr, mid, after)

    @case("refresh-older-card-without-why-fields")
    def _():
        # Cards added before 0.5.0 have neither field. A context-only refresh still works; rewriting the options
        # must bring the recommended option's why, and why_person cannot be patched to empty
        p = proj()
        n = qin(p)
        old = card("w3", n)
        del old["why_person"]
        old["options"] = [{"key": "a", "label": "Yes", "effect": "go", "recommended": True},
                          {"key": "b", "label": "No", "effect": "stop"}]
        old["source"]["at"] = NOW
        raw_append(p, {"type": "add", "id": "w3", "card": old})
        ctx = ev(p, "refresh", "w3", {"patch": {"context": {"quote": {"text": "please check", "link": "chat://c1/t1"},
                                                              "checked": [{"fact": "f", "how": "h"}]}}, "text": "evidence"})
        opts_bad = ev(p, "refresh", "w3", {"patch": {"options": [{"key": "a", "label": "Yes", "effect": "go now", "recommended": True}]}, "text": "x"})
        empty = ev(p, "refresh", "w3", {"patch": {"why_person": ""}, "text": "x"})
        opts_ok = ev(p, "refresh", "w3", {"patch": {"options": [{"key": "a", "label": "Yes", "effect": "go now", "recommended": True, "why": "checked"}]}, "text": "x"})
        rcs = [x.returncode for x in (ctx, opts_bad, empty, opts_ok)]
        return rcs == [0, 1, 1, 0], (rcs, opts_ok.stderr, opts_ok.stdout)

    @case("check-rule-without-submit")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("d1", n, kind="rule-change", payload={"rule": {"kind": "forward", "when": "search bugs"}}))
        raw_append(p, {"type": "rule", "id": "d1", "rule_id": "r9", "rule": {"kind": "forward"}, "submit": 1})
        r, probs = checks(p)
        return any(x[1] == "rule-submit" and x[2] == "r9" for x in probs), probs

    @case("check-rule-non-inner-kind")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("d1", n, kind="rule-change", payload={"rule": {"kind": "post", "when": "announcements"}}))
        s = submit_raw(p, "d1")
        raw_append(p, {"type": "rule", "id": "d1", "rule_id": "r9", "rule": {"kind": "post"}, "submit": s})
        r, probs = checks(p)
        return (any(x[1] == "rule-kind" for x in probs) and not any(x[1] == "rule-submit" for x in probs)), probs

    @case("check-auto-non-inner")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("d1", n, kind="rule-change", payload={"rule": {"kind": "forward", "when": "search bugs"}}))
        submit_raw(p, "d1")
        rid = run(p, "rule", "add", "d1").stdout.strip()
        m = qin(p)
        bad = ev(p, "auto", "-", {"from": m, "rule": rid, "kind": "post", "risk": "external", "text": "x"})
        raw_append(p, {"type": "auto", "from": m, "rule": rid, "kind": "post", "risk": "external", "text": "x"})
        r, probs = checks(p)
        return bad.returncode == 1 and any(x[1] == "auto" for x in probs), (bad.stderr, probs)

    @case("check-running-without-result")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        submit_raw(p, "c1")
        ev(p, "running", "c1", {"text": "run"})
        r, probs = checks(p)
        ev(p, "result", "c1", {"outcome": "done", "text": "finished", "by": "hub"})
        r2, probs2 = checks(p)
        return (any(x[1] == "running" for x in probs) and not any(x[1] == "running" for x in probs2)), probs

    def raw_card(p, c):
        c = {**c}
        c["source"] = {**c["source"], "at": NOW}
        raw_append(p, {"type": "add", "id": c["id"], "card": c})

    @case("check-owner-name-in-text")
    def _():
        p = proj()
        n = qin(p)
        c = card("c1", n, owner={"name": "search-2"})
        c["options"][0]["effect"] = "the search-2 session fixes it"
        raw_card(p, c)
        r, probs = checks(p)
        return any(x[1] == "owner-name" and x[2] == "c1" for x in probs), probs

    @case("check-heavy-without-evidence")
    def _():
        p = proj()
        n = qin(p)
        raw_card(p, card("c1", n, kind="post", risk="external"))
        r, probs = checks(p)
        return any(x[1] == "evidence" and x[2] == "c1" for x in probs), probs

    # ── Ordering ──
    now0 = ts(T("10:34"))

    def oc(cid, **kw):
        return {"id": cid, "kind": "choice", "risk": "internal", "options": [{"key": "a", "recommended": True}],
                "source": {"at": T("10:00")}, **kw}

    ids = lambda xs: [c["id"] for c in xs]

    @case("order-tier-sequence")
    def _():
        cs = [oc("rest"), oc("reopened", reopened={"at": T("10:30"), "why": "new post in the source"}),
              oc("blocked", blocks=["search-owner"]), oc("person", waiting={"who": "customer", "since": T("09:42")}),
              oc("due", due={"at": T("12:00"), "what": "deploy"}), oc("pinned", pinned=T("10:33"))]
        return ids(rank(cs, now0)) == ["pinned", "due", "person", "blocked", "reopened", "rest"]

    @case("order-due-window-moves")
    def _():
        cs = [oc("person", waiting={"who": "customer", "since": T("10:20")}), oc("deploy", due={"at": T("15:00"), "what": "deploy"})]
        return ids(rank(cs, now0)) == ["person", "deploy"] and ids(rank(cs, ts(T("13:01")))) == ["deploy", "person"]

    @case("order-within-tier")
    def _():
        a = rank([oc("d2", due={"at": T("12:00"), "what": "deploy"}), oc("d1", due={"at": T("11:00"), "what": "meeting"})], now0)
        b = rank([oc("p2", waiting={"who": "ann", "since": T("10:10")}), oc("p1", waiting={"who": "bob", "since": T("09:50")})], now0)
        c = rank([oc("b1", blocks=["s1"]), oc("b2", blocks=["s1", "s2"])], now0)
        return ids(a) == ["d1", "d2"] and ids(b) == ["p1", "p2"] and ids(c) == ["b2", "b1"]

    @case("order-deterministic")
    def _():
        cs = [oc("x"), oc("y"), oc("z", source={"at": T("09:00")})]
        one, two = ids(rank(cs, now0)), ids(rank(list(reversed(cs)), now0))
        return one == two == ["z", "x", "y"], one

    @case("order-reason-every-card")
    def _():
        cs = [oc("a"), oc("b", blocks=["s1", "s2"]), oc("c", due={"at": T("12:00"), "what": "deploy"}, blocks=["s1"])]
        r = rank(cs, now0)
        c = next(x for x in r if x["id"] == "c")
        return (all(x["reason"] and x["why"] for x in r) and c["reason"] == "1h 26m to deploy at 12:00"
                and "s1 is blocked waiting for this decision" in c["why"]), c["reason"]

    @case("order-light-boundary")
    def _():
        return (weight(oc("a"))["light"] and not weight(oc("b", risk="external"))["light"]
                and not weight(oc("c", risk="irreversible"))["light"]
                and not weight(oc("d", kind="rule-change"))["light"]
                and not weight(oc("e", options=[{"key": "a"}]))["light"])

    @case("order-pressure-line")
    def _():
        r = rank([oc("a", blocks=["s1", "s2"]), oc("b", blocks=["s2", "s3"]),
                  oc("c", waiting={"who": "customer", "since": T("09:42")}), oc("d", waiting={"who": "sales", "since": T("10:30")})], now0)
        p = pressure(r, now0)
        return (p["decisions"] == 4 and sorted(p["sessions"]) == ["s1", "s2", "s3"]
                and [(x["who"], x["min"]) for x in p["people"]] == [("customer", 52), ("sales", 4)]
                and pressure_line(p) == "pressure: 4 decisions only a human can make, 3 sessions blocked, 2 people waiting (longest 52m)"), p

    @case("order-josa")
    def _():
        r = rank([oc("a", waiting={"who": "customer", "since": T("10:00")}), oc("b", waiting={"who": "designer", "since": T("10:10")})], now0)
        return r[0]["reason"] == "customer waiting 34m" and r[1]["reason"] == "designer waiting 24m", [x["reason"] for x in r]

    @case("order-past-due")
    def _():
        r = rank([oc("late", due={"at": T("10:14"), "what": "customer call"}), oc("p", waiting={"who": "customer", "since": T("09:00")})], now0)
        return (ids(r) == ["late", "p"] and r[0]["reason"] == "customer call due 10:14 passed 20m ago"
                and "The 10:14 customer call deadline passed 20m ago" in r[0]["why"]), r[0]["reason"]

    @case("order-kind-default-risk")
    def _():
        return (not risk_ok({"kind": "post", "risk": "internal"}) and not risk_ok({"kind": "merge", "risk": "external"})
                and risk_ok({"kind": "delete", "risk": "irreversible"}) and risk_ok({"kind": "choice", "risk": "irreversible"}))

    @case("order-just-passed")
    def _():
        r = rank([oc("late", due={"at": "2026-12-03T10:33:30+09:00", "what": "customer call"})], now0)
        return r[0]["reason"] == "customer call due 10:33 passed just now", r[0]["reason"]

    @case("order-long-duration")
    def _():
        return dur(3325) == "2d 7h" and dur(1440) == "1d" and dur(86) == "1h 26m"

    @case("order-just-started-wait")
    def _():
        r = rank([oc("a", waiting={"who": "sales lead", "since": "2026-12-03T10:33:40+09:00"})], now0)
        return r[0]["reason"] == "sales lead waiting" and "sales lead started waiting for an answer just now" in r[0]["why"], r[0]["reason"]

    @case("order-pin-first")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("due", n, due={"at": T("11:00"), "what": "deploy", "from": "deploy at 11"}))
        add(p, card("calm", n))
        before = run(p, "order").stdout.splitlines()
        r = run(p, "pin", "calm", now=T("10:40"))
        after = run(p, "order", now=T("10:41")).stdout.splitlines()
        nx = run(p, "next", now=T("10:41")).stdout
        return (before[2].split("\t")[2] == "due" and r.returncode == 0 and after[2].split("\t")[:3] == ["1", "Pinned", "calm"]
                and "calm\tPinned\tpinned by you" in nx and "hash\ta\t" in nx), (before, after)

    @case("order-pin-reduced-in")
    def _():
        p = proj()
        n = qin(p)
        ev(p, "note", "-", {"from": n, "text": "a shared post"})
        run(p, "ack", str(len(lines(p))))
        r = run(p, "pin", str(n))
        w = run(p, "wait", "--tick", "0.05", "--max", "2")
        add(p, card("c1", n))
        add(p, card("c0", qin(p), due={"at": T("11:00"), "what": "deploy", "from": "at 11"}))
        o = run(p, "order").stdout.splitlines()
        return (r.returncode == 0 and w.stdout.split("\t")[1:3] == ["pin", "-"] and f"in {n}" in w.stdout
                and o[2].split("\t")[:3] == ["1", "Pinned", "c1"]), (w.stdout, o)

    # ── Rules ──
    def deleg(p, kind, cid="d1"):
        n = qin(p)
        r = add(p, card(cid, n, kind="rule-change", payload={"rule": {"kind": kind, "when": "bug reports from the help channel", "option": "a"}}))
        assert r.returncode == 0, r.stderr

    @case("rule-rejects-outbound-kind")
    def _():
        p = proj()
        deleg(p, "post")
        submit_raw(p, "d1")
        r = run(p, "rule", "add", "d1")
        deleg(p, "delete", "d2")
        submit_raw(p, "d2")
        r2 = run(p, "rule", "add", "d2")
        deleg(p, "forward", "d3")
        submit_raw(p, "d3")
        r3 = run(p, "rule", "add", "d3")
        return (refused(r, "internal") and refused(r2, "internal") and r3.returncode == 0 and r3.stdout.strip().startswith("r")
                and not any(e["type"] == "rule" and e["id"] != "d3" for e in lines(p))), (r.stderr, r3.stdout)

    @case("rule-rejects-hash-mismatch")
    def _():
        p = proj()
        deleg(p, "forward")
        r0 = run(p, "rule", "add", "d1")
        submit_raw(p, "d1", hash_="0" * 64)
        r1 = run(p, "rule", "add", "d1")
        deleg(p, "forward", "d2")
        submit_raw(p, "d2")
        ev(p, "result", "d2", {"outcome": "halted", "text": "checks differ, halted back", "by": "hub"})
        opts = copy_of(p, "d2")["options"]
        opts[0]["effect"] = "widens the scope"
        ev(p, "refresh", "d2", {"patch": {"options": opts}, "text": "scope changed"})
        r2 = run(p, "rule", "add", "d2")
        return refused(r0, "submit") and refused(r1, "hash") and refused(r2, "hash"), (r0.stderr, r1.stderr, r2.stderr)

    @case("rule-off-then-auto-flagged")
    def _():
        p = proj()
        deleg(p, "forward")
        submit_raw(p, "d1")
        rid = run(p, "rule", "add", "d1").stdout.strip()
        m = qin(p)
        a1 = ev(p, "auto", "-", {"from": m, "rule": rid, "kind": "forward", "text": "sent to the search owner"})
        off = run(p, "rule", "off", rid)
        m2 = qin(p)
        a2 = ev(p, "auto", "-", {"from": m2, "rule": rid, "kind": "forward", "text": "sent again"})
        _, clean = checks(p)
        raw_append(p, {"type": "auto", "from": m2, "rule": rid, "kind": "forward", "text": "sent again"})
        r, probs = checks(p)
        return (a1.returncode == 0 and off.returncode == 0 and refused(a2, "retired")
                and not any(x[1] == "auto" for x in clean) and any(x[1] == "auto" for x in probs)), probs

    # ── Wait ──
    def bg_wait(p, *extra, env=None):
        w = subprocess.Popen([sys.executable, str(me), "--project", str(p), "wait", "--tick", "0.05", *extra],
                             env={**os.environ, "DQ_NOW": NOW, **(env or {})}, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        for _ in range(200):
            if (qd(p) / "listening").exists():
                break
            time.sleep(0.03)
        return w

    @case("wait-second-listener-fails")
    def _():
        p = proj()
        w = bg_wait(p, "--max", "20")
        t0 = time.monotonic()
        r = run(p, "wait", "--tick", "0.05", "--max", "5", timeout=10)
        took = time.monotonic() - t0
        w.terminate()
        w.wait(timeout=10)
        return r.returncode == 3 and took < 3 and "listening" in r.stderr, (r.returncode, took)

    @case("wait-prints-one-line")
    def _():
        p = proj()
        qin(p, text="first")
        qin(p, text="second")
        a = run(p, "wait", "--tick", "0.05", "--max", "2")
        run(p, "ack", "1")
        b = run(p, "wait", "--tick", "0.05", "--max", "2")
        la, lb = a.stdout.splitlines(), b.stdout.splitlines()
        return (len(la) == 1 and la[0].startswith("1\tin\t-\t") and "first" in la[0] and len(lb) == 1
                and lb[0].startswith("2\tin\t")), (la, lb)

    @case("wait-listening-marker")
    def _():
        p = proj()
        w = bg_wait(p, "--max", "20")
        m1 = (qd(p) / "listening").stat().st_mtime
        time.sleep(0.3)
        m2 = (qd(p) / "listening").stat().st_mtime
        n = qin(p, text="wake")
        out, _ = w.communicate(timeout=10)
        whats = [e.get("what") for e in lines(p) if e["type"] == "status"]
        return (m2 > m1 and out.startswith(f"{n}\tin\t") and whats == ["listening"]
                and not (qd(p) / "listening").exists()), (out, whats)

    @case("wait-status-no-repeat")
    def _():
        # Status is written only when the listening state changes. Old start and end pairs, in the Korean labels of
        # versions before 0.4.0, are still read
        p = proj()
        qd(p).mkdir(parents=True, exist_ok=True)
        (qd(p) / "events.jsonl").touch()
        for what in ("듣기 시작", "듣기 끝", "듣기 시작", "듣기 끝"):
            raw_append(p, {"type": "status", "what": what})
        for text in ("first", "second"):
            w = bg_wait(p, "--max", "20")
            n = qin(p, text=text)
            out, _ = w.communicate(timeout=10)
            run(p, "ack", str(n))
        t = run(p, "wait", "--tick", "0.05", "--max", "0.3", timeout=10)
        whats = [e.get("what") for e in lines(p) if e["type"] == "status"][4:]
        return (whats == ["listening", "stopped-listening"] and "\ttimeout\t" in t.stdout
                and run(p, "order").returncode == 0), whats

    @case("wait-survives-odd-line")
    def _():
        # Even with an odd line in the log, read outputs compute and the wait starts
        p = proj()
        qin(p)
        raw_append(p, {"type": "unrule", "rule": "r5"})
        raw_append(p, {"type": "say", "text": ["a list"]})
        run(p, "ack", str(len(lines(p))))
        w = bg_wait(p, "--max", "10")
        time.sleep(0.3)
        ear = (qd(p) / "listening").exists()
        rows = inbox(p)
        n = qin(p, text="wake")
        out, err = w.communicate(timeout=15)
        return (ear and len(rows) == 1 and out.startswith(f"{n}\tin\t") and w.returncode == 0), (ear, out, err[-300:])

    def watch_proj(cmd, every="0.2s", timeout="5s", extra=""):
        p = proj(f'[[watch]]\nname = "w"\ncmd = """{cmd}"""\nevery = "{every}"\ntimeout = "{timeout}"\n{extra}')
        assert tty_trust(p)[0] == 0
        return p

    @case("watch-targets-file")
    def _():
        p = watch_proj('cat "$QUEUE_TARGETS" > targets.copy')
        n = qin(p)
        add(p, card("c1", n, target={"key": "repo#7", "value": "PR 7", "observed": "head abc"}))
        add(p, card("c2", n, reopen=[{"key": "chat://c1/t9", "on": "new-post"}]))
        ev(p, "mark", "c2", {"text": "no answer needed"})
        m = qin(p, where="chat://c1/t5")
        ev(p, "note", "-", {"from": m, "text": "shared"})
        run(p, "ack", str(len(lines(p))))
        run(p, "wait", "--tick", "0.05", "--max", "1")
        t = json.loads((p / "targets.copy").read_text(encoding="utf-8"))
        return (t["open"] == [{"id": "c1", "key": "repo#7", "observed": "head abc"}] and t["reopen"][0]["id"] == "c2"
                and t["notes"] == [{"in": m, "where": "chat://c1/t5"}]), t

    @case("watch-new-to-in")
    def _():
        p = watch_proj("echo '{\"type\":\"new\",\"id\":\"m1\",\"at\":\"2026-12-03T10:20:00+09:00\",\"who\":\"customer\",\"where\":\"chat://c1/t1\",\"text\":\"a question\"}'; echo noise")
        r = run(p, "wait", "--tick", "0.05", "--max", "5")
        e = [x for x in lines(p) if x["type"] == "in"]
        return (r.stdout.startswith(f"{e[0]['_n'] if '_n' in e[0] else 2}\tin\t") and len(e) == 1
                and e[0]["in"]["via"] == "watch" and e[0]["in"]["src"] == "w:m1" and e[0]["in"]["at"] == T("10:20")), (r.stdout, e)

    @case("watch-changed-with-key")
    def _():
        p = watch_proj("echo '{\"type\":\"changed\",\"key\":\"repo#7\",\"value\":\"head def\"}'")
        n = qin(p)
        add(p, card("c1", n, target={"key": "repo#7", "value": "PR 7", "observed": "head abc"}))
        run(p, "ack", str(len(lines(p))))
        r = run(p, "wait", "--tick", "0.05", "--max", "5")
        ch = [x for x in lines(p) if x["type"] == "changed"]
        return (len(ch) == 1 and ch[0]["key"] == "repo#7" and ch[0]["value"] == "head def" and ch[0]["id"] == "c1"
                and "\tchanged\tc1\trepo#7 = head def" in r.stdout), (r.stdout, ch)

    @case("watch-dedup-source")
    def _():
        line = "echo '{\"type\":\"new\",\"id\":\"m1\",\"who\":\"customer\",\"where\":\"x\",\"text\":\"same text\"}'"
        p = watch_proj(f"{line}; {line}")
        run(p, "wait", "--tick", "0.05", "--max", "5")
        run(p, "ack", str(len(lines(p))))
        r2 = run(p, "wait", "--tick", "0.05", "--max", "0.8")
        ins = [x for x in lines(p) if x["type"] == "in"]
        return len(ins) == 1 and "\ttimeout\t" in r2.stdout, (len(ins), r2.stdout)

    @case("watch-timeout-status")
    def _():
        p = watch_proj("sleep 5", timeout="0.3s")
        t0 = time.monotonic()
        r = run(p, "wait", "--tick", "0.05", "--max", "8")
        took = time.monotonic() - t0
        st = [x for x in lines(p) if x["type"] == "status" and x.get("what") == "watch-stopped"]
        return (len(st) == 1 and "\tstatus\t" in r.stdout and "watch-stopped" in r.stdout and took < 4), (r.stdout, took)

    @case("panel-ask-received")
    def _():
        # A question the person sends from a screen (the panel) also gets a received line. Hub-written forms stay as they are
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        r = ev(p, "ask", "c1", {"text": "why now?", "by": "orca-panel", "hashes": copy_of(p, "c1")["hashes"]})
        es = lines(p)
        a = next(i for i, x in enumerate(es, 1) if x["type"] == "ask")
        rec = [x for x in es if x["type"] == "received" and x.get("of") == a]
        return r.returncode == 0 and len(rec) == 1 and rec[0].get("id") == "c1", [x["type"] for x in es]

    @case("pane-submit-received")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        add(p, card("c2", n))
        h1 = copy_of(p, "c1")["hashes"]["a"]
        r1 = run(p, "submit", "c1", "a", "--hash", h1)
        r2 = run(p, "submit", "c2", "a", "--hash", "oldhash")
        r3 = run(p, "submit", "nope", "a", "--hash", h1)
        r4 = run(p, "submit", "c1", "z", "--hash", h1)
        r5 = run(p, "submit", "c1", "a", "--hash", h1, "--by", "page")
        es = lines(p)
        tail = [(x["type"], x.get("id"), x.get("by"), x.get("of")) for x in es if x["type"] in ("submit", "received")]
        s1 = int(r1.stdout.split()[0])
        st = Queue(p).state()
        return (r1.returncode == 0 and "status\treceived" in r1.stdout
                and tail == [("submit", "c1", "pane", None), ("received", "c1", None, s1),
                             ("submit", "c2", "pane", None), ("received", "c2", None, s1 + 2)]
                and st["cards"]["c1"]["status"] == "received" and st["cards"]["c2"]["status"] == "waiting"
                and all(r.returncode == 1 and "refused" in r.stderr for r in (r3, r4, r5))), (tail, r1.stdout, r2.stdout)

    @case("wait-date-conditions")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n, reopen=[{"date": T("11:00")}]))
        ev(p, "mark", "c1", {"text": "no answer needed"})
        add(p, card("c2", n, hold={"until": T("12:00")}))
        submit_raw(p, "c2", "b")
        ev(p, "running", "c2", {"text": "hold"})
        ev(p, "result", "c2", {"outcome": "held", "text": "held until noon", "by": "hub"})
        run(p, "ack", str(len(lines(p))))
        a = run(p, "wait", "--tick", "0.05", "--max", "0.4", now=T("10:50"))
        b = run(p, "wait", "--tick", "0.05", "--max", "2", now=T("11:30"))
        ev(p, "reopen", "c1", {"why": "date reached"}, now=T("11:31"))
        run(p, "ack", str(len(lines(p))))
        c = run(p, "wait", "--tick", "0.05", "--max", "2", now=T("12:30"))
        return ("\ttimeout\t" in a.stdout and b.stdout.strip() == "-\tdue\tc1\treopen"
                and c.stdout.strip() == "-\tdue\tc2\thold"), (a.stdout, b.stdout, c.stdout)

    # ── Sorting incoming messages ──
    ROUTES = ('[[routes]]\nmatch = { channel = "support", keyword = "search" }\nsession = "search"\nscope = "search bugs"\n'
              '[[routes]]\nmatch = { channel = "support" }\nsession = "support"\nscope = "support questions"\n')

    def fwd_rule(p):
        deleg(p, "forward")
        submit_raw(p, "d1")
        return run(p, "rule", "add", "d1").stdout.strip()

    @case("note-event")
    def _():
        p = proj()
        n = qin(p, text="notice: sharing the maintenance schedule")
        r = ev(p, "note", "-", {"from": n, "text": "a shared post, no call, request or question"})
        i = inbox(p)[0]
        t = targets_of(Queue(p).state())
        return (r.returncode == 0 and i["disp"] == "noted" and "shared post" in i["reason"]
                and t["notes"] == [{"in": n, "where": "chat://c1/t1"}] and order_json(p)["flow"]["reduced"] == 1), i

    @case("forward-needs-rule")
    def _():
        p = proj(ROUTES)
        m = qin(p, text="search does not work")
        a = ev(p, "forward", "-", {"from": m, "session": "search", "route": 0, "text": "search bug"})
        rid = fwd_rule(p)
        b = ev(p, "forward", "-", {"from": m, "rule": rid, "session": "search", "route": 0, "text": "search bug"})
        raw_append(p, {"type": "forward", "from": m, "session": "search", "route": 0, "text": "without a rule"})
        r, probs = checks(p)
        return (refused(a, "rule") and b.returncode == 0 and len([x for x in probs if x[1] == "forward"]) == 1), probs

    @case("forward-needs-route")
    def _():
        p = proj(ROUTES)
        m = qin(p, text="search does not work")
        rid = fwd_rule(p)
        a = ev(p, "forward", "-", {"from": m, "rule": rid, "session": "search", "text": "x"})
        b = ev(p, "forward", "-", {"from": m, "rule": rid, "session": "support", "route": 0, "text": "x"})
        raw_append(p, {"type": "forward", "from": m, "rule": rid, "session": "other", "route": 5, "text": "x"})
        r, probs = checks(p)
        return (refused(a, "routes") and refused(b, "routes[0]")
                and any(x[1] == "forward" and "routes" in x[3] for x in probs)), (a.stderr, b.stderr, probs)

    @case("reroute-event")
    def _():
        p = proj(ROUTES)
        m = qin(p, text="search does not work")
        rid = fwd_rule(p)
        ev(p, "forward", "-", {"from": m, "rule": rid, "session": "search", "route": 0, "text": "search bug"})
        run(p, "ack", str(len(lines(p))))
        r = ev(p, "reroute", "-", {"from": m, "to": "support"})
        w = run(p, "wait", "--tick", "0.05", "--max", "2")
        i = next(x for x in inbox(p) if x["n"] == m)
        return (r.returncode == 0 and "\treroute\t" in w.stdout and i["fixed"] == "rerouted: support"
                and i["session"] == "search"), (w.stdout, i)

    @case("repeat-correction-asks")
    def _():
        p = proj('[order]\nrepeat = 2\n')
        outs = []
        for k in range(2):
            m = qin(p, text=f"post {k}")
            outs.append(ev(p, "reroute", "-", {"from": m, "to": "support"}).stdout)
        o = run(p, "order").stdout
        return ("suggest" not in outs[0] and "suggest\trule-change\trerouted: support\trepeated 2 times" in outs[1]
                and "suggest\trule-change\trerouted: support" in o
                and order_json(p)["suggest"] == [{"direction": "rerouted: support", "count": 2}]), (outs, o)

    @case("inbox-has-every-in")
    def _():
        p = proj(ROUTES)
        ns = [qin(p, text=f"item {k}", where=f"chat://c1/t{k}") for k in range(6)]
        add(p, card("c1", ns[0]))
        ev(p, "merge", "c1", {"from": ns[1], "also": {"who": "sales"}, "text": "same target"})
        ev(p, "note", "-", {"from": ns[2], "text": "a shared post"})
        rid = fwd_rule(p)
        ev(p, "forward", "-", {"from": ns[3], "rule": rid, "session": "search", "route": 0, "text": "search bug"})
        ev(p, "askback", "-", {"from": ns[4], "text": "asked which repository"})
        got = {i["n"]: i for i in inbox(p)}
        labels = [got[n]["disp"] for n in ns]
        return (all(n in got for n in ns) and labels == ["new card", "merged", "noted", "forwarded", "asked back", None]
                and got[ns[3]]["session"] == "search" and got[ns[2]]["reason"] == "a shared post"
                and got[ns[0]]["card"] == "c1"), labels

    # ── Review findings, round 1 ──
    @case("submit-closed-or-stale-ignored")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        add(p, card("c2", n))
        add(p, card("c3", n))
        submit_raw(p, "c1")
        ev(p, "running", "c1", {"text": "run"})
        ev(p, "result", "c1", {"outcome": "done", "text": "finished", "by": "hub"})
        h1 = copy_of(p, "c1")["hashes"]["b"]
        ev(p, "drop", "c2", {"text": "no longer matters"})
        h2 = copy_of(p, "c2")["hashes"]["a"]
        submit_raw(p, "c1", "b", h1)
        submit_raw(p, "c2", "a", h2)
        submit_raw(p, "c3", "a", "0" * 64)
        st = Queue(p).state()
        r, probs = checks(p)
        bad = sorted(x[2] for x in probs if x[1] == "submit")
        s = {k: st["cards"][k]["status"] for k in ("c1", "c2", "c3")}
        return s == {"c1": "done", "c2": "dropped", "c3": "waiting"} and len(bad) == 3, (s, probs)

    @case("submit-duplicate-and-conflict")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c4", n))
        add(p, card("c5", n))
        submit_raw(p, "c4")
        submit_raw(p, "c4")
        submit_raw(p, "c5", "a")
        submit_raw(p, "c5", "b")
        st = Queue(p).state()
        c4, c5 = st["cards"]["c4"], st["cards"]["c5"]
        r, probs = checks(p)
        kinds = sorted(x[3].split(":")[0] for x in probs if x[1] == "submit")
        return (len(c4["submits"]) == 1 and c4["status"] == "received" and c5["submit"]["choice"] == "a"
                and c5.get("conflict", {}).get("choice") == "b" and len(kinds) == 2), (c4["submits"], c5.get("conflict"), probs)

    @case("event-transition-guard")
    def _():
        p = proj()
        n = qin(p)
        for cid in ("c1", "c2", "c3", "c4", "c5"):
            add(p, card(cid, n))
        w = [ev(p, k, "c1", {"text": "x", "outcome": "done", "why": "x"}) for k in ("running", "handoff", "result", "reopen")]
        ev(p, "drop", "c2", {"text": "dropped"})
        d = [ev(p, k, "c2", {"text": "x", "why": "x"}) for k in ("reopen", "running")]
        submit_raw(p, "c3")
        rf = ev(p, "refresh", "c3", {"patch": {"title": "changed"}, "text": "x"})
        run3 = ev(p, "running", "c3", {"text": "run"})
        h = copy_of(p, "c4")["hashes"]["a"]
        ev(p, "shown", "c4", {})  # A terminal decision needs a record that the card was shown
        ev(p, "say", "c4", {"kind": "decision", "sure": True, "choice": "a", "hash": h, "text": "go with a"})
        run4 = ev(p, "running", "c4", {"text": "run"})
        mk = ev(p, "mark", "c5", {"text": "the person said to close it"})
        ro = ev(p, "reopen", "c5", {"why": "new post"})
        return (all(r.returncode == 1 for r in w + d + [rf]) and run3.returncode == 0 and run4.returncode == 0
                and mk.returncode == 0 and ro.returncode == 0), [r.returncode for r in w + d + [rf, run3, run4, mk, ro]]

    @case("check-run-without-submit")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        raw_append(p, {"type": "running", "id": "c1", "text": "run without a submit"})
        r, probs = checks(p)
        return any(x[1] == "no-submit" and x[2] == "c1" for x in probs), probs

    @case("auto-needs-kind-match")
    def _():
        p = proj()
        deleg(p, "forward")
        submit_raw(p, "d1")
        rid = run(p, "rule", "add", "d1").stdout.strip()
        m = qin(p)
        a = ev(p, "auto", "-", {"from": m, "rule": rid, "text": "no kind field"})
        b = ev(p, "auto", "-", {"from": m, "rule": rid, "kind": "choice", "text": "another kind"})
        c = ev(p, "auto", "-", {"from": m, "rule": rid, "kind": "forward", "text": "matches"})
        raw_append(p, {"type": "auto", "from": m, "rule": rid, "text": "no kind field"})
        r, probs = checks(p)
        return (refused(a, "kind") and refused(b, "rule kind") and c.returncode == 0
                and len([x for x in probs if x[1] == "auto"]) == 1), (a.stderr, b.stderr, c.stderr, probs)

    @case("time-fields-validated")
    def _():
        p = watch_proj("echo '{\"type\":\"new\",\"id\":\"m1\",\"at\":\"yesterday\",\"who\":\"customer\",\"where\":\"x\",\"text\":\"text\"}'")
        run(p, "wait", "--tick", "0.05", "--max", "5")
        i = [x for x in lines(p) if x["type"] == "in"][0]["in"]
        n = int(run(p, "in", jf(p, {"via": "watch", "who": "customer", "where": "x", "text": "y"})).stdout.split()[0])
        a1 = add(p, card("c0", 2))
        a2 = add(p, card("c1", n, reopen=[{"date": "tomorrow"}]))
        a3 = add(p, card("c2", n, hold={"until": "friday"}))
        add(p, card("c3", n))
        rf = ev(p, "refresh", "c3", {"patch": {"waiting": {"who": "customer"}}, "text": "person waiting"})
        o = run(p, "order")
        return ("at" not in i and a1.returncode == 0 and refused(a2, "reopen") and refused(a3, "hold")
                and rf.returncode == 0 and o.returncode == 0 and copy_of(p, "c3")["waiting"]["since"]), (i, a2.stderr, a3.stderr, rf.stderr, o.stderr[-300:])

    @case("refresh-past-due-context")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n, due={"at": T("10:40"), "what": "deploy", "from": "at 10:40"}))
        a = ev(p, "refresh", "c1", {"patch": {"context": {"quote": {"text": "q"}, "unknown": ["whether it deploys"]}}, "text": "evidence"},
               now=T("11:00"))
        b = ev(p, "refresh", "c1", {"patch": {"due": {"at": T("10:50"), "what": "deploy"}}, "text": "due"}, now=T("11:00"))
        return a.returncode == 0 and refused(b, "passed"), (a.stderr, b.stderr)

    @case("rule-needs-granting-option")
    def _():
        p = proj()
        deleg(p, "forward", "d1")
        submit_raw(p, "d1", "b")
        r1 = run(p, "rule", "add", "d1")
        deleg(p, "forward", "d2")
        submit_raw(p, "d2", "a")
        r2 = run(p, "rule", "add", "d2")
        r3 = run(p, "rule", "add", "d2")
        n = qin(p)
        add(p, card("d3", n, kind="rule-change", payload={"rule": {"kind": "forward", "when": "x"}}))
        submit_raw(p, "d3", "a")
        r4 = run(p, "rule", "add", "d3")
        deleg(p, "forward", "d4")
        h4 = copy_of(p, "d4")["hashes"]["a"]
        ev(p, "drop", "d4", {"text": "dropped"})
        submit_raw(p, "d4", "a", h4)
        r5 = run(p, "rule", "add", "d4")
        return (refused(r1, "option") and r2.returncode == 0 and refused(r3, "already") and refused(r4, "option")
                and refused(r5, "dropped")), [x.stderr for x in (r1, r3, r4, r5)]

    @case("add-rejects-id-newline")
    def _():
        p = proj()
        n = qin(p)
        r1 = add(p, card("c1\n", n))
        r2 = add(p, card(5, n))
        return refused(r1, "id") and refused(r2, "id") and not (qd(p) / "cards").exists() or (
            refused(r1, "id") and refused(r2, "id") and not list((qd(p) / "cards").glob("*")))

    @case("owner-name-word-boundary")
    def _():
        p = proj('[[routes]]\nmatch = { keyword = "screen" }\nsession = "ui"\n')
        n = qin(p)
        c1 = card("c1", n)
        c1["options"][0]["effect"] = "after the build, go ahead quietly"
        c2 = card("c2", n)
        c2["options"][0]["effect"] = "the ui session fixes it"
        return add(p, c1).returncode == 0 and refused(add(p, c2), "owner session name")

    # ── Review findings, round 2 ──
    @case("refresh-rejects-tool-fields")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        h = copy_of(p, "c1")["hashes"]["a"]
        tries = [ev(p, "refresh", "c1", {"patch": {k: v}, "text": "x"}) for k, v in (
            ("say_decision", {"choice": "a", "hash": h}), ("submit", {"choice": "a", "hash": h}),
            ("submits", [1]), ("pinned", NOW), ("result", {"outcome": "done"}), ("conflict", None),
            ("thread", []), ("status", "done"), ("hashes", {}), ("history", []), ("source", {}), ("id", "z"),
            ("unknownfield", 1))]
        raw_append(p, {"type": "refresh", "id": "c1", "patch": {"say_decision": {"choice": "a", "hash": h}}, "text": "inserted"})
        run1 = ev(p, "running", "c1", {"text": "run"})
        ok_title = ev(p, "refresh", "c1", {"patch": {"title": "new title", "why_now": "the customer is waiting"}, "text": "x"})
        return (all(refused(r, "cannot change") for r in tries) and refused(run1, "running")
                and ok_title.returncode == 0), ([r.returncode for r in tries], run1.stderr, ok_title.stderr)

    @case("say-decision-needs-current-hash")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        add(p, card("c2", n))
        add(p, card("c3", n))
        ev(p, "say", "c1", {"kind": "decision", "sure": True, "choice": "zzz", "hash": "bogus", "text": "zzz"})
        r1 = ev(p, "running", "c1", {"text": "run"})
        ev(p, "say", "c2", {"kind": "decision", "sure": True, "choice": "a", "hash": "0" * 64, "text": "a"})
        r2 = ev(p, "running", "c2", {"text": "run"})
        h = copy_of(p, "c3")["hashes"]["a"]
        ev(p, "shown", "c3", {})
        ev(p, "say", "c3", {"kind": "decision", "sure": True, "choice": "a", "hash": h, "text": "a"})
        opts = copy_of(p, "c3")["options"]
        opts[0]["effect"] = "something else"
        ev(p, "refresh", "c3", {"patch": {"options": opts}, "text": "options changed"})
        r3 = ev(p, "running", "c3", {"text": "run"})
        st = Queue(p).state()
        r, probs = checks(p)
        return (refused(r1, "running") and refused(r2, "running") and refused(r3, "running")
                and st["cards"]["c3"]["say_decision"] is None
                and sorted(x[2] for x in probs if x[1] == "decision") == ["c1", "c2"]), ([x.stderr for x in (r1, r2, r3)], probs)

    @case("drop-only-waiting")
    def _():
        p = proj()
        n = qin(p)
        for cid in ("c1", "c2", "c3"):
            add(p, card(cid, n))
        submit_raw(p, "c1")
        ev(p, "running", "c1", {"text": "run"})
        ev(p, "mark", "c2", {"text": "closed"})
        a = ev(p, "drop", "c1", {"text": "x"})
        b = ev(p, "drop", "c2", {"text": "x"})
        c = ev(p, "drop", "c3", {"text": "no longer matters"})
        m = qin(p)
        d = ev(p, "drop", "-", {"from": m, "text": "stale item"})
        st = Queue(p).state()
        return (refused(a, "drop") and refused(b, "drop") and c.returncode == 0 and d.returncode == 0
                and st["cards"]["c1"]["status"] == "running" and st["cards"]["c2"]["status"] == "done"), (a.stderr, b.stderr)

    @case("say-decision-conflict")
    def _():
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        cp = copy_of(p, "c1")
        ev(p, "shown", "c1", {})
        ev(p, "say", "c1", {"kind": "decision", "sure": True, "choice": "a", "hash": cp["hashes"]["a"], "text": "a"})
        ev(p, "running", "c1", {"text": "run"})
        submit_raw(p, "c1", "b", cp["hashes"]["b"])
        submit_raw(p, "c1", "a", cp["hashes"]["a"])
        st = Queue(p).state()
        c1 = st["cards"]["c1"]
        whys = [x["why"] for x in st["submit_issues"]]
        return ((c1.get("conflict") or {}).get("choice") == "b" and c1["status"] == "running"
                and whys[0].startswith("different choice") and whys[1].startswith("same submit")), (c1.get("conflict"), whys)

    # ── Review findings, round 3 ──
    def shown(p, cid, hashes=None):
        return ev(p, "shown", cid, {"hashes": hashes} if hashes is not None else {})

    def say_dec(p, cid, choice="a", sure=True, hash_=None):
        h = hash_ or copy_of(p, cid)["hashes"][choice]
        body = {"kind": "decision", "choice": choice, "hash": h, "text": choice}
        if sure is not None:
            body["sure"] = sure
        return ev(p, "say", cid, body)

    @case("say-unsure-not-decision")
    def _():
        # A decision say that is not sure (sure false or missing) is only recorded and is not a decision
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        add(p, card("c2", n))
        shown(p, "c1")
        shown(p, "c2")
        say_dec(p, "c1", sure=False)
        say_dec(p, "c2", sure=None)
        r1 = ev(p, "running", "c1", {"text": "run"})
        r2 = ev(p, "handoff", "c2", {"to": "s", "text": "handed off"})
        st = Queue(p).state()
        r, probs = checks(p)
        return (refused(r1, "running") and refused(r2, "handoff") and st["cards"]["c1"]["say_decision"] is None
                and not any(x[1] == "decision" for x in probs)), (r1.returncode, r2.returncode, probs)

    @case("say-needs-shown")
    def _():
        # A terminal decision counts only when the hashes of the shown record all equal the current hashes
        p = proj()
        n = qin(p)
        for cid in ("c1", "c2", "c3", "c4"):
            add(p, card(cid, n))
        say_dec(p, "c1")  # no shown record
        r1 = ev(p, "running", "c1", {"text": "run"})
        shown(p, "c2")
        opts = copy_of(p, "c2")["options"]
        opts[0]["effect"] = "something else"
        ev(p, "refresh", "c2", {"patch": {"options": opts}, "text": "options changed"})
        say_dec(p, "c2")  # carries the new hash, but the person saw the card before the change
        r2 = ev(p, "running", "c2", {"text": "run"})
        old = copy_of(p, "c3")["hashes"]
        opts3 = copy_of(p, "c3")["options"]
        opts3[0]["effect"] = "yet something else"
        ev(p, "refresh", "c3", {"patch": {"options": opts3}, "text": "changed"})
        s3 = shown(p, "c3", old)  # refuse shown if the card changed after queue next
        s4 = shown(p, "c4")
        say_dec(p, "c4")
        r4 = ev(p, "running", "c4", {"text": "run"})
        r, probs = checks(p)
        dec = sorted(x[2] for x in probs if x[1] == "decision")
        return (refused(r1, "running") and refused(r2, "running") and refused(s3, "hash") and s4.returncode == 0
                and r4.returncode == 0 and dec == ["c1", "c2"]), (r1.stderr, r2.stderr, s3.stderr, r4.stderr, probs)

    @case("say-submit-conflict-both-ways")
    def _():
        # A different submit on a waiting card with a terminal decision, and a different terminal decision on a submitted card, both conflict
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        add(p, card("c2", n))
        shown(p, "c1")
        say_dec(p, "c1", "a")
        submit_raw(p, "c1", "b")
        run1 = ev(p, "running", "c1", {"text": "run"})
        submit_raw(p, "c2", "a")
        say_dec(p, "c2", "b")
        st = Queue(p).state()
        c1, c2 = st["cards"]["c1"], st["cards"]["c2"]
        return (c1["status"] == "waiting" and c1.get("submit") is None and (c1.get("conflict") or {}).get("choice") == "b"
                and refused(run1, "running") and c2["status"] == "received"
                and (c2.get("conflict") or {}).get("choice") == "b"), (c1["status"], c1.get("conflict"), c2.get("conflict"), run1.stderr)

    @case("invalid-input-no-conflict")
    def _():
        # A submit with a stale hash or unknown option, or a bad terminal decision, neither clears a valid decision nor leaves a conflict
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        add(p, card("c2", n))
        shown(p, "c1")
        say_dec(p, "c1", "a")
        submit_raw(p, "c1", "a", "0" * 64)
        submit_raw(p, "c1", "b", "1" * 64)
        submit_raw(p, "c2", "a")
        raw_append(p, {"type": "say", "id": "c2", "kind": "decision", "sure": True, "choice": "zzz", "hash": "2" * 64, "text": "zzz"})
        st = Queue(p).state()
        c1, c2 = st["cards"]["c1"], st["cards"]["c2"]
        return (c1.get("conflict") is None and (c1.get("say_decision") or {}).get("choice") == "a"
                and c2.get("conflict") is None and c2["status"] == "received"), (c1.get("conflict"), c1.get("say_decision"), c2.get("conflict"))

    @case("say-then-same-submit-accepted")
    def _():
        # After a terminal decision, a panel submit of the same choice is accepted and can make a delegation rule
        p = proj()
        deleg(p, "forward", "d1")
        shown(p, "d1")
        say_dec(p, "d1", "a")
        submit_raw(p, "d1", "a")
        r = run(p, "rule", "add", "d1")
        c = Queue(p).state()["cards"]["d1"]
        return (c["status"] == "received" and (c.get("submit") or {}).get("choice") == "a" and r.returncode == 0), (c["status"], r.stderr)

    @case("rule-only-from-accepted-submit")
    def _():
        # A rule comes only from an accepted submit on a delegation card, one per card
        p = proj()
        deleg(p, "forward", "d1")
        h = copy_of(p, "d1")["hashes"]["a"]
        ev(p, "mark", "d1", {"text": "the person closed it in words"})
        submit_raw(p, "d1", "a", h)
        r1 = run(p, "rule", "add", "d1")
        deleg(p, "forward", "d2")
        submit_raw(p, "d2", "a")
        r2 = run(p, "rule", "add", "d2")
        submit_raw(p, "d2", "a", copy_of(p, "d2")["hashes"]["a"])
        r3 = run(p, "rule", "add", "d2")
        deleg(p, "forward", "d3")
        submit_raw(p, "d3", "a")
        ev(p, "result", "d3", {"outcome": "halted", "text": "target changed"})
        r4 = run(p, "rule", "add", "d3")
        return (refused(r1, "accepted") and r2.returncode == 0 and refused(r3, "already") and refused(r4, "accepted")
                ), [x.stderr or x.stdout for x in (r1, r2, r3, r4)]

    @case("merge-only-waiting")
    def _():
        # merge only into waiting cards. A new request with the key of a submitted card becomes a new card
        p = proj()
        n = qin(p)
        add(p, card("c1", n, target={"key": "repo#7", "value": "PR 7"}))
        submit_raw(p, "c1")
        ev(p, "running", "c1", {"text": "run"})
        m = qin(p, text="same PR, another request")
        r1 = ev(p, "merge", "c1", {"from": m, "also": {"who": "sales", "where": "chat://x"}, "text": "same target"})
        r2 = add(p, card("c2", m, target={"key": "repo#7", "value": "PR 7"}))
        r3 = add(p, card("c3", m, target={"key": "repo#7", "value": "PR 7"}))
        m2 = qin(p)
        r4 = ev(p, "merge", "c2", {"from": m2, "also": {"who": "QA", "where": "chat://y"}, "text": "same target"})
        return (refused(r1, "merge") and r2.returncode == 0 and refused(r3, "merge into") and r4.returncode == 0
                and copy_of(p, "c1")["also"] == []), (r1.stderr, r2.stderr, r3.stderr, r4.stderr)

    @case("forward-needs-session-rule")
    def _():
        # forward only under a forward rule, on the rule route line, for internal-risk items
        p = proj(ROUTES)
        m = qin(p, text="search does not work")
        deleg(p, "choice", "d1")
        submit_raw(p, "d1")
        r_sel = run(p, "rule", "add", "d1").stdout.strip()
        n2 = qin(p)
        add(p, card("d2", n2, kind="rule-change",
                    payload={"rule": {"kind": "forward", "when": "bug reports from the help channel", "route": 0, "option": "a"}}))
        submit_raw(p, "d2")
        r_fwd = run(p, "rule", "add", "d2").stdout.strip()
        a = ev(p, "forward", "-", {"from": m, "rule": r_sel, "session": "search", "route": 0, "text": "x"})
        b = ev(p, "forward", "-", {"from": m, "rule": r_fwd, "session": "support", "route": 1, "text": "x"})
        c = ev(p, "forward", "-", {"from": m, "rule": r_fwd, "session": "search", "route": 0, "risk": "external",
                                   "text": "x"})
        d = ev(p, "forward", "-", {"from": m, "rule": r_fwd, "session": "search", "route": 0, "text": "search bug"})
        raw_append(p, {"type": "forward", "from": m, "rule": r_sel, "session": "search", "route": 0, "text": "inserted"})
        r, probs = checks(p)
        return (refused(a, "forward rule") and refused(b, "route") and refused(c, "internal") and d.returncode == 0
                and any(x[1] == "forward-rule" and "not a forward rule" in x[3] for x in probs)), (a.stderr, b.stderr, c.stderr, d.stderr, probs)

    @case("wake-in-truncated-and-show")
    def _():
        # An in text cut in a wake line carries the cut mark and the command for the full text
        p = proj()
        long = "Sharing this. " * 30 + "and please approve the deploy by tomorrow"
        n = qin(p, text=long)
        r = run(p, "wait", "--max", "2", "--tick", "0.1")
        s = run(p, "show", str(n))
        return ("cut:" in r.stdout and f"queue show {n}" in r.stdout and s.returncode == 0
                and "please approve the deploy" in s.stdout), (r.stdout, s.stdout[-200:], s.stderr)

    @case("wake-note-from-and-done-key")
    def _():
        # A person-set note wake line carries its in line; a changed line for a done card reopen key carries the card id
        p = watch_proj("echo '{\"type\":\"changed\",\"key\":\"chat://c1/t9\",\"value\":\"new post 3\"}'")
        n = qin(p)
        add(p, card("c1", n, reopen=[{"key": "chat://c1/t9", "on": "new-post"}]))
        submit_raw(p, "c1")
        ev(p, "running", "c1", {"text": "run"})
        ev(p, "result", "c1", {"outcome": "done", "text": "finished", "by": "hub"})
        m = qin(p)
        run(p, "ack", str(len(lines(p))))
        ev(p, "note", "-", {"from": m, "by": "me", "text": "the person set it as a note"})
        r1 = run(p, "wait", "--tick", "0.05", "--max", "5")
        run(p, "ack", r1.stdout.split("\t")[0])
        r2 = run(p, "wait", "--tick", "0.05", "--max", "5")
        return (f"\tnote\t-\tin {m}" in r1.stdout and "\tchanged\tc1\t" in r2.stdout), (r1.stdout, r2.stdout)

    @case("check-promise-without-ledger")
    def _():
        # Without a ledger setting, promises are not compared; only one note line is printed
        p = proj()
        qin(p)
        ev(p, "promise", "-", {"text": "I will look again next week", "ledger": "look again"})
        ev(p, "promise", "-", {"text": "I will look tomorrow", "ledger": "look tomorrow"})
        r, probs = checks(p)
        return (r.returncode == 0 and not probs and r.stdout.count("ledger.open_items") == 1), r.stdout

    @case("submit-note")
    def _():
        # Submit note: note on the submit line, "note:" in the wake line, the person's words in the card thread
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        run(p, "ack", str(len(lines(p))))
        h = copy_of(p, "c1")["hashes"]["a"]
        s = run(p, "submit", "c1", "a", "--hash", h, "--by", "orca-panel", "--note", "also add this to the README")
        r = run(p, "wait", "--max", "2", "--tick", "0.1")
        e = [x for x in lines(p) if x["type"] == "submit"][0]
        th = copy_of(p, "c1")["thread"]
        return (s.returncode == 0 and e.get("note") == "also add this to the README" and " note: " in r.stdout
                and "README" in r.stdout and any(t.get("from") == "me" and "README" in (t.get("text") or "") for t in th)
                ), (s.stderr, r.stdout, th)

    @case("old-card-shape-kept")
    def _():
        # New fields (shown, submit note) appear only with their records, so copies of older cards do not trip the copy check
        p = proj()
        n = qin(p)
        add(p, card("c1", n))
        submit_raw(p, "c1")
        ev(p, "reply", "c1", {"text": "got it"})  # one tool write rewrites the copies
        c1 = copy_of(p, "c1")
        r, probs = checks(p)
        return ("shown" not in c1 and "note" not in c1["submit"] and not probs), (sorted(c1), c1["submit"], probs)

    @case("ask-hashes-count-as-shown")
    def _():
        # A panel question carries the hashes its screen showed. A question with hashes is that card's shown
        p = proj()
        n = qin(p)
        for cid in ("c1", "c2", "c3", "c4"):
            add(p, card(cid, n))
        run(p, "ack", str(len(lines(p))))
        old3 = copy_of(p, "c3")["hashes"]
        opts3 = copy_of(p, "c3")["options"]
        opts3[1]["effect"] = "something else"
        ev(p, "refresh", "c3", {"patch": {"options": opts3}, "text": "changed"})
        ev(p, "ask", "c1", {"text": "let's go with plan B", "by": "orca-panel", "hashes": copy_of(p, "c1")["hashes"]})
        ev(p, "ask", "c2", {"text": "let's go with plan B", "by": "orca-panel"})  # a question without hashes
        ev(p, "ask", "c3", {"text": "let's go with plan B", "by": "orca-panel", "hashes": old3})  # hashes from the screen before the change
        a4 = ev(p, "ask", "c4", {"text": "let's go with plan B", "by": "orca-panel", "hashes": copy_of(p, "c4")["hashes"]})
        bad = ev(p, "ask", "c4", {"text": "x", "hashes": "ha"})
        rs = {}
        for cid in ("c1", "c2", "c3", "c4"):
            say_dec(p, cid, "b")
            rs[cid] = ev(p, "running", cid, {"text": "run"})
        c2 = copy_of(p, "c2")
        return (rs["c1"].returncode == 0 and refused(rs["c2"], "running") and refused(rs["c3"], "running")
                and a4.returncode == 0 and rs["c4"].returncode == 0 and refused(bad, "hashes")
                and "shown" not in c2), ({k: v.stderr for k, v in rs.items()}, a4.stderr, bad.returncode, sorted(c2))

    @case("legacy-korean-log")
    def _():
        # Logs from versions before 0.4.0 stored Korean labels. They read as the English values, and those
        # cards keep hashing with the old labels so a submit made before the upgrade still matches
        p = proj()
        qd(p).mkdir(parents=True, exist_ok=True)
        (qd(p) / "events.jsonl").touch()
        n = raw_append(p, {"type": "in", "in": {"via": "\uac10\uc2dc", "who": "customer", "where": "chat://c1/t1",
                                                "text": "please check", "at": NOW}})
        old = card("c1", n, kind="\uc120\ud0dd", risk="\uc548\ucabd")
        old["source"].update({"via": "\uac10\uc2dc", "at": NOW})
        raw_append(p, {"type": "add", "id": "c1", "card": old})
        h_old = option_hash(old, old["options"][0])
        s = raw_append(p, {"type": "submit", "id": "c1", "choice": "a", "hash": h_old, "by": "orca-panel"})
        raw_append(p, {"type": "received", "id": "c1", "of": s})
        raw_append(p, {"type": "running", "id": "c1", "text": "run"})
        raw_append(p, {"type": "result", "id": "c1", "outcome": "\uc644\ub8cc", "text": "finished", "by": "\ud5c8\ube0c"})
        ev(p, "reply", "c1", {"text": "got it"})  # one tool write rewrites the copies
        c = copy_of(p, "c1")
        r, probs = checks(p)
        new = card("c2", qin(p), kind="\uc120\ud0dd", risk="\uc548\ucabd")  # an old hub still sending Korean labels
        a = add(p, new)
        c2 = copy_of(p, "c2")
        return (c["kind"] == "choice" and c["risk"] == "internal" and c["source"]["via"] == "watch"
                and c["hashes"]["a"] == h_old and c["status"] == "done" and c["result"]["outcome"] == "done"
                and c["result"]["by"] == "hub" and r.returncode == 0 and a.returncode == 0
                and c2["kind"] == "choice" and not c2.get("legacy_labels")), (c["kind"], c["status"], probs, a.stderr)

    # ── Security boundaries (public audit S2 to S5, S7) ──
    @case("watch-untrusted-not-run")
    def _():
        # A watch command from the project file runs only after the person records trust outside the repository
        toml = '[[watch]]\nname = "w"\ncmd = "touch ran.flag"\nevery = "0.1s"\n'
        p = proj(toml)
        r1 = run(p, "wait", "--tick", "0.05", "--max", "0.6")
        before = (p / "ran.flag").exists()
        notice = [l for l in r1.stderr.splitlines() if "trust-watch" in l]
        t = subprocess.CompletedProcess([], tty_trust(p)[0], "", "")
        store = td / "xdg" / "decision-queue" / "trusted-watch.json"
        r2 = run(p, "wait", "--tick", "0.05", "--max", "0.6")
        after = (p / "ran.flag").exists()
        (p / "ran.flag").unlink(missing_ok=True)
        (p / ".agent" / "decision-queue.toml").write_text(toml.replace("touch ran.flag", "touch ran.flag; true"),
                                                          encoding="utf-8")
        r3 = run(p, "wait", "--tick", "0.05", "--max", "0.6")
        changed = (p / "ran.flag").exists()
        return (not before and len(notice) == 1 and "touch ran.flag" in r1.stderr and t.returncode == 0
                and store.is_file() and after and "trust-watch" not in r2.stderr and not changed
                and "touch ran.flag; true" in r3.stderr), (before, r1.stderr, t.stderr, after, changed, r3.stderr)

    @case("watch-env-allowlist")
    def _():
        # The watch child gets PATH, HOME, LANG, QUEUE_TARGETS and only the variables named in watch.env
        p = proj('[[watch]]\nname = "w"\ncmd = "env > env.out"\nevery = "0.1s"\nenv = ["DQ_PASS_ME"]\n')
        tty_trust(p)
        run(p, "wait", "--tick", "0.05", "--max", "0.6", env={"DQ_SECRET_X": "s1", "DQ_PASS_ME": "p1"})
        f = p / "env.out"
        names = {l.split("=", 1)[0] for l in f.read_text().splitlines() if "=" in l} if f.exists() else set()
        return ("DQ_SECRET_X" not in names and "DQ_PASS_ME" in names and "QUEUE_TARGETS" in names
                and "PATH" in names and "HOME" in names), sorted(names)

    @case("build-rejects-bad-card-id")
    def _():
        # An add line whose card id breaks the id rule is refused when the log is read: no state, no copy outside cards/
        p = proj()
        n = qin(p)
        bad = card("../../escape", n)
        bad["source"]["at"] = NOW
        raw_append(p, {"type": "add", "id": "../../escape", "card": bad})
        qin(p, text="another")  # a tool write rewrites the copies
        o = order_json(p)
        r, probs = checks(p)
        return (not (p / "escape.json").exists() and not (td / "escape.json").exists()
                and all(c["id"] != "../../escape" for c in o["front"])
                and any(x[1] == "id" for x in probs)), (probs, [c["id"] for c in o["front"]])

    @case("config-paths-stay-in-project")
    def _():
        out = td / "outside"
        a = proj(f'queue_dir = "{out}/.decision-queue"\n')
        b = proj('queue_dir = "../escape/.decision-queue"\n')
        c = proj('[ledger]\nopen_items = "../secret.md"\n')
        ra = run(a, "in", jf(a, {"via": "watch", "text": "x"}))
        rb = run(b, "in", jf(b, {"via": "watch", "text": "x"}))
        rc = run(c, "check")
        return (ra.returncode == 2 and rb.returncode == 2 and rc.returncode == 2 and not out.exists()
                and not (td / "escape").exists()), (ra.returncode, rb.returncode, rc.returncode, rc.stderr)

    @case("build-warns-broken-chain")
    def _():
        p = proj()
        qin(p)
        qin(p, text="second")
        clean = run(p, "order")
        f = qd(p) / "events.jsonl"
        ls = f.read_text(encoding="utf-8").splitlines()
        ls[0] = ls[0].replace("please check", "edited outside")
        f.write_text("\n".join(ls) + "\n", encoding="utf-8")
        r = run(p, "order")
        warn = [l for l in r.stderr.splitlines() if "chain" in l]
        return (clean.stderr == "" and r.returncode == 0 and len(warn) == 1), (clean.stderr, r.stderr)

    @case("submit-after-double-dash")
    def _():
        # The panel worker puts -- before positional values; an id that looks like an option stays a value
        p = proj()
        add(p, card("c1", qin(p)))
        h = copy_of(p, "c1")["hashes"]["a"]
        r = run(p, "submit", "--hash", h, "--by", "orca-panel", "--", "c1", "a")
        bad = run(p, "submit", "--hash", h, "--by", "orca-panel", "--", "--by=hub", "a")
        return (r.returncode == 0 and copy_of(p, "c1")["status"] in ("submitted", "received") and bad.returncode == 1
                and "no such card: --by=hub" in bad.stderr), (r.stderr, bad.stderr)

    # ── Security boundaries, second audit (S1 to S3, S7) ──
    @case("queue-folder-links-refused")
    def _():
        # A link inside the queue folder (cards/, events.jsonl) would let writes and removals follow it outside
        victim = td / "victim"
        victim.mkdir()
        (victim / "keep.json").write_text("{}", encoding="utf-8")
        (td / "victim.txt").write_text("orig\n", encoding="utf-8")
        p = proj()
        qd(p).mkdir()
        (qd(p) / "cards").symlink_to(victim)
        r1 = run(p, "in", jf(p, {"via": "watch", "text": "x"}))
        p2 = proj()
        qd(p2).mkdir()
        (qd(p2) / "events.jsonl").symlink_to(td / "victim.txt")
        r2 = run(p2, "in", jf(p2, {"via": "watch", "text": "x"}))
        p3 = proj()
        qin(p3)
        (qd(p3) / "cards" / "evil.json").symlink_to(victim / "keep.json")
        r3 = run(p3, "in", jf(p3, {"via": "watch", "text": "y"}))
        return (r1.returncode == 2 and r2.returncode == 2 and r3.returncode == 2 and "link" in r1.stderr
                and (victim / "keep.json").exists() and (td / "victim.txt").read_text() == "orig\n"), (
                    r1.returncode, r1.stderr, r2.returncode, r3.returncode, r3.stderr)

    @case("trust-watch-needs-a-person")
    def _():
        toml = '[[watch]]\nname = "w"\ncmd = "touch ran.flag"\nevery = "0.1s"\n'
        p = proj(toml)
        piped = run(p, "trust-watch")
        r1 = run(p, "wait", "--tick", "0.05", "--max", "0.4")
        no_cmd_line = "uv run" not in r1.stderr and "--project" not in r1.stderr
        rc_no, _ = tty_trust(p, "no")
        store = td / "xdg" / "decision-queue" / "trusted-watch.json"
        refused_no = not store.exists() or str(p.resolve()) not in json.loads(store.read_text(encoding="utf-8"))
        rc_yes, out = tty_trust(p, "yes")
        r2 = run(p, "wait", "--tick", "0.05", "--max", "0.4")
        ran = (p / "ran.flag").exists()
        (p / "ran.flag").unlink(missing_ok=True)
        (p / ".agent" / "decision-queue.toml").write_text(toml.replace('"0.1s"', '"0.2s"'), encoding="utf-8")
        r3 = run(p, "wait", "--tick", "0.05", "--max", "0.4")
        return (piped.returncode == 1 and "own terminal" in piped.stderr and no_cmd_line and rc_no == 1
                and refused_no and rc_yes == 0 and "touch ran.flag" in out and ran
                and not (p / "ran.flag").exists() and "not trusted" in r3.stderr), (
                    piped.returncode, piped.stderr, r1.stderr, rc_no, rc_yes, out[-300:], ran, r3.stderr)

    @case("broken-log-refuses-writes")
    def _():
        p = proj()
        qin(p)
        qin(p, text="second")
        f = qd(p) / "events.jsonl"
        ls = f.read_text(encoding="utf-8").splitlines()
        ls[0] = ls[0].replace("please check", "edited outside")
        f.write_text("\n".join(ls) + "\n", encoding="utf-8")
        w = run(p, "in", jf(p, {"via": "watch", "text": "x"}))
        a = run(p, "ack", "1")
        o = run(p, "order")
        return (w.returncode == 1 and "check" in w.stderr and a.returncode == 1 and o.returncode == 0
                and len(f.read_text(encoding="utf-8").splitlines()) == 2), (w.stderr, a.stderr, o.returncode)

    @case("bad-log-line-reported")
    def _():
        p = proj()
        qin(p)
        with open(qd(p) / "events.jsonl", "a", encoding="utf-8") as fh:
            fh.write("not json\n[1, 2]\n")
        o = run(p, "order", "--json")
        r, probs = checks(p)
        w = run(p, "in", jf(p, {"via": "watch", "text": "x"}))
        return (o.returncode == 0 and "Traceback" not in o.stderr and [x[2] for x in probs if x[1] == "line"] == ["2", "3"]
                and w.returncode == 1), (o.stderr[-300:], probs, w.stderr)

    @case("tracked-queue-refuses-writes")
    def _():
        p = proj()
        qin(p)
        g = lambda *a: subprocess.run(["git", "-C", str(p), *a], capture_output=True, text=True)
        g("init", "-q")
        g("add", "-f", ".decision-queue/events.jsonl")
        w = run(p, "in", jf(p, {"via": "watch", "text": "x"}))
        o = run(p, "order")
        return w.returncode == 1 and "git" in w.stderr and o.returncode == 0, (w.returncode, w.stderr)

    # ── Healthy example project (--keep) ──
    if keep:
        try:
            build_example(Path(keep))
            r = run(Path(keep), "check", now=now_iso())
            if r.returncode != 0:
                ok("keep-example-clean", False, r.stdout)
        except Exception as e:
            ok("keep-example-clean", False, f"{type(e).__name__}: {e}")
    shutil.rmtree(td, ignore_errors=True)
    failed = [n for n, passed in results if not passed]
    print(f"self-test: {len(results) - len(failed)}/{len(results)} passed")
    return 0 if not failed else 1


def build_example(k):
    """A healthy example project with several cards, one rule, reduced inputs and results. Built on the current clock; check must report 0"""
    if k.exists() and any(k.iterdir()):
        raise Usage(f"--keep folder is not empty: {k}")
    (k / ".agent").mkdir(parents=True, exist_ok=True)
    (k / ".agent" / "decision-queue.toml").write_text(
        '[[routes]]\nmatch = { channel = "support", keyword = "search" }\nsession = "search"\nscope = "search bugs"\n'
        '[ledger]\nopen_items = "open-items.md"\n', encoding="utf-8")
    (k / "open-items.md").write_text("- review the search bug rule next week\n", encoding="utf-8")
    (k / ".gitignore").write_text(".decision-queue/\n", encoding="utf-8")
    q = Queue(k)
    now = now_dt()
    iso = lambda m: (now + timedelta(minutes=m)).replace(microsecond=0).isoformat()

    def inn(text, **kw):
        return do_in(q, {"via": "watch", "who": "customer", "where": f"chat://support/{text[:2]}", "at": iso(-40),
                         "text": text, **kw})[0]

    def base(cid, n, **kw):
        c = {"id": cid, "kind": "choice", "risk": "internal", "title": f"how to handle {cid}",
             "why_person": "the customer asked for a person's answer",
             "source": {"who": "customer", "where": f"chat://support/{cid}", "in": n, "via": "watch"},
             "context": {"quote": {"text": "source excerpt", "link": f"chat://support/{cid}"},
                         "checked": [{"fact": "reproduced", "how": "ran the command locally"}]},
             "options": [{"key": "a", "label": "Go", "effect": "go ahead as is", "recommended": True,
                          "why": "reproduced locally and the fix is small"},
                         {"key": "b", "label": "Hold", "effect": "put off to next week"}],
             "target": {"key": f"support#{cid}", "value": cid, "observed": "o1"}}
        c.update(kw)
        return c

    n1 = inn("please check before the deploy")
    do_add(q, base("deploy-check", n1, due={"at": iso(90), "what": "deploy", "from": "before the deploy"}, blocks=["deploy"]))
    n2 = inn("waiting for an answer")
    do_add(q, base("customer-answer", n2, waiting={"who": "customer"}))
    n3 = inn("PR review request", who="search owner")
    do_add(q, base("pr-merge", n3, kind="merge", risk="irreversible",
                   context={"quote": {"text": "review request"}, "checked": [{"fact": "CI passed", "how": "gh run list"}],
                            "unknown": ["deploy impact: no access to check"]}, blocks=["search"]))
    n4 = inn("should search bug reports go to the search owner")
    do_add(q, base("deleg-search", n4, kind="rule-change",
                   payload={"rule": {"kind": "forward", "when": "bug reports in the help channel", "route": 0,
                                     "option": "a"}}))
    st = q.state()
    h = st["cards"]["deleg-search"]["hashes"]["a"]

    def panel_submit(st, nxt):  # written as if the panel called queue submit
        return [{"type": "submit", "id": "deleg-search", "choice": "a", "hash": h, "by": "orca-panel", "sent_at": iso(0)},
                {"type": "received", "id": "deleg-search", "of": nxt}]
    q.transact(panel_submit)
    rid = do_rule_add(q, "deleg-search")
    do_event(q, "running", "deleg-search", {"text": "rule added"})
    do_event(q, "result", "deleg-search", {"outcome": "done", "text": "rule added", "by": "hub"})
    n5 = inn("search results are empty")
    do_event(q, "forward", "-", {"from": n5, "rule": rid, "session": "search", "route": 0, "text": "search bug report"})
    n6 = inn("sharing the maintenance schedule")
    do_event(q, "note", "-", {"from": n6, "text": "a shared post, no call, request or question"})
    n7 = inn("check before the deploy again", who="sales")
    do_event(q, "merge", "deploy-check", {"from": n7, "also": {"who": "sales", "where": "chat://support/dup"},
                                          "text": "same target"})
    do_event(q, "promise", "-", {"text": "I will review the search bug rule next week",
                                 "ledger": "review the search bug rule next week"})
    do_ack(q, len(q.raw()))


# ── Command line ───────────────────────────────────────────────────────────

def main(argv=None):
    ap = argparse.ArgumentParser(prog="queue.py", description="Decision queue tool. Contract: references/card.md, config.md")
    ap.add_argument("--project", help="project root. Without it, look for .agent/decision-queue.toml from the current folder upward")
    ap.add_argument("--self-test", action="store_true", help="regression tests")
    ap.add_argument("--keep", help="with --self-test: leave a healthy example project in this folder")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("in")
    s.add_argument("file")
    s = sub.add_parser("add")
    s.add_argument("file")
    s = sub.add_parser("event")
    s.add_argument("kind")
    s.add_argument("id")
    s.add_argument("file", nargs="?")
    s = sub.add_parser("ack")
    s.add_argument("n", type=int)
    s = sub.add_parser("pin")
    s.add_argument("target")
    s = sub.add_parser("submit", help="a submit pressed in the panel. The hub model never calls this")
    s.add_argument("id")
    s.add_argument("choice")
    s.add_argument("--hash", required=True)
    s.add_argument("--draft")
    s.add_argument("--by", default="pane")
    s.add_argument("--note", help="note sent with the submit. Kept in the submit line note and the card thread")
    s = sub.add_parser("show", help="one log line in full")
    s.add_argument("n", type=int)
    s = sub.add_parser("rule")
    s.add_argument("op", choices=("add", "off"))
    s.add_argument("target")
    for name in ("order", "next", "inbox"):
        s = sub.add_parser(name)
        s.add_argument("--json", action="store_true")
    sub.add_parser("check")
    sub.add_parser("trust-watch", help="a person records that the project's watch commands may run")
    s = sub.add_parser("wait")
    s.add_argument("--tick", type=float, default=1.0)
    s.add_argument("--max", type=float)
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test(a.keep)
    if not a.cmd:
        ap.print_usage()
        return 2
    try:
        q = Queue(find_root(a.project))
        if a.cmd == "in":
            n, new = do_in(q, read_json_file(a.file))
            print(n if new else f"{n}\texists")
        elif a.cmd == "add":
            n, hashes = do_add(q, read_json_file(a.file))
            print(n)
            for k, h in hashes.items():
                print("\t".join(["hash", k, h]))
        elif a.cmd == "event":
            body = read_json_file(a.file) if a.file else {}
            n, st, msgs = do_event(q, a.kind, a.id, body)
            print(n)
            if a.kind == "refresh":
                for k, h in st["cards"][a.id]["hashes"].items():
                    print("\t".join(["hash", k, h]))
            for m in msgs:
                print(m)
        elif a.cmd == "ack":
            do_ack(q, a.n)
        elif a.cmd == "pin":
            n, _, msgs = do_pin(q, a.target)
            print(n)
            for m in msgs:
                print(m)
        elif a.cmd == "submit":
            out, st = do_submit(q, a.id, a.choice, a.hash, a.draft, a.by, a.note)
            c = st["cards"][a.id]
            print(out[0])
            print("\t".join(["status", c["status"]]))
        elif a.cmd == "rule":
            if a.op == "add":
                print(do_rule_add(q, a.target))
            else:
                do_rule_off(q, a.target)
                print(a.target)
        elif a.cmd == "order":
            print_order(q, a.json)
        elif a.cmd == "next":
            print_next(q, a.json)
        elif a.cmd == "inbox":
            print_inbox(q, a.json)
        elif a.cmd == "show":
            lines = q.raw()
            if not 1 <= a.n <= len(lines):
                raise Refuse(f"line number out of range: {a.n} (log has {len(lines)} lines)")
            print(json.dumps(json.loads(lines[a.n - 1]), ensure_ascii=False, indent=1))
        elif a.cmd == "check":
            notes = []
            probs = do_check(q, notes)
            for k, t, d in notes:
                print("\t".join(["note", k, t, d]))
            for k, t, d in probs:
                print("\t".join(["problem", k, t, d]))
            print(f"check: problems {len(probs)}")
            return 1 if probs else 0
        elif a.cmd == "wait":
            return do_wait(q, a.tick, a.max)
        elif a.cmd == "trust-watch":
            for line in do_trust_watch(q):
                print(line)
            print(f"trusted: {len(q.cfg['watch'])} watch commands for {q.root}")
    except Refuse as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    except Usage as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

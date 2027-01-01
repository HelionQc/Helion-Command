"""Turns a typed sentence into a request. No AI and no cost: fixed sentence shapes, real server names."""
import datetime as dt, re
from actions import Problem, kind_of, plain

AUTO_NAMES = {"welcome": "welcome", "auto role": "autorole", "autorole": "autorole", "spam filter": "spam", "spam": "spam",
              "scheduled posts": "schedule", "schedule": "schedule", "server alert": "program", "palworld alert": "program",
              "github alert": "github", "github": "github", "mod log": "log", "log": "log",
              "raids": "raids", "raid nights": "raids", "recruits": "recruits", "recruit tracker": "recruits", "war report": "wvw", "account roles": "accounts", "auto roles": "accounts", "guild lock": "lock", "guild lock reminder": "lock", "wvw": "wvw"}
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def seconds(text, default="m"):
    m = re.fullmatch(r"(\d{1,6})\s*([a-z]*)", text.strip(), re.I)
    unit = (m.group(2)[:1].lower() or default) if m else None
    if unit not in UNIT:
        raise Problem("I didn't understand the time. Try 30s, 10m, 2h or 1d.")
    return int(m.group(1)) * UNIT[unit]


def _take(text, things, names, what):
    """Match the longest real name at the start of text. Returns (thing, rest)."""
    text = text.strip()
    bare = text.lstrip("@#")
    mention = re.match(r"<[@#][!&]?(\d+)>", text)
    if mention:
        for t in things:
            if str(t.id) == mention.group(1):
                return t, text[mention.end():].strip(" ,")
    best, hits = 0, []
    for t in things:
        for n in {y for x in names(t) if x for y in (x, plain(x)) if y}:
            if bare.lower().startswith(n.lower()) and (len(bare) == len(n) or not (bare[len(n)].isalnum() or bare[len(n)] in "-_")):
                if len(n) > best:
                    best, hits = len(n), [t]
                elif len(n) == best and t not in hits:
                    hits.append(t)
    if not hits:
        raise Problem(f"I can't find the {what} \"{bare[:40]}\"." + (" If it is private, add the bot to it in the channel's Permissions." if what == "channel" else ""))
    if len(hits) > 1:
        raise Problem(f"More than one {what} is called \"{bare[:best]}\". Use the forms below to pick the right one.")
    return hits[0], bare[best:].strip(" ,")


def raid_time(text, now):
    """'friday 20:30 Title' or 'tomorrow 8pm Title'. Returns (start, rest)."""
    x = re.match(r"(?:on )?(today|tonight|tomorrow|[a-z]{3,9}|\d{4}-\d\d-\d\d) (?:at )?(\d{1,2})(?::(\d\d))? ?(am|pm)?\b(.*)", text, re.I | re.S)
    day = x and x[1].lower()
    match = [i for i, d in enumerate(DAYS) if day and (d == day or d[:3] == day)]
    if not x or not (match or day in ("today", "tonight", "tomorrow") or day[0].isdigit()):
        raise Problem("Try: raid friday 20:30 Guild raid")
    h, m = int(x[2]), int(x[3] or 0)
    if x[4]:
        if not 1 <= h <= 12:
            raise Problem("I didn't understand that time.")
        h = h % 12 + (12 if x[4].lower() == "pm" else 0)
    elif not x[3]:
        raise Problem("Morning or evening? Write 8pm or 20:00.")
    try:
        d = dt.date.fromisoformat(day) if day[0].isdigit() else now.date() + dt.timedelta(days=1 if day == "tomorrow" else (match[0] - now.weekday()) % 7 if match else 0)
        start = dt.datetime.combine(d, dt.time(h, m))
    except ValueError:
        raise Problem("I didn't understand that date or time.")
    return start + dt.timedelta(days=7 if match and start <= now else 0), x[5].strip(" :,-")


def parse(guild, text):
    t = re.sub(r"[ \t]+", " ", text.strip()).strip("/ ")
    member = lambda s: _take(s, guild.members, lambda m: (m.display_name, m.name), "member")
    role = lambda s: _take(s, [r for r in guild.roles if not r.is_default()], lambda r: (r.name,), "role")

    def channel(s, kinds=("text", "voice")):
        return _take(s, [c for c in guild.channels if kind_of(c) in kinds], lambda c: (c.name,), "channel")

    def only(pair):
        if pair[1]:
            raise Problem(f"I understood everything except \"{pair[1][:40]}\". Nothing was done.")
        return str(pair[0].id)

    def m(pattern):
        return re.fullmatch(pattern, t, re.I | re.S)

    if x := m(r"(?:timeout|time out|mute) (.+)"):
        who, rest = member(x[1])
        y = re.match(r"(?:for )?(\d+ ?[a-z]*)\b\s*(.*)", rest, re.I | re.S)
        if rest and not y:
            raise Problem("Say how long, for example: timeout Name 10m spamming")
        return "timeout", {"member": str(who.id), "minutes": max(1, seconds(y[1]) // 60) if y else 10, "reason": y[2] if y else ""}
    if x := m(r"(?:untimeout|unmute|end timeout(?: of)?) (.+)"):
        return "untimeout", {"member": only(member(x[1]))}
    if x := m(r"(kick|ban) (.+)"):
        who, rest = member(x[2])
        return x[1].lower(), {"member": str(who.id), "reason": re.sub(r"^for ", "", rest, flags=re.I)}
    if x := m(r"unban (\d+)"):
        return "unban", {"user_id": x[1]}
    if x := m(r"(?:delete|clear|purge) (?:the )?(?:last )?(\d+) (?:messages? )?(?:in|from) (.+)"):
        ch, rest = channel(x[2])
        p = {"count": int(x[1]), "channel": str(ch.id)}
        if rest:
            y = re.fullmatch(r"(?:from|by) (.+)", rest, re.I)
            if not y:
                raise Problem("Try: delete 20 messages in #channel from Name")
            p["member"] = only(member(y[1]))
        return "purge", p
    if x := m(r"(lock|unlock) (.+)"):
        return x[1].lower(), {"channel": only(channel(x[2]))}
    if x := m(r"slow ?mode (?:in )?(.+)"):
        ch, rest = channel(x[1])
        rest = re.sub(r"^to ", "", rest)
        return "slowmode", {"channel": str(ch.id), "seconds": 0 if rest.lower() == "off" else seconds(rest, "s")}
    if x := m(r"(?:make|create|add) (?:a |an )?(private )?(text |voice )?(private )?channel (?:called |named )?(.+)"):
        private, name, people = bool(x[1] or x[3]), x[4], []
        y = re.fullmatch(r"(.+?) (?:for|with) (.+)", name, re.I)
        if private and y:
            name, rest = y[1], y[2]
            while rest:
                who, rest = member(re.sub(r"^and ", "", rest, flags=re.I))
                people.append(str(who.id))
        return "make_channel", {"name": name.lstrip("#"), "kind": (x[2] or "text").strip().lower(), "private": private, "members": people}
    if x := m(r"(?:delete|remove) (?:the )?channel (.+)"):
        return "delete_channel", {"channel": only(channel(x[1], ("text", "voice", "category")))}
    if x := m(r"rename (?:the )?(?:channel )?(.+)"):
        ch, rest = channel(x[1], ("text", "voice", "category"))
        if not rest.lower().startswith("to "):
            raise Problem("Try: rename channel old-name to new-name")
        return "rename_channel", {"channel": str(ch.id), "name": rest[3:]}
    if x := m(r"(?:make|create|add) (?:a |the )?role (?:called |named )?(.+)"):
        return "make_role", {"name": x[1]}
    if x := m(r"(give|take|remove) (?:the )?role (.+)"):
        r, rest = role(x[2])
        link = "to " if x[1].lower() == "give" else "from "
        if not rest.lower().startswith(link):
            raise Problem(f"Try: {x[1].lower()} role Name {link}Member")
        return "give_role" if link == "to " else "take_role", {"role": str(r.id), "member": only(member(rest[len(link):]))}
    if x := m(r"(?:announce|say|post) (?:in |to )?([^:]+):\s*(.+)"):
        return "announce", {"channel": only(channel(x[1])), "text": x[2]}
    if x := m(r"move (?:everyone|all) from (.+)"):
        a, rest = channel(x[1], ("voice",))
        if not rest.lower().startswith("to "):
            raise Problem("Try: move everyone from Lobby to Raid")
        return "move_voice", {"source": str(a.id), "target": only(channel(rest[3:], ("voice",)))}
    if x := m(r"(?:make |create |post )?(?:a )?raid (.+)"):
        start, title = raid_time(x[1], dt.datetime.now())
        return "make_raid", {"start": start.isoformat(), "name": title, "minutes": 120}
    if x := m(r"turn (on|off) (?:the )?(.+)"):
        key = AUTO_NAMES.get(x[2].lower())
        if not key:
            raise Problem("Automations are: welcome, auto role, spam filter, scheduled posts, server alert, github alert, mod log, raids, recruits, war report, guild lock.")
        return "automation", {"key": key, "on": x[1].lower() == "on"}
    raise Problem("I don't know that sentence yet. Press \"What can I type?\" for examples.")

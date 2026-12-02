"""Morning check-in: when a night's recovery markers are off, the Dashboard
asks how you feel and what was going on, instead of only showing a warning.

The card for one day (a night, keyed by its wake date) is in one of four modes:

    ask        the night is AMBER or RED and nothing was answered yet
    followup   the night before was logged as illness: "still feeling ill?"
    answered   a check-in for this night exists (it can be changed)
    recovered  the markers are back inside the baseline after flagged nights

Reasons are offered in an order the night's own numbers suggest (higher skin
temperature and breathing rate put "Getting sick" first, a hard day before puts
"Hard training" first, and so on). Each answer is stored as annotations: one
`checkin` (feel 1-5, the chosen reasons, the note) and, for reasons that map to
a kind, a confirmed user annotation of that kind on the night. So "Drank" or
"Getting sick" takes the night out of the baselines exactly like an annotation
added any other way. The feel rating is a plain self-report and changes no score.
"""

from datetime import timedelta

from ..analysis import annotation_effects as effects
from . import annotations as ann

FLAGGED = ("AMBER", "RED")

# key -> (label, annotation kind or None)
REASONS = {
    "getting_sick": ("Getting sick", "illness"),
    "drank": ("Drank", "alcohol"),
    "hard_training": ("Hard training", None),
    "late_meal": ("Late meal", "late_meal"),
    "slept_badly": ("Slept badly", "bad_sleep_env"),
    "stressed": ("Stressed", "stress"),
    "travel": ("Travel", "travel"),
}
NOTHING = "nothing"  # "Nothing I know of": always offered last

# marker key -> (label, unit, decimals)
MARKERS = {
    "rhr": ("Resting HR", "bpm", 0),
    "ln_rmssd": ("HRV", "%", 0),
    "nrem_hr": ("Non-REM HR", "bpm", 0),
    "breathing": ("Breathing", "/min", 1),
    "skin_temp": ("Skin temp", "°C", 1),
    "sleep_min": ("Sleep", "min", 0),
}
MARKER_Z = 1.5  # a marker counts as "off" above this z
NO_SIGN = "Nothing in the numbers points to it or against it."


def _pos(v, at=1.0):
    return max(0.0, (v or 0) - at)


def _fmt(v, unit, nd):
    if v is None:
        return None
    s = f"{v:+.{nd}f}".replace("-", "\u2212")
    return s + unit if unit in ("%", "/min") else f"{s} {unit}"


def markers(check):
    """The signals that are off this night, worst first."""
    out = []
    for key, (label, unit, nd) in MARKERS.items():
        z = check.get(f"z_{key}")
        if z is None or z <= MARKER_Z:
            continue
        d = check.get(f"d_{key}")
        out.append({"key": key, "label": label, "z": round(z, 2),
                    "delta": None if d is None else round(d, nd or 0),
                    "text": _fmt(d, unit, nd)})
    return sorted(out, key=lambda m: -m["z"])


def rank_reasons(night, check, strain_before):
    """Reasons ordered by how well the night's numbers fit them, each with a
    short `why` for the hover box. Plain rules, no model: they only decide the
    order, every reason is always offered."""
    z = {k[2:]: v for k, v in check.items() if k.startswith("z_") and v is not None}
    d = {k[2:]: v for k, v in check.items() if k.startswith("d_") and v is not None}
    weekend = night.weekday() in (5, 6)  # Saturday/Sunday wake = Friday/Saturday night
    score, why = {}, {}

    temp, br = z.get("skin_temp"), z.get("breathing")
    score["getting_sick"] = (1.0 if _pos(temp) or _pos(br) else 0.3) + 2 * _pos(temp) + 1.5 * _pos(br)
    bits = []
    if temp is not None and temp > 1:
        bits.append(f"skin temperature {d.get('skin_temp', 0):+.1f} °C")
    if br is not None and br > 1:
        bits.append(f"breathing {d.get('breathing', 0):+.1f}/min")
    why["getting_sick"] = ("Up: " + ", ".join(bits) + (". These often rise" if len(bits) > 1 else ". This often rises") + " when you're getting ill."
                           if bits else "Temperature and breathing look normal, so less likely.")

    nrem = z.get("nrem_hr")
    hr_only = bool(_pos(nrem, 1.5)) and not _pos(temp, 1.5)  # sleeping HR up without a temperature rise
    score["drank"] = (1.2 if weekend else 0.6) + (1.0 if hr_only else 0)
    why["drank"] = ("Sleeping HR is up without a temperature rise, typical after alcohol." if hr_only
                    else "Weekend night." if weekend else NO_SIGN)

    if strain_before is not None and strain_before >= 14:
        score["hard_training"], why["hard_training"] = 2.5, f"Strain the day before was {strain_before:.1f}."
    elif strain_before is not None and strain_before >= 10:
        score["hard_training"], why["hard_training"] = 1.0, f"Strain the day before was {strain_before:.1f}."
    else:
        score["hard_training"], why["hard_training"] = 0.3, "The day before was light."

    score["late_meal"] = 0.5 + (0.5 if nrem and nrem > 1.5 else 0)
    why["late_meal"] = "A late meal keeps sleeping HR up." if nrem and nrem > 1.5 else NO_SIGN

    sl = z.get("sleep_min")
    score["slept_badly"] = 0.5 + _pos(sl)
    why["slept_badly"] = (f"You slept {abs(d.get('sleep_min', 0)):.0f} min less than usual."
                          if sl is not None and sl > 1 and d.get("sleep_min") is not None
                          else NO_SIGN)
    score["stressed"], why["stressed"] = 0.4, NO_SIGN
    score["travel"], why["travel"] = 0.2, NO_SIGN

    order = sorted(REASONS, key=lambda k: -score[k])  # stable: REASONS order breaks ties
    out = [{"key": k, "label": REASONS[k][0], "why": why[k]} for k in order]
    return out + [{"key": NOTHING, "label": "Nothing I know of", "why": "Saved as a check-in without a reason."}]


def _checkin_of(conn, night):
    rows = [a for a in ann.for_target(conn, f"night:{night.isoformat()}") if a["kind"] == "checkin"]
    return rows[-1] if rows else None


def _illness_covering(conn, night):
    """Confirmed illness annotations whose nights include `night`."""
    out = []
    for a in ann.list_(conn, (night - timedelta(days=60)).isoformat(), night.isoformat(), "illness", "confirmed"):
        span = effects.nights_of(a["kind"], a["start"], a["end"], a["target"])
        if span and span[0] <= night <= span[1]:
            out.append(a)
    return out


def ill_on(conn, night):
    """True if `night` falls in a confirmed illness period."""
    return bool(_illness_covering(conn, night))


def card(conn, night, check, strain_before, flagged_before=0):
    """The check-in card for one night, or None when there's nothing to ask.
    `check` is the night's analysis_daily row (or None), `strain_before` the
    day before's Strain, `flagged_before` how many flagged nights in a row
    ended the night before."""
    existing = _checkin_of(conn, night)
    flag = check.get("flag") if check else None
    base = {"night": night.isoformat(), "flag": flag,
            "markers": markers(check) if check else [], "reasons": [],
            "answer": existing, "ill_since": None, "flagged_nights": None}

    ill_yesterday = _illness_covering(conn, night - timedelta(days=1))
    ill_today = ill_on(conn, night)
    if existing:
        reasons = rank_reasons(night, check or {}, strain_before)
        return {**base, "mode": "answered", "reasons": reasons}
    if ill_yesterday and not ill_today:
        first = min(effects.nights_of("illness", a["start"], a["end"])[0] for a in ill_yesterday)
        return {**base, "mode": "followup", "ill_since": first.isoformat()}
    if flag in FLAGGED and not ill_today:
        return {**base, "mode": "ask", "reasons": rank_reasons(night, check, strain_before)}
    if flag == "OK" and flagged_before:
        return {**base, "mode": "recovered", "flagged_nights": flagged_before}
    return None


def _undo(conn, checkin):
    """Remove what an earlier answer for this night created. Returns True if
    that changes scores."""
    changed = False
    attrs = checkin["attrs"]
    ext = attrs.get("extended")
    if ext:
        try:
            _, c = ann.set_end(conn, ext["id"], ext["old_end"])
            changed |= c
        except KeyError:
            pass
    for ann_id in attrs.get("created", []):
        try:
            _, c = ann.delete(conn, ann_id)
            changed |= c
        except KeyError:
            pass
    ann.delete(conn, checkin["id"])
    return changed


def answer(conn, night, feel=None, reasons=(), note=None, still_ill=None):
    """Save (or replace) the check-in for `night`. Returns (checkin,
    scores_changed)."""
    if feel is not None and feel not in (1, 2, 3, 4, 5):
        raise ann.AnnotationError("feel must be 1 to 5")
    unknown = [r for r in reasons if r not in REASONS and r != NOTHING]
    if unknown:
        raise ann.AnnotationError(f"unknown reason(s): {', '.join(unknown)}")
    reasons = [r for r in dict.fromkeys(reasons) if r != NOTHING]
    if still_ill is not None:
        reasons = [r for r in reasons if r != "getting_sick"]  # the follow-up answers that one
    changed = False
    old = _checkin_of(conn, night)
    if old:
        changed |= _undo(conn, old)

    ns, eve = night.isoformat(), (night - timedelta(days=1)).isoformat()
    attrs = {"reasons": reasons, "created": []}
    if feel is not None:
        attrs["feel"] = feel
    if still_ill is not None:
        attrs["still_ill"] = still_ill
        ill = _illness_covering(conn, night - timedelta(days=1))
        if still_ill and ill:
            a = max(ill, key=lambda a: a["start"])
            attrs["extended"] = {"id": a["id"], "old_end": a["end"]}
            _, c = ann.set_end(conn, a["id"], ns)
            changed |= c
    for r in reasons:
        kind = REASONS[r][1]
        if kind is None:
            continue
        start = ns if kind == "illness" else eve
        a = ann.add(conn, kind, start, target=f"night:{ns}", status="confirmed", source="user",
                    note="from the morning check-in")
        attrs["created"].append(a["id"])
        changed |= ann.changes_scores(a)
    c = ann.add(conn, "checkin", eve, target=f"night:{ns}", attrs=attrs, status="confirmed",
                source="user", note=note or None)
    return c, changed


def flagged_run_before(flags, night):
    """How many flagged nights in a row end the night before `night`.
    `flags` maps wake date -> flag."""
    n, d = 0, night - timedelta(days=1)
    while flags.get(d.isoformat()) in FLAGGED:
        n += 1
        d -= timedelta(days=1)
    return n


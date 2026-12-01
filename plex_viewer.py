"""Reader for a native Plex viewer receipt that Home Assistant publishes for one TV.

Optional. A TV opts in with ``plex_viewer`` in house.json:

    "plex_viewer": {"entity": "sensor.living_room_plex_viewer",
                    "apps": ["com.plexapp.android"], "max_hold_s": 120}

Home Assistant owns the sensor and decides who is watching. Chore Time only reads it, to let a purchased
show or movie clock wait until the buyer's own Plex profile is really playing. Every doubt resolves to the
ordinary behaviour: a TV without the setting, another app, a switched-off guard or a malformed receipt all
mean "no wait".

Receipt attributes read here (anything else is ignored):

    enabled            JSON true while the guard is enforcing
    valid_until        epoch seconds; the receipt is fresh before this time
    reward_session     the Chore session id the receipt is about (null/empty: no reward session)
    expected_profile   the Plex profile that should be watching
    observed_profile   the Plex profile HA actually saw
    playback_verified  JSON true once the expected profile is really playing
    managed_reward_cast  JSON true while HA itself is moving this reward session's playback onto the TV's
                       own Plex Cast receiver; only then does Cast in front count like the native app

How a receipt is taken for the session whose turn it is (``standing``):

    "verified"  fresh, this session, expected profile observed and playing  -> the clock starts
    "waiting"   fresh, this session, not verified yet (picker, profile switch) -> waits, for as long as
                the receipt stays fresh and keeps naming this session
    "occupied"  fresh, someone else's verified playback is on the TV          -> waits the same way; another
                viewer's programme is never taken as the buyer's
    "unsettled" guard on, but the receipt is lapsed or unreadable, or it is fresh and about nothing or
                another session with nothing verified (HA has not caught up with this purchase yet)
                -> waits, but only for ``max_hold_s`` in total, then the clock starts as it always did
    "off"       no receipt entity, unknown/unavailable, or ``enabled`` is not JSON true -> no wait at all
"""
import math
import time

DEFAULT_APPS = ("com.plexapp.android",)
DEFAULT_MAX_HOLD_S = 120
MIN_HOLD_S, MAX_HOLD_S = 30, 900
MAX_RECEIPT_AHEAD_S = 86400   # a "valid_until" further out than this is not epoch seconds
REWARDS = ("show", "movie")


def settings(tv):
    """This TV's viewer-guard settings, or None when it has none."""
    raw = (tv or {}).get("plex_viewer")
    if not isinstance(raw, dict) or not isinstance(raw.get("entity"), str) or not raw["entity"].strip():
        return None
    apps = raw.get("apps")
    apps = [str(a) for a in apps if a] if isinstance(apps, list) and apps else list(DEFAULT_APPS)
    try:
        hold = int(raw.get("max_hold_s", DEFAULT_MAX_HOLD_S))
    except (TypeError, ValueError):
        hold = DEFAULT_MAX_HOLD_S
    return {"entity": raw["entity"].strip(), "apps": set(apps), "max_hold_s": max(MIN_HOLD_S, min(MAX_HOLD_S, hold))}


def read(raw, now=None):
    """The enforcing guard's receipt, or None when there is no guard to wait for.

    ``enabled`` is the switch. With the guard on, a lapsed or unreadable ``valid_until`` makes the receipt
    not ``fresh``: that earns the short bounded wait (time for a newly opened Plex to be identified, or for
    a publisher that missed a beat) and never a verification.
    """
    now = time.time() if now is None else float(now)
    if not isinstance(raw, dict) or raw.get("state") in (None, "unknown", "unavailable"):
        return None
    attrs = raw.get("attributes")
    if not isinstance(attrs, dict) or attrs.get("enabled") is not True:
        return None
    valid_until = attrs.get("valid_until")
    if isinstance(valid_until, bool) or not isinstance(valid_until, (int, float)) \
            or not math.isfinite(valid_until) or valid_until > now + MAX_RECEIPT_AHEAD_S:
        valid_until = 0.0   # unreadable: guard on, receipt not fresh
    valid_until = float(valid_until)

    def text(key):
        value = attrs.get(key)
        return value.strip() if isinstance(value, str) else ""

    return {"fresh": valid_until > now, "reward_session": text("reward_session"),
            "expected_profile": text("expected_profile"), "observed_profile": text("observed_profile"),
            "playback_verified": attrs.get("playback_verified") is True,
            "managed_reward_cast": attrs.get("managed_reward_cast") is True, "valid_until": valid_until}


def standing(receipt, session):
    """What the receipt means for this session: off, unsettled, occupied, waiting or verified."""
    if not receipt:
        return "off"
    if not receipt["fresh"] or not session:
        return "unsettled"
    profile_ok = bool(receipt["expected_profile"]) and receipt["observed_profile"] == receipt["expected_profile"]
    if receipt["reward_session"] == str(session):
        return "verified" if receipt["playback_verified"] and profile_ok else "waiting"
    return "occupied" if receipt["playback_verified"] else "unsettled"


def managed_cast(receipt, session):
    """True when the receipt says the Cast now in front is HA's own transfer of this exact session.

    Freshness is not asked here: a lapsed receipt still marks the transfer, and ``standing`` then gives it
    only the bounded wait. Any other Cast, from a phone or for another session, is ordinary casting.
    """
    return bool(receipt and session and receipt["managed_reward_cast"]
                and receipt["reward_session"] == str(session))


def verified(receipt, session):
    """True only for this exact session, with the expected profile observed and really playing."""
    return standing(receipt, session) == "verified"


def reason(receipt, session):
    """Why a clock is waiting, for the published hold and the log."""
    state = standing(receipt, session)
    if state == "waiting":
        return "playback" if receipt["expected_profile"] and receipt["observed_profile"] == receipt["expected_profile"] \
            else "profile"
    if state == "occupied":
        return "other_playback"
    if state == "unsettled":
        return "other_session" if receipt["fresh"] else "stale_receipt"
    return state

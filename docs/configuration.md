# Configuration

Chore Time reads two files from its data folder (`$CHORE_DATA`, default `~/.local/share/chore-time`):

| File | What | Needed |
|---|---|---|
| `chores.json` | the family: kids, grown-ups, jobs, rewards | yes (copied from `example-config/` on first run) |
| `house.json` | the home: Home Assistant, TVs, Hubs, lights, vacuum, Grocy | no: leave it out for the core only |

The data folder also holds `ledger.jsonl` (every event, append-only) and some small state files. Back it up.

## chores.json

```jsonc
{
  "kids": [
    {"id": "ava", "name": "Ava", "color": "#d0103a", "icon": "1f430",   // icon = Twemoji code point
     "home_entity": "input_boolean.ava_home",        // optional: streaks skip days this was off
     "family_color": "#8e24aa",                       // optional: some signal bulbs show this beside her colour
     "toy_swap": true, "presents": 6,                 // optional: presents stash for trading old toys
     "login_approval": true}                          // optional: until this kid sets a PIN, a grown-up confirms it is them (below)
  ],
  "inspectors": [{"id": "jordan", "name": "Jordan", "icon": "1f9d4", "color": "#00e676"}],   // grown-ups
  "rewards": [
    {"id": "show", "name": "TV show", "icon": "1f4fa", "cost": 5, "tv_minutes": 30},
    {"id": "movie", "name": "Movie", "icon": "1f3ac", "cost": 15, "tv_minutes": 100,
     "together_cost": {"2": 12, "3": 10}},          // optional: what EACH kid pays when 2 or 3 watch together
    {"id": "vr", "name": "VR", "icon": "1f97d", "cost": 2, "minutes": 5, "break_min": 30,
     "needs_ok": true},                              // optional: the kid ASKS; a grown-up accepts (it starts and is paid then) or says not now
    {"id": "lights", "name": "Holiday lights", "icon": "1f384", "cost": 1,
     "ha_run": {"script": "script.lights_show_toggle",   // optional: buying it starts a timed Home Assistant script
                "timer": "timer.lights_show",            // the timer that script starts; while it runs nobody is charged again
                "when": "binary_sensor.lights_season",   // optional: offered only while this is on
                "minutes": 5}}                           // shown to the kid; no refund once it starts
  ],
  "bedtime": "20:30",                                 // or "off"
  "rewards_until": "19:30",                           // optional: no rewards from then until morning (brush-teeth time)
  "households": [{"id": "dad", "name": "Dad's house"}, {"id": "mom", "name": "Mom's house"}],   // optional, see below
  "chores": [ ... ]
}
```

A kid chooses their own PIN on the kids' screen, and from then on the PIN opens their profile. For a kid who
has none yet, `"login_approval": true` guards the profile on the shared Hubs instead: opening it (and turning
in the bedtime routine) asks a grown-up "is it really them?". The lead adult gets the push with Yes and No
buttons, on the watch too when its buzz gate allows, and any grown-up can answer under "Waiting for you" on the
grown-ups' page. A yes opens that kid's profile once, on the screen that asked; a no lets them ask again a
couple of minutes later. A parent's own Home Assistant login and a child's enrolled phone are not asked.

The reward ids `show`, `movie` and `games` unlock TVs: streaming/casting, streaming/casting, and HDMI (a console) respectively. A reward with `minutes` runs as an on-screen timer instead.

### A job

| Key | Meaning |
|---|---|
| `id`, `name`, `icon` | identity. `icon` is a Twemoji code point (`1f9f9` = 🧹) |
| `points` | stars. `null` = a grown-up picks at inspection |
| `room` + `cooldown_h` | a room: counts as clean for this many hours after it passes (default 72) |
| `only` | only these kid ids see it |
| `shared` | each kid does their own (organizing, "something else"): never "taken" by a sibling |
| `each_daily`, `each_days` | once per day per kid; `each_days: 2` = every other day per kid |
| `after`, `before` | open between these times of day, e.g. `"19:30"` – `"20:30"` |
| `bedtime_ok` | still allowed at bedtime (brush teeth) |
| `daily`, `weekly` | done for the day / week (`weekly: {"open_dow": 0, "due_dow": 4}`) |
| `daylight` | closed after sunset (needs Home Assistant's `sun`) |
| `dry` | closed while current weather/rain evidence says wet or is unavailable; automatically reopens when fresh evidence says dry |
| `once` | disappears after it passes once |
| `promote` | `true`: the job leads the kids' list with a gold border until it is gone, so a one-off gets seen. It blocks nothing |
| `on_demand` | hidden until a grown-up opens it (a button on the parents' page), e.g. laundry after running the machines; hidden again once it passes |
| `from`, `until` | ISO dates when it's available |
| `price_dates` | `{"2026-12-24": 8}`: a different price on one day |
| `slot` | `{"dow": 5, "time": "10:00"}`: one kid claims each week's slot ahead of time. Add `"every_weeks": 2, "anchor": "YYYY-MM-DD"` for every other week (the shared calendar below overrides it), and `"certify_after": "12:00"` so a grown-up confirms it happened (the kid's "I did it" goes to a grown-up's inspection; the confirm card is the fallback), and `"claim_days": 4` so kids only see and claim it that many days ahead |
| `ask_title` | `true`: starting it asks the kid to name it ("organizing rocks"); any job can be named with ✏️ while doing it |
| `bundle` | ids of rooms. Priced as the sum of those still dirty. `points` makes it a fixed price, and `together` means team only |
| `boost` | `{"pct": 25, "min": 3}`: a bundle is worth 25% more with 3+ dirty rooms |
| `propose`, `propose_max` | the kid suggests their own price |
| `surface` | a table or desk: never makes its room show dirty on a map |
| `map_rooms`, `floor`, `where`, `desc`, `desc_for` | where it is, and a description (`desc_for` = per kid) |
| `household` | for two-home families: the household id it belongs to, or `"any"` (homework, brush teeth). Default: the first household |
| `hidden` | resting, not shown |

Most of these can be set without editing JSON: **＋ New chore** and **Edit** on the parents' page open a form for the name, subtitle (`desc`), icon, stars, how it repeats (one time, back after N days, once a day per kid, any time, or only when a grown-up opens it), where, which kids, which house, and the dates, times, daylight, dry-weather requirement and length. The "Where" list comes from `house_tasks.floors` in house.json; picking a room also fills `floor`, and `map_rooms` when a robot-map room of that name is already in use.

### Envelopes (letters)

A job listed in `envelopes.chores` (e.g. a letter to a relative) gets extra steps before its "I'm done": the kid picks who it's
from and who it's to, puts an envelope in the printer (with an optional photo showing how), and taps **Print**. Chore Time
writes a one-page PDF and sends it to CUPS with `lp`. See the docstring at the top of `envelopes.py` for every key:

```json
"envelopes": {"printer": "Office", "chores": ["letter"],
  "lp_options": {"PageSize": "Env10", "InputSlot": "Manual", "MediaType": "Envelope", "orientation-requested": "4", "print-scaling": "none"},
  "return_address": ["1 Main St", "Springfield"], "senders": {"ava": "Ava Example"},
  "recipients": [{"id": "gran", "label": "Granny", "name": "Ann Example", "icon": "1f475"}],
  "to_address": ["2 Elm St", "Shelbyville"], "load_photo": "envelope-load.jpg"}
```

### Kids' calendar (which weekends they're here)

house.json `"kid_calendar": {"ics_url": "<private iCal address>", "with": "^Home"}`: an all-day event whose title
matches `with` means the kids are here that day. Slot chores (e.g. reading at a weekly service) follow it where it
has data, and their `every_weeks` rule elsewhere. Read every 6 hours into `kid_calendar.json` in the data folder.

The same calendar marks days with no school: an all-day event whose title matches `"no_school"` (default: holiday,
break, intersession, "no school", "off school", vacation) and not `"school_anyway"` (default: "last day", "resumes",
"first day"). An event that names a kid is that kid's day off only.

### School mornings ("Put on clothes!" by itself)

house.json `"dress": {"house_vacancy": "sensor.house_occupancy_evidence", "school_mornings": {"at": "05:30", "until": "07:30", "weekdays": [0, 1, 2, 3, 4],
"awake": "input_boolean.kids_awake"}}`: on a school day (one of `weekdays`, Mon=0, that the kids' calendar doesn't
mark as no school) the "Put on clothes!" switch turns on at `at` for the kids at this house (home switch on), and
off at `until` if a grown-up hasn't passed everyone yet. It is quiet: no spoken reminders, no chimes, and the
Hubs and TVs aren't taken over until the kids are up (`awake`: an optional Home Assistant switch that turns on
when the kids get up; otherwise when bedtime ends). Each kid starts their own race clock with Start on their
screen. Once a morning: a grown-up who
switches it off keeps it off until the next school day.

If `house_vacancy` positively changes to `vacant` (or `on` for a binary sensor) after a dressing session began,
the family has left: the gate and unfinished dressing-session state are cleared without awarding points or a
speed achievement. Set `vacant_states` to override those two accepted states.

### Two households

A child who lives in two homes can use Chore Time in both. Add `households` (the first is the default home of every job
and reward), give jobs and rewards a `household` (or `"any"`), and tell Chore Time where the child is:

```jsonc
"kids": [{"id": "zoe", ..., "where": {"entity": "input_boolean.casey_home", "on": "dad", "off": "mom"}}]
```

The child's board then shows that home's jobs and rewards plus the `"any"` ones, and the server refuses the others. Stars
are one balance across both homes. The other parent can sign in through Home Assistant: give their HA login a view with
the kids' screen locked to their child (`/local/<kids page>?kid=zoe`, served from Home Assistant's `www` folder) and limit
what that login may do with `home_assistant.user_kids` in house.json (`{"<HA user id>": ["zoe"]}`).

## house.json

Every section is optional. A missing section means that feature is off. `example-config/house.json` is a complete example.

| Section | Turns on |
|---|---|
| `home_assistant` | `url`, `token_file` (a long-lived token), plus entity names for the chore-time switch, the action relay and `sun`. `announce` = a TTS speaker for "five minutes left". `user_adults` maps HA user IDs to Chore Time grown-up IDs; sensitive parent-only TV pause/resume actions require this server-verified relay identity. |
| `spotify` | `exempt_rooms` lists physical room IDs where neither the chore-based Spotify wait nor the maximum-volume policy may pause, block, change playback, or replace a Chore Hub page with the music explanation. Home Assistant media enforcement must map speakers to these rooms and fail open for them. Optional `room_aliases` maps alternate receipt/display names to the canonical IDs (for example `{"master": "primary_bedroom"}`). |
| `adults` | per grown-up: `presence` entity + `home_state`, `notify` phone services, optional `buzz_notify` watch services, and optional fail-quiet `buzz_gate: {entity, states}` (the watch is contacted only in an allowed state; phone/dashboard requests remain available). The first one with `notify` is the lead adult |
| `quiet_hours` | `[{"weekdays": [5, 6], "until": "08:00"}]`: no pings before then |
| `hours` | `chore_start`, `chore_end` (hours the TV guard and Hubs are active), `bed_end` (overnight bedtime boundary; default 5) |
| `tvs` | per TV: `name`, `icon`, `ip`, `kind` (`sony`, `vizio` or other), `television`, `players`, `remote`. `finish_show: true` if its player reports playback position. `home_first` = a remote that must press Home before a cast (Vizio). List the TV's own Google Cast entity in `players` too: it is how the lock screen is recognised after a restart. Optional `rest` for a TV whose home screen should never be left showing: when the chore screen leaves it (chore time ends, the screen sat idle half an hour) `{"faults": "binary_sensor.x", "cast": "media_player.its_cast", "dashboard": "faults-path", "view": "a-view-path"}` shows that Home Assistant dashboard while the faults entity is on and switches the TV off otherwise; `view` is required and must be the path of a view that dashboard really has (there is no default view path, and a wrong one puts an error page on the TV), so without it nothing is cast and the TV goes off; `{}` always switches it off. Where something else in Home Assistant owns what that TV shows, use `{"faults": "binary_sensor.x", "event": "its_event", "event_data": {...}}` instead: while the faults entity is on that event is fired and the TV is left to the listener (the cast service answers yes even when the receiver ignores it; an owner can check the screen). Optional `plex_viewer` (`entity`, `apps` default `["com.plexapp.android"]`, `max_hold_s` default 120, kept within 30 to 900): a receipt sensor from Home Assistant about who is watching this TV's native Plex app. While that receipt says its guard is on, a bought show or movie clock waits until the buyer's own Plex profile is really playing, and a resumed reward gets its waiting seconds back once. Without the setting, in any other app, or with the guard off, nothing changes. See [the viewer receipt](#native-plex-viewer-receipt) |
| `display_taps` | optional, off unless set: `{"entity": "sensor.screen_tap_{id}", "event": "...", "words": "...", "valid_seconds": 120, "min_seconds": 5, "kinds": ["hub"], "pages": ["/"]}`. A touch on the kids' page of a configured room screen is published to Home Assistant as an unnamed observation: a timestamp sensor per screen (state = the time of the last touch) and, with `event`, an event, each carrying `schema`, `source` (your `words`), `room`, `floorplan_room` when the screen has one, `display_id`, `display_kind`, `observed_at`, `valid_until`. No kid, session, PIN or touched element goes into it. The time is good to a few seconds (the page sends its log every 3 s); at most one per screen per `min_seconds`. |
| `hubs` | per Hub: `ip`, `entity`, `room`, optional `floorplan_room`, `household`, and `from_h` (don't light it up before this hour, e.g. in a bedroom). `floorplan_room` is the stable map key when it differs from `room`. A physical Hub sends its current foreground child with its display-bound child credential; `sensor.chore_state.hub_child_sessions` exposes only the configured display/entity, child id/name, start and bounded observation/expiry times. Picker, lock, logout, invalid credentials, or a missing heartbeat clear the child; phones, HA previews, TVs and aliases cannot publish it. In a two-house family, a successful kid login on a household-labelled display immediately selects that house for 15 minutes and fires an expiring `chore_kid_display_presence` HA event with the kid, house, room and display id. |
| `trusted_display_proxy` | Optional identity recovery for a dedicated, LAN-only reverse proxy: `token_file` (mode `0600`), exact `peer_cidrs`, and optional `token_header`/`forwarded_header`. The proxy must strip client-supplied identity headers, inject the protected token, and put its observed client last in the forwarded list. Chore accepts only a forwarded address already configured as a Hub/TV, and uses it only for display UI/session behavior; loopback and grown-up authorization always use the raw TCP peer. Pin verified proxy `/32`s rather than a cluster-wide CIDR, revalidate after rescheduling, and prove forged headers and WAN/tunnel traffic fail before moving a display. |
| `peer_pin_reset` | Optional two-child PIN recovery across two fixed Hubs. `displays` names the two entries in `hubs`; `kids` lists eligible protected profiles; `adult` receives the placement warning. The child who forgot a PIN stays at one Hub while a different child unlocks their own profile at the other and continuously holds the help button while the first child privately enters the new PIN. Completion moves one existing point from the resetting child to the helper; it does not increase lifetime earnings. `valid_seconds` defaults to 300, `offline_seconds` to 8, and `hold_fresh_seconds` to 1.5. If either Hub stops heartbeating, recovery fails closed until both are online and the named adult physically checks their rooms from the inspection queue or actionable notification. A direct watch alert honors that adult's optional `buzz_gate`; the dashboard review remains visible meanwhile. This is a physical-separation safeguard, not proof against colluding children or compromised devices. |
| `launchers` | an HA `input_button` → `{ip, path}`: an on-demand "chore board" button |
| `casting` | `catt` path, `hub_volume` |
| `lights` | `chore_rooms`: job → `{modes: [input_select…], covers: [cover…]}`. `signal_bulbs`: room → `{bulbs, pick, pool, ref}` for the kid-colour bulbs |
| `arrival_grace_hour` | streaks skip days a kid was away (`home_entity` off). The day they come home after a day away also counts as away when they got home at or after this hour (default 19): too late for a job. A job done that day still counts |
| `access` | Who the port answers. Nothing here means `enforce`: the server answers itself (localhost) and the screens named in `hubs`, `tvs`, `display_aliases` and `kiosks`, by address, and nobody else on the network (they get 403; `/health` stays open). A grown-up's action needs more than the grown-up's name: it must come from the Home Assistant dashboard signed in as that grown-up (`home_assistant.user_adults`), or from a screen where that grown-up has just answered the "is it you?" notice, or from this machine itself. `allow`: extra addresses or networks let in like a screen (a tablet that is not a Hub). `grown_up_devices`: `{"jordan": ["10.0.0.20"]}`, that grown-up's own phone or computer, for a house with no Home Assistant; give those devices a fixed address. `mode`: `observe` answers everybody but writes each would-be refusal to the interaction log (`"src": "access"`, never the body), for trying the rule on a running house first; `open` is the old answer-anyone behaviour. Screens are known by address, so reserve their addresses on your router: a Hub that gets a new address is refused until `house.json` is corrected. A script of your own on the server signs its actions `"by": "agent:<name>"` (accepted only from the machine itself), so the history says a program did it and not a grown-up. |
| `demo_state` | a sensor name (e.g. `sensor.chore_demo_state`): publish a state for visitors' read-only demos. It is the made-up family from `tools/demo.py` (Ava, Max, Zoe), built once at start by `tools/export_demo.py --state-file` in a child process that gets none of this house's settings. Your own family's state is never an input, so nothing of it can reach a visitor. Live HA state is transported through Recorder-safe `_part_N` sensors and reconstructed by the screens; a static demo export may still put the full attributes directly on the named sensor. Open `kids.html?sandbox=<states url>` (a JSON of `{states: {sensor.chore_demo_state: ...}}`): the real screens, taps change only the page, and the grown-up button pretends to ask the watch, then opens the grown-ups' page in the same mode |
| `tidy_spaces` | floor-plan rooms and their robot/chore coverage. Published tidiness is ordered: `vacuum_unsafe` (rank 0), `vacuum_ready` (rank 1, set only by an accepted physical Clean-button or floor-plan vacuum request), and `adult_inspected` (rank 2, set by a passed room inspection or a grown-up's explicit mark). Both higher levels are vacuum-safe; lower-level evidence never demotes a current higher level. Reopening work, a camera hazard or a robot catch returns the room to `vacuum_unsafe`, and either safe level returns there when its `cooldown_h` expires. `workflow_state` independently reports `doing`, `paused` or `waiting`; it is not another tidiness level. An active room job is automatically abandoned without points after two continuous hours with no retained activity in any of its mapped spaces. Any room activity resets the clock; paused work is retained, and missing, stale, unknown or unavailable room telemetry fails safe by resetting rather than expiring the job. Legacy `state` remains during client migration. |
| `vacuum` | the robot's entities, `segments` (robot room → `chore`/`chores`, `mop`, `rooms`: the floor-plan rooms it really covers), person `sensors` per segment, `held_sensors` (those whose On holds for many minutes, like a thermostat's motion: they count from when they turned on, and not at all during a run, when the robot trips them), `entry_sensors`, `entry_doors`, `voice_volume`, night hours, `night_carpet_boost_off` (sends the robot's own `set_carpet_mode`; not an official integration entity). `approach_sensors` and presence-tracker `approach_rooms` are the earliest hints somebody may reach this floor: motion, uncertainty, an unavailable approach sensor, or an entry-door edge pauses an automatic run immediately and publishes `presence_pause_publish` (default `binary_sensor.<floor>_vacuum_presence_pause`) with stable `reason_code`, `reason`, `sensor`, `since`, and `observed_at`. Camera assist should turn off on that same fail-closed signal, before arrival, and re-enable only after it clears plus its own privacy checks. Goals: `schedule` (segment → `{"nightly_after": "19:00", "needs_dinner": true}`), `every_h` (default 72), `dinner` (`sensor`, `from`, `until`, `min_block_min`, `merge_gap_s`: dinner = one continuous stretch with at least `min_block_min` inside the window; people passing through look like short blips; `reopens`: jobs a detected dinner makes dirty that evening). Optional `map_select` + `map_name`: the robot's map picker and the map these segments are on; the status shows `map_selected` and `map_other` (set while the robot is on another map, whose room names differ). Your clean script should load the right map before sending rooms. `pin_map`: true puts a docked robot back on `map_name` whenever it sits on another map. `failed_start_backoff`: a run whose robot cleans for under a minute is a failed start (reported with the map it went back to); the autopilot then waits 2 h, 4 h, 8 h, then a day (false: retry every quiet window, e.g. while you fix the robot). Stray guard (always on): by the robot's own room name, time it spends in a held room it was not sent to is counted; past 3 minutes in one excursion or 8 minutes over a run it is sent home, the run ends `strayed: …`, automatic starts back off, and that target is held while the room it strayed into stays held (an explicit clean-now ignores untidy rooms as ever). `hold` (`{"why": "..."}`, or a list of them, each optionally with `from` and/or `until` as local ISO times such as `"2026-01-31T08:45"`): holds set by hand; a hold with no times stays until taken out, one with times opens and closes by itself; while one is in force the autopilot starts nothing by itself and the status reads `held: ` and those words (attribute `hold`); a person's clean-now is never held. `occupancy.robot_shadow` (`{"names": [...], "seen_by": [...]}`, opt-in): during a run, an unnamed track the presence tracker opens in the robot's room or the one next to it does not pause the run when nothing that sees only people has stirred on the floor since a minute before it began (every other person sensor off and unchanged, every entry door shut and unmoved); `names` are the tracker's names for an unidentified track, `seen_by` the sensors known to report the robot; it never lets a run START (`robot_shadow` is logged once per room per run). A robot sent home that is still not on its dock ten minutes later is reported: the status sentence says so with where it is believed to be, and `not_home` is logged once. With `locator_sensor` and a room-outline fit, the autopilot also learns the way the robot really goes: during every run it keeps the trail of rooms the floor drawing puts the robot in, files one line a run in `vacuum_auto-routes.jsonl`, and for runs to a single room counts the other rooms crossed (status `routes_seen`). After three runs to a room, a room it crossed on at least half of them holds that room while it is itself held (`learned_route` on the segment, with the counts in `why`); this only adds holds to what the passage graph already gives. `evening_hold` (`{"when": "binary_sensor.x", "sun": "sun.sun", "until": "23:00", "why": "words for the status"}`, optional `from`, default noon): while `when` is on, and with `sun` only once the sun is down, the autopilot starts nothing by itself until that time, for a house whose lamps are busy with something else in the evening, so vacant-floor cleaning waits for good light. Rooms queued for the next vacancy wait too; an explicit clean-now job is never held, a run already under way goes on, and an unreadable entity holds nothing. The status says `waiting until 23:00: ...` and carries `evening_hold_until`. `progress`, `clean_time`: the robot's own % done and seconds-this-clean sensors, shown in the status with the battery. While the robot reports `mapping`, the autopilot sends it nothing at all. The status sensor's `why` is always a sentence (what it waits for, what it's cleaning and how many rooms are left, why it paused or won't start, a clean started by hand), with `last_run`, `backoff_until` and a `heartbeat` so its timestamp moves every 5 minutes. `explore` (`{school_from_h: 15, free_from_h: 9, until_h: 19}`): a tidiness check. While the kids are here today and tomorrow (kid calendar), at least one is home, and it's the afternoon on a school day or from the morning on a day off, not past `until_h` or bedtime, the robot explores the vacuum-unsafe rooms that nothing else holds back, at most once a day, under the same empty-floor rule. If it gets stuck, the room is confirmed vacuum unsafe and the kids rescue it (`vacuum_help`). The status and the room panel say why. `room_requests`: a helper holding `{segment: epoch}` for rooms a grown-up queued to clean when vacant; these run at the next vacancy even with the autopilot switch off, which governs only the autopilot's own runs. Optional `route_evidence_sensor`: a richer live locator carrying `source`, `robot`, numeric `confidence`, `observed_at`, and `expires_at`. Fresh `map`/`position`/`fused` evidence at or above `route_evidence_min_confidence` (default 0.5) can safely name the current route when the legacy room enum is unknown. If a room appears only after a request run pauses and disappears again on motion, Chore allows at most `route_resume_limit` attempts (default 1), persists that cap across restarts, and forgets the flap only after `route_stable_s` (default 60) of reliable moving evidence. Every occupancy, tidiness, route, map and robot-fault gate is still rechecked; a native robot fault forbids both resume and timeout-docking commands `summon`: `{"x": 30100, "y": 24200, "name": "Den"}`, a spot in the robot's own map coordinates where a grown-up can reach it to change a brush or a filter. The button API gesture `summon` (no rooms) sends it there with `roborock.set_vacuum_goto_position`; it does not clean on the way and then stays put, and nothing the autopilot does starts it or sends it home until the grown-up has sent it back to its dock. The autopilot sensor's `summon` attribute says `state` (`none`, `coming`, `ready`), a `text` for a dashboard ("Robot is coming to the Den", "Robot ready in the Den"), `can_summon` with `why_not`, `last_reply` and `last_reply_at` (the answer to the latest press, for a screen that cannot read the reply itself), and `last_problem` when it did not get there. A working robot is not called over. |
| `robot_locator` | per robot vacuum: `room_sensor` (the integration's current-room sensor) and `publish` (a sensor to create). Learns room outlines from the robot's position while it cleans, then reports its room any time, including while it heads home or is lost, when the integration's own sensor is frozen. Off-cleaning it reads `unknown` unless a position from the last minute places it in one learned room (never the frozen map room, an old fix, an unlearned spot or a tie); attributes `observed_at`/`expires_at`/`why`, re-sent every 30 s. Optional `dock_room`: the room while docked. Fusion: every live source is evidence of the robot's room: its map room, learned position, room `motion` sensors (`{sensor: robot room}`), `cameras` motion/sound events, numeric `audio` changes, and distance `radars`, plus a grown-up's word (`POST /api/robot_seen {vacuum, room, by}`). Configure retained presence as `occupancy: {sensor, floor}` and display-name-to-occupancy-id `room_ids`; sensor activity is attributed to the robot only when its current estimate is that room and retained occupancy says that room is clear (old occupancy publishers fall back to floor vacancy). Each `radars` entry needs `room`, drawing origin `x`/`y`, `direction`, optional `px_per_inch`, optional entity overrides, and optional distance-selecting `bearings`; each `audio` entry needs `room` and may set `min`/`delta`/`max_age`. Set `requires_independent_position` to accept audio only beside a fresh native coordinate, and `corroborate_only` to let it train and strengthen another source without ever creating a room estimate alone. Trust is learned from known-answer moments and decays by age. A confident estimate teaches the outlines. Published: `fused_from`, `confidence`, `evidence`, `reliability`; `explain_schema: 1` and `explains` map attributed sensor entities to `robot`, capture `observed_at`, `valid_until`, 0–1 `confidence`, room/kind, the estimate's `location_source`, and whether a time-matched `independent_position` came from `native_navigation` or `visual_robot` (`position_source`/`position_at`). Consumers must compare capture/expiry rather than the later sensor `published_at`, and should not suppress independent person/face/door evidence. `plan_x`/`plan_y`/`plan_source`/`plan_at` provide a drawing pin. Private training rows pair sensor readings with fresh robot-map coordinates; radar pairs train a bounded affine map-to-drawing transform, but learned pins remain disabled until at least six samples from two sensors span a real two-dimensional area. `motion_when` (the autopilot status sensor): motion during an autopilot run still teaches outlines, confirmed a minute later. Drawing position, per robot: `plan_rooms` (`{robot room: [x0, y0, x1, y1]}`, an outline `[[x, y], ...]`, or a list of outlines for a room drawn in parts) fits the robot's map to the drawing from whole rooms, the floor learned in each against its outline both ways round, so stray cells cannot shrink it (`plan_source: room_outlines`; kept with the learned map, redone every few hours); `plan_floor` bounds the floor; `dock` (`[x, y]` on the drawing) places a docked robot, and `plan_model.dock_error` is how far the fit, which never saw the dock, puts it from there. Nothing is drawn unless `plan_fit_min` (0.7) of the learned floor falls in its own room. `plan_room` is the room the drawing puts the position in, which can differ from the state: the robot's rooms are its own division of the floor. `activity` (`{name: entity}`) publishes what the robot is doing with every reading. `energy` (`{entity: room}` or `{entity: {room, rise, baseline}}`): a level that rises in a room while a moving robot is in it, such as a presence radar's energy number below the point where it reports a person; with the room clear of people it is evidence the robot is there even against the robot's own position, its resting value is learned while the robot is home, and when a robot whose position froze stops, the room it was last placed in this way is carried (`source: carried`, `carried_from`) until its position moves or it is home. The robot's own word is an interpretation: `independent_confirmations` and `disputed` say whether anything else has confirmed the room at that spot (confidence at most 0.6 unconfirmed, 0.3 disputed), `still_s`/`stalled`/`position_suspect` flag a position that stopped moving while it cleaned, and `corrections`/`correction_misses` count what people corrected (`POST /api/robot_seen` also takes `at`, an epoch up to 30 min back). `levels` (`{entity: label}`): the same kind of number with no room assigned (a radar energy, a sound level; a reading whose `valid_until` attribute has passed is skipped; `{entity: {"label": ..., "mute": [entities], "mute_s": 30}}` leaves the level unread while a named entity is opening or closing and for `mute_s` after its last update, for a shade moving in front of a radar); its habit (how often it reads raised with the robot's position in each two-metre block of its map) is learned from runs on an empty floor, and when it reads raised for minutes while the robot claims blocks where, over at least two runs, that level has all but never read raised (each sample judged by its own block), the robot's POSITION is doubted (`contradicted_by`, `contradiction`, `position_suspect`, confidence at most 0.3): nothing is drawn or taught from it, the autopilot's fault sentence says so, and the doubt stands until that level reads its usual way again, the robot is home, or half an hour passes. Learned cells lying far outside their own room's outline are left out of the fit (`left_out` in the published fit; they stay in the map), and every cell keeps the first and latest day it was learned (`_when` in the map file). A level may name the detector it stands for (`{"label": ..., "explains": "binary_sensor...", "kind": "radar"}`): when that detector rises while the moving robot is, within seconds of the rise, in a block where the level, or the detector itself when it is listed as a level too (an on/off entity: raised is on), has a record of responding to the robot (3 raised samples of 20 or more), an `explains` row is published for it from the robot's own position, whatever room either is named for; its `confidence` is the plain share of samples read raised there. `in_view_of` lists the levels that, by their own record, usually read raised with the robot in the block it is in now (for whoever must tell a robot from a person). Each outing is scored (`last_run`, `runs_kept`; the last 30 in `_runs` of the map file): minutes out, and the share of that time the robot was placed in a room at all, drawn, placed on its own word, placed by something else, carried, doubted; minutes by room; what contradicted it; what people corrected. `python3 tools/robot_map.py DATA_DIR` pictures the learned rooms |
| `vacuum_more` | more robots, each its own autopilot: a list of house.json section names shaped like `vacuum` (e.g. an upstairs robot), each with its own `publish` sensor, `log_src` and state file. Optional on any robot section: `occupancy` (`sensor`, `floor`, `seal`: floor vacancy from a people tracker instead of motion sensors; fails closed when stale or the roster is incomplete. When its fresh vacant floor also carries numeric `settled_elsewhere_since`, an ordinary automatic or Clean-when-vacant start needs ten minutes of measured continuous floor clearance instead of 20; the field selects only the threshold and never supplies elapsed vacancy time. Missing, stale, ambiguous, occupied or malformed evidence retains 20 minutes. An occupied room whose door contacts all read closed is skipped instead of waited for), `guest_switches` (segment → switch: skip while a guest stays), `room_level_requests` (default false: nothing vacuums a floor anyone is on unless commanded with Clean now; a Clean-when-vacant request waits for the whole floor to be empty and, like any run, pauses and docks when someone comes onto the floor. True: such a request may start with people elsewhere on its floor once its room, open neighbours and route have been clear 20 minutes), `untidy_blocks` (vacuum-unsafe rooms wait until at least vacuum-ready and are never crossed on the way to another room; no tidiness-check probe enters one), `dock_segment` (the segment the dock sits in; with a validated passage graph every route the robot could take from its dock is checked, because the robot picks its own way: a room is held when any possible way crosses a vacuum-unsafe, guest, sleeping or job-in-progress room, the dock's own room included, or when no way through known-open passages avoids one. Only a door the people tracker trusts as shut removes a way; rooms sent together are split when a way between them is not clean. The status publishes `route_dock` and `route_faults`: vacuum-safe destinations held because the way crosses a vacuum-unsafe room, each `{segment, spaces, names, dock, reason: dirty_path_unavoidable | unsteerable_route_risk, blockers: [{segment, spaces (the vacuum-unsafe tiles), names, unavoidable}], why}`, where `names` are the house's own `tidy_spaces` names for those ids), `smart_mode` (`always` or `day`: the robot's own automatic vacuum/mop choice per room; nights keep the quiet tiers), `tvs` (which TVs count as someone here; `[]` none) |
| `vacuum_help` | robot hero jobs that open by themselves (`vacuum_help.py`). Per robot: `id`, `name`, `floor`, `error` (the vacuum-error sensor), optional `dock_error` and `water` (binary sensors, On = change water), `room` (sensors to read the robot's room from, first known wins) and `rooms` (robot room → `tidy_spaces` ids). A stuck robot (brush or wheels jammed, trapped, stranded...) opens "Rescue *name*!": free it, press Home (or carry it to its dock), and, when it got stuck on something, tidy at least part of that room; the room is marked vacuum unsafe at once; the inspector adds stars for the part tidied, which come off the room's own job. An empty clean tank or full dirty tank opens "Fresh water for *name*". Worn parts, filters, the dust bag and other dock upkeep never open a job. Each opens with a one-time price (`points.rescue`, `points.water`), so it arrives as BIG NEWS; none open at bedtime; a job nobody took closes 15 min after the robot is fine again. Per robot, optional `sensors_left` (the robot's sensor-cleaning time-left sensor), `sensors_reset` (its reset button) and `sensors_photo` (a picture in data/photos showing what to wipe): when the reminder reaches 0 a trusted, quick *Clean the robot's sensors* job opens (`points.sensors`, default 2). The kid confirms they wiped every spot, gets the stars without an inspection, and the robot's reminder is reset. A reminder reset somewhere else closes the job and ends an in-progress copy without awarding stars. Any chore can be trusted like this (`trust: true`, optional `confirm` question) |
| `room_eye` | cameras that learn what each room looks like tidy (`room_eye.py`, needs numpy + Pillow). `capture_url`: a camera service (`GET /cameras` → `{camera: {on, inspection_allowed, robot_position_allowed}}`; `POST /capture {camera, purpose}` → one JPEG with an `X-People` count, or 409 when that purpose is private/off). Both calls send a bearer read from `capture_token_file` (default `~/.local/share/chore-lane/room-eye-capture.token`). Permission is rechecked before changing lights or shades; unknown or private leaves the room untouched. Generic learning requires `on`, inspection wake-ups require `inspection_allowed`, and surveyed robot-position captures require their narrower `robot_position_allowed`; none implies another. A `visual_robot` entry without `floor_reference` runs in calibration-only mode: it retains a bounded private set of explicitly people-free frames paired within four seconds with independent native navigation, rechecking purpose permission, robot activity and map after the coordinate fetch. These samples use a separate journal and cannot feed the locator; install a reviewed floor reference only after a natural pass verifies that the detected floor patch and native robot movement agree. `cameras`: per camera, `spaces` (tidy_spaces it sees), `lights` (lights snapshotted, turned full white for the picture, then restored from the snapshot), optional `motion` (a binary sensor) and `robots` (vacuum → the robot's room name for this view). Only while a camera is on: every `every_h` (4) it takes a picture and, once it has adult-inspected tidy references, marks its rooms vacuum unsafe when enough changed (live); a grown-up's inspected/unsafe click on those rooms adds a labelled picture (now, or at the camera's next on-window); its first 3 pictures of each kind may be labelled by adult-inspected or explicit-unsafe map evidence; vacuum-ready, expiry and unconfirmed state never teach a visual reference. Changed spots queue for a grown-up's label (`GET /api/room_eye`, `POST /api/room_eye/label {id, name, hazard, by}`); "not a hazard" spots are ignored from then on, hazards are named in the room's note. Motion while a floor's robot is out teaches the robot locator. Automatic samples require an explicit `X-People: 0`; positive or unknown counts are never kept. Only grown-ups' labels are used as evidence. Optional `inspect_shots` (`{unless_home: [grown-up ids], keep_days: 14, media_dir, media_source}`): when a kid claims a job in a room a camera sees, and again when they say it's done, the camera service is asked to `wake` the camera for one picture only when `inspection_allowed` is explicitly true, with the room's lights full white and its `shades` (per camera) open, all restored after. Never while a grown-up in `unless_home` is home. The grown-ups' inspection shows the pair. `media_dir`/`media_source`: a Home Assistant media folder for the HA copy of that page. Pictures are deleted after `keep_days` |
| `grocy` | `url`, `key_file`, `freezer_location`, `requesters`: Grocy as the master chore list. Also starts the grown-ups' side (`house_tasks.py` → `sensor.house_tasks`): due grown-up chores, open tasks and batteries to replace. Run `tools/grocy_userfields.py` for the userfields: on chores and tasks `ctx_show_on`, `ctx_show_when`, `ctx_done_when` (Home Assistant conditions such as `sensor.dryer = off and person.jordan = home`, or clock tests `now.hour >= 17`, `now.weekday >= 5`, or another task `task.12 = done`); `ctx_group` gives related jobs one heading and keeps them together; on batteries `ha_entity` (the device's battery sensor(s)) and `ha_low` (replace at or below; negative = registered but not watched). `ctx_rooms` on chores and tasks: where it is done (a checklist built from house_tasks.floors). `review_category`: a task category used as an inbox (counted, not listed) |
| `house_tasks` | `floors` (floor → rooms), `displays` (screen id → its room), `per_display` (default 6): each screen ranks the grown-ups' jobs for its own room (overdue first, then due today, then undated; the screen's room, then its floor, ranks up). Published in `sensor.house_tasks` → `displays`. `todo_entity` (e.g. a Local To-do list `todo.house_jobs`): kept in step both ways, so ticking it in the HA app or by voice through Assist ("add … to house jobs", "complete …") reaches Grocy |
| `dashboard_mirror` | keep a grown-up's own HA dashboard in step with chosen views |

### Home Assistant pieces you create

- `input_boolean.chore_time`, `input_number.chore_time_hours`: chore time, visible in HA.
- `input_text.chore_action` (max 255): HA dashboards send actions through it.
- Light-mode `input_select`s per room, if you use `lights` (your own lighting automations decide what "white" means).
- For the vacuum: `input_boolean.vacuum_autopilot` (the on/off switch) and `input_boolean.vacuum_autopilot_active` (on while it drives, so your own automations can stand down), plus a script that starts room cleaning by name (see `contrib/`).

Chore Time publishes `sensor.chore_state`, `sensor.chore_points_<kid>`, `sensor.chore_lights` (which bulbs carry a colour, so your lighting can skip them) and `sensor.vacuum_autopilot` (every room's vacuum decision and why).

### Physical vacuum buttons

Home Assistant can append a physical button selection to a robot's durable, per-floor FIFO with
`POST /api/vacuum/button` and JSON `{floor, gesture, rooms, request_id}`. `floor` is the configured
vacuum floor, `gesture` is `single`, `double` or `long`, `rooms` contains exact segment names, and
`request_id` makes retries idempotent. Send the contents of `vacuum-button.token` in the
`X-Vacuum-Button` header; requests fail closed when the local token file is missing. The response is
`{ok, action, rooms, why}` and always lists the exact accepted segments, including for whole-floor mode.

What a press means while the robot is idle:

| gesture | effect |
|---|---|
| `single` | marks its rooms "clean when vacant" (`queued_when_vacant`). It never starts a clean: pressed again on a room that is already marked, the room stays marked and the reply says `already queued for the next vacancy` |
| `long` | marks every accessible allowed room of the floor the same way, and likewise never starts a clean |
| `double` | the one deliberate "clean now": its rooms go straight into the immediate queue (`clean_now_queued`), marked or not |

Any of the three while that robot has committed or preparing work cancels the work and sends the robot home
(`cancelled_and_docking`). Each accepted press also confirms its rooms vacuum-ready. The queue never preempts a
clean already in progress, a paused/returning robot, or a recharge or mop-wash dock break; it waits for
confirmed completion before starting the next item and survives an app restart. Rooms already active
or queued are deduplicated while still appearing in the response. A long press leaves out rooms that
are untidy, blocked or under a standing exclusion, and names them in `why`.

### Spoken announcements

`house.json` → `home_assistant.announce`: `tts` (a TTS entity) and `speaker` (a media player). If the speaker
plays only a chime and no voice (it can't fetch Home Assistant's own TTS links, e.g. a Music Assistant player
that can't resolve HA's internal hostname), add `"media_base": "http://<HA address the speaker can reach>:8123"`:
Chore Time then makes the audio itself and plays it from there. VR warnings are said twice.

## Native Plex viewer receipt

Optional, per TV (`tvs.<id>.plex_viewer`). Home Assistant decides who is watching and publishes a receipt
sensor; Chore Time only reads it.

What Chore Time publishes for every TV, in `tv.tvs.<id>` of the state:

| field | meaning |
|---|---|
| `reward_owner` | whose turn the TV is: `{session_id, reward, buyer, state, expected_kids, kinds}`. The running session (`state: "active"`), else the oldest waiting purchase (`"waiting"`), the one whose clock starts next. Absent when no show, movie or games purchase is running or waiting |
| `reward_audiences[].buyer` | the child who originally bought that session, for `active`, `waiting` and `paused` rows. It comes from the purchase records, survives a late joiner, a pause and a resume, and is `null` when the records do not say. `expected_kids` is in family order and says nothing about who bought |
| `reward_audiences[].purchased_at` | when the session was bought (`active` and `waiting` rows) |
| `saved_rewards[].buyer`, `paused_reward.buyer` | the same buyer on a banked reward |
| `plex_viewer_hold` | only while a clock is waiting: `{session_id, since, until, reason}`. `reason` is `playback` or `profile` (the receipt names this session), `other_playback` (someone else's verified playback), `other_session` or `stale_receipt`. `until` is `null` for the first three; for the last two it is when the bounded wait gives up and the clock starts |

What Chore Time reads from the receipt sensor's attributes:

| attribute | type | meaning |
|---|---|---|
| `enabled` | JSON `true`/`false` | the switch: `true` while the guard is on. Anything else: no wait at all |
| `valid_until` | number, epoch seconds | the receipt is fresh before this time. Lapsed, missing, not a number or more than a day ahead: not fresh |
| `reward_session` | string or `null` | the `session_id` the receipt is about |
| `expected_profile` | string | the Plex profile that should be watching |
| `observed_profile` | string | the Plex profile actually seen |
| `playback_verified` | JSON `true`/`false` | `true` once the expected profile is really playing |
| `managed_reward_cast` | JSON `true`/`false`, optional | `true` while Home Assistant itself is moving this `reward_session` onto the TV's own Plex Cast receiver. Only then, and only for that session, does Cast in front count like the native app. Any other casting keeps its ordinary behaviour |

The sensor's state may be any text except `unknown` and `unavailable`. With one of `apps` in front on that TV
(or Cast in front with `managed_reward_cast` for this session) and a `show` or `movie` whose turn it is, a
guard that is on is read like this:

| the receipt | the clock |
|---|---|
| fresh, names this session, `playback_verified` is `true` and `observed_profile` equals a non-empty `expected_profile` | starts (a resumed reward restarts with its full saved time) |
| fresh, names this session, not verified yet (the picker, a profile switch) | waits for as long as the receipt stays fresh and keeps naming the session |
| fresh, `playback_verified` is `true` for no session or another one (someone else is watching) | waits the same way; that programme is never taken as the buyer's |
| fresh, about nothing or another session, nothing verified; or not fresh | waits for `max_hold_s` in total, counted only while waiting in front of Plex, then starts as it always did |

Nothing queued behind a waiting session starts ahead of it. A purchase that never starts still lapses 90
minutes after it was bought, as before. The TV guard looks every two seconds; renew the receipt before
`valid_until`, because a receipt that is not fresh only earns the bounded wait.

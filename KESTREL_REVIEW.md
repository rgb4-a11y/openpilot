# Kestrel in the car: review brief

Branch `kestrel` on `rgb4-a11y/openpilot`, built on `master-hkg-torque` (commit 22699bc).
Three commits: 8425abc (feature), f51abdd (wake word model), 4810024 (Speaker Gate format fix).

**What to do:** review this branch hard before it goes in the car. Find bugs, safety holes and
anything that would break on a comma four. Fix what is clearly wrong, test it, and list anything
that needs Rich's call. It has **never run on the device**. Everything below marked UNVERIFIED is a
guess until it does.

## What it does

Rich says "Hey Kestrel" in his 2024 Sonata N Line. The comma wakes on the device, streams his request to
Kestrel, his house assistant on Home Assistant (skynet), and plays her reply through the comma
speaker. She can do anything she does in the house (lights and so on). She can also change cruise
**set speed** and **following distance** (openpilot's driving personality) by voice, each after a
spoken "yes".

```
micd rawAudioData (16 kHz int16)
  -> kestreld: microWakeWord "Hey Kestrel" (on device, vendored)
  -> HA websocket assist_pipeline/run, stt only, Kestrel pipeline (stt.speaker_gate)
  -> gate.py check on the comma
  -> speech.parse_speed?
       yes: "Okay, setting the speed to 62." -> memory param KestrelSpeedRequest
            -> card (VCruiseHelper) -> voice_speed.evaluate() accepts/refuses -> KestrelSpeedAck
            -> card steps there, 5 mph a second, while kestreld listens (since 2026-12-27; before, she
               asked and waited for a yes): silence or "yes" = carry on, "no" = back to the old speed
               ("undo"), "no, 65" = go there instead, words Speaker Gate withheld or that make no
               sense, or a dead mic or network = stop where it is ("hold")
  -> speech.parse_personality?   (added 2026-12-11)
       yes: "Okay, following distance relaxed." -> KestrelPersonalityRequest
            -> selfdrived (next to the distance button) -> voice_personality.evaluate() -> KestrelPersonalityAck
            -> listen for a no or a correction, the same way
  -> neither: assist_pipeline/run intent only (text) -> reply text
  -> POST /api/tts_get_url (wav 16k mono) -> /dev/shm wav -> KestrelSay -> soundd mixes it in
```

The turn is split into STT, then text, so the car can catch speed commands before Kestrel sees them.
Because of that split, **the comma has to enforce Speaker Gate itself**. Otherwise the text half would
bypass it.

## Hard requirements: verify each one

1. **The car can only be reached through set speed and following distance.** kestreld must never
   touch steering, braking, lane changes or anything other than `v_cruise_kph` and
   `LongitudinalPersonality`. Grep for anything else.
2. **Every rule that decides whether speed changes lives in `voice_speed.evaluate`, in card.**
   Rules: openpilot longitudinal on its own set speed (non-PCM branch only), engaged, request under
   3 s old and used once, target within [v_cruise_min, 85 mph], and refused on any frame where a cruise
   button is active. There is no limit on the size of a change since 2026-12-27 (Rich's call): card
   steps to the target 5 mph at a time, one step a second, and a cruise button, disengaging, or any
   other change of the set speed ends the climb for good (`VoiceSpeed.climb`). kestreld's own pre-checks are
   only there for friendly speech. They are not the safety layer.
   Following distance works the same way: every rule lives in `voice_personality.evaluate`, in
   selfdrived. Rules: openpilot longitudinal (the distance button's own condition), request under 3 s
   old and used once, target one of aggressive 0 / standard 1 / relaxed 2, refused on any frame with
   a distance-button event. Engagement is not required, as for the button. A change raises the same
   `personalityChanged` alert as the button.
3. **Speaker Gate fails closed.** Only Rich may command her. Anyone else gets total silence, and that
   includes the "yes" that confirms a speed change. The real Speaker Gate contract was read from live
   pipeline runs on 2026-12-08: Rich's words come through as **plain text**. Anyone else's words are
   **withheld** and replaced by a marker only, e.g. `⟪speaker:unknown:0.44⟫`. gate.py refuses any
   marker for a speaker not on the allow list, and refuses empty text. Check this against Speaker
   Gate's real source on the HA box if you can reach it. If Speaker Gate ever passes untagged text for
   a non-Rich voice, the car is open. **This is the most important thing to confirm.**
4. **The pipeline is pinned** to Kestrel's id `01m0bpdn1ydgwnejcyxywxqwmv` (KestrelPipelineId
   default), so changing HA's preferred pipeline cannot route the car around stt.speaker_gate.
5. **Safety alerts always win the speaker.** Kestrel is ducked to 0.25 while an alert plays, and never
   replaces one.
6. **Off by default.** KestrelEnabled defaults to 0, and the process only runs onroad, in a car, with
   it on.
7. **Never crash card or soundd.** All Kestrel code in those processes must be exception-safe and
   cheap.

## Files

| File | What it is |
|---|---|
| `openpilot/sunnypilot/kestrel/kestreld.py` | Main process: wake loop, turn thread, speed confirm flow, earcons |
| `openpilot/sunnypilot/kestrel/ha_client.py` | HA websocket pipeline client + TTS over REST |
| `openpilot/sunnypilot/kestrel/gate.py` | Speaker Gate check (fail closed) |
| `openpilot/sunnypilot/kestrel/speech.py` | Pure parsing: speed and following-distance commands, yes/no, number words |
| `openpilot/sunnypilot/kestrel/voice_speed.py` | Card-side speed fence (`evaluate`) + `VoiceSpeed` poller |
| `openpilot/sunnypilot/kestrel/voice_personality.py` | selfdrived-side following-distance fence (`evaluate`) + `VoicePersonality` poller |
| `openpilot/selfdrive/selfdrived/selfdrived.py` | Hook: VoicePersonality right after the distance-button handling |
| `openpilot/sunnypilot/kestrel/voice_channel.py` | soundd mixer channel for her voice |
| `openpilot/sunnypilot/kestrel/wakeword.py` | microWakeWord wrapper, loads vendored libs by `platform.machine()` |
| `openpilot/sunnypilot/kestrel/models/hey_kestrel.*` | The house's own Hey Kestrel model (cutoff 0.9, window 5) |
| `openpilot/sunnypilot/kestrel/tests/test_kestrel.py` | 46 unit tests (parsing, gate, fence) |
| `openpilot/third_party/kestrel_ww/aarch64/` | Vendored pymicro-wakeword 2.5.0 + pymicro-features 2.0.2 (`.so` force-added) |
| `openpilot/selfdrive/car/cruise.py` | Hook: VoiceSpeed after `_update_v_cruise_non_pcm` |
| `openpilot/selfdrive/ui/soundd.py` | Hook: mixes VoiceChannel into the output callback |
| `openpilot/common/params_keys.h` | 16 new Kestrel keys (incl. `KestrelPersonalityEnabled/Request/Ack`) |
| `openpilot/system/manager/process_config.py` | `kestreld` process, gated by `kestrel()` |

## Specific things I am unsure of: check these

**card / cruise.py**
- `VoiceSpeed.update` reads `/dev/shm/params` at 10 Hz inside card's 100 Hz loop. Is that cheap
  enough, and is `Params("/dev/shm/params")` the right way to get memory params on this sunnypilot
  version?
- `buttons_active` uses `CS.buttonEvents` + `button_timers`. Is that the right "driver is touching
  cruise" signal for HKG CAN-FD?
- The voice value is set after `update_speed_limit_assist_v_cruise_non_pcm()`. Can speed limit assist
  or the next frame immediately override it? Does rounding to 0.1 kph display correctly as whole mph
  (IMPERIAL_INCREMENT)?
- The hook is only in the non-PCM branch. Confirm that is exactly "openpilot longitudinal with its own
  set speed" for this car.

**soundd**
- `VoiceChannel.mix` runs in the sounddevice callback thread, while `poll` runs in the main loop.
  Check for races on `self.audio`/`self.pos`.
- `alert + voice` is clipped to [-1, 1]. Check that the output volume scaling and `current_volume`
  still behave.
- Does mixing a second source break the SPL/volume logic?

**kestreld**
- It runs one worker thread per turn, with the main thread draining rawAudioData. Check the lock
  around `audio_q` and the `need_wake_reset` handoff.
- `play()` sleeps for the WAV's duration so the mic stays deaf to her own voice. Can her voice still
  false-wake her, or leak into the confirm STT?
- In `ha_client.transcribe`: the end-of-audio frame, the 12 s cap, and behaviour if `run-start` never
  arrives. Does the 0.05 s recv timeout busy-loop too much?
- Errors: every failure should play the offline tone and return to idle. Check that nothing can
  leave the state stuck.
- /dev/shm WAV files are never deleted. Add cleanup.
- `IsMetric` is read once at startup.

**Home Assistant side (UNVERIFIED against real HA)**
- `assist_pipeline/run` with `start_stage: stt, end_stage: stt`, binary frames prefixed with the
  handler id, then an empty frame to end. Shapes were copied from HA's protocol and tested only
  against a fake server.
- `tts_get_url` with `options.preferred_format: wav` + `preferred_sample_rate: 16000`. Does this HA
  version convert? The Kestrel pipeline's TTS shows as `tts.kokoro` with voice
  `en-US-Ava:DragonHDLatestNeural`. Confirm passing that voice through is right.
- The text half runs as the HA user who owns `KestrelHAToken`. glados_conversation only lets Rich's
  and Kestrel's own HA accounts instruct her by text, so the token must be Rich's.
- Speaker Gate enrollment is per mic. The comma's mic may score Rich below threshold, so expect silence
  until it is enrolled.

**Device (UNVERIFIED)**
- The vendored wake word libs need glibc ≥ 2.34 and Python 3.12 on AGNOS. They have never been loaded.
  The safety checker in my session blocked loading the downloaded `.so` files even on x86, so the
  first test of the wake word is on the comma.
- CPU cost of microWakeWord on the comma, alongside modeld.
- Does the comma install from `installer.comma.ai/rgb4-a11y/kestrel` include the force-added `.so`
  files?

## What was tested

- `pytest openpilot/sunnypilot/kestrel/tests` passes 46 tests: speed parsing (and non-speed phrases
  like "turn the speed of the fan to 3"), yes/no, the gate using the real Speaker Gate shapes, and
  every fence rule.
- End-to-end, `kestreld.Kestrel.turn()` was run against a fake HA (aiohttp, real message shapes) with
  the real `evaluate()` acting as card. Results: lights request goes through; unknown speaker gets
  silence; empty audio gets silence; speed yes sets 62; speed no leaves it; a stranger's "yes" leaves
  it; 90 mph is refused; disengaged is refused; HA offline plays the tone and returns to idle. This
  harness is not in the repo. Rebuild it if useful.
- 2026-12-11, following distance: the suite is 138 tests (Windows venv, stubbed Params). New: distance
  phrases and near-misses ("is there more room in the garage", "back off the volume"), every
  `voice_personality.evaluate` rule, the poller never raising and using an id once.
  `Kestrel.personality_turn` was run against a fake car side: yes sets it, no plays the cancel tone,
  a stranger's yes is refused, already-at-the-end and stock longitudinal are refused in speech.
- Not tested: anything on the device, real HA, the wake word, or audio playback.

## Setup once the code is right

1. Create a long-lived access token for Rich's HA account.
2. On the comma: write it to `KestrelHAToken` and set `KestrelEnabled` to 1.
3. Install with `installer.comma.ai/rgb4-a11y/kestrel`.
4. First drive checks: wake word recall with road noise, Speaker Gate score from the comma mic,
   latency over the phone hotspot, and one confirmed speed change at low risk.

## Out of scope for v1, do not add

- Voice lane changes. Rich wants these eventually, once trust is built, and they must fire the real
  blinker.
- Bluelink actions.
- Anything on a Chestnut.
- Since 2026-12-27 car commands are also taken in follow-ups, not only the first thing said after the wake word (Rich: "if I'm talking there, I'm definitely in my car"). Speaker Gate still has to be on, and the same checks in card apply. What the comma doesn't recognise goes to the house with "[from the car] " in front.
- Since 2026-12-27 engaged lane lines and the wheel are the KITT red (232, 28, 12), close to the critical alert red (Rich's choice). Alerts still hide Kestrel and keep their own box, words and sound.
- The Kestrel screen reskin (warm amber/rose, an animated round shape). That's next, separately.

## Added 2026-12-14: bench mode, "mark that", "why did it let go"

None of these widen what the car will take. Requirement 1 gains one exception: a **bookmark**, which
only tells loggerd to keep the segment and shows "Bookmark Saved".

- **Bench check** (`sunnypilot/kestrel/check.py`, over SSH): params, HA sign-in, the pinned pipeline,
  **what `stt-start` names as its engine** (settles the open question above), her TTS voice, the wake
  word. `--say` also plays her voice. Exits 1 on any FAIL; never prints the token.
- **Bench mode** (`KestrelBench`, cleared on reboot): with the car off, manager runs kestreld, micd and
  soundd (`kestrel_bench` in process_config). She says "Bench mode. Say hey Kestrel." Speed and
  following distance are refused while parked. kestreld turns it off after 30 min or when the car starts.
- **"Mark that"** (`bookmark.py`, `speech.parse_mark`; off switch `KestrelMarkEnabled`): the UI owns the
  userBookmark publisher, so kestreld writes `KestrelBookmarkRequest` and `BookmarkRelay`, ticked from the
  mici main layout at 4 Hz, presses the same bookmark as the swipe (fresh < 3 s, once per id) and acks.
  kestreld appends a line to `/data/media/0/kestrel/marks.jsonl`: Eastern time, segment, his note
  ("mark that, it was twitchy"), mph, steering/engaged, last alert. Also `cloudlog.event("kestrel_mark")`.
- **"Why did it let go?" / "What was that?"** (`explain.py`, `speech.parse_explain`; off switch
  `KestrelExplainEnabled`): kestreld keeps ten minutes of drops (carControl.latActive or
  selfdriveState.enabled falling), alerts, onroadEvents/onroadEventsSP (non-conflated, so a one-frame
  reason is not missed) and wheel/brake/gas. The cause is the most serious event within 2 s before /
  0.5 s after the drop, else his own input. If he took over, the car's complaint just before is named
  too ("because you turned the wheel, right after the turn needed more steering than the car lets it
  use"). Read-only.
- Both are only parsed from the first thing said after the wake word, like the car commands.
- Tests: `tests/test_kestrel_drive.py` (89 new; 213 total pass on Windows Python with capnp stubbed).
  Not yet run on the device: the UI hook, process conditions, capnp field reads in `Kestrel.feed`.

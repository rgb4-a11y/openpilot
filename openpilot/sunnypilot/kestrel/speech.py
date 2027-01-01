"""Pure text parsing for Kestrel's car commands. No I/O, so it is unit tested offline.

Only cruise SET SPEED and FOLLOWING DISTANCE are ever parsed into car actions. Everything else goes
to Kestrel in HA.
"""
import re
from dataclasses import dataclass

_UNITS = {
  "zero": 0, "oh": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
  "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
  "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60,
         "seventy": 70, "eighty": 80, "ninety": 90}

_NUM_WORD = "|".join(sorted(list(_UNITS) + list(_TENS) + ["hundred"], key=len, reverse=True))
_NUM = rf"(?:\d{{1,3}}|(?:(?:{_NUM_WORD})[\s-]*)+)"


def words_to_int(text: str) -> int | None:
  text = text.strip().lower()
  if text.isdigit():
    return int(text)
  total, seen = 0, False
  for w in re.split(r"[\s-]+", text):
    if not w or w == "and":
      continue
    if w in _UNITS:
      total += _UNITS[w]
    elif w in _TENS:
      total += _TENS[w]
    elif w == "hundred":
      total = max(total, 1) * 100
    else:
      return None
    seen = True
  return total if seen else None


def normalize(text: str) -> str:
  text = text.lower()
  text = re.sub(r"[‘’'`]", "", text)   # "don't" -> "dont", so it still reads as a no
  text = re.sub(r"[^\w\s-]", " ", text)
  return re.sub(r"\s+", " ", text).strip()


@dataclass(frozen=True)
class SpeedCommand:
  value: int          # mph or kph, in the car's display unit
  relative: bool      # True: change by value (sign included); False: set to value


_SPEED_NOUN = r"(?:(?:the|my|our)\s+)?(?:current\s+)?(?:set\s+speed|cruise(?:\s+control)?(?:\s+speed)?|speed|cruise\s+speed)"
_UNIT = r"(?:\s*(?:miles?\s+(?:an|per)\s+hour|mph|kilometers?\s+(?:an|per)\s+hour|kph|km\s*h))?"

_ABSOLUTE = [
  rf"\b(?:set|change|put|make|turn|increase|raise|bump|decrease|lower|reduce|drop|bring|take)\s+{_SPEED_NOUN}\s+" +
  rf"(?:(?:up|down|back)\s+)?(?:to|at)\s+(?P<n>{_NUM}){_UNIT}\b",
  rf"\b(?:set|make)\s+{_SPEED_NOUN}\s+(?P<n>{_NUM}){_UNIT}\s*$",
  rf"^(?:speed\s+up|slow\s+down|slow|go\s+faster|go\s+slower)\s+to\s+(?P<n>{_NUM}){_UNIT}\s*$",
  # anchored at the start, so "set the fan speed to 3" stays a house command
  rf"^{_SPEED_NOUN}\s+(?:to\s+)?(?P<n>{_NUM}){_UNIT}\s*$",
  rf"^(?:go|do|cruise\s+at)\s+(?P<n>{_NUM}){_UNIT}\s*$",
  rf"^set\s+(?:it\s+)?(?:to\s+)?(?P<n>{_NUM}){_UNIT}\s*$",
]
_RELATIVE = [
  (rf"\b(?:speed\s+up|go\s+faster|increase\s+{_SPEED_NOUN}|raise\s+{_SPEED_NOUN}|bump\s+(?:it\s+)?up)\s+(?:by\s+)?(?P<n>{_NUM}){_UNIT}\b", +1),
  (rf"\b(?:slow\s+down|go\s+slower|decrease\s+{_SPEED_NOUN}|lower\s+{_SPEED_NOUN})\s+(?:by\s+)?(?P<n>{_NUM}){_UNIT}\b", -1),
  # the whole sentence, so "how do I drop 20 pounds" stays a question for the house
  (rf"^drop(?:\s+it|\s+{_SPEED_NOUN})?(?:\s+down)?\s+(?:by\s+)?(?P<n>{_NUM}){_UNIT}\s*$", -1),
]


def parse_speed(text: str) -> SpeedCommand | None:
  t = _strip_address(normalize(text))
  for pat in _ABSOLUTE:
    m = re.search(pat, t)
    if m and (n := words_to_int(m.group("n"))) is not None:
      return SpeedCommand(n, relative=False)
  for pat, sign in _RELATIVE:
    m = re.search(pat, t)
    if m and (n := words_to_int(m.group("n"))) is not None:
      return SpeedCommand(sign * n, relative=True)
  return None


# "How fast am I going?": answered on the comma from the car itself. Read-only.
_NOW = r"(?:\s+(?:right\s+now|now|at|currently|at\s+the\s+moment))*"
_ME = r"(?:am\s+i|are\s+we|im|were|i\s+am|we\s+are|is\s+the\s+car|the\s+car\s+is)"
_TELL = r"(?:(?:tell|show)\s+(?:me\s+)?|do\s+you\s+know\s+)?"
_SPEED_ASK = [
  rf"^{_TELL}how\s+fast\s+{_ME}(?:\s+(?:going|driving|moving|traveling|travelling))?{_NOW}$",
  rf"^{_TELL}what\s+speed\s+{_ME}(?:\s+(?:going|doing|driving|at|traveling|travelling|set\s+(?:at|to|for)))?{_NOW}$",
  rf"^{_TELL}(?:whats|what\s+is|what)\s+(?:my|our|the\s+cars)\s+(?:current\s+|cruise\s+|set\s+|cruising\s+)?speed(?:\s+is)?{_NOW}$",
  rf"^(?:tell|show|read)\s+(?:me\s+)?(?:my|our)\s+(?:current\s+)?speed{_NOW}$",
  rf"^(?:whats|what\s+is)\s+(?:the|my)\s+cruise(?:\s+control)?\s+(?:set\s+)?(?:at|to)$",
]


def parse_speed_question(text: str) -> bool:
  t = _strip_address(normalize(text))
  return any(re.search(p, t) for p in _SPEED_ASK)


# "You drive": she sets the speed from the speed limit signs until he takes it back (you_drive.py). Whole sentences
# only, so "you drive me crazy" and "how do you drive" stay talk.
DRIVE_ON, DRIVE_OFF, DRIVE_ASK = "on", "off", "ask"
_DRIVE_LEAD = r"^(?:(?:ok|okay|alright|all\s+right|hey|so|now|kay|kestrel|go\s+ahead\s+and)\s+)*"
_DRIVE_TAIL = r"(?:\s+(?:now|please|for\s+(?:me|us|now|a\s+(?:while|bit|minute))|a\s+while|the\s+car|kestrel|thanks))*$"
_DRIVE = [
  (r"(?:you\s+(?:can\s+|should\s+)?)?drive", DRIVE_ON),
  (r"you\s+(?:take|set|handle|do|control|manage)\s+(?:over\s+)?the\s+speed", DRIVE_ON),
  (r"follow\s+the\s+(?:speed\s+limits?(?:\s+signs?)?|signs)", DRIVE_ON),
  (r"(?:ill|i\s+will|let\s+me|im\s+going\s+to|i\s+want\s+to)\s+drive", DRIVE_OFF),
  (r"im\s+driving", DRIVE_OFF),
  (r"(?:you\s+can\s+)?stop\s+(?:driving|setting\s+(?:the|my)\s+speed|following\s+the\s+(?:speed\s+limits?|signs))", DRIVE_OFF),
  (r"(?:ill|i\s+will|let\s+me)\s+(?:take|set|handle|do|control|manage)\s+(?:over\s+)?the\s+speed", DRIVE_OFF),
  (r"(?:i\s+got|ive\s+got|i\s+have)\s+(?:it|the\s+speed)", DRIVE_OFF),
  (r"are\s+you\s+(?:still\s+)?(?:driving|setting\s+the\s+speed|following\s+the\s+signs)", DRIVE_ASK),
  (r"whos\s+driving", DRIVE_ASK),
]


def parse_drive(text: str) -> str | None:
  t = _strip_address(normalize(text))
  for pat, what in _DRIVE:
    if re.search(rf"{_DRIVE_LEAD}{pat}{_DRIVE_TAIL}", t):
      return what
  return None


def parse_drive_objection(text: str) -> str:
  """What he said after "Okay, I've got the speed": FINE, NO or UNCLEAR."""
  t = _strip_address(normalize(text))
  what = parse_drive(t)
  if not t or _FINE_ONLY.match(t) or parse_confirm(t) is True or what == DRIVE_ON:
    return FINE
  return NO if what == DRIVE_OFF or _has(t, _OBJECT) else UNCLEAR


def _strip_address(t: str) -> str:
  # Strip a leading address ("kestrel", "hey kestrel", "k") left in the transcript.
  t = re.sub(r"^(?:hey\s+)?(?:kestrel|k)\s+", "", t)
  t = re.sub(r"^(?:(?:please|can you|could you|would you|will you)\s+)+", "", t)
  return re.sub(r"\s+please$", "", t)


# Following distance (openpilot's "driving personality"): aggressive @0, standard @1, relaxed @2.
@dataclass(frozen=True)
class PersonalityCommand:
  target: int | None = None   # 0 aggressive, 1 standard, 2 relaxed
  step: int = 0               # +1 = more distance (toward relaxed), -1 = less


_LEVELS = {
  "relaxed": 2, "relax": 2, "far": 2, "long": 2, "farthest": 2, "furthest": 2, "longest": 2,
  "standard": 1, "normal": 1, "medium": 1, "default": 1, "middle": 1,
  "aggressive": 0, "close": 0, "short": 0, "tight": 0, "near": 0, "closest": 0, "shortest": 0,
}
_LEVEL = "|".join(sorted(_LEVELS, key=len, reverse=True))
_DIST_NOUN = r"(?:the\s+)?(?:following\s+distance|follow\s+distance|following\s+gap|follow\s+gap|gap|driving\s+personality|personality)"
_ROOM = r"(?:distance|gap|following\s+distance|follow\s+distance)"

_P_ABSOLUTE = [
  rf"\b(?:set|change|put|make|switch)\s+{_DIST_NOUN}\s+(?:to|on)\s+(?P<lv>{_LEVEL})\b",
  rf"^{_DIST_NOUN}\s+(?:to\s+)?(?P<lv>{_LEVEL})\s*$",
  rf"^(?:use\s+|go\s+)?(?P<lv>{_LEVEL})\s+(?:following\s+distance|follow\s+distance|following|gap|personality)\s*$",
  r"^(?:switch|go|change)\s+to\s+(?P<lv>relaxed|standard|aggressive)(?:\s+(?:mode|personality))?\s*$",
]
_P_RELATIVE = [
  (rf"\b(?:more|increase|lengthen|widen)\s+(?:the\s+)?{_ROOM}\b", +1),
  (r"\b(?:longer|bigger|larger|wider)\s+(?:following\s+distance|follow\s+distance|gap)\b", +1),
  (r"\bgive\s+(?:me|us)\s+(?:a\s+(?:little\s+)?(?:bit|little)\s+)?(?:more|a\s+bigger|a\s+longer)\s+(?:room|space|gap|distance)\b", +1),
  (r"^(?:back\s+off|drop\s+back|fall\s+back|hang\s+back)(?:\s+(?:a\s+(?:little\s+)?(?:bit|little)|some))?\s*$", +1),
  (r"\bfollow\s+(?:further|farther)(?:\s+back)?\b", +1),
  (rf"\b(?:less|decrease|reduce|shorten|shrink)\s+(?:the\s+)?{_ROOM}\b", -1),
  (r"\b(?:shorter|smaller|tighter)\s+(?:following\s+distance|follow\s+distance|gap)\b", -1),
  (r"\bfollow\s+closer\b", -1),
  (r"\b(?:close|tighten)\s+(?:up\s+)?(?:the|that)\s+gap\b", -1),
]


def parse_personality(text: str) -> PersonalityCommand | None:
  t = _strip_address(normalize(text))
  for pat in _P_ABSOLUTE:
    m = re.search(pat, t)
    if m:
      return PersonalityCommand(target=_LEVELS[m.group("lv")])
  for pat, step in _P_RELATIVE:
    if re.search(pat, t):
      return PersonalityCommand(step=step)
  return None


# A yes has to be the whole answer. Matching it anywhere let "turn right up here", said to a passenger,
# confirm a speed (2026-12-22). A bare "right" is out for the same reason: it is also a direction.
_YES = (r"(?:yes|yeah|yep|yup|confirm(?:ed)?|correct|affirmative|sure|absolutely|definitely|of course|do it|do that|"
        r"go ahead|go for it|thats right|thats correct|sounds good|ok|okay)")
_YES_FILL = r"(?:please|thanks|thank you|kestrel|uh|um|set it|change it|make it)"
_YES_ONLY = re.compile(rf"^(?:(?:uh|um)\s+)*{_YES}(?:\s+(?:{_YES}|{_YES_FILL}))*$")
_YES_NUMBER = re.compile(rf"^(?P<yes>.+?)\s+(?:(?:to|at)\s+)?(?P<n>{_NUM}){_UNIT}$")
# Any of these anywhere means no. Unclear also means no, so this list errs wide.
_NO = {"no", "nope", "not", "cancel", "never mind", "nevermind", "stop", "dont", "do not", "negative",
       "wait", "hold on", "nah"}


def parse_confirm(text: str, value: int | None = None) -> bool | None:
  """True for yes, False for no, None when unclear. A 'no' anywhere wins over a 'yes'.

  value: the number she asked about. "Yes, 70" is a yes only when that is the number."""
  t = normalize(text)
  if not t:
    return None
  padded = f" {t} "
  if any(f" {w} " in padded for w in _NO):
    return False
  m = _YES_NUMBER.match(t)
  if m:
    if value is None or words_to_int(m.group("n")) != value:
      return None
    t = m.group("yes")
  return True if _YES_ONLY.match(t) else None


# She says what she is doing and does it; then he can take it back or correct it (Rich, 2026-12-27).
# FINE: nothing against it. NO: he took it back. UNCLEAR: he said something that is neither.
FINE, NO, UNCLEAR = "fine", "no", "unclear"

_FINE_ONLY = re.compile(rf"^(?:(?:{_YES}|please|thanks|thank you|kestrel|uh|um|cool|great|perfect|good|nice|alright|all right)(?:\s+|$))+$")
_OBJECT = _NO | {"wrong", "undo", "never", "put it back", "go back"}
_CORRECTS = {"i said", "i meant", "i want", "i wanted", "make it", "make that", "actually", "instead", "set it to", "change it to"}
_LEAD_NO = re.compile(r"^(?:(?:no|nope|nah|wait|hold on|stop|sorry|not that|wrong|actually|i said|i meant|kestrel)\s+)+")
_REJECTS = r"(?:not|didnt\s+say|did\s+not\s+say|dont\s+(?:want|go|do|set\s+it\s+to)|never\s+said|didnt\s+mean)\s+"


def _has(t: str, phrases: set[str]) -> bool:
  return any(f" {p} " in f" {t} " for p in phrases)


def parse_speed_objection(text: str, offered: int, cmd: SpeedCommand) -> "str | SpeedCommand":
  """What he said after "Okay, setting the speed to <offered>": FINE, NO, UNCLEAR, or the speed he wants instead."""
  t = _strip_address(normalize(text))
  if not t or _FINE_ONLY.match(t) or parse_confirm(t, offered) is True:
    return FINE
  objects = _has(t, _OBJECT)
  rest = _LEAD_NO.sub("", t)
  again = parse_speed(rest)
  if again is not None and again.relative and not _has(rest, _NO):
    return again
  kept = re.sub(rf"\b{_REJECTS}{_NUM}", " ", t)          # "I didn't say 50, I said 55"
  numbers = {words_to_int(m) for m in re.findall(rf"\b{_NUM}\b", kept)} - {None}
  floor = 1 if cmd.relative else 10                       # "that one" is not a speed
  others = [n for n in numbers if n != offered and n >= floor and not (cmd.relative and n == abs(cmd.value))]
  asks = objects or again is not None or _has(t, _CORRECTS) or re.fullmatch(rf"{_NUM}{_UNIT}", t) is not None
  if len(others) == 1 and asks:
    n = others[0]
    if cmd.relative and n <= 20:                          # "up 5" ... "no, I said 10"
      return SpeedCommand(n if cmd.value > 0 else -n, relative=True)
    return SpeedCommand(n, relative=False)
  if objects:
    return NO
  return FINE if asks and not others and offered in numbers else UNCLEAR


def parse_personality_objection(text: str, offered: int) -> "str | PersonalityCommand":
  """The same after "Okay, following distance <offered>"."""
  t = _strip_address(normalize(text))
  if not t or _FINE_ONLY.match(t) or parse_confirm(t) is True:
    return FINE
  objects = _has(t, _OBJECT)
  rest = _LEAD_NO.sub("", t)
  again = parse_personality(rest)
  if again is not None and again.target != offered and not _has(rest, _NO):
    return again
  levels = {_LEVELS[m] for m in re.findall(rf"\b({_LEVEL})\b", re.sub(rf"\b{_REJECTS}(?:{_LEVEL})\b", " ", t))} - {offered}
  if len(levels) == 1 and (objects or _has(t, _CORRECTS) or t in _LEVELS):
    return PersonalityCommand(target=levels.pop())
  if objects:
    return NO
  return FINE if again is not None else UNCLEAR


def speakable_speed(value: int, metric: bool) -> str:
  return f"{value} {'kilometers an hour' if metric else 'miles an hour'}"


# "Mark that": drop a bookmark on this moment of the drive, with an optional spoken note.
# Read-only for the car: a bookmark only tells loggerd to keep the segment.
@dataclass(frozen=True)
class MarkCommand:
  note: str = ""


_MARK = [
  r"^(?:mark|bookmark|flag|clip)\s+(?:that|this|it|here)(?:\s+(?:spot|moment|one|bit|part))?(?:\s+(?P<note>.+))?$",
  r"^(?:drop|leave|add|make)\s+a\s+(?:bookmark|mark|marker|flag)(?:\s+(?:here|there|now))?(?:\s+(?P<note>.+))?$",
  r"^bookmark(?:\s+(?P<note>.+))?$",
]


def parse_mark(text: str) -> MarkCommand | None:
  t = _strip_address(normalize(text))
  for pat in _MARK:
    m = re.match(pat, t)
    if m:
      note = (m.group("note") or "").strip()
      note = re.sub(r"^(?:because|cause|since|as|note|saying)\s+", "", note)
      return MarkCommand(note)
  return None


# "Why did it let go?" / "What was that?": explain the last drop-out or alert. Read-only.
DROP, ALERT, EITHER = "drop", "alert", "either"

_SUBJ = r"(?:it|you|she|openpilot|open\s+pilot|sunnypilot|sunny\s+pilot|the\s+car|steering|the\s+steering|autopilot|cruise)"
_DROP_VERB = (r"(?:let\s+go|disengage|disengaged|drop(?:\s+out)?|dropped(?:\s+out)?|cut\s+out|turn\s+off|turned\s+off|" +
              r"stop\s+steering|stopped\s+steering|give\s+up|gave\s+up|quit|bail(?:\s+out)?|kick\s+out|kicked\s+out|" +
              r"shut\s+off|beep|beeped|freak\s+out|panic)")
_EXPLAIN = [
  (rf"^why\s+(?:did|does|do|is|was|has)\s+{_SUBJ}\s+(?:just\s+)?{_DROP_VERB}\b", DROP),
  (rf"^why\s+{_SUBJ}\s+(?:just\s+)?{_DROP_VERB}\b", DROP),
  (rf"^what\s+(?:made|caused)\s+{_SUBJ}\s+(?:to\s+)?{_DROP_VERB}\b", DROP),
  (r"^what\s+(?:was|is)\s+(?:that|the)\s+(?:alert|beep|warning|sound|noise|message|chime|ding)\b", ALERT),
  (r"^what\s+did\s+(?:that|the\s+screen|it)\s+(?:say|mean)\b", ALERT),
  (r"^what\s+(?:was|is)\s+that(?:\s+about)?$", EITHER),
  (r"^what\s+(?:just\s+)?happened(?:\s+there)?$", EITHER),
]


def parse_explain(text: str) -> str | None:
  t = _strip_address(normalize(text))
  for pat, kind in _EXPLAIN:
    if re.search(pat, t):
      return kind
  return None


# "How's the drive going?" / "How far have we gone?": this drive so far. Read-only.
_TRIP = [
  r"^how\s+far\s+(?:have|did)\s+(?:we|i)\s+(?:gone|driven|come|traveled|travelled|go|drive)(?:\s+(?:so\s+far|yet))?$",
  r"^how\s+long\s+have\s+(?:we|i)\s+been\s+(?:driving|on\s+the\s+road)$",
  r"^(?:hows|how\s+is|how\s+was|how\s+has)\s+(?:the|this|my|our)\s+(?:trip|drive)(?:\s+(?:going|been|so\s+far|been\s+going))*$",
  r"^(?:(?:give|tell)\s+me\s+)?(?:(?:the|a|my)\s+)?(?:trip|drive)\s+(?:status|report|stats|summary|info)$",
]


def parse_trip(text: str) -> bool:
  t = _strip_address(normalize(text))
  return any(re.search(p, t) for p in _TRIP)


# Where her replies play: the car's speakers (through his phone) or the comma's own.
_CAR_AUDIO = r"(?:the\s+|my\s+)?(?:cars?|phones?)\s+(?:audio|speakers?|sound(?:\s+system)?|stereo)"
_AUDIO_ON = [
  rf"^(?:use|try|test)\s+{_CAR_AUDIO}\b",
  rf"^(?:switch|change|go)\s+to\s+{_CAR_AUDIO}\b",
  rf"^(?:talk|speak|play|answer|reply)\s+(?:to\s+me\s+)?(?:through|over|on|from)\s+{_CAR_AUDIO}\b",
  rf"^turn\s+on\s+{_CAR_AUDIO}$",
]
_AUDIO_OFF = [
  r"^(?:use|switch\s+to|go\s+back\s+to|switch\s+back\s+to)\s+(?:your\s+own|your|the\s+comma|the\s+commas|comma)\s+(?:speakers?|audio)\b",
  rf"^(?:stop\s+using|dont\s+use|turn\s+off)\s+{_CAR_AUDIO}\b",
]


def parse_audio(text: str) -> bool | None:
  """True: speak through the car, False: through the comma, None: not about that."""
  t = _strip_address(normalize(text))
  if any(re.search(p, t) for p in _AUDIO_OFF):
    return False
  if any(re.search(p, t) for p in _AUDIO_ON):
    return True
  return None

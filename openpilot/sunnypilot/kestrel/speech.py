"""Pure text parsing for Kestrel's car commands. No I/O, so it is unit tested offline.

Only cruise SET SPEED is ever parsed into a car action. Everything else goes to Kestrel in HA.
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


_SPEED_NOUN = r"(?:the\s+)?(?:set\s+speed|cruise(?:\s+control)?(?:\s+speed)?|speed|cruise\s+speed)"
_UNIT = r"(?:\s*(?:miles?\s+(?:an|per)\s+hour|mph|kilometers?\s+(?:an|per)\s+hour|kph|km\s*h))?"

_ABSOLUTE = [
  rf"\b(?:set|change|put|make)\s+{_SPEED_NOUN}\s+(?:to|at)\s+(?P<n>{_NUM}){_UNIT}\b",
  # anchored at the start, so "set the fan speed to 3" stays a house command
  rf"^{_SPEED_NOUN}\s+(?:to\s+)?(?P<n>{_NUM}){_UNIT}\s*$",
  rf"^(?:go|do|cruise\s+at)\s+(?P<n>{_NUM}){_UNIT}\s*$",
  rf"^set\s+(?:it\s+)?(?:to\s+)?(?P<n>{_NUM}){_UNIT}\s*$",
]
_RELATIVE = [
  (rf"\b(?:speed\s+up|go\s+faster|increase\s+{_SPEED_NOUN}|raise\s+{_SPEED_NOUN}|bump\s+(?:it\s+)?up)\s+(?:by\s+)?(?P<n>{_NUM}){_UNIT}\b", +1),
  (rf"\b(?:slow\s+down|go\s+slower|decrease\s+{_SPEED_NOUN}|lower\s+{_SPEED_NOUN}|drop\s+(?:it\s+)?(?:down\s+)?)\s+(?:by\s+)?(?P<n>{_NUM}){_UNIT}\b", -1),
]


def parse_speed(text: str) -> SpeedCommand | None:
  t = normalize(text)
  # Strip a leading address ("kestrel", "hey kestrel", "k") left in the transcript.
  t = re.sub(r"^(?:hey\s+)?(?:kestrel|k)\s+", "", t)
  t = re.sub(r"^(?:please|can you|could you|would you)\s+", "", t)
  t = re.sub(r"\s+please$", "", t)
  for pat in _ABSOLUTE:
    m = re.search(pat, t)
    if m and (n := words_to_int(m.group("n"))) is not None:
      return SpeedCommand(n, relative=False)
  for pat, sign in _RELATIVE:
    m = re.search(pat, t)
    if m and (n := words_to_int(m.group("n"))) is not None:
      return SpeedCommand(sign * n, relative=True)
  return None


_YES = {"yes", "yeah", "yep", "yup", "confirm", "confirmed", "correct", "affirmative", "sure",
        "do it", "go ahead", "go for it", "thats right", "right", "ok", "okay"}
# Any of these anywhere means no. Unclear also means no, so this list errs wide.
_NO = {"no", "nope", "not", "cancel", "never mind", "nevermind", "stop", "dont", "do not", "negative",
       "wait", "hold on", "nah"}


def parse_confirm(text: str) -> bool | None:
  """True for yes, False for no, None when unclear. A 'no' anywhere wins over a 'yes'."""
  t = normalize(text)
  if not t:
    return None
  padded = f" {t} "
  if any(f" {w} " in padded for w in _NO):
    return False
  if any(f" {w} " in padded for w in _YES):
    return True
  return None


def speakable_speed(value: int, metric: bool) -> str:
  return f"{value} {'kilometers an hour' if metric else 'miles an hour'}"

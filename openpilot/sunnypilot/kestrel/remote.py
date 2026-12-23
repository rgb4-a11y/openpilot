"""Kestrel's settings stay on the comma: sunnylink may not list, read, change, back up or restore them.

They hold her Home Assistant token, and which server and Speaker Gate rules the car trusts. The rule goes by
name, so a new Kestrel setting is covered the day it is added.
"""


def is_private(key: str) -> bool:
  return key.lower().startswith("kestrel")   # restoring a backup ignores case, so this does too

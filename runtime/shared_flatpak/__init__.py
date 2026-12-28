"""Deferred Flatpak construction and launch using desktop generations."""
from functools import lru_cache
import re

from runtime import capability_guard

# Each sandbox parses its own immutable /.flatpak-info. Share only the parse
# of identical bytes, never a policy decision or the managed guard's state.
flatpak_instance = lru_cache(maxsize=1)(capability_guard.flatpak_instance)

# Only complete runtimes qualified for shared deployment belong here.
WINE_VERSION = re.compile(r"11\.[0-9]{1,2}")
REF = re.compile(r"[A-Za-z0-9._-]+/(?P<architecture>x86_64|aarch64)/[A-Za-z0-9._-]+")

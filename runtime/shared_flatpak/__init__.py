"""Deferred Flatpak construction and launch using desktop generations."""
import re

# Only complete runtimes qualified for shared deployment belong here.
WINE_VERSION = re.compile(r"11\.[0-9]{1,2}")
REF = re.compile(r"[A-Za-z0-9._-]+/(?P<architecture>x86_64)/[A-Za-z0-9._-]+")

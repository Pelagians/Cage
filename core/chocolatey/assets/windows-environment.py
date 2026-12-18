"""Normalize proxy aliases inside the foundation consumer's Windows task."""
import os
import sys


PROXY_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY", "NO_PROXY")


def unsets(environment):
    removed = []
    for canonical in PROXY_NAMES:
        names = sorted(name for name in environment if name.isascii() and name.upper() == canonical)
        if len(names) <= 1:
            continue
        if len({environment[name] for name in names}) != 1:
            raise ValueError("conflicting Windows proxy aliases: " + ", ".join(names))
        retained = canonical if canonical in names else names[0]
        # Curl's HTTP proxy variable is intentionally lowercase-only.
        if canonical == "HTTP_PROXY" and "http_proxy" in names:
            retained = "http_proxy"
        removed.extend(f"unset -v -- {name}" for name in names if name != retained)
    return "\n".join(removed)


if __name__ == "__main__":
    try:
        print(unsets(os.environ))
    except ValueError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(78)

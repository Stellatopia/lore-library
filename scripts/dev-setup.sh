#!/bin/sh
# LoreLibrary development environment. The steps and their checks are in dev_setup.py next to this
# file; docs/technical/local-development.md describes what it sets up.
exec python3 "$(dirname "$0")/dev_setup.py" "$@"

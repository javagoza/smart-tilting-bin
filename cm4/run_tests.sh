#!/bin/sh
# Runs the whole test suite on a PC (no hardware needed): python3 -m pip install -e .[dev]
cd "$(dirname "$0")" && python3 -m pytest tests -q "$@"

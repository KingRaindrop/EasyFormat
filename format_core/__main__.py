"""Run the headless format core via ``python -m format_core``."""
import sys

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())

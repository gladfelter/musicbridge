"""Allow `python -m musicbridge` (used by the pi extension and by cron/scripts)."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())

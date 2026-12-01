"""Compatibility entry point for the isolated PostgreSQL API/storage diagnostic."""

from scripts.check_generation_api import main


if __name__ == "__main__":
    raise SystemExit(main())

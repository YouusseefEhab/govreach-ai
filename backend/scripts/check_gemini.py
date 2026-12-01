"""Explain how to test generation without bypassing quota reservations."""


def main() -> int:
    print("Live Gemini generation is disabled, including through the authenticated generation endpoint.")
    print("Run python -m scripts.check_generation_api for the fake-provider workflow.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

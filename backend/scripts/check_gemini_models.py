"""Keep the legacy model-availability diagnostic offline."""


def main():
    print("Live Gemini diagnostics are disabled. Use the fake-provider verification workflow.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

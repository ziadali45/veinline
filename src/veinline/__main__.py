"""Allow ``python -m veinline`` as an alias for the console script."""

from veinline.cli import main

if __name__ == "__main__":
    raise SystemExit(main())

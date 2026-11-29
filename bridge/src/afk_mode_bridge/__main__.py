"""Module entry: `python -m afk_mode_bridge`."""
import asyncio
import sys

from .server import main_async


def main():
    try:
        asyncio.run(main_async(sys.argv[1:]))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

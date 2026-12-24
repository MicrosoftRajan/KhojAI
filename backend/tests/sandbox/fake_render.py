"""Stands in for a compromised or broken renderer child (see test_render_isolation.py). The
supervisor imports the constants; the behaviour is what a hostile child would send."""

import os
import struct
import time

HEADER = struct.Struct(">BIIHH")
OK, ENCRYPTED, MALFORMED, NO_PAGE = range(4)


def main(kind: str) -> None:
    if kind == "crash":
        os.abort()
    elif kind == "flood":
        os.write(1, HEADER.pack(OK, 10, 10, 0, 0))
        while True:
            os.write(1, b"x" * 65536)
    elif kind == "huge_size":
        os.write(1, HEADER.pack(OK, 2**32 - 1, 2**32 - 1, 0, 0))
    elif kind == "over_limit":
        os.write(1, HEADER.pack(OK, 2501, 1, 0, 0) + b"x" * 2501 * 3)
    elif kind == "too_short":
        os.write(1, HEADER.pack(OK, 10, 10, 0, 0) + b"x" * 299)
    elif kind == "too_long":
        os.write(1, HEADER.pack(OK, 10, 10, 0, 0) + b"x" * 301)
    elif kind == "own_png":
        os.write(1, b"\x89PNG\r\n\x1a\n" + b"x" * 100)
    elif kind == "error_with_data":
        os.write(1, HEADER.pack(MALFORMED, 0, 0, 0, 0) + b"/run/secrets")
    elif kind == "good_then_crash":
        os.write(1, HEADER.pack(OK, 10, 10, 0, 0) + b"x" * 300)
        os._exit(3)
    elif kind == "silent":
        pass
    elif kind == "hang":
        time.sleep(60)
    else:
        os.write(1, HEADER.pack(OK, 10, 10, 3, 4) + b"x" * 300)


if __name__ == "__main__":
    main(os.read(0, 32).decode())

"""Stands in for a compromised or broken probe child (see test_isolation.py)."""

import os
import time

kind = os.read(0, 32).decode()
if kind == "crash":
    os.abort()
elif kind == "flood":
    while True:
        os.write(1, b"x" * 65536)
elif kind == "lie":
    os.write(1, b'{"status": "ok", "pages": "1; DROP TABLE", "path": "/run/secrets"}\n')
elif kind == "garbage":
    os.write(1, b"\xff\xfe not json\n")
elif kind == "hang":
    time.sleep(60)
else:
    os.write(1, b'{"status": "ok", "pages": 7, "extra": "dropped"}\n')

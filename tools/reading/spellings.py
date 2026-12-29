#!/usr/bin/env python3
"""The Python side of src/main.rt: the same made-up spellings, and the same hash of
what tools/ci/scan.py makes of them.

    python3 -I tools/reading/spellings.py <repo-root>
"""

import os
import sys

PARTS = ['"', "'", "\\", "#", "r", "b", "c", "/", "*", "!", "[", "a", "1", "e", "-", ".", " ", "\n", "\r", "\x0c",
         "\x0b", "é", "\ufeff", "_", "=", "{"]
MASK = (1 << 64) - 1


def main(root):
    sys.path.insert(0, os.path.join(root, "tools", "ci"))
    import scan

    parts = [p.encode() for p in PARTS]
    n = len(parts)
    count = 0
    value = 14695981039346656037

    def look(text):
        nonlocal count, value
        count += 1
        for keep in (False, True):
            for b in scan.strip_rust(text, keep):
                value = ((value ^ b) * 1099511628211) & MASK
            value = ((value ^ 255) * 1099511628211) & MASK

    total = 1
    for length in range(5):
        for number in range(total):
            text = []
            for _ in range(length):
                text.append(parts[number % n])
                number //= n
            look(b"".join(text))
        total *= n
    state = 2026

    def step():
        nonlocal state
        state = (state * 6364136223846793005 + 1442695040888963407) & MASK

    for _ in range(200000):
        step()
        text = []
        for _ in range(5 + (state >> 40) % 24):
            step()
            text.append(parts[(state >> 33) % n])
        look(b"".join(text))
    print("%d spellings, hash %d" % (count, value))


if __name__ == "__main__":
    main(sys.argv[1])

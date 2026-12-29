#!/usr/bin/env python3
"""The Python side of src/main.rt: the same made-up spellings. What
tools/ci/scan.py makes of them must have the count and hash written there.

    python3 -I tools/reading/spellings.py <repo-root>
"""

import os
import re
import sys

PARTS = ['"', "'", "\\", "#", "r", "b", "c", "/", "*", "!", "[", "a", "1", "e", "-", ".", " ", "\n", "\r", "\x0c",
         "\x0b", "é", "\ufeff", "_", "=", "{"]
ANTT = ["-", "{", "}", '"', "\\", "b", "'", " ", "\n", "a", ".", "(", "@", "\u00ab", "\u00bb", "\u2983"]
MASK = (1 << 64) - 1


def written(root, name):
    with open(os.path.join(root, "tools", "reading", "src", "main.rt"), encoding="utf-8") as f:
        return int(re.search(r"^const %s: u64 = (\d+);$" % name, f.read(), re.M).group(1))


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
    antt = [p.encode() for p in ANTT]
    m = len(antt)
    total = 1
    for length in range(5):
        for number in range(total):
            text = []
            for _ in range(length):
                text.append(antt[number % m])
                number //= m
            count += 1
            for b in scan.strip_antt(b"".join(text)):
                value = ((value ^ b) * 1099511628211) & MASK
            value = ((value ^ 255) * 1099511628211) & MASK
        total *= m
    print("%d spellings, hash %d" % (count, value))
    want = (written(root, "COUNT"), written(root, "HASH"))
    if (count, value) != want:
        print("FAIL: tools/reading/src/main.rt has %d and %d" % want)
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1])

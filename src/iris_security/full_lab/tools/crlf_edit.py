"""Exact-substring edits that keep a file's line endings (CRLF or LF).

Usage from Python: edit(path, [(old, new), ...]); old/new are written with \\n
and converted to the file's line ending. Each old must occur exactly once.
"""
from pathlib import Path


def edit(path, pairs):
    p = Path(path)
    raw = p.read_bytes()
    crlf = b"\r\n" in raw
    text = raw.decode("utf-8")
    nl = "\r\n" if crlf else "\n"
    for old, new in pairs:
        old, new = old.replace("\n", nl), new.replace("\n", nl)
        if text.count(old) != 1:
            raise SystemExit(f"{path}: expected one match for {old[:60]!r}, found {text.count(old)}")
        text = text.replace(old, new)
    p.write_bytes(text.encode("utf-8"))

"""Take a consistent copy of the database for moving it to another machine.

    python deploy/snapshot.py <live samples.db> <snapshot to write>

VACUUM INTO writes one self-contained file. Copying samples.db directly could
leave recent readings behind in its write-ahead log, which travels separately.
The copy is then opened and counted back, and must hold every reading the live
database does - a file that exists, or is not empty, proves nothing.

Prints "<live count> <snapshot count>" and exits 0 when they match.
"""
import os
import sqlite3
import sys


def snapshot(live, target):
    if os.path.exists(target):
        raise SystemExit("refusing to overwrite an existing file: %s" % target)
    if not os.path.isfile(live):
        raise SystemExit("no database at %s" % live)
    # Read-only. A plain connect() to a path that is not there quietly CREATES
    # an empty database at it - so a wrong path would leave a blank samples.db
    # behind in the live data folder instead of simply failing.
    uri = "file:%s?mode=ro" % os.path.abspath(live).replace("\\", "/")
    source = sqlite3.connect(uri, uri=True)
    try:
        source.execute("VACUUM INTO ?", (target,))
        live_count = source.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
    finally:
        source.close()
    copy = sqlite3.connect(target)
    try:
        copy_count = copy.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
    finally:
        copy.close()
    return live_count, copy_count


def main(argv):
    if len(argv) != 3:
        raise SystemExit(__doc__)
    live_count, copy_count = snapshot(argv[1], argv[2])
    print(live_count, copy_count)
    if live_count != copy_count or copy_count < 1:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

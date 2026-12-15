#!/bin/bash
# Start the dashboard on a Mac: double-click this file in Finder.
#
# The Mac twin of Start_Dashboard.bat. Terminal opens a window, the dashboard
# runs in it, and closing the window stops it. To keep it running in the
# background, see "On a Mac" in README.md.
#
# Port 5050, because macOS 12 and later give 5000 to AirPlay Receiver.

cd "$(dirname "$0")" || exit 1

PORT=5050
export PORT

# Where the python.org installer and Homebrew put Python, in case Terminal was
# not started with them on its PATH.
PATH="$PATH:/usr/local/bin:/opt/homebrew/bin"

pause_on_error() {
    echo
    read -r -p "Press Return to close this window." _
    exit 1
}

# Python 3.10 or newer: pymodbus needs it. /usr/bin/python3 is skipped on
# purpose - it is Apple's 3.9, and on a Mac without the developer tools running
# it pops up an installer instead of answering.
find_python() {
    for name in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
        found="$(command -v "$name")" || continue
        [ "$found" = "/usr/bin/python3" ] && continue
        if "$found" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
            echo "$found"
            return 0
        fi
    done
    return 1
}

# The marker is written only after the install succeeds, so a failed or
# interrupted install is retried next time rather than leaving a half-built
# environment that looks finished.
if [ ! -f .venv/installed ]; then
    echo "First run: creating a local Python environment..."
    python="$(find_python)"
    if [ -z "$python" ]; then
        echo
        echo "Python 3.10 or newer is needed. Install it from python.org"
        echo "or with: brew install python. Then run this again."
        pause_on_error
    fi
    "$python" -m venv .venv || pause_on_error
    .venv/bin/python -m pip install -r requirements.txt || {
        echo
        echo "Could not install Flask and pymodbus. The messages above say why."
        pause_on_error
    }
    touch .venv/installed
fi

echo "Starting the dashboard on http://localhost:$PORT/ - close this window to stop it."
(sleep 3; open "http://localhost:$PORT/") &
.venv/bin/python server.py || pause_on_error

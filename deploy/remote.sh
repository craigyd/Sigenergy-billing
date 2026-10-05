#!/usr/bin/env bash
# Runs on the Linux box, called by deploy-linux.ps1 after it has copied the app
# across. Must keep Unix line endings: a Windows CR on any line and bash fails
# with "$'\r': command not found".
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"

place_migrated_data() {
    # Put the database and settings from Windows into data/ - but never over a
    # database the server has actually been recording into, or the incoming
    # copy would roll it back.
    #
    # "Data is here" is not the same as "the server has been running on it".
    # The first move on 3 October put the snapshot in place and then failed in
    # the build, so nothing ever ran on it - yet the next move would have kept
    # that stale snapshot and thrown away the fresher one. So a placed snapshot
    # is marked data/.unproven, and the mark is only removed once the container
    # has started and answered on it. An unproven snapshot can be replaced.
    mkdir -p data
    if [ -d migrate ]; then
        if [ -f data/samples.db ] && [ ! -f data/.unproven ]; then
            echo "   data/ holds a database the server has been recording into - keeping it,"
            echo "   ignoring the copy from Windows"
        else
            if [ -f data/.unproven ]; then
                echo "   replacing the copy left by a move that did not finish"
                if [ "${DRY_RUN:-}" != "1" ]; then
                    docker compose down >/dev/null 2>&1 || true
                fi
                # A write-ahead log left beside the old file would be replayed
                # onto the new one and corrupt it.
                rm -f data/samples.db-wal data/samples.db-shm
            fi
            for name in samples.db config.json; do
                if [ -f "migrate/$name" ]; then
                    mv -f "migrate/$name" "data/$name"
                    echo "   moved $name into data/"
                fi
            done
            touch data/.unproven
        fi
        rm -rf migrate
    fi
}

write_env() {
    # The container runs as whoever owns ./data on this box, so it can write
    # the database. Anything else already in .env is kept.
    touch .env
    grep -v -E '^(HOST_UID|HOST_GID)=' .env > .env.new || true
    printf 'HOST_UID=%s\nHOST_GID=%s\n' "$(id -u)" "$(id -g)" >> .env.new
    mv .env.new .env
}

place_migrated_data
write_env

if [ "${DRY_RUN:-}" = "1" ]; then
    echo "   dry run: stopping before docker"
    exit 0
fi

echo "   building - the test suite runs inside the build, so a failure stops here"
docker compose up -d --build

echo "   waiting for it to answer..."
for attempt in $(seq 1 45); do
    if docker exec sigen-bill-dashboard python -c \
        "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/settings', timeout=3)" \
        >/dev/null 2>&1; then
        echo "   answering inside the container"
        docker exec sigen-bill-dashboard date "+   container clock: %Y-%m-%d %H:%M %Z"
        # It has now run on this data, so from here on it is live and a later
        # move must not replace it.
        rm -f data/.unproven
        exit 0
    fi
    sleep 2
done

echo "   it did not answer within 90 seconds. Last lines of its log:"
docker compose logs --tail 30
exit 1

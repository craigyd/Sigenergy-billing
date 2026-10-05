FROM python:3.10-slim

# The house's clock, not UTC. Which day a reading belongs to, and whether it was
# peak or off-peak, are both decided in local time. A container left on UTC is
# thirteen hours out: every day boundary and every peak window lands in the
# wrong place, every bill is wrong, and nothing on screen looks broken.
# tzdata is not in the slim image, and without it TZ is silently ignored.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

ENV TZ=Pacific/Auckland \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DASHBOARD_CONFIG=/app/data/config.json \
    PORT=5000

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Fail the build rather than ship a container whose TZ is being ignored. Checks
# that local time agrees with the zone database for whatever TZ is set, so it
# works for any zone - not just New Zealand.
RUN python -c "import os, datetime, zoneinfo; \
zone = zoneinfo.ZoneInfo(os.environ['TZ']); \
local = datetime.datetime.now().astimezone().utcoffset(); \
wanted = datetime.datetime.now(zone).utcoffset(); \
assert local == wanted, 'TZ=%s is being ignored: running at UTC%s, should be UTC%s' % (os.environ['TZ'], local, wanted); \
print('clock OK:', os.environ['TZ'], 'UTC+%s' % wanted)"

# The test suite is the gate. Anything that only breaks on Linux breaks here,
# the build stops, and whatever was already running carries on untouched.
RUN python -m unittest discover -s tests

RUN useradd --uid 1000 --create-home appuser \
    && mkdir -p /app/data \
    && chown -R appuser /app/data
USER appuser

EXPOSE 5000
CMD ["python", "server.py"]

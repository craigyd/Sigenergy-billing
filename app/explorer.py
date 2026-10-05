"""Find the right registers on an inverter without the manufacturer's manual.

Inverter register maps differ by brand, model and firmware, so a map that is
correct for one SigenStor can be wrong for the next one. Rather than hardcode a
guess, Settings lets you scan a range to see what the inverter will actually
let you read, then watch those registers for a minute to see which ones count
upwards - the grid import and export totals always do.
"""
import time

from pymodbus.client import ModbusTcpClient

from .meter import _decode

MAX_SPAN = 2000
CHUNK = 16
# A chunk read that fails degrades to one address at a time, and a dead address
# costs a full timeout. Over a mostly-unimplemented range that is tens of
# minutes, so the scan stops and reports how far it got instead of looking hung.
SCAN_BUDGET_SECONDS = 75


def _client(host, port):
    return ModbusTcpClient(host, port=port, timeout=2, retries=1)


def _try_read(reader, device_id, address, count):
    try:
        result = reader(address=address, count=count, device_id=device_id)
        if not result.isError():
            return result.registers
    except Exception:
        pass
    return None


def _read_chunk(client, reader, device_id, start, count):
    """Return {address: word} for whatever in this chunk is readable.

    A chunk fails if any address in it is unimplemented, so it falls back to
    smaller reads. Crucially it falls back to PAIRS before single registers:
    some inverters hold 32-bit values and refuse to read half of one, returning
    "illegal data address" for every single-register read on the whole device.
    Going straight from a failed chunk to single reads reports such a device as
    having nothing readable at all, which is how this was first missed.
    """
    found = {}
    words = _try_read(reader, device_id, start, count)
    if words is not None:
        return {start + offset: word for offset, word in enumerate(words)}

    # Fall back through decreasing widths. Width matters: some inverters hold
    # 64-bit values and refuse any read that does not cover a whole one, so a
    # fallback that only tries single registers reports the whole device as
    # unreadable. Four words first, then two, then one.
    for width in (4, 2, 1):
        for address in range(start, start + count, width):
            if address in found:
                continue
            if address + width > start + count:
                break
            got = _try_read(reader, device_id, address, width)
            if got is not None:
                for offset, word in enumerate(got):
                    found[address + offset] = word
    return found


def scan(host, port, device_id, start, end, function="holding"):
    """Every readable register in [start, end), with 16/32-bit readings of each.

    Returns (rows, reached, ran_out_of_time) - `reached` is the first address not
    looked at, so a scan cut short can be resumed from there.
    """
    if end <= start:
        raise ValueError("The end address must be above the start address.")
    if end - start > MAX_SPAN:
        raise ValueError("Scan at most %d registers at a time." % MAX_SPAN)

    deadline = time.monotonic() + SCAN_BUDGET_SECONDS
    ran_out = False
    client = _client(host, port)
    address = start
    try:
        if not client.connect():
            raise ConnectionError("Cannot reach %s:%d." % (host, port))
        reader = (client.read_input_registers if function == "input"
                  else client.read_holding_registers)
        words = {}
        while address < end:
            if time.monotonic() > deadline:
                ran_out = True
                break
            span = min(CHUNK, end - address)
            words.update(_read_chunk(client, reader, device_id, address, span))
            address += span
    finally:
        client.close()

    rows = []
    for addr in sorted(words):
        quad = [words.get(addr + k) for k in range(4)]
        rows.append({
            "address": addr,
            "u16": words[addr],
            "u32": (_decode(quad[:2], False) if quad[1] is not None else None),
            # Lifetime energy totals are usually 64-bit, and on some inverters
            # that is the only width that can be read at all.
            "u64": (_decode(quad, False) if all(w is not None for w in quad) else None),
        })
    return rows, address, ran_out


def watch(host, port, device_id, addresses, seconds, function="holding"):
    """Read the given addresses twice, `seconds` apart, and report what changed.

    Registers that climb are counters. The grid import and export totals are the
    pair that climb when you are drawing from, or sending to, the grid.
    """
    addresses = sorted(set(int(a) for a in addresses))
    if not addresses:
        raise ValueError("Pick some registers to watch first.")
    if len(addresses) > 200:
        raise ValueError("Watch at most 200 registers at a time.")
    seconds = max(5, min(int(seconds), 300))
    # Also read the word after each one, so the 32-bit reading of a counter is
    # built from two real readings rather than a missing half treated as zero.
    with_neighbours = sorted(set(addresses) | set(a + 1 for a in addresses))

    client = _client(host, port)
    try:
        if not client.connect():
            raise ConnectionError("Cannot reach %s:%d." % (host, port))
        reader = (client.read_input_registers if function == "input"
                  else client.read_holding_registers)

        def snapshot():
            taken = {}
            for address in with_neighbours:
                try:
                    result = reader(address=address, count=1, device_id=device_id)
                    if not result.isError():
                        taken[address] = result.registers[0]
                except Exception:
                    pass
            return taken

        before = snapshot()
        time.sleep(seconds)
        after = snapshot()
    finally:
        client.close()

    rows = []
    for address in addresses:
        if address not in before or address not in after:
            continue
        pair_known = address + 1 in before and address + 1 in after
        u32_delta = None
        if pair_known:
            u32_delta = (_decode([after[address], after[address + 1]], False)
                         - _decode([before[address], before[address + 1]], False))
        # A 32-bit counter usually moves only in its low word, so a register
        # counts as "changed" if either half of the pair moved.
        changed = (before[address] != after[address]
                   or (pair_known and before[address + 1] != after[address + 1]))
        rows.append({
            "address": address,
            "before": before[address],
            "after": after[address],
            "changed": changed,
            "u32_delta": u32_delta,
        })
    return {"seconds": seconds, "registers": rows}

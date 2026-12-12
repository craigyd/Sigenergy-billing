"""Read the grid import/export counters over Modbus TCP.

There are no fallback numbers in here. If the read fails the caller gets a
MeterError and the dashboard says so - it never shows a made-up figure.
"""
from pymodbus.client import ModbusTcpClient


class MeterError(Exception):
    """A read failed. The message is shown to the user as-is."""


def _decode(words, signed):
    """Big-endian words -> one integer, two's complement when signed."""
    value = 0
    for word in words:
        value = (value << 16) | (word & 0xFFFF)
    if signed:
        bits = 16 * len(words)
        if value >= 1 << (bits - 1):
            value -= 1 << bits
    return value


def _read_one(client, spec, device_id, label):
    reader = (client.read_input_registers if spec["function"] == "input"
              else client.read_holding_registers)
    try:
        result = reader(address=spec["address"], count=spec["words"], device_id=device_id)
    except Exception as exc:
        raise MeterError("%s: %s" % (label, exc))
    if result.isError():
        code = getattr(result, "exception_code", None)
        if code == 2:
            raise MeterError(
                "%s: the inverter says register %d does not exist (illegal data address). "
                "Check the register address and the device id in Settings."
                % (label, spec["address"]))
        raise MeterError("%s: the inverter refused the read (%s)." % (label, result))
    return _decode(result.registers, spec["signed"]) * spec["scale"]


def read_totals(cfg):
    """Return the lifetime import/export counters in kWh.

    These are running totals since the inverter was commissioned - the daily and
    billing figures come from the difference between two samples, never from the
    counter itself.
    """
    inverter = cfg["inverter"]
    client = ModbusTcpClient(inverter["host"], port=inverter["port"], timeout=3, retries=1)
    try:
        if not client.connect():
            raise MeterError("Cannot reach the inverter at %s:%d."
                             % (inverter["host"], inverter["port"]))
        registers = inverter["registers"]
        imported = _read_one(client, registers["grid_import_kwh"],
                             inverter["device_id"], "Grid import")
        exported = _read_one(client, registers["grid_export_kwh"],
                             inverter["device_id"], "Grid export")
    finally:
        client.close()
    return {"import_total": round(imported, 3), "export_total": round(exported, 3)}


def read_power(cfg):
    """Return grid power in kW, positive when drawing from the grid.

    For inverters that report what is flowing right now but keep no lifetime kWh
    counter. The sign is normalised here so nothing downstream has to know which
    way round this particular vendor reports it.
    """
    inverter = cfg["inverter"]
    spec = inverter["registers"]["grid_power_kw"]
    client = ModbusTcpClient(inverter["host"], port=inverter["port"], timeout=3, retries=1)
    try:
        if not client.connect():
            raise MeterError("Cannot reach the inverter at %s:%d."
                             % (inverter["host"], inverter["port"]))
        value = _read_one(client, spec, inverter["device_id"], "Grid power")
    finally:
        client.close()
    if not spec.get("import_is_positive", True):
        value = -value
    return round(value, 4)


def read_live(cfg):
    """What is flowing right now, for the gauges, in one connection.

    {grid_kw, solar_kw, battery_kw, soc_pct, rated_kw}: grid positive when
    drawing from it, battery positive when charging, whichever way round the
    inverter reports them. A register that is not set, or will not read, is
    None; only failing to reach the inverter at all raises.
    """
    inverter = cfg["inverter"]
    registers = inverter["registers"]
    client = ModbusTcpClient(inverter["host"], port=inverter["port"], timeout=3, retries=1)
    found = {}
    try:
        if not client.connect():
            raise MeterError("Cannot reach the inverter at %s:%d."
                             % (inverter["host"], inverter["port"]))
        for key, name in (("grid_kw", "grid_power_kw"), ("solar_kw", "solar_kw"),
                          ("battery_kw", "battery_kw"), ("soc_pct", "battery_soc_pct"),
                          ("rated_kw", "rated_kw")):
            spec = registers.get(name)
            if spec is None:
                found[key] = None
                continue
            try:
                found[key] = _read_one(client, spec, inverter["device_id"], name)
            except MeterError:
                found[key] = None
    finally:
        client.close()
    flips = (("grid_kw", "grid_power_kw", "import_is_positive"),
             ("battery_kw", "battery_kw", "charge_is_positive"))
    for key, name, flag in flips:
        if found[key] is not None and not registers[name].get(flag, True):
            found[key] = -found[key]
    return {key: None if value is None else round(value, 3) for key, value in found.items()}


def read_extras(cfg, names):
    """The optional counters in `names` that are set, as {name: kWh or None}.

    One connection for all of them. A counter that will not read comes back as
    None rather than failing the rest - they are recorded, never billed.
    """
    inverter = cfg["inverter"]
    wanted = [name for name in names if name in inverter["registers"]]
    if not wanted:
        return {}
    client = ModbusTcpClient(inverter["host"], port=inverter["port"], timeout=3, retries=1)
    found = {}
    try:
        if not client.connect():
            raise MeterError("Cannot reach the inverter at %s:%d."
                             % (inverter["host"], inverter["port"]))
        for name in wanted:
            try:
                found[name] = round(_read_one(client, inverter["registers"][name],
                                              inverter["device_id"], name), 3)
            except MeterError:
                found[name] = None
    finally:
        client.close()
    return found


def read_block(cfg, address, count, words):
    """Read a run of registers and decode it into {address: raw value}.

    Read in one request because some inverters refuse anything narrower than a
    whole value - reading them one at a time comes back empty on those devices.
    """
    inverter = cfg["inverter"]
    client = ModbusTcpClient(inverter["host"], port=inverter["port"], timeout=3, retries=1)
    try:
        if not client.connect():
            raise MeterError("Cannot reach the inverter at %s:%d."
                             % (inverter["host"], inverter["port"]))
        try:
            result = client.read_holding_registers(
                address=address, count=count, device_id=inverter["device_id"])
        except Exception as exc:
            raise MeterError("Reading %d registers from %d: %s" % (count, address, exc))
        if result.isError():
            raise MeterError("The inverter refused a %d-register read at %d."
                             % (count, address))
        registers = result.registers
    finally:
        client.close()
    return {address + offset: _decode(registers[offset:offset + words], False)
            for offset in range(0, count - words + 1, words)}


def probe(host, port, device_id, address, words=2, function="holding", signed=False, scale=0.01):
    """Single read used by the Settings page to check a candidate register.

    Returns {"ok": True, "raw": int, "value": float} or {"ok": False, "error": str}.
    """
    client = ModbusTcpClient(host, port=port, timeout=3, retries=0)
    try:
        if not client.connect():
            return {"ok": False, "error": "Cannot reach %s:%d." % (host, port)}
        spec = {"address": address, "words": words, "scale": 1,
                "signed": signed, "function": function}
        try:
            raw = _read_one(client, spec, device_id, "Register %d" % address)
        except MeterError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "raw": int(raw), "value": round(raw * scale, 3)}
    finally:
        client.close()

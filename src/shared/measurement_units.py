import math

SI_PREFIXES = ("", "k", "M", "G", "T", "P", "E", "Z", "Y")
IEC_PREFIXES = ("", "Ki", "Mi", "Gi", "Ti", "Pi", "Ei", "Zi", "Yi")


def select_display_unit(raw_unit, max_abs, display_prefix="iec"):
    """Return a display label and its scale relative to the raw unit."""
    name = raw_unit.lower()
    suffix = "/s" if name.endswith("/s") else ""
    stem = name.removesuffix("/s")

    if stem in ("byte", "bytes"):
        if display_prefix not in ("si", "iec"):
            raise ValueError(f"Unsupported byte prefix: {display_prefix}")

        if display_prefix == "si":
            base, prefixes = 1000, SI_PREFIXES
        else:
            base, prefixes = 1024, IEC_PREFIXES

        symbol = "B"

    elif stem in ("flops", "uops"):
        base, prefixes = 1000, SI_PREFIXES
        symbol = stem.upper()

    else:
        return raw_unit, 1

    max_abs = abs(max_abs)
    index, scale = 0, 1

    while index + 1 < len(prefixes) and max_abs >= scale * base:
        index += 1
        scale *= base

    return f"{prefixes[index]}{symbol}{suffix}", scale


def get_base_values(trace):
    """Prefer rawValues, otherwise restore using the explicit unitScale."""
    if not trace:
        return []

    values = trace.get("values", [])
    raw_values = trace.get("rawValues")

    if isinstance(raw_values, list) and len(raw_values) == len(values):
        source, scale = raw_values, 1
    else:
        source, scale = values, trace.get("unitScale")

        if (not isinstance(scale, (int, float)) or isinstance(scale, bool)
                or not math.isfinite(scale) or scale <= 0):
            return []

    result = []

    for value in source:
        try:
            sample = float(value) * scale
        except (TypeError, ValueError, OverflowError):
            sample = math.nan

        result.append(sample if math.isfinite(sample) else math.nan)

    return result

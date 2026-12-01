import math
import numpy as np

CONVERSION_SIZES = ["", "K", "M", "G", "T", "P", "E"]
CONVERSION_SIZES_MEM = ["B", "KB", "MB", "GB", "TB", "PB", "EB", "ZB"]
CONVERSION_SIZES_MEM_BIT = ["b", "Kb", "Mb", "Gb", "Tb", "Pb", "Eb", "Zb"]

BYTE_PREFIXES = "KMGTPEZY"
IEC_BYTE_NAMES = ("kibibyte", "mebibyte", "gibibyte", "tebibyte", "pebibyte",
                  "exbibyte", "zebibyte", "yobibyte")


def select_byte_unit(value, *, system, per_second=False):
    """Return a display unit and the number of bytes per unit."""
    base = {"si": 1000, "iec": 1024}[system]
    factor = 1
    prefix = ""
    for index, letter in enumerate(BYTE_PREFIXES, start=1):
        next_factor = base**index
        if abs(value) < next_factor:
            break
        factor = next_factor
        prefix = ("k" if letter == "K" else
                  letter) if system == "si" else f"{letter}i"
    return f"{prefix}B{'/s' if per_second else ''}", factor


def byte_volume_factor(unit):
    """Return bytes per unit, or None for an unknown unit or a rate."""
    unit = unit.strip().lower()
    if unit in ("b", "byte", "bytes"):
        return 1
    for index, letter in enumerate(BYTE_PREFIXES.lower(), start=1):
        if unit in (f"{letter}b", f"{letter}byte", f"{letter}bytes"):
            return 1000**index
        iec_name = IEC_BYTE_NAMES[index - 1]
        if unit in (f"{letter}ib", f"{letter}ibyte", f"{letter}ibytes",
                    iec_name, f"{iec_name}s"):
            return 1024**index
    return None


def _scale_value(value, base):
    i = int(math.log(value) / math.log(base)) if value != 0 else 0
    scaled = np.round(value / math.pow(base, i), 2)
    return scaled, i


def human_readable_size(bytes, base=1024):
    if bytes == 0:
        return (0, "B")
    sizes = ("B", "KB", "MB", "GB", "TB", "PB", "EB", "ZB", "YB")
    i = int(math.floor(math.log(bytes, base)))
    p = math.pow(base, i)
    s = round(bytes / p, 2)
    return (s, sizes[i])


def human_readable_size_fixed(bytes, unit, base=1024):
    if bytes == 0:
        return 0
    sizes = ["B", "KB", "MB", "GB", "TB", "PB", "EB", "ZB", "YB"]
    unitPos = sizes.index(unit.upper())
    for i in range(0, unitPos):
        bytes = bytes / base
    return round(bytes, 2)


def human_size_mem(bytes, bit=False, base=1024):
    value = bytes
    if bit: value *= 8
    [v, i] = _scale_value(value, base)

    if i >= len(CONVERSION_SIZES_MEM):
        return [
            value,
            CONVERSION_SIZES_MEM_BIT[0] if bit else CONVERSION_SIZES_MEM_BIT[0]
        ]

    if bit: return [v, CONVERSION_SIZES_MEM_BIT[i]]
    return [v, CONVERSION_SIZES_MEM[i]]


def human_size(value, base=1000):
    [v, i] = _scale_value(value, base)
    if i >= len(CONVERSION_SIZES):
        return [value, CONVERSION_SIZES[0]]
    return [v, CONVERSION_SIZES[i]]


def human_size_fixed(value, unit, base=1000):
    if value == 0: return 0
    unitPos = CONVERSION_SIZES.index(unit.upper())
    for _ in range(0, unitPos):
        value = value / base

    return np.round(value, 2)


def human_size_mem_fixed(bytes, unit, bit=False, base=1024):
    if bytes == 0: return 0
    if bit: bytes *= 8
    sizes = CONVERSION_SIZES_MEM_BIT if bit else CONVERSION_SIZES_MEM
    unitPos = sizes.index(unit.upper())
    for _ in range(0, unitPos):
        bytes = bytes / base

    return np.round(bytes, 2)

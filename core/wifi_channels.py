"""Wi-Fi channel arithmetic: which spectrum a radio uses and what it overlaps."""

from typing import List, Optional, Sequence, Tuple

_BLOCKS_5GHZ = {
    40: (36, 44, 52, 60, 100, 108, 116, 124, 132, 140, 149, 157),
    80: (36, 52, 100, 116, 132, 149),
    160: (36, 100),
}
NON_OVERLAPPING_2G = (1, 6, 11)


def is_dfs(band: str, channels: Sequence[int]) -> bool:
    """Reports whether any 5 GHz channel in the set needs radar detection."""
    return band == "5" and any(52 <= c <= 144 for c in channels)


def occupied(band: str, channel: int, width: int) -> List[int]:
    """Lists the 20 MHz channels a 5 or 6 GHz radio occupies.

    Args:
        band: `5` or `6`.
        channel: Primary channel.
        width: Channel width in MHz.

    Returns:
        Channel numbers in ascending order. A channel outside every known block
        is returned on its own.
    """
    count = max(width // 20, 1)
    if band == "6":
        index = (channel - 1) // 4
        first = index - index % count
        return [first * 4 + 1 + 4 * i for i in range(count)]
    for start in _BLOCKS_5GHZ.get(width, ()):
        block = [start + 4 * i for i in range(count)]
        if channel in block:
            return block
    return [channel]


def span(band: str, channel: int, width: int) -> Tuple[float, float]:
    """Returns the lower and upper frequency in MHz that a radio uses.

    A 40 MHz channel on 2.4 GHz extends upward from channels 1 to 4 and
    downward from channel 5 up.
    """
    if band == "2.4":
        center = 2407 + 5 * channel
        if width >= 40:
            center += 10 if channel <= 4 else -10
        half = width / 2
        return center - half, center + half
    base = 5950 if band == "6" else 5000
    block = occupied(band, channel, width)
    return base + 5 * block[0] - 10, base + 5 * block[-1] + 10


def overlap(band: str, first: Tuple[int, int],
            second: Tuple[int, int]) -> Optional[str]:
    """Classifies the overlap of two radios on the same band.

    Args:
        band: `2.4`, `5` or `6`.
        first: `(channel, width)` of one radio.
        second: `(channel, width)` of the other radio.

    Returns:
        `co-channel` (same spectrum), `contained` (one inside the other),
        `partial`, or None when they do not overlap.
    """
    a_low, a_high = span(band, *first)
    b_low, b_high = span(band, *second)
    if a_high <= b_low or b_high <= a_low:
        return None
    if (a_low, a_high) == (b_low, b_high):
        return "co-channel"
    if (a_low >= b_low and a_high <= b_high) or (b_low >= a_low
                                                 and b_high <= a_high):
        return "contained"
    return "partial"

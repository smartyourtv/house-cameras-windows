"""Recording schedule — Leg 3 (2026-11-22).

One weekly grid per camera: 48 half-hour slots a day, 7 days —
the recorder's whole schedule model (implement-list item 11).
Stored as a 336-character string of '0'/'1', day-major, Monday
first (Python's ``date.weekday()``), slot = (hour*60+minute)//30.

Presets are builders over the same grid, not separate machinery:
always, never, and nights (18:00–06:00 every day).
"""
SLOTS_PER_DAY = 48
DAYS = 7
GRID_LEN = SLOTS_PER_DAY * DAYS


def empty_grid():
    return "0" * GRID_LEN


def full_grid():
    return "1" * GRID_LEN


def nights_grid(start_hour=18, end_hour=6):
    grid = list(empty_grid())
    for day in range(DAYS):
        for slot in range(SLOTS_PER_DAY):
            hour = slot // 2
            if hour >= start_hour or hour < end_hour:
                grid[day * SLOTS_PER_DAY + slot] = "1"
    return "".join(grid)


def normalize(grid):
    """Anything malformed reads as never — a broken schedule must
    fail safe (no recording) and loud (the caller can compare)."""
    if not grid or len(grid) != GRID_LEN or set(grid) - {"0", "1"}:
        return empty_grid()
    return grid


def is_valid(grid):
    return bool(grid) and len(grid) == GRID_LEN and not (set(grid) - {"0", "1"})


def slot_index(when):
    """``when`` is a datetime; returns the grid index for its slot."""
    slot = (when.hour * 60 + when.minute) // 30
    return when.weekday() * SLOTS_PER_DAY + slot


def due(grid, when):
    return normalize(grid)[slot_index(when)] == "1"


def set_slot(grid, weekday, slot, on):
    grid = list(normalize(grid))
    grid[weekday * SLOTS_PER_DAY + slot] = "1" if on else "0"
    return "".join(grid)


def count_on(grid):
    return normalize(grid).count("1")

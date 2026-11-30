"""Screen rectangles for native-resolution captures (the full screenshot the
models see is scaled down, which makes small text hard to read)."""

# The title bar of a maximised window, as a fraction (x0, y0, x1, y1) of the screen.
TITLE_BAR = (0.0, 0.0, 1.0, 0.05)

MIN_SIDE = 16   # the firmware refuses smaller regions


def fraction_box(fractions, screen_w: int, screen_h: int) -> tuple:
    """(x, y, w, h) in screen pixels for an (x0, y0, x1, y1) fraction box."""
    x0, y0, x1, y1 = fractions
    x, y = round(x0 * screen_w), round(y0 * screen_h)
    return x, y, max(MIN_SIDE, round(x1 * screen_w) - x), max(MIN_SIDE, round(y1 * screen_h) - y)


def around(sx: int, sy: int, left: int, up: int, right: int, down: int,
           screen_w: int, screen_h: int) -> tuple:
    """(x, y, w, h): the rectangle from (sx-left, sy-up) to (sx+right, sy+down),
    shifted to stay on the screen."""
    w = min(screen_w, left + right) if screen_w else left + right
    h = min(screen_h, up + down) if screen_h else up + down
    x = max(0, min((screen_w or 10 ** 6) - w, sx - left))
    y = max(0, min((screen_h or 10 ** 6) - h, sy - up))
    return x, y, max(MIN_SIDE, w), max(MIN_SIDE, h)

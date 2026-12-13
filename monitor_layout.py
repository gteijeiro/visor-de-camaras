"""Choose full-screen camera cells using the visible, uncropped video area."""

from math import isfinite


def _aspect(value):
    try:
        if isinstance(value, (list, tuple)):
            w, h = value
            if float(w) <= 0 or float(h) <= 0:
                return 16 / 9
            value = float(w) / float(h)
        value = float(value)
        if value > 0 and isfinite(value):
            return value
    except (TypeError, ValueError, OverflowError, ZeroDivisionError):
        pass
    return 16 / 9


def _split(rect, axis, boundaries, gap):
    """Cut a rectangle at cumulative fractions, using every pixel once."""
    x, y, w, h = rect
    n = len(boundaries) + 1
    length = (w, h)[axis]
    gutter = min(gap, max(0, (length - n) // (n - 1)))
    space = length - gutter * (n - 1)
    minimum = int(space >= n)
    prev = 0
    rects = []
    for i, fraction in enumerate((*boundaries, 1)):
        end = min(max(prev + minimum, round(space * fraction)), space - (n - i - 1) * minimum)
        offset, size = prev + i * gutter, end - prev
        rects.append((x + offset, y, size, h) if axis == 0 else (x, y + offset, w, size))
        prev = end
    return rects


def _candidates(rect, n, gap):
    if n == 1:
        yield [rect]
    elif n == 2:
        # Prefer equal sizes on ties. Allow a modest adjustment for different lenses.
        for a in (0.5, 0.45, 0.55, 0.40, 0.60):
            for axis in (0, 1):
                yield _split(rect, axis, (a,), gap)
    elif n == 3:
        # The first camera keeps the full length of one side. The two companions
        # share the other strip, which always retains at least a third of the axis.
        for a in (0.55, 0.52, 0.58, 0.50, 0.61, 0.48, 0.64, 0.46, 2 / 3):
            for axis in (0, 1):
                main, side = _split(rect, axis, (a,), gap)
                for b in (0.50, 0.46, 0.54, 0.42, 0.58):
                    yield [main, *_split(side, 1 - axis, (b,), gap)]
    else:
        rows = _split(rect, 1, (0.5,), gap)
        yield [cell for row in rows for cell in _split(row, 0, (0.5,), gap)]
        # Very tall screens or panoramic displays can show more video in a line.
        # The 2×2 remains the first candidate and wins ties.
        if rect[2] >= 2 * rect[3] or rect[3] >= 1.3 * rect[2]:
            axis = 0 if rect[2] >= rect[3] else 1
            yield _split(rect, axis, (0.25, 0.5, 0.75), gap)


def fullscreen_rects(width, height, aspects, *, gap=4, header=26):
    """Return ordered (x, y, width, height) cells, with the header inside each.

    Each aspect is a width/height ratio or dimension pair. Use None when unknown
    (16:9 assumed). Zero through four cameras are supported. On tiny windows the
    gutter shrinks before any cell reaches zero. No exterior padding is added.
    """
    ratios = tuple(_aspect(value) for value in aspects)
    if not ratios:
        return []
    if len(ratios) > 4:
        raise ValueError("Se admiten hasta cuatro cámaras por página.")
    rect = (0, 0, max(0, int(width)), max(0, int(height)))
    header, gap = max(0, int(header)), max(0, int(gap))

    def score(cells):
        areas = []
        for (_, _, w, h), ratio in zip(cells, ratios):
            video_h = max(0, h - header)
            # Contain the whole frame inside the cell without cropping or stretching.
            areas.append(min(w, video_h * ratio) * min(video_h, w / ratio))
        areas.sort()
        # A large camera alone should not outweigh two usable companion views.
        # Reward total image area, with extra weight on the smaller images.
        utility = sum(areas) + sum(areas[:-1]) * 0.45 + areas[0] * 0.6
        return sum(a > 0 for a in areas), sum(w > 0 and h > 0 for _, _, w, h in cells), utility

    best = max(_candidates(rect, len(ratios), gap), key=score)
    if len(ratios) == 3 and (rect[2] >= 3.2 * rect[3] or rect[3] >= 1.45 * rect[2]):
        # On portrait or very wide screens a T can waste half the screen on bars.
        # Keep the first cell larger; only give up the T for a substantial gain.
        axis = 0 if rect[2] >= rect[3] else 1
        line = max(
            (_split(rect, axis, (a, (1 + a) / 2), gap) for a in (0.39, 0.36, 0.42)),
            key=score,
        )
        visible, count, utility = score(best)
        if score(line) > (visible, count, utility * 1.15):
            return line
    return best

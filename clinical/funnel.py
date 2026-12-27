"""Publication policy for the nested patient funnel."""

MIN_CELL_SIZE = 10


def visible_counts(counts):
    # Each step is a subset of every earlier step, so subtraction is exact.
    published = []
    for n in counts:
        if n < MIN_CELL_SIZE or any(0 < abs(prev - n) < MIN_CELL_SIZE
                                   for prev in published if prev is not None):
            published.append(None)
        else:
            published.append(n)
    return published

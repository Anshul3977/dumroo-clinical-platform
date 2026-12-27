from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from clinical.api import ReleaseHistory


def test_difference_boundaries_and_atomic_batch():
    history = ReleaseHistory()
    first = frozenset(range(20))
    other = frozenset(range(100, 120))
    assert history.allow("research", [first])
    assert not history.allow("counts", [frozenset(range(1, 21))])
    assert not history.allow("counts", [frozenset(range(9, 50))])
    assert not history.allow("dashboard", [other, first - {0}])
    assert history.allow("counts", [other - {100}])  # no partial release
    assert history.allow("counts", [frozenset(range(10, 30))])
    assert history.allow("counts", [first])


def test_racing_releases():
    history = ReleaseHistory()
    barrier = Barrier(2)

    def attempt(n):
        barrier.wait(timeout=5)
        return history.allow("counts", [frozenset(range(n))])

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt, [10, 11])) == [False, True]


def test_drug_aliases_and_negation():
    from clinical import drugs, terminology
    assert drugs.DRUGS.keys() <= terminology.DRUGS
    for name in ("warfarin", "Coumadin", "Warfarin Sodium 5 MG"):
        assert drugs.generic(name) == "warfarin sodium"
    for name in ("ProAir HFA", "Ventolin HFA 90 MCG/ACTUAT", "Albuterol HFA"):
        assert drugs.generic(name) == "albuterol"
    for name in ("w/o [metformin]", "without [metformin]", "non-[metformin]",
                 "w/o Trijardy / Qternmet"):
        assert drugs.generic(name) != "metformin"


def test_funnel_boundaries():
    from clinical.funnel import visible_counts
    assert visible_counts([30, 21, 20, 20]) == [30, None, 20, 20]
    assert visible_counts([40, 20, 18, 10]) == [40, 20, None, 10]

from tiltie.services.presence import PresenceTracker


def test_nothing_seen_yet():
    t = PresenceTracker()
    assert not t.present and t.find(0, 100) is None


def test_open_interval_overlaps_everything_after_its_start():
    t = PresenceTracker()
    t.on_presence(10.0)
    assert t.present
    assert t.find(11.0, 12.0).start == 10.0                 # still there: any later window overlaps
    assert t.find(5.0, 9.9) is None                         # but not a window that ended before it began


def test_closed_interval():
    t = PresenceTracker()
    t.on_presence(10.0)
    t.on_absence(10.5)
    assert not t.present
    assert t.find(10.4, 11.0) is not None                   # overlaps the tail
    assert t.find(10.6, 11.0) is None                       # starts after it ended
    assert t.find(9.0, 10.0) is not None                    # touching the start counts


def test_most_recent_interval_wins():
    t = PresenceTracker()
    for a, b in ((1.0, 2.0), (5.0, 6.0)):
        t.on_presence(a)
        t.on_absence(b)
    assert t.find(0.0, 10.0).start == 5.0


def test_repeated_edges_do_not_open_second_interval_or_crash():
    t = PresenceTracker()
    t.on_absence(1.0)                                       # absence with nothing open: ignored
    t.on_presence(2.0)
    t.on_presence(3.0)                                      # repeated presence keeps the original start
    assert t.find(2.5, 2.6).start == 2.0
    t.on_absence(4.0)
    t.on_absence(5.0)                                       # repeated absence keeps the original end
    assert t.find(4.5, 6.0) is None


def test_history_is_bounded():
    t = PresenceTracker(max_intervals=3)
    for i in range(10):
        t.on_presence(float(i * 2))
        t.on_absence(float(i * 2 + 1))
    assert t.find(0.0, 5.0) is None and t.find(18.0, 19.0) is not None

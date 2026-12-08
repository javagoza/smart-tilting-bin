import time


def wait_for(cond, timeout=5.0, step=0.01, msg="condition"):
    """Polls until cond() is true; fails the test with a clear message on timeout."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    raise AssertionError("timed out waiting for %s" % msg)

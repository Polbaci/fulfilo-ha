import os, tempfile, unittest
from app.config import Settings
from app.store import Store
from app.watch import AccessWatcher, fetch_public_ip


def make(ip, allowed=""):
    d = tempfile.mkdtemp()
    box = {"ip": ip}
    w = AccessWatcher(Settings(emag_allowed_ip=allowed), Store(os.path.join(d, "t.db")), ip_fetcher=lambda: box["ip"], publisher=lambda s: None)
    return w, box


class WatchTests(unittest.TestCase):
    def test_same_ip_ok(self):
        w, _ = make("1.1.1.1", "1.1.1.1")
        self.assertFalse(w.check()["problem"])

    def test_different_ip_problem(self):
        w, _ = make("2.2.2.2", "1.1.1.1")
        st = w.check()
        self.assertTrue(st["problem"]); self.assertIn("1.1.1.1", st["detail"]); self.assertIn("2.2.2.2", st["detail"])

    def test_baseline_when_not_set(self):
        w, box = make("1.1.1.1")
        self.assertFalse(w.check()["problem"])
        box["ip"] = "2.2.2.2"
        self.assertTrue(w.check()["problem"])
        box["ip"] = "1.1.1.1"
        self.assertFalse(w.check()["problem"])

    def test_unknown_ip_keeps_state(self):
        w, box = make("2.2.2.2", "1.1.1.1"); w.check()
        box["ip"] = None
        self.assertTrue(w.check()["problem"])
        w2, b2 = make(None, "1.1.1.1")
        self.assertFalse(w2.check()["problem"])

    def test_publish_swallows_errors(self):
        w, _ = make("1.1.1.1", "1.1.1.1")
        w._publisher = lambda s: 1 / 0
        w.publish(w.check())

    def test_fetch_ip_fallback(self):
        class R:
            def __init__(s, t): s.t = t
            def __enter__(s): return s
            def __exit__(s, *a): pass
            def read(s): return s.t
        calls = []
        def opener(req, timeout):
            calls.append(1)
            if len(calls) == 1: raise OSError("x")
            return R(b"3.3.3.3\n")
        self.assertEqual(fetch_public_ip(opener, ("http://a", "http://b")), "3.3.3.3")


if __name__ == "__main__":
    unittest.main()

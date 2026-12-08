import shutil
import tempfile
import unittest
from pathlib import Path

from netmon.app import AlreadyRunning, InstanceLock
from netmon.bus import EventBus


class Bus(unittest.TestCase):
    def test_every_subscriber_receives_the_event(self):
        bus = EventBus()
        a, b = bus.subscribe(), bus.subscribe()
        bus.publish("tick", {"n": 1})
        self.assertEqual(a.get_nowait(), ("tick", {"n": 1}))
        self.assertEqual(b.get_nowait(), ("tick", {"n": 1}))
        self.assertEqual(bus.subscriber_count, 2)

    def test_slow_screen_loses_old_events_but_never_blocks_collection(self):
        bus = EventBus(max_queue=3)
        q = bus.subscribe()
        for n in range(10):
            bus.publish("tick", n)                 # não pode travar
        received = [q.get_nowait()[1] for _ in range(q.qsize())]
        self.assertEqual(len(received), 3)
        self.assertEqual(received[-1], 9)

    def test_unsubscribe(self):
        bus = EventBus()
        q = bus.subscribe()
        bus.unsubscribe(q)
        bus.unsubscribe(q)
        bus.publish("tick", 1)
        self.assertTrue(q.empty())
        self.assertEqual(bus.subscriber_count, 0)


class SingleInstance(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netmon-teste-"))

    def tearDown(self):
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def test_second_instance_is_refused_and_learns_the_address(self):
        first = InstanceLock(self.tmp / "netmon.lock")
        first.acquire()
        first.write({"pid": 1, "url": "http://127.0.0.1:8765"})
        second = InstanceLock(self.tmp / "netmon.lock")
        with self.assertRaises(AlreadyRunning) as ctx:
            second.acquire()
        self.assertEqual(ctx.exception.info["url"], "http://127.0.0.1:8765")
        first.release()
        second.acquire()                           # liberado: agora pode
        second.release()


if __name__ == "__main__":
    unittest.main()
